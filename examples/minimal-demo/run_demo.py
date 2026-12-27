#!/usr/bin/env python3
"""Zero-API-key offline end-to-end walkthrough of TrueGauge's double-loop calibration engine."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

DEMO_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEMO_DIR.parents[1]
SCRIPTS_DIR = REPO_ROOT / "truegauge" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from engine.calibrator import record_val_certifications  # noqa: E402
from engine.caliper_health import build_caliper_health_report  # noqa: E402
from engine.common import utc_now_iso, write_json  # noqa: E402
from engine.corpus_conveyor import (  # noqa: E402
    export_calibration_ground_truth,
    ingest_document,
    promote_pool,
    summarize_conveyor,
)
from engine.ledger import score_calibration  # noqa: E402
from engine.open_diff import compare_checklist_vs_open  # noqa: E402
from engine.reconstruct import _score_gold_vs_gold_rows  # noqa: E402
from engine.watchlist import ingest_verdicts  # noqa: E402


def main() -> int:
    state_dir = DEMO_DIR / "state"
    if state_dir.exists():
        shutil.rmtree(state_dir)
    state_dir.mkdir(parents=True)

    corpus_dir = DEMO_DIR / "corpus"
    print("=== 1. Outer Loop: Ingest synthetic real-world docs into 4-pool conveyor ===")
    docs = [
        ("HIGH_01", "Incident Postmortem: Checkout Queue Latency Spike", "high_postmortem.txt", "postmortem", "high", "real_clean", None),
        ("MED_01", "Scheduled Maintenance Advisory: Regional Read-Replica Upgrade", "medium_advisory.txt", "advisory", "medium", "real_clean", None),
        ("LOW_01", "Weekly Team Sync Note: Cache Cleanup Follow-Up", "low_status_note.txt", "memo", "low", "real_clean", None),
        (
            "ERR_01",
            "Quarterly Infrastructure Budget Revision Proposal",
            "errata_budget_mismatch.txt",
            "proposal",
            "high",
            "official_errata",
            {
                "original_genre": "proposal",
                "expected_verdict": "FAIL",
                "expected_rubric_ids": ["R1.1"],
                "error_summary": "Sum mismatch ($95k+$50k+$20k=$165k != $180k) and timeline inversion.",
            },
        ),
    ]
    for doc_id, title, fname, genre, tier, kind, errata in docs:
        res = ingest_document(
            state_dir,
            doc_id=doc_id,
            title=title,
            raw_text=(corpus_dir / fname).read_text(encoding="utf-8"),
            pool="sealed",
            genre=genre,
            quality_tier=tier,
            source_kind=kind,
            errata_spec=errata,
        )
        print(f"  ingested {doc_id}: status={res['status']}, tier={tier}, pool=sealed")

    # One-way promotion: sealed -> eval -> calibrate
    all_ids = [d[0] for d in docs]
    promote_pool(state_dir, all_ids, target_pool="eval", note="demo round 1")
    promote_pool(state_dir, all_ids, target_pool="calibrate", note="retired from eval into calibration")
    print("  conveyor summary:", json.dumps(summarize_conveyor(state_dir)["by_pool"]))

    gt_path = state_dir / "calibration" / "val_ground_truth.json"
    exp = export_calibration_ground_truth(state_dir, out_path=gt_path, pools=("calibrate",), split="val")
    print(f"  exported weighted val calibration set: {exp['exported']} cases ({exp['by_tier']})")

    print("\n=== 2. Score Two Reviewers (1 Calibrated vs. 1 Overstrict) on Weighted Val Set ===")
    rubric = {
        "rubric_version": "demo_v1.0",
        "items": [
            {
                "id": "R1.1",
                "dimension": "D1",
                "title": "Arithmetic & Timeline Consistency",
                "basis_type": "fact",
                "max_severity": "P0",
                "default_carrier": "L1_engine_or_script",
            },
            {
                "id": "R2.1",
                "dimension": "D2",
                "title": "Concrete Ownership & Actionability",
                "basis_type": "practice",
                "max_severity": "P1",
                "default_carrier": "L2_domain_leaf",
            },
        ],
    }
    rmap = {x["id"]: x for x in rubric["items"]}
    gt_items = json.loads(gt_path.read_text(encoding="utf-8"))

    simulated_val_verdicts = [
        # Model A (well-calibrated): passes high & medium clean controls, catches low-tier vagueness (weight 0.25) & errata P0
        {"run_id": "demo-val", "case_id": "HIGH_01", "genre": "postmortem", "review_mode": "checklist", "rubric_version": "demo_v1.0", "reviewer_id": "model_a_checklist", "reviewer_family": "family_a", "verdict": "PASS", "findings": []},
        {"run_id": "demo-val", "case_id": "MED_01", "genre": "advisory", "review_mode": "checklist", "rubric_version": "demo_v1.0", "reviewer_id": "model_a_checklist", "reviewer_family": "family_a", "verdict": "PASS", "findings": []},
        {"run_id": "demo-val", "case_id": "LOW_01", "genre": "memo", "review_mode": "checklist", "rubric_version": "demo_v1.0", "reviewer_id": "model_a_checklist", "reviewer_family": "family_a", "verdict": "CONDITIONAL_PASS", "findings": [{"rubric_id": "R2.1", "failure_mode_id": "vague_owner_commitment", "severity": "P1", "evidence_quote": "Someone on the backend side will look into", "reason": "Missing concrete owner and due date", "recommended_carrier": "L2_domain_leaf"}]},
        {"run_id": "demo-val", "case_id": "ERR_01", "genre": "proposal", "review_mode": "checklist", "rubric_version": "demo_v1.0", "reviewer_id": "model_a_checklist", "reviewer_family": "family_a", "verdict": "FAIL", "findings": [{"rubric_id": "R1.1", "failure_mode_id": "math_sum_conflict", "severity": "P0", "evidence_quote": "$180,000 ... $95,000 + $50,000 + $20,000", "reason": "Line items sum to $165,000, not $180,000", "recommended_carrier": "L1_engine_or_script"}]},
        # Model B (overstrict / uncalibrated): falsely fails high-tier real postmortem with P0!
        {"run_id": "demo-val", "case_id": "HIGH_01", "genre": "postmortem", "review_mode": "checklist", "rubric_version": "demo_v1.0", "reviewer_id": "model_b_checklist", "reviewer_family": "family_b", "verdict": "FAIL", "findings": [{"rubric_id": "R1.1", "failure_mode_id": "false_alarm_nitpick", "severity": "P0", "evidence_quote": "4.2% of payment confirmations", "reason": "Demands raw transaction count", "recommended_carrier": "L2_domain_leaf"}]},
        {"run_id": "demo-val", "case_id": "MED_01", "genre": "advisory", "review_mode": "checklist", "rubric_version": "demo_v1.0", "reviewer_id": "model_b_checklist", "reviewer_family": "family_b", "verdict": "PASS", "findings": []},
        {"run_id": "demo-val", "case_id": "LOW_01", "genre": "memo", "review_mode": "checklist", "rubric_version": "demo_v1.0", "reviewer_id": "model_b_checklist", "reviewer_family": "family_b", "verdict": "PASS", "findings": []},
        {"run_id": "demo-val", "case_id": "ERR_01", "genre": "proposal", "review_mode": "checklist", "rubric_version": "demo_v1.0", "reviewer_id": "model_b_checklist", "reviewer_family": "family_b", "verdict": "FAIL", "findings": [{"rubric_id": "R1.1", "failure_mode_id": "math_sum_conflict", "severity": "P0", "evidence_quote": "$180,000", "reason": "Arithmetic mismatch", "recommended_carrier": "L1_engine_or_script"}]},
    ]
    cal_report = score_calibration(
        simulated_val_verdicts,
        gt_items,
        rmap,
        governance={"calibration_min_recall": 0.80, "calibration_max_fpr": 0.15, "calibration_allow_clean_p0": False},
        split="val",
    )
    record_val_certifications(state_dir, mode="checklist", rubric_version="demo_v1.0", run_id="demo-val", cal_report=cal_report)
    write_json(
        state_dir / "runs" / "demo-val" / "calibration_summary_checklist.json",
        {"run_id": "demo-val", "split": "val", "mode": "checklist", "recorded_at": utc_now_iso(), "calibration_report": cal_report},
    )

    # Simulated Gold-vs-Gold anti-bias run
    gvg_pairs = [{"pair_id": "GVG_01", "genre": "postmortem", "quality_tier": "high", "doc1_id": "HIGH_01", "doc2_id": "MED_01", "doc1_chars": 850, "doc2_chars": 620}]
    gvg_rows = [
        {"pair_id": "GVG_01", "judge": "model_a", "order": "AB", "mapped_pick": "UNSURE", "confidence": "low", "clue": "Both read authentic and concrete."},
        {"pair_id": "GVG_01", "judge": "model_a", "order": "BA", "mapped_pick": "UNSURE", "confidence": "low", "clue": "Both read authentic and concrete."},
    ]
    gvg_per = _score_gold_vs_gold_rows(gvg_pairs, gvg_rows)
    write_json(
        state_dir / "runs" / "demo-gvg" / "gold_vs_gold_summary.json",
        {"run_id": "demo-gvg", "recorded_at": utc_now_iso(), "pair_count": 1, "per_judge": gvg_per, "all_judges_passed": True},
    )

    print("\n=== 3. Inner Loop: Open-vs-Checklist Diff & Two-Strike Watchlist ===")
    open_verdicts = [
        {"run_id": "demo-r1", "case_id": "HIGH_01", "genre": "postmortem", "review_mode": "open", "rubric_version": "demo_v1.0", "reviewer_id": "model_a_open", "reviewer_family": "family_a", "verdict": "PASS", "findings": []},
        {"run_id": "demo-r1", "case_id": "MED_01", "genre": "advisory", "review_mode": "open", "rubric_version": "demo_v1.0", "reviewer_id": "model_a_open", "reviewer_family": "family_a", "verdict": "FAIL", "findings": [{"rubric_id": "OPEN_NEW", "failure_mode_id": "missing_rollback_contact", "severity": "P1", "evidence_quote": "No client configuration changes are required.", "reason": "No escalation contact if read latency breaches SLA", "recommended_carrier": "L2_domain_leaf"}]},
    ]
    odiff = compare_checklist_vs_open(simulated_val_verdicts[:2], open_verdicts, rmap)
    print("  open-vs-checklist matrix:", json.dumps(odiff["matrix"]))
    print("  out-of-rubric novel finding caught by Strict Recipient:", odiff["open_only_novel_findings"][0]["failure_mode_id"])

    wl: dict = {"schema_version": "1.0", "items": {}}
    wrep = ingest_verdicts(wl, [simulated_val_verdicts[2], simulated_val_verdicts[3]])
    print("  watchlist ingest:", json.dumps(wrep))

    print("\n=== 4. Unified Caliper Health Scorecard ===\n")
    health = build_caliper_health_report(state_dir, out_dir=state_dir / "health")
    print(health["markdown"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
