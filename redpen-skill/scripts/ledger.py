"""Structured cold-review verdict ledger: validation, aggregation, recurrence, weighted calibration & stop signals."""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations
import math
from pathlib import Path
import re
from typing import Any

from common import (
    DEFAULT_GOVERNANCE,
    SEVERITY_RANK,
    VALID_CARRIERS,
    VALID_REVIEW_MODES,
    VALID_SEVERITIES,
    VALID_VERDICTS,
    is_substantive_text,
    load_jsonl,
    wilson_ci_95,
)

FAILURE_MODE_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
NON_REAL_CARRIERS = {"renderer_artifact", "ignore"}


def validate_verdict(
    rec: dict[str, Any],
    rubric_map: dict[str, dict[str, Any]],
) -> list[str]:
    if not isinstance(rec, dict):
        return ["verdict record must be a JSON object"]
    errs: list[str] = []
    req_str = (
        "run_id",
        "case_id",
        "genre",
        "review_mode",
        "rubric_version",
        "reviewer_id",
        "reviewer_family",
        "verdict",
    )
    for k in req_str:
        if k not in rec:
            errs.append(f"missing required field: {k}")
        elif not isinstance(rec[k], str) or not rec[k].strip():
            errs.append(f"invalid or empty required string field: {k}")
        elif k in ("reviewer_id", "case_id", "run_id") and rec[k] != rec[k].strip():
            errs.append(f"leading or trailing whitespace not allowed in {k}: {rec[k]!r}")
    if "findings" not in rec:
        errs.append("missing required field: findings")
    if "is_arbitration" in rec and not isinstance(rec["is_arbitration"], bool):
        errs.append(f"invalid is_arbitration (must be boolean): {rec['is_arbitration']!r}")
    if "decision_readiness_1_5" in rec and rec["decision_readiness_1_5"] is not None:
        dr_v = rec["decision_readiness_1_5"]
        if isinstance(dr_v, bool) or not isinstance(dr_v, int) or not (1 <= dr_v <= 5):
            errs.append(f"invalid decision_readiness_1_5 (must be integer 1..5): {dr_v!r}")
    if errs:
        return errs

    mode = rec["review_mode"]
    if mode not in VALID_REVIEW_MODES:
        errs.append(f"invalid review_mode: {mode}")
    if rec["verdict"] not in VALID_VERDICTS:
        errs.append(f"invalid verdict: {rec['verdict']}")
    if not isinstance(rec["findings"], list):
        errs.append("findings must be a list")
        return errs

    for i, f in enumerate(rec["findings"]):
        if not isinstance(f, dict):
            errs.append(f"finding[{i}] must be an object")
            continue
        for fk in ("rubric_id", "failure_mode_id", "severity", "evidence_quote", "reason", "recommended_carrier"):
            if fk not in f or not isinstance(f[fk], str) or not f[fk].strip():
                errs.append(f"finding[{i}] missing, non-string, or empty {fk}")
        rid = str(f.get("rubric_id", "")) if isinstance(f.get("rubric_id"), str) else ""
        fmid = str(f.get("failure_mode_id", "")) if isinstance(f.get("failure_mode_id"), str) else ""
        sev = str(f.get("severity", "")) if isinstance(f.get("severity"), str) else ""
        carrier = str(f.get("recommended_carrier", "")) if isinstance(f.get("recommended_carrier"), str) else ""
        if isinstance(f.get("evidence_quote"), str) and not is_substantive_text(f["evidence_quote"], min_chars=2, min_cjk=1)[0]:
            errs.append(f"finding[{i}] non-substantive evidence_quote")
        if isinstance(f.get("reason"), str) and not is_substantive_text(f["reason"], min_chars=3, min_cjk=2)[0]:
            errs.append(f"finding[{i}] non-substantive reason")

        if fmid and not FAILURE_MODE_RE.match(fmid):
            errs.append(f"finding[{i}] invalid failure_mode_id (must match snake_case ^[a-z][a-z0-9_]{{2,63}}$): {fmid}")
        if sev not in VALID_SEVERITIES:
            errs.append(f"finding[{i}] invalid severity: {sev}")
        if carrier not in VALID_CARRIERS:
            errs.append(f"finding[{i}] invalid recommended_carrier: {carrier}")

        if mode == "checklist":
            if rid not in rubric_map:
                errs.append(f"finding[{i}] unknown rubric_id for active rubric: {rid}")
            else:
                max_sev = rubric_map[rid].get("max_severity", "P0")
                if sev in SEVERITY_RANK and max_sev in SEVERITY_RANK:
                    if SEVERITY_RANK[sev] > SEVERITY_RANK[max_sev]:
                        btype = rubric_map[rid].get("basis_type", "practice")
                        errs.append(
                            f"finding[{i}] severity policy violation: {rid} ({btype}) is capped at {max_sev}, got {sev}"
                        )

    if not errs:
        real_findings = [f for f in rec["findings"] if f.get("recommended_carrier") not in NON_REAL_CARRIERS]
        has_p0 = any(f["severity"] == "P0" for f in real_findings)
        has_p1 = any(f["severity"] == "P1" for f in real_findings)
        v = rec["verdict"]
        if v == "PASS" and (has_p0 or has_p1):
            errs.append("verdict/findings inconsistency: PASS cannot contain real P0 or P1 findings")
        elif v == "CONDITIONAL_PASS" and has_p0:
            errs.append("verdict/findings inconsistency: CONDITIONAL_PASS cannot contain real P0 findings")
        elif v == "CONDITIONAL_PASS" and not has_p1:
            errs.append("verdict/findings inconsistency: CONDITIONAL_PASS requires at least one real P1 finding")
        elif v == "FAIL" and not (has_p0 or has_p1):
            errs.append("verdict/findings inconsistency: FAIL requires at least one real P0 or P1 finding")

    return errs


