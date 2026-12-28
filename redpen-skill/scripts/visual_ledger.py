"""Visual & Multimodal Artifact Inspection Ledger for RedPen.

Provides zero-dependency inspection for DOCX (SHA256, embedded media, LibreOffice PDF/PNG rendering +
embedded font check) and XLSX (formulas, cached formula errors, page setup), plus visual verdict
validation, calibration scoring, and text + visual ledger merging.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
import zipfile

from common import VALID_SEVERITIES, VALID_VERDICTS, load_jsonl, wilson_ci_95

VISUAL_LAYERS = {"engine", "routing_rule", "content", "renderer_artifact"}
PROVENANCE_FIELDS = ("run_id", "build_commit", "docx_sha256", "prompt_version", "rubric_version")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def load_visual_rubric_map(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["id"]: item for item in data.get("items", [])}


def validate_visual_verdict(
    rec: dict[str, Any],
    rubric_map: dict[str, dict[str, Any]],
    *,
    require_provenance: bool = True,
) -> list[str]:
    if not isinstance(rec, dict):
        return ["visual verdict record must be a JSON object"]
    errs: list[str] = []
    req_str = ["case_id", "reviewer_id", "verdict"]
    if require_provenance:
        req_str = list(PROVENANCE_FIELDS) + req_str
    for k in req_str:
        if k not in rec or not isinstance(rec[k], str) or not rec[k].strip():
            errs.append(f"missing, non-string, or empty required field: {k}")
        elif k in ("reviewer_id", "case_id", "run_id") and rec[k] != rec[k].strip():
            errs.append(f"leading or trailing whitespace not allowed in {k}: {rec[k]!r}")
    if require_provenance and isinstance(rec.get("run_id"), str) and rec["run_id"].strip() == "<legacy>":
        errs.append("reserved sentinel '<legacy>' is not allowed as run_id")
    for k in ("measured_pages", "findings", "score_1_5"):
        if k not in rec:
            errs.append(f"missing required field: {k}")
    if "is_arbitration" in rec and not isinstance(rec["is_arbitration"], bool):
        errs.append(f"invalid is_arbitration (must be boolean): {rec['is_arbitration']!r}")
    if rec.get("docx_sha256") and (not isinstance(rec["docx_sha256"], str) or not _SHA256_RE.match(rec["docx_sha256"])):
        errs.append(f"invalid docx_sha256: {rec['docx_sha256']}")
    if errs:
        return errs

    if rec["verdict"] not in VALID_VERDICTS:
        errs.append(f"invalid verdict: {rec['verdict']}")
    if isinstance(rec["score_1_5"], bool) or not isinstance(rec["score_1_5"], int) or not (1 <= rec["score_1_5"] <= 5):
        errs.append(f"invalid score_1_5: {rec['score_1_5']}")
    min_pages = 1 if require_provenance else 0
    if isinstance(rec["measured_pages"], bool) or not isinstance(rec["measured_pages"], int) or rec["measured_pages"] < min_pages:
        errs.append(f"invalid measured_pages (must be integer >= {min_pages}): {rec['measured_pages']}")
    if not isinstance(rec["findings"], list):
        return ["findings must be a list"]

    for i, f in enumerate(rec["findings"]):
        if not isinstance(f, dict):
            errs.append(f"finding[{i}] must be an object")
            continue
        for fk in ("rubric_id", "severity", "location", "evidence", "basis", "layer"):
            if fk not in f or not isinstance(f[fk], str) or not f[fk].strip():
                errs.append(f"finding[{i}] missing, non-string, or empty {fk}")
        if "page" not in f or isinstance(f["page"], bool) or not isinstance(f["page"], int) or f["page"] < 0:
            errs.append(f"finding[{i}] invalid page: {f.get('page')!r}")
        rid = f.get("rubric_id") if isinstance(f.get("rubric_id"), str) else ""
        sev = f.get("severity") if isinstance(f.get("severity"), str) else ""
        layer = f.get("layer") if isinstance(f.get("layer"), str) else ""
        if rid not in rubric_map:
            errs.append(f"finding[{i}] unknown visual rubric_id: {rid}")
        elif sev == "P0" and rubric_map[rid].get("basis_type") == "practice":
            errs.append(f"finding[{i}] policy violation: practice visual rubric {rid} cannot be graded P0")
        if sev not in VALID_SEVERITIES:
            errs.append(f"finding[{i}] invalid severity: {sev}")
        if layer not in VISUAL_LAYERS:
            errs.append(f"finding[{i}] invalid layer: {layer}")

    if not errs:
        real = [f for f in rec["findings"] if f.get("layer") != "renderer_artifact"]
        has_p0 = any(f["severity"] == "P0" for f in real)
        has_p1 = any(f["severity"] == "P1" for f in real)
        v = rec["verdict"]
        if v == "PASS" and (has_p0 or has_p1):
            errs.append("verdict/findings inconsistency: PASS cannot contain real P0 or P1")
        elif v == "CONDITIONAL_PASS" and (has_p0 or not has_p1):
            errs.append("verdict/findings inconsistency: CONDITIONAL_PASS requires P1 without P0")
        elif v == "FAIL" and not (has_p0 or has_p1):
            errs.append("verdict/findings inconsistency: FAIL requires at least one real P0 or P1")
    return errs


def load_validated_visual_verdicts(
    path: Path,
    rubric_map: dict[str, dict[str, Any]],
    *,
    require_provenance: bool = True,
) -> list[dict[str, Any]]:
    rows = load_jsonl(path)
    all_errs: list[str] = []
    for idx, rec in enumerate(rows, 1):
        errs = validate_visual_verdict(rec, rubric_map, require_provenance=require_provenance)
        if errs:
            all_errs.append(f"{path}:{idx} -> {'; '.join(errs)}")
    if all_errs:
        raise ValueError("Invalid visual verdict ledger:\n" + "\n".join(all_errs))
    return rows


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    u = a | b
    return len(a & b) / len(u) if u else 1.0


def summarize_visual_verdicts(rows: list[dict[str, Any]], rubric_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    run_ids: set[str] = set()
    for r in rows:
        rid = str(r.get("run_id") or "<legacy>")
        run_ids.add(rid)
        by_key[(rid, r["case_id"])].append(r)

    p0_cases = p1_cases = fail_cases = cond_cases = dual_total = dual_agree = 0
    sev_counts: Counter[str] = Counter()
    layer_counts: Counter[str] = Counter()
    rubric_counts: Counter[str] = Counter()
    jacc_p01: list[float] = []
    needs_arb: list[dict[str, Any]] = []

    for (rid, cid), crecs in sorted(by_key.items()):
        primaries = [r for r in crecs if r.get("is_arbitration") is not True]
        arbs = [r for r in crecs if r.get("is_arbitration") is True]
        eval_recs = primaries if primaries else crecs
        # Only honor independent arbitrators distinct from all primary reviewers (whitespace-normalized) when primaries genuinely disagreed!
        primary_verdicts = {r["verdict"] for r in primaries}
        primary_revs = {str(r.get("reviewer_id") or "").strip() for r in primaries}
        independent_arbs = [r for r in arbs if str(r.get("reviewer_id") or "").strip() not in primary_revs]
        valid_arb = bool(independent_arbs) and len(primary_revs) >= 2 and len(primary_verdicts) >= 2
        resolved = [independent_arbs[-1]] if valid_arb else eval_recs

        c_p0 = c_p1 = c_fail = c_cond = False
        for r in resolved:
            real = [f for f in r["findings"] if f["layer"] != "renderer_artifact"]
            if r["verdict"] == "FAIL":
                c_fail = True
            elif r["verdict"] == "CONDITIONAL_PASS":
                c_cond = True
            for f in real:
                sev_counts[f["severity"]] += 1
                layer_counts[f["layer"]] += 1
                rubric_counts[f["rubric_id"]] += 1
                if f["severity"] == "P0":
                    c_p0 = True
                elif f["severity"] == "P1":
                    c_p1 = True
        if c_p0:
            p0_cases += 1
        if c_p1:
            p1_cases += 1
        if c_fail:
            fail_cases += 1
        elif c_cond:
            cond_cases += 1

        if len(eval_recs) >= 2:
            dual_total += 1
            if len({r["verdict"] for r in eval_recs}) == 1:
                dual_agree += 1
            elif not independent_arbs:
                needs_arb.append({"run_id": rid, "case_id": cid, "verdicts": {r["reviewer_id"]: r["verdict"] for r in eval_recs}})
            pairs = []
            for r1, r2 in combinations(eval_recs, 2):
                s1 = {f["rubric_id"] for f in r1["findings"] if f["layer"] != "renderer_artifact" and f["severity"] in ("P0", "P1")}
                s2 = {f["rubric_id"] for f in r2["findings"] if f["layer"] != "renderer_artifact" and f["severity"] in ("P0", "P1")}
                pairs.append(_jaccard(s1, s2))
            jacc_p01.append(sum(pairs) / len(pairs))

    n = len(by_key)
    return {
        "dimension": "visual",
        "run_ids": sorted(run_ids),
        "run_case_pairs": sorted([rid, cid] for rid, cid in by_key),
        "total_verdicts": len(rows),
        "unique_cases": n,
        "case_ids": sorted({cid for _, cid in by_key}),
        "p0_cases": p0_cases,
        "p0_rate": round(p0_cases / n, 4) if n else 0.0,
        "p1_cases": p1_cases,
        "fail_cases": fail_cases,
        "fail_rate": round(fail_cases / n, 4) if n else 0.0,
        "conditional_pass_cases": cond_cases,
        "severity_counts": dict(sorted(sev_counts.items())),
        "layer_counts": dict(sorted(layer_counts.items())),
        "rubric_counts": dict(rubric_counts.most_common()),
        "dual_reviewed_cases": dual_total,
        "dual_agreement_rate": round(dual_agree / dual_total, 4) if dual_total else None,
        "dual_rubric_jaccard_mean": round(sum(jacc_p01) / len(jacc_p01), 4) if jacc_p01 else None,
        "needs_arbitration": needs_arb,
    }


def score_visual_calibration(
    rows: list[dict[str, Any]],
    ground_truth: list[dict[str, Any]],
    rubric_map: dict[str, dict[str, Any]],
    *,
    min_recall: float = 0.90,
    max_fpr: float = 0.05,
) -> dict[str, Any]:
    gt = {item["case_id"]: item for item in ground_truth}
    by_rev: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if not r.get("is_arbitration"):
            by_rev[str(r["reviewer_id"]).strip()].append(r)

    per_rev: dict[str, Any] = {}
    for rev, rlist in sorted(by_rev.items()):
        tp = fn = fp = tn = rhits = rtot = dup_cases = 0
        missed: list[str] = []
        fps: list[str] = []
        # Deduplicate per (reviewer_id, case_id): duplicate case rows invalidate the case so repeating 1 TP 10x NEVER inflates coverage!
        by_cid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rlist:
            cid = str(r.get("case_id") or "").strip()
            if cid in gt:
                by_cid[cid].append(r)
        for cid, crecs in sorted(by_cid.items()):
            if len(crecs) > 1:
                dup_cases += 1
                continue
            r = crecs[0]
            exp = gt[cid]
            is_def = exp["expected_verdict"] in ("FAIL", "CONDITIONAL_PASS")
            pred_def = r["verdict"] in ("FAIL", "CONDITIONAL_PASS")
            if is_def and pred_def:
                tp += 1
            elif is_def and not pred_def:
                fn += 1
                missed.append(cid)
            elif not is_def and pred_def:
                fp += 1
                fps.append(cid)
            else:
                tn += 1
            if exp.get("expected_rubric_ids"):
                rtot += len(exp["expected_rubric_ids"])
                got = {f["rubric_id"] for f in r["findings"] if f["layer"] != "renderer_artifact"}
                rhits += sum(1 for eid in exp["expected_rubric_ids"] if eid in got)
        pos_n = tp + fn
        neg_n = fp + tn
        cov = round((pos_n + neg_n) / max(1, len(gt)), 4)
        rec = round(tp / pos_n, 4) if pos_n else None
        fpr = round(fp / neg_n, 4) if neg_n else None
        per_rev[rev] = {
            "evaluated_cases": pos_n + neg_n,
            "expected_cases": len(gt),
            "duplicate_case_conflicts": dup_cases,
            "coverage_rate": cov,
            "tp": tp,
            "fn": fn,
            "fp": fp,
            "tn": tn,
            "defect_recall": rec,
            "defect_recall_ci95": wilson_ci_95(tp, pos_n),
            "false_positive_rate": fpr,
            "fpr_ci95": wilson_ci_95(fp, neg_n),
            "rubric_id_recall": round(rhits / rtot, 4) if rtot else 1.0,
            "missed_cases": missed,
            "false_positive_cases": fps,
            "passed_gate": (
                dup_cases == 0
                and cov >= 0.95
                and pos_n >= 1
                and neg_n >= 1
                and rec is not None
                and rec >= min_recall
                and fpr is not None
                and fpr <= max_fpr
            ),
        }
    return {
        "all_reviewers_passed": bool(per_rev) and all(v["passed_gate"] for v in per_rev.values()),
        "per_reviewer": per_rev,
        "overall": summarize_visual_verdicts(rows, rubric_map),
    }


def merge_text_and_visual_summaries(text_summary: dict[str, Any], visual_summary: dict[str, Any]) -> dict[str, Any]:
    """Unify text verdict ledger + visual verdict ledger into a release readiness scorecard (rejects empty or mismatched case sets)."""
    text_cases = int(text_summary.get("unique_cases") or 0)
    vis_cases = int(visual_summary.get("unique_cases") or 0)
    text_cids = set(str(x) for x in (text_summary.get("case_ids") or []))
    vis_cids = set(str(x) for x in (visual_summary.get("case_ids") or []))
    combined_p0 = int(text_summary.get("p0_cases") or 0) + int(visual_summary.get("p0_cases") or 0)
    combined_fail = int(text_summary.get("fail_cases") or 0) + int(visual_summary.get("fail_cases") or 0)
    dims = dict(text_summary.get("dimension_counts") or {})
    dims["visual"] = sum((visual_summary.get("severity_counts") or {}).values())

    release_blockers: list[str] = []
    if text_cases <= 0:
        release_blockers.append("NO_TEXT_CASES_EVALUATED")
    if vis_cases <= 0:
        release_blockers.append("NO_VISUAL_CASES_EVALUATED")
    elif text_cids and vis_cids:
        missing_vis = sorted(text_cids - vis_cids)
        extra_vis = sorted(vis_cids - text_cids)
        if missing_vis:
            release_blockers.append(f"MISSING_VISUAL_CASE_IDS:{','.join(missing_vis[:10])}")
        if extra_vis:
            release_blockers.append(f"EXTRA_UNMATCHED_VISUAL_CASE_IDS:{','.join(extra_vis[:10])}")
    elif text_cases > 0 and vis_cases < text_cases:
        release_blockers.append(f"INCOMPLETE_VISUAL_COVERAGE:{vis_cases}/{text_cases}")
    raw_text_rids = {str(x) for x in (text_summary.get("run_ids") or []) if x}
    raw_vis_rids = {str(x) for x in (visual_summary.get("run_ids") or []) if x}
    if raw_text_rids and raw_vis_rids and raw_text_rids != raw_vis_rids:
        release_blockers.append(
            f"VISUAL_RUN_ID_MISMATCH:text={sorted(raw_text_rids)[:3]} vs visual={sorted(raw_vis_rids)[:3]}"
        )
    def _norm_pairs(raw_pairs: Any) -> set[tuple[str, str]]:
        out_p: set[tuple[str, str]] = set()
        for item in raw_pairs or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                out_p.add((str(item[0]), str(item[1])))
            elif isinstance(item, str) and "::" in item:
                a, b = item.split("::", 1)
                out_p.add((a, b))
        return out_p

    text_pairs = _norm_pairs(text_summary.get("run_case_pairs"))
    vis_pairs = _norm_pairs(visual_summary.get("run_case_pairs"))
    if text_pairs and vis_pairs and text_pairs != vis_pairs:
        miss_p = sorted(f"({a},{b})" for a, b in (text_pairs - vis_pairs))
        extra_p = sorted(f"({a},{b})" for a, b in (vis_pairs - text_pairs))
        release_blockers.append(
            f"VISUAL_RUN_CASE_MISMATCH:missing={miss_p[:5]} extra={extra_p[:5]}"
        )
    if combined_p0 > 0:
        release_blockers.append(f"P0_DEFECTS_PRESENT:{combined_p0}")
    if combined_fail > 0:
        release_blockers.append(f"FAIL_CASES_PRESENT:{combined_fail}")
    if text_summary.get("recurrence_alerts"):
        release_blockers.append("RECURRENCE_ALERTS_ACTIVE")
    if text_summary.get("needs_arbitration") or visual_summary.get("needs_arbitration"):
        release_blockers.append("UNRESOLVED_DUAL_REVIEW_ARBITRATION")

    return {
        "combined_text_and_visual": True,
        "text_layer": {
            "unique_cases": text_cases,
            "p0_cases": int(text_summary.get("p0_cases") or 0),
            "fail_rate": text_summary.get("fail_rate", 0.0),
            "recurrence_rate": text_summary.get("recurrence_rate", 0.0),
            "dual_rubric_jaccard_mean": text_summary.get("dual_rubric_jaccard_mean"),
            "stop_signal": text_summary.get("stop_signal", False),
        },
        "visual_layer": {
            "unique_cases": vis_cases,
            "p0_cases": int(visual_summary.get("p0_cases") or 0),
            "fail_rate": visual_summary.get("fail_rate", 0.0),
            "dual_rubric_jaccard_mean": visual_summary.get("dual_rubric_jaccard_mean"),
        },
        "dimension_counts": dims,
        "total_p0_cases_across_layers": combined_p0,
        "total_fail_cases_across_layers": combined_fail,
        "release_blockers": release_blockers,
        "overall_release_ready": len(release_blockers) == 0,
    }


_XLSX_ERR_TOKENS = {"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!"}


def inspect_xlsx_artifact(xlsx_path: Path) -> dict[str, Any]:
    """Zero-dependency Excel audit: SHA256, sheets, live formulas, cached formula errors & print setup."""
    xlsx_path = xlsx_path.expanduser().resolve()
    sha256 = hashlib.sha256(xlsx_path.read_bytes()).hexdigest()
    sheets: list[dict[str, Any]] = []
    total_formulas = 0
    error_cells: list[dict[str, str]] = []

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        # Resolve exact sheet name -> worksheet XML path via workbook.xml + workbook.xml.rels (handles 10+ sheets!)
        rel_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root.iter():
                if rel.tag.endswith("}Relationship") or rel.tag == "Relationship":
                    rid = rel.attrib.get("Id", "")
                    tgt = rel.attrib.get("Target", "").lstrip("/")
                    if rid and tgt:
                        rel_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"

        ordered_sheets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in zf.namelist():
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for el in wb_root.iter():
                if el.tag.endswith("}sheet") or el.tag == "sheet":
                    sname = el.attrib.get("name", "")
                    rid = ""
                    for k, v in el.attrib.items():
                        if k.endswith("}id") or k == "r:id":
                            rid = v
                            break
                    sfile = rel_map.get(rid, "")
                    if sfile and sfile in zf.namelist():
                        ordered_sheets.append((sname, sfile))
                    else:
                        ordered_sheets.append((sname, ""))

        if not ordered_sheets or any(not sf for _, sf in ordered_sheets):
            # Fallback: natural numeric sort on xl/worksheets/sheetN.xml
            sheet_files = sorted(
                (n for n in zf.namelist() if re.match(r"^xl/worksheets/sheet\d+\.xml$", n)),
                key=lambda n: int(re.search(r"sheet(\d+)\.xml$", n).group(1)),
            )
            wb_names = [nm for nm, _ in ordered_sheets]
            ordered_sheets = [
                (wb_names[idx] if idx < len(wb_names) else Path(sf).stem, sf)
                for idx, sf in enumerate(sheet_files)
            ]

        for sname, sfile in ordered_sheets:
            root = ET.fromstring(zf.read(sfile))
            f_cnt = 0
            s_errs = 0
            page_setup: dict[str, str] = {}
            for el in root.iter():
                tag = el.tag.split("}")[-1]
                if tag == "c":
                    ref = el.attrib.get("r", "")
                    ctype = el.attrib.get("t", "")
                    has_f = False
                    val_txt = ""
                    for child in el:
                        ctag = child.tag.split("}")[-1]
                        if ctag == "f":
                            has_f = True
                        elif ctag == "v" and child.text is not None:
                            val_txt = child.text.strip()
                    if has_f:
                        f_cnt += 1
                    if ctype == "e" or val_txt in _XLSX_ERR_TOKENS:
                        s_errs += 1
                        error_cells.append({"sheet": sname, "cell": ref, "error": val_txt or "ERROR"})
                elif tag == "pageSetup":
                    for k in ("orientation", "fitToWidth", "fitToHeight", "paperSize"):
                        if k in el.attrib:
                            page_setup[k] = el.attrib[k]
            total_formulas += f_cnt
            sheets.append({"name": sname, "formula_count": f_cnt, "error_cells": s_errs, "page_setup": page_setup})

    return {
        "artifact_type": "xlsx",
        "path": str(xlsx_path),
        "sha256": sha256,
        "sheet_count": len(sheets),
        "total_formulas": total_formulas,
        "formula_error_count": len(error_cells),
        "formula_errors": error_cells[:20],
        "sheets": sheets,
        "passed_structural": len(error_cells) == 0,
    }


_BASEFONT_RE = re.compile(rb"/BaseFont\s*/([^\s/\[\]<>()]+)")
_CJK_FONT_HINT_RE = re.compile(
    r"(?:FangSong|XiaoBiaoSong|FZXBS|Heiti|Kaiti|Song|SimSun|SimHei|NotoSansCJK|NotoSerifCJK|"
    r"PingFang|Hiragino|SourceHan|STFang|STSong|STHeiti|STKaiti|CJK|GB2312|YaHei|Kai|Ming|BiaoSong)",
    re.IGNORECASE,
)


def inspect_pdf_fonts(pdf_path: Path, *, has_cjk_text: bool = False) -> dict[str, Any]:
    """Extract embedded `/BaseFont` names from PDF bytes and verify CJK font embedding when needed."""
    raw = pdf_path.read_bytes()
    found = sorted({m.decode("latin1", errors="ignore") for m in _BASEFONT_RE.findall(raw)})
    clean_names = sorted({name.split("+", 1)[-1] for name in found})
    cjk_fonts = [n for n in clean_names if _CJK_FONT_HINT_RE.search(n)]
    cjk_ok = (not has_cjk_text) or bool(cjk_fonts)
    return {
        "embedded_basefonts": found,
        "clean_font_families": clean_names,
        "cjk_font_families": cjk_fonts,
        "cjk_fonts_ok": cjk_ok,
    }


def _find_soffice_bin() -> str | None:
    env_bin = os.environ.get("SOFFICE_BIN", "").strip()
    cands = [
        env_bin,
        shutil.which("soffice") or "",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/opt/homebrew/bin/soffice",
        "/usr/local/bin/soffice",
    ]
    for c in cands:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return None


def _docx_has_cjk_text(docx_path: Path) -> bool:
    """Inspect OOXML document text directly to detect CJK content regardless of PDF text extraction availability."""
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return False
            raw = zf.read("word/document.xml").decode("utf-8", errors="ignore")
            return bool(re.search(r"[\u4e00-\u9fff]", raw))
    except Exception:
        return False


def _materialize_fontconfig(
    dest: Path,
    *,
    fontconfig_path: Path | None = None,
    extra_font_dirs: list[str] | None = None,
) -> Path | None:
    """Materialize a LibreOffice fontconfig XML covering user fonts (e.g. ~/Library/Fonts) + CJK aliases."""
    tpl_path = fontconfig_path if (fontconfig_path and fontconfig_path.is_file()) else (Path(__file__).resolve().parent / "lo_fonts.conf.template")
    if not tpl_path.is_file():
        return None
    raw = tpl_path.read_text(encoding="utf-8")
    # Automatically include user-installed OS font directories (crucial on macOS for ~/Library/Fonts!)
    cand_dirs: list[Path] = [
        Path.home() / "Library" / "Fonts",
        Path.home() / ".local" / "share" / "fonts",
        Path.home() / ".fonts",
    ]
    for d in extra_font_dirs or []:
        if d and str(d).strip():
            cand_dirs.append(Path(str(d)).expanduser())
    dir_tags: list[str] = []
    seen_dirs: set[str] = set()
    for d in cand_dirs:
        try:
            rd = str(d.resolve())
        except Exception:
            rd = str(d)
        if d.is_dir() and rd not in seen_dirs:
            seen_dirs.add(rd)
            dir_tags.append(f"  <dir>{xml_escape(rd)}</dir>")
    cache_dir = dest.parent / "fc_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    rendered = raw.replace("{{EXTRA_FONT_DIRS}}", "\n".join(dir_tags)).replace("{{CACHE_DIR}}", xml_escape(str(cache_dir)))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(rendered, encoding="utf-8")
    return dest


def _render_docx_fallback(
    docx_path: Path,
    pages_dir: Path,
    *,
    dpi: int = 150,
    fontconfig_path: Path | None = None,
    extra_font_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """Universal LibreOffice (with user-font FONTCONFIG_FILE) + macOS PDFKit / pdftoppm fallback renderer."""
    soffice = _find_soffice_bin()
    if not soffice:
        return {"fallback_renderer": True, "ok": False, "returncode": 127, "error": "LibreOffice soffice not found"}
    pages_dir.mkdir(parents=True, exist_ok=True)
    for stale in list(pages_dir.glob("page_*.png")) + list(pages_dir.glob("*.pdf")):
        stale.unlink(missing_ok=True)
    fc_used: str | None = None
    with tempfile.TemporaryDirectory(prefix="redpen_lo_prof_") as prof_dir:
        prof_path = Path(prof_dir)
        fc_path = _materialize_fontconfig(
            prof_path / "lo_fonts.conf",
            fontconfig_path=fontconfig_path,
            extra_font_dirs=extra_font_dirs,
        )
        env = dict(os.environ)
        if fc_path is not None:
            env["FONTCONFIG_FILE"] = str(fc_path)
            fc_used = str(fc_path.name)
        proc = subprocess.run(
            [
                soffice,
                f"-env:UserInstallation={prof_path.as_uri()}",
                "--headless",
                "--norestore",
                "--nolockcheck",
                "--convert-to",
                "pdf",
                "--outdir",
                str(pages_dir),
                str(docx_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
            env=env,
        )
    pdfs = sorted(pages_dir.glob("*.pdf"))
    if proc.returncode != 0 or not pdfs:
        return {
            "fallback_renderer": True,
            "ok": False,
            "returncode": proc.returncode if proc.returncode != 0 else 1,
            "stderr": (proc.stderr or proc.stdout).strip()[:300],
            "measured_pages": 0,
            "png_paths": [],
        }
    pdf_path = pdfs[0]
    swift_script = Path(__file__).resolve().parent / "render_pdf_pages.swift"
    pages_text_json = pages_dir / "pages_text.json"
    swift_bin = shutil.which("swift") if sys.platform == "darwin" else None
    pdftoppm_bin = shutil.which("pdftoppm")
    pdftotext_bin = shutil.which("pdftotext")
    sproc_rc = 0
    pages_meta: list[dict[str, Any]] = []
    text_extracted = False
    if swift_bin and swift_script.is_file():
        sproc = subprocess.run(
            [swift_bin, str(swift_script), str(pdf_path), str(pages_dir), str(dpi), str(pages_text_json)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
        )
        sproc_rc = sproc.returncode
        meta = json.loads(pages_text_json.read_text(encoding="utf-8")) if pages_text_json.is_file() else {}
        pages_meta = meta.get("pages") or []
        text_extracted = bool(pages_meta)
    elif pdftoppm_bin:
        sproc = subprocess.run(
            [pdftoppm_bin, "-png", "-r", str(dpi), str(pdf_path), str(pages_dir / "page")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
        )
        sproc_rc = sproc.returncode
        raw_pngs = sorted(
            pages_dir.glob("page-*.png"),
            key=lambda p: int(re.search(r"(\d+)$", p.stem).group(1)) if re.search(r"(\d+)$", p.stem) else 0,
        )
        page_texts: list[str] = []
        if pdftotext_bin:
            tp = subprocess.run([pdftotext_bin, str(pdf_path), "-"], capture_output=True, text=True, encoding="utf-8", timeout=30)
            if tp.returncode == 0 and tp.stdout:
                page_texts = tp.stdout.split("\x0c")
                text_extracted = True
        for idx, raw_p in enumerate(raw_pngs, 1):
            norm_p = pages_dir / f"page_{idx:04d}.png"
            raw_p.replace(norm_p)
            ptxt = page_texts[idx - 1].strip() if idx - 1 < len(page_texts) else ""
            nel = len([ln for ln in ptxt.splitlines() if ln.strip()]) if text_extracted else None
            pages_meta.append({"page": idx, "file": norm_p.name, "orientation": "unknown", "text": ptxt, "non_empty_lines": nel})
    _PNG_MAGIC_FB = b"\x89PNG\r\n\x1a\n"
    valid_pngs: list[str] = []
    for p in sorted(pages_dir.glob("page_*.png")):
        try:
            if p.is_file() and p.stat().st_size >= 64:
                with p.open("rb") as fh:
                    if fh.read(8) == _PNG_MAGIC_FB:
                        valid_pngs.append(str(p))
        except OSError:
            continue
    raw_png_count = len(list(pages_dir.glob("page_*.png")))
    pngs = valid_pngs
    all_text = "\n".join(str(p.get("text") or p.get("text_preview") or "") for p in pages_meta)
    has_cjk_text = _docx_has_cjk_text(docx_path) or bool(re.search(r"[\u4e00-\u9fff]", all_text))
    font_report = inspect_pdf_fonts(pdf_path, has_cjk_text=has_cjk_text)
    anomalies: list[str] = []
    if has_cjk_text and not font_report["cjk_fonts_ok"]:
        anomalies.append(
            "RENDERER_CJK_FONT_MISSING: DOCX/PDF contains CJK text but embedded zero CJK fonts; PNGs may render blank/tofu boxes. Verify FONTCONFIG_FILE and user fonts (e.g. ~/Library/Fonts)."
        )
    if text_extracted and len(pages_meta) >= 2:
        last_p = pages_meta[-1]
        if last_p.get("non_empty_lines") is not None and int(last_p["non_empty_lines"]) <= 1:
            anomalies.append(
                f"orphan_tail_hint: page {last_p['page']} has only {last_p['non_empty_lines']} non-empty line(s)"
            )
    fb_ok = bool(pngs) and sproc_rc == 0 and proc.returncode == 0 and len(pngs) == raw_png_count
    return {
        "ok": fb_ok,
        "fallback_renderer": True,
        "fontconfig_applied": fc_used is not None,
        "returncode": sproc_rc if fb_ok else (sproc_rc or proc.returncode or 1),
        "pdf_path": str(pdf_path),
        "dpi": dpi,
        "measured_pages": len(pngs),
        "orientations": [p.get("orientation", "portrait") for p in pages_meta],
        "png_paths": pngs,
        "pages_text_json": str(pages_text_json) if pages_text_json.is_file() else None,
        "font_report": font_report,
        "typography_anomalies": anomalies,
    }


_SIG_DATE_RE = re.compile(r"^\s*(20\d{2})年(\d{1,2})月(\d{1,2})日\s*$")
_PRINT_DATE_RE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日\s*印发")


def inspect_docx_date_consistency(docx_path: Path) -> list[str]:
    """Deterministic OOXML check: detect invalid Chinese calendar dates or banji print date earlier than preceding signature date."""
    anomalies: list[str] = []
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return anomalies
            root = ET.fromstring(zf.read("word/document.xml"))
    except Exception:
        return anomalies

    last_sig_date: date | None = None
    for p in root.iter(f"{w_ns}p"):
        txt = "".join(t.text or "" for t in p.iter(f"{w_ns}t")).strip()
        if not txt:
            continue
        m_sig = _SIG_DATE_RE.match(txt)
        if m_sig:
            try:
                last_sig_date = date(int(m_sig.group(1)), int(m_sig.group(2)), int(m_sig.group(3)))
            except ValueError:
                anomalies.append(f"invalid_signature_date: '{txt}'")
        for m_pr in _PRINT_DATE_RE.finditer(txt):
            try:
                pr_d = date(int(m_pr.group(1)), int(m_pr.group(2)), int(m_pr.group(3)))
                if last_sig_date is not None and pr_d < last_sig_date:
                    anomalies.append(
                        f"banji_date_inversion: print date ({pr_d.isoformat()}) precedes signature date ({last_sig_date.isoformat()})"
                    )
            except ValueError:
                anomalies.append(f"invalid_print_date: '{m_pr.group(0)}'")
    return anomalies


def inspect_docx_artifact(
    docx_path: Path,
    *,
    target_repo: Path,
    out_dir: Path,
    render_pages: bool = True,
    structural_audit_cmd: str = "",
    render_cmd: str = "",
    fontconfig_path: Path | None = None,
    extra_font_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """Zero-dependency DOCX audit: SHA256, embedded media, date consistency, profile structural/render hooks & PNG render."""
    docx_path = docx_path.expanduser().resolve()
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    sha256 = hashlib.sha256(docx_path.read_bytes()).hexdigest()

    media_dir = out_dir / "embedded_media"
    embedded_media: list[dict[str, Any]] = []
    with zipfile.ZipFile(docx_path, "r") as zf:
        for name in sorted(zf.namelist()):
            if name.startswith("word/media/") and not name.endswith("/"):
                media_dir.mkdir(parents=True, exist_ok=True)
                data = zf.read(name)
                dest = media_dir / Path(name).name
                dest.write_bytes(data)
                embedded_media.append({"name": Path(name).name, "bytes": len(data), "extracted_path": str(dest)})

    structural_audit: dict[str, Any] | None = None
    if structural_audit_cmd.strip():
        cmd = [
            part.replace("{input}", str(docx_path)).replace("{out_dir}", str(out_dir))
            for part in shlex.split(structural_audit_cmd)
        ]
        proc = subprocess.run(cmd, cwd=str(target_repo), capture_output=True, text=True, encoding="utf-8", timeout=60)
        raw = proc.stdout.strip()
        try:
            parsed_sa = json.loads(raw) if raw else {}
            if not isinstance(parsed_sa, dict):
                parsed_sa = {"output": parsed_sa}
        except json.JSONDecodeError:
            parsed_sa = {"output": (raw or proc.stderr).strip()[:400]}
        parsed_sa["returncode"] = proc.returncode
        if proc.returncode != 0:
            parsed_sa["ok"] = False
            if proc.stderr.strip():
                parsed_sa["stderr"] = proc.stderr.strip()[:300]
        structural_audit = parsed_sa

    render_result: dict[str, Any] | None = None
    if render_pages:
        pages_dir = out_dir / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)
        if render_cmd.strip():
            # Remove stale render_manifest.json and stale top-level PNGs, and snapshot ANY nested pre-existing PNGs + filesystem-clock sentinel!
            manifest_p = pages_dir / "render_manifest.json"
            manifest_p.unlink(missing_ok=True)
            for stale_png in pages_dir.glob("*.png"):
                stale_png.unlink(missing_ok=True)
            pre_existing_pngs: dict[str, tuple[int, int]] = {}
            for existing_p in pages_dir.rglob("*.png"):
                try:
                    st_e = existing_p.stat()
                    pre_existing_pngs[str(existing_p.resolve())] = (st_e.st_mtime_ns, st_e.st_size)
                except OSError:
                    continue
            render_start_ns = time.time_ns()
            sentinel_p = pages_dir / ".redpen_render_sentinel"
            sentinel_mtime_ns = render_start_ns
            try:
                sentinel_p.write_bytes(b"")
                sentinel_mtime_ns = sentinel_p.stat().st_mtime_ns
            except OSError:
                pass
            finally:
                sentinel_p.unlink(missing_ok=True)
            fresh_floor_ns = min(render_start_ns, sentinel_mtime_ns) - 50_000_000
            rcmd = [
                part.replace("{input}", str(docx_path)).replace("{out_dir}", str(pages_dir))
                for part in shlex.split(render_cmd)
            ]
            proc = subprocess.run(rcmd, cwd=str(target_repo), capture_output=True, text=True, encoding="utf-8", timeout=120)

            _PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

            def _is_valid_rendered_png(path_obj: Path) -> bool:
                try:
                    if not path_obj.is_file():
                        return False
                    st = path_obj.stat()
                    if st.st_size < 64:
                        return False
                    with path_obj.open("rb") as fh:
                        if fh.read(8) != _PNG_MAGIC:
                            return False
                    res_str = str(path_obj.resolve())
                    prev_sig = pre_existing_pngs.get(res_str)
                    if prev_sig is not None and prev_sig == (st.st_mtime_ns, st.st_size):
                        return False
                    return st.st_mtime_ns >= fresh_floor_ns
                except OSError:
                    return False

            def _finalize_render_dict(parsed_rr: Any) -> dict[str, Any]:
                if not isinstance(parsed_rr, dict):
                    parsed_rr = {"ok": False, "output": parsed_rr}
                parsed_rr["returncode"] = proc.returncode
                disk_pngs = sorted(str(p) for p in pages_dir.glob("*.png") if _is_valid_rendered_png(p))
                if "measured_pages" not in parsed_rr:
                    parsed_rr["measured_pages"] = len(disk_pngs)
                if parsed_rr.get("png_paths") is None:
                    parsed_rr["png_paths"] = disk_pngs
                mp_raw = parsed_rr.get("measured_pages")
                mp_valid = isinstance(mp_raw, int) and not isinstance(mp_raw, bool) and mp_raw > 0
                pp_raw = parsed_rr.get("png_paths")
                pp_list_ok = (
                    isinstance(pp_raw, list)
                    and len(pp_raw) > 0
                    and mp_valid
                    and len(pp_raw) == mp_raw
                    and len({str(Path(x).resolve()) for x in pp_raw if isinstance(x, str)}) == mp_raw
                    and all(isinstance(x, str) and _is_valid_rendered_png(Path(x)) for x in pp_raw)
                )
                if not mp_valid or not pp_list_ok or parsed_rr.get("passed") is False:
                    parsed_rr["ok"] = False
                    if not pp_list_ok and not parsed_rr.get("error"):
                        parsed_rr["error"] = "invalid_or_missing_rendered_pngs"
                return parsed_rr

            if proc.returncode != 0:
                render_result = {
                    "ok": False,
                    "returncode": proc.returncode,
                    "stderr": (proc.stderr or proc.stdout).strip()[:400],
                    "measured_pages": 0,
                    "png_paths": [],
                }
            elif manifest_p.is_file():
                render_result = _finalize_render_dict(json.loads(manifest_p.read_text(encoding="utf-8")))
            else:
                raw = proc.stdout.strip()
                if not raw:
                    pngs = sorted(str(p) for p in pages_dir.glob("*.png") if _is_valid_rendered_png(p))
                    render_result = {
                        "ok": bool(pngs),
                        "returncode": proc.returncode,
                        "png_paths": pngs,
                        "measured_pages": len(pngs),
                    }
                else:
                    try:
                        render_result = _finalize_render_dict(json.loads(raw))
                    except json.JSONDecodeError:
                        pngs = sorted(str(p) for p in pages_dir.glob("*.png") if _is_valid_rendered_png(p))
                        render_result = {
                            "ok": bool(pngs),
                            "returncode": proc.returncode,
                            "png_paths": pngs,
                            "measured_pages": len(pngs),
                        }
        else:
            render_result = _render_docx_fallback(
                docx_path,
                pages_dir,
                dpi=150,
                fontconfig_path=fontconfig_path,
                extra_font_dirs=extra_font_dirs,
            )

    date_anomalies = inspect_docx_date_consistency(docx_path)
    return {
        "artifact_type": "docx",
        "path": str(docx_path),
        "docx_sha256": sha256,
        "embedded_media_count": len(embedded_media),
        "embedded_media": embedded_media,
        "date_anomalies": date_anomalies,
        "structural_audit": structural_audit,
        "render": render_result,
    }
