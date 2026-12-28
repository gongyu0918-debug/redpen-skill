"""Length-scaled UX latency audit for RedPen.

Evaluates end-to-end drafting wall-clock time relative to output length (giving longer drafts
and document-building runs proportionally larger time budgets) and flags excessive slowness with
objective telemetry attribution (ref reads, tool calls).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

DEFAULT_LATENCY_SLA: dict[str, float] = {
    "short_max_chars": 800,
    "short_target_sec": 60.0,
    "short_warn_sec": 90.0,
    "short_fail_sec": 135.0,
    "medium_max_chars": 2000,
    "medium_target_sec": 95.0,
    "medium_warn_sec": 140.0,
    "medium_fail_sec": 210.0,
    "long_base_target_sec": 110.0,
    "long_base_warn_sec": 165.0,
    "long_base_fail_sec": 240.0,
    "long_per_1k_target_sec": 30.0,
    "long_per_1k_warn_sec": 45.0,
    "long_per_1k_fail_sec": 60.0,
    "docx_bonus_sec": 30.0,
    "severe_multiplier": 1.5,
}


def compute_length_budget(
    chars: int,
    *,
    has_docx: bool = False,
    sla: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute target/warn/fail wall-clock budgets (seconds) scaled by draft length."""
    cfg = dict(DEFAULT_LATENCY_SLA)
    if sla:
        for k, v in sla.items():
            if k in cfg and v is not None:
                cfg[k] = float(v)

    n = max(0, int(chars))
    if n <= int(cfg["short_max_chars"]):
        tier = "short"
        target = cfg["short_target_sec"]
        warn = cfg["short_warn_sec"]
        fail = cfg["short_fail_sec"]
    elif n <= int(cfg["medium_max_chars"]):
        tier = "medium"
        target = cfg["medium_target_sec"]
        warn = cfg["medium_warn_sec"]
        fail = cfg["medium_fail_sec"]
    else:
        tier = "long"
        extra_k = (n - cfg["medium_max_chars"]) / 1000.0
        target = cfg["long_base_target_sec"] + extra_k * cfg["long_per_1k_target_sec"]
        warn = cfg["long_base_warn_sec"] + extra_k * cfg["long_per_1k_warn_sec"]
        fail = cfg["long_base_fail_sec"] + extra_k * cfg["long_per_1k_fail_sec"]

    if has_docx:
        bonus = cfg["docx_bonus_sec"]
        target += bonus
        warn += bonus
        fail += bonus

    severe = fail * cfg["severe_multiplier"]
    return {
        "length_tier": tier,
        "has_docx": has_docx,
        "target_sec": round(target, 1),
        "warn_sec": round(warn, 1),
        "fail_sec": round(fail, 1),
        "severe_sec": round(severe, 1),
    }


