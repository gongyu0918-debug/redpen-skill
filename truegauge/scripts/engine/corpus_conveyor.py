"""Outer-loop 4-pool real-document conveyor belt with 3-tier authority quality weighting and cleanliness screening.

Pool lifecycle (strictly one-way, anti-contamination):
    sealed (release-only) -> eval (skill evaluation) -> calibrate (caliper tuning) -> retired (baseline FP floor)

Quality tiers & default weights (domain-agnostic; configure per domain):
    high   (1.00): flagship / top-authority real documents
    medium (0.60): solid standard-authority documents
    low    (0.25): lower-tier baseline documents (checks tier discrimination, not hard zero-defect floor)
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
from typing import Any

from .calibrator import strip_web_chrome
from .common import sha256_text, utc_now_iso, write_json

POOL_ORDER = ("sealed", "eval", "calibrate", "retired")
POOL_INDEX = {name: i for i, name in enumerate(POOL_ORDER)}

QUALITY_TIER_WEIGHTS: dict[str, float] = {
    "high": 1.0,
    "medium": 0.6,
    "low": 0.25,
}

HIGH_ISSUER_LEVELS = {"tier1", "flagship", "high"}
MEDIUM_ISSUER_LEVELS = {"tier2", "standard", "medium"}
LOW_ISSUER_LEVELS = {"tier3", "baseline", "low"}

GENRE_TO_PURPOSE: dict[str, str] = {
    "policy": "normative_rule",
    "standard": "normative_rule",
    "guideline": "normative_rule",
    "notice": "action_deployment",
    "directive": "action_deployment",
    "memo": "action_deployment",
    "proposal": "upward_report",
    "report": "upward_report",
    "audit_report": "upward_report",
    "postmortem": "upward_report",
    "reply": "reply_coordination",
    "letter": "reply_coordination",
    "advisory": "public_notice_explain",
    "announcement": "public_notice_explain",
    "documentation": "public_notice_explain",
    "errata": "errata_correction",
    "correction": "errata_correction",
    "retraction": "errata_correction",
    "journal_paper": "academic_research",
    "thesis": "academic_research",
    "literature_review": "academic_research",
}

_AD_SPAM_RE = re.compile(
    r"(?:subscribe to our newsletter|click here to buy|limited time offer|scan the qr code|sponsored content|"
    r"扫码关注|长按识别二维码|立即购买|限时优惠|免费领取|广告合作)",
    re.I,
)
_ATTACHMENT_STUB_RE = re.compile(
    r"(?:see attached file|download full text|详见附件|请下载附件|全文见附件)",
    re.I,
)
_OCR_GARBLE_RE = re.compile(r"[\ufffd\u25a0\u25a1]{2,}|(?:[\u4e00-\u9fff]\s+){12,}")
_WATERMARK_INLINE_RE = re.compile(r"(?:Page\s+\d+\s+of\s+\d+|第\s*\d+\s*页\s*共\s*\d+\s*页)")
_DANGLING_TRUNC_RE = re.compile(r"(?:[,;:(“《，；、]|(?:\b(?:and|or|the|of|to|for|with|in|on)\s*))$", re.I)


def clean_document_text(raw_text: str, *, extra_drop_patterns: list[str] | None = None) -> str:
    """Generic web-chrome and whitespace normalization. Supply domain-specific patterns via config, not core engine."""
    txt = strip_web_chrome(raw_text, extra_drop_patterns=extra_drop_patterns)
    cleaned_lines = [re.sub(r"[ \t\u3000]+", " ", ln).strip() for ln in txt.splitlines()]
    return "\n".join(ln for ln in cleaned_lines if ln).strip()


def screen_document_cleanliness(
    *,
    title: str,
    text: str,
    genre: str = "",
    source_kind: str = "real_clean",
    issuer_name: str = "",
    require_issuer: bool = False,
) -> dict[str, Any]:
    """Generic cleanliness filter: rejects missing titles, truncated stubs, ad spam, OCR garble & page-footer residue."""
    reasons: list[str] = []
    t = (title or "").strip()
    body = (text or "").strip()
    chars = len(body)

    if len(t) < 4:
        reasons.append("MISSING_TITLE: title is missing or too short")
    if require_issuer and not (issuer_name or "").strip():
        reasons.append("MISSING_ISSUER: issuer metadata is required")

    min_chars = 80 if (genre.lower() in ("errata", "correction") or source_kind == "official_errata") else 150
    if chars < min_chars:
        reasons.append(f"TOO_SHORT_OR_TRUNCATED: cleaned body has only {chars} chars (minimum {min_chars})")
    if chars < 350 and _ATTACHMENT_STUB_RE.search(body):
        reasons.append("ATTACHMENT_SHELL_ONLY: body only points to an external attachment")
    has_punct = any(p in body for p in (".", ";", "!", "?", "。", "；", "！", "？"))
    if body and not has_punct and chars > 100:
        reasons.append("NO_SENTENCE_STRUCTURE: no sentence punctuation detected; likely a table fragment or index")
    if body and _DANGLING_TRUNC_RE.search(body):
        reasons.append(f"TRUNCATED_MID_SENTENCE: body ends mid-clause ('{body[-16:]}')")

    ad_hits = _AD_SPAM_RE.findall(body)
    if ad_hits:
        reasons.append(f"AD_OR_SPAM_CONTAMINATED: matched promo markers ({','.join(sorted(set(ad_hits))[:3])})")

    if _OCR_GARBLE_RE.search(body):
        reasons.append("OCR_GARBLED_OR_LOW_RES_PDF: replacement characters or broken spaced-out OCR glyphs detected")

    prose_chars = len(re.findall(r"[A-Za-z\u4e00-\u9fff]", body))
    prose_ratio = prose_chars / max(1, chars)
    if chars >= 100 and prose_ratio < 0.45:
        reasons.append(f"LOW_PROSE_RATIO: prose ratio is {prose_ratio:.1%} (<45%); likely raw numeric dump or corrupted encoding")

    wm_hits = len(_WATERMARK_INLINE_RE.findall(body))
    if wm_hits >= 3:
        reasons.append(f"PDF_PAGE_FOOTER_POLLUTED: found {wm_hits} inline PDF page-number fragments")

    return {
        "passed": len(reasons) == 0,
        "reasons": reasons,
        "chars": chars,
        "prose_ratio": round(prose_ratio, 4) if chars else 0.0,
    }


def classify_length_bucket(chars: int) -> str:
    if chars < 800:
        return "short"
    if chars <= 2200:
        return "medium"
    if chars <= 5000:
        return "long"
    return "extra_long"


def classify_fine_length_bucket(chars: int) -> str:
    """5-tier fine length bucket for detecting ultra-short / extra-long scoring distortion."""
    if chars < 500:
        return "ultra_short"
    if chars < 1000:
        return "short"
    if chars < 2500:
        return "medium"
    if chars < 5000:
        return "long"
    return "extra_long"


def infer_genre(title: str, text: str = "", hint: str = "") -> str:
    if hint:
        return hint
    low = f"{title} {text[:360]}".lower()
    if any(k in low for k in ("errata", "corrigendum", "correction notice", "retraction")):
        return "errata"
    if "postmortem" in low or "incident report" in low:
        return "postmortem"
    if "proposal" in low or "rfc" in low:
        return "proposal"
    if "policy" in low or "guideline" in low:
        return "policy"
    if "advisory" in low or "announcement" in low:
        return "advisory"
    if "report" in low:
        return "report"
    if "memo" in low or "notice" in low:
        return "memo"
    return "document"


def infer_purpose(genre: str, source_kind: str = "real_clean") -> str:
    if source_kind == "official_errata" or genre.lower() in ("errata", "correction"):
        return "errata_correction"
    return GENRE_TO_PURPOSE.get(genre.lower(), "general_prose")


def classify_quality_tier(
    *,
    issuer_level: str = "",
    issuer_name: str = "",
    title: str = "",
    text: str = "",
    explicit_tier: str = "",
) -> tuple[str, float, str]:
    """Classify into (quality_tier, weight, normalized_issuer_level) from explicit tier or issuer_level metadata."""
    lvl = (issuer_level or "").strip().lower()
    if explicit_tier in QUALITY_TIER_WEIGHTS:
        norm_lvl = lvl or ("tier1" if explicit_tier == "high" else ("tier2" if explicit_tier == "medium" else "tier3"))
        return explicit_tier, QUALITY_TIER_WEIGHTS[explicit_tier], norm_lvl
    if lvl in HIGH_ISSUER_LEVELS:
        return "high", QUALITY_TIER_WEIGHTS["high"], lvl
    if lvl in MEDIUM_ISSUER_LEVELS:
        return "medium", QUALITY_TIER_WEIGHTS["medium"], lvl
    if lvl in LOW_ISSUER_LEVELS:
        return "low", QUALITY_TIER_WEIGHTS["low"], lvl
    return "medium", QUALITY_TIER_WEIGHTS["medium"], lvl or "standard"


def conveyor_paths(state_dir: Path) -> tuple[Path, Path]:
    cdir = state_dir / "conveyor"
    return cdir / "index.json", cdir / "docs"


def load_conveyor_index(state_dir: Path) -> dict[str, Any]:
    idx_p, _ = conveyor_paths(state_dir)
    if not idx_p.is_file():
        return {"schema_version": "1.0", "updated_at": utc_now_iso(), "docs": {}}
    return json.loads(idx_p.read_text(encoding="utf-8"))


def save_conveyor_index(state_dir: Path, idx: dict[str, Any]) -> None:
    idx_p, _ = conveyor_paths(state_dir)
    idx["updated_at"] = utc_now_iso()
    write_json(idx_p, idx)


def ingest_document(
    state_dir: Path,
    *,
    doc_id: str,
    title: str,
    raw_text: str,
    pool: str = "sealed",
    genre: str = "",
    purpose: str = "",
    issuer_level: str = "",
    issuer_name: str = "",
    quality_tier: str = "",
    published_date: str = "",
    source_url: str = "",
    source_kind: str = "real_clean",
    strip_chrome: bool = True,
    strict_screen: bool = True,
    errata_spec: dict[str, Any] | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Ingest a real document into the 4-pool conveyor with cleanliness screening, SHA256 dedup & 3-tier weighting."""
    if pool not in POOL_INDEX:
        raise ValueError(f"Invalid pool '{pool}'; expected one of {POOL_ORDER}")
    cleaned = clean_document_text(raw_text) if strip_chrome else raw_text.strip()
    resolved_genre = infer_genre(title, cleaned, hint=genre)
    screen = screen_document_cleanliness(
        title=title,
        text=cleaned,
        genre=resolved_genre,
        source_kind=source_kind,
        issuer_name=issuer_name,
    )
    if strict_screen and not screen["passed"]:
        return {"status": "REJECTED_DIRTY", "doc_id": doc_id, "reasons": screen["reasons"], "screen": screen}

    idx = load_conveyor_index(state_dir)
    docs = idx.setdefault("docs", {})
    digest = sha256_text(cleaned)
    for existing_id, existing in docs.items():
        if existing.get("content_sha256") == digest and existing_id != doc_id:
            return {"status": "DUPLICATE_SKIPPED", "doc_id": doc_id, "duplicate_of": existing_id}

    resolved_purpose = purpose or infer_purpose(resolved_genre, source_kind=source_kind)
    tier, weight, norm_lvl = classify_quality_tier(
        issuer_level=issuer_level,
        issuer_name=issuer_name,
        title=title,
        text=cleaned,
        explicit_tier=quality_tier,
    )
    chars = len(cleaned)
    len_bucket = classify_length_bucket(chars)

    _, docs_dir = conveyor_paths(state_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)
    doc_file = docs_dir / f"{doc_id}.txt"
    doc_file.write_text(cleaned + "\n", encoding="utf-8")

    rec = {
        "doc_id": doc_id,
        "title": title.strip(),
        "pool": pool,
        "pool_history": [{"pool": pool, "at": utc_now_iso()}],
        "quality_tier": tier,
        "quality_weight": weight,
        "issuer_level": norm_lvl,
        "issuer_name": issuer_name.strip(),
        "genre": resolved_genre,
        "purpose": resolved_purpose,
        "length_bucket": len_bucket,
        "chars": chars,
        "published_date": published_date.strip(),
        "source_url": source_url.strip(),
        "source_kind": source_kind,
        "content_sha256": digest,
        "text_file": str(doc_file),
        "errata_spec": errata_spec,
        "notes": notes.strip(),
        "ingested_at": utc_now_iso(),
    }
    docs[doc_id] = rec
    save_conveyor_index(state_dir, idx)
    return {"status": "INGESTED", "doc_id": doc_id, "record": rec}


