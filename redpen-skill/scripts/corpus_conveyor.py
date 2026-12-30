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

from calibrator import strip_web_chrome
from common import sha256_text, utc_now_iso, write_json

POOL_ORDER = ("sealed", "eval", "calibrate", "retired")
POOL_INDEX = {name: i for i, name in enumerate(POOL_ORDER)}

QUALITY_TIER_WEIGHTS: dict[str, float] = {
    "high": 1.0,
    "medium": 0.6,
    "low": 0.25,
}

HIGH_ISSUER_LEVELS = {"tier1", "flagship", "high", "central", "provincial", "soe_central"}
MEDIUM_ISSUER_LEVELS = {"tier2", "standard", "medium", "municipal", "soe_local", "soe_county_plus"}
LOW_ISSUER_LEVELS = {"tier3", "baseline", "low", "county_general", "township_street", "grassroots_or_other"}

_ZH_CENTRAL_OR_PROV_RE = re.compile(
    r"(?:国务院|中共中央|全国人大|最高人民(?:法院|检察院)|国家[一-龥]{1,10}(?:委|部|局|署|办)|"
    r"(?:财政|教育|民政|司法|自然资源|生态环境|住房城乡建设|交通运输|水利|农业农村|商务|文化和旅游|卫生健康|应急管理|审计|外交|国防|工业和信息化|公安|人力资源社会保障)部|"
    r"(?:北京|天津|上海|重庆)市(?:人民)?政府|[一-龥]{2,4}(?:省|自治区)(?:人民)?政府|"
    r"[一-龥]{2,4}(?:省|自治区)[一-龥]{1,10}(?:厅|委|局|办))"
)
_ZH_CENTRAL_SOE_RE = re.compile(
    r"(?:中国(?:石油|石化|海油|国家电网|南方电网|电信|移动|联通|铁路|中车|交建|铁建|中铁|建筑|电建|能建|华能|大唐|华电|国电投|三峡|核工业|航天|航空|船舶|兵器|商飞|五矿|中粮|宝武|中化|邮政|远洋|通用技术|国投|招商局|华润|保利|中煤|中信|光大))"
)
_ZH_MUNICIPAL_RE = re.compile(r"[一-龥]{2,6}市(?:人民)?政府|[一-龥]{2,6}市[一-龥]{1,10}(?:局|委|办|财政|发改)")
_ZH_LOCAL_SOE_RE = re.compile(r"(?:省属|市属|国有|国资|城投|交投|产投|农投|水投|文旅投|国投|集团(?:有限)?公司)")
_ZH_LOW_GRASSROOTS_RE = re.compile(r"(?:街道办事处|镇人民政府|乡人民政府|村民委员会|社区居委会|村委会)")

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
    "news": "media_news",
    "errata": "errata_correction",
    "correction": "errata_correction",
    "retraction": "errata_correction",
    "journal_paper": "academic_research",
    "thesis": "academic_research",
    "literature_review": "academic_research",
    # Chinese domain genres
    "办法": "normative_rule",
    "意见": "normative_rule",
    "决定": "normative_rule",
    "决议": "normative_rule",
    "应急预案": "normative_rule",
    "通知": "action_deployment",
    "通报": "action_deployment",
    "工作方案": "action_deployment",
    "会议纪要": "action_deployment",
    "请示": "upward_report",
    "工作报告": "upward_report",
    "调研报告": "upward_report",
    "整改报告": "upward_report",
    "政府工作报告": "upward_report",
    "党代会报告": "upward_report",
    "绩效与报告": "upward_report",
    "批复": "reply_coordination",
    "复函": "reply_coordination",
    "函": "reply_coordination",
    "通告公告": "public_notice_explain",
    "政策解读": "public_notice_explain",
    "起草说明": "public_notice_explain",
    "人事任免": "action_deployment",
    "考察会见简报": "media_commentary",
    "央媒时评要闻": "media_commentary",
    "更正勘误": "errata_correction",
    "学术论文": "academic_research",
    "学位论文": "academic_research",
    "开题报告": "academic_research",
    "文献综述": "academic_research",
    "新闻报道": "media_news",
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

    min_chars = (
        80
        if (genre.lower() in ("errata", "correction") or source_kind in ("official_errata", "human_miss"))
        else 150
    )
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