def evaluate_draft_latency(
    *,
    case_id: str,
    chars: int,
    wall_sec: float,
    has_docx: bool = False,
    ref_reads: int | None = None,
    tool_calls: int | None = None,
    sla: dict[str, Any] | None = None,
    use_zh: bool = False,
) -> dict[str, Any]:
    """Evaluate a single draft's end-to-end latency against its length-scaled UX budget."""
    budget = compute_length_budget(chars, has_docx=has_docx, sla=sla)
    w = round(max(0.0, float(wall_sec)), 2)
    fail_s = budget["fail_sec"]
    warn_s = budget["warn_sec"]
    sev_s = budget["severe_sec"]
    overrun = round(w / fail_s, 3) if fail_s > 0 else 0.0

    if use_zh:
        diag_bits = [f"{chars}字({budget['length_tier']})"]
        if has_docx:
            diag_bits.append("含DOCX生成")
        if ref_reads is not None:
            diag_bits.append(f"读参考{ref_reads}次")
        if tool_calls is not None:
            diag_bits.append(f"工具调用{tool_calls}次")
        diag = "、".join(diag_bits)
        if w > sev_s:
            status, severity = "SEVERE_SLOW", "P0"
            feedback = f"成稿耗时 {w}s，严重超出 {budget['length_tier']} 档红线 {fail_s}s（{overrun}×；{diag}），请排查规则检索过重或工具循环。"
        elif w > fail_s:
            status, severity = "SLOW_EXCEEDED", "P1"
            feedback = f"成稿耗时 {w}s，超出 {budget['length_tier']} 档上限 {fail_s}s（{overrun}×；{diag}），建议精简无关参考读取或冗余校验轮次。"
        elif w > warn_s:
            status, severity = "SLOW_WARN", "P2"
            feedback = f"成稿耗时 {w}s，接近 {budget['length_tier']} 档上限 {fail_s}s（提醒线 {warn_s}s；{diag}）。"
        else:
            status, severity = "OK", None
            feedback = f"成稿耗时 {w}s，符合 {budget['length_tier']} 档体感预期（目标≤{budget['target_sec']}s）。"
    else:
        diag_bits = [f"{chars} chars ({budget['length_tier']})"]
        if has_docx:
            diag_bits.append("with DOCX")
        if ref_reads is not None:
            diag_bits.append(f"{ref_reads} ref reads")
        if tool_calls is not None:
            diag_bits.append(f"{tool_calls} tool calls")
        diag = ", ".join(diag_bits)
        if w > sev_s:
            status, severity = "SEVERE_SLOW", "P0"
            feedback = f"Draft latency {w}s severely exceeds {budget['length_tier']} ceiling {fail_s}s ({overrun}x; {diag}); inspect excessive reference loading or tool loops."
        elif w > fail_s:
            status, severity = "SLOW_EXCEEDED", "P1"
            feedback = f"Draft latency {w}s exceeds {budget['length_tier']} ceiling {fail_s}s ({overrun}x; {diag}); trim unnecessary reference reads or validation passes."
        elif w > warn_s:
            status, severity = "SLOW_WARN", "P2"
            feedback = f"Draft latency {w}s approaches {budget['length_tier']} ceiling {fail_s}s (warn {warn_s}s; {diag})."
        else:
            status, severity = "OK", None
            feedback = f"Draft latency {w}s within {budget['length_tier']} target (<= {budget['target_sec']}s)."

    return {
        "case_id": case_id,
        "chars": int(chars),
        "wall_sec": w,
        **budget,
        "overrun_ratio": overrun,
        "ref_reads_count": ref_reads,
        "tool_calls_count": tool_calls,
        "status": status,
        "severity": severity,
        "feedback": feedback,
    }


def _percentile(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))
    return round(s[idx], 2)


def evaluate_batch_latency(
    records: list[dict[str, Any]],
    *,
    sla: dict[str, Any] | None = None,
    use_zh: bool = False,
) -> dict[str, Any]:
    """Evaluate a batch of drafts (each having case_id, chars, wall_sec, optional has_docx/ref_reads/tool_calls)."""
    evaluated: list[dict[str, Any]] = []
    for rec in records:
        if rec.get("wall_sec") is None:
            continue
        evaluated.append(
            evaluate_draft_latency(
                case_id=str(rec.get("case_id", "")),
                chars=int(rec.get("chars", 0)),
                wall_sec=float(rec["wall_sec"]),
                has_docx=bool(rec.get("has_docx", False)),
                ref_reads=rec.get("ref_reads_count"),
                tool_calls=rec.get("tool_calls_count"),
                sla=sla,
                use_zh=use_zh,
            )
        )

    walls = [e["wall_sec"] for e in evaluated]
    ok_cnt = sum(1 for e in evaluated if e["status"] == "OK")
    warn_cnt = sum(1 for e in evaluated if e["status"] == "SLOW_WARN")
    exc_cnt = sum(1 for e in evaluated if e["status"] == "SLOW_EXCEEDED")
    sev_cnt = sum(1 for e in evaluated if e["status"] == "SEVERE_SLOW")
    flagged = [e for e in evaluated if e["status"] != "OK"]

    return {
        "measured_cases": len(evaluated),
        "ok_count": ok_cnt,
        "warn_count": warn_cnt,
        "exceeded_count": exc_cnt,
        "severe_count": sev_cnt,
        "avg_wall_sec": round(sum(walls) / len(walls), 2) if walls else None,
        "p95_wall_sec": _percentile(walls, 0.95) if walls else None,
        "max_wall_sec": round(max(walls), 2) if walls else None,
        "passed_ux_gate": (exc_cnt == 0 and sev_cnt == 0) if evaluated else None,
        "flagged_cases": flagged,
        "per_case": evaluated,
    }