def promote_pool(
    state_dir: Path,
    doc_ids: list[str],
    *,
    target_pool: str,
    note: str = "",
) -> dict[str, Any]:
    """Strictly one-way conveyor transition: sealed -> eval -> calibrate -> retired."""
    if target_pool not in POOL_INDEX:
        raise ValueError(f"Invalid target_pool '{target_pool}'; expected one of {POOL_ORDER}")
    idx = load_conveyor_index(state_dir)
    docs = idx.get("docs") or {}
    moved: list[str] = []
    for did in doc_ids:
        if did not in docs:
            raise KeyError(f"Unknown doc_id in conveyor: {did}")
        cur = docs[did]["pool"]
        if POOL_INDEX[target_pool] <= POOL_INDEX[cur]:
            raise ValueError(
                f"Anti-contamination violation for {did}: cannot move backwards or stay ({cur} -> {target_pool}). "
                "Conveyor is strictly one-way: sealed -> eval -> calibrate -> retired."
            )
        docs[did]["pool"] = target_pool
        docs[did].setdefault("pool_history", []).append({"pool": target_pool, "at": utc_now_iso(), "note": note})
        moved.append(did)
    save_conveyor_index(state_dir, idx)
    return {"moved_count": len(moved), "target_pool": target_pool, "doc_ids": moved}


