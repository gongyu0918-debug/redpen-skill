"""Read-only workflow status inspector & next-step wizard for RedPen."""
from __future__ import annotations

import json
from pathlib import Path
import shlex
from typing import Any

from calibrator import load_certified_reviewers
from common import (
    git_head_short,
    load_config,
    load_rubric,
    resolve_state_path,
    sidecar_dir_for_repo,
    state_dir_for_target,
)
from corpus_conveyor import summarize_conveyor
from reconstruct import summarize_reconstruct_runs, summarize_turing_runs
from watchlist import load_watchlist


def _pending_packets(state_dir: Path, cli_prefix: str) -> list[dict[str, Any]]:
    packets_root = state_dir / "packets"
    if not packets_root.is_dir():
        return []
    pending: list[dict[str, Any]] = []
    for pdir in sorted(packets_root.iterdir()):
        if not pdir.is_dir():
            continue
        idx_path = pdir / "packet_index.json"
        if not idx_path.is_file():
            continue
        try:
            idx = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        imp_path = pdir / "imported.json"
        if imp_path.is_file():
            try:
                imp = json.loads(imp_path.read_text(encoding="utf-8"))
                if imp.get("complete") is True:
                    continue
            except Exception:
                pass

        ptype = str(idx.get("packet_type") or "unknown")
        out_dir = str(idx.get("out_dir") or "<packet_dir>")
        q_out = shlex.quote(out_dir) if out_dir != "<packet_dir>" else out_dir
        if ptype.startswith("calibration_"):
            imp_cmd = (
                f"{cli_prefix} calibrate import --packet-dir {q_out} "
                f"--verdicts {shlex.quote(f'model_a@fam_a={out_dir}/cal_a_s1.json')}"
            )
        elif ptype == "audit":
            imp_cmd = (
                f"{cli_prefix} audit-import --packet-dir {q_out} "
                f"--checklist-verdicts {shlex.quote(f'model_a@fam_a={out_dir}/chk_a_s1.json')} "
                f"--open-verdicts {shlex.quote(f'model_b@fam_b={out_dir}/open_b_s1.json')} --require-certified --writer-view"
            )
        elif ptype == "extract":
            imp_cmd = (
                f"{cli_prefix} reconstruct extract-import --packet-dir {q_out} "
                f"--briefs-json {shlex.quote(f'{out_dir}/briefs_s1.json')}"
            )
        elif ptype == "ab":
            imp_cmd = (
                f"{cli_prefix} reconstruct ab-import --packet-dir {q_out} "
                f"--verdicts {shlex.quote(f'model_a@fam_a={out_dir}/ab_a_s1.json')} --writer-view"
            )
        elif ptype == "turing":
            imp_cmd = (
                f"{cli_prefix} reconstruct turing-import --packet-dir {q_out} "
                f"--verdicts {shlex.quote(f'model_a@fam_a={out_dir}/turing_a_s1.json')} --writer-view"
            )
        elif ptype == "gvg":
            imp_cmd = (
                f"{cli_prefix} reconstruct gvg-import --packet-dir {q_out} "
                f"--verdicts {shlex.quote(f'model_a@fam_a={out_dir}/gvg_a_s1.json')}"
            )
        else:
            imp_cmd = f"{cli_prefix} status --markdown"

        pending.append(
            {
                "packet_id": str(idx.get("packet_id") or pdir.name),
                "packet_type": ptype,
                "created_at": idx.get("created_at"),
                "out_dir": out_dir,
                "item_count": int(idx.get("item_count") or 0),
                "shard_count": int(idx.get("shard_count") or 1),
                "import_command": imp_cmd,
            }
        )
    pending.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return pending