def load_validated_verdicts(path: Path, rubric_map: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = load_jsonl(path)
    all_errs: list[str] = []
    for idx, rec in enumerate(rows, 1):
        errs = validate_verdict(rec, rubric_map)
        if errs:
            all_errs.append(f"{path}:{idx} -> {'; '.join(errs)}")
    if all_errs:
        raise ValueError("Invalid verdict ledger:\n" + "\n".join(all_errs))
    return rows


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    union = a | b
    return len(a & b) / len(union) if union else 1.0


def _real_p01_findings(rec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        f
        for f in rec["findings"]
        if f.get("recommended_carrier") not in NON_REAL_CARRIERS and f.get("severity") in ("P0", "P1")
    ]


def summarize_verdicts(
    rows: list[dict[str, Any]],
    rubric_map: dict[str, dict[str, Any]],
    *,
    watchlist: dict[str, Any] | None = None,
    history_run_rows: list[tuple[str, list[dict[str, Any]]]] | None = None,
    governance: dict[str, Any] | None = None,
    skipped_history_runs: list[str] | None = None,
) -> dict[str, Any]:
    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)

    promoted_modes: set[str] = set()
    if watchlist:
        for fmid, item in (watchlist.get("items") or {}).items():
            if item.get("status") == "PROMOTED":
                promoted_modes.add(fmid)

    by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    run_ids: set[str] = set()
    for r in rows:
        run_ids.add(r["run_id"])
        by_key[(r["run_id"], r["case_id"])].append(r)

    p0_cases = p1_cases = fail_cases = cond_cases = 0
    sev_counts: Counter[str] = Counter()
    dim_counts: Counter[str] = Counter()
    rubric_counts: Counter[str] = Counter()
    carrier_counts: Counter[str] = Counter()
    fmid_counts: Counter[str] = Counter()
    recurring_fmids: Counter[str] = Counter()
    total_p01_findings = 0
    recurring_p01_findings = 0
    novel_p0_findings = 0
    novel_p1_confirmed_cases = 0

    dual_total = dual_agree = cross_family_cases = 0
    jaccard_p01: list[float] = []
    arbitrations: list[dict[str, Any]] = []

    for (run_id, cid), crecs in sorted(by_key.items()):
        primaries = [r for r in crecs if r.get("is_arbitration") is not True]
        arbs = [r for r in crecs if r.get("is_arbitration") is True]
        eval_recs = primaries if primaries else crecs
        primary_verdicts = {r["verdict"] for r in primaries}
        primary_revs = {str(r.get("reviewer_id") or "").strip() for r in primaries}
        # Only honor independent arbitrators distinct from all primary reviewers (whitespace-normalized)!
        independent_arbs = [r for r in arbs if str(r.get("reviewer_id") or "").strip() not in primary_revs]
        valid_arb = bool(independent_arbs) and len(primary_revs) >= 2 and len(primary_verdicts) >= 2
        resolved = [independent_arbs[-1]] if valid_arb else eval_recs

        case_p0 = case_p1 = case_fail = case_cond = False
        case_novel_p1_families: set[str] = set()
        seen_finding_keys: set[tuple[str, str, str]] = set()

        for r in resolved:
            real_fs = [f for f in r["findings"] if f.get("recommended_carrier") not in NON_REAL_CARRIERS]
            if r["verdict"] == "FAIL":
                case_fail = True
            elif r["verdict"] == "CONDITIONAL_PASS":
                case_cond = True
            for f in real_fs:
                sev = f["severity"]
                rid = f["rubric_id"]
                fmid = f["failure_mode_id"]
                carrier = f["recommended_carrier"]
                if sev == "P0":
                    case_p0 = True
                elif sev == "P1":
                    case_p1 = True
                sev_counts[sev] += 1
                rubric_counts[rid] += 1
                carrier_counts[carrier] += 1
                dim = rubric_map[rid]["dimension"] if rid in rubric_map else "OPEN"
                dim_counts[dim] += 1

                if sev in ("P0", "P1"):
                    fkey = (rid, fmid, sev)
                    if fkey not in seen_finding_keys:
                        seen_finding_keys.add(fkey)
                        total_p01_findings += 1
                        fmid_counts[fmid] += 1
                        if fmid in promoted_modes:
                            recurring_p01_findings += 1
                            recurring_fmids[fmid] += 1
                        else:
                            if sev == "P0":
                                novel_p0_findings += 1
                            else:
                                case_novel_p1_families.add(r["reviewer_family"])

        if len(case_novel_p1_families) >= 2:
            novel_p1_confirmed_cases += 1

        if case_p0:
            p0_cases += 1
        if case_p1:
            p1_cases += 1
        if case_fail:
            fail_cases += 1
        elif case_cond:
            cond_cases += 1

        if len(eval_recs) >= 2:
            dual_total += 1
            fams = {r["reviewer_family"] for r in eval_recs}
            if len(fams) >= 2:
                cross_family_cases += 1
            if len({r["verdict"] for r in eval_recs}) == 1:
                dual_agree += 1
            elif not independent_arbs:
                arbitrations.append(
                    {
                        "run_id": run_id,
                        "case_id": cid,
                        "reviewers": [
                            {"reviewer_id": r["reviewer_id"], "family": r["reviewer_family"], "verdict": r["verdict"]}
                            for r in eval_recs
                        ],
                    }
                )
            pairs = []
            for r1, r2 in combinations(eval_recs, 2):
                s1 = {f["rubric_id"] for f in _real_p01_findings(r1)}
                s2 = {f["rubric_id"] for f in _real_p01_findings(r2)}
                pairs.append(_jaccard(s1, s2))
            jaccard_p01.append(sum(pairs) / len(pairs))

    recurrence_alerts: list[dict[str, Any]] = []
    stop_signal = False
    clean_tail_rounds = 0
    alert_thresh = int(gov["recurrence_alert_rounds"])
    stop_thresh = int(gov["stop_signal_clean_rounds"])

    all_run_series: list[tuple[str, list[dict[str, Any]]]] = list(history_run_rows or [])
    cur_label = ",".join(sorted(run_ids)) or "<current>"
    if not all_run_series or all_run_series[-1][0] != cur_label:
        all_run_series.append((cur_label, rows))

    prior_modes: set[str] = set()
    for _, rrows in all_run_series[:-1]:
        for rec in rrows:
            for f in _real_p01_findings(rec):
                prior_modes.add(f["failure_mode_id"])
    repeated_from_prior: Counter[str] = Counter()
    repeated_from_prior_findings = 0
    for fmid, cnt in fmid_counts.items():
        if fmid in prior_modes:
            repeated_from_prior[fmid] = cnt
            repeated_from_prior_findings += cnt

    if promoted_modes and all_run_series:
        for fmid in sorted(promoted_modes):
            streak = 0
            for _, rrows in reversed(all_run_series):
                hit = any(
                    f["failure_mode_id"] == fmid
                    for rec in rrows
                    for f in _real_p01_findings(rec)
                )
                if hit:
                    streak += 1
                else:
                    break
            if streak >= alert_thresh:
                recurrence_alerts.append(
                    {
                        "failure_mode_id": fmid,
                        "consecutive_rounds": streak,
                        "action": "STOP_ADDING_PROSE_RULES: move to L1 deterministic script, split leaf, or fix routing",
                    }
                )

    for _, rrows in reversed(all_run_series):
        has_novel_p0 = False
        novel_p1_by_case: dict[str, set[str]] = defaultdict(set)
        for rec in rrows:
            for f in _real_p01_findings(rec):
                if f["failure_mode_id"] in promoted_modes:
                    continue
                if f["severity"] == "P0":
                    has_novel_p0 = True
                elif f["severity"] == "P1":
                    novel_p1_by_case[rec["case_id"]].add(rec["reviewer_family"])
        has_confirmed_novel_p1 = any(len(fams) >= 2 for fams in novel_p1_by_case.values())
        has_any_novel_p1 = bool(novel_p1_by_case)
        single_reviewer_only = all(
            len({r["reviewer_family"] for r in rrows if r["case_id"] == cid}) < 2
            for cid in novel_p1_by_case
        )
        active_novel_p1 = has_any_novel_p1 if single_reviewer_only else has_confirmed_novel_p1
        if not has_novel_p0 and not active_novel_p1:
            clean_tail_rounds += 1
        else:
            break
    stop_signal = clean_tail_rounds >= stop_thresh

    skipped_hist = list(skipped_history_runs or [])
    history_incomplete = bool(skipped_hist)
    if history_incomplete:
        # Suppress stop_signal when incompatible historical runs prevented full consecutive-round verification
        stop_signal = False
    n_cases = len(by_key)
    return {
        "run_ids": sorted(run_ids),
        "run_case_pairs": sorted([rid, cid] for rid, cid in by_key),
        "total_verdicts": len(rows),
        "unique_cases": n_cases,
        "case_ids": sorted({cid for _, cid in by_key}),
        "p0_cases": p0_cases,
        "p0_rate": round(p0_cases / n_cases, 4) if n_cases else 0.0,
        "p1_cases": p1_cases,
        "p1_rate": round(p1_cases / n_cases, 4) if n_cases else 0.0,
        "fail_cases": fail_cases,
        "fail_rate": round(fail_cases / n_cases, 4) if n_cases else 0.0,
        "conditional_pass_cases": cond_cases,
        "non_pass_rate": round((fail_cases + cond_cases) / n_cases, 4) if n_cases else 0.0,
        "severity_counts": dict(sorted(sev_counts.items())),
        "dimension_counts": dict(sorted(dim_counts.items())),
        "rubric_counts": dict(rubric_counts.most_common()),
        "carrier_counts": dict(sorted(carrier_counts.items())),
        "total_p01_findings": total_p01_findings,
        "recurring_p01_findings": recurring_p01_findings,
        "recurrence_rate": round(recurring_p01_findings / total_p01_findings, 4) if total_p01_findings else 0.0,
        "recurring_failure_modes": dict(recurring_fmids.most_common()),
        "cross_round_repeat_findings": repeated_from_prior_findings,
        "cross_round_repeat_rate": round(repeated_from_prior_findings / total_p01_findings, 4) if total_p01_findings else 0.0,
        "cross_round_repeated_modes": dict(repeated_from_prior.most_common()),
        "recurrence_alerts": recurrence_alerts,
        "novel_p0_findings": novel_p0_findings,
        "novel_p1_cross_family_cases": novel_p1_confirmed_cases,
        "dual_reviewed_cases": dual_total,
        "cross_family_cases": cross_family_cases,
        "dual_agreement_rate": round(dual_agree / dual_total, 4) if dual_total else None,
        "dual_rubric_jaccard_mean": round(sum(jaccard_p01) / len(jaccard_p01), 4) if jaccard_p01 else None,
        "needs_arbitration": arbitrations,
        "clean_tail_rounds": clean_tail_rounds,
        "stop_signal": stop_signal,
        "history_incomplete": history_incomplete,
        "skipped_incompatible_history_runs": skipped_hist,
    }


