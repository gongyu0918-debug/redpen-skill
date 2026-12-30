"""Watchlist (two-strike / cross-family promotion gate) manager."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from common import DEFAULT_GOVERNANCE, utc_now_iso, write_json
from ledger import NON_REAL_CARRIERS


def load_watchlist(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": "1.0", "items": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_watchlist(path: Path, data: dict[str, Any]) -> None:
    write_json(path, data)


def ingest_verdicts(
    watchlist: dict[str, Any],
    rows: list[dict[str, Any]],
    governance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)
    min_genres = int(gov["watchlist_min_genres"])
    min_families = int(gov["watchlist_min_families"])

    items = watchlist.setdefault("items", {})
    added_sightings = 0
    newly_ready: list[str] = []
    l1_fast_track: list[str] = []
    recurred_promoted: list[str] = []

    for rec in rows:
        for f in rec.get("findings") or []:
            carrier = f.get("recommended_carrier", "")
            sev = f.get("severity", "")
            if carrier in NON_REAL_CARRIERS or sev not in ("P0", "P1"):
                continue
            fmid = f["failure_mode_id"]
            entry = items.get(fmid)
            if entry is None:
                entry = {
                    "failure_mode_id": fmid,
                    "status": "WATCHING",
                    "rubric_ids": [],
                    "genres": [],
                    "reviewer_families": [],
                    "severities": [],
                    "preferred_carrier": carrier,
                    "fast_track_l1_p0": False,
                    "promoted_at": None,
                    "promoted_carrier": None,
                    "promoted_note": None,
                    "sightings": [],
                }
                items[fmid] = entry

            dedup_key = (rec["run_id"], rec["case_id"], rec["reviewer_id"], f["rubric_id"])
            existing_keys = {
                (s["run_id"], s["case_id"], s.get("reviewer_id", ""), s["rubric_id"])
                for s in entry["sightings"]
            }
            if dedup_key in existing_keys:
                continue

            entry["sightings"].append(
                {
                    "run_id": rec["run_id"],
                    "case_id": rec["case_id"],
                    "genre": rec["genre"],
                    "reviewer_id": rec["reviewer_id"],
                    "reviewer_family": rec["reviewer_family"],
                    "severity": sev,
                    "rubric_id": f["rubric_id"],
                    "recommended_carrier": carrier,
                    "evidence_quote": f["evidence_quote"][:160],
                    "reason": f["reason"][:200],
                }
            )
            added_sightings += 1

            for field, val in (
                ("rubric_ids", f["rubric_id"]),
                ("genres", rec["genre"]),
                ("reviewer_families", rec["reviewer_family"]),
                ("severities", sev),
            ):
                if val not in entry[field]:
                    entry[field].append(val)

            if sev == "P0" and carrier == "L1_engine_or_script":
                entry["fast_track_l1_p0"] = True
                if fmid not in l1_fast_track:
                    l1_fast_track.append(fmid)

            rank = {"L1_engine_or_script": 1, "L2_domain_leaf": 2, "L3_core_rule": 3}
            if rank.get(carrier, 9) < rank.get(entry.get("preferred_carrier", ""), 9):
                entry["preferred_carrier"] = carrier

            if entry["status"] == "PROMOTED":
                if fmid not in recurred_promoted:
                    recurred_promoted.append(fmid)
            elif entry["status"] == "WATCHING":
                qualifies = (len(entry["genres"]) >= min_genres) or (len(entry["reviewer_families"]) >= min_families)
                if qualifies:
                    entry["status"] = "READY_TO_PROMOTE"
                    newly_ready.append(fmid)

    return {
        "added_sightings": added_sightings,
        "newly_ready_to_promote": sorted(set(newly_ready)),
        "l1_p0_fast_track": sorted(set(l1_fast_track)),
        "recurred_promoted_modes": sorted(set(recurred_promoted)),
        "total_items": len(items),
    }


def promote_item(
    watchlist: dict[str, Any],
    failure_mode_id: str,
    *,
    carrier: str,
    note: str,
    force: bool = False,
) -> dict[str, Any]:
    items = watchlist.get("items") or {}
    if failure_mode_id not in items:
        raise KeyError(f"Unknown failure_mode_id in watchlist: {failure_mode_id}")
    entry = items[failure_mode_id]
    is_l1_p0 = bool(entry.get("fast_track_l1_p0")) and carrier == "L1_engine_or_script"
    if not force and not is_l1_p0 and entry["status"] != "READY_TO_PROMOTE":
        raise ValueError(
            f"Cannot promote {failure_mode_id} (status={entry['status']}, genres={len(entry['genres'])}, "
            f"families={len(entry['reviewer_families'])}). Needs READY_TO_PROMOTE, L1 P0 fast-track, or --force."
        )
    entry["status"] = "PROMOTED"
    entry["promoted_at"] = utc_now_iso()
    entry["promoted_carrier"] = carrier
    entry["promoted_note"] = note
    return entry


def ingest_open_findings(
    watchlist: dict[str, Any],
    open_findings: list[dict[str, Any]],
    *,
    run_id: str,
    genre_by_case: dict[str, str] | None = None,
    governance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Track out-of-rubric open-review P0/P1 findings and transition to READY_TO_PROMOTE under two-strike gate."""
    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)
    min_genres = int(gov["watchlist_min_genres"])
    min_families = int(gov["watchlist_min_families"])

    items = watchlist.setdefault("items", {})
    added = 0
    tracked: list[str] = []
    newly_ready: list[str] = []
    gmap = genre_by_case or {}
    for f in open_findings:
        sev = str(f.get("severity") or "")
        if sev not in ("P0", "P1"):
            continue
        raw_id = str(f.get("failure_mode_id") or "").strip()
        if not raw_id:
            continue
        fmid = raw_id if raw_id.startswith("open_") else f"open_{raw_id}"
        cid = str(f.get("case_id") or "")
        rev_id = str(f.get("reviewer_id") or "open_reviewer")
        fam = str(f.get("reviewer_family") or "unknown")
        genre = gmap.get(cid, "document")
        entry = items.get(fmid)
        if entry is None:
            entry = {
                "failure_mode_id": fmid,
                "status": "WATCHING",
                "source": "open_review",
                "rubric_ids": ["OPEN_NEW"],
                "genres": [],
                "reviewer_families": [],
                "severities": [],
                "preferred_carrier": "L2_domain_leaf",
                "fast_track_l1_p0": False,
                "promoted_at": None,
                "promoted_carrier": None,
                "promoted_note": None,
                "sightings": [],
            }
            items[fmid] = entry

        dedup_key = (run_id, cid, rev_id, "OPEN_NEW")
        existing_keys = {
            (s["run_id"], s["case_id"], s.get("reviewer_id", ""), s["rubric_id"])
            for s in entry["sightings"]
        }
        if dedup_key in existing_keys:
            continue

        entry["sightings"].append(
            {
                "run_id": run_id,
                "case_id": cid,
                "genre": genre,
                "reviewer_id": rev_id,
                "reviewer_family": fam,
                "severity": sev,
                "rubric_id": "OPEN_NEW",
                "recommended_carrier": "L2_domain_leaf",
                "evidence_quote": str(f.get("evidence_quote") or "")[:160],
                "reason": str(f.get("reason") or "")[:200],
            }
        )
        added += 1
        tracked.append(fmid)
        for field, val in (("genres", genre), ("reviewer_families", fam), ("severities", sev)):
            if val not in entry[field]:
                entry[field].append(val)
        if entry["status"] == "WATCHING":
            if (len(entry["genres"]) >= min_genres) or (len(entry["reviewer_families"]) >= min_families):
                entry["status"] = "READY_TO_PROMOTE"
                newly_ready.append(fmid)
    return {
        "added_open_sightings": added,
        "open_modes_tracked": sorted(set(tracked)),
        "open_newly_ready_to_promote": sorted(set(newly_ready)),
    }


