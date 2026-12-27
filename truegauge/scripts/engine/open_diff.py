"""Compare frozen-checklist verdicts vs open adversarial verdicts to spot overstrict rubrics and out-of-rubric blind spots."""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .ledger import NON_REAL_CARRIERS


def _real_p01(rec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        f
        for f in rec.get("findings") or []
        if f.get("recommended_carrier") not in NON_REAL_CARRIERS and f.get("severity") in ("P0", "P1")
    ]


def compare_checklist_vs_open(
    checklist_rows: list[dict[str, Any]],
    open_rows: list[dict[str, Any]],
    rubric_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    chk_by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    opn_by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in checklist_rows:
        chk_by_case[r["case_id"]].append(r)
    for r in open_rows:
        opn_by_case[r["case_id"]].append(r)

    shared_cases = sorted(set(chk_by_case) & set(opn_by_case))
    both_pass = both_flag = checklist_only_flag = open_only_flag = 0
    overstrict_counter: Counter[str] = Counter()
    overstrict_cases: list[dict[str, Any]] = []
    open_only_novel_findings: list[dict[str, Any]] = []
    both_flagged_open_findings: list[dict[str, Any]] = []

    for cid in shared_cases:
        crecs = chk_by_case[cid]
        orecs = opn_by_case[cid]
        chk_flagged = any(r["verdict"] != "PASS" for r in crecs)
        opn_flagged = any(r["verdict"] != "PASS" for r in orecs)

        if not chk_flagged and not opn_flagged:
            both_pass += 1
        elif chk_flagged and opn_flagged:
            both_flag += 1
        elif chk_flagged and not opn_flagged:
            checklist_only_flag += 1
            flagged_rids = sorted({f["rubric_id"] for r in crecs for f in _real_p01(r)})
            for rid in flagged_rids:
                overstrict_counter[rid] += 1
            overstrict_cases.append(
                {
                    "case_id": cid,
                    "checklist_rubric_ids": flagged_rids,
                    "checklist_reasons": [f["reason"][:140] for r in crecs for f in _real_p01(r)][:4],
                    "open_reviewers_all_pass": [r["reviewer_id"] for r in orecs],
                }
            )
        else:
            open_only_flag += 1
            for r in orecs:
                for f in _real_p01(r):
                    open_only_novel_findings.append(
                        {
                            "case_id": cid,
                            "reviewer_id": r["reviewer_id"],
                            "reviewer_family": r["reviewer_family"],
                            "severity": f["severity"],
                            "failure_mode_id": f["failure_mode_id"],
                            "evidence_quote": f["evidence_quote"][:140],
                            "reason": f["reason"][:180],
                        }
                    )

        if chk_flagged and opn_flagged:
            for r in orecs:
                for f in _real_p01(r):
                    if f["rubric_id"] == "OPEN_NEW":
                        both_flagged_open_findings.append(
                            {
                                "case_id": cid,
                                "reviewer_id": r["reviewer_id"],
                                "reviewer_family": r["reviewer_family"],
                                "severity": f["severity"],
                                "failure_mode_id": f["failure_mode_id"],
                                "evidence_quote": f["evidence_quote"][:140],
                                "reason": f["reason"][:180],
                            }
                        )

    overstrict_rubrics = [
        {
            "rubric_id": rid,
            "dimension": rubric_map[rid]["dimension"] if rid in rubric_map else "OPEN",
            "title": rubric_map[rid]["title"] if rid in rubric_map else rid,
            "checklist_only_hits": cnt,
            "hint": "Checklist flagged P0/P1 while open recipient reviewer passed; verify against real corpus before adding rules.",
        }
        for rid, cnt in overstrict_counter.most_common()
    ]

    return {
        "shared_cases": len(shared_cases),
        "matrix": {
            "both_pass": both_pass,
            "both_flag": both_flag,
            "checklist_only_flag": checklist_only_flag,
            "open_only_flag": open_only_flag,
        },
        "potential_overstrict_rubrics": overstrict_rubrics,
        "overstrict_cases": overstrict_cases,
        "open_only_novel_findings": open_only_novel_findings,
        "both_flagged_open_findings": both_flagged_open_findings,
        "novel_open_findings": open_only_novel_findings,
    }
