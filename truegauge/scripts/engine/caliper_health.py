"""Unified Outer-Loop Caliper Health Scorecard (combines weighted FPR, errata recall, gold-vs-gold bias & certifications)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .calibrator import load_certified_reviewers
from .common import utc_now_iso, write_json
from .corpus_conveyor import summarize_conveyor


def build_caliper_health_report(
    state_dir: Path,
    *,
    calibration_files: list[Path] | None = None,
    gold_vs_gold_files: list[Path] | None = None,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Build pass/demoted caliper health table from latest weighted val calibrations & gold-vs-gold runs."""
    runs_dir = state_dir / "runs"
    conveyor_sum = summarize_conveyor(state_dir)
    cert_reg = load_certified_reviewers(state_dir).get("reviewers") or {}

    cal_paths: list[Path] = list(calibration_files or [])
    if not cal_paths and runs_dir.is_dir():
        for p in sorted(runs_dir.glob("*/calibration_summary_*.json"), key=lambda x: x.stat().st_mtime):
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                if obj.get("split") == "val":
                    cal_paths.append(p)
            except Exception:
                continue

    gvg_paths: list[Path] = list(gold_vs_gold_files or [])
    if not gvg_paths and runs_dir.is_dir():
        gvg_paths = sorted(runs_dir.glob("*/gold_vs_gold_summary.json"), key=lambda x: x.stat().st_mtime)

    latest_cal: dict[str, dict[str, Any]] = {}
    for cp in cal_paths:
        try:
            obj = json.loads(cp.read_text(encoding="utf-8"))
            mode = str(obj.get("mode") or "checklist")
            run_id = str(obj.get("run_id") or cp.parent.name)
            rep = obj.get("calibration_report") or {}
            for rev_id, st in (rep.get("per_reviewer") or {}).items():
                alias = rev_id[: -(len(mode) + 1)] if rev_id.endswith(f"_{mode}") else rev_id
                key = f"{alias}:{mode}"
                latest_cal[key] = {
                    "key": key,
                    "model": alias,
                    "mode": mode,
                    "run_id": run_id,
                    "evaluated_cases": st.get("evaluated_cases"),
                    "defect_recall": st.get("defect_recall"),
                    "errata_recall": st.get("errata_recall"),
                    "weighted_clean_fpr": st.get("weighted_clean_fpr", st.get("clean_control_fpr")),
                    "raw_clean_fpr": st.get("clean_control_fpr"),
                    "high_tier_fpr": st.get("high_tier_fpr"),
                    "high_tier_p0_cases": st.get("high_tier_p0_cases", st.get("clean_control_p0_cases")),
                    "per_tier_stats": st.get("per_tier_stats") or {},
                    "per_length_bucket_stats": st.get("per_length_bucket_stats") or {},
                    "length_distortion_alarm": bool(st.get("length_distortion_alarm", False)),
                    "length_distortion_reasons": st.get("length_distortion_reasons") or [],
                    "tier_monotonicity_ok": st.get("tier_monotonicity_ok"),
                    "passed_gate": bool(st.get("passed_gate")),
                }
        except Exception:
            continue

    latest_gvg: dict[str, dict[str, Any]] = {}
    for gp in gvg_paths:
        try:
            obj = json.loads(gp.read_text(encoding="utf-8"))
            run_id = str(obj.get("run_id") or gp.parent.name)
            for j, st in (obj.get("per_judge") or {}).items():
                latest_gvg[j] = {
                    "judge": j,
                    "run_id": run_id,
                    "pairs": st.get("evaluated_pairs"),
                    "swap_consistent_rate": st.get("swap_consistent_rate"),
                    "high_conf_false_ai_rate": st.get("high_conf_false_ai_rate"),
                    "shorter_pick_rate": st.get("shorter_pick_rate"),
                    "carrier_shortcut_count": st.get("carrier_shortcut_count"),
                    "unsure_carrier_mismatch_count": st.get("unsure_carrier_mismatch_count", 0),
                    "length_bias_alarm": st.get("length_bias_alarm"),
                    "passed_gold_vs_gold": bool(st.get("passed_gold_vs_gold")),
                }
        except Exception:
            continue

    rows: list[dict[str, Any]] = []
    for key in sorted(set(latest_cal) | set(cert_reg)):
        c = latest_cal.get(key)
        reg = cert_reg.get(key) or {}
        model = (c or {}).get("model") or reg.get("model_alias") or key.split(":")[0]
        mode = (c or {}).get("mode") or reg.get("mode") or "unknown"
        passed = c["passed_gate"] if c is not None else bool(reg.get("passed_gate"))
        wfpr = (c or {}).get("weighted_clean_fpr")
        if wfpr is None:
            wfpr = reg.get("clean_control_fpr")
        hp0 = (c or {}).get("high_tier_p0_cases")
        if hp0 is None:
            hp0 = reg.get("clean_control_p0_cases")
        rec = (c or {}).get("defect_recall")
        if rec is None:
            rec = reg.get("defect_recall")
        status = "CERTIFIED" if passed else "DEMOTED"
        rows.append(
            {
                "caliper": key,
                "model": model,
                "mode": mode,
                "run_id": (c or {}).get("run_id") or reg.get("run_id"),
                "status": status,
                "defect_recall": rec,
                "errata_recall": (c or {}).get("errata_recall"),
                "weighted_clean_fpr": wfpr,
                "high_tier_fpr": (c or {}).get("high_tier_fpr"),
                "high_tier_p0": hp0,
                "per_tier_stats": (c or {}).get("per_tier_stats") or {},
                "per_length_bucket_stats": (c or {}).get("per_length_bucket_stats") or {},
                "length_distortion_alarm": bool((c or {}).get("length_distortion_alarm", False)),
                "length_distortion_reasons": (c or {}).get("length_distortion_reasons") or [],
                "tier_monotonicity_ok": (c or {}).get("tier_monotonicity_ok"),
            }
        )

    gvg_rows = list(latest_gvg.values())
    report = {
        "generated_at": utc_now_iso(),
        "conveyor_summary": conveyor_sum,
        "calipers": rows,
        "turing_gold_vs_gold": gvg_rows,
        "certified_count": sum(1 for r in rows if r["status"] == "CERTIFIED"),
        "demoted_count": sum(1 for r in rows if r["status"] == "DEMOTED"),
    }

    md_lines = [
        "# TrueGauge Caliper Health Scorecard",
        "",
        f"- Generated at: `{report['generated_at']}`",
        f"- Conveyor corpus total: `{conveyor_sum['total_docs']}` docs (`sealed={conveyor_sum['by_pool']['sealed']}` / `eval={conveyor_sum['by_pool']['eval']}` / `calibrate={conveyor_sum['by_pool']['calibrate']}` / `retired={conveyor_sum['by_pool']['retired']}`)",
        f"- Quality tier breakdown: `high(1.0)={conveyor_sum['by_quality_tier']['high']}` / `medium(0.6)={conveyor_sum['by_quality_tier']['medium']}` / `low(0.25)={conveyor_sum['by_quality_tier']['low']}`",
        "",
        "## 1. Review Calipers (Weighted FPR, Defect Recall & Tier Discrimination)",
        "",
        "| Caliper | Status | Defect Recall | Errata Recall | Weighted FPR | High-Tier FPR / P0 | Medium FPR | Low FPR | Monotonic | Run ID |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for r in rows:
        pts = r.get("per_tier_stats") or {}
        m_fpr = pts.get("medium", {}).get("fpr")
        l_fpr = pts.get("low", {}).get("fpr")
        h_fpr = r.get("high_tier_fpr")
        h_p0 = r.get("high_tier_p0")
        fmt_pct = lambda v: f"{v*100:.1f}%" if isinstance(v, (int, float)) else "—"
        md_lines.append(
            f"| `{r['caliper']}` | **{r['status']}** | {fmt_pct(r['defect_recall'])} | {fmt_pct(r['errata_recall'])} "
            f"| {fmt_pct(r['weighted_clean_fpr'])} | {fmt_pct(h_fpr)} / {h_p0 if h_p0 is not None else '—'} "
            f"| {fmt_pct(m_fpr)} | {fmt_pct(l_fpr)} | {r['tier_monotonicity_ok'] if r['tier_monotonicity_ok'] is not None else '—'} | `{r['run_id']}` |"
        )
    if gvg_rows:
        md_lines += [
            "",
            "## 2. Turing Judge Gold-vs-Gold Anti-Bias Audit",
            "",
            "| Judge | Result | Pairs | Consistent False-AI | High-Conf False-AI | Shorter-Pick Rate | Carrier Shortcuts | Run ID |",
            "|---|---|---:|---:|---:|---:|---:|---|",
        ]
        for g in gvg_rows:
            fmt_pct = lambda v: f"{v*100:.1f}%" if isinstance(v, (int, float)) else "—"
            st_lbl = "PASS" if g["passed_gold_vs_gold"] else "BIAS_ALARM"
            md_lines.append(
                f"| `{g['judge']}` | **{st_lbl}** | {g['pairs']} | {fmt_pct(g['swap_consistent_rate'])} "
                f"| {fmt_pct(g['high_conf_false_ai_rate'])} | {fmt_pct(g['shorter_pick_rate'])} "
                f"| {g['carrier_shortcut_count']} | `{g['run_id']}` |"
            )

    len_rows = [r for r in rows if r.get("per_length_bucket_stats")]
    if len_rows:
        md_lines += [
            "",
            "## 3. Score Distribution Across 5 Length Buckets",
            "",
            "| Caliper | Ultra-Short (<500) | Short (500-999) | Medium (1000-2499) | Long (2500-4999) | Extra-Long (>=5000) | Tail Distortion |",
            "|---|---|---|---|---|---|---|",
        ]
        for r in len_rows:
            pl = r["per_length_bucket_stats"]

            def _fmt_lb(k: str) -> str:
                st = pl.get(k)
                if not st:
                    return "—"
                dr = f" / {st['avg_decision_readiness_1_5']}" if st.get("avg_decision_readiness_1_5") is not None else ""
                return f"{st['fp']}/{st['count']}({st['fpr']*100:.0f}%){dr}"

            alarm_s = "**ALARM**" if r.get("length_distortion_alarm") else "OK"
            md_lines.append(
                f"| `{r['caliper']}` | {_fmt_lb('ultra_short')} | {_fmt_lb('short')} | {_fmt_lb('medium')} "
                f"| {_fmt_lb('long')} | {_fmt_lb('extra_long')} | {alarm_s} |"
            )

    md_text = "\n".join(md_lines) + "\n"
    report["markdown"] = md_text
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        write_json(out_dir / "caliper_health.json", report)
        (out_dir / "caliper_health.md").write_text(md_text, encoding="utf-8")
    return report
