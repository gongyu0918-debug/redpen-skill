"""Deterministic zero-judge benchmark engine: authoritative corpus FP gate + error-injection script recall."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

from calibrator import strip_web_chrome

DEFAULT_PUBLIC_GENRE_TOKENS = ("公示", "通告", "公告", "答复", "公开", "public", "gongshi", "disclosure")


def _linter_supports_flag(linter_script: Path, flag: str) -> bool:
    """Safely check once via --help whether the target linter accepts the exact flag token (e.g. --public, not --public-mode)."""
    if not flag or not flag.strip():
        return False
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(linter_script), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        help_txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return bool(re.search(rf"(?<![\w-]){re.escape(flag.strip())}(?![\w-])", help_txt))
    except Exception:
        return False


_BLOCKING_SEVERITIES = {"critical", "fatal", "error", "p0", "p1", "high", "medium"}
_NON_BLOCKING_SEVERITIES = {"low", "info", "warn", "warning", "note", "p2", "p3"}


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
        raise RuntimeError(
            f"Linter returned empty stdout (rc={proc.returncode}) on {target_file}; expected valid JSON findings array."
        )
    data = json.loads(raw)
    if isinstance(data, list):
        findings = data
    elif isinstance(data, dict) and isinstance(data.get("findings"), list):
        findings = data["findings"]
    else:
        raise RuntimeError(f"Linter returned invalid JSON structure (expected list or dict with 'findings' list): {raw[:200]}")
    for idx, f in enumerate(findings):
        if not isinstance(f, dict) or not isinstance(f.get("severity"), str) or not f["severity"].strip():
            raise RuntimeError(f"Linter returned malformed finding[{idx}] missing string 'severity': {f!r}")
        sev_norm = f["severity"].strip().lower()
        if sev_norm not in _BLOCKING_SEVERITIES and sev_norm not in _NON_BLOCKING_SEVERITIES:
            raise RuntimeError(
                f"Linter returned unrecognized severity {f['severity']!r} in finding[{idx}] on {target_file}"
            )
    if proc.returncode == 1 and not findings:
        raise RuntimeError(
            f"Linter exited with rc=1 but reported zero findings on {target_file}: {proc.stderr.strip()}"
        )
    return findings


def run_corpus_gate(
    *,
    linter_script: Path,
    corpus_dir: Path,
    extra_args: list[str] | None = None,
    auto_public_flag: bool = True,
    public_flag: str = "--public",
    public_genre_tokens: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Run deterministic linter across authoritative real-doc corpus and verify zero H+M regression."""
    corpus_dir = corpus_dir.expanduser().resolve()
    manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    ceiling = int(manifest.get("baseline_hm_ceiling", 0))
    sev_counts: Counter[str] = Counter()
    regressions: list[dict[str, Any]] = []
    pub_tokens = tuple(public_genre_tokens) if public_genre_tokens else DEFAULT_PUBLIC_GENRE_TOKENS
    can_auto_public = bool(auto_public_flag and public_flag and _linter_supports_flag(linter_script, public_flag))

    docs_list = manifest.get("docs") or []
    declared_total = manifest.get("total_docs")
    if not docs_list:
        raise ValueError(f"Corpus manifest contains zero docs: {corpus_dir / 'manifest.json'}")
    if declared_total is not None and int(declared_total) != len(docs_list):
        raise ValueError(
            f"Corpus manifest total_docs ({declared_total}) does not match docs array length ({len(docs_list)})"
        )

    for entry in docs_list:
        p = corpus_dir / entry["rel_path"]
        doc_args = list(extra_args or [])
        genre_low = str(entry.get("genre") or "").lower()
        eid_low = str(entry.get("id") or "").lower()
        if (
            can_auto_public
            and public_flag not in doc_args
            and (
                bool(entry.get("is_public"))
                or any(tok.lower() in genre_low or tok.lower() in eid_low for tok in pub_tokens)
            )
        ):
            doc_args.append(public_flag)
        findings = _run_linter(linter_script, p, extra_args=doc_args)
        hm = [f for f in findings if str(f.get("severity") or "").strip().lower() in _BLOCKING_SEVERITIES]
        for f in findings:
            sev_k = str(f.get("severity") or "unknown").strip().lower()
            sev_counts[sev_k] += 1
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

    hm_total = sum(sev_counts[s] for s in _BLOCKING_SEVERITIES)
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
    auto_public_flag: bool = True,
    public_flag: str = "--public",
    public_genre_tokens: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Zero-judge deterministic benchmark: score script defect recall & clean-control FPR on an error-injection suite."""
    data = json.loads(dataset_path.expanduser().resolve().read_text(encoding="utf-8"))
    docs = data.get("docs") or data.get("cases") or []
    tp = fn = fp = tn = 0
    missed: list[str] = []
    fp_cases: list[dict[str, Any]] = []
    pub_tokens = tuple(public_genre_tokens) if public_genre_tokens else DEFAULT_PUBLIC_GENRE_TOKENS
    can_auto_public = bool(auto_public_flag and public_flag and _linter_supports_flag(linter_script, public_flag))

    with tempfile.TemporaryDirectory(prefix="redpen_audit_bench_") as td:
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
            genre_low = genre.lower()
            cid_low = cid.lower()
            if (
                can_auto_public
                and public_flag not in doc_args
                and (
                    bool(doc.get("is_public"))
                    or any(tok.lower() in genre_low or tok.lower() in cid_low for tok in pub_tokens)
                )
            ):
                doc_args.append(public_flag)
            fp_txt = tdir / f"{cid}.txt"
            fp_txt.write_text(txt, encoding="utf-8")
            findings = _run_linter(linter_script, fp_txt, extra_args=doc_args)
            hm = [f for f in findings if str(f.get("severity") or "").strip().lower() in _BLOCKING_SEVERITIES]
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

    pos_n = tp + fn
    neg_n = fp + tn
    doc_recall = round(tp / pos_n, 4) if pos_n else None
    clean_fpr = round(fp / neg_n, 4) if neg_n else None
    return {
        "linter": str(linter_script),
        "dataset": str(dataset_path),
        "defect_docs": pos_n,
        "clean_controls": neg_n,
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "doc_recall": doc_recall,
        "clean_control_fpr": clean_fpr,
        "missed_defect_docs": missed,
        "false_positive_clean_docs": fp_cases,
        "passed": (pos_n >= 1) and (doc_recall is not None and doc_recall >= min_doc_recall) and (clean_fpr is None or clean_fpr <= max_clean_fpr),
    }