def ingest_turing_clues(
    watchlist: dict[str, Any],
    clues: list[dict[str, Any]],
    *,
    run_id: str,
    governance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Harvest substantive non-carrier Paired Turing clues into watchlist under two-strike/cross-family gate."""
    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)
    min_genres = int(gov["watchlist_min_genres"])
    min_families = int(gov["watchlist_min_families"])

    items = watchlist.setdefault("items", {})
    added = 0
    tracked: list[str] = []
    newly_ready: list[str] = []

    for c in clues:
        cat = str(c.get("category") or "").strip()
        if not cat or cat == "source_carrier_artifact":
            continue
        fmid = cat if cat.startswith("turing_") else f"turing_{cat}"
        cid = str(c.get("case_id") or "")
        genre = str(c.get("genre") or "document")
        judge = str(c.get("judge") or "turing_judge")
        fam = str(c.get("judge_family") or "unknown")
        clue_txt = str(c.get("clue") or "")
        entry = items.get(fmid)
        if entry is None:
            entry = {
                "failure_mode_id": fmid,
                "status": "WATCHING",
                "source": "turing_clue",
                "rubric_ids": ["TURING_CLUE"],
                "genres": [],
                "reviewer_families": [],
                "severities": ["P1"],
                "preferred_carrier": "L2_domain_leaf",
                "fast_track_l1_p0": False,
                "promoted_at": None,
                "promoted_carrier": None,
                "promoted_note": None,
                "sightings": [],
            }
            items[fmid] = entry

        dedup_key = (run_id, cid, judge, "TURING_CLUE")
        existing_keys = {
            (s["run_id"], s["case_id"], s.get("reviewer_id", ""), s["rubric_id"])
            for s in entry["sightings"]
        }
        if dedup_key in existing_keys:
            continue

        entry["sightings"].append(
            {
                "run_id": run_id,
                "case_id": cid,
                "genre": genre,
                "reviewer_id": judge,
                "reviewer_family": fam,
                "severity": "P1",
                "rubric_id": "TURING_CLUE",
                "recommended_carrier": "L2_domain_leaf",
                "evidence_quote": clue_txt[:160],
                "reason": f"[Turing Gold-vs-AI] {clue_txt[:200]}",
            }
        )
        added += 1
        tracked.append(fmid)
        for field, val in (("genres", genre), ("reviewer_families", fam)):
            if val not in entry[field]:
                entry[field].append(val)
        if entry["status"] == "WATCHING":
            if len(entry["genres"]) >= min_genres or len(entry["reviewer_families"]) >= min_families:
                entry["status"] = "READY_TO_PROMOTE"
                newly_ready.append(fmid)

    return {
        "added_turing_sightings": added,
        "turing_modes_tracked": sorted(set(tracked)),
        "turing_newly_ready_to_promote": sorted(set(newly_ready)),
    }


def ingest_redpen_edits(
    watchlist: dict[str, Any],
    open_verdicts: list[dict[str, Any]],
    *,
    run_id: str,
    genre_by_case: dict[str, str] | None = None,
    governance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Harvest Track-2 minimal surgical redpen_edits into watchlist under the two-strike / cross-family gate."""
    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)
    min_genres = int(gov["watchlist_min_genres"])
    min_families = int(gov["watchlist_min_families"])

    items = watchlist.setdefault("items", {})
    added = 0
    tracked: list[str] = []
    newly_ready: list[str] = []
    gmap = genre_by_case or {}

    for rec in open_verdicts:
        cid = str(rec.get("case_id") or "")
        rev_id = str(rec.get("reviewer_id") or "open_reviewer")
        fam = str(rec.get("reviewer_family") or "unknown")
        genre = gmap.get(cid, str(rec.get("genre") or "document"))
        for ed in rec.get("redpen_edits") or []:
            if not isinstance(ed, dict):
                continue
            cat = str(ed.get("reason_category") or "other_substantive_edit").strip().lower()
            if not cat:
                cat = "other_substantive_edit"
            fmid = cat if cat.startswith("redpen_") else f"redpen_{cat}"
            entry = items.get(fmid)
            if entry is None:
                entry = {
                    "failure_mode_id": fmid,
                    "status": "WATCHING",
                    "source": "redpen_surgery",
                    "rubric_ids": ["REDPEN_SURGERY"],
                    "genres": [],
                    "reviewer_families": [],
                    "severities": ["P1"],
                    "preferred_carrier": "L2_domain_leaf",
                    "fast_track_l1_p0": False,
                    "promoted_at": None,
                    "promoted_carrier": None,
                    "promoted_note": None,
                    "sightings": [],
                }
                items[fmid] = entry

            dedup_key = (run_id, cid, rev_id, "REDPEN_SURGERY")
            existing_keys = {
                (s["run_id"], s["case_id"], s.get("reviewer_id", ""), s["rubric_id"])
                for s in entry["sightings"]
            }
            if dedup_key in existing_keys:
                continue

            op_lbl = str(ed.get("op") or "REPLACE").upper()
            q_txt = str(ed.get("quote") or "")[:140]
            rsn_txt = str(ed.get("reason") or "")[:180]
            entry["sightings"].append(
                {
                    "run_id": run_id,
                    "case_id": cid,
                    "genre": genre,
                    "reviewer_id": rev_id,
                    "reviewer_family": fam,
                    "severity": "P1",
                    "rubric_id": "REDPEN_SURGERY",
                    "recommended_carrier": "L2_domain_leaf",
                    "evidence_quote": q_txt,
                    "reason": f"[RedPen {op_lbl}] {rsn_txt}",
                }
            )
            added += 1
            tracked.append(fmid)
            for field, val in (("genres", genre), ("reviewer_families", fam)):
                if val not in entry[field]:
                    entry[field].append(val)
            if entry["status"] == "WATCHING":
                if len(entry["genres"]) >= min_genres or len(entry["reviewer_families"]) >= min_families:
                    entry["status"] = "READY_TO_PROMOTE"
                    newly_ready.append(fmid)

    return {
        "added_redpen_sightings": added,
        "redpen_modes_tracked": sorted(set(tracked)),
        "redpen_newly_ready_to_promote": sorted(set(newly_ready)),
    }


def retire_item(watchlist: dict[str, Any], failure_mode_id: str, *, note: str) -> dict[str, Any]:
    items = watchlist.get("items") or {}
    if failure_mode_id not in items:
        raise KeyError(f"Unknown failure_mode_id in watchlist: {failure_mode_id}")
    entry = items[failure_mode_id]
    entry["status"] = "RETIRED"
    entry["promoted_note"] = note
    return entry