def score_calibration(
    rows: list[dict[str, Any]],
    ground_truth: list[dict[str, Any]],
    rubric_map: dict[str, dict[str, Any]],
    governance: dict[str, Any] | None = None,
    split: str | None = None,
    expected_reviewers: list[str] | None = None,
    policy_violations_by_reviewer: dict[str, int] | None = None,
) -> dict[str, Any]:
    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)

    eff_split = split if split in ("dev", "val") else "all"
    gt_items = [item for item in ground_truth if item.get("split") == eff_split] if eff_split in ("dev", "val") else list(ground_truth)
    if eff_split in ("dev", "val") and not gt_items:
        raise ValueError(f"No calibration ground truth cases found for split='{eff_split}'")
    seen_gt_ids: set[str] = set()
    dup_gt_ids: list[str] = []
    for item in gt_items:
        gcid = str(item.get("case_id") or "").strip()
        if not gcid:
            raise ValueError("Calibration ground truth item missing non-empty case_id")
        if gcid in seen_gt_ids:
            dup_gt_ids.append(gcid)
        seen_gt_ids.add(gcid)
    if dup_gt_ids:
        raise ValueError(f"Duplicate case_id(s) in calibration ground truth: {sorted(set(dup_gt_ids))}")
    gt = {str(item["case_id"]).strip(): item for item in gt_items}
    scoped_rows = [r for r in rows if r["case_id"] in gt]
    by_reviewer: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for exp_rev in expected_reviewers or []:
        by_reviewer.setdefault(exp_rev, [])
    for r in scoped_rows:
        if r.get("is_arbitration"):
            continue
        by_reviewer[r["reviewer_id"]].append(r)

    # Deduplicate per (reviewer_id, case_id) in case a manual JSONL contains repeated lines
    for rev in list(by_reviewer.keys()):
        seen_rev_cids: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for r in by_reviewer[rev]:
            cid = r["case_id"]
            if cid in seen_rev_cids:
                continue
            seen_rev_cids.add(cid)
            deduped.append(r)
        by_reviewer[rev] = deduped

    per_reviewer: dict[str, Any] = {}
    fp_by_rubric: Counter[str] = Counter()
    fp_examples_by_rubric: dict[str, list[dict[str, str]]] = defaultdict(list)
    dim_tp: Counter[str] = Counter()
    dim_fn: Counter[str] = Counter()
    dim_fp: Counter[str] = Counter()

    min_recall = float(gov["calibration_min_recall"])
    min_hard_miss_recall = float(gov.get("calibration_min_hard_miss_recall", 0.70))
    max_fpr = float(gov["calibration_max_fpr"])
    max_clean_redpen_churn = float(gov.get("calibration_max_clean_redpen_churn", 0.08))
    min_coverage = float(gov.get("calibration_min_coverage", 0.95))
    min_rubric_match = float(gov.get("calibration_min_rubric_match", 0.50))
    allow_clean_p0 = bool(gov["calibration_allow_clean_p0"])
    pv_map = policy_violations_by_reviewer or {}

    def _matches_hard_miss_redpen(rec: dict[str, Any], exp_item: dict[str, Any]) -> bool:
        edits = rec.get("redpen_edits") or []
        if not isinstance(edits, list) or not edits:
            return False
        exp_cats = {str(c).strip().lower() for c in (exp_item.get("expected_edit_categories") or []) if str(c).strip()}
        exp_kws = [str(k).strip().lower() for k in (exp_item.get("expected_edit_keywords") or []) if str(k).strip()]
        exp_ops = {str(o).strip().upper() for o in (exp_item.get("expected_edit_ops") or []) if str(o).strip()}
        for ed in edits:
            if not isinstance(ed, dict):
                continue
            blob = " ".join(
                str(ed.get(k) or "") for k in ("quote", "replacement", "reason", "reason_category")
            ).lower()
            op_ok = (not exp_ops) or (str(ed.get("op") or "").upper() in exp_ops)
            cat_ok = (not exp_cats) or (str(ed.get("reason_category") or "").lower() in exp_cats)
            kw_ok = (not exp_kws) or any(kw in blob for kw in exp_kws)
            # When concrete keywords are specified, require keyword overlap so unrelated edits of the same category cannot fake a hit.
            if exp_kws:
                if op_ok and kw_ok:
                    return True
            elif exp_cats:
                if op_ok and cat_ok:
                    return True
            elif op_ok:
                return True
        return False

    _TIER_DEFAULT_WEIGHTS = {"high": 1.0, "medium": 0.6, "low": 0.25}
    _FINE_LEN_ORDER = ("ultra_short", "short", "medium", "long", "extra_long")

    def _infer_fine_len(exp_item: dict[str, Any]) -> str:
        fb = str(exp_item.get("fine_length_bucket") or "").strip().lower()
        if fb in _FINE_LEN_ORDER:
            return fb
        chars = exp_item.get("chars")
        if not isinstance(chars, int) or chars <= 0:
            if exp_item.get("inline_text"):
                chars = len(str(exp_item["inline_text"]))
            elif exp_item.get("text_file"):
                tp = Path(str(exp_item["text_file"]))
                if tp.is_file():
                    chars = len(tp.read_text(encoding="utf-8", errors="ignore"))
        if isinstance(chars, int) and chars > 0:
            if chars < 500:
                return "ultra_short"
            if chars < 1000:
                return "short"
            if chars < 2500:
                return "medium"
            if chars < 5000:
                return "long"
            return "extra_long"
        lb = str(exp_item.get("length_bucket") or "").strip().lower()
        return lb if lb in _FINE_LEN_ORDER else "medium"

    for rev, rlist in sorted(by_reviewer.items()):
        tp = fn = fp = tn = clean_p0_cases = known_slip_hits = 0
        errata_tp = errata_fn = 0
        hard_miss_tp = hard_miss_fn = 0
        hard_miss_missed_cases: list[str] = []
        clean_high_churn_vals: list[float] = []
        clean_redpen_active = False
        weighted_fp_sum = 0.0
        weighted_clean_total = 0.0
        tier_buckets: dict[str, dict[str, Any]] = {}
        len_buckets: dict[str, dict[str, Any]] = {}
        rubric_hits = dim_or_id_hits = rubric_total = unlabeled_defect_cases = 0
        missed_cases: list[str] = []
        fp_cases: list[dict[str, Any]] = []
        known_slip_cases: list[dict[str, Any]] = []
        is_checklist_rev = any(r.get("review_mode") == "checklist" for r in rlist) or (
            not any(r.get("review_mode") == "open" for r in rlist) and rev.endswith("_checklist")
        )
        open_only_hm_ids = {
            cid
            for cid, e in gt.items()
            if str(e.get("source_kind") or "").strip().lower() == "human_miss"
            and e.get("expected_verdict") == "PASS"
            and not (e.get("expected_rubric_ids") or [])
        }
        expected_cases_for_rev = len(gt) - (len(open_only_hm_ids) if is_checklist_rev else 0)

        for r in rlist:
            cid = r["case_id"]
            if cid not in gt:
                continue
            if is_checklist_rev and cid in open_only_hm_ids:
                continue
            exp = gt[cid]
            src_kind = str(exp.get("source_kind") or "real_clean").strip().lower()
            is_human_miss = src_kind == "human_miss"
            is_defect = exp["expected_verdict"] in ("FAIL", "CONDITIONAL_PASS")
            is_errata = src_kind == "official_errata"
            tier = str(exp.get("quality_tier") or "high").strip().lower()
            if tier not in _TIER_DEFAULT_WEIGHTS:
                tier = "high"
            weight = float(exp.get("quality_weight") if exp.get("quality_weight") is not None else _TIER_DEFAULT_WEIGHTS[tier])
            real_p01 = _real_p01_findings(r)

            slip_rids = {
                (s["rubric_id"] if isinstance(s, dict) else str(s))
                for s in (exp.get("known_source_slips") or [])
            }
            if not is_defect and slip_rids:
                matched_slips = [f for f in real_p01 if f["rubric_id"] in slip_rids]
                eff_p01 = [f for f in real_p01 if f["rubric_id"] not in slip_rids]
                if matched_slips:
                    known_slip_hits += len(matched_slips)
                    known_slip_cases.append(
                        {"case_id": cid, "rubric_ids": [f["rubric_id"] for f in matched_slips]}
                    )
                pred_defect = bool(eff_p01)
            else:
                eff_p01 = real_p01
                pred_defect = r["verdict"] in ("FAIL", "CONDITIONAL_PASS")

            if is_human_miss:
                # Dual-track hit: either rejection finding OR matching surgical Red-Pen edit catches the human-spotted flaw!
                redpen_hit = _matches_hard_miss_redpen(r, exp)
                caught = pred_defect or redpen_hit
                if caught:
                    hard_miss_tp += 1
                    tp += 1
                else:
                    hard_miss_fn += 1
                    fn += 1
                    hard_miss_missed_cases.append(cid)
                    missed_cases.append(cid)
            elif is_defect and pred_defect:
                tp += 1
                if is_errata:
                    errata_tp += 1
            elif is_defect and not pred_defect:
                fn += 1
                if is_errata:
                    errata_fn += 1
                missed_cases.append(cid)
            elif not is_defect:
                weighted_clean_total += weight
                if tier == "high":
                    if "redpen_edits" in r or r.get("redpen_churn_ratio") is not None:
                        clean_redpen_active = True
                        ch_val = r.get("redpen_churn_ratio")
                        if isinstance(ch_val, (int, float)) and not isinstance(ch_val, bool) and math.isfinite(float(ch_val)):
                            clean_high_churn_vals.append(float(ch_val))
                        else:
                            clean_high_churn_vals.append(0.0)
                fb = _infer_fine_len(exp)
                tb = tier_buckets.setdefault(
                    tier, {"count": 0, "weight": weight, "fp": 0, "tn": 0, "p0_cases": 0, "dr_vals": []}
                )
                lb = len_buckets.setdefault(
                    fb, {"count": 0, "fp": 0, "tn": 0, "p0_cases": 0, "dr_vals": [], "ai_vals": []}
                )
                tb["count"] += 1
                lb["count"] += 1
                dr_v = r.get("decision_readiness_1_5")
                if isinstance(dr_v, int) and not isinstance(dr_v, bool):
                    tb["dr_vals"].append(dr_v)
                    lb["dr_vals"].append(dr_v)
                ai_v = r.get("ai_taste_score")
                if isinstance(ai_v, (int, float)) and not isinstance(ai_v, bool) and math.isfinite(float(ai_v)):
                    lb["ai_vals"].append(float(ai_v))
                if pred_defect:
                    fp += 1
                    weighted_fp_sum += weight
                    tb["fp"] += 1
                    lb["fp"] += 1
                    has_p0 = any(f["severity"] == "P0" for f in eff_p01)
                    if has_p0:
                        clean_p0_cases += 1
                        tb["p0_cases"] += 1
                        lb["p0_cases"] += 1
                    fp_cases.append(
                        {
                            "case_id": cid,
                            "quality_tier": tier,
                            "quality_weight": weight,
                            "fine_length_bucket": fb,
                            "verdict": r["verdict"],
                            "rubric_ids": [f["rubric_id"] for f in eff_p01],
                            "severities": [f["severity"] for f in eff_p01],
                        }
                    )
                    for f in eff_p01:
                        if f.get("failure_mode_id") == "invalid_rubric_citation":
                            continue
                        rid = f["rubric_id"]
                        fp_by_rubric[rid] += 1
                        dim = rubric_map[rid]["dimension"] if rid in rubric_map else "OPEN"
                        dim_fp[dim] += 1
                        if len(fp_examples_by_rubric[rid]) < 5:
                            fp_examples_by_rubric[rid].append(
                                {
                                    "case_id": cid,
                                    "quality_tier": tier,
                                    "reviewer_id": rev,
                                    "severity": f["severity"],
                                    "evidence_quote": f["evidence_quote"][:120],
                                    "reason": f["reason"][:160],
                                }
                            )
                else:
                    tn += 1
                    tb["tn"] += 1
                    lb["tn"] += 1

            raw_exp_rids = exp.get("expected_rubric_ids") or []
            valid_dims_set = {str(v.get("dimension") or "").strip() for v in rubric_map.values() if v.get("dimension")}
            exp_rids = [
                str(x).strip()
                for x in raw_exp_rids
                if isinstance(x, str) and str(x).strip() and (str(x).strip() in rubric_map or str(x).strip() in valid_dims_set)
            ]
            has_invalid_label = isinstance(raw_exp_rids, list) and len(exp_rids) != len(raw_exp_rids)
            if is_defect and (not exp_rids or has_invalid_label):
                unlabeled_defect_cases += 1
            if exp_rids:
                got_rids = {
                    f["rubric_id"] for f in real_p01 if f.get("failure_mode_id") != "invalid_rubric_citation"
                }
                got_dims = {rubric_map[rid]["dimension"] for rid in got_rids if rid in rubric_map}
                for eid in exp_rids:
                    rubric_total += 1
                    edim = rubric_map[eid]["dimension"] if eid in rubric_map else eid
                    if eid in got_rids:
                        rubric_hits += 1
                        dim_or_id_hits += 1
                        dim_tp[edim] += 1
                    elif edim in got_dims:
                        dim_or_id_hits += 1
                        dim_tp[edim] += 1
                    else:
                        dim_fn[edim] += 1

        pos_n = tp + fn
        neg_n = fp + tn
        total_evaluated = pos_n + neg_n
        coverage = round(total_evaluated / max(1, expected_cases_for_rev), 4)
        recall: float | None = round(tp / pos_n, 4) if pos_n else None
        errata_recall = round(errata_tp / (errata_tp + errata_fn), 4) if (errata_tp + errata_fn) else None
        hard_miss_n = hard_miss_tp + hard_miss_fn
        hard_human_miss_recall = round(hard_miss_tp / hard_miss_n, 4) if hard_miss_n else None
        clean_redpen_churn_rate = (
            round(sum(clean_high_churn_vals) / len(clean_high_churn_vals), 4)
            if (clean_redpen_active and clean_high_churn_vals)
            else None
        )
        fpr: float | None = round(fp / neg_n, 4) if neg_n else None
        weighted_fpr: float | None = round(weighted_fp_sum / weighted_clean_total, 4) if weighted_clean_total > 0 else None

        per_tier_stats: dict[str, Any] = {}
        for tname in ("high", "medium", "low"):
            if tname not in tier_buckets:
                continue
            tb = tier_buckets[tname]
            cnt = tb["count"]
            dr_v = tb["dr_vals"]
            per_tier_stats[tname] = {
                "count": cnt,
                "weight": tb["weight"],
                "fp": tb["fp"],
                "tn": tb["tn"],
                "fpr": round(tb["fp"] / cnt, 4) if cnt else 0.0,
                "p0_cases": tb["p0_cases"],
                "avg_decision_readiness_1_5": round(sum(dr_v) / len(dr_v), 2) if dr_v else None,
            }

        per_length_bucket_stats: dict[str, Any] = {}
        for fb in _FINE_LEN_ORDER:
            if fb not in len_buckets:
                continue
            lb = len_buckets[fb]
            cnt = lb["count"]
            dr_v = lb["dr_vals"]
            ai_v = lb["ai_vals"]
            per_length_bucket_stats[fb] = {
                "count": cnt,
                "fp": lb["fp"],
                "tn": lb["tn"],
                "fpr": round(lb["fp"] / cnt, 4) if cnt else 0.0,
                "p0_cases": lb["p0_cases"],
                "avg_decision_readiness_1_5": round(sum(dr_v) / len(dr_v), 2) if dr_v else None,
                "avg_ai_taste_score": round(sum(ai_v) / len(ai_v), 1) if ai_v else None,
            }

        length_distortion_reasons: list[str] = []
        med_st = per_length_bucket_stats.get("medium")
        if med_st and med_st["count"] >= 2:
            for ext in ("ultra_short", "extra_long"):
                es = per_length_bucket_stats.get(ext)
                if not es or es["count"] < 2:
                    continue
                if es["fpr"] - med_st["fpr"] >= 0.25:
                    length_distortion_reasons.append(
                        f"{ext}_FPR_SPIKE: {ext} FPR {es['fpr']:.1%} exceeds medium {med_st['fpr']:.1%} by >=25pp"
                    )
                if (
                    es["avg_decision_readiness_1_5"] is not None
                    and med_st["avg_decision_readiness_1_5"] is not None
                    and (med_st["avg_decision_readiness_1_5"] - es["avg_decision_readiness_1_5"]) >= 0.8
                ):
                    length_distortion_reasons.append(
                        f"{ext}_READINESS_DROP: {ext} readiness {es['avg_decision_readiness_1_5']} lags medium {med_st['avg_decision_readiness_1_5']} by >=0.8"
                    )

        has_tiered = len(per_tier_stats) >= 2 or any(t in per_tier_stats for t in ("medium", "low"))
        high_fpr = per_tier_stats["high"]["fpr"] if "high" in per_tier_stats else None
        high_p0 = per_tier_stats["high"]["p0_cases"] if "high" in per_tier_stats else clean_p0_cases
        tier_mono = None
        if "high" in per_tier_stats and "low" in per_tier_stats:
            h_dr = per_tier_stats["high"].get("avg_decision_readiness_1_5")
            l_dr = per_tier_stats["low"].get("avg_decision_readiness_1_5")
            if h_dr is not None and l_dr is not None:
                tier_mono = (per_tier_stats["high"]["fpr"] <= per_tier_stats["low"]["fpr"] + 0.05) and (h_dr >= l_dr)
            else:
                tier_mono = per_tier_stats["high"]["fpr"] <= per_tier_stats["low"]["fpr"] + 0.05

        eff_fpr_for_gate = weighted_fpr if has_tiered else fpr
        high_ok = True if high_fpr is None else (high_fpr <= max_fpr)
        p0_ok = allow_clean_p0 or ((high_p0 == 0) if has_tiered else (clean_p0_cases == 0))
        pol_viols = int(pv_map.get(rev, 0))
        rubric_id_rec = round(rubric_hits / rubric_total, 4) if rubric_total else 1.0
        defect_loc_rec = round(dim_or_id_hits / rubric_total, 4) if rubric_total else None
        require_hard_hm = bool(gov.get("calibration_require_hard_human_miss", False))
        block_len_dist = bool(gov.get("calibration_block_length_distortion", True))
        req_tier_mono = bool(gov.get("calibration_require_tier_monotonicity", True))
        gate_failure_reasons: list[str] = []
        if coverage < min_coverage:
            gate_failure_reasons.append(f"LOW_COVERAGE: {coverage:.1%} < {min_coverage:.1%} ({total_evaluated}/{expected_cases_for_rev})")
        if pos_n == 0:
            gate_failure_reasons.append("NO_DEFECT_CASES_EVALUATED: split lacks defect/errata cases required to prove recall")
        elif recall is not None and recall < min_recall:
            gate_failure_reasons.append(f"LOW_RECALL: {recall:.1%} < {min_recall:.1%}")
        if (not is_checklist_rev) and require_hard_hm and hard_miss_n == 0:
            gate_failure_reasons.append(
                "MISSING_HARD_HUMAN_MISS_CASES: open certification requires labeled source_kind='human_miss' subtle-flaw controls"
            )
        if hard_miss_n > 0 and hard_human_miss_recall is not None and hard_human_miss_recall < min_hard_miss_recall:
            gate_failure_reasons.append(
                f"LOW_HARD_HUMAN_MISS_RECALL: {hard_human_miss_recall:.1%} < {min_hard_miss_recall:.1%} "
                f"(caught {hard_miss_tp}/{hard_miss_n} human-spotted subtle flaws; silent reviewers are demoted)"
            )
        if clean_redpen_churn_rate is not None and clean_redpen_churn_rate > max_clean_redpen_churn:
            gate_failure_reasons.append(
                f"HIGH_CLEAN_REDPEN_CHURN: high-tier clean surgical edit churn {clean_redpen_churn_rate:.1%} > {max_clean_redpen_churn:.1%} "
                "(over-editing unmodified authoritative originals)"
            )
        if block_len_dist and length_distortion_reasons:
            gate_failure_reasons.append(
                "LENGTH_TAIL_DISTORTION: " + "; ".join(length_distortion_reasons[:2])
            )
        if req_tier_mono and tier_mono is False:
            gate_failure_reasons.append(
                "TIER_MONOTONICITY_INVERTED: high-tier FPR exceeded low-tier FPR or readiness was inverted"
            )
        valid_dims_all = {str(v.get("dimension") or "").strip() for v in rubric_map.values() if v.get("dimension")}
        gt_unlabeled_defects = 0
        for exp_it in gt.values():
            if exp_it.get("expected_verdict") in ("FAIL", "CONDITIONAL_PASS"):
                raw_eids = exp_it.get("expected_rubric_ids")
                if not isinstance(raw_eids, list) or not raw_eids:
                    gt_unlabeled_defects += 1
                elif any(
                    not isinstance(x, str)
                    or not x.strip()
                    or (x.strip() not in rubric_map and x.strip() not in valid_dims_all)
                    for x in raw_eids
                ):
                    gt_unlabeled_defects += 1
        if is_checklist_rev and pos_n > 0:
            if defect_loc_rec is None or unlabeled_defect_cases > 0 or gt_unlabeled_defects > 0:
                gate_failure_reasons.append(
                    f"MISSING_EXPECTED_RUBRIC_IDS: {max(1, unlabeled_defect_cases, gt_unlabeled_defects)} defect case(s) in split lack expected_rubric_ids required to verify checklist localization"
                )
            elif defect_loc_rec < min_rubric_match:
                gate_failure_reasons.append(
                    f"LOW_DEFECT_LOCALIZATION: expected defect dimension/rubric match {defect_loc_rec:.1%} < {min_rubric_match:.1%} "
                    f"(exact rubric_id_recall={rubric_id_rec:.1%})"
                )
        if neg_n == 0:
            gate_failure_reasons.append("NO_CLEAN_CONTROLS_EVALUATED: split lacks clean controls required to measure FPR")
        elif eff_fpr_for_gate is not None and eff_fpr_for_gate > max_fpr:
            gate_failure_reasons.append(f"HIGH_FPR: {eff_fpr_for_gate:.1%} > {max_fpr:.1%}")
        if not high_ok:
            gate_failure_reasons.append(f"HIGH_TIER_FPR_EXCEEDED: {high_fpr:.1%} > {max_fpr:.1%}")
        if not p0_ok:
            gate_failure_reasons.append(f"CLEAN_CONTROL_P0: {high_p0 if has_tiered else clean_p0_cases} blocking P0 false positive(s)")
        if pol_viols > 0:
            gate_failure_reasons.append(f"POLICY_OR_SCHEMA_VIOLATIONS: {pol_viols} finding(s) broke rubric ID, schema, or severity-cap rules")
        passed_gate = len(gate_failure_reasons) == 0
        per_reviewer[rev] = {
            "evaluated_cases": total_evaluated,
            "expected_cases": expected_cases_for_rev,
            "coverage_rate": coverage,
            "tp": tp,
            "fn": fn,
            "fp": fp,
            "tn": tn,
            "defect_recall": recall,
            "defect_recall_ci95": wilson_ci_95(tp, pos_n),
            "errata_recall": errata_recall,
            "hard_human_miss_recall": hard_human_miss_recall,
            "hard_miss_tp": hard_miss_tp,
            "hard_miss_fn": hard_miss_fn,
            "hard_miss_missed_cases": hard_miss_missed_cases,
            "clean_redpen_churn_rate": clean_redpen_churn_rate,
            "clean_control_fpr": fpr,
            "clean_control_fpr_ci95": wilson_ci_95(fp, neg_n),
            "weighted_clean_fpr": weighted_fpr,
            "high_tier_fpr": high_fpr,
            "high_tier_p0_cases": high_p0,
            "clean_control_p0_cases": clean_p0_cases,
            "policy_violation_count": pol_viols,
            "gate_failure_reasons": gate_failure_reasons,
            "per_tier_stats": per_tier_stats,
            "per_length_bucket_stats": per_length_bucket_stats,
            "length_distortion_alarm": bool(length_distortion_reasons),
            "length_distortion_reasons": length_distortion_reasons,
            "tier_monotonicity_ok": tier_mono,
            "known_source_slip_hits": known_slip_hits,
            "known_source_slip_cases": known_slip_cases,
            "rubric_id_recall": rubric_id_rec,
            "defect_localization_recall": defect_loc_rec,
            "missed_cases": missed_cases,
            "false_positive_cases": fp_cases,
            "passed_gate": passed_gate,
        }

    all_dims = sorted(set(dim_tp) | set(dim_fn) | set(dim_fp))
    per_dimension = {}
    for d in all_dims:
        t, m, f = dim_tp[d], dim_fn[d], dim_fp[d]
        per_dimension[d] = {
            "expected_hits": t,
            "expected_misses": m,
            "dimension_recall": round(t / (t + m), 4) if (t + m) else None,
            "clean_control_fp_findings": f,
        }

    fp_hotspots = [
        {
            "rubric_id": rid,
            "dimension": rubric_map[rid]["dimension"] if rid in rubric_map else "OPEN",
            "title": rubric_map[rid]["title"] if rid in rubric_map else rid,
            "fp_count": cnt,
            "examples": fp_examples_by_rubric[rid],
            "recommendation": "TIGHTEN_OR_CUT_RUBRIC_CLAUSE_BEFORE_TOUCHING_WRITER_RULES",
        }
        for rid, cnt in fp_by_rubric.most_common()
    ]

    all_passed = bool(per_reviewer) and all(v["passed_gate"] for v in per_reviewer.values())
    return {
        "split": eff_split,
        "case_count": len(gt),
        "tuning_allowed": eff_split == "dev",
        "reportable": eff_split == "val",
        "gate_thresholds": {
            "min_recall": min_recall,
            "max_fpr": max_fpr,
            "min_coverage": min_coverage,
            "min_rubric_match": min_rubric_match,
            "allow_clean_p0": allow_clean_p0,
        },
        "all_reviewers_passed": all_passed,
        "per_reviewer": per_reviewer,
        "per_dimension_stats": per_dimension,
        "per_rubric_fp_hotspots": fp_hotspots,
        "overall": summarize_verdicts(scoped_rows, rubric_map, governance=gov),
    }