def summarize_conveyor(state_dir: Path) -> dict[str, Any]:
    idx = load_conveyor_index(state_dir)
    docs = list((idx.get("docs") or {}).values())
    by_pool = Counter(d["pool"] for d in docs)
    by_tier = Counter(d["quality_tier"] for d in docs)
    by_purpose = Counter(d["purpose"] for d in docs)
    by_genre = Counter(d["genre"] for d in docs)
    by_len = Counter(d["length_bucket"] for d in docs)
    by_kind = Counter(d.get("source_kind", "real_clean") for d in docs)
    pool_x_tier: dict[str, dict[str, int]] = {}
    for p in POOL_ORDER:
        pool_x_tier[p] = dict(Counter(d["quality_tier"] for d in docs if d["pool"] == p))
    return {
        "total_docs": len(docs),
        "tier_weights": QUALITY_TIER_WEIGHTS,
        "by_pool": {p: by_pool.get(p, 0) for p in POOL_ORDER},
        "by_quality_tier": {t: by_tier.get(t, 0) for t in ("high", "medium", "low")},
        "pool_x_tier": pool_x_tier,
        "by_purpose": dict(by_purpose.most_common()),
        "by_genre": dict(by_genre.most_common()),
        "by_length_bucket": {b: by_len.get(b, 0) for b in ("short", "medium", "long", "extra_long")},
        "by_source_kind": dict(by_kind),
    }