def extract_latency_records(
    *,
    drafts_raw: dict[str, Any] | None = None,
    telemetry_raw: dict[str, Any] | None = None,
    arm: str = "arm_b",
) -> list[dict[str, Any]]:
    """Extract normalized latency records from reconstruct telemetry.json and/or drafts.json."""
    records: list[dict[str, Any]] = []
    cids: set[str] = set()
    if isinstance(telemetry_raw, dict):
        cids.update(telemetry_raw.keys())
    if isinstance(drafts_raw, dict):
        cids.update(drafts_raw.keys())

    for cid in sorted(cids):
        t_entry = (telemetry_raw or {}).get(cid)
        if isinstance(t_entry, dict) and arm in t_entry and isinstance(t_entry[arm], dict):
            t_arm = t_entry[arm]
        elif isinstance(t_entry, dict):
            t_arm = t_entry
        else:
            t_arm = {}

        d_entry = (drafts_raw or {}).get(cid)
        draft_txt = ""
        d_wall = None
        d_docx = False
        if isinstance(d_entry, dict):
            if isinstance(d_entry.get(arm), str):
                draft_txt = d_entry[arm]
            elif isinstance(d_entry.get("text"), str):
                draft_txt = d_entry["text"]
            d_wall = d_entry.get("wall_sec") if d_entry.get("wall_sec") is not None else d_entry.get("elapsed_sec")
            d_docx = bool(d_entry.get("has_docx") or d_entry.get("docx_path"))
        elif isinstance(d_entry, str):
            draft_txt = d_entry

        wall = t_arm.get("wall_sec") if t_arm.get("wall_sec") is not None else d_wall
        if wall is None:
            continue
        chars = int(t_arm.get("chars") or len(draft_txt))
        scripts = t_arm.get("scripts_run") or []
        has_docx = d_docx or any(k in str(s).lower() for s in scripts for k in ("docx", "doc_engine"))
        ref_reads = len(t_arm["ref_reads"]) if isinstance(t_arm.get("ref_reads"), list) else None
        tool_calls = len(t_arm["tool_seq"]) if isinstance(t_arm.get("tool_seq"), list) else None
        records.append(
            {
                "case_id": cid,
                "chars": chars,
                "wall_sec": float(wall),
                "has_docx": has_docx,
                "ref_reads_count": ref_reads,
                "tool_calls_count": tool_calls,
            }
        )
    return records


def load_latency_file(path: Path, *, arm: str = "arm_b") -> list[dict[str, Any]]:
    """Load latency records from a telemetry.json or drafts.json file (auto-pairing sibling file if present)."""
    p = path.expanduser().resolve()
    data = json.loads(p.read_text(encoding="utf-8"))
    if p.name == "telemetry.json":
        sib = p.parent / "drafts.json"
        drafts_raw = json.loads(sib.read_text(encoding="utf-8")) if sib.is_file() else None
        return extract_latency_records(drafts_raw=drafts_raw, telemetry_raw=data, arm=arm)
    sib_t = p.parent / "telemetry.json"
    tel_raw = json.loads(sib_t.read_text(encoding="utf-8")) if sib_t.is_file() else None
    return extract_latency_records(drafts_raw=data, telemetry_raw=tel_raw, arm=arm)
