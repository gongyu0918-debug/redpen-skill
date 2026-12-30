"""Unified Outer-Loop Caliper Health Scorecard (combines weighted FPR, errata recall, gold-vs-gold bias & certifications)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from anchor_diff import summarize_human_edits, summarize_human_surplus
from calibrator import evaluate_active_certifications
from common import DEFAULT_GOVERNANCE, is_calibration_run_dir, load_jsonl, run_timestamp_key, utc_now_iso, write_json
from corpus_conveyor import summarize_conveyor
from ledger import NON_REAL_CARRIERS
from watchlist import load_watchlist


def _compute_open_prose_and_signoff(audit_dir: Path, audit_obj: dict[str, Any]) -> tuple[float | None, float | None]:
    """Compute (open_prose_pass_rate, clean_signoff_rate), stripping legacy OPEN_UX_LATENCY from historical runs."""
    fg = audit_obj.get("floor_gate") or {}
    sr = audit_obj.get("strict_recipient_summary") or {}
    prose_pass = fg.get("open_prose_pass_rate") if isinstance(fg.get("open_prose_pass_rate"), (int, float)) else None
    clean_signoff = (
        fg.get("clean_signoff_rate")
        if isinstance(fg.get("clean_signoff_rate"), (int, float))
        else (sr.get("clean_signoff_rate") if isinstance(sr.get("clean_signoff_rate"), (int, float)) else None)
    )
    if prose_pass is not None and clean_signoff is not None:
        return float(prose_pass), float(clean_signoff)
    opn_p = audit_dir / "open_verdicts.jsonl"
    if opn_p.is_file():
        try:
            rows = load_jsonl(opn_p)
            if rows:
                passed = 0
                all_cids: set[str] = set()
                dirty_cids: set[str] = set()
                for r in rows:
                    cid = str(r.get("case_id") or "")
                    if cid:
                        all_cids.add(cid)
                    prose_p01 = [
                        f
                        for f in (r.get("findings") or [])
                        if f.get("recommended_carrier") not in NON_REAL_CARRIERS
                        and f.get("severity") in ("P0", "P1")
                        and f.get("rubric_id") != "OPEN_UX_LATENCY"
                        and f.get("failure_mode_id") != "excessive_draft_latency"
                    ]
                    if not prose_p01:
                        passed += 1
                    elif cid:
                        dirty_cids.add(cid)
                    if (r.get("redpen_edits") or []) and cid:
                        dirty_cids.add(cid)
                if prose_pass is None:
                    prose_pass = round(passed / len(rows), 4)
                if clean_signoff is None and all_cids:
                    clean_signoff = round(len(all_cids - dirty_cids) / len(all_cids), 4)
                return prose_pass, clean_signoff
        except Exception:
            pass
    if prose_pass is None and isinstance(fg.get("open_pass_rate"), (int, float)):
        prose_pass = float(fg["open_pass_rate"])
    return prose_pass, clean_signoff


def detect_outer_loop_triggers(
    state_dir: Path,
    *,
    active_certs: dict[str, dict[str, Any]] | None = None,
    conveyor_sum: dict[str, Any] | None = None,
    governance: dict[str, Any] | None = None,
    rubric_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Detect cross-loop health signals that require re-engaging Outer-Loop calibration/evolution."""
    from reconstruct import summarize_turing_runs

    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)
    scissor_pass_thr = float(gov.get("outer_loop_scissor_pass_rate", 0.90))
    scissor_turing_max = float(gov.get("outer_loop_scissor_turing_max", 0.25))
    wl_ready_thr = int(gov.get("outer_loop_watchlist_ready_threshold", 3))
    min_sealed = int(gov.get("outer_loop_min_sealed_docs", 6))

    conv = conveyor_sum if conveyor_sum is not None else summarize_conveyor(state_dir)
    certs = active_certs if active_certs is not None else {}

    # 1. Latest non-calibration audit run
    latest_audit: dict[str, Any] | None = None
    runs_dir = state_dir / "runs"
    if runs_dir.is_dir():
        audit_files = [
            p
            for p in runs_dir.glob("*/draft_audit_summary.json")
            if not is_calibration_run_dir(p.parent)
        ]
        audit_files.sort(key=lambda p: (run_timestamp_key(p.parent), p.stat().st_mtime))
        if audit_files:
            ap = audit_files[-1]
            try:
                ao = json.loads(ap.read_text(encoding="utf-8"))
                sr = ao.get("strict_recipient_summary") or {}
                fg = ao.get("floor_gate") or {}
                ls = ao.get("ledger_summary") or {}
                prose_pass, clean_signoff = _compute_open_prose_and_signoff(ap.parent, ao)
                latest_audit = {
                    "run_id": str(ao.get("run_id") or ap.parent.name),
                    "recorded_at": str(ao.get("recorded_at") or run_timestamp_key(ap.parent)),
                    "draft_count": int(ao.get("draft_count") or 0),
                    "checklist_non_pass_rate": ls.get("non_pass_rate"),
                    "open_prose_pass_rate": prose_pass,
                    "clean_signoff_rate": clean_signoff,
                    "open_redpen_cases": int(sr.get("open_redpen_cases") or 0),
                    "open_redpen_edits": int(sr.get("open_redpen_edits") or 0),
                }
            except Exception:
                latest_audit = None

    # 2. Latest Turing run
    latest_turing: dict[str, Any] | None = None
    tur_sum = summarize_turing_runs(state_dir / "anchors" / "turing_runs.jsonl")
    if isinstance(tur_sum.get("latest"), dict):
        lt = tur_sum["latest"]
        latest_turing = {
            "run_id": str(lt.get("run_id") or ""),
            "recorded_at": str(lt.get("recorded_at") or ""),
            "turing_fool_rate": lt.get("turing_fool_rate"),
            "pair_count": int(lt.get("pair_count") or 0),
            "fresh_pair_count": lt.get("fresh_pair_count"),
        }
    elif runs_dir.is_dir():
        t_files = sorted(runs_dir.glob("*/turing_summary.json"), key=lambda p: (run_timestamp_key(p.parent), p.stat().st_mtime))
        if t_files:
            tp = t_files[-1]
            try:
                to = json.loads(tp.read_text(encoding="utf-8"))
                pr = to.get("primary") or {}
                latest_turing = {
                    "run_id": str(to.get("run_id") or tp.parent.name),
                    "recorded_at": str(to.get("recorded_at") or run_timestamp_key(tp.parent)),
                    "turing_fool_rate": pr.get("turing_fool_rate"),
                    "pair_count": int(to.get("pair_count") or 0),
                    "fresh_pair_count": to.get("fresh_pair_count"),
                }
            except Exception:
                latest_turing = None

    # 3. Latest eligible open certification timestamp & hard_human_miss status
    eligible_open_certs = [v for v in certs.values() if v.get("mode") == "open" and v.get("eligible")]
    latest_open_cal_at = max(
        (str(v.get("certified_at") or "") for v in eligible_open_certs),
        default="",
    )

    # 4. Conveyor calibrate human_miss count & sealed pool count
    cal_human_miss = 0
    conv_idx = state_dir / "conveyor" / "index.json"
    if conv_idx.is_file():
        try:
            docs_map = json.loads(conv_idx.read_text(encoding="utf-8")).get("docs") or {}
            cal_human_miss = sum(
                1 for d in docs_map.values() if d.get("pool") == "calibrate" and d.get("source_kind") == "human_miss"
            )
        except Exception:
            pass
    sealed_docs = int((conv.get("by_pool") or {}).get("sealed", 0))

    # 5. Watchlist out-of-rubric READY backlog
    wl = load_watchlist(state_dir / "watchlist.json")
    out_of_rubric_ready: list[str] = []
    for fid, item in sorted((wl.get("items") or {}).items()):
        if item.get("status") != "READY_TO_PROMOTE":
            continue
        if fid == "open_excessive_draft_latency":
            continue
        src = str(item.get("source") or "")
        if src in ("turing_clue", "open_review", "redpen_surgery") or fid.startswith(("turing_", "open_", "redpen_")):
            out_of_rubric_ready.append(fid)

    # 6. Human surplus & human edit weight signals
    hs_sum = summarize_human_surplus(state_dir / "anchors" / "human_surplus.jsonl")
    he_sum = summarize_human_edits(state_dir / "anchors" / "human_edits.jsonl", rubric_map or {})
    weight_signals = [
        ws for ws in (he_sum.get("weight_signals") or []) if ws.get("signal") in ("UPWEIGHT", "DOWNWEIGHT_OR_PRUNE")
    ]

    triggers: list[dict[str, Any]] = []

    # Trigger A: Caliber Blindness Scissor (single-draft prose >=90% PASS while Paired Turing <25%)
    if (
        latest_audit is not None
        and latest_turing is not None
        and latest_audit.get("open_prose_pass_rate") is not None
        and latest_turing.get("turing_fool_rate") is not None
    ):
        apass = float(latest_audit["open_prose_pass_rate"])
        tfool = float(latest_turing["turing_fool_rate"])
        latest_inner_at = max(str(latest_audit.get("recorded_at") or ""), str(latest_turing.get("recorded_at") or ""))
        recalibrated_after = bool(latest_open_cal_at and latest_inner_at and latest_open_cal_at > latest_inner_at)
        if apass >= scissor_pass_thr and tfool < scissor_turing_max and not recalibrated_after:
            rp_note = (
                f" (meanwhile RedPen surgery still flagged {latest_audit['open_redpen_edits']} edits across {latest_audit['open_redpen_cases']} cases)"
                if latest_audit.get("open_redpen_edits", 0) > 0
                else ""
            )
            triggers.append(
                {
                    "code": "CALIBER_BLINDNESS_SCISSOR",
                    "severity": "blocking",
                    "message": (
                        f"Single-draft open prose pass rate is {apass:.1%} (>={scissor_pass_thr:.0%}) "
                        f"while Paired Turing fool rate is only {tfool:.1%} (<{scissor_turing_max:.0%}){rp_note}. "
                        "Current calipers are saturated on easy defects; ingest `human_miss` subtle-flaw controls from Turing-busted/red-penned drafts and recalibrate on --split val."
                    ),
                    "evidence": {
                        "audit_run_id": latest_audit["run_id"],
                        "open_prose_pass_rate": apass,
                        "turing_run_id": latest_turing["run_id"],
                        "turing_fool_rate": tfool,
                    },
                }
            )

    # Trigger B: Calibrate pool contains human_miss controls, yet active open certs never tested against them
    if cal_human_miss >= 1 and eligible_open_certs and all(v.get("hard_human_miss_recall") is None for v in eligible_open_certs):
        triggers.append(
            {
                "code": "UNCALIBRATED_HUMAN_MISS_POOL",
                "severity": "blocking",
                "message": (
                    f"Calibrate pool holds {cal_human_miss} `human_miss` subtle-flaw control(s), "
                    "but active open reviewers were certified without `hard_human_miss_recall`. Re-export val split and re-certify open reviewers."
                ),
                "evidence": {"calibrate_human_miss_count": cal_human_miss},
            }
        )

    # Trigger C: Unresolved human surplus newer than latest open calibration
    hs_lat = hs_sum.get("latest")
    if isinstance(hs_lat, dict) and int(hs_lat.get("human_surplus_findings") or 0) > 0:
        hs_at = str(hs_lat.get("recorded_at") or "")
        if not latest_open_cal_at or (hs_at and hs_at > latest_open_cal_at):
            triggers.append(
                {
                    "code": "UNRESOLVED_HUMAN_SURPLUS",
                    "severity": "blocking",
                    "message": (
                        f"Humans spotted {hs_lat['human_surplus_findings']} defect(s) missed by strict_recipient in `{hs_lat.get('run_id')}`. "
                        "Convert missed defects into `human_miss` calibration controls and recalibrate on --split val."
                    ),
                    "evidence": {
                        "run_id": hs_lat.get("run_id"),
                        "human_surplus_findings": hs_lat.get("human_surplus_findings"),
                    },
                }
            )

    # Trigger D: Out-of-rubric watchlist READY_TO_PROMOTE backlog
    if len(out_of_rubric_ready) >= wl_ready_thr:
        triggers.append(
            {
                "code": "OUT_OF_RUBRIC_WATCHLIST_BACKLOG",
                "severity": "blocking",
                "message": (
                    f"{len(out_of_rubric_ready)} out-of-rubric failure mode(s) reached READY_TO_PROMOTE "
                    f"({', '.join(out_of_rubric_ready[:4])}). Promote/retire backlog, graduate stable patterns into rubric/human_miss controls, and recalibrate."
                ),
                "evidence": {"ready_ids": out_of_rubric_ready},
            }
        )

    # Trigger E: Corpus exhaustion (sealed running dry or Turing running pure retests)
    fresh_t = latest_turing.get("fresh_pair_count") if latest_turing else None
    is_pure_retest = latest_turing is not None and latest_turing.get("pair_count", 0) > 0 and fresh_t == 0
    if sealed_docs < min_sealed or is_pure_retest:
        sev_c = "blocking" if (sealed_docs == 0 and is_pure_retest) else "warning"
        if sealed_docs < min_sealed:
            msg_c = (
                f"Conveyor sealed pool has only {sealed_docs} doc(s) (recommended >= {min_sealed})"
                + (" and latest Turing run evaluated 0 fresh pairs (pure retest)." if is_pure_retest else ".")
                + " Ingest fresh unseen external documents into `sealed` and rotate into `eval`."
            )
        else:
            msg_c = (
                f"Latest Turing run evaluated 0 fresh pairs (pure retest); conveyor `sealed` pool already holds {sealed_docs} unseen doc(s) ready to promote into `eval` or `calibrate`."
            )
        triggers.append(
            {
                "code": "CORPUS_EXHAUSTION",
                "severity": sev_c,
                "message": msg_c,
                "evidence": {"sealed_docs": sealed_docs, "latest_turing_fresh_pairs": fresh_t},
            }
        )

    # Trigger F: Human-edit diff weight signals
    if weight_signals:
        triggers.append(
            {
                "code": "HUMAN_EDIT_WEIGHT_SIGNALS",
                "severity": "advisory",
                "message": (
                    f"Human edit ledger flagged {len(weight_signals)} rubric weight adjustment signal(s): "
                    + ", ".join(f"{w['rubric_id']}={w['signal']}" for w in weight_signals[:5])
                ),
                "evidence": {"weight_signals": weight_signals[:8]},
            }
        )

    blocking = [t for t in triggers if t["severity"] == "blocking"]
    return {
        "needs_outer_recalibration": len(blocking) > 0,
        "blocking_count": len(blocking),
        "triggers": triggers,
        "latest_audit": latest_audit,
        "latest_turing": latest_turing,
        "calibrate_human_miss_count": cal_human_miss,
        "sealed_docs": sealed_docs,
        "out_of_rubric_ready_ids": out_of_rubric_ready,
        "human_edit_weight_signals": weight_signals,
    }