def _assign_stratified_cal_splits(docs: dict[str, dict[str, Any]], *, val_ratio: float = 0.5) -> bool:
    """Assign permanent, disjoint dev/val splits stratified by (source_kind, quality_tier, genre) so dev and val NEVER overlap."""
    changed = False
    strata: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for d in sorted(docs.values(), key=lambda x: x["doc_id"]):
        if d.get("pool") not in ("calibrate", "retired"):
            continue
        key = (str(d.get("source_kind", "real_clean")), str(d.get("quality_tier", "medium")), str(d.get("genre", "document")))
        strata.setdefault(key, []).append(d)

    for _, group in sorted(strata.items()):
        # Preserve already-assigned splits; assign unassigned ones alternating val/dev to stay balanced & disjoint
        val_cnt = sum(1 for d in group if d.get("cal_split") == "val")
        dev_cnt = sum(1 for d in group if d.get("cal_split") == "dev")
        for d in group:
            if d.get("cal_split") in ("dev", "val"):
                continue
            # Prefer val first when a stratum has only 1 doc so val always has coverage
            if val_cnt <= dev_cnt * (val_ratio / max(0.01, 1.0 - val_ratio)):
                d["cal_split"] = "val"
                val_cnt += 1
            else:
                d["cal_split"] = "dev"
                dev_cnt += 1
            changed = True
    return changed


