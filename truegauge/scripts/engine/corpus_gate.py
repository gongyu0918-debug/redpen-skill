"""Deterministic zero-judge benchmark engine: authoritative corpus FP gate + error-injection script recall."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

from .calibrator import strip_web_chrome

_PUBLIC_GENRE_TOKENS = ("公示", "通告", "公告", "答复", "公开", "public", "advisory", "announcement")


def _run_linter(linter_script: Path, target_file: Path, *, extra_args: list[str] | None = None) -> list[dict[str, Any]]:
    cmd = [sys.executable, "-B", "-X", "utf8", str(linter_script), "--json"]
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(str(target_file))
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"Linter crashed (rc={proc.returncode}) on {target_file}: {proc.stderr.strip() or proc.stdout.strip()}")
    raw = proc.stdout.strip()
    if not raw:
        return []
    data = json.loads(raw)
    return data if isinstance(data, list) else data.get("findings", [])


def run_corpus_gate(
    *,
    linter_script: Path,
    corpus_dir: Path,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Run deterministic linter across authoritative real-doc corpus and verify zero H+M regression."""
    corpus_dir = corpus_dir.expanduser().resolve()
    manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    ceiling = int(manifest.get("baseline_hm_ceiling", 0))
    sev_counts: Counter[str] = Counter()
    regressions: list[dict[str, Any]] = []

    for entry in manifest.get("docs") or []:
        p = corpus_dir / entry["rel_path"]
        findings = _run_linter(linter_script, p, extra_args=extra_args)
        hm = [f for f in findings if f.get("severity") in ("high", "medium")]
        for f in findings:
            sev_counts[str(f.get("severity", "unknown"))] += 1
        base_hm = int(entry.get("baseline_hm", 0))
        if len(hm) > base_hm:
            regressions.append(
                {
                    "id": entry["id"],
                    "baseline_hm": base_hm,
                    "actual_hm": len(hm),
                    "findings": [f"{x.get('severity')}:{x.get('label')}:{str(x.get('match',''))[:40]}" for x in hm[:6]],
                }
            )

    hm_total = sev_counts["high"] + sev_counts["medium"]
    passed = hm_total <= ceiling and len(regressions) == 0
    return {
        "linter": str(linter_script),
        "corpus_dir": str(corpus_dir),
        "total_docs": int(manifest.get("total_docs", len(manifest.get("docs") or []))),
        "total_chars": int(manifest.get("total_chars", 0)),
        "hm_ceiling": ceiling,
        "hm_total": hm_total,
        "severity_counts": dict(sev_counts),
        "regressions": regressions,
        "passed": passed,
    }


def run_script_audit_bench(
    *,
    linter_script: Path,
    dataset_path: Path,
    extra_args: list[str] | None = None,
    min_doc_recall: float = 0.60,
    max_clean_fpr: float = 0.0,
) -> dict[str, Any]:
    """Zero-judge deterministic benchmark: score script defect recall & clean-control FPR on an error-injection suite."""
    data = json.loads(dataset_path.expanduser().resolve().read_text(encoding="utf-8"))
    docs = data.get("docs") or data.get("cases") or []
    tp = fn = fp = tn = 0
    missed: list[str] = []
    fp_cases: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="truegauge_audit_bench_") as td:
        tdir = Path(td)
        for doc in docs:
            cid = str(doc["id"])
            txt = str(doc.get("text") or doc.get("draft") or "")
            genre = str(doc.get("genre") or "")
            errs = doc.get("errors") or doc.get("injected_errors") or doc.get("ground_truth_errors") or []
            is_clean = bool(doc.get("is_clean_control", doc.get("is_clean", len(errs) == 0)))
            if is_clean:
                txt = strip_web_chrome(txt)
            doc_args = list(extra_args or [])
            if any(tok in genre.lower() or tok in cid.lower() for tok in _PUBLIC_GENRE_TOKENS) and "--public" not in doc_args:
                doc_args.append("--public")
            fp_txt = tdir / f"{cid}.txt"
            fp_txt.write_text(txt, encoding="utf-8")
            findings = _run_linter(linter_script, fp_txt, extra_args=doc_args)
            hm = [f for f in findings if f.get("severity") in ("high", "medium")]
            flagged = len(hm) > 0
            if not is_clean and flagged:
                tp += 1
            elif not is_clean and not flagged:
                fn += 1
                missed.append(cid)
            elif is_clean and flagged:
                fp += 1
                fp_cases.append({"id": cid, "labels": [x.get("label") for x in hm]})
            else:
                tn += 1

    doc_recall = round(tp / (tp + fn), 4) if (tp + fn) else 1.0
    clean_fpr = round(fp / (fp + tn), 4) if (fp + tn) else 0.0
    return {
        "linter": str(linter_script),
        "dataset": str(dataset_path),
        "defect_docs": tp + fn,
        "clean_controls": fp + tn,
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "doc_recall": doc_recall,
        "clean_control_fpr": clean_fpr,
        "missed_defect_docs": missed,
        "false_positive_clean_docs": fp_cases,
        "passed": doc_recall >= min_doc_recall and clean_fpr <= max_clean_fpr,
    }
