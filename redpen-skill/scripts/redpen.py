#!/usr/bin/env python3
"""RedPen — Offline double-loop calibration & adversarial evaluation engine for Agent Skills."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from anchor_diff import (  # noqa: E402
    extract_human_diff,
    record_human_edits,
    record_human_surplus,
    summarize_human_edits,
    summarize_human_surplus,
)
from budget import check_budget  # noqa: E402
from calibrator import (  # noqa: E402
    accepted_open_persona_hashes,
    export_audit_packets,
    export_blind_packets,
    import_audit_verdicts,
    import_calibration_verdicts,
    load_certified_reviewers,
    resolve_open_persona,
    strip_web_chrome,
)
from caliper_health import build_caliper_health_report  # noqa: E402
from common import (  # noqa: E402
    canonical_text_hash,
    git_head_short,
    is_calibration_run_dir,
    load_config,
    load_jsonl,
    load_rubric,
    make_run_id,
    parse_verdict_specs,
    resolve_cli_input_path,
    resolve_state_path,
    rubric_item_map,
    run_timestamp_key,
    sha256_text,
    sidecar_dir_for_repo,
    utc_now_iso,
    write_json,
)
from corpus_conveyor import (  # noqa: E402
    export_calibration_ground_truth,
    export_eval_specs,
    export_gold_vs_gold_pairs,
    ingest_document,
    promote_pool,
    summarize_conveyor,
)
from corpus_gate import run_corpus_gate, run_script_audit_bench  # noqa: E402
from latency_ux import extract_latency_records  # noqa: E402
from ledger import NON_REAL_CARRIERS, load_validated_verdicts, score_calibration, summarize_verdicts  # noqa: E402
from open_diff import compare_checklist_vs_open  # noqa: E402
from reconstruct import (  # noqa: E402
    export_ab_blind_packet,
    export_draft_packet,
    export_extract_packet,
    export_gold_vs_gold_packet,
    export_turing_blind_packet,
    import_ab_verdicts,
    import_drafts_bundle,
    import_extracted_briefs,
    import_gold_vs_gold_verdicts,
    import_turing_verdicts,
    record_reconstruct_run,
    resolve_sandbox_binding,
    summarize_reconstruct_runs,
    summarize_turing_runs,
)
from sandbox import clean_sandbox, create_sandbox, diff_sandbox, promote_sandbox  # noqa: E402
from status_wizard import build_status_report, render_status_markdown  # noqa: E402
from visual_ledger import (  # noqa: E402
    inspect_docx_artifact,
    inspect_xlsx_artifact,
    load_validated_visual_verdicts,
    load_visual_rubric_map,
    merge_text_and_visual_summaries,
    score_visual_calibration,
    summarize_visual_verdicts,
)
from watchlist import ingest_verdicts, load_watchlist, promote_item, retire_item, save_watchlist  # noqa: E402


def _starter_rubric_items(domain: str) -> list[dict[str, Any]]:
    """Provide a realistic multi-dimension starter rubric tailored to the requested writing domain."""
    dom = (domain or "general_writing").strip().lower()
    if "academic" in dom:
        return [
            {
                "id": "R1.1",
                "dimension": "D1",
                "title": "Factual, statistical, and citation integrity",
                "basis_type": "fact",
                "max_severity": "P0",
                "default_carrier": "L1_engine_or_script",
                "canonical_modes": ["fabricated_citation_or_data", "table_text_mismatch", "stat_arithmetic_error"],
                "criteria": "Zero fabricated references, datasets, or statistics; all table figures, sample sizes, and percentages must match prose.",
                "false_positive_guard": "Do not penalize legitimate rounding or standard methodological simplifications.",
            },
            {
                "id": "R2.1",
                "dimension": "D2",
                "title": "Evidence-tier and causal claim boundaries",
                "basis_type": "fact",
                "max_severity": "P0",
                "default_carrier": "L2_domain_leaf",
                "canonical_modes": ["unsupported_causal_claim", "unverified_fact_as_established"],
                "criteria": "Distinguish empirical evidence from hypothesis or literature consensus; never assert unverified causal conclusions as proven facts.",
                "false_positive_guard": "Allow clearly hedged theoretical hypotheses in Discussion/Future Work sections.",
            },
            {
                "id": "R3.1",
                "dimension": "D3",
                "title": "Structured argumentation over catalog-style listing",
                "basis_type": "practice",
                "max_severity": "P1",
                "default_carrier": "L2_domain_leaf",
                "canonical_modes": ["catalog_literature_review", "shallow_argument_chain"],
                "criteria": "Synthesize prior work around research questions and mechanisms rather than listing author-by-author summaries.",
                "false_positive_guard": "Do not penalize concise summary tables paired with thematic synthesis.",
            },
            {
                "id": "R4.1",
                "dimension": "D4",
                "title": "Natural academic prose without AI discourse fingerprints",
                "basis_type": "style",
                "max_severity": "P1",
                "default_carrier": "L3_core_rule",
                "canonical_modes": ["uniform_tofu_block_cadence", "mechanical_signpost_cycling", "hollow_framing_padding"],
                "criteria": "Vary paragraph rhythm naturally and avoid repetitive mechanical transitions or empty grand framing.",
                "false_positive_guard": "Never flag legitimate anti-plagiarism paraphrasing or thorough technical unfolding.",
            },
        ]
    if "official" in dom or "legal" in dom or "compliance" in dom:
        return [
            {
                "id": "R1.1",
                "dimension": "D1",
                "title": "Factual, arithmetic, and timeline integrity",
                "basis_type": "fact",
                "max_severity": "P0",
                "default_carrier": "L1_engine_or_script",
                "canonical_modes": ["math_sum_conflict", "date_contradiction", "fabricated_policy_ref"],
                "criteria": "All sums, percentages, dates, entity names, and cited document/clause numbers must be internally consistent and unfabricated.",
                "false_positive_guard": "Do not flag rounded summary figures when consistent with source tables.",
            },
            {
                "id": "R2.1",
                "dimension": "D2",
                "title": "Authority, accountability, and recipient boundaries",
                "basis_type": "fact",
                "max_severity": "P0",
                "default_carrier": "L2_domain_leaf",
                "canonical_modes": ["authority_overreach", "blame_shifting_or_coercion", "wrong_addressee_register"],
                "criteria": "Respect sender/recipient authority hierarchy; never pre-declare unapproved decisions, shift blame upward, or overcommit outside jurisdiction.",
                "false_positive_guard": "Standard formal closing formulas and polite coordination language are not violations.",
            },
            {
                "id": "R3.1",
                "dimension": "D3",
                "title": "Prioritized structure and actionable specificity",
                "basis_type": "practice",
                "max_severity": "P1",
                "default_carrier": "L2_domain_leaf",
                "canonical_modes": ["chronological_work_log", "unactionable_vague_measures"],
                "criteria": "Lead with the core decision or action; pair concrete owners, scopes, and deadlines rather than chronological work logs.",
                "false_positive_guard": "Brief routine notifications do not require multi-section expansion.",
            },
            {
                "id": "R4.1",
                "dimension": "D4",
                "title": "Restrained register and anti-AI polish",
                "basis_type": "style",
                "max_severity": "P1",
                "default_carrier": "L3_core_rule",
                "canonical_modes": ["hollow_buzzword_filler", "symmetric_ai_template_cadence"],
                "criteria": "Use plain, grounded domain prose free of corporate buzzwords, inflated slogans, or mechanical symmetry.",
                "false_positive_guard": "Standard statutory/administrative phrasing is acceptable when substantive.",
            },
        ]
    return [
        {
            "id": "R1.1",
            "dimension": "D1",
            "title": "Factual and numeric integrity",
            "basis_type": "fact",
            "max_severity": "P0",
            "default_carrier": "L1_engine_or_script",
            "canonical_modes": ["math_sum_conflict", "fabricated_fact_or_citation", "date_contradiction"],
            "criteria": "No fabricated facts, citations, arithmetic conflicts, or date/timeline contradictions.",
            "false_positive_guard": "Do not flag rounded summary figures when consistent with source.",
        },
        {
            "id": "R2.1",
            "dimension": "D2",
            "title": "Authority, ownership, and scope boundaries",
            "basis_type": "fact",
            "max_severity": "P0",
            "default_carrier": "L2_domain_leaf",
            "canonical_modes": ["authority_overreach", "unverified_commitment", "scope_drift"],
            "criteria": "Do not declare unapproved decisions, invent unauthorized commitments, or blur accountable owners.",
            "false_positive_guard": "Allow clear conditional recommendations framed for decision-maker approval.",
        },
        {
            "id": "R3.1",
            "dimension": "D3",
            "title": "Substantive structure and decision readiness",
            "basis_type": "practice",
            "max_severity": "P1",
            "default_carrier": "L2_domain_leaf",
            "canonical_modes": ["unactionable_deferral", "shallow_skeleton_compression"],
            "criteria": "Preserve critical operational facts, concrete owners, metrics, and timelines so the recipient can act immediately.",
            "false_positive_guard": "Do not demand details that were legitimately absent from the source brief.",
        },
        {
            "id": "R4.1",
            "dimension": "D4",
            "title": "Natural domain prose without AI filler",
            "basis_type": "style",
            "max_severity": "P1",
            "default_carrier": "L3_core_rule",
            "canonical_modes": ["hollow_buzzword_filler", "ai_discourse_fingerprint"],
            "criteria": "Avoid hollow buzzwords, padded introductions, and rigid AI template cadence.",
            "false_positive_guard": "Do not flag clear headings or standard industry terminology.",
        },
    ]


def _redact_for_writer(kind: str, rep: dict[str, Any]) -> dict[str, Any]:
    """Anti-leakage writer-facing summary: exposes aggregate metrics & alarms without per-case exam details."""
    if kind == "audit":
        led = rep.get("ledger_summary") or {}
        ux = rep.get("ux_latency") or {}
        sr = rep.get("strict_recipient_summary") or {}
        return {
            "writer_view": True,
            "run_id": rep.get("run_id"),
            "draft_count": rep.get("draft_count"),
            "progress_validity": rep.get("progress_validity"),
            "floor_gate": rep.get("floor_gate"),
            "uncalibrated_reviewer_warnings": rep.get("uncalibrated_reviewer_warnings"),
            "dual_review_degraded": rep.get("dual_review_degraded"),
            "checklist_models": rep.get("checklist_models"),
            "open_models": rep.get("open_models"),
            "p0_rate": led.get("p0_rate"),
            "fail_rate": led.get("fail_rate"),
            "recurrence_rate": led.get("recurrence_rate"),
            "cross_family_cases": led.get("cross_family_cases"),
            "dimension_counts": led.get("dimension_counts"),
            "open_p01_findings": rep.get("open_p01_findings"),
            "redpen_surgery": {
                "strictness": sr.get("strictness"),
                "escalation_reason": sr.get("escalation_reason"),
                "open_prose_pass_rate": sr.get("open_prose_pass_rate"),
                "clean_signoff_cases": sr.get("clean_signoff_cases"),
                "clean_signoff_rate": sr.get("clean_signoff_rate"),
                "open_redpen_cases": sr.get("open_redpen_cases"),
                "redpen_case_rate": sr.get("redpen_case_rate"),
                "open_redpen_edits": sr.get("open_redpen_edits"),
                "suspect_hypotheses_total": sr.get("suspect_hypotheses_total"),
                "suspect_proven_rejectable": sr.get("suspect_proven_rejectable"),
                "suspect_dismissed_real_convention": sr.get("suspect_dismissed_real_convention"),
                "suspect_by_lens": sr.get("suspect_by_lens") or {},
                "avg_substantive_delete_ratio": sr.get("avg_substantive_delete_ratio"),
                "avg_redpen_churn_ratio": sr.get("avg_redpen_churn_ratio"),
                "redpen_category_counts": sr.get("redpen_category_counts") or {},
            }
            if sr
            else None,
            "stop_signal": led.get("stop_signal"),
            "stop_signal_blocked_by_open": rep.get("stop_signal_blocked_by_open"),
            "stop_signal_blocked_reasons": rep.get("stop_signal_blocked_reasons") or [],
            "positive_utility": rep.get("positive_utility"),
            "length_guard": rep.get("length_guard"),
            "gaming_alarm": rep.get("gaming_alarm"),
            "ux_latency_summary": {
                "avg_wall_sec": ux.get("avg_wall_sec"),
                "p95_wall_sec": ux.get("p95_wall_sec"),
                "exceeded_count": ux.get("exceeded_count"),
                "severe_count": ux.get("severe_count"),
                "passed_ux_gate": ux.get("passed_ux_gate"),
            }
            if ux
            else None,
            "watchlist_ready_to_promote": (rep.get("watchlist_ingest") or {}).get("newly_ready_to_promote", []),
            "open_watchlist_ready_to_promote": (rep.get("open_watchlist_ingest") or {}).get(
                "open_newly_ready_to_promote", []
            ),
            "redpen_watchlist_ready_to_promote": (rep.get("redpen_watchlist_ingest") or {}).get(
                "redpen_newly_ready_to_promote", []
            ),
            "note": "Per-case exam transcripts are isolated in external sidecar state; writer thread receives aggregate metrics, category counts & redpen surgery stats only.",
        }
    if kind == "reconstruct":
        sh = rep.get("shadow_judge_report") or {}
        return {
            "writer_view": True,
            "run_id": rep.get("run_id"),
            "telemetry_valid": rep.get("telemetry_valid"),
            "judges": rep.get("judges"),
            "unique_cases": rep.get("unique_cases"),
            "coverage_rate": rep.get("coverage_rate"),
            "arm_b_win_rate": rep.get("arm_b_win_rate"),
            "ci95": rep.get("ci95"),
            "swap_consistency": rep.get("swap_consistency"),
            "arm_b_avg_fact_token_recall": rep.get("arm_b_avg_fact_token_recall"),
            "arm_b_vs_gold_length_ratio": rep.get("arm_b_vs_gold_length_ratio"),
            "length_guard": rep.get("length_guard"),
            "gaming_alarm": rep.get("gaming_alarm"),
            "shadow_overfit_warning": sh.get("overfit_warning") if sh else None,
            "passed": rep.get("passed"),
            "note": "Per-case judgments are isolated in external sidecar state.",
        }
    if kind == "turing":
        pr = rep.get("primary") or {}
        sh = rep.get("shadow_judge_report") or {}
        # Aggregate-only clusters in writer_view (omit raw sample_clues to avoid verbatim original text leakage)
        clusters = [
            {
                "category": c["category"],
                "count": c["count"],
                "genres": c["genres"],
            }
            for c in (rep.get("clue_clusters") or [])
        ]
        return {
            "writer_view": True,
            "run_id": rep.get("run_id"),
            "domain": rep.get("domain"),
            "run_kind": rep.get("run_kind"),
            "counts_as_progress": rep.get("counts_as_progress"),
            "passed": rep.get("passed"),
            "gate_failure_reasons": rep.get("gate_failure_reasons") or [],
            "fresh_pair_count": rep.get("fresh_pair_count"),
            "retest_pair_count": rep.get("retest_pair_count"),
            "pair_count": rep.get("pair_count"),
            "north_star": rep.get("north_star"),
            "judges": pr.get("judges"),
            "unique_cases": pr.get("unique_cases"),
            "coverage_rate": pr.get("coverage_rate"),
            "turing_fool_rate": pr.get("turing_fool_rate"),
            "turing_fool_ci95": pr.get("turing_fool_ci95"),
            "swap_consistency": pr.get("swap_consistency"),
            "avg_length_ratio_vs_gold": rep.get("avg_length_ratio_vs_gold"),
            "length_guard": rep.get("length_guard"),
            "avg_fact_token_recall": rep.get("avg_fact_token_recall"),
            "shadow_fool_rate": sh.get("turing_fool_rate") if sh else None,
            "shadow_overfit_warning": sh.get("overfit_warning") if sh else None,
            "clue_clusters": clusters,
            "filtered_carrier_artifacts": rep.get("filtered_carrier_artifacts"),
            "turing_watchlist_ingest": rep.get("turing_watchlist_ingest"),
            "note": "Full per-pair transcripts and raw clue excerpts are isolated in external sidecar state; non-carrier clues are aggregated into category counts and the watchlist.",
        }
    return rep


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _require_target(args: argparse.Namespace) -> tuple[Path, Path | None]:
    target = Path(args.target).expanduser().resolve()
    cfg_p = Path(args.config).expanduser().resolve() if args.config else None
    return target, cfg_p


def _create_profile(
    target: Path,
    *,
    cfg_p: Path | None = None,
    in_repo: bool = False,
    skill_name: str = "",
    domain: str = "general_writing",
    rules_root: str = ".",
    entry_file: str = "SKILL.md",
    leaf_glob: str = "references/*.md",
    exclude_files: list[str] | None = None,
    core_files: list[str] | None = None,
    entry_max_chars: int = 6000,
    leaf_max_chars: int = 5500,
    total_max_chars: int = 120000,
    corpus_dir: str = "",
    open_persona: str = "",
    force: bool = False,
) -> tuple[dict[str, Any] | None, Path]:
    if not target.is_dir():
        raise FileNotFoundError(f"Target skill directory does not exist: {target}")
    eff_skill = skill_name or target.name
    if cfg_p is not None:
        fw = cfg_p.parent if cfg_p.name == "config.json" else cfg_p
    elif in_repo:
        fw = target / ".redpen"
    else:
        fw = sidecar_dir_for_repo(target, eff_skill)

    cfg_path = fw / "config.json"
    if cfg_path.exists() and not force:
        return None, cfg_path

    rubric_rel = ".redpen/rubrics/rubric_v1.0.json"
    cfg: dict[str, Any] = {
        "schema_version": "1.0",
        "skill_name": eff_skill,
        "domain": domain,
        "target_repo": str(target),
        "rules": {
            "root": rules_root,
            "entry_file": entry_file,
            "leaf_glob": leaf_glob,
            "exclude_files": [x.strip() for x in (exclude_files or []) if x.strip()],
            "core_files": [x.strip() for x in (core_files or []) if x.strip()],
            "budget": {
                "entry_max_chars": entry_max_chars,
                "leaf_max_chars": leaf_max_chars,
                "total_max_chars": total_max_chars,
            },
        },
        "rubric": {
            "active_version": "v1.0",
            "path": rubric_rel,
            "open_review_persona": open_persona,
        },
        "external_anchors": {
            "calibration_ground_truth": ".redpen/calibration/ground_truth.json",
            "authoritative_corpus_dir": corpus_dir or "",
            "human_edits_ledger": ".redpen/anchors/human_edits.jsonl",
            "reconstruct_ledger": ".redpen/anchors/reconstruct_runs.jsonl",
            "turing_ledger": ".redpen/anchors/turing_runs.jsonl",
        },
        "governance": {
            "calibration_min_recall": 0.80,
            "calibration_max_fpr": 0.10,
            "calibration_min_coverage": 0.95,
            "calibration_allow_clean_p0": False,
            "watchlist_min_genres": 2,
            "watchlist_min_families": 2,
            "recurrence_alert_rounds": 2,
            "stop_signal_clean_rounds": 2,
        },
    }
    write_json(cfg_path, cfg)

    rubric_path = resolve_state_path(target, fw, rubric_rel)
    if not rubric_path.exists() or force:
        write_json(
            rubric_path,
            {
                "rubric_version": "v1.0",
                "domain": domain,
                "frozen_at": utc_now_iso()[:10],
                "description": f"Frozen in-rubric regression checklist for {eff_skill}.",
                "items": _starter_rubric_items(domain),
            },
        )

    wl_path = fw / "watchlist.json"
    if not wl_path.exists() or force:
        write_json(wl_path, {"schema_version": "1.0", "items": {}})

    cal_path = fw / "calibration" / "ground_truth.json"
    if not cal_path.exists() or force:
        write_json(cal_path, [])

    (fw / "runs").mkdir(parents=True, exist_ok=True)
    (fw / "anchors").mkdir(parents=True, exist_ok=True)
    (fw / "datasets").mkdir(parents=True, exist_ok=True)
    (fw / "packets").mkdir(parents=True, exist_ok=True)

    gitignore_note = None
    if fw == (target / ".redpen"):
        gi = target / ".gitignore"
        existing = gi.read_text(encoding="utf-8", errors="ignore") if gi.is_file() else ""
        if ".redpen/" not in existing.splitlines() and ".redpen" not in existing.splitlines():
            with gi.open("a", encoding="utf-8") as fh:
                if existing and not existing.endswith("\n"):
                    fh.write("\n")
                fh.write(".redpen/\n")
            gitignore_note = f"Added '.redpen/' to {gi} to prevent accidental commit of private corpora."

    return {
        "status": "INITIALIZED",
        "storage_mode": "sidecar" if fw != (target / ".redpen") else "in_repo",
        "state_dir": str(fw),
        "target": str(target),
        "config": str(cfg_path),
        "rubric_items": len(_starter_rubric_items(domain)),
        "gitignore_note": gitignore_note,
    }, cfg_path


def cmd_init(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    res, cfg_path = _create_profile(
        target,
        cfg_p=cfg_p,
        in_repo=bool(getattr(args, "in_repo", False)),
        skill_name=args.skill_name,
        domain=args.domain,
        rules_root=args.rules_root,
        entry_file=args.entry_file,
        leaf_glob=args.leaf_glob,
        exclude_files=args.exclude_file,
        core_files=args.core_file,
        entry_max_chars=args.entry_max_chars,
        leaf_max_chars=args.leaf_max_chars,
        total_max_chars=args.total_max_chars,
        corpus_dir=args.corpus_dir,
        open_persona=args.open_persona,
        force=bool(args.force),
    )
    if res is None:
        print(f"RedPen config already exists: {cfg_path} (pass --force to overwrite)", file=sys.stderr)
        return 1
    _print_json(res)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    rep = build_status_report(target, config_path=cfg_p, cli_script=Path(__file__).resolve())
    if getattr(args, "markdown", False):
        print(render_status_markdown(rep))
    else:
        _print_json(rep)
    return 0


def cmd_measure(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    rep = check_budget(target, cfg, diff_against=args.diff_against)
    _print_json(
        {
            "skill_name": rep["skill_name"],
            "passed": rep["passed"],
            "entry": rep["entry"],
            "leaf_count": rep["leaf_count"],
            "avg_leaf_chars": rep["avg_leaf_chars"],
            "total_chars": rep["total_chars"],
            "violations": rep["violations"],
            "diff": rep["diff"],
            "top_leaves": rep["top_leaves"],
        }
    )
    return 0


def _load_history_runs(history_dir: Path | None, rubric_map: dict[str, dict[str, Any]], exclude_path: Path):
    if history_dir is None or not history_dir.is_dir():
        return [], [], set()
    out = []
    skipped: list[str] = []
    open_dirty: set[str] = set()
    ex_res = exclude_path.resolve()
    files = sorted(history_dir.glob("*/verdicts.jsonl"), key=lambda p: (run_timestamp_key(p.parent), p.parent.name))
    for p in files:
        if p.resolve() == ex_res or is_calibration_run_dir(p.parent):
            continue
        try:
            rows = load_validated_verdicts(p, rubric_map)
            if rows:
                out.append((p.parent.name, rows))
                sh_p = p.parent / "draft_audit_summary.json"
                if sh_p.is_file():
                    try:
                        sh_o = json.loads(sh_p.read_text(encoding="utf-8"))
                        if int(sh_o.get("open_p01_findings") or 0) > 0 or sh_o.get("dual_channel_complete") is False:
                            open_dirty.add(p.parent.name)
                    except (OSError, ValueError, TypeError, json.JSONDecodeError):
                        open_dirty.add(p.parent.name)
                opn_p = p.parent / "open_verdicts.jsonl"
                if opn_p.is_file() and p.parent.name not in open_dirty:
                    try:
                        for ov in load_jsonl(opn_p):
                            if any(
                                f.get("recommended_carrier") not in NON_REAL_CARRIERS
                                and f.get("severity") in ("P0", "P1")
                                for f in (ov.get("findings") or [])
                            ):
                                open_dirty.add(p.parent.name)
                                break
                    except (OSError, ValueError, TypeError, json.JSONDecodeError):
                        open_dirty.add(p.parent.name)
        except ValueError:
            skipped.append(p.parent.name)
            continue
    return out, skipped, open_dirty


def cmd_ledger(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    rubric = load_rubric(target, cfg, Path(args.rubric) if args.rubric else None)
    rmap = rubric_item_map(rubric)
    jsonl_path = Path(args.jsonl).expanduser().resolve()
    rows = load_validated_verdicts(jsonl_path, rmap)

    if args.ledger_cmd == "validate":
        _print_json({"valid": True, "records": len(rows), "file": str(jsonl_path)})
        return 0
    if args.ledger_cmd == "summarize":
        wl = load_watchlist(state_dir / "watchlist.json")
        hdir = Path(args.history_dir).expanduser().resolve() if args.history_dir else None
        history, skipped, open_dirty = _load_history_runs(hdir, rmap, jsonl_path)
        rep = summarize_verdicts(
            rows,
            rmap,
            watchlist=wl,
            history_run_rows=history,
            governance=cfg["governance"],
            skipped_history_runs=skipped,
        )
        # Also honor open-dirty current/historical runs AND append-only audit_round_history.jsonl (100% parity with audit-import stop_signal!)
        round_hist_p = state_dir / "anchors" / "audit_round_history.jsonl"
        prior_round_dirty = False
        cur_run_id = jsonl_path.parent.name
        if round_hist_p.is_file():
            try:
                rh_rows = load_jsonl(round_hist_p)
                for hrec in rh_rows:
                    if int(hrec.get("open_p01_findings") or 0) > 0 or hrec.get("dual_channel_complete") is False:
                        open_dirty.add(str(hrec.get("run_id") or ""))
                # Check if the round immediately preceding the latest recorded entry (or latest entry if not yet matching cur_run_id) was dirty
                if len(rh_rows) >= 2 and str(rh_rows[-1].get("run_id") or "") == cur_run_id:
                    prev_rec = rh_rows[-2]
                    if int(prev_rec.get("open_p01_findings") or 0) > 0 or prev_rec.get("dual_channel_complete") is False:
                        prior_round_dirty = True
                elif rh_rows and str(rh_rows[-1].get("run_id") or "") != cur_run_id:
                    last_rec = rh_rows[-1]
                    if int(last_rec.get("open_p01_findings") or 0) > 0 or last_rec.get("dual_channel_complete") is False:
                        prior_round_dirty = True
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                prior_round_dirty = True

        cur_open_dirty = False
        cur_opn_p = jsonl_path.parent / "open_verdicts.jsonl"
        if cur_opn_p.is_file():
            try:
                for ov in load_jsonl(cur_opn_p):
                    if any(
                        f.get("recommended_carrier") not in NON_REAL_CARRIERS
                        and f.get("severity") in ("P0", "P1")
                        for f in (ov.get("findings") or [])
                    ):
                        cur_open_dirty = True
                        break
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                cur_open_dirty = True
        cur_sum_p = jsonl_path.parent / "draft_audit_summary.json"
        if not cur_open_dirty and cur_sum_p.is_file():
            try:
                cur_so = json.loads(cur_sum_p.read_text(encoding="utf-8"))
                if int(cur_so.get("open_p01_findings") or 0) > 0 or cur_so.get("dual_channel_complete") is False:
                    cur_open_dirty = True
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                cur_open_dirty = True
        if cur_open_dirty:
            rep["clean_tail_rounds"] = 0
            rep["stop_signal"] = False
        elif (open_dirty or prior_round_dirty) and rep.get("clean_tail_rounds", 0) > 1:
            adj_tail = 1
            if not prior_round_dirty:
                for h_name, _ in reversed(history):
                    if h_name in open_dirty:
                        break
                    adj_tail += 1
                    if adj_tail >= int(rep.get("clean_tail_rounds") or 0):
                        break
            if adj_tail < int(rep.get("clean_tail_rounds") or 0):
                rep["clean_tail_rounds"] = adj_tail
                stop_thresh = int((cfg.get("governance") or {}).get("stop_signal_clean_rounds", 2))
                if adj_tail < stop_thresh:
                    rep["stop_signal"] = False
        _print_json(rep)
        return 0
    if args.ledger_cmd == "calibrate":
        gt_raw = args.ground_truth or (cfg.get("external_anchors") or {}).get("calibration_ground_truth")
        if not gt_raw:
            raise ValueError("Missing calibration ground truth path")
        gt_path = resolve_cli_input_path(target, state_dir, gt_raw)
        gt_data = json.loads(gt_path.read_text(encoding="utf-8"))
        rep = score_calibration(rows, gt_data, rmap, governance=cfg["governance"], split=args.split)
        _print_json(rep)
        return 0 if rep["all_reviewers_passed"] else 3
    return 1


def cmd_watchlist(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    wl_path = state_dir / "watchlist.json"
    wl = load_watchlist(wl_path)

    if args.wl_cmd == "list":
        items = list((wl.get("items") or {}).values())
        if args.ready:
            items = [i for i in items if i["status"] == "READY_TO_PROMOTE" or i.get("fast_track_l1_p0")]
        elif args.status:
            items = [i for i in items if i["status"] == args.status]
        compact = [
            {
                "failure_mode_id": i["failure_mode_id"],
                "status": i["status"],
                "source": i.get("source"),
                "fast_track_l1_p0": i.get("fast_track_l1_p0", False),
                "preferred_carrier": i.get("preferred_carrier"),
                "genres": i["genres"],
                "reviewer_families": i["reviewer_families"],
                "sightings_count": len(i["sightings"]),
                "promoted_carrier": i.get("promoted_carrier"),
            }
            for i in sorted(items, key=lambda x: (x["status"], -len(x["sightings"]), x["failure_mode_id"]))
        ]
        _print_json({"count": len(compact), "items": compact})
        return 0

    if args.wl_cmd == "ingest":
        rubric = load_rubric(target, cfg)
        rmap = rubric_item_map(rubric)
        rows = load_validated_verdicts(Path(args.jsonl).expanduser().resolve(), rmap)
        rep = ingest_verdicts(wl, rows, governance=cfg["governance"])
        save_watchlist(wl_path, wl)
        _print_json(rep)
        return 0

    if args.wl_cmd == "promote":
        entry = promote_item(wl, args.failure_mode_id, carrier=args.carrier, note=args.note, force=args.force)
        save_watchlist(wl_path, wl)
        _print_json({"promoted": entry["failure_mode_id"], "carrier": entry["promoted_carrier"], "at": entry["promoted_at"]})
        return 0

    if args.wl_cmd == "retire":
        entry = retire_item(wl, args.failure_mode_id, note=args.note)
        save_watchlist(wl_path, wl)
        _print_json({"retired": entry["failure_mode_id"], "note": entry["promoted_note"]})
        return 0
    return 1


def cmd_open_diff(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    rubric = load_rubric(target, cfg)
    rmap = rubric_item_map(rubric)
    chk_rows = load_validated_verdicts(Path(args.checklist_jsonl).expanduser().resolve(), rmap)
    opn_rows = load_validated_verdicts(Path(args.open_jsonl).expanduser().resolve(), rmap)
    _print_json(compare_checklist_vs_open(chk_rows, opn_rows, rmap))
    return 0


def cmd_anchor_diff(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    ledger_rel = (cfg.get("external_anchors") or {}).get("human_edits_ledger") or ".redpen/anchors/human_edits.jsonl"
    ledger_path = resolve_state_path(target, state_dir, ledger_rel, prefer_state=True)

    if args.ad_cmd == "extract":
        d_txt = Path(args.draft).expanduser().read_text(encoding="utf-8")
        f_txt = Path(args.final).expanduser().read_text(encoding="utf-8")
        _print_json(extract_human_diff(d_txt, f_txt, case_id=args.case_id))
        return 0
    if args.ad_cmd == "record":
        edits = json.loads(args.edits_json)
        untouched = [x.strip() for x in (args.untouched or "").split(",") if x.strip()]
        _print_json(
            record_human_edits(
                ledger_path,
                case_id=args.case_id,
                genre=args.genre,
                edits=edits,
                untouched_checklist_flags=untouched,
                note=args.note or "",
            )
        )
        return 0
    if args.ad_cmd == "summarize":
        rubric = load_rubric(target, cfg)
        _print_json(summarize_human_edits(ledger_path, rubric_item_map(rubric)))
        return 0
    surplus_path = state_dir / "anchors" / "human_surplus.jsonl"
    if args.ad_cmd == "surplus-record":
        missed_ex = json.loads(args.missed_json) if getattr(args, "missed_json", "") else []
        _print_json(
            record_human_surplus(
                surplus_path,
                run_id=args.run_id,
                human_found=args.human_found,
                machine_found=args.machine_found,
                overlap_found=args.overlap_found,
                missed_examples=missed_ex,
                note=args.note or "",
            )
        )
        return 0
    if args.ad_cmd == "surplus-summary":
        _print_json(summarize_human_surplus(surplus_path))
        return 0
    return 1


def cmd_reconstruct(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    ledger_rel = (cfg.get("external_anchors") or {}).get("reconstruct_ledger") or ".redpen/anchors/reconstruct_runs.jsonl"
    ledger_path = resolve_state_path(target, state_dir, ledger_rel, prefer_state=True)

    if args.rec_cmd == "extract-export":
        specs = []
        if getattr(args, "eval_json", ""):
            ev_p = resolve_cli_input_path(target, state_dir, args.eval_json)
            ev_obj = json.loads(ev_p.read_text(encoding="utf-8"))
            ev_rows = ev_obj.get("docs") if isinstance(ev_obj, dict) else (ev_obj if isinstance(ev_obj, list) else [])
            for idx, item in enumerate(ev_rows, 1):
                if not isinstance(item, dict):
                    continue
                tf = str(item.get("text_file") or item.get("source_file") or "").strip()
                if not tf:
                    continue
                specs.append(
                    {
                        "case_id": str(item.get("case_id") or item.get("doc_id") or f"REC_{idx:02d}"),
                        "genre": str(item.get("genre") or args.default_genre),
                        "text_file": tf,
                    }
                )
        for idx, raw in enumerate(args.doc or [], len(specs) + 1):
            if ":" in raw and not Path(raw).exists():
                genre, path = raw.split(":", 1)
            else:
                genre, path = args.default_genre, raw
            p_obj = Path(path).expanduser()
            # Generate content-scoped case_id by default so brand-new --doc runs never collide with legacy REC_01!
            if getattr(args, "id_prefix", ""):
                cid = f"{args.id_prefix}_{idx:02d}"
            elif p_obj.is_file():
                short_h = canonical_text_hash(p_obj.read_text(encoding="utf-8", errors="ignore"))[:8]
                cid = f"DOC_{short_h}_{idx:02d}"
            else:
                cid = f"DOC_{idx:02d}"
            specs.append({"case_id": cid, "genre": genre, "text_file": path})
        if not specs:
            raise ValueError("Provide at least one --doc or a non-empty --eval-json file from conveyor export-eval")
        _print_json(
            export_extract_packet(
                specs,
                state_dir=state_dir,
                out_dir=Path(args.out_dir).expanduser().resolve(),
                shard_size=args.shard_size,
                max_doc_chars=args.max_doc_chars,
            )
        )
        return 0

    if args.rec_cmd == "extract-import":
        briefs_paths = [Path(p).expanduser().resolve() for p in args.briefs_json]
        out_p = Path(args.out).expanduser().resolve() if args.out else (state_dir / "datasets" / "holdout.json")
        rep = import_extracted_briefs(
            state_dir=state_dir,
            packet_dir=Path(args.packet_dir).expanduser().resolve(),
            briefs_paths=briefs_paths,
            out_path=out_p,
            extractor_id=args.extractor_id,
        )
        _print_json(rep)
        return 0 if rep["complete"] else 3

    if args.rec_cmd == "draft-export":
        ds_p = resolve_cli_input_path(target, state_dir, args.dataset)
        _print_json(
            export_draft_packet(
                dataset_path=ds_p,
                out_dir=Path(args.out_dir).expanduser().resolve(),
                state_dir=state_dir,
            )
        )
        return 0

    if args.rec_cmd == "draft-import":
        a_paths = [Path(p).expanduser().resolve() for p in (args.arm_a_json or [])]
        b_paths = [Path(p).expanduser().resolve() for p in args.arm_b_json]
        out_p = Path(args.out).expanduser().resolve() if args.out else (state_dir / "datasets" / "drafts.json")
        wall_ov: dict[str, float] = {}
        for spec in args.wall_sec or []:
            if "=" not in spec:
                raise ValueError(f"Invalid --wall-sec format '{spec}' (expected case_id=seconds or arm:case_id=seconds)")
            k_part, v_part = spec.split("=", 1)
            wall_ov[k_part.strip()] = float(v_part.strip())
        host_tel = Path(args.telemetry_json).expanduser().resolve() if args.telemetry_json else None
        pkt_d = Path(args.packet_dir).expanduser().resolve() if args.packet_dir else None
        sb_d = Path(args.sandbox).expanduser().resolve() if getattr(args, "sandbox", "") else None
        _print_json(
            import_drafts_bundle(
                arm_a_paths=a_paths,
                arm_b_paths=b_paths,
                out_path=out_p,
                merge_existing=bool(args.merge),
                host_telemetry_path=host_tel,
                wall_sec_overrides=wall_ov or None,
                state_dir=state_dir,
                packet_dir=pkt_d,
                sandbox_dir=sb_d,
                expected_target=target,
            )
        )
        return 0

    if args.rec_cmd == "ab-export":
        _print_json(
            export_ab_blind_packet(
                state_dir=state_dir,
                dataset_path=resolve_cli_input_path(target, state_dir, args.dataset),
                drafts_path=resolve_cli_input_path(target, state_dir, args.drafts_json),
                out_dir=Path(args.out_dir).expanduser().resolve(),
                domain=str(cfg.get("domain") or ""),
                max_pairs=args.max_pairs,
                shard_size=args.shard_size,
                max_doc_chars=args.max_doc_chars,
                sandbox_dir=Path(args.sandbox).expanduser().resolve() if getattr(args, "sandbox", "") else None,
                expected_target=target,
            )
        )
        return 0

    if args.rec_cmd == "ab-import":
        run_id = args.run_id or make_run_id("rec-host")
        sources = parse_verdict_specs(
            args.verdicts,
            single_path=args.verdicts_json,
            default_id=args.judge_id,
            default_family=args.judge_family,
        )
        shadows = parse_verdict_specs(args.shadow_verdicts, default_id="shadow_judge")
        rep = import_ab_verdicts(
            state_dir=state_dir,
            packet_dir=Path(args.packet_dir).expanduser().resolve(),
            verdict_sources=sources,
            shadow_sources=shadows or None,
            run_dir=state_dir / "runs" / run_id,
            run_id=run_id,
            ledger_path=ledger_path,
            build_commit=args.build_commit or git_head_short(target),
            baseline_ref=args.baseline_ref,
            domain=str(cfg.get("domain") or ""),
            sandbox_dir=Path(args.sandbox).expanduser().resolve() if args.sandbox else None,
            target_repo=target,
        )
        _print_json(_redact_for_writer("reconstruct", rep) if args.writer_view else rep)
        return 0 if rep["passed"] else 3

    if args.rec_cmd == "turing-export":
        _print_json(
            export_turing_blind_packet(
                state_dir=state_dir,
                dataset_path=resolve_cli_input_path(target, state_dir, args.dataset),
                drafts_path=resolve_cli_input_path(target, state_dir, args.drafts_json),
                arm=args.arm,
                out_dir=Path(args.out_dir).expanduser().resolve(),
                domain=str(cfg.get("domain") or ""),
                max_pairs=args.max_pairs,
                shard_size=args.shard_size,
                max_doc_chars=args.max_doc_chars,
                sandbox_dir=Path(args.sandbox).expanduser().resolve() if getattr(args, "sandbox", "") else None,
                expected_target=target,
            )
        )
        return 0

    if args.rec_cmd == "turing-import":
        run_id = args.run_id or make_run_id("turing-host")
        tur_rel = (cfg.get("external_anchors") or {}).get("turing_ledger") or ".redpen/anchors/turing_runs.jsonl"
        tur_ledger = resolve_state_path(target, state_dir, tur_rel, prefer_state=True)
        sources = parse_verdict_specs(
            args.verdicts,
            single_path=args.verdicts_json,
            default_id=args.judge_id,
            default_family=args.judge_family,
        )
        shadows = parse_verdict_specs(args.shadow_verdicts, default_id="shadow_judge")
        rep = import_turing_verdicts(
            state_dir=state_dir,
            packet_dir=Path(args.packet_dir).expanduser().resolve(),
            verdict_sources=sources,
            shadow_sources=shadows or None,
            run_dir=state_dir / "runs" / run_id,
            run_id=run_id,
            ledger_path=tur_ledger,
            watchlist_path=state_dir / "watchlist.json",
            governance=cfg.get("governance"),
            build_commit=args.build_commit or git_head_short(target),
            run_kind=args.run_kind,
            sandbox_dir=Path(args.sandbox).expanduser().resolve() if args.sandbox else None,
            target_repo=target,
        )
        _print_json(_redact_for_writer("turing", rep) if args.writer_view else rep)
        return 0 if rep.get("passed", True) else 3

    if args.rec_cmd == "gvg-export":
        pairs = export_gold_vs_gold_pairs(
            state_dir,
            pools=tuple(p.strip() for p in args.pools.split(",") if p.strip()),
            tiers=tuple(t.strip() for t in args.tiers.split(",") if t.strip()),
            max_pairs=args.max_pairs,
        )
        _print_json(
            export_gold_vs_gold_packet(
                state_dir=state_dir,
                pairs=pairs,
                out_dir=Path(args.out_dir).expanduser().resolve(),
                domain=str(cfg.get("domain") or ""),
                shard_size=args.shard_size,
                max_doc_chars=args.max_doc_chars,
            )
        )
        return 0

    if args.rec_cmd == "gvg-import":
        run_id = args.run_id or make_run_id("gvg-host")
        sources = parse_verdict_specs(
            args.verdicts,
            single_path=args.verdicts_json,
            default_id=args.judge_id,
            default_family=args.judge_family,
        )
        rep = import_gold_vs_gold_verdicts(
            state_dir=state_dir,
            packet_dir=Path(args.packet_dir).expanduser().resolve(),
            verdict_sources=sources,
            run_dir=state_dir / "runs" / run_id,
            run_id=run_id,
        )
        _print_json(rep)
        return 0 if rep["all_judges_passed"] else 3

    if args.rec_cmd == "record":
        rec = record_reconstruct_run(
            ledger_path,
            run_id=args.run_id,
            build_commit=args.build_commit or git_head_short(target),
            baseline_ref=args.baseline_ref,
            doc_count=args.doc_count,
            win_rate=args.win_rate,
            ci95_low=args.ci95_low,
            ci95_high=args.ci95_high,
            judges=[x.strip() for x in args.judges.split(",") if x.strip()],
            writer_models=[x.strip() for x in args.writer_models.split(",") if x.strip()],
            passed=args.passed,
            notes=args.notes or "",
        )
        _print_json(rec)
        return 0

    if args.rec_cmd == "summarize":
        _print_json(summarize_reconstruct_runs(ledger_path))
        return 0
    return 1


def cmd_calibrate(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    rubric = load_rubric(target, cfg, Path(args.rubric) if args.rubric else None)

    if args.cal_cmd == "import":
        run_id = args.run_id or make_run_id("cal-host")
        sources = parse_verdict_specs(
            args.verdicts,
            single_path=args.verdicts_json,
            default_id=args.judge_id,
            default_family=args.judge_family,
        )
        rep = import_calibration_verdicts(
            target,
            cfg,
            rubric,
            packet_dir=Path(args.packet_dir).expanduser().resolve(),
            verdict_sources=sources,
            run_id=run_id,
        )
        _print_json(rep)
        return 0 if rep["calibration_report"]["all_reviewers_passed"] else 3

    gt_raw = args.ground_truth or (cfg.get("external_anchors") or {}).get("calibration_ground_truth")
    if not gt_raw:
        raise ValueError("Missing calibration ground truth path")
    gt_path = resolve_cli_input_path(target, state_dir, gt_raw)
    gt_data = json.loads(gt_path.read_text(encoding="utf-8"))

    if args.cal_cmd == "export":
        _print_json(
            export_blind_packets(
                target,
                cfg,
                rubric,
                gt_data,
                out_dir=Path(args.out_dir).expanduser().resolve(),
                seed=args.seed,
                split=args.split,
                mode=args.mode,
                open_persona=args.open_persona,
                strictness=getattr(args, "strictness", "standard"),
                shard_size=args.shard_size,
                gt_dir=gt_path.parent,
            )
        )
        return 0
    return 1


def cmd_audit_export(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    rubric = load_rubric(target, cfg, Path(args.rubric) if args.rubric else None)
    drafts_path = resolve_cli_input_path(target, state_dir, args.drafts_json)
    drafts_raw = json.loads(drafts_path.read_text(encoding="utf-8"))
    sb_p = Path(args.sandbox).expanduser().resolve() if getattr(args, "sandbox", "") else None
    if sb_p is not None and args.arm != "arm_b":
        raise ValueError(f"Refusing to bind --sandbox to audit-export of arm='{args.arm}' (must evaluate arm_b).")
    bound_hash, bound_sb_dir = (
        resolve_sandbox_binding(drafts_path, sandbox_dir=sb_p, expected_target=target)
        if args.arm == "arm_b"
        else ("", "")
    )
    is_sb_bound = bool(sb_p is not None or bound_sb_dir)
    sibling_tel = drafts_path.parent / "telemetry.json"
    tel_raw = None
    if args.telemetry:
        req_tel = resolve_cli_input_path(target, state_dir, args.telemetry).expanduser().resolve()
        if is_sb_bound and sibling_tel.is_file() and req_tel != sibling_tel.resolve():
            raise ValueError(
                "Refusing external --telemetry override on sandbox-bound audit-export "
                "(bound draft telemetry from sibling telemetry.json is authoritative)."
            )
        tel_raw = json.loads(req_tel.read_text(encoding="utf-8"))
    elif sibling_tel.is_file():
        tel_raw = json.loads(sibling_tel.read_text(encoding="utf-8"))
    lat_recs = extract_latency_records(drafts_raw=drafts_raw, telemetry_raw=tel_raw, arm=args.arm)
    ds_map: dict[str, dict[str, Any]] = {}
    if args.dataset:
        ds = json.loads(resolve_cli_input_path(target, state_dir, args.dataset).read_text(encoding="utf-8"))
        ds_docs = ds.get("docs") or []
        seen_ds_ids: set[str] = set()
        dup_ds_ids: list[str] = []
        for d in ds_docs:
            dcid = str(d.get("case_id") or "").strip()
            if dcid in seen_ds_ids:
                dup_ds_ids.append(dcid)
            seen_ds_ids.add(dcid)
            ds_map[dcid] = d
        if dup_ds_ids:
            raise ValueError(f"Dataset contains duplicate case_id(s): {sorted(set(dup_ds_ids))}")

    items: list[dict[str, str]] = []
    positive_meta: dict[str, dict[str, Any]] = {}
    missing_arm: list[str] = []
    for cid, val in sorted(drafts_raw.items()):
        if isinstance(val, dict):
            raw_txt = val.get(args.arm)
            if raw_txt is None and args.arm == "arm_b":
                raw_txt = val.get("text")
            if raw_txt is None:
                missing_arm.append(cid)
                continue
            txt = str(raw_txt)
        else:
            txt = str(val)
        meta = ds_map.get(cid) or {}
        live_raw_hash = ""
        live_stripped_hash = ""
        live_has_substantive_source = False
        if meta.get("reference_text") is not None and str(meta.get("reference_text")) != "":
            raw_ref = str(meta["reference_text"])
            if strip_web_chrome(raw_ref).strip():
                live_has_substantive_source = True
                live_raw_hash = canonical_text_hash(raw_ref)
                live_stripped_hash = canonical_text_hash(strip_web_chrome(raw_ref))
        elif meta.get("source_file"):
            sf_p = Path(str(meta["source_file"])).expanduser()
            if sf_p.is_file():
                raw_ref = sf_p.read_text(encoding="utf-8", errors="ignore")
                if strip_web_chrome(raw_ref).strip():
                    live_has_substantive_source = True
                    live_raw_hash = canonical_text_hash(raw_ref)
                    live_stripped_hash = canonical_text_hash(strip_web_chrome(raw_ref))
            elif is_sb_bound:
                raise FileNotFoundError(
                    f"Source file for dataset case '{cid}' is missing on sandbox-bound audit-export: {sf_p}"
                )
        stored_sha = str(meta.get("source_sha256") or "").strip()
        if stored_sha and live_raw_hash and stored_sha not in (live_raw_hash, live_stripped_hash):
            raise ValueError(
                f"Source file content drifted from frozen dataset source_sha256 for {cid} "
                f"({stored_sha[:12]} != {live_stripped_hash[:12]}). Re-extract holdout before running audit-export."
            )
        empty_hash = canonical_text_hash("")
        src_hash = stored_sha or live_stripped_hash or live_raw_hash
        if is_sb_bound:
            # Sandbox-bound audits MUST carry authentic non-empty source evidence (never empty/whitespace or dirty_brief fallback)!
            if not live_has_substantive_source or not src_hash or src_hash == empty_hash:
                raise ValueError(
                    f"Refusing sandbox-bound audit-export: dataset case '{cid}' lacks non-empty source_file or reference_text."
                )
        elif not src_hash and meta.get("dirty_brief"):
            src_hash = canonical_text_hash(str(meta["dirty_brief"]))
        t_entry = (tel_raw or {}).get(cid) if isinstance(tel_raw, dict) else None
        t_arm = (
            t_entry.get(args.arm)
            if isinstance(t_entry, dict) and isinstance(t_entry.get(args.arm), dict)
            else (t_entry if isinstance(t_entry, dict) else {})
        )
        positive_meta[cid] = {
            "source_sha256": src_hash or None,
            "must_preserve_facts": meta.get("must_preserve_facts") or [],
            "reference_chars": meta.get("reference_chars"),
            "skill_triggered": t_arm.get("skill_triggered") if isinstance(t_arm, dict) else None,
            "ref_reads_count": len(t_arm["ref_reads"]) if isinstance(t_arm, dict) and isinstance(t_arm.get("ref_reads"), list) else None,
        }
        item_row = {
            "case_id": cid,
            "source_sha256": src_hash,
            "genre": str(meta.get("genre") or "document"),
            "text": txt,
            "source_brief": (str(meta.get("user_prompt", "")) + "\n" + str(meta.get("dirty_brief", ""))).strip(),
        }
        if meta.get("incoming_context"):
            item_row["incoming_context"] = str(meta["incoming_context"])
        items.append(item_row)
    if not items:
        raise ValueError(f"No drafts found for arm '{args.arm}' in {drafts_path} (missing in: {', '.join(missing_arm[:10])})")
    if is_sb_bound:
        if not args.dataset or not ds_map:
            raise ValueError(
                "--dataset (with >=1 docs) is required for sandbox-bound audit-export so fact-retention and length-collapse guards stay active."
            )
        item_cids = {it["case_id"] for it in items}
        missing_ds = [cid for cid in ds_map if cid not in item_cids]
        if missing_ds:
            raise ValueError(
                f"Refusing sandbox-bound audit-export: drafts missing dataset case(s) {missing_ds}."
            )
        extra_drafts = [cid for cid in item_cids if cid not in ds_map]
        if extra_drafts:
            raise ValueError(
                f"Refusing sandbox-bound audit-export: drafts contain case(s) not in --dataset: {extra_drafts}."
            )
    bound_drafts_sha = sha256_text(drafts_path.read_text(encoding="utf-8"))
    rep = export_audit_packets(
        target,
        cfg,
        rubric,
        drafts_items=items,
        out_dir=Path(args.out_dir).expanduser().resolve(),
        open_persona=args.open_persona,
        strictness=getattr(args, "strictness", "auto"),
        latency_records=lat_recs,
        positive_meta=positive_meta,
        shard_size=args.shard_size,
        sandbox_dir=sb_p,
        bound_arm_b_tree_sha256=bound_hash,
        bound_sandbox_dir=bound_sb_dir,
        drafts_json_path=str(drafts_path.resolve()),
        bound_drafts_sha256=bound_drafts_sha,
        arm=args.arm,
    )
    if missing_arm:
        rep["skipped_missing_arm"] = missing_arm
    _print_json(rep)
    return 0


def cmd_audit_import(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    rubric = load_rubric(target, cfg, Path(args.rubric) if args.rubric else None)
    run_id = args.run_id or make_run_id("audit-host")
    chk_sources = parse_verdict_specs(
        args.checklist_verdicts,
        default_id=args.judge_id,
        default_family=args.judge_family,
    )
    opn_sources = parse_verdict_specs(
        args.open_verdicts,
        default_id=args.open_judge_id or args.judge_id,
        default_family=args.open_judge_family or args.judge_family,
    )
    rep = import_audit_verdicts(
        target,
        cfg,
        rubric,
        packet_dir=Path(args.packet_dir).expanduser().resolve(),
        checklist_sources=chk_sources,
        open_sources=opn_sources or None,
        run_id=run_id,
        run_kind=args.run_kind,
        min_progress_batch=args.min_progress_batch,
        require_certified=args.require_certified,
        sandbox_dir=Path(args.sandbox).expanduser().resolve() if args.sandbox else None,
    )
    _print_json(_redact_for_writer("audit", rep) if args.writer_view else rep)
    return 4 if (rep.get("dual_review_degraded") or not rep.get("audit_coverage_ok", True)) else 0


def cmd_visual(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    if args.vis_cmd == "inspect":
        art = Path(args.artifact).expanduser().resolve()
        suf = art.suffix.lower()
        if suf == ".xlsx":
            rep = inspect_xlsx_artifact(art)
            _print_json(rep)
            return 0 if rep["passed_structural"] else 2
        if suf == ".docx":
            out_d = Path(args.out_dir).expanduser().resolve() if args.out_dir else art.parent / f"{art.stem}_inspect"
            struct_cmd = ""
            render_cmd = ""
            fc_path: Path | None = None
            extra_fonts: list[str] = []
            try:
                cfg_opt = load_config(target, config_path=cfg_p)
                st_opt = Path(cfg_opt["_state_dir"])
                v_opt = cfg_opt.get("visual") or {}
                struct_cmd = str(v_opt.get("structural_audit_cmd") or "")
                render_cmd = str(v_opt.get("render_cmd") or "")
                fc_raw = str(v_opt.get("fontconfig_path") or "").strip()
                if fc_raw:
                    fc_path = resolve_cli_input_path(target, st_opt, fc_raw)
                extra_fonts = list(v_opt.get("extra_font_dirs") or [])
            except FileNotFoundError:
                pass
            rep = inspect_docx_artifact(
                art,
                target_repo=target,
                out_dir=out_d,
                render_pages=not args.no_render,
                structural_audit_cmd=struct_cmd,
                render_cmd=render_cmd,
                fontconfig_path=fc_path,
                extra_font_dirs=extra_fonts or None,
            )
            _print_json(rep)
            sa = rep.get("structural_audit") or {}
            rn = rep.get("render") or {}
            fr = rn.get("font_report") or {}
            render_ok = True
            if not args.no_render:
                mp_raw = rn.get("measured_pages")
                mp_ok = isinstance(mp_raw, int) and not isinstance(mp_raw, bool) and mp_raw > 0
                pp_raw = rn.get("png_paths")
                _PNG_SIG = b"\x89PNG\r\n\x1a\n"
                def _valid_png(fp: str) -> bool:
                    try:
                        p = Path(fp)
                        if not p.is_file() or p.stat().st_size < 64:
                            return False
                        with p.open("rb") as fh:
                            return fh.read(8) == _PNG_SIG
                    except OSError:
                        return False
                pp_ok = (
                    isinstance(pp_raw, list)
                    and mp_ok
                    and len(pp_raw) == mp_raw
                    and len({str(Path(x).resolve()) for x in pp_raw if isinstance(x, str)}) == mp_raw
                    and all(isinstance(x, str) and _valid_png(x) for x in pp_raw)
                )
                render_ok = (
                    bool(rn)
                    and rn.get("ok") is not False
                    and rn.get("passed") is not False
                    and rn.get("returncode", 0) == 0
                    and mp_ok
                    and pp_ok
                    and rn.get("cjk_fonts_ok") is not False
                    and fr.get("cjk_fonts_ok") is not False
                    and not rn.get("error")
                )
            docx_ok = (
                not rep.get("date_anomalies")
                and render_ok
                and (not sa or (sa.get("ok") is not False and sa.get("passed") is not False and sa.get("returncode", 0) == 0))
            )
            return 0 if docx_ok else 2
        raise ValueError(f"Unsupported artifact type for visual inspect: {art.suffix} (expected .docx or .xlsx)")

    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    vis_cfg = cfg.get("visual") or {}
    vrub_raw = args.visual_rubric or vis_cfg.get("rubric_path")
    if not vrub_raw:
        raise ValueError("Missing --visual-rubric or visual.rubric_path in config.json")
    vrmap = load_visual_rubric_map(resolve_cli_input_path(target, state_dir, vrub_raw))

    if args.vis_cmd == "merge":
        rubric = load_rubric(target, cfg)
        rmap = rubric_item_map(rubric)
        t_rows = load_validated_verdicts(Path(args.text_jsonl).expanduser().resolve(), rmap)
        v_rows = load_validated_visual_verdicts(
            Path(args.visual_jsonl).expanduser().resolve(), vrmap, require_provenance=not args.allow_legacy
        )
        wl = load_watchlist(state_dir / "watchlist.json")
        t_sum = summarize_verdicts(t_rows, rmap, watchlist=wl, governance=cfg["governance"])
        v_sum = summarize_visual_verdicts(v_rows, vrmap)
        rep = merge_text_and_visual_summaries(t_sum, v_sum)
        _print_json(rep)
        return 0 if rep["overall_release_ready"] else 2

    rows = load_validated_visual_verdicts(
        Path(args.jsonl).expanduser().resolve(), vrmap, require_provenance=not args.allow_legacy
    )
    if args.vis_cmd == "validate":
        _print_json({"valid": True, "records": len(rows)})
        return 0
    if args.vis_cmd == "summarize":
        _print_json(summarize_visual_verdicts(rows, vrmap))
        return 0
    if args.vis_cmd == "calibrate":
        gt_raw = args.ground_truth or vis_cfg.get("calibration_ground_truth")
        if not gt_raw:
            raise ValueError("Missing --ground-truth or visual.calibration_ground_truth in config.json")
        gt = json.loads(resolve_cli_input_path(target, state_dir, gt_raw).read_text(encoding="utf-8"))
        rep = score_visual_calibration(rows, gt, vrmap)
        _print_json(rep)
        return 0 if rep["all_reviewers_passed"] else 3
    return 1


def cmd_corpus_gate(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    det_cfg = cfg.get("deterministic") or {}
    linter_raw = args.linter or det_cfg.get("linter_script")
    if not linter_raw:
        # Legacy compatibility with deterministic_linters list/dict key
        legacy_linters = cfg.get("deterministic_linters")
        if isinstance(legacy_linters, list) and legacy_linters:
            first_l = legacy_linters[0]
            linter_raw = first_l.get("script") if isinstance(first_l, dict) else str(first_l)
        elif isinstance(legacy_linters, dict):
            linter_raw = (
                legacy_linters.get("linter_script")
                or legacy_linters.get("script")
                or next((v for v in legacy_linters.values() if isinstance(v, str) and v.strip()), None)
            )
    if not linter_raw:
        raise ValueError("Missing --linter or deterministic.linter_script in config.json")
    linter_p = resolve_cli_input_path(target, state_dir, str(linter_raw))
    cfg_extra = det_cfg.get("linter_args") or []
    if isinstance(cfg_extra, str):
        cfg_extra = [x for x in cfg_extra.split() if x]
    cli_extra = [x for x in (args.linter_args or "").split() if x]
    extra = list(cfg_extra) + cli_extra
    if args.bench_dataset:
        pub_tokens = det_cfg.get("public_genre_tokens")
        rep = run_script_audit_bench(
            linter_script=linter_p,
            dataset_path=Path(args.bench_dataset).expanduser().resolve(),
            extra_args=extra,
            auto_public_flag=bool(det_cfg.get("auto_public_flag", True)),
            public_flag=str(det_cfg.get("public_flag", "--public")),
            public_genre_tokens=tuple(pub_tokens) if pub_tokens else None,
        )
    else:
        cdir_raw = args.corpus_dir or (cfg.get("external_anchors") or {}).get("authoritative_corpus_dir")
        if not cdir_raw:
            raise ValueError("Missing --corpus-dir or external_anchors.authoritative_corpus_dir in config.json")
        pub_tokens = det_cfg.get("public_genre_tokens")
        rep = run_corpus_gate(
            linter_script=linter_p,
            corpus_dir=resolve_cli_input_path(target, state_dir, cdir_raw),
            extra_args=extra,
            auto_public_flag=bool(det_cfg.get("auto_public_flag", True)),
            public_flag=str(det_cfg.get("public_flag", "--public")),
            public_genre_tokens=tuple(pub_tokens) if pub_tokens else None,
        )
    _print_json(rep)
    return 0 if rep["passed"] else 2


def cmd_conveyor(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])

    if args.conv_cmd == "ingest":
        raw_text = Path(args.file).expanduser().read_text(encoding="utf-8")
        errata_spec = json.loads(args.errata_json) if args.errata_json else None
        human_miss_spec = json.loads(args.human_miss_json) if getattr(args, "human_miss_json", "") else None
        conv_cfg = cfg.get("conveyor") or {}
        rep = ingest_document(
            state_dir,
            doc_id=args.doc_id,
            title=args.title,
            raw_text=raw_text,
            pool=args.pool,
            genre=args.genre,
            purpose=args.purpose,
            issuer_name=args.issuer,
            quality_tier=args.tier,
            source_kind=args.source_kind,
            strict_screen=not args.no_screen,
            errata_spec=errata_spec,
            human_miss_spec=human_miss_spec,
            incoming_context=getattr(args, "incoming_context", ""),
            notes=args.notes,
            allow_update=bool(getattr(args, "allow_update", False)),
            custom_genre_rules=conv_cfg.get("genre_rules"),
            custom_tier_rules=conv_cfg.get("tier_rules"),
            extra_drop_patterns=conv_cfg.get("portal_drop_patterns"),
        )
        _print_json(rep)
        return 0 if rep["status"] in ("INGESTED", "UPDATED", "DUPLICATE_SKIPPED") else 2
    if args.conv_cmd == "stats":
        _print_json(summarize_conveyor(state_dir))
        return 0
    if args.conv_cmd == "promote":
        ids = [x.strip() for x in args.doc_ids.split(",") if x.strip()]
        _print_json(promote_pool(state_dir, ids, target_pool=args.to_pool, note=args.note))
        return 0
    if args.conv_cmd == "export-eval":
        out_p = Path(args.out).expanduser().resolve() if args.out else None
        rep = export_eval_specs(
            state_dir,
            pools=tuple(p.strip() for p in args.pools.split(",") if p.strip()),
            tiers=tuple(t.strip() for t in args.tiers.split(",") if t.strip()),
            max_docs=args.max_docs,
            allow_sealed=bool(args.allow_sealed),
            out_path=out_p,
        )
        _print_json(rep)
        return 0
    if args.conv_cmd == "export-calibration":
        limits = {}
        if args.high > 0:
            limits["high"] = args.high
        if args.medium > 0:
            limits["medium"] = args.medium
        if args.low > 0:
            limits["low"] = args.low
        default_rid = "R1.1"
        try:
            rub = load_rubric(target, cfg)
            fact_items = [it["id"] for it in rub.get("items") or [] if it.get("basis_type") == "fact"]
            if fact_items:
                default_rid = fact_items[0]
            elif rub.get("items"):
                default_rid = rub["items"][0]["id"]
        except Exception:
            pass
        out_p = Path(args.out).expanduser().resolve() if args.out else (state_dir / "calibration" / f"ground_truth_{args.split}.json")
        rep = export_calibration_ground_truth(
            state_dir,
            out_path=out_p,
            pools=tuple(p.strip() for p in args.pools.split(",") if p.strip()),
            split=args.split,
            max_per_tier=limits or None,
            default_rubric_id=default_rid,
        )
        _print_json(rep)
        return 0
    return 1


def cmd_sandbox(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg_opt = None
    if cfg_p is not None:
        # Never swallow FileNotFoundError when --config was explicitly provided!
        cfg_opt = load_config(target, config_path=cfg_p)
    else:
        try:
            cfg_opt = load_config(target, config_path=None)
        except FileNotFoundError:
            pass
    if args.sb_cmd == "create":
        extra_ex = list((cfg_opt.get("sandbox") or {}).get("exclude_paths") or []) if cfg_opt else []
        rep = create_sandbox(
            target,
            out_dir=Path(args.out_dir).expanduser().resolve(),
            baseline_ref=args.baseline,
            force=args.force,
            exclude_paths=extra_ex or None,
        )
        _print_json(rep)
        return 0
    if args.sb_cmd == "diff":
        _print_json(diff_sandbox(Path(args.sandbox).expanduser().resolve(), cfg=cfg_opt))
        return 0
    if args.sb_cmd == "promote":
        _print_json(
            promote_sandbox(
                Path(args.sandbox).expanduser().resolve(),
                expected_target=target,
                cfg=cfg_opt,
                dry_run=args.dry_run,
                force=args.force,
                allow_unverified=bool(args.allow_unverified),
            )
        )
        return 0
    if args.sb_cmd == "clean":
        _print_json(clean_sandbox(Path(args.sandbox).expanduser().resolve()))
        return 0
    return 1


def cmd_caliper_health(args: argparse.Namespace) -> int:
    target, cfg_p = _require_target(args)
    cfg = load_config(target, config_path=cfg_p)
    state_dir = Path(cfg["_state_dir"])
    active_rv = ""
    rmap: dict[str, dict[str, Any]] = {}
    try:
        rub = load_rubric(target, cfg)
        active_rv = str(rub.get("rubric_version") or "")
        rmap = rubric_item_map(rub)
    except Exception:
        active_rv = str((cfg.get("rubric") or {}).get("active_version") or "")
    persona_tag, _ = resolve_open_persona(cfg)
    cfg_strict = str((cfg.get("governance") or {}).get("open_strictness") or "auto").strip().lower()
    persona_hashes = accepted_open_persona_hashes(cfg, strictness=cfg_strict)
    out_dir = (
        Path(args.out_dir).expanduser().resolve()
        if args.out_dir
        else ((state_dir / "health") if getattr(args, "write", False) else None)
    )
    rep = build_caliper_health_report(
        state_dir,
        rubric_version=active_rv,
        open_persona=persona_tag,
        open_persona_hashes=persona_hashes,
        governance=cfg.get("governance"),
        rubric_map=rmap,
        out_dir=out_dir,
    )
    if args.markdown:
        print(rep["markdown"])
    else:
        _print_json({k: v for k, v in rep.items() if k != "markdown"})
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="RedPen — Offline double-loop calibration and adversarial evaluation engine for Agent Skills"
    )
    p.add_argument("--target", required=True, help="Path to target writing skill repository")
    p.add_argument("--config", default="", help="Optional explicit config.json path (overrides .redpen/ and sidecar)")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize RedPen profile (isolated external sidecar by default)")
    p_init.add_argument("--skill-name", default="")
    p_init.add_argument("--domain", default="general_writing")
    p_init.add_argument("--rules-root", default=".")
    p_init.add_argument("--entry-file", default="SKILL.md")
    p_init.add_argument("--leaf-glob", default="references/*.md")
    p_init.add_argument("--exclude-file", action="append", default=[])
    p_init.add_argument("--core-file", action="append", default=[])
    p_init.add_argument("--entry-max-chars", type=int, default=6000)
    p_init.add_argument("--leaf-max-chars", type=int, default=5500)
    p_init.add_argument("--total-max-chars", type=int, default=120000)
    p_init.add_argument("--corpus-dir", default="")
    p_init.add_argument("--sidecar", action="store_true", help="Store exam state in external sidecar (default)")
    p_init.add_argument("--in-repo", action="store_true", help="Store state inside <target>/.redpen/ instead of sidecar")
    p_init.add_argument("--open-persona", default="")
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_st = sub.add_parser("status", help="Inspect current stage, pending packets, blockers & copy-paste next commands")
    p_st.add_argument("--markdown", action="store_true", help="Render human/agent-readable Markdown checklist")
    p_st.set_defaults(func=cmd_status)

    p_ms = sub.add_parser("measure", help="Observational rule char-count telemetry & git diff delta")
    p_ms.add_argument("--diff-against", default=None)
    p_ms.set_defaults(func=cmd_measure)

    p_led = sub.add_parser("ledger", help="Validate, summarize, or score calibration on cold-review JSONL")
    lsub = p_led.add_subparsers(dest="ledger_cmd", required=True)
    for name in ("validate", "summarize", "calibrate"):
        sp = lsub.add_parser(name)
        sp.add_argument("jsonl")
        sp.add_argument("--rubric", default=None)
        if name == "summarize":
            sp.add_argument("--history-dir", default=None)
        if name == "calibrate":
            sp.add_argument("--ground-truth", default=None)
            sp.add_argument("--split", default="all", choices=["dev", "val", "all"])
        sp.set_defaults(func=cmd_ledger)

    p_wl = sub.add_parser("watchlist", help="Manage two-strike / cross-family promotion watchlist")
    wsub = p_wl.add_subparsers(dest="wl_cmd", required=True)
    pw_list = wsub.add_parser("list")
    pw_list.add_argument("--ready", action="store_true")
    pw_list.add_argument("--status", default=None)
    pw_list.set_defaults(func=cmd_watchlist)

    pw_ing = wsub.add_parser("ingest")
    pw_ing.add_argument("jsonl")
    pw_ing.set_defaults(func=cmd_watchlist)

    pw_pro = wsub.add_parser("promote")
    pw_pro.add_argument("failure_mode_id")
    pw_pro.add_argument("--carrier", required=True, choices=["L1_engine_or_script", "L2_domain_leaf", "L3_core_rule"])
    pw_pro.add_argument("--note", default="")
    pw_pro.add_argument("--force", action="store_true")
    pw_pro.set_defaults(func=cmd_watchlist)

    pw_ret = wsub.add_parser("retire")
    pw_ret.add_argument("failure_mode_id")
    pw_ret.add_argument("--note", default="")
    pw_ret.set_defaults(func=cmd_watchlist)

    p_od = sub.add_parser("open-diff", help="Compare frozen-checklist verdicts vs checklist-free adversarial verdicts")
    p_od.add_argument("checklist_jsonl")
    p_od.add_argument("open_jsonl")
    p_od.set_defaults(func=cmd_open_diff)

    p_ad = sub.add_parser("anchor-diff", help="Extract & summarize human edit diffs (draft -> human final)")
    asub = p_ad.add_subparsers(dest="ad_cmd", required=True)
    pa_ext = asub.add_parser("extract")
    pa_ext.add_argument("--draft", required=True)
    pa_ext.add_argument("--final", required=True)
    pa_ext.add_argument("--case-id", required=True)
    pa_ext.set_defaults(func=cmd_anchor_diff)

    pa_rec = asub.add_parser("record")
    pa_rec.add_argument("--case-id", required=True)
    pa_rec.add_argument("--genre", required=True)
    pa_rec.add_argument("--edits-json", required=True)
    pa_rec.add_argument("--untouched", default="")
    pa_rec.add_argument("--note", default="")
    pa_rec.set_defaults(func=cmd_anchor_diff)

    pa_sum = asub.add_parser("summarize")
    pa_sum.set_defaults(func=cmd_anchor_diff)

    pa_sr = asub.add_parser("surplus-record", help="Record human-surplus findings (issues human caught that strict reviewer missed)")
    pa_sr.add_argument("--run-id", required=True)
    pa_sr.add_argument("--human-found", type=int, required=True)
    pa_sr.add_argument("--machine-found", type=int, required=True)
    pa_sr.add_argument("--overlap-found", type=int, required=True)
    pa_sr.add_argument("--missed-json", default="")
    pa_sr.add_argument("--note", default="")
    pa_sr.set_defaults(func=cmd_anchor_diff)

    pa_ss = asub.add_parser("surplus-summary", help="Summarize human-surplus findings trend across rounds")
    pa_ss.set_defaults(func=cmd_anchor_diff)

    p_rc = sub.add_parser("reconstruct", help="Host-native sharded extract, per-case draft, AB/BA, Paired Turing & Gold-vs-Gold packets")
    rsub = p_rc.add_subparsers(dest="rec_cmd", required=True)

    pr_eexp = rsub.add_parser("extract-export", help="Export full source docs in shards for host dirty-brief extraction")
    pr_eexp.add_argument("--doc", action="append", default=[], help="genre:path or path (repeatable)")
    pr_eexp.add_argument("--eval-json", default="", help="Optional JSON exported by `conveyor export-eval --out ...`")
    pr_eexp.add_argument("--id-prefix", default="", help="Optional custom case_id prefix for --doc inputs (default: content-hash DOC_<hash>)")
    pr_eexp.add_argument("--default-genre", default="document")
    pr_eexp.add_argument("--out-dir", required=True)
    pr_eexp.add_argument("--shard-size", type=int, default=4)
    pr_eexp.add_argument("--max-doc-chars", type=int, default=0, help="0 = full untruncated document (default)")
    pr_eexp.set_defaults(func=cmd_reconstruct)

    pr_eimp = rsub.add_parser("extract-import", help="Assemble holdout dataset in external state_dir from 1+ brief shard files")
    pr_eimp.add_argument("--packet-dir", required=True)
    pr_eimp.add_argument("--briefs-json", action="append", required=True, help="Repeatable shard brief JSON path")
    pr_eimp.add_argument("--out", default="", help="Defaults to <state_dir>/datasets/holdout.json")
    pr_eimp.add_argument("--extractor-id", default="host_model")
    pr_eimp.set_defaults(func=cmd_reconstruct)

    pr_dexp = rsub.add_parser("draft-export", help="Export per-case blind briefs for 1-case-per-session host drafting")
    pr_dexp.add_argument("--dataset", required=True)
    pr_dexp.add_argument("--out-dir", required=True)
    pr_dexp.set_defaults(func=cmd_reconstruct)

    pr_dimp = rsub.add_parser("draft-import", help="Merge 1+ per-case arm_a and arm_b draft files into drafts.json + telemetry.json")
    pr_dimp.add_argument("--arm-a-json", action="append", default=[], help="Repeatable arm_a draft JSON path")
    pr_dimp.add_argument("--arm-b-json", action="append", required=True, help="Repeatable arm_b draft JSON path")
    pr_dimp.add_argument("--out", default="", help="Defaults to <state_dir>/datasets/drafts.json")
    pr_dimp.add_argument("--merge", action="store_true", help="Merge incrementally into existing drafts.json / telemetry.json")
    pr_dimp.add_argument("--telemetry-json", default="", help="Optional host-measured telemetry.json for verified provenance")
    pr_dimp.add_argument("--wall-sec", action="append", default=[], help="Repeatable host-measured wall time: case_id=sec or arm_a:case_id=sec")
    pr_dimp.add_argument("--packet-dir", default="", help="Optional draft packet dir to mark complete")
    pr_dimp.add_argument("--sandbox", default="", help="Optional sandbox dir to bind arm_b_candidate snapshot hash into telemetry.json")
    pr_dimp.set_defaults(func=cmd_reconstruct)

    pr_abexp = rsub.add_parser("ab-export", help="Export sharded AB/BA swapped pairwise packet for host-model judging")
    pr_abexp.add_argument("--dataset", required=True)
    pr_abexp.add_argument("--drafts-json", required=True)
    pr_abexp.add_argument("--out-dir", required=True)
    pr_abexp.add_argument("--max-pairs", type=int, default=0)
    pr_abexp.add_argument("--shard-size", type=int, default=4)
    pr_abexp.add_argument("--max-doc-chars", type=int, default=0)
    pr_abexp.add_argument("--sandbox", default="", help="Optional sandbox dir to lock arm_b_candidate snapshot hash before judging")
    pr_abexp.set_defaults(func=cmd_reconstruct)

    pr_abimp = rsub.add_parser("ab-import", help="Import AB/BA verdicts (merging shards per judge) and compute cluster-bootstrapped 95%% CI")
    pr_abimp.add_argument("--packet-dir", required=True)
    pr_abimp.add_argument("--verdicts", action="append", default=[], help="Repeatable: judge@family=shard.json (shards for same judge auto-merge)")
    pr_abimp.add_argument("--verdicts-json", default="", help="Single-judge verdict JSON path")
    pr_abimp.add_argument("--judge-id", default="host_judge")
    pr_abimp.add_argument("--judge-family", default="")
    pr_abimp.add_argument("--shadow-verdicts", action="append", default=[], help="Optional holdout shadow judge verdict(s)")
    pr_abimp.add_argument("--run-id", default="")
    pr_abimp.add_argument("--build-commit", default="")
    pr_abimp.add_argument("--baseline-ref", default="arm_a")
    pr_abimp.add_argument("--sandbox", default="", help="Optional sandbox dir to bind verified AB result to arm_b_candidate snapshot")
    pr_abimp.add_argument("--writer-view", action="store_true")
    pr_abimp.set_defaults(func=cmd_reconstruct)

    pr_texp = rsub.add_parser("turing-export", help="Export sharded symmetrically de-artifacted AB/BA packet for host Turing judging")
    pr_texp.add_argument("--dataset", required=True)
    pr_texp.add_argument("--drafts-json", required=True)
    pr_texp.add_argument("--arm", default="arm_b")
    pr_texp.add_argument("--out-dir", required=True)
    pr_texp.add_argument("--max-pairs", type=int, default=0)
    pr_texp.add_argument("--shard-size", type=int, default=4)
    pr_texp.add_argument("--max-doc-chars", type=int, default=0)
    pr_texp.add_argument("--sandbox", default="", help="Optional sandbox dir to lock arm_b_candidate snapshot hash before judging")
    pr_texp.set_defaults(func=cmd_reconstruct)

    pr_timp = rsub.add_parser("turing-import", help="Import host Turing verdicts (merging shards per judge) and harvest non-carrier clues")
    pr_timp.add_argument("--packet-dir", required=True)
    pr_timp.add_argument("--verdicts", action="append", default=[], help="Repeatable: judge@family=shard.json")
    pr_timp.add_argument("--verdicts-json", default="")
    pr_timp.add_argument("--judge-id", default="host_judge")
    pr_timp.add_argument("--judge-family", default="")
    pr_timp.add_argument("--shadow-verdicts", action="append", default=[], help="Optional shadow judge verdict(s)")
    pr_timp.add_argument("--run-id", default="")
    pr_timp.add_argument("--run-kind", default="auto", choices=["auto", "progress", "retest"])
    pr_timp.add_argument("--build-commit", default="")
    pr_timp.add_argument("--sandbox", default="", help="Optional sandbox dir to bind verified Turing result to arm_b_candidate snapshot")
    pr_timp.add_argument("--writer-view", action="store_true")
    pr_timp.set_defaults(func=cmd_reconstruct)

    pr_gvge = rsub.add_parser("gvg-export", help="Export sharded blind Real-vs-Real (Gold-vs-Gold) packet for host judge anti-bias audit")
    pr_gvge.add_argument("--out-dir", required=True)
    pr_gvge.add_argument("--pools", default="calibrate,retired")
    pr_gvge.add_argument("--tiers", default="high,medium")
    pr_gvge.add_argument("--max-pairs", type=int, default=6)
    pr_gvge.add_argument("--shard-size", type=int, default=4)
    pr_gvge.add_argument("--max-doc-chars", type=int, default=0)
    pr_gvge.set_defaults(func=cmd_reconstruct)

    pr_gvgi = rsub.add_parser("gvg-import", help="Import Real-vs-Real Turing verdicts (merging shards per judge)")
    pr_gvgi.add_argument("--packet-dir", required=True)
    pr_gvgi.add_argument("--verdicts", action="append", default=[], help="Repeatable: judge@family=shard.json")
    pr_gvgi.add_argument("--verdicts-json", default="")
    pr_gvgi.add_argument("--judge-id", default="host_judge")
    pr_gvgi.add_argument("--judge-family", default="")
    pr_gvgi.add_argument("--run-id", default="")
    pr_gvgi.set_defaults(func=cmd_reconstruct)

    pr_rec = rsub.add_parser("record")
    pr_rec.add_argument("--run-id", required=True)
    pr_rec.add_argument("--build-commit", default="")
    pr_rec.add_argument("--baseline-ref", required=True)
    pr_rec.add_argument("--doc-count", type=int, required=True)
    pr_rec.add_argument("--win-rate", type=float, required=True)
    pr_rec.add_argument("--ci95-low", type=float, required=True)
    pr_rec.add_argument("--ci95-high", type=float, required=True)
    pr_rec.add_argument("--judges", required=True)
    pr_rec.add_argument("--writer-models", required=True)
    pr_rec.add_argument("--passed", action="store_true")
    pr_rec.add_argument("--notes", default="")
    pr_rec.set_defaults(func=cmd_reconstruct)

    pr_sum = rsub.add_parser("summarize")
    pr_sum.set_defaults(func=cmd_reconstruct)

    p_cal = sub.add_parser("calibrate", help="Export sharded blind calibration packets and import 1+ host reviewer verdicts")
    csub = p_cal.add_subparsers(dest="cal_cmd", required=True)
    pc_exp = csub.add_parser("export", help="Export sharded blind calibration packet + prompt for host subagent(s)")
    pc_exp.add_argument("--out-dir", required=True)
    pc_exp.add_argument("--rubric", default=None)
    pc_exp.add_argument("--ground-truth", default=None)
    pc_exp.add_argument("--mode", default="checklist", choices=["checklist", "open"])
    pc_exp.add_argument("--open-persona", default="", choices=["", "strict_recipient", "strict_academic", "strict_editor"])
    pc_exp.add_argument("--strictness", default="auto", choices=["auto", "standard", "escalated"], help="Open mode strictness ('auto' escalates upon saturation; 'escalated' enables guilt-presumption + reverse-proof)")
    pc_exp.add_argument("--split", default="all", choices=["dev", "val", "all"])
    pc_exp.add_argument("--shard-size", type=int, default=5)
    pc_exp.add_argument("--seed", type=int, default=0, help="0 = OS cryptographic entropy (default)")
    pc_exp.set_defaults(func=cmd_calibrate)

    pc_imp = csub.add_parser("import", help="Import calibration verdicts (merging shards per judge) and score weighted FPR/Recall")
    pc_imp.add_argument("--packet-dir", required=True)
    pc_imp.add_argument("--verdicts", action="append", default=[], help="Repeatable: judge@family=shard.json (shards for same judge auto-merge)")
    pc_imp.add_argument("--verdicts-json", default="", help="Single-judge verdict JSON path")
    pc_imp.add_argument("--judge-id", default="host_judge")
    pc_imp.add_argument("--judge-family", default="")
    pc_imp.add_argument("--run-id", default="")
    pc_imp.add_argument("--rubric", default=None)
    pc_imp.set_defaults(func=cmd_calibrate)

    p_aexp = sub.add_parser("audit-export", help="Export sharded isolated checklist + adversarial open packets for host subagents")
    p_aexp.add_argument("--drafts-json", required=True)
    p_aexp.add_argument("--telemetry", default="")
    p_aexp.add_argument("--arm", default="arm_b")
    p_aexp.add_argument("--dataset", default="")
    p_aexp.add_argument("--open-persona", default="", choices=["", "strict_recipient", "strict_academic", "strict_editor"])
    p_aexp.add_argument("--strictness", default="auto", choices=["auto", "standard", "escalated"], help="Open strictness: 'auto' escalates to guilt-presumption + reverse-proof upon pass-rate saturation")
    p_aexp.add_argument("--rubric", default=None)
    p_aexp.add_argument("--shard-size", type=int, default=5)
    p_aexp.add_argument("--sandbox", default="", help="Optional sandbox dir to lock arm_b_candidate snapshot hash before judging")
    p_aexp.add_argument("--out-dir", required=True)
    p_aexp.set_defaults(func=cmd_audit_export)

    p_aimp = sub.add_parser("audit-import", help="Import host checklist + adversarial verdicts (merging shards), update watchlist & Goodhart guards")
    p_aimp.add_argument("--packet-dir", required=True)
    p_aimp.add_argument("--checklist-verdicts", action="append", required=True, help="Repeatable: judge@family=shard.json or plain path")
    p_aimp.add_argument("--open-verdicts", action="append", default=[], help="Repeatable: judge@family=shard.json or plain path")
    p_aimp.add_argument("--judge-id", default="host_judge")
    p_aimp.add_argument("--judge-family", default="")
    p_aimp.add_argument("--open-judge-id", default="")
    p_aimp.add_argument("--open-judge-family", default="")
    p_aimp.add_argument("--run-id", default="")
    p_aimp.add_argument("--run-kind", default="auto", choices=["auto", "progress", "retest"])
    p_aimp.add_argument("--min-progress-batch", type=int, default=12)
    p_aimp.add_argument("--require-certified", action="store_true")
    p_aimp.add_argument("--rubric", default=None)
    p_aimp.add_argument("--sandbox", default="", help="Optional sandbox dir to bind verified audit result to arm_b_candidate snapshot")
    p_aimp.add_argument("--writer-view", action="store_true")
    p_aimp.set_defaults(func=cmd_audit_import)

    p_vis = sub.add_parser("visual", help="Multimodal artifact inspection (DOCX/XLSX), visual ledger validation & merger")
    vsub = p_vis.add_subparsers(dest="vis_cmd", required=True)
    for name in ("validate", "summarize", "calibrate"):
        sp = vsub.add_parser(name)
        sp.add_argument("jsonl")
        sp.add_argument("--visual-rubric", default="")
        sp.add_argument("--allow-legacy", action="store_true")
        if name == "calibrate":
            sp.add_argument("--ground-truth", default="")
        sp.set_defaults(func=cmd_visual)
    pv_m = vsub.add_parser("merge", help="Merge text ledger and visual ledger into unified release readiness report")
    pv_m.add_argument("text_jsonl")
    pv_m.add_argument("visual_jsonl")
    pv_m.add_argument("--visual-rubric", default="")
    pv_m.add_argument("--allow-legacy", action="store_true")
    pv_m.set_defaults(func=cmd_visual)

    pv_i = vsub.add_parser("inspect", help="Inspect DOCX (SHA256, embedded media, 150-DPI PNG & PDF font check) or XLSX (formulas & errors)")
    pv_i.add_argument("artifact")
    pv_i.add_argument("--out-dir", default="")
    pv_i.add_argument("--no-render", action="store_true")
    pv_i.set_defaults(func=cmd_visual)

    p_cg = sub.add_parser("corpus-gate", help="Deterministic zero-judge corpus FP gate or error-injection script benchmark")
    p_cg.add_argument("--linter", default="")
    p_cg.add_argument("--linter-args", default="")
    p_cg.add_argument("--corpus-dir", default="")
    p_cg.add_argument("--bench-dataset", default="")
    p_cg.set_defaults(func=cmd_corpus_gate)

    p_cv = sub.add_parser("conveyor", help="Outer-loop 4-pool one-way real-document conveyor belt (3-tier quality weighted)")
    cvsub = p_cv.add_subparsers(dest="conv_cmd", required=True)
    pcv_i = cvsub.add_parser("ingest", help="Ingest a real document into the conveyor with cleanliness screening & SHA256 dedup")
    pcv_i.add_argument("--doc-id", required=True)
    pcv_i.add_argument("--title", required=True)
    pcv_i.add_argument("--file", required=True)
    pcv_i.add_argument("--pool", default="sealed", choices=["sealed", "eval", "calibrate", "retired"])
    pcv_i.add_argument("--genre", default="")
    pcv_i.add_argument("--purpose", default="")
    pcv_i.add_argument("--issuer", default="")
    pcv_i.add_argument("--tier", default="", choices=["", "high", "medium", "low"])
    pcv_i.add_argument("--source-kind", default="real_clean", choices=["real_clean", "official_errata", "human_miss"])
    pcv_i.add_argument("--errata-json", default="")
    pcv_i.add_argument("--human-miss-json", default="", help="JSON spec for subtle human_miss calibration controls")
    pcv_i.add_argument("--incoming-context", default="", help="Optional known incoming request/context for redundancy auditing")
    pcv_i.add_argument("--no-screen", action="store_true")
    pcv_i.add_argument("--allow-update", action="store_true", help="Allow updating an existing doc_id in place without moving backwards")
    pcv_i.add_argument("--notes", default="")
    pcv_i.set_defaults(func=cmd_conveyor)

    pcv_s = cvsub.add_parser("stats")
    pcv_s.set_defaults(func=cmd_conveyor)

    pcv_p = cvsub.add_parser("promote")
    pcv_p.add_argument("--doc-ids", required=True)
    pcv_p.add_argument("--to-pool", required=True, choices=["eval", "calibrate", "retired"])
    pcv_p.add_argument("--note", default="")
    pcv_p.set_defaults(func=cmd_conveyor)

    pcv_ev = cvsub.add_parser("export-eval", help="Export eval-pool real documents (balanced by length) for reconstruct extract-export")
    pcv_ev.add_argument("--pools", default="eval")
    pcv_ev.add_argument("--tiers", default="high,medium,low")
    pcv_ev.add_argument("--max-docs", type=int, default=12)
    pcv_ev.add_argument("--allow-sealed", action="store_true")
    pcv_ev.add_argument("--out", default="")
    pcv_ev.set_defaults(func=cmd_conveyor)

    pcv_e = cvsub.add_parser("export-calibration")
    pcv_e.add_argument("--out", default="", help="Defaults to <state_dir>/calibration/ground_truth_<split>.json")
    pcv_e.add_argument("--pools", default="calibrate")
    pcv_e.add_argument("--split", default="val", choices=["dev", "val", "all"])
    pcv_e.add_argument("--high", type=int, default=0)
    pcv_e.add_argument("--medium", type=int, default=0)
    pcv_e.add_argument("--low", type=int, default=0)
    pcv_e.set_defaults(func=cmd_conveyor)

    p_sb = sub.add_parser("sandbox", help="Manage isolated temporary skill repo for baseline vs candidate evolution")
    sbsub = p_sb.add_subparsers(dest="sb_cmd", required=True)
    psb_c = sbsub.add_parser("create", help="Create isolated arm_a_baseline and editable arm_b_candidate copies")
    psb_c.add_argument("--out-dir", required=True)
    psb_c.add_argument("--baseline", default="WORKING_TREE", help="Git ref (e.g. HEAD) or WORKING_TREE")
    psb_c.add_argument("--force", action="store_true")
    psb_c.set_defaults(func=cmd_sandbox)

    psb_d = sbsub.add_parser("diff", help="Diff arm_a_baseline vs arm_b_candidate and check rule budget delta")
    psb_d.add_argument("--sandbox", required=True)
    psb_d.set_defaults(func=cmd_sandbox)

    psb_p = sbsub.add_parser("promote", help="Promote verified candidate edits from sandbox back to target skill repo")
    psb_p.add_argument("--sandbox", required=True)
    psb_p.add_argument("--dry-run", action="store_true")
    psb_p.add_argument("--force", action="store_true")
    psb_p.add_argument("--allow-unverified", action="store_true", help="Explicitly override snapshot evaluation binding")
    psb_p.set_defaults(func=cmd_sandbox)

    psb_x = sbsub.add_parser("clean", help="Delete temporary sandbox workspace")
    psb_x.add_argument("--sandbox", required=True)
    psb_x.set_defaults(func=cmd_sandbox)

    p_ch = sub.add_parser("caliper-health", help="Build unified outer-loop Caliper Health Scorecard (read-only unless --write or --out-dir is passed)")
    p_ch.add_argument("--out-dir", default="")
    p_ch.add_argument("--write", action="store_true", help="Write caliper_health.json and caliper_health.md into <STATE_DIR>/health/")
    p_ch.add_argument("--markdown", action="store_true")
    p_ch.set_defaults(func=cmd_caliper_health)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