def export_calibration_ground_truth(
    state_dir: Path,
    *,
    out_path: Path,
    pools: tuple[str, ...] = ("calibrate",),
    exclude_purposes: tuple[str, ...] = ("media_commentary",),
    split: str = "val",
    max_per_tier: dict[str, int] | None = None,
    include_errata: bool = True,
    default_rubric_id: str = "R1.1",
) -> dict[str, Any]:
    """Export disjoint dev/val (or all) weighted ground_truth.json from calibrate/retired pools (NEVER sealed/eval)."""
    for p in pools:
        if p in ("sealed", "eval"):
            raise ValueError(f"Pool '{p}' is reserved for release/Skill eval and CANNOT be exported to calibrate calipers!")
    idx = load_conveyor_index(state_dir)
    all_docs = idx.get("docs") or {}
    if _assign_stratified_cal_splits(all_docs):
        save_conveyor_index(state_dir, idx)

    docs = [
        d
        for d in sorted(all_docs.values(), key=lambda x: x["doc_id"])
        if d["pool"] in pools
        and d["purpose"] not in exclude_purposes
        and (split == "all" or d.get("cal_split") == split)
    ]
    limits = max_per_tier or {}
    items: list[dict[str, Any]] = []
    clean_by_tier: dict[str, list[dict[str, Any]]] = {"high": [], "medium": [], "low": []}
    for d in docs:
        doc_split = str(d.get("cal_split") or ("val" if split == "all" else split))
        sk = d.get("source_kind", "real_clean")
        if sk == "official_errata":
            if not include_errata:
                continue
            es = d.get("errata_spec") or {}
            items.append(
                {
                    "case_id": d["doc_id"],
                    "split": doc_split,
                    "genre": es.get("original_genre") or d["genre"],
                    "purpose": "errata_correction",
                    "chars": d.get("chars", 0),
                    "length_bucket": d["length_bucket"],
                    "fine_length_bucket": classify_fine_length_bucket(int(d.get("chars") or 0)),
                    "quality_tier": d["quality_tier"],
                    "quality_weight": d["quality_weight"],
                    "issuer_name": d.get("issuer_name", ""),
                    "source_kind": "official_errata",
                    "expected_verdict": es.get("expected_verdict", "FAIL"),
                    "expected_rubric_ids": es.get("expected_rubric_ids") or ([default_rubric_id] if default_rubric_id else []),
                    "text_file": d["text_file"],
                    "source_brief": es.get("source_brief", ""),
                    "notes": f"[Official Errata] {es.get('error_summary') or es.get('defect_description') or d.get('notes', '')}",
                }
            )
            continue
        clean_by_tier.setdefault(d["quality_tier"], []).append(d)

    fine_order = ("ultra_short", "short", "medium", "long", "extra_long")
    for tier in ("high", "medium", "low"):
        cands = clean_by_tier.get(tier) or []
        lim = limits.get(tier)
        if lim is not None and lim < len(cands):
            by_fb: dict[str, list[dict[str, Any]]] = {fb: [] for fb in fine_order}
            for d in cands:
                by_fb[classify_fine_length_bucket(int(d.get("chars") or 0))].append(d)
            selected: list[dict[str, Any]] = []
            while len(selected) < lim and any(by_fb.values()):
                for fb in fine_order:
                    if len(selected) >= lim:
                        break
                    if by_fb[fb]:
                        selected.append(by_fb[fb].pop(0))
        else:
            selected = cands
        for d in selected:
            doc_split = str(d.get("cal_split") or ("val" if split == "all" else split))
            items.append(
                {
                    "case_id": d["doc_id"],
                    "split": doc_split,
                    "genre": d["genre"],
                    "purpose": d["purpose"],
                    "chars": d.get("chars", 0),
                    "length_bucket": d["length_bucket"],
                    "fine_length_bucket": classify_fine_length_bucket(int(d.get("chars") or 0)),
                    "quality_tier": tier,
                    "quality_weight": d["quality_weight"],
                    "issuer_name": d.get("issuer_name", ""),
                    "source_kind": "real_clean",
                    "expected_verdict": "PASS",
                    "expected_rubric_ids": [],
                    "text_file": d["text_file"],
                    "notes": f"{tier}({d['quality_weight']}) | {d.get('issuer_name','')} | {d['title']}",
                }
            )

    write_json(out_path, items)
    return {
        "exported": len(items),
        "split": split,
        "out_path": str(out_path),
        "by_split": dict(Counter(x["split"] for x in items)),
        "by_tier": dict(Counter(x["quality_tier"] for x in items)),
        "by_fine_length": dict(Counter(x["fine_length_bucket"] for x in items)),
        "by_source_kind": dict(Counter(x["source_kind"] for x in items)),
    }