def infer_genre(title: str, text: str = "", hint: str = "", *, custom_rules: list[dict[str, str]] | None = None) -> str:
    if hint and hint.strip():
        return hint.strip()
    probe = f"{title} {text[:360]}"
    low = probe.lower()
    for rule in custom_rules or []:
        pat = rule.get("pattern")
        gname = rule.get("genre")
        if pat and gname and re.search(pat, probe, re.I):
            return gname

    # Chinese document genres (checked when title/head contains CJK)
    if re.search(r"[\u4e00-\u9fff]", probe):
        if any(k in probe for k in ("勘误", "更正公告", "更正通知", "更正说明", "更正公示")):
            return "更正勘误"
        if any(k in probe for k in ("答记者问", "回答了记者提问", "回答记者提问", "政策解读", "问答解读")):
            return "政策解读"
        if "开题报告" in title:
            return "开题报告"
        if "文献综述" in title:
            return "文献综述"
        if any(k in title for k in ("学位论文", "硕士论文", "博士论文")):
            return "学位论文"
        if any(k in probe for k in ("人民日报", "任平", "任仲平", "新华社")):
            return "央媒时评要闻"
        if "起草说明" in probe or "文件说明" in probe:
            return "起草说明"
        if "党代会报告" in title:
            return "党代会报告"
        if "会议纪要" in probe or "纪要" in title:
            return "会议纪要"
        if "整改" in title and "报告" in title:
            return "整改报告"
        if "政府工作报告" in title:
            return "政府工作报告"
        if "调研报告" in title:
            return "调研报告"
        if "绩效" in title and "报告" in title:
            return "绩效与报告"
        if "应急预案" in title:
            return "应急预案"
        if any(k in title for k in ("工作方案", "实施方案", "行动方案", "补偿方案")):
            return "工作方案"
        if title.endswith("的决定") or "的决定" in title:
            return "决定"
        if title.endswith("决议") or "全会决议" in title:
            return "决议"
        if "通知" in title and title.rstrip("】)）").endswith("的通知") and "第一条" not in text[:1800] and "一、总体要求" not in text[:1800]:
            return "通知"
        if any(k in title for k in ("办法", "规定", "细则", "操作规则", "指南")):
            return "办法"
        if "意见" in title:
            return "意见"
        if "批复" in title:
            return "批复"
        if any(k in title for k in ("复函", "建议的答复", "提案的答复", "提案答复")):
            return "复函"
        if "任免" in title or "免去" in text[:180]:
            return "人事任免"
        if "会见" in title or "考察" in title:
            return "考察会见简报"
        if "通报" in title:
            return "通报"
        if any(k in title for k in ("通告", "公告", "公示")):
            return "通告公告"
        if "请示" in title:
            return "请示"
        if "报告" in title:
            return "工作报告"
        if "通知" in title:
            return "通知"
        if "函" in title:
            return "函"
        if "摘要" in text[:360] and "关键词" in text[:360]:
            return "学术论文"

    # English document genres (check multi-word specific labels before broad single-word fallbacks!)
    if any(k in low for k in ("errata", "corrigendum", "correction notice", "retraction")):
        return "errata"
    if "literature review" in low:
        return "literature_review"
    if "postmortem" in low or "incident report" in low:
        return "postmortem"
    if "public notice" in low:
        return "public_notice"
    if "advisory" in low or "announcement" in low:
        return "advisory"
    if "proposal" in low or "rfc" in low:
        return "proposal"
    if "policy" in low or "guideline" in low:
        return "policy"
    if re.search(r"\bnews\b", low):
        return "news"
    if "report" in low:
        return "report"
    if "memo" in low or "notice" in low:
        return "memo"
    return "document"


