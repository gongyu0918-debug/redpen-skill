"""Comprehensive unit and end-to-end tests for TrueGauge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "truegauge" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine.anchor_diff import extract_human_diff, record_human_edits, summarize_human_edits  # noqa: E402
from engine.calibrator import (  # noqa: E402
    _apply_latency_penalty_to_open_verdict,
    _apply_strict_recipient_gates,
    _sanitize_verdict,
    _snap_to_canonical_mode,
    build_open_prompt,
    check_reviewer_certifications,
    export_blind_packets,
    infer_recipient_role,
    record_val_certifications,
    resolve_open_persona,
    strip_web_chrome,
)
from engine.caliper_health import build_caliper_health_report  # noqa: E402
from engine.corpus_conveyor import (  # noqa: E402
    classify_quality_tier,
    export_calibration_ground_truth,
    export_gold_vs_gold_pairs,
    ingest_document,
    promote_pool,
    screen_document_cleanliness,
    summarize_conveyor,
)
from engine.latency_ux import compute_length_budget, evaluate_draft_latency  # noqa: E402
from engine.ledger import score_calibration, summarize_verdicts, validate_verdict  # noqa: E402
from engine.llm_runner import (  # noqa: E402
    call_model_json,
    enforce_premium_quota,
    is_policy_refusal,
    is_provider_error,
    resolve_model_entry,
    resolve_model_spec,
)
from engine.open_diff import compare_checklist_vs_open  # noqa: E402
from engine.reconstruct import (  # noqa: E402
    _build_turing_pair_prompt,
    _fact_token_recall,
    detect_reward_hacking,
    evaluate_length_guard,
    export_gold_vs_gold_packet,
    export_turing_blind_packet,
    harvest_turing_clues,
    import_gold_vs_gold_verdicts,
    import_turing_verdicts,
    normalize_for_turing_pair,
    paired_bootstrap_win_ci,
)
from engine.visual_ledger import (  # noqa: E402
    inspect_docx_artifact,
    inspect_pdf_fonts,
    inspect_xlsx_artifact,
    merge_text_and_visual_summaries,
    summarize_visual_verdicts,
    validate_visual_verdict,
)
from engine.watchlist import ingest_open_findings, ingest_turing_clues, ingest_verdicts, promote_item, retire_item  # noqa: E402

SAMPLE_RUBRIC = {
    "rubric_version": "v1.0",
    "domain": "general_writing",
    "frozen_at": "2026-12-28",
    "items": [
        {
            "id": "R1.1",
            "dimension": "D1",
            "title": "Arithmetic and numeric integrity",
            "basis_type": "fact",
            "max_severity": "P0",
            "default_carrier": "L1_engine_or_script",
            "canonical_modes": ["math_sum_conflict", "pct_vs_pp_confusion"],
            "criteria": "Line items, totals, percentages, and dates must be internally consistent.",
        },
        {
            "id": "R2.1",
            "dimension": "D2",
            "title": "Concrete section headings",
            "basis_type": "practice",
            "max_severity": "P1",
            "default_carrier": "L3_core_rule",
            "criteria": "Headings must carry substantive topics rather than empty slogans.",
        },
        {
            "id": "R3.1",
            "dimension": "D3",
            "title": "Restrained parenthetical clutter",
            "basis_type": "style",
            "max_severity": "P1",
            "default_carrier": "L3_core_rule",
            "criteria": "Integrate parenthetical explanations naturally into prose.",
        },
    ],
}
RMAP = {x["id"]: x for x in SAMPLE_RUBRIC["items"]}


def _make_verdict(
    *,
    run_id: str = "r1",
    case_id: str = "C01",
    genre: str = "report",
    mode: str = "checklist",
    reviewer_id: str = "rev_a",
    family: str = "openai",
    verdict: str = "PASS",
    findings: list | None = None,
) -> dict:
    return {
        "run_id": run_id,
        "case_id": case_id,
        "genre": genre,
        "review_mode": mode,
        "rubric_version": "v1.0",
        "reviewer_id": reviewer_id,
        "reviewer_family": family,
        "verdict": verdict,
        "findings": findings or [],
    }


class TestLLMRunnerDecoupling(unittest.TestCase):
    def test_model_resolution_and_custom_registry(self) -> None:
        self.assertEqual(resolve_model_spec("openai:gpt-4.1"), ("openai", "gpt-4.1", "openai"))
        self.assertEqual(resolve_model_spec("openai:deepseek-chat"), ("openai", "deepseek-chat", "deepseek"))
        self.assertEqual(resolve_model_spec("anthropic:claude-sonnet-4-5"), ("anthropic", "claude-sonnet-4-5", "anthropic"))
        self.assertEqual(resolve_model_spec("codex:o3@medium"), ("codex", "o3@medium", "openai"))
        self.assertEqual(resolve_model_spec("claude:sonnet"), ("claude", "sonnet", "anthropic"))
        self.assertEqual(resolve_model_spec("gemini:gemini-2.5-pro"), ("gemini", "gemini-2.5-pro", "google"))

        reg = {
            "fast-local": {
                "backend": "openai",
                "model": "qwen2.5:14b",
                "family": "qwen",
                "tier": "standard",
                "base_url": "http://127.0.0.1:11434/v1",
            }
        }
        entry = resolve_model_entry("fast-local", registry=reg)
        self.assertEqual(entry["backend"], "openai")
        self.assertEqual(entry["family"], "qwen")
        self.assertEqual(entry["tier"], "standard")

    def test_openai_and_anthropic_http_runners_mocked(self) -> None:
        class _FakeResp:
            def __init__(self, body: dict) -> None:
                self._raw = json.dumps(body).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "ANTHROPIC_API_KEY": "test-key"}):
            with mock.patch(
                "urllib.request.urlopen",
                return_value=_FakeResp({"choices": [{"message": {"content": '{"verdict": "PASS", "findings": []}'}}]}),
            ):
                obj, _ = call_model_json("openai:gpt-4.1", "audit this")
                self.assertEqual(obj, {"verdict": "PASS", "findings": []})

            with mock.patch(
                "urllib.request.urlopen",
                return_value=_FakeResp({"content": [{"type": "text", "text": '{"verdict": "PASS", "findings": []}'}]}),
            ):
                obj2, _ = call_model_json("anthropic:claude-sonnet-4-5", "audit this")
                self.assertEqual(obj2, {"verdict": "PASS", "findings": []})

    def test_quota_guard_and_error_detectors(self) -> None:
        q = enforce_premium_quota(["openai:gpt-4.1", "openai:deepseek-chat"], calls_per_model=10, max_premium_calls=15, context="test")
        self.assertEqual(q["premium_calls"], 10)
        self.assertEqual(q["standard_calls"], 10)
        with self.assertRaises(ValueError):
            enforce_premium_quota(["openai:gpt-4.1", "anthropic:claude-sonnet-4-5"], calls_per_model=10, max_premium_calls=15)
        self.assertTrue(is_provider_error("ERROR: HTTP 429 rate limit exceeded"))
        self.assertTrue(is_policy_refusal("I cannot assist with this request due to content policy."))
        self.assertFalse(is_policy_refusal('{"verdict": "PASS", "findings": []}'))


class TestLedgerWatchlistAndConveyor(unittest.TestCase):
    def test_severity_cap_and_weighted_calibration(self) -> None:
        bad_cap = _make_verdict(
            verdict="FAIL",
            findings=[
                {
                    "rubric_id": "R2.1",
                    "failure_mode_id": "empty_heading",
                    "severity": "P0",
                    "evidence_quote": "Overview",
                    "reason": "Too generic",
                    "recommended_carrier": "L3_core_rule",
                }
            ],
        )
        self.assertTrue(any("capped at P1" in e for e in validate_verdict(bad_cap, RMAP)))

        gt = [
            {"case_id": "H1", "split": "val", "quality_tier": "high", "quality_weight": 1.0, "chars": 1500, "expected_verdict": "PASS", "expected_rubric_ids": []},
            {"case_id": "M1", "split": "val", "quality_tier": "medium", "quality_weight": 0.6, "chars": 1400, "expected_verdict": "PASS", "expected_rubric_ids": []},
            {"case_id": "L1", "split": "val", "quality_tier": "low", "quality_weight": 0.25, "chars": 300, "expected_verdict": "PASS", "expected_rubric_ids": []},
            {"case_id": "ERR1", "split": "val", "quality_tier": "high", "quality_weight": 1.0, "source_kind": "official_errata", "expected_verdict": "FAIL", "expected_rubric_ids": ["R1.1"]},
        ]
        rows = [
            _make_verdict(case_id="H1", verdict="PASS"),
            _make_verdict(case_id="M1", verdict="PASS"),
            _make_verdict(
                case_id="L1",
                verdict="CONDITIONAL_PASS",
                findings=[{"rubric_id": "R2.1", "failure_mode_id": "empty_heading", "severity": "P1", "evidence_quote": "Update", "reason": "Vague", "recommended_carrier": "L2_domain_leaf"}],
            ),
            _make_verdict(
                case_id="ERR1",
                verdict="FAIL",
                findings=[{"rubric_id": "R1.1", "failure_mode_id": "math_sum_conflict", "severity": "P0", "evidence_quote": "95+50+20=180", "reason": "Sum mismatch", "recommended_carrier": "L1_engine_or_script"}],
            ),
        ]
        rep = score_calibration(rows, gt, RMAP, governance={"calibration_max_fpr": 0.15}, split="val")
        rv = rep["per_reviewer"]["rev_a"]
        self.assertEqual(rv["defect_recall"], 1.0)
        self.assertEqual(rv["errata_recall"], 1.0)
        self.assertEqual(rv["high_tier_fpr"], 0.0)
        self.assertEqual(rv["high_tier_p0_cases"], 0)
        self.assertAlmostEqual(rv["weighted_clean_fpr"], round(0.25 / 1.85, 4), places=4)
        self.assertTrue(rv["tier_monotonicity_ok"])
        self.assertTrue(rv["passed_gate"])

    def test_four_pool_conveyor_one_way_and_cleanliness(self) -> None:
        self.assertFalse(screen_document_cleanliness(title="Notice", text="See attached file for details.")["passed"])
        self.assertFalse(screen_document_cleanliness(title="Valid Advisory", text="Normal paragraph content. " * 20 + "Click here to buy with limited time offer!")["passed"])
        self.assertEqual(classify_quality_tier(explicit_tier="high")[0:2], ("high", 1.0))

        with tempfile.TemporaryDirectory() as td:
            st = Path(td)
            txt = (
                "On March 14, 2026 between 14:12 and 14:39 UTC, elevated lock contention delayed 4.2% of checkout confirmations. "
                "The engineering team reverted worker concurrency from 64 to 16 and added automated pool saturation alerts."
            )
            r1 = ingest_document(st, doc_id="D1", title="Checkout Latency Postmortem", raw_text=txt, pool="sealed", genre="postmortem", quality_tier="high")
            self.assertEqual(r1["status"], "INGESTED")
            r_dup = ingest_document(st, doc_id="D1_DUP", title="Duplicate", raw_text=txt, pool="sealed", genre="postmortem", quality_tier="high")
            self.assertEqual(r_dup["status"], "DUPLICATE_SKIPPED")

            promote_pool(st, ["D1"], target_pool="eval")
            promote_pool(st, ["D1"], target_pool="calibrate")
            with self.assertRaises(ValueError):
                promote_pool(st, ["D1"], target_pool="eval")
            with self.assertRaises(ValueError):
                export_calibration_ground_truth(st, out_path=st / "bad.json", pools=("sealed",))
            self.assertEqual(summarize_conveyor(st)["by_pool"]["calibrate"], 1)

    def test_watchlist_open_diff_anchor_diff_and_recurrence(self) -> None:
        wl: dict = {"schema_version": "1.0", "items": {}}
        f_soft = [{"rubric_id": "R2.1", "failure_mode_id": "empty_heading", "severity": "P1", "evidence_quote": "Update", "reason": "Empty", "recommended_carrier": "L3_core_rule"}]
        f_hard = [{"rubric_id": "R1.1", "failure_mode_id": "math_sum_conflict", "severity": "P0", "evidence_quote": "1+1=3", "reason": "Wrong sum", "recommended_carrier": "L1_engine_or_script"}]

        ingest_verdicts(wl, [_make_verdict(run_id="r1", case_id="C1", genre="memo", verdict="CONDITIONAL_PASS", findings=f_soft)])
        self.assertEqual(wl["items"]["empty_heading"]["status"], "WATCHING")
        with self.assertRaises(ValueError):
            promote_item(wl, "empty_heading", carrier="L3_core_rule", note="too early")

        rep2 = ingest_verdicts(
            wl,
            [
                _make_verdict(run_id="r2", case_id="C2", genre="report", verdict="CONDITIONAL_PASS", findings=f_soft),
                _make_verdict(run_id="r2", case_id="C3", genre="proposal", verdict="FAIL", findings=f_hard),
            ],
        )
        self.assertIn("empty_heading", rep2["newly_ready_to_promote"])
        self.assertIn("math_sum_conflict", rep2["l1_p0_fast_track"])
        promote_item(wl, "empty_heading", carrier="L3_core_rule", note="cross-genre confirmed")
        promote_item(wl, "math_sum_conflict", carrier="L1_engine_or_script", note="L1 fast track")

        r1 = [_make_verdict(run_id="r1", case_id="C1", verdict="CONDITIONAL_PASS", findings=f_soft)]
        r2 = [_make_verdict(run_id="r2", case_id="C2", verdict="CONDITIONAL_PASS", findings=f_soft)]
        s = summarize_verdicts(r2, RMAP, watchlist=wl, history_run_rows=[("r1", r1)])
        self.assertEqual(len(s["recurrence_alerts"]), 1)
        self.assertTrue(s["stop_signal"])

        retire_item(wl, "empty_heading", note="moved to linter")
        self.assertEqual(wl["items"]["empty_heading"]["status"], "RETIRED")

        hdiff = extract_human_diff("First sentence stays. Second sentence draft.", "First sentence stays. Second sentence rewritten by editor.", case_id="H1")
        self.assertEqual(hdiff["change_count"], 1)
        with tempfile.TemporaryDirectory() as td:
            lp = Path(td) / "human_edits.jsonl"
            record_human_edits(lp, case_id="H1", genre="report", edits=[{"rubric_id": "R1.1", "summary": "Fixed sum"}], untouched_checklist_flags=["R3.1"])
            record_human_edits(lp, case_id="H2", genre="memo", edits=[{"rubric_id": "R1.1", "summary": "Fixed date"}], untouched_checklist_flags=["R3.1"])
            hsum = summarize_human_edits(lp, RMAP)
            sig = {x["rubric_id"]: x["signal"] for x in hsum["weight_signals"]}
            self.assertEqual(sig["R1.1"], "UPWEIGHT")
            self.assertEqual(sig["R3.1"], "DOWNWEIGHT_OR_PRUNE")


class TestTuringGoodhartVisualAndCLI(unittest.TestCase):
    def test_turing_packets_length_guards_and_goodhart(self) -> None:
        self.assertEqual(evaluate_length_guard(1.24, "official_writing")["status"], "EXPANSION_BLOAT")
        self.assertEqual(evaluate_length_guard(1.24, "academic_writing")["status"], "OK")
        lg_conv = evaluate_length_guard(1.05, "official_writing", per_case_lengths=[(320, 560), (420, 680), (3600, 2700), (4200, 3100)])
        self.assertTrue(lg_conv["convergence_to_middle_alarm"])
        self.assertEqual(lg_conv["status"], "CONVERGENCE_TO_MIDDLE_BIAS")

        ga = detect_reward_hacking(
            arm_b="skill_v2",
            arm_a_avg_ref_reads=2.0,
            arm_b_avg_ref_reads=0.0,
            arm_a_avg_fact_token_recall=0.95,
            arm_b_avg_fact_token_recall=0.72,
            arm_b_vs_a_length_ratio=0.55,
            arm_b_vs_gold_length_ratio=0.48,
            win_rate_b=0.45,
            latency_delta_sec=-40.0,
        )
        self.assertTrue(ga["suspected_gaming"])

        tp_ac = _build_turing_pair_prompt(genre="journal_paper", doc_a="Original abstract.", doc_b="Rewritten abstract.", domain="academic_writing")
        self.assertIn("anti-plagiarism", tp_ac)

        harv = harvest_turing_clues(
            [
                {
                    "case_id": "T1",
                    "genre": "report",
                    "judge": "openai:gpt-4.1",
                    "resolved": "GOLD",
                    "clue_ab": "Draft B inflated scope with generic boilerplate clauses.",
                    "clue_ba": "Draft A had a web chrome navigation bar.",
                    "category_ab": "unsolicited_boilerplate_clauses",
                    "category_ba": "",
                    "is_carrier_ab": False,
                    "is_carrier_ba": False,
                },
                {
                    "case_id": "T2",
                    "genre": "proposal",
                    "judge": "openai:gpt-4.1",
                    "resolved": "GOLD",
                    "clue_ab": "Draft B added generic boilerplate clauses.",
                    "clue_ba": "",
                    "category_ab": "unsolicited_boilerplate_clauses",
                    "category_ba": "",
                    "is_carrier_ab": False,
                    "is_carrier_ba": False,
                },
            ]
        )
        self.assertEqual(harv["filtered_carrier_artifacts"], 1)
        wl_t: dict = {"schema_version": "1.0", "items": {}}
        ting = ingest_turing_clues(wl_t, harv["substantive_clues"], run_id="t1")
        self.assertIn("turing_unsolicited_boilerplate_clauses", ting["turing_newly_ready_to_promote"])

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ds_p = base / "ds.json"
            dr_p = base / "dr.json"
            ds_p.write_text(json.dumps({"docs": [{"case_id": "T1", "genre": "report", "reference_text": "Original concise text.", "must_preserve_facts": ["14:12"]}]}), encoding="utf-8")
            dr_p.write_text(json.dumps({"T1": {"arm_b": "Rewritten verbose text with extra filler."}}), encoding="utf-8")
            pkt = base / "pkt"
            exp = export_turing_blind_packet(dataset_path=ds_p, drafts_path=dr_p, out_dir=pkt)
            self.assertEqual(exp["exported_pairs"], 1)
            v_in = base / "verdicts.json"
            v_in.write_text(
                json.dumps(
                    [
                        {"pair_id": "P01_AB", "human_pick": "A", "clue_category": "expansion_bloat_wordiness", "is_carrier_artifact": False, "decisive_clue": "B is padded"},
                        {"pair_id": "P01_BA", "human_pick": "B", "clue_category": "expansion_bloat_wordiness", "is_carrier_artifact": False, "decisive_clue": "A is padded"},
                    ]
                ),
                encoding="utf-8",
            )
            imp = import_turing_verdicts(
                packet_dir=pkt,
                verdicts_json=v_in,
                judge_id="ext_judge",
                judge_family="anthropic",
                run_dir=base / "run",
                run_id="t-ext",
            )
            self.assertEqual(imp["primary"]["turing_fool_rate"], 0.0)
            self.assertEqual(imp["primary"]["swap_consistency"], 1.0)

            # Gold-vs-gold packet export & import
            pairs = [{"pair_id": "GVG_01", "genre": "report", "quality_tier": "high", "doc1_id": "G1", "doc2_id": "G2", "doc1_chars": 100, "doc2_chars": 110, "doc1_text": "Real report one.", "doc2_text": "Real report two."}]
            gpkt = base / "gpkt"
            export_gold_vs_gold_packet(pairs=pairs, out_dir=gpkt)
            gv_in = base / "gv.json"
            gv_in.write_text(
                json.dumps(
                    [
                        {"item_id": "GVG_01_AB", "human_pick": "UNSURE", "confidence": "low", "decisive_clue": "Both read human"},
                        {"item_id": "GVG_01_BA", "human_pick": "UNSURE", "confidence": "low", "decisive_clue": "Both read human"},
                    ]
                ),
                encoding="utf-8",
            )
            gimp = import_gold_vs_gold_verdicts(packet_dir=gpkt, verdicts_json=gv_in, judge_id="ext_judge", run_dir=base / "grun", run_id="g-ext")
            self.assertTrue(gimp["all_judges_passed"])

    def test_visual_xlsx_docx_and_cli_init_measure_demo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            xp = base / "sample.xlsx"
            with zipfile.ZipFile(xp, "w") as zf:
                zf.writestr("xl/workbook.xml", '<workbook><sheets><sheet name="Budget" sheetId="1"/></sheets></workbook>')
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<worksheet><sheetData><row r="1"><c r="A1"><f>SUM(B1:B2)</f><v>100</v></c><c r="A2" t="e"><f>1/0</f><v>#DIV/0!</v></c></row></sheetData></worksheet>',
                )
            xrep = inspect_xlsx_artifact(xp)
            self.assertEqual(xrep["formula_error_count"], 1)
            self.assertFalse(xrep["passed_structural"])

            sample_docx = base / "sample.docx"
            with zipfile.ZipFile(sample_docx, "w") as zf:
                zf.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>')
                zf.writestr("word/media/chart1.png", b"\x89PNG\r\n\x1a\n")
            drep = inspect_docx_artifact(sample_docx, target_repo=base, out_dir=base / "doc_out", render_pages=False)
            self.assertEqual(drep["embedded_media_count"], 1)

            # CLI init + measure + conveyor ingest
            repo = base / "my_skill"
            (repo / "references").mkdir(parents=True)
            (repo / "SKILL.md").write_text("# My Skill\nWrite clearly.\n", encoding="utf-8")
            (repo / "references" / "style.md").write_text("Keep sentences concise.\n", encoding="utf-8")
            cfg_p = base / "sidecar" / "config.json"
            cli = [sys.executable, str(SCRIPTS_DIR / "truegauge.py"), "--target", str(repo), "--config", str(cfg_p)]
            p_init = subprocess.run(cli + ["init", "--skill-name", "demo"], capture_output=True, text=True, check=True)
            self.assertIn("INITIALIZED", p_init.stdout)
            p_ms = subprocess.run(cli + ["measure"], capture_output=True, text=True, check=True)
            self.assertTrue(json.loads(p_ms.stdout)["passed"])

            # Certified reviewer check & monotonic readiness clamp
            cert_st = base / "cert"
            record_val_certifications(
                cert_st,
                mode="open",
                rubric_version="v1.0",
                run_id="cal-val",
                cal_report={"per_reviewer": {"codex:o3_open": {"passed_gate": True, "defect_recall": 1.0, "clean_control_fpr": 0.05, "clean_control_p0_cases": 0}}},
            )
            self.assertEqual(check_reviewer_certifications(cert_st, ["codex:o3@medium"], mode="open"), [])
            clamped = _apply_strict_recipient_gates(
                {**_make_verdict(mode="open", verdict="FAIL", findings=[{"rubric_id": "OPEN_NEW", "failure_mode_id": "bad", "severity": "P0", "evidence_quote": "x", "reason": "y", "recommended_carrier": "L2_domain_leaf"}]), "decision_readiness_1_5": 5}
            )
            self.assertEqual(clamped["decision_readiness_1_5"], 2)

        # End-to-end minimal offline demo must pass cleanly
        demo_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "examples" / "minimal-demo" / "run_demo.py")],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("TrueGauge Caliper Health Scorecard", demo_proc.stdout)
        self.assertIn("CERTIFIED", demo_proc.stdout)
        self.assertIn("DEMOTED", demo_proc.stdout)


if __name__ == "__main__":
    unittest.main()
