"""External ground-truth anchor: extract & aggregate human edit diffs (draft -> human final)."""
from __future__ import annotations

from collections import Counter
import difflib
from pathlib import Path
import re
from typing import Any

from common import append_jsonl, load_jsonl, utc_now_iso

_SPLIT_RE = re.compile(r"(?<=[。！？；.!?\n])\s*")


def _segment_text(text: str) -> list[str]:
    out: list[str] = []
    for raw in _SPLIT_RE.split(text.strip()):
        s = raw.strip()
        if s:
            out.append(s)
    return out


def extract_human_diff(draft_text: str, final_text: str, *, case_id: str) -> dict[str, Any]:
    a = _segment_text(draft_text)
    b = _segment_text(final_text)
    sm = difflib.SequenceMatcher(a=a, b=b)
    changes: list[dict[str, Any]] = []
    idx = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        idx += 1
        changes.append(
            {
                "change_id": f"E{idx:02d}",
                "op": tag,
                "draft_before": " ".join(a[i1:i2])[:300],
                "human_after": " ".join(b[j1:j2])[:300],
            }
        )
    return {
        "case_id": case_id,
        "draft_segments": len(a),
        "final_segments": len(b),
        "similarity_ratio": round(sm.ratio(), 4),
        "change_count": len(changes),
        "changes": changes,
    }


def record_human_edits(
    ledger_path: Path,
    *,
    case_id: str,
    genre: str,
    edits: list[dict[str, Any]],
    untouched_checklist_flags: list[str] | None = None,
    note: str = "",
) -> dict[str, Any]:
    rec = {
        "recorded_at": utc_now_iso(),
        "case_id": case_id,
        "genre": genre,
        "edits": edits,
        "untouched_checklist_flags": untouched_checklist_flags or [],
        "note": note,
    }
    append_jsonl(ledger_path, rec)
    return rec


def summarize_human_edits(ledger_path: Path, rubric_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not ledger_path.is_file():
        return {"total_cases": 0, "edit_counts_by_dimension": {}, "edit_counts_by_rubric": {}, "ignored_checklist_flags": {}}
    rows = load_jsonl(ledger_path)
    by_rubric: Counter[str] = Counter()
    by_dim: Counter[str] = Counter()
    ignored_by_rubric: Counter[str] = Counter()
    for r in rows:
        for e in r.get("edits") or []:
            rid = str(e.get("rubric_id") or "UNMAPPED")
            by_rubric[rid] += 1
            dim = rubric_map[rid]["dimension"] if rid in rubric_map else "UNMAPPED"
            by_dim[dim] += 1
        for rid in r.get("untouched_checklist_flags") or []:
            ignored_by_rubric[str(rid)] += 1

    weight_signals = []
    for rid in sorted(set(by_rubric) | set(ignored_by_rubric)):
        h_edit = by_rubric[rid]
        h_ign = ignored_by_rubric[rid]
        signal = "KEEP"
        if h_edit >= 2 and h_ign == 0:
            signal = "UPWEIGHT"
        elif h_ign >= 2 and h_edit == 0:
            signal = "DOWNWEIGHT_OR_PRUNE"
        weight_signals.append(
            {
                "rubric_id": rid,
                "dimension": rubric_map[rid]["dimension"] if rid in rubric_map else "UNMAPPED",
                "human_edits": h_edit,
                "checklist_flagged_but_human_untouched": h_ign,
                "signal": signal,
            }
        )
    return {
        "total_cases": len(rows),
        "edit_counts_by_dimension": dict(by_dim.most_common()),
        "edit_counts_by_rubric": dict(by_rubric.most_common()),
        "ignored_checklist_flags": dict(ignored_by_rubric.most_common()),
        "weight_signals": weight_signals,
    }


def record_human_surplus(
    ledger_path: Path,
    *,
    run_id: str,
    human_found: int,
    machine_found: int,
    overlap_found: int,
    missed_examples: list[dict[str, Any]] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Track human-surplus findings per round (issues spotted by human that strict_recipient missed; target -> 0)."""
    surplus = max(0, int(human_found) - int(overlap_found))
    capture_rate = round(int(overlap_found) / int(human_found), 4) if int(human_found) > 0 else 1.0
    rec = {
        "recorded_at": utc_now_iso(),
        "run_id": run_id,
        "human_found": int(human_found),
        "machine_found": int(machine_found),
        "overlap_found": int(overlap_found),
        "human_surplus_findings": surplus,
        "machine_capture_of_human_rate": capture_rate,
        "missed_examples": list(missed_examples or [])[:12],
        "note": note,
    }
    append_jsonl(ledger_path, rec)
    return rec


def summarize_human_surplus(ledger_path: Path) -> dict[str, Any]:
    """Summarize trend of human_surplus_findings across rounds (shrinking surplus = sharper reviewer)."""
    if not ledger_path.is_file():
        return {"total_rounds": 0, "latest": None, "trend": "UNMEASURED", "history": []}
    rows = load_jsonl(ledger_path)
    if not rows:
        return {"total_rounds": 0, "latest": None, "trend": "UNMEASURED", "history": []}
    surpluses = [int(r.get("human_surplus_findings") or 0) for r in rows]
    trend = "STABLE"
    if len(surpluses) >= 2:
        if surpluses[-1] < surpluses[0]:
            trend = "IMPROVING"
        elif surpluses[-1] > surpluses[0]:
            trend = "REGRESSING"
    return {
        "total_rounds": len(rows),
        "latest": rows[-1],
        "avg_human_surplus": round(sum(surpluses) / len(surpluses), 2),
        "trend": trend,
        "history": rows[-8:],
    }