def infer_purpose(genre: str, source_kind: str = "real_clean") -> str:
    if source_kind == "official_errata" or genre.lower() in ("errata", "correction") or genre == "更正勘误":
        return "errata_correction"
    return GENRE_TO_PURPOSE.get(genre, GENRE_TO_PURPOSE.get(genre.lower(), "general_prose"))


def classify_quality_tier(
    *,
    issuer_level: str = "",
    issuer_name: str = "",
    title: str = "",
    text: str = "",
    explicit_tier: str = "",
    custom_tier_rules: list[dict[str, str]] | None = None,
) -> tuple[str, float, str]:
    """Classify into (quality_tier, weight, normalized_issuer_level) checking explicit issuer BEFORE body mentions."""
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

    issuer_str = (issuer_name or "").strip()
    probe = f"{issuer_str}\n{title}\n{text[:260]}\n{text[-220:]}"
    for rule in custom_tier_rules or []:
        pat = rule.get("pattern")
        tname = str(rule.get("tier") or "").strip().lower()
        if pat and tname in QUALITY_TIER_WEIGHTS and re.search(pat, issuer_str or probe, re.I):
            return tname, QUALITY_TIER_WEIGHTS[tname], str(rule.get("issuer_level") or tname)

    def _match_zh_authority(s: str) -> tuple[str, float, str] | None:
        if not s or not re.search(r"[\u4e00-\u9fff]", s):
            return None
        if _ZH_LOW_GRASSROOTS_RE.search(s):
            return "low", QUALITY_TIER_WEIGHTS["low"], "township_street"
        if _ZH_LOCAL_SOE_RE.search(s) and not _ZH_CENTRAL_SOE_RE.search(s):
            return "medium", QUALITY_TIER_WEIGHTS["medium"], "soe_local"
        if re.search(r"(?:县|区)(?:人民)?政府|(?:县|区)[一-龥]{1,8}(?:局|委|办|站|所)", s):
            if _ZH_LOCAL_SOE_RE.search(s) or "国有" in s or "国投" in s:
                return "medium", QUALITY_TIER_WEIGHTS["medium"], "soe_county_plus"
            return "low", QUALITY_TIER_WEIGHTS["low"], "county_general"
        if _ZH_CENTRAL_SOE_RE.search(s):
            return "high", QUALITY_TIER_WEIGHTS["high"], "soe_central"
        if _ZH_CENTRAL_OR_PROV_RE.search(s):
            norm = "central" if any(k in s for k in ("国务院", "中共中央", "全国人大", "最高人民", "国家", "部")) else "provincial"
            return "high", QUALITY_TIER_WEIGHTS["high"], norm
        if _ZH_MUNICIPAL_RE.search(s):
            return "medium", QUALITY_TIER_WEIGHTS["medium"], "municipal"
        return None

    # Always classify explicit issuer_name FIRST so mentions of grassroots bodies in body text never downgrade a central ministry!
    if issuer_str:
        hit = _match_zh_authority(issuer_str)
        if hit is not None:
            return hit
    hit_title = _match_zh_authority(title)
    if hit_title is not None:
        return hit_title
    hit_probe = _match_zh_authority(probe)
    if hit_probe is not None:
        return hit_probe
    return "medium", QUALITY_TIER_WEIGHTS["medium"], lvl or "standard"