def build_caliper_health_report(
    state_dir: Path,
    *,
    rubric_version: str = "",
    open_persona: str = "",
    open_persona_hashes: set[str] | None = None,
    governance: dict[str, Any] | None = None,
    rubric_map: dict[str, dict[str, Any]] | None = None,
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
        open_persona_hashes=open_persona_hashes,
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
    outer_triggers = detect_outer_loop_triggers(
        state_dir,
        active_certs=active_certs,
        conveyor_sum=conveyor_sum,
        governance=governance,
        rubric_map=rubric_map,
    )
    report = {
        "generated_at": utc_now_iso(),
        "active_rubric_version": rubric_version or None,
        "conveyor_summary": conveyor_sum,
        "calipers": rows,
        "historical_unregistered_calipers": historical_rows,
        "turing_gold_vs_gold": gvg_rows,
        "human_surplus": human_surplus_sum,
        "outer_loop_triggers": outer_triggers,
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

    outer_sec_num = 5 if human_surplus_sum.get("total_rounds", 0) > 0 else 4
    md_lines += [
        "",
        f"## {outer_sec_num}. Outer-Loop Health & Recalibration Triggers",
        "",
        f"- Recalibration required: **`{'YES' if outer_triggers['needs_outer_recalibration'] else 'NO'}`** (blocking={outer_triggers['blocking_count']}, `calibrate` human_miss={outer_triggers['calibrate_human_miss_count']}, `sealed`={outer_triggers['sealed_docs']}, out-of-rubric READY={len(outer_triggers['out_of_rubric_ready_ids'])})",
    ]
    if outer_triggers.get("latest_audit") or outer_triggers.get("latest_turing"):
        la = outer_triggers.get("latest_audit") or {}
        lt = outer_triggers.get("latest_turing") or {}
        fmt_p = lambda v: f"{v*100:.1f}%" if isinstance(v, (int, float)) else "—"
        md_lines.append(
            f"- Latest Inner-Loop Telemetry: open prose pass=`{fmt_p(la.get('open_prose_pass_rate'))}`, "
            f"clean signoff=`{fmt_p(la.get('clean_signoff_rate'))}`, redpen edits=`{la.get('open_redpen_edits', '—')}`, "
            f"Paired Turing fool=`{fmt_p(lt.get('turing_fool_rate'))}`"
        )
    if outer_triggers["triggers"]:
        for trg in outer_triggers["triggers"]:
            md_lines.append(f"- **[{trg['severity'].upper()}] `{trg['code']}`**: {trg['message']}")
    else:
        md_lines.append("- No outer-loop drift or saturation alarms detected.")

    md_text = "\n".join(md_lines) + "\n"
    report["markdown"] = md_text
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        write_json(out_dir / "caliper_health.json", report)
        (out_dir / "caliper_health.md").write_text(md_text, encoding="utf-8")
    return report