def _gvg_passed_judges(state_dir: Path) -> list[str]:
    """Return judges whose LATEST Gold-vs-Gold run passed (matching caliper_health.py semantics)."""
    runs_dir = state_dir / "runs"
    if not runs_dir.is_dir():
        return []
    latest_by_judge: dict[str, bool] = {}
    gvg_files = sorted(runs_dir.glob("*/gold_vs_gold_summary.json"), key=lambda p: p.stat().st_mtime)
    for p in gvg_files:
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            for jid, info in (obj.get("per_judge") or {}).items():
                latest_by_judge[str(jid)] = bool(info.get("passed_gold_vs_gold"))
        except Exception:
            continue
    return sorted(jid for jid, ok in latest_by_judge.items() if ok)


def build_status_report(
    target_repo: Path,
    *,
    config_path: Path | None = None,
    cli_script: Path | None = None,
) -> dict[str, Any]:
    """Build a strictly read-only workflow status snapshot with exact copy-paste next commands."""
    target = target_repo.expanduser().resolve()
    cli_str = shlex.quote(str(cli_script)) if cli_script else "<SKILL_DIR>/scripts/redpen.py"
    cli_prefix = f"python3 {cli_str} --target {shlex.quote(str(target))}"

    state_dir = state_dir_for_target(target, config_path=config_path)
    cfg_file = state_dir / "config.json"
    if not cfg_file.is_file():
        expected_sidecar = sidecar_dir_for_repo(target)
        return {
            "initialized": False,
            "stage": "UNINITIALIZED",
            "skill_name": target.name,
            "target_repo": str(target),
            "git_head": git_head_short(target),
            "expected_sidecar_dir": str(expected_sidecar),
            "blockers": [
                "No RedPen profile exists for this target skill yet.",
                "Before using RedPen to evolve rules, initialize the profile, clean & tier real domain documents plus dirty/errata counter-examples, and certify your reviewers.",
            ],
            "next_commands": [
                {
                    "track": "step_1_init",
                    "title": "Initialize external sidecar profile & starter domain rubric",
                    "command": f"{cli_prefix} init --domain general_writing",
                },
                {
                    "track": "step_2_corpus",
                    "title": "Ingest cleaned authoritative real docs + dirty/errata counter-examples for ruler calibration",
                    "command": f"{cli_prefix} conveyor ingest --doc-id HIGH_01 --title \"...\" --file real_high.txt --tier high --genre report --pool sealed",
                },
            ],
        }

    cfg = load_config(target, config_path=config_path)
    state_dir = Path(cfg["_state_dir"])
    rubric = load_rubric(target, cfg)
    wl = load_watchlist(state_dir / "watchlist.json")
    wl_counts: dict[str, int] = {}
    wl_ready_ids: list[str] = []
    for fid, item in sorted((wl.get("items") or {}).items()):
        st = str(item.get("status") or "UNKNOWN")
        wl_counts[st] = wl_counts.get(st, 0) + 1
        if st == "READY_TO_PROMOTE":
            wl_ready_ids.append(fid)

    runs_dir = state_dir / "runs"
    runs = sorted(p.name for p in runs_dir.iterdir() if p.is_dir()) if runs_dir.is_dir() else []
    cal_rel = (cfg.get("external_anchors") or {}).get("calibration_ground_truth") or ""
    cal_count = 0
    cal_splits: dict[str, int] = {}
    if cal_rel:
        cp = resolve_state_path(target, state_dir, cal_rel)
        if cp.is_file():
            try:
                cdata = json.loads(cp.read_text(encoding="utf-8"))
                cal_count = len(cdata)
                for c in cdata:
                    sp = str(c.get("split") or "unsplit")
                    cal_splits[sp] = cal_splits.get(sp, 0) + 1
            except Exception:
                pass

    rec_rel = (cfg.get("external_anchors") or {}).get("reconstruct_ledger") or ".redpen/anchors/reconstruct_runs.jsonl"
    rec_sum = summarize_reconstruct_runs(resolve_state_path(target, state_dir, rec_rel))
    tur_rel = (cfg.get("external_anchors") or {}).get("turing_ledger") or ".redpen/anchors/turing_runs.jsonl"
    tur_sum = summarize_turing_runs(resolve_state_path(target, state_dir, tur_rel))

    cert_reg = load_certified_reviewers(state_dir).get("reviewers") or {}
    cert_summary: dict[str, Any] = {}
    certified_checklist = 0
    certified_open = 0
    for k, v in sorted(cert_reg.items()):
        passed = bool(v.get("passed_gate"))
        mode = str(v.get("mode") or ("open" if k.endswith("_open") else "checklist"))
        if passed:
            if mode == "open":
                certified_open += 1
            else:
                certified_checklist += 1
        cert_summary[k] = {
            "mode": mode,
            "passed_gate": passed,
            "coverage": v.get("coverage_rate"),
            "recall": v.get("defect_recall"),
            "fpr": v.get("clean_control_fpr"),
            "clean_p0": v.get("clean_control_p0_cases"),
        }

    conv = summarize_conveyor(state_dir)
    cal_pool_n = int((conv.get("by_pool") or {}).get("calibrate", 0))
    errata_total = int((conv.get("by_source_kind") or {}).get("official_errata", 0))
    cal_errata = 0
    cal_clean = 0
    conv_idx = state_dir / "conveyor" / "index.json"
    if conv_idx.is_file():
        try:
            docs_map = json.loads(conv_idx.read_text(encoding="utf-8")).get("docs") or {}
            for d in docs_map.values():
                if d.get("pool") == "calibrate":
                    if d.get("source_kind") == "official_errata":
                        cal_errata += 1
                    else:
                        cal_clean += 1
        except Exception:
            pass

    holdout_path = state_dir / "datasets" / "holdout.json"
    drafts_path = state_dir / "datasets" / "drafts.json"
    holdout_cases = 0
    drafts_cases = 0
    if holdout_path.is_file():
        try:
            holdout_cases = len(json.loads(holdout_path.read_text(encoding="utf-8")).get("docs") or [])
        except Exception:
            pass
    if drafts_path.is_file():
        try:
            d_obj = json.loads(drafts_path.read_text(encoding="utf-8"))
            drafts_cases = len(d_obj) if isinstance(d_obj, dict) else 0
        except Exception:
            pass

    pending = _pending_packets(state_dir, cli_prefix)
    gvg_passed = _gvg_passed_judges(state_dir)

    blockers: list[str] = []
    next_commands: list[dict[str, str]] = []

    if pending:
        stage = "PENDING_PACKET"
        for pkt in pending[:3]:
            next_commands.append(
                {
                    "track": "resume_pending",
                    "title": f"Finish importing pending {pkt['packet_type']} packet ({pkt['packet_id']}, {pkt['item_count']} items / {pkt['shard_count']} shards)",
                    "command": pkt["import_command"],
                }
            )
    elif (certified_checklist + certified_open) > 0:
        stage = "READY_FOR_SANDBOX_LOOP"
        if not gvg_passed:
            blockers.append("Gold-vs-Gold real-vs-real anti-bias check has not passed yet.")
            next_commands.append(
                {
                    "track": "outer_loop_health",
                    "title": "Run Gold-vs-Gold anti-bias check and inspect Caliper Health Scorecard",
                    "command": f"{cli_prefix} reconstruct gvg-export --pools calibrate --max-pairs 6 --shard-size 4 --out-dir /tmp/redpen_gvg",
                }
            )
        if holdout_cases == 0:
            next_commands.append(
                {
                    "track": "inner_loop_sandbox",
                    "title": "Create isolated temporary sandbox and extract dirty briefs from real docs",
                    "command": f"{cli_prefix} sandbox create --baseline HEAD --out-dir /tmp/redpen_sandbox",
                }
            )
        elif drafts_cases == 0:
            next_commands.append(
                {
                    "track": "inner_loop_sandbox",
                    "title": f"Export {holdout_cases} per-case blind briefs for 1-case-per-session sandbox drafting",
                    "command": f"{cli_prefix} reconstruct draft-export --dataset {shlex.quote(str(holdout_path))} --out-dir /tmp/redpen_draft",
                }
            )
        else:
            next_commands.append(
                {
                    "track": "inner_loop_sandbox",
                    "title": f"Run sharded dual-channel blind audit on {drafts_cases} drafted cases",
                    "command": f"{cli_prefix} audit-export --drafts-json {shlex.quote(str(drafts_path))} --dataset {shlex.quote(str(holdout_path))} --shard-size 5 --out-dir /tmp/redpen_audit",
                }
            )
            next_commands.append(
                {
                    "track": "inner_loop_sandbox",
                    "title": "Run Paired Turing and AB/BA comparison before promoting sandbox edits",
                    "command": f"{cli_prefix} reconstruct ab-export --dataset {shlex.quote(str(holdout_path))} --drafts-json {shlex.quote(str(drafts_path))} --shard-size 4 --out-dir /tmp/redpen_ab",
                }
            )
        next_commands.append(
            {
                "track": "outer_loop_health",
                "title": "Print unified Caliper Health Scorecard",
                "command": f"{cli_prefix} caliper-health --markdown",
            }
        )
    elif cal_clean < 1 or cal_errata < 1:
        stage = "NEEDS_CALIBRATION_CORPUS"
        if cal_clean < 1:
            blockers.append("No cleaned authoritative real documents in the `calibrate` pool yet.")
        if cal_errata < 1:
            blockers.append("No dirty/counter-example or official errata case (`--source-kind official_errata`) in the `calibrate` pool yet — required to verify defect recall.")
        next_commands.append(
            {
                "track": "step_2_corpus_clean",
                "title": "Ingest cleaned authoritative real documents into the 4-pool conveyor",
                "command": f"{cli_prefix} conveyor ingest --doc-id HIGH_01 --title \"...\" --file real_high.txt --tier high --genre report --pool sealed",
            }
        )
        next_commands.append(
            {
                "track": "step_2_corpus_counterexample",
                "title": "Ingest frozen official errata or objective defect counter-examples (never label Skill drafts as AI)",
                "command": f"{cli_prefix} conveyor ingest --doc-id ERR_01 --title \"...\" --file errata_or_defect.txt --tier high --genre report --source-kind official_errata --pool sealed --errata-json '{{\"expected_verdict\":\"FAIL\",\"expected_rubric_ids\":[\"R1.1\"],\"error_summary\":\"...\"}}'",
            }
        )
    else:
        stage = "NEEDS_CALIBRATION"
        blockers.append("No host reviewer has passed `val` calibration yet (real authoritative docs must pass with low AI signal; frozen counter-examples must fail).")
        cal_val_path = state_dir / "calibration" / "ground_truth_val.json"
        q_cal_val = shlex.quote(str(cal_val_path))
        if not cal_val_path.is_file():
            next_commands.append(
                {
                    "track": "step_3_calibrate",
                    "title": "Export disjoint stratified `val` calibration split",
                    "command": f"{cli_prefix} conveyor export-calibration --split val --out {q_cal_val}",
                }
            )
        next_commands.append(
            {
                "track": "step_3_calibrate",
                "title": "Export sharded blind checklist calibration packet",
                "command": f"{cli_prefix} calibrate export --split val --mode checklist --ground-truth {q_cal_val} --shard-size 5 --out-dir /tmp/redpen_cal_chk",
            }
        )
        next_commands.append(
            {
                "track": "step_3_calibrate",
                "title": "Export sharded adversarial open (`strict_recipient`) calibration packet",
                "command": f"{cli_prefix} calibrate export --split val --mode open --open-persona strict_recipient --ground-truth {q_cal_val} --shard-size 5 --out-dir /tmp/redpen_cal_open",
            }
        )

    if wl_ready_ids:
        next_commands.append(
            {
                "track": "governance",
                "title": f"{len(wl_ready_ids)} watchlist finding(s) ready to promote ({', '.join(wl_ready_ids[:3])})",
                "command": f"{cli_prefix} watchlist list --ready",
            }
        )

    return {
        "initialized": True,
        "stage": stage,
        "skill_name": cfg["skill_name"],
        "domain": cfg.get("domain"),
        "storage_mode": cfg.get("_storage_mode"),
        "state_dir": str(state_dir),
        "target_repo": str(target),
        "git_head": git_head_short(target),
        "rubric_version": rubric.get("rubric_version"),
        "rubric_items": len(rubric.get("items") or []),
        "calibration_cases": cal_count,
        "calibration_splits": cal_splits,
        "certified_reviewers": cert_summary,
        "certified_counts": {"checklist": certified_checklist, "open": certified_open},
        "gvg_passed_judges": gvg_passed,
        "watchlist_counts": wl_counts,
        "watchlist_ready_ids": wl_ready_ids,
        "conveyor": conv,
        "calibrate_pool_breakdown": {"total": cal_pool_n, "clean": cal_clean, "official_errata": cal_errata, "total_errata_all_pools": errata_total},
        "datasets": {"holdout_cases": holdout_cases, "drafts_cases": drafts_cases},
        "pending_packets": pending,
        "reconstruct_runs": rec_sum["total_runs"],
        "latest_reconstruct": rec_sum["latest"],
        "turing_runs": tur_sum["total_runs"],
        "latest_turing": tur_sum["latest"],
        "recorded_runs": len(runs),
        "latest_runs": runs[-5:],
        "blockers": blockers,
        "next_commands": next_commands,
    }