def _resolve_conveyor_text_file(state_dir: Path, raw_path: str) -> Path:
    """Resolve either portable state-relative ('conveyor/docs/X.txt') or legacy absolute paths."""
    p = Path(raw_path).expanduser()
    if p.is_absolute():
        return p
    return (state_dir / p).resolve()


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
    human_miss_spec: dict[str, Any] | None = None,
    incoming_context: str = "",
    notes: str = "",
    allow_update: bool = False,
    custom_genre_rules: list[dict[str, str]] | None = None,
    custom_tier_rules: list[dict[str, str]] | None = None,
    extra_drop_patterns: list[str] | None = None,
) -> dict[str, Any]:
    """Ingest a real document into the 4-pool conveyor with canonical doc_id & pool-boundary protection."""
    if pool not in POOL_INDEX:
        raise ValueError(f"Invalid pool '{pool}'; expected one of {POOL_ORDER}")
    if source_kind not in ("real_clean", "official_errata", "human_miss"):
        raise ValueError(
            f"Invalid source_kind '{source_kind}'; expected 'real_clean', 'official_errata', or 'human_miss'."
        )
    clean_doc_id = (doc_id or "").strip()
    if (
        not clean_doc_id
        or "/" in clean_doc_id
        or "\\" in clean_doc_id
        or clean_doc_id in (".", "..")
        or ".." in clean_doc_id
    ):
        raise ValueError(f"Invalid doc_id '{doc_id}': path separators and relative traversal segments are forbidden.")
    _, docs_dir = conveyor_paths(state_dir)
    target_doc_file = (docs_dir / f"{clean_doc_id}.txt").resolve()
    if target_doc_file.parent != docs_dir.resolve():
        raise ValueError(f"Invalid doc_id '{doc_id}': resolved path escapes conveyor/docs/ directory.")
    doc_id = clean_doc_id

    cleaned = clean_document_text(raw_text, extra_drop_patterns=extra_drop_patterns) if strip_chrome else raw_text.strip()
    resolved_genre = infer_genre(title, cleaned, hint=genre, custom_rules=custom_genre_rules)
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
    existing_rec = docs.get(doc_id)
    if existing_rec is None:
        # Also verify no differently spelled or case-variant (macOS APFS!) doc_id collides on disk!
        target_name_low = target_doc_file.name.lower()
        for ex_id, ex in docs.items():
            if ex_id.lower() == doc_id.lower():
                existing_rec = ex
                doc_id = ex_id
                break
            if ex.get("text_file"):
                ex_p = _resolve_conveyor_text_file(state_dir, ex["text_file"])
                same_on_disk = False
                if ex_p.exists() and target_doc_file.exists():
                    try:
                        same_on_disk = ex_p.samefile(target_doc_file)
                    except OSError:
                        same_on_disk = False
                if ex_p == target_doc_file or ex_p.name.lower() == target_name_low or same_on_disk:
                    existing_rec = ex
                    doc_id = ex_id
                    break
    if existing_rec is not None:
        if not allow_update:
            return {
                "status": "ALREADY_EXISTS",
                "doc_id": doc_id,
                "existing_pool": existing_rec.get("pool"),
                "message": f"doc_id '{doc_id}' already exists in pool '{existing_rec.get('pool')}' (pass allow_update/--allow-update to update without moving backwards).",
            }
        cur_pool = str(existing_rec.get("pool") or "sealed")
        if POOL_INDEX[pool] < POOL_INDEX[cur_pool]:
            raise ValueError(
                f"Anti-contamination violation for {doc_id}: cannot re-ingest into earlier pool ({cur_pool} -> {pool})."
            )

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
        custom_tier_rules=custom_tier_rules,
    )
    chars = len(cleaned)
    len_bucket = classify_length_bucket(chars)

    docs_dir.mkdir(parents=True, exist_ok=True)
    doc_file = docs_dir / f"{doc_id}.txt"
    doc_file.write_text(cleaned + "\n", encoding="utf-8")
    rel_doc_file = f"conveyor/docs/{doc_id}.txt"

    pool_history = list(existing_rec.get("pool_history") or []) if existing_rec else []
    if not pool_history or pool_history[-1].get("pool") != pool:
        pool_history.append({"pool": pool, "at": utc_now_iso()})
    else:
        pool_history.append({"pool": pool, "at": utc_now_iso(), "note": "updated_in_place"})

    eff_hm_spec = dict(human_miss_spec) if isinstance(human_miss_spec, dict) else (dict(errata_spec) if (source_kind == "human_miss" and isinstance(errata_spec, dict)) else None)
    eff_incoming = str(incoming_context or (eff_hm_spec or {}).get("incoming_context") or "").strip()

    rec: dict[str, Any] = {
        "doc_id": doc_id,
        "title": title.strip(),
        "pool": pool,
        "pool_history": pool_history,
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
        "text_file": rel_doc_file,
        "errata_spec": errata_spec if source_kind == "official_errata" else None,
        "human_miss_spec": eff_hm_spec if source_kind == "human_miss" else None,
        "incoming_context": eff_incoming,
        "notes": notes.strip(),
        "ingested_at": (existing_rec.get("ingested_at") if existing_rec else None) or utc_now_iso(),
    }
    if existing_rec and existing_rec.get("cal_split") in ("dev", "val"):
        rec["cal_split"] = existing_rec["cal_split"]
    docs[doc_id] = rec
    save_conveyor_index(state_dir, idx)
    return {"status": "UPDATED" if existing_rec else "INGESTED", "doc_id": doc_id, "record": rec}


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


