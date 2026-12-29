"""Unified Outer-Loop Caliper Health Scorecard (combines weighted FPR, errata recall, gold-vs-gold bias & certifications)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from anchor_diff import summarize_human_surplus
from calibrator import evaluate_active_certifications
from common import run_timestamp_key, utc_now_iso, write_json
from corpus_conveyor import summarize_conveyor


def build_caliper_health_report(
    state_dir: Path,
    *,
    rubric_version: str = "",
    open_persona: str = "",
    governance: dict[str, Any] | None = None,
    calibration_files: list[Path] | None = None,
    gold_vs_gold_files: list[Path] | None = None,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Build pass/demoted caliper health table aligned strictly with active certification eligibility."""
    runs_dir = state_dir / "runs"
    conveyor_sum = summarize_conveyor(state_dir)
    active_certs = evaluate_active_certifications(
        state_dir,
        rubric_version=rubric_version,
        open_persona=open_persona,
        governance=governance,
    )

    cal_paths: list[Path] = list(calibration_files or [])
    if not cal_paths and runs_dir.is_dir():
        for p in sorted(runs_dir.glob("*/calibration_summary_*.json"), key=lambda x: (run_timestamp_key(x.parent), x.stat().st_mtime)):
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                if obj.get("split") == "val":
                    cal_paths.append(p)
            except Exception:
                continue

    def _gvg_sort_key(p: Path) -> tuple[int, str, float]:
        try:
            o = json.loads(p.read_text(encoding="utf-8"))
            pns = int(o.get("packet_created_at_ns") or 0)
        except Exception:
            pns = 0
        return (pns, run_timestamp_key(p.parent), p.stat().st_mtime)

    raw_gvg_paths: list[Path] = list(gold_vs_gold_files or [])
    if not raw_gvg_paths and runs_dir.is_dir():
        raw_gvg_paths = list(runs_dir.glob("*/gold_vs_gold_summary.json"))
    gvg_paths = sorted(raw_gvg_paths, key=_gvg_sort_key)

    latest_cal: dict[str, dict[str, Any]] = {}
    for cp in cal_paths:
        try:
            obj = json.loads(cp.read_text(encoding="utf-8"))
            mode = str(obj.get("mode") or "checklist")
            run_id = str(obj.get("run_id") or cp.parent.name)
            rep = obj.get("calibration_report") or {}
            # Infer rubric_version from verdicts file if not stored directly in summary
            sum_rv = str(obj.get("rubric_version") or "")
            if not sum_rv:
                vf = cp.parent / ("verdicts.jsonl" if mode == "checklist" else "open_verdicts.jsonl")
                if vf.is_file():
                    first_ln = vf.read_text(encoding="utf-8", errors="ignore").splitlines()
                    if first_ln:
                        try:
                            sum_rv = str(json.loads(first_ln[0]).get("rubric_version") or "")
                        except Exception:
                            pass
            for rev_id, st in (rep.get("per_reviewer") or {}).items():
                alias = rev_id[: -(len(mode) + 1)] if rev_id.endswith(f"_{mode}") else rev_id
                key = f"{alias}:{mode}"
                latest_cal[key] = {
                    "key": key,
                    "model": alias,
                    "mode": mode,
                    "rubric_version": sum_rv or None,
                    "run_id": run_id,
                    "evaluated_cases": st.get("evaluated_cases"),
                    "expected_cases": st.get("expected_cases"),
                    "coverage_rate": st.get("coverage_rate"),
                    "defect_recall": st.get("defect_recall"),
                    "defect_localization_recall": st.get("defect_localization_recall"),
                    "errata_recall": st.get("errata_recall"),
                    "hard_human_miss_recall": st.get("hard_human_miss_recall"),
                    "clean_redpen_churn_rate": st.get("clean_redpen_churn_rate"),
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
                ep = st.get("evaluated_pairs")
                xp = st.get("expected_pairs")
                eval_ok = isinstance(ep, int) and not isinstance(ep, bool) and ep >= 2
                exp_ok = True if xp is None else (isinstance(xp, int) and not isinstance(xp, bool) and xp >= 2 and ep == xp)
                gvg_ok = (st.get("passed_gold_vs_gold") is True) and eval_ok and exp_ok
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
                    "passed_gold_vs_gold": gvg_ok,
                }
        except Exception:
            continue

    # Overlay authoritative append-only GVG qualification history so run-ID overwrite cannot resurrect a failed judge!
    if not gold_vs_gold_files:
        from reconstruct import _latest_gvg_results

        auth_gvg = _latest_gvg_results(state_dir)
        for j, ok_val in auth_gvg.items():
            if j in latest_gvg:
                latest_gvg[j]["passed_gold_vs_gold"] = bool(ok_val)
            else:
                latest_gvg[j] = {
                    "judge": j,
                    "run_id": "<history>",
                    "pairs": None,
                    "swap_consistent_rate": None,
                    "high_conf_false_ai_rate": None,
                    "shorter_pick_rate": None,
                    "carrier_shortcut_count": None,
                    "unsure_carrier_mismatch_count": 0,
                    "length_bias_alarm": None,
                    "passed_gold_vs_gold": bool(ok_val),
                }

    rows: list[dict[str, Any]] = []
    historical_rows: list[dict[str, Any]] = []
    for key in sorted(set(latest_cal) | set(active_certs)):
        reg = active_certs.get(key)
        c = latest_cal.get(key)
        if reg is not None:
            # Certified registry evaluated through the single authoritative eligibility function (literal parity with status!)
            status = reg["status"]
            row = {
                "caliper": key,
                "model": reg["model_alias"],
                "mode": reg["mode"],
                "rubric_version": reg.get("rubric_version"),
                "run_id": reg.get("run_id"),
                "status": status,
                "eligible": reg["eligible"],
                "ineligibility_reasons": reg["reasons"],
                "coverage_rate": reg.get("coverage_rate"),
                "defect_recall": reg.get("defect_recall"),
                "defect_localization_recall": reg.get("defect_localization_recall"),
                "errata_recall": reg.get("errata_recall") if reg.get("errata_recall") is not None else (c or {}).get("errata_recall"),
                "hard_human_miss_recall": reg.get("hard_human_miss_recall") if reg.get("hard_human_miss_recall") is not None else (c or {}).get("hard_human_miss_recall"),
                "clean_redpen_churn_rate": reg.get("clean_redpen_churn_rate") if reg.get("clean_redpen_churn_rate") is not None else (c or {}).get("clean_redpen_churn_rate"),
                "weighted_clean_fpr": reg.get("weighted_clean_fpr"),
                "high_tier_fpr": reg.get("high_tier_fpr") if reg.get("high_tier_fpr") is not None else (c or {}).get("high_tier_fpr"),
                "high_tier_p0": reg.get("high_tier_p0_cases"),
                "per_tier_stats": reg.get("per_tier_stats") or (c or {}).get("per_tier_stats") or {},
                "per_length_bucket_stats": reg.get("per_length_bucket_stats") or (c or {}).get("per_length_bucket_stats") or {},
                "length_distortion_alarm": bool(reg.get("length_distortion_alarm") or (c or {}).get("length_distortion_alarm", False)),
                "length_distortion_reasons": reg.get("length_distortion_reasons") or (c or {}).get("length_distortion_reasons") or [],
                "tier_monotonicity_ok": reg.get("tier_monotonicity_ok") if reg.get("tier_monotonicity_ok") is not None else (c or {}).get("tier_monotonicity_ok"),
            }
            rows.append(row)
        elif c is not None:
            # Historical run not in active certified registry — NEVER falsely advertise as CERTIFIED!
            c_rv = c.get("rubric_version")
            is_stale = bool(rubric_version and c_rv and c_rv != rubric_version)
            st_lbl = "STALE_RUBRIC" if is_stale else "UNREGISTERED_HISTORICAL"
            historical_rows.append(
                {
                    "caliper": key,
                    "model": c["model"],
                    "mode": c["mode"],
                    "rubric_version": c_rv,
                    "run_id": c["run_id"],
                    "status": st_lbl,
                    "eligible": False,
                    "ineligibility_reasons": [
                        f"Not present in active certified_reviewers.json (run rubric={c_rv or 'unknown'}, active={rubric_version or 'unspecified'})"
                    ],
                    "coverage_rate": c.get("coverage_rate"),
                    "defect_recall": c.get("defect_recall"),
                    "errata_recall": c.get("errata_recall"),
                    "weighted_clean_fpr": c.get("weighted_clean_fpr"),
                    "high_tier_fpr": c.get("high_tier_fpr"),
                    "high_tier_p0": c.get("high_tier_p0_cases"),
                    "per_tier_stats": c.get("per_tier_stats") or {},
                    "per_length_bucket_stats": c.get("per_length_bucket_stats") or {},
                    "length_distortion_alarm": bool(c.get("length_distortion_alarm", False)),
                    "length_distortion_reasons": c.get("length_distortion_reasons") or [],
                    "tier_monotonicity_ok": c.get("tier_monotonicity_ok"),
                }
            )

    gvg_rows = list(latest_gvg.values())
    human_surplus_sum = summarize_human_surplus(state_dir / "anchors" / "human_surplus.jsonl")
    report = {
        "generated_at": utc_now_iso(),
        "active_rubric_version": rubric_version or None,
        "conveyor_summary": conveyor_sum,
        "calipers": rows,
        "historical_unregistered_calipers": historical_rows,
        "turing_gold_vs_gold": gvg_rows,
        "human_surplus": human_surplus_sum,
        "certified_count": sum(1 for r in rows if r["status"] == "CERTIFIED"),
        "demoted_count": sum(1 for r in rows if r["status"] != "CERTIFIED"),
    }

    md_lines = [
        "# RedPen Caliper Health Scorecard",
        "",
        f"- Generated at: `{report['generated_at']}`",
        f"- Active rubric version: `{rubric_version or 'unspecified'}`",
        f"- Conveyor corpus total: `{conveyor_sum['total_docs']}` docs (`sealed={conveyor_sum['by_pool']['sealed']}` / `eval={conveyor_sum['by_pool']['eval']}` / `calibrate={conveyor_sum['by_pool']['calibrate']}` / `retired={conveyor_sum['by_pool']['retired']}`)",
        f"- Quality tier breakdown: `high(1.0)={conveyor_sum['by_quality_tier']['high']}` / `medium(0.6)={conveyor_sum['by_quality_tier']['medium']}` / `low(0.25)={conveyor_sum['by_quality_tier']['low']}`",
        "",
        "## 1. Review Calipers (Weighted FPR, Easy/Hard-Miss Recall, RedPen Churn & Eligibility)",
        "",
        "| Caliper | Status | Rubric | Coverage | Defect Recall | Errata Recall | Hard-Miss Recall | Clean RedPen Churn | Weighted FPR | High-Tier FPR / P0 | Run ID |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        h_fpr = r.get("high_tier_fpr")
        h_p0 = r.get("high_tier_p0")
        fmt_pct = lambda v: f"{v*100:.1f}%" if isinstance(v, (int, float)) else "—"
        md_lines.append(
            f"| `{r['caliper']}` | **{r['status']}** | `{r.get('rubric_version') or '—'}` | {fmt_pct(r.get('coverage_rate'))} "
            f"| {fmt_pct(r['defect_recall'])} | {fmt_pct(r['errata_recall'])} | {fmt_pct(r.get('hard_human_miss_recall'))} "
            f"| {fmt_pct(r.get('clean_redpen_churn_rate'))} | {fmt_pct(r['weighted_clean_fpr'])} "
            f"| {fmt_pct(h_fpr)} / {h_p0 if h_p0 is not None else '—'} | `{r['run_id']}` |"
        )
    if historical_rows:
        md_lines += [
            "",
            "### Historical / Unregistered Runs (Not Eligible for Active Production Enforcement)",
            "",
            "| Caliper | Status | Rubric | Defect Recall | Weighted FPR | Run ID |",
            "|---|---|---|---:|---:|---|",
        ]
        for hr in historical_rows:
            fmt_pct = lambda v: f"{v*100:.1f}%" if isinstance(v, (int, float)) else "—"
            md_lines.append(
                f"| `{hr['caliper']}` | **{hr['status']}** | `{hr.get('rubric_version') or '—'}` "
                f"| {fmt_pct(hr['defect_recall'])} | {fmt_pct(hr['weighted_clean_fpr'])} | `{hr['run_id']}` |"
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

    if human_surplus_sum.get("total_rounds", 0) > 0:
        hs_lat = human_surplus_sum["latest"]
        md_lines += [
            "",
            "## 4. Human Surplus Findings Trend (Issues Human Caught That Strict Reviewer Missed; Target -> 0)",
            "",
            f"- Recorded rounds: `{human_surplus_sum['total_rounds']}` | Trend: **`{human_surplus_sum['trend']}`** | Avg surplus: `{human_surplus_sum['avg_human_surplus']}` | Latest (`{hs_lat['run_id']}`): human=`{hs_lat['human_found']}`, machine overlap=`{hs_lat['overlap_found']}`, **surplus=`{hs_lat['human_surplus_findings']}`** (capture=`{hs_lat['machine_capture_of_human_rate']*100:.1f}%`)",
        ]

    md_text = "\n".join(md_lines) + "\n"
    report["markdown"] = md_text
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        write_json(out_dir / "caliper_health.json", report)
        (out_dir / "caliper_health.md").write_text(md_text, encoding="utf-8")
    return report