def render_status_markdown(report: dict[str, Any]) -> str:
    """Render a compact, copy-paste-ready Markdown status checklist for users and host agents."""
    lines = [
        f"# RedPen Status — `{report.get('skill_name')}`",
        "",
        f"- **Stage**: `{report.get('stage')}`",
        f"- **Target**: `{report.get('target_repo')}` (HEAD `{report.get('git_head')}`)",
    ]
    if not report.get("initialized"):
        lines.append(f"- **Initialized**: No (sidecar will be created at `{report.get('expected_sidecar_dir')}`)")
    else:
        c = report.get("certified_counts") or {}
        cb = report.get("calibrate_pool_breakdown") or {}
        ds = report.get("datasets") or {}
        lines.extend(
            [
                f"- **Domain / Rubric**: `{report.get('domain')}` · `{report.get('rubric_version')}` ({report.get('rubric_items')} clauses)",
                f"- **State Dir**: `{report.get('state_dir')}` (`{report.get('storage_mode')}`)",
                f"- **Calibrate Pool**: {cb.get('clean', 0)} authoritative clean + {cb.get('official_errata', 0)} counter-examples/errata (total {cb.get('total', 0)})",
                f"- **Certified Calipers**: checklist={c.get('checklist', 0)}, adversarial_open={c.get('open', 0)} | GVG passed: {len(report.get('gvg_passed_judges') or [])}",
                f"- **Datasets**: holdout={ds.get('holdout_cases', 0)}, drafts={ds.get('drafts_cases', 0)}",
                f"- **Watchlist**: {report.get('watchlist_counts') or {}} (ready: {len(report.get('watchlist_ready_ids') or [])})",
            ]
        )

    pending = report.get("pending_packets") or []
    if pending:
        lines.extend(["", "## Pending Packets (Finish Importing First)"])
        for p in pending:
            lines.append(
                f"- `{p['packet_id']}` (`{p['packet_type']}`, {p['item_count']} items / {p['shard_count']} shards) -> `{p['out_dir']}`"
            )

    blockers = report.get("blockers") or []
    if blockers:
        lines.extend(["", "## Blockers"])
        for b in blockers:
            lines.append(f"- {b}")

    nxt = report.get("next_commands") or []
    if nxt:
        lines.extend(["", "## Recommended Next Commands"])
        for i, item in enumerate(nxt, 1):
            lines.append(f"{i}. **{item['title']}** (`{item['track']}`):")
            lines.append("```bash")
            lines.append(item["command"])
            lines.append("```")
    return "\n".join(lines) + "\n"