def export_gold_vs_gold_pairs(
    state_dir: Path,
    *,
    pools: tuple[str, ...] = ("calibrate", "retired"),
    tiers: tuple[str, ...] = ("high", "medium"),
    exclude_purposes: tuple[str, ...] = ("media_commentary", "errata_correction"),
    max_pairs: int = 8,
    max_chars: int = 0,
) -> list[dict[str, Any]]:
    """Pair two REAL unmodified documents of the same genre & tier to audit Turing judge bias / carrier shortcuts."""
    idx = load_conveyor_index(state_dir)
    by_bucket: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for d in sorted((idx.get("docs") or {}).values(), key=lambda x: (x["genre"], x["quality_tier"], x["chars"])):
        if d["pool"] not in pools or d["quality_tier"] not in tiers:
            continue
        if d["purpose"] in exclude_purposes or d.get("source_kind", "real_clean") != "real_clean":
            continue
        if d["chars"] < 150 or (max_chars > 0 and d["chars"] > max_chars):
            continue
        by_bucket.setdefault((d["genre"], d["quality_tier"]), []).append(d)

    pairs: list[dict[str, Any]] = []
    bucket_keys = sorted(by_bucket.keys(), key=lambda k: (0 if k[1] == "high" else 1, -len(by_bucket[k]), k[0]))
    used_ids: set[str] = set()
    for _ in range(2):
        for bk in bucket_keys:
            if len(pairs) >= max_pairs:
                break
            cands = [d for d in by_bucket[bk] if d["doc_id"] not in used_ids]
            if len(cands) < 2:
                continue
            d1, d2 = cands[0], cands[1]
            used_ids.add(d1["doc_id"])
            used_ids.add(d2["doc_id"])
            t1 = Path(d1["text_file"]).read_text(encoding="utf-8", errors="ignore").strip()
            t2 = Path(d2["text_file"]).read_text(encoding="utf-8", errors="ignore").strip()
            pairs.append(
                {
                    "pair_id": f"GVG_{len(pairs) + 1:02d}",
                    "genre": bk[0],
                    "quality_tier": bk[1],
                    "doc1_id": d1["doc_id"],
                    "doc2_id": d2["doc_id"],
                    "doc1_chars": len(t1),
                    "doc2_chars": len(t2),
                    "doc1_text": t1,
                    "doc2_text": t2,
                }
            )
    return pairs