def _assign_stratified_cal_splits(
    docs: dict[str, dict[str, Any]],
    *,
    target_pools: tuple[str, ...] = ("calibrate",),
    val_ratio: float = 0.5,
) -> bool:
    """Assign permanent, disjoint dev/val splits stratified within target_pools only (never mixes retired into calibrate)."""
    changed = False
    strata: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for d in sorted(docs.values(), key=lambda x: x["doc_id"]):
        if d.get("pool") not in target_pools:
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


def backfill_cal_splits(
    state_dir: Path,
    *,
    val_doc_ids: set[str] | None = None,
    dev_doc_ids: set[str] | None = None,
) -> dict[str, int]:
    """Lock historical val/dev split memberships permanently in index.json before running new stratified exports."""
    idx = load_conveyor_index(state_dir)
    docs = idx.get("docs") or {}
    locked_val = locked_dev = 0
    for did in sorted(val_doc_ids or ()):
        if did in docs and not docs[did].get("cal_split"):
            docs[did]["cal_split"] = "val"
            locked_val += 1
    for did in sorted(dev_doc_ids or ()):
        if did in docs and not docs[did].get("cal_split"):
            docs[did]["cal_split"] = "dev"
            locked_dev += 1
    if locked_val or locked_dev:
        save_conveyor_index(state_dir, idx)
    return {"locked_val": locked_val, "locked_dev": locked_dev}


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
    if _assign_stratified_cal_splits(all_docs, target_pools=pools):
        save_conveyor_index(state_dir, idx)

    docs = [
        d
        for d in sorted(all_docs.values(), key=lambda x: x["doc_id"])
        if d["pool"] in pools
        and (d.get("source_kind", "real_clean") in ("official_errata", "human_miss") or d["purpose"] not in exclude_purposes)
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
                    "expected_rubric_ids": list(es.get("expected_rubric_ids") or []),
                    "incoming_context": str(es.get("incoming_context") or d.get("incoming_context") or "").strip(),
                    "text_file": d["text_file"],
                    "source_brief": es.get("source_brief", ""),
                    "notes": f"[Official Errata] {es.get('error_summary') or es.get('defect_description') or d.get('notes', '')}",
                }
            )
            continue
        if sk == "human_miss":
            hm = d.get("human_miss_spec") or d.get("errata_spec") or {}
            items.append(
                {
                    "case_id": d["doc_id"],
                    "split": doc_split,
                    "genre": hm.get("original_genre") or d["genre"],
                    "purpose": d["purpose"],
                    "chars": d.get("chars", 0),
                    "length_bucket": d["length_bucket"],
                    "fine_length_bucket": classify_fine_length_bucket(int(d.get("chars") or 0)),
                    "quality_tier": d["quality_tier"],
                    "quality_weight": d["quality_weight"],
                    "issuer_name": d.get("issuer_name", ""),
                    "source_kind": "human_miss",
                    "expected_verdict": hm.get("expected_verdict", "PASS"),
                    "expected_rubric_ids": list(hm.get("expected_rubric_ids") or []),
                    "incoming_context": str(hm.get("incoming_context") or d.get("incoming_context") or "").strip(),
                    "expected_edit_categories": list(hm.get("expected_edit_categories") or []),
                    "expected_edit_keywords": list(hm.get("expected_edit_keywords") or []),
                    "expected_edit_ops": list(hm.get("expected_edit_ops") or []),
                    "text_file": d["text_file"],
                    "source_brief": hm.get("source_brief", ""),
                    "notes": f"[Human Miss] {hm.get('error_summary') or hm.get('defect_description') or d.get('notes', '')}",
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
    disallowed = [p for p in pools if p not in ("calibrate", "retired")]
    if disallowed:
        raise ValueError(
            f"Anti-contamination violation: Gold-vs-Gold pairs may only use calibrate/retired pools, not {disallowed}."
        )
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
            t1 = _resolve_conveyor_text_file(state_dir, d1["text_file"]).read_text(encoding="utf-8", errors="ignore").strip()
            t2 = _resolve_conveyor_text_file(state_dir, d2["text_file"]).read_text(encoding="utf-8", errors="ignore").strip()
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


def export_eval_specs(
    state_dir: Path,
    *,
    pools: tuple[str, ...] = ("eval",),
    tiers: tuple[str, ...] = ("high", "medium", "low"),
    max_docs: int = 0,
    allow_sealed: bool = False,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Export eval-pool real documents (balanced across fine length buckets) as doc specs for reconstruct extract-export."""
    for p in pools:
        if p == "sealed" and not allow_sealed:
            raise ValueError("Pool 'sealed' is release-holdout only (pass --allow-sealed explicitly only for release audits).")
    idx = load_conveyor_index(state_dir)
    cands = [
        d
        for d in sorted((idx.get("docs") or {}).values(), key=lambda x: x["doc_id"])
        if d.get("pool") in pools
        and d.get("quality_tier", "medium") in tiers
        and d.get("source_kind", "real_clean") == "real_clean"
    ]
    if max_docs > 0 and len(cands) > max_docs:
        fine_order = ("ultra_short", "short", "medium", "long", "extra_long")
        by_fb: dict[str, list[dict[str, Any]]] = {fb: [] for fb in fine_order}
        for d in cands:
            by_fb[classify_fine_length_bucket(int(d.get("chars") or 0))].append(d)
        selected: list[dict[str, Any]] = []
        while len(selected) < max_docs and any(by_fb.values()):
            for fb in fine_order:
                if len(selected) >= max_docs:
                    break
                if by_fb[fb]:
                    selected.append(by_fb[fb].pop(0))
    else:
        selected = cands

    specs: list[dict[str, Any]] = []
    doc_args: list[str] = []
    for d in selected:
        tf = _resolve_conveyor_text_file(state_dir, d["text_file"])
        specs.append(
            {
                "doc_id": d["doc_id"],
                "genre": d["genre"],
                "quality_tier": d.get("quality_tier", "medium"),
                "fine_length_bucket": classify_fine_length_bucket(int(d.get("chars") or 0)),
                "chars": int(d.get("chars") or 0),
                "text_file": str(tf),
                "doc_arg": f"{d['genre']}:{tf}",
            }
        )
        doc_args.append(f"{d['genre']}:{tf}")

    result = {
        "exported": len(specs),
        "pools": list(pools),
        "by_fine_length": dict(Counter(s["fine_length_bucket"] for s in specs)),
        "by_genre": dict(Counter(s["genre"] for s in specs)),
        "doc_args": doc_args,
        "docs": specs,
    }
    if out_path is not None:
        write_json(out_path, result)
        result["out_path"] = str(out_path)
    return result
