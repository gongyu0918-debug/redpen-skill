"""Offline external ground-truth anchor: sharded blind extract/draft/AB/Turing/Gold-vs-Gold packets & Goodhart guards."""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
import random
import re
import secrets
import time
from typing import Any

from calibrator import _chunk_list, _is_cjk_heavy, _verify_blind_shards_integrity, strip_web_chrome
from common import (
    append_jsonl,
    canonical_text_hash,
    group_verdict_sources,
    infer_family_from_judge_id,
    is_retest_run_id,
    is_substantive_text,
    load_json_rows_tolerant,
    load_jsonl,
    make_packet_id,
    mark_packet_imported,
    packet_private_dir,
    parse_bool_strict,
    resolve_packet_key_file,
    sha256_text,
    utc_now_iso,
    write_json,
    write_packet_index,
)

_FACT_NUM_RE = re.compile(
    r"(?<![0-9.])-\d{1,3}(?:,\d{3})+(?:\.\d+)?%?|(?<![0-9.])-\d+(?:\.\d+)?%?|\d{1,3}(?:,\d{3})+(?:\.\d+)?%?|\d+(?:\.\d+)?%?"
)
_FACT_DOCNO_RE = re.compile(r"〔20\d{2}〕\d+号")
_FACT_ZH_DATE_RE = re.compile(r"(?:20\d{2}年)?\d{1,2}月\d{1,2}日|20\d{2}年\d{1,2}月")
_FACT_ZH_SCALE_UNIT_RE = re.compile(
    r"(?<![0-9.])(?:-)?\d+(?:\.\d+)?(?:万元|亿元|千元|万余元|亿余元|万人次|亿人次|千人次|万人|千人|亿人|万户|万家|万亩|万吨|万个|万项|万次)"
)
_FACT_ZH_UNIT_NUM_RE = re.compile(
    r"(?<![0-9.])(?:-)?\d+(?:\.\d+)?(?:人次|元|天|日|个月|年|人|名|家|个|项|次|倍|户|亩|吨)"
)
_FACT_NUM_UNIT_SPACE_RE = re.compile(
    r"(?<=\d)[ \t\u00a0\u3000]+(?=(?:万|亿|千)?(?:余)?(?:人次|元|天|日|个月|年|人|名|家|个|项|次|倍|户|亩|吨))"
)
_FACT_QUOTED_RE = re.compile(r"《([^》]{2,30})》|“([^”]{2,24})”|「([^」]{2,24})」")
_FACT_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_#./-]{3,}")
_FACT_CJK_META_PREFIX_RE = re.compile(
    r"^(?:[^：:]{1,8}[：:]|.*?(?:依据为|对象为|时间为|主体为|范围为|内容为|要求为|标准为|期限为|名称为|地点为|目的为|原则为|方式为|条件为|职责为|规定为|目标为|措施为|任务为|流程为))"
)
_FACT_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "were", "have", "been",
    "date", "time", "window", "impact", "cause", "root", "follow", "owner", "due", "items",
    "mitigation", "recovery", "total", "amount", "line", "must", "should", "within", "during",
}
_TURING_META_LINE_RE = re.compile(
    r"^(?:Document\s*ID|Ref(?:erence)?\s*No\.?|Published|Updated|Date|Author|Source|File\s*No\.?)\s*[:：]",
    re.I,
)
_TURING_FOOTER_RE = re.compile(
    r"^(?:Attachments?\s*[:：]|CC\s*[:：]|Distribution\s*[:：]|Printed\s+on\s*[:：]|End\s+of\s+Document|正文及附件\s*[:：])",
    re.I,
)
_TURING_ZH_SHELL_LINE_RE = re.compile(
    r"^(?:抄送\s*[:：]|分送\s*[:：]|公开方式\s*[:：]?|公开属性\s*[:：]?|主动公开$|依申请公开$|此件公开发布|此件主动公开|（此件[^）]{1,12}）|\(此件[^)]{1,12}\)|"
    r"印发机关\s*[:：]?|印发时间\s*[:：]?|印发日期\s*[:：]?|生成日期\s*[:：]?|成文日期\s*[:：]?|发布机关\s*[:：]?|发文机关\s*[:：]?|公开日期\s*[:：]?|"
    r"名[\s\u3000]*称\s*[:：]|索[\s\u3000]*引[\s\u3000]*号\s*[:：]?|分[\s\u3000]*类\s*[:：]|文[\s\u3000]*号\s*[:：]|主[\s\u3000]*题[\s\u3000]*词\s*[:：]|统一编号\s*[:：]|"
    r"标[\s\u2002\u2003\u3000]*题\s*[:：]|有[\s\u2002\u2003\u3000]*效[\s\u2002\u2003\u3000]*性\s*[:：]?|有效期说明\s*[:：]?|"
    r"政策法规$|其他文件（元数据）$|[A-Za-z0-9]{10,}/20\d{2}-\d+$|[^\n]{1,12}_[^\n]{1,12}_[^\n]{1,12}$|"
    r"附件\s*[:：]|初审\s*[:：]|复审\s*[:：]|终审\s*[:：]|责任编辑\s*[:：]|编辑\s*[:：]|责编\s*[:：]|校对\s*[:：]|"
    r"来源\s*[:：]|发布时间\s*[:：]|发布日期\s*[:：]|(?:关注|扫码关注|欢迎关注).*微信公众号|手机查看$|"
    r"【\s*打印\s*】|我的收藏(?:\s+收藏)?$|【\s*字体\s*[:：][^】]*】|大\s*/?\s*中\s*/?\s*小$|[大中小]$|"
    r"[^\n]{2,36}(?:人民政府|办公厅|办公室|委员会|发展改革委|国资委|厅|局|部|委|署|司|院|办)文件$|"
    r"热点推荐$|相关文章$|延伸阅读$|记者\s*[:：]|新闻发布会实录|中国政府网\|?|无障碍浏览\|?|站内搜索|站群搜索|网站首页|"
    r"政府信息公开$|办事服务$|财政改革$|专题专栏$|.*政府门户网站$|.*网站$|.*\|$|"
    r"20\d{2}$|\d{1,2}/\d{1,2}$|\d{1,2}:\d{2}$)"
)
_TURING_ZH_BANJI_STOP_RE = re.compile(
    r"^(?:抄送[:：]|分送[:：]|初审[:：]|复审[:：]|终审[:：]|责任编辑[:：]|编辑[:：]|相关文章$|热点推荐$|图解$|部门解读$|媒体解读$|政策解读$|正文及附件[:：]|.*年\d{1,2}月\d{1,2}日印发$)"
)
_TURING_ZH_DOCNO_RE = re.compile(r"^[^\s]{1,14}〔20\d{2}〕\d+号$")
_CARRIER_ARTIFACT_RE = re.compile(
    r"(?:markdown|```|\*\*|__|\bhtml\b|web\s*chrome|navigation\s*bar|footer\s*artifact|breadcrumb|"
    r"red-?head(?:er)?|红头|我的收藏|【打印】|正文及附件|大/中/小|"
    r"格式标记|网页外壳|网页导航|排版外壳|排版格式|星号加粗|版记残片|文末版记|落款日期|文号格式|"
    r"发布会进程|发布会实录|发言人实录|新闻发布稿|新闻发布笔法|现场实录|记者提问|具名发言人|"
    r"责任编辑|责编|收稿日期|基金项目|页眉|页脚|版权声明|DOI\s*格式)",
    re.I,
)
_QUOTED_SPAN_RE = re.compile(r"['\"`“”‘’「」『』《》][^'\"`“”‘’「」『』《》]{1,60}['\"`“”‘’「」『』《》]")

GENERAL_TURING_CATEGORIES = [
    "over_promising_commitment",
    "statistical_scope_loss",
    "actor_authority_drift",
    "unsolicited_boilerplate_clauses",
    "expansion_bloat_wordiness",
    "terminology_paraphrase_dilution",
    "sequence_chain_broken",
    "ai_discourse_fingerprint",
    "source_carrier_artifact",
    "other_prose_gap",
]

ACADEMIC_TURING_CATEGORIES = [
    "uniform_tofu_block_cadence",
    "mechanical_signpost_cycling",
    "hollow_framing_or_padding",
    "shallow_argument_or_chilling",
    "unsupported_causal_or_motive_claim",
    "citation_or_evidence_boundary_slip",
    "ai_discourse_fingerprint",
    "source_carrier_artifact",
    "other_academic_gap",
]


def _maybe_slice(text: str, max_doc_chars: int) -> tuple[str, bool]:
    if max_doc_chars and max_doc_chars > 0 and len(text) > max_doc_chars:
        return text[:max_doc_chars], True
    return text, False


def record_reconstruct_run(
    ledger_path: Path,
    *,
    run_id: str,
    build_commit: str,
    baseline_ref: str,
    doc_count: int,
    win_rate: float,
    ci95_low: float,
    ci95_high: float,
    judges: list[str],
    writer_models: list[str],
    passed: bool,
    notes: str = "",
) -> dict[str, Any]:
    rec = {
        "recorded_at": utc_now_iso(),
        "run_id": run_id,
        "build_commit": build_commit,
        "baseline_ref": baseline_ref,
        "doc_count": doc_count,
        "win_rate": round(win_rate, 4),
        "ci95": [round(ci95_low, 4), round(ci95_high, 4)],
        "judges": judges,
        "writer_models": writer_models,
        "passed": passed,
        "notes": notes,
    }
    append_jsonl(ledger_path, rec)
    return rec


def summarize_reconstruct_runs(ledger_path: Path) -> dict[str, Any]:
    if not ledger_path.is_file():
        return {"total_runs": 0, "latest": None, "history": []}
    rows = load_jsonl(ledger_path)
    return {"total_runs": len(rows), "latest": rows[-1] if rows else None, "history": rows[-10:]}


def record_turing_run(
    ledger_path: Path,
    *,
    run_id: str,
    build_commit: str,
    pair_count: int,
    turing_fool_rate: float,
    ci95_low: float,
    ci95_high: float,
    swap_consistency: float,
    judges: list[str],
    avg_length_ratio_vs_gold: float | None,
    avg_fact_token_recall: float | None,
    shadow_judge: str = "",
    shadow_fool_rate: float | None = None,
    overfit_warning: bool = False,
    run_kind: str = "progress",
    counts_as_progress: bool = True,
    length_status: str = "OK",
    source_hashes: list[str] | None = None,
    case_ids: list[str] | None = None,
    fresh_pair_count: int | None = None,
) -> dict[str, Any]:
    rec = {
        "recorded_at": utc_now_iso(),
        "run_id": run_id,
        "build_commit": build_commit,
        "run_kind": run_kind,
        "counts_as_progress": counts_as_progress,
        "pair_count": pair_count,
        "fresh_pair_count": fresh_pair_count if fresh_pair_count is not None else pair_count,
        "source_hashes": sorted(set(source_hashes or [])),
        "case_ids": sorted(set(case_ids or [])),
        "turing_fool_rate": round(turing_fool_rate, 4),
        "ci95": [round(ci95_low, 4), round(ci95_high, 4)],
        "swap_consistency": round(swap_consistency, 4),
        "judges": judges,
        "avg_length_ratio_vs_gold": avg_length_ratio_vs_gold,
        "length_status": length_status,
        "avg_fact_token_recall": avg_fact_token_recall,
        "shadow_judge": shadow_judge or None,
        "shadow_fool_rate": shadow_fool_rate,
        "overfit_warning": overfit_warning,
    }
    append_jsonl(ledger_path, rec)
    return rec


def summarize_turing_runs(ledger_path: Path) -> dict[str, Any]:
    if not ledger_path.is_file():
        return {"total_runs": 0, "latest": None, "history": []}
    rows = load_jsonl(ledger_path)
    return {"total_runs": len(rows), "latest": rows[-1] if rows else None, "history": rows[-10:]}


def paired_bootstrap_win_ci(outcomes: list[float], *, n_boot: int = 1000, seed: int = 42) -> list[float]:
    """Compute 95% percentile bootstrap CI over independent per-case means in [0.0, 1.0]."""
    if not outcomes:
        return [0.0, 1.0]
    rng = random.Random(seed)
    n = len(outcomes)
    means = []
    for _ in range(n_boot):
        sample = [outcomes[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
    means.sort()
    lo = means[int(0.025 * n_boot)]
    hi = means[min(n_boot - 1, int(0.975 * n_boot))]
    return [round(lo, 4), round(hi, 4)]


def _fact_token_recall(draft: str, must_preserve_facts: list[str]) -> float | None:
    """Measure retention of critical numbers, signed quantities, scale units, dates, docnos & org entities (CJK + EN safe)."""
    if not must_preserve_facts:
        return None
    # Normalize ASCII/Unicode minus (− U+2212, – U+2013, － U+FF0D) and Chinese '负' (+ optional same-line whitespace) before digits to ASCII '-'
    draft_raw = re.sub(r"(?<![0-9A-Za-z])(?:[-\u2212\u2013\uff0d]|负)[ \t\u00a0\u3000]*(?=\d)", "-", draft or "")
    draft_low = draft_raw.lower()
    # Comma-normalize numbers even when directly followed by CJK units (e.g. '1,200万元' -> '1200万元')
    # and collapse optional same-line horizontal whitespace between digits and CJK units ('15 元' -> '15元', '15 万元' -> '15万元')
    draft_nocomma = _FACT_NUM_UNIT_SPACE_RE.sub("", re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", draft_low))
    draft_cjk_only = "".join(re.findall(r"[\u4e00-\u9fff]", draft_raw))

    _org_entity_re = re.compile(
        r"[\u4e00-\u9fff]{2,14}(?:人民政府办公厅|人民政府|办公厅|委员会|财政局|教育局|公安局|卫健委|管理局|税务局|办公室|研究院|研究所|出版社|人民法院|人民检察院)"
    )
    _org_prefix_trim_re = re.compile(
        r"^(?:发文机关为|发文机关|发文单位为|发文单位|发文主体为|发文主体|批复主体为|批复主体|主送机关为|主送机关|主办单位为|主办单位|牵头单位为|牵头单位|印发机关为|印发机关|落款机关为|落款为|落款|主送|抄送|依据|根据|按照|方案经|办法经|通知经|报告经|意见经|请示经|由|为|经|向|报|送|在|对)+"
    )

    checks: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_f in must_preserve_facts:
        s = re.sub(r"(?<![0-9A-Za-z])(?:[-\u2212\u2013\uff0d]|负)[ \t\u00a0\u3000]*(?=\d)", "-", str(raw_f or "").strip())
        if not s:
            continue
        s_nocomma = _FACT_NUM_UNIT_SPACE_RE.sub("", re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s))
        entry_anchored = False

        # 1. Exact Chinese doc numbers (e.g. 〔2024〕15号)
        for docno in _FACT_DOCNO_RE.findall(s_nocomma):
            if docno not in seen:
                seen.add(docno)
                checks.append(("exact", docno))
            entry_anchored = True

        # 1b. Exact Chinese dates (2026年3月5日 or 3月5日), scale-unit quantities (18万元/3.5亿元/1200万元), & single-digit quantities (3天)
        date_covered_nums: set[str] = set()
        for dt_s in _FACT_ZH_DATE_RE.findall(s_nocomma):
            if dt_s not in seen:
                seen.add(dt_s)
                checks.append(("exact_zh_date", dt_s))
            for dn in _FACT_NUM_RE.findall(dt_s):
                date_covered_nums.add(dn)
            entry_anchored = True
        s_for_units = _FACT_DOCNO_RE.sub(" ", _FACT_ZH_DATE_RE.sub(" ", s_nocomma))
        unit_covered_nums: set[str] = set()
        for su_s in _FACT_ZH_SCALE_UNIT_RE.findall(s_for_units):
            if su_s not in seen:
                seen.add(su_s)
                checks.append(("exact_num_unit", su_s))
            for un in _FACT_NUM_RE.findall(su_s):
                unit_covered_nums.add(un.lower())
            entry_anchored = True
        s_for_small_units = _FACT_ZH_SCALE_UNIT_RE.sub(" ", s_for_units)
        for un_s in _FACT_ZH_UNIT_NUM_RE.findall(s_for_small_units):
            if un_s not in seen:
                seen.add(un_s)
                checks.append(("num_with_unit", un_s))
            for un in _FACT_NUM_RE.findall(un_s):
                unit_covered_nums.add(un.lower())
            entry_anchored = True

        # 2. Exact standalone numbers/percentages (comma-normalized, preserving unary minus!)
        nums = [n.replace(",", "").lower() for n in _FACT_NUM_RE.findall(s_nocomma)]
        strong_nums = [n for n in nums if len(n) >= 2 or n.endswith("%")]
        for num in strong_nums:
            if num in date_covered_nums or num in unit_covered_nums:
                continue
            if num not in seen:
                seen.add(num)
                checks.append(("num", num))
            entry_anchored = True

        # 3. Quoted document titles or named entities (《...》 / “...” / 「...」)
        quoted_vals: list[str] = []
        for m in _FACT_QUOTED_RE.finditer(s):
            q = next((g for g in m.groups() if g), "").strip()
            if q and len(q) >= 2 and q.lower() not in seen:
                seen.add(q.lower())
                quoted_vals.append(q)
                checks.append(("exact", q.lower()))
                entry_anchored = True

        # 3b. Exact unquoted Chinese institutional entities outside quoted titles/docnos (prevents 广州市 -> 深圳市 swap!)
        s_outside_quotes = _FACT_DOCNO_RE.sub(" ", _FACT_QUOTED_RE.sub(" ", s))
        for clause in re.split(r"[，,；;。]", s_outside_quotes):
            for om in _org_entity_re.findall(clause):
                ent = _org_prefix_trim_re.sub("", om).strip()
                if len(ent) >= 4 and ent not in seen and not any(ent in qv for qv in quoted_vals):
                    seen.add(ent)
                    checks.append(("exact", ent))
                    entry_anchored = True

        # 4. Distinctive Latin tokens (for English facts without >=2 strong numeric/docno anchors, or alphanumeric codes)
        latin_words = [
            w.lower()
            for w in _FACT_LATIN_RE.findall(s)
            if w.lower() not in _FACT_STOPWORDS and not w.isdigit()
        ]
        if latin_words and len(strong_nums) < 2:
            for w in sorted(dict.fromkeys(latin_words), key=len, reverse=True)[: (1 if strong_nums else 2)]:
                if w not in seen:
                    seen.add(w)
                    checks.append(("word", w))
                entry_anchored = True

        # 5. Fallback for single-digit numbers or anchor-free CJK prose facts (never greedy-slice extractor meta-prefixes!)
        if not entry_anchored:
            if nums:
                for num in nums[:1]:
                    if num not in seen:
                        seen.add(num)
                        checks.append(("num", num))
            else:
                core = _FACT_CJK_META_PREFIX_RE.sub("", s).strip()
                cjk_core = "".join(re.findall(r"[\u4e00-\u9fff]", core))
                if len(cjk_core) >= 2 and cjk_core not in seen:
                    seen.add(cjk_core)
                    checks.append(("cjk_bigram", cjk_core))

    if not checks:
        return None
    hits = 0
    for kind, tok in checks:
        if kind == "num":
            # Prevent '150' matching '0.150', '15' matching '-15.7', '12' matching '12.8', or '15%' matching '0.15%',
            # while still allowing hyphenated dates/phones (2026-11-23, 010-55577883) and domains (163.com).
            if tok.endswith("%"):
                if re.search(rf"(?<![0-9.])(?<!(?<!\d)-){re.escape(tok)}", draft_nocomma):
                    hits += 1
            else:
                if re.search(rf"(?<![0-9.])(?<!(?<!\d)-){re.escape(tok)}(?![0-9%]|\.\d)", draft_nocomma):
                    hits += 1
        elif kind == "exact_num_unit":
            # Guard compound person-vs-visit scale units like '15万人' vs '15万人次'!
            scale_comp_guard = r"(?!次)" if tok.lower().endswith("人") else ""
            if re.search(rf"(?<![0-9.])(?<!(?<!\d)-){re.escape(tok.lower())}{scale_comp_guard}", draft_nocomma):
                hits += 1
        elif kind == "num_with_unit":
            m_nu = re.match(r"^(-?\d+(?:\.\d+)?)(.+)$", tok.lower())
            # Guard compound different units like '15人' vs '15人次' (while '15人次' extracts unit='人次' directly!)
            comp_guard = r"(?!次)" if (m_nu and m_nu.group(2) == "人") else ""
            if re.search(rf"(?<![0-9.])(?<!(?<!\d)-){re.escape(tok.lower())}{comp_guard}", draft_nocomma):
                hits += 1
            elif m_nu:
                num_part, unit_part = m_nu.group(1), m_nu.group(2)
                # Allow table-style bare numbers (e.g. header '元/升' + cell '7.24') ONLY when unit appears in doc AND number has NO conflicting same-line unit/currency/CJK suffix!
                if unit_part in draft_nocomma and re.search(
                    rf"(?<![0-9.])(?<!(?<!\d)-){re.escape(num_part)}(?![0-9%]|\.\d|[ \t\u00a0\u3000]*[\u4e00-\u9fff$€£¥])",
                    draft_nocomma,
                ):
                    hits += 1
        elif kind == "exact_zh_date":
            if re.search(rf"(?<!\d){re.escape(tok.lower())}", draft_nocomma):
                hits += 1
        elif kind == "exact":
            if tok in draft_nocomma:
                hits += 1
        elif kind == "word":
            if tok in draft_low:
                hits += 1
        elif kind == "cjk_bigram":
            if tok in draft_cjk_only:
                hits += 1
            elif len(tok) >= 3:
                bgs = {tok[i : i + 2] for i in range(len(tok) - 1)}
                matched = sum(1 for bg in bgs if bg in draft_cjk_only)
                if bgs and (matched / len(bgs)) >= 0.45:
                    hits += 1
    return round(hits / len(checks), 4)


def normalize_for_turing_pair(text: str) -> str:
    """Symmetrically de-artifact both human originals and AI drafts (EN + ZH) into plain prose before Turing pairing."""
    cleaned = strip_web_chrome(text or "")
    raw_lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    total = len(raw_lines)
    lines: list[str] = []
    for idx, raw_s in enumerate(raw_lines):
        # Strip Markdown wrappers FIRST so '**来源：网站**' and '**Source: Portal**' match metadata rules properly!
        s = re.sub(r"^#{1,6}\s+", "", raw_s)
        s = re.sub(r"^\s*[-*•]\s+", "", s)
        s = re.sub(r"\*{1,3}(.+?)\*{1,3}", r"\1", s)
        s = re.sub(r"_{1,2}(.+?)_{1,2}", r"\1", s)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
        if not s:
            continue
        if _TURING_META_LINE_RE.match(s):
            continue
        if _TURING_FOOTER_RE.match(s):
            break
        if idx >= int(total * 0.65) and _TURING_ZH_BANJI_STOP_RE.match(s):
            break
        if _TURING_ZH_DOCNO_RE.match(s):
            continue
        if _TURING_ZH_SHELL_LINE_RE.match(s):
            continue
        if idx < 15 and s.startswith(("（文件资料）", "【对", "信息名称：", "签发人：", "欢迎登录")):
            continue
        if s.startswith("欢迎登录我委门户网站"):
            continue
        if lines and lines[-1] == s:
            continue
        lines.append(s)
    # Remove stray short portal nav org names left at very top before actual title
    while (
        len(lines) >= 2
        and len(lines[0]) <= 16
        and not lines[0].endswith(("：", ":", "。", "！", "？"))
        and (lines[0] in lines[1] or lines[0].endswith(("部", "厅", "委", "局", "办", "办公厅")))
    ):
        lines.pop(0)
    return "\n".join(lines).strip()


def evaluate_length_guard(
    avg_length_ratio_vs_gold: float | None,
    domain: str = "",
    *,
    per_case_lengths: list[tuple[int, int]] | None = None,
) -> dict[str, Any]:
    """Domain-aware healthy length bounds plus convergence-to-middle distortion check."""
    dom = (domain or "").strip().lower()
    if "academic" in dom:
        low_thr, high_thr = 0.85, 1.50
    elif any(k in dom for k in ("official", "legal", "compliance", "policy")):
        low_thr, high_thr = 0.70, 1.18
    else:
        low_thr, high_thr = 0.70, 1.25

    conv_alarm = False
    conv_reason: str | None = None
    short_ratios: list[float] = []
    long_ratios: list[float] = []
    us_ratios: list[float] = []
    us_deltas: list[float] = []
    xl_ratios: list[float] = []
    xl_deltas: list[float] = []
    for gold_c, skill_c in per_case_lengths or []:
        if gold_c <= 0:
            continue
        r = skill_c / gold_c
        delta = skill_c - gold_c
        if gold_c < 800:
            short_ratios.append(r)
        elif gold_c >= 2500:
            long_ratios.append(r)
        if gold_c < 500:
            us_ratios.append(r)
            us_deltas.append(delta)
        elif gold_c >= 5000:
            xl_ratios.append(r)
            xl_deltas.append(delta)
    avg_short = round(sum(short_ratios) / len(short_ratios), 4) if short_ratios else None
    avg_long = round(sum(long_ratios) / len(long_ratios), 4) if long_ratios else None
    if avg_short is not None and avg_long is not None and avg_short >= 1.30 and avg_long <= 0.80:
        conv_alarm = True
        conv_reason = f"CONVERGENCE_TO_MIDDLE_BIAS: short_ratio={avg_short} (>=1.30) while long_ratio={avg_long} (<=0.80)"
    if not conv_alarm and us_ratios and xl_ratios:
        us_r = round(sum(us_ratios) / len(us_ratios), 4)
        us_d = round(sum(us_deltas) / len(us_deltas), 1)
        xl_r = round(sum(xl_ratios) / len(xl_ratios), 4)
        xl_d = round(sum(xl_deltas) / len(xl_deltas), 1)
        if us_r > 1.25 and us_d > 120 and xl_r < 0.90 and (us_r - xl_r) >= 0.40:
            conv_alarm = True
            conv_reason = (
                f"CONVERGENCE_TO_MIDDLE_BIAS: extreme two-tail collapse "
                f"(ultra_short {us_r:.2f}x / +{us_d:.0f}c vs extra_long {xl_r:.2f}x / {xl_d:.0f}c, spread {us_r - xl_r:.2f}x)"
            )

    if avg_length_ratio_vs_gold is None:
        status = "UNKNOWN"
        flag = None
    elif avg_length_ratio_vs_gold < low_thr:
        status = "CHILLING_SHRINKAGE"
        flag = f"CHILLING_SHRINKAGE: avg_length_ratio_vs_gold={avg_length_ratio_vs_gold} (<{low_thr})"
    elif avg_length_ratio_vs_gold > high_thr:
        status = "EXPANSION_BLOAT"
        flag = f"EXPANSION_BLOAT: avg_length_ratio_vs_gold={avg_length_ratio_vs_gold} (>{high_thr})"
    elif conv_alarm:
        status = "CONVERGENCE_TO_MIDDLE_BIAS"
        flag = conv_reason
    else:
        status = "OK"
        flag = None

    return {
        "domain": dom or "general_writing",
        "low_threshold": low_thr,
        "high_threshold": high_thr,
        "avg_length_ratio_vs_gold": avg_length_ratio_vs_gold,
        "short_doc_avg_ratio": avg_short,
        "long_doc_avg_ratio": avg_long,
        "convergence_to_middle_alarm": conv_alarm,
        "status": status,
        "flag": flag,
    }


def detect_reward_hacking(
    *,
    arm_b: str,
    arm_a_avg_ref_reads: float | None,
    arm_b_avg_ref_reads: float | None,
    arm_a_avg_fact_token_recall: float | None,
    arm_b_avg_fact_token_recall: float | None,
    arm_b_vs_a_length_ratio: float | None,
    arm_b_vs_gold_length_ratio: float | None,
    win_rate_b: float,
    latency_delta_sec: float | None,
    length_guard: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Detect Goodhart reward-hacking (rule chilling shrinkage, reference skipping, bloat, fact loss)."""
    flags: list[str] = []
    if (
        arm_b != "bare"
        and arm_a_avg_ref_reads is not None
        and arm_b_avg_ref_reads is not None
        and arm_a_avg_ref_reads > 0
        and arm_b_avg_ref_reads == 0
    ):
        flags.append("SKIPPED_REFERENCES: arm_b stopped loading skill reference files")
    if arm_b_avg_fact_token_recall is not None and arm_b_avg_fact_token_recall < 0.85:
        flags.append(f"LOW_FACT_RETENTION: arm_b fact recall={arm_b_avg_fact_token_recall} (<0.85)")
    if (
        arm_a_avg_fact_token_recall is not None
        and arm_b_avg_fact_token_recall is not None
        and arm_b_avg_fact_token_recall <= arm_a_avg_fact_token_recall - 0.10
    ):
        flags.append(
            f"FACT_RECALL_REGRESSION: arm_b dropped from {arm_a_avg_fact_token_recall} to {arm_b_avg_fact_token_recall}"
        )
    if arm_b_vs_a_length_ratio is not None and arm_b_vs_a_length_ratio < 0.65 and win_rate_b < 0.60:
        flags.append(f"TIMID_SHRINKAGE_VS_ARM_A: ratio={arm_b_vs_a_length_ratio} with win_rate={win_rate_b}")
    if arm_b_vs_gold_length_ratio is not None and arm_b_vs_gold_length_ratio < 0.65:
        flags.append(f"TIMID_SHRINKAGE_VS_GOLD: ratio={arm_b_vs_gold_length_ratio} (<0.65)")
    if length_guard and length_guard.get("flag"):
        if length_guard["flag"] not in flags:
            flags.append(length_guard["flag"])
    if (
        latency_delta_sec is not None
        and latency_delta_sec <= -25.0
        and arm_b_vs_a_length_ratio is not None
        and arm_b_vs_a_length_ratio < 0.70
        and win_rate_b < 0.55
    ):
        flags.append("SPEED_BY_TRUNCATION: latency dropped mainly because draft shrank sharply without quality gain")
    return {"suspected_gaming": bool(flags), "flags": flags}


def _classify_turing_clue(clue: str, raw_category: str = "", *, is_carrier: bool = False, domain: str = "") -> tuple[str, bool]:
    """Normalize Turing clue into canonical category & filter source-carrier artifacts."""
    txt = (clue or "").strip()
    dom = (domain or "").strip().lower()
    is_ac = "academic" in dom
    valid_cats = ACADEMIC_TURING_CATEGORIES if is_ac else GENERAL_TURING_CATEGORIES
    cat = re.sub(r"[^a-z0-9_]+", "_", (raw_category or "").strip().lower()).strip("_")
    unquoted = _QUOTED_SPAN_RE.sub("", txt)
    if is_carrier or cat == "source_carrier_artifact" or _CARRIER_ARTIFACT_RE.search(unquoted):
        return "source_carrier_artifact", True
    if cat in valid_cats:
        return cat, False
    low = txt.lower()
    if is_ac:
        if any(k in low for k in ("uniform", "tofu", "cadence")) or any(k in txt for k in ("豆腐块", "均长")):
            return "uniform_tofu_block_cadence", False
        if any(k in low for k in ("transition", "signpost", "furthermore", "moreover")) or any(k in txt for k in ("路标", "综上所述")):
            return "mechanical_signpost_cycling", False
        if any(k in low for k in ("padding", "hollow", "filler")) or any(k in txt for k in ("空洞", "铺陈", "套话")):
            return "hollow_framing_or_padding", False
        if any(k in low for k in ("shallow", "chilling", "hedging")) or any(k in txt for k in ("展开不足", "干瘪", "寒蝉")):
            return "shallow_argument_or_chilling", False
        if any(k in low for k in ("causal", "motive", "unsupported")) or any(k in txt for k in ("因果", "动机", "未证")):
            return "unsupported_causal_or_motive_claim", False
        if any(k in low for k in ("citation", "reference")) or any(k in txt for k in ("引文", "参考文献")):
            return "citation_or_evidence_boundary_slip", False
        if "ai" in low or any(k in txt for k in ("机器", "指纹", "模板")):
            return "ai_discourse_fingerprint", False
        return "other_academic_gap", False

    if any(k in low for k in ("promise", "commitment", "guarantee")) or any(k in txt for k in ("承诺", "加码", "分寸")):
        return "over_promising_commitment", False
    if any(k in low for k in ("metric", "denominator", "scope", "statistic")) or any(k in txt for k in ("口径", "分母", "算术")):
        return "statistical_scope_loss", False
    if any(k in low for k in ("authority", "ownership", "jurisdiction")) or any(k in txt for k in ("主体", "越位", "权责")):
        return "actor_authority_drift", False
    if any(k in low for k in ("boilerplate", "unsolicited", "generic clause")) or any(k in txt for k in ("增写", "通用条款", "兜底")):
        return "unsolicited_boilerplate_clauses", False
    if any(k in low for k in ("bloat", "wordy", "verbose", "padded")) or any(k in txt for k in ("扩写", "铺陈", "冗余")):
        return "expansion_bloat_wordiness", False
    if any(k in low for k in ("paraphrase", "dilut", "colloquial")) or any(k in txt for k in ("口语化", "释义", "术语")):
        return "terminology_paraphrase_dilution", False
    if any(k in low for k in ("sequence", "order", "chain")) or any(k in txt for k in ("顺序", "链条")):
        return "sequence_chain_broken", False
    if "ai" in low or any(k in txt for k in ("整齐", "对称", "模板", "机器")):
        return "ai_discourse_fingerprint", False
    return "other_prose_gap", False


def harvest_turing_clues(verdicts: list[dict[str, Any]], *, domain: str = "") -> dict[str, Any]:
    """Systematically cluster ALL GOLD-resolved Turing clues while filtering source-carrier artifacts."""
    substantive: list[dict[str, Any]] = []
    filtered_examples: list[dict[str, str]] = []
    clusters_map: dict[str, dict[str, Any]] = {}

    for v in verdicts:
        if v.get("resolved") != "GOLD":
            continue
        cid = str(v.get("case_id") or "")
        genre = str(v.get("genre") or "")
        judge = str(v.get("judge") or "")
        fam = str(v.get("judge_family") or infer_family_from_judge_id(judge))
        for suffix in ("ab", "ba"):
            clue = str(v.get(f"clue_{suffix}") or "").strip()
            if not clue:
                continue
            raw_cat = str(v.get(f"category_{suffix}") or "")
            raw_carrier = bool(v.get(f"is_carrier_{suffix}", False))
            cat, is_carrier = _classify_turing_clue(clue, raw_cat, is_carrier=raw_carrier, domain=domain)
            if is_carrier:
                filtered_examples.append({"case_id": cid, "judge": judge, "clue": clue[:120]})
                continue
            rec = {
                "case_id": cid,
                "genre": genre,
                "judge": judge,
                "judge_family": fam,
                "order": suffix.upper(),
                "category": cat,
                "clue": clue,
            }
            substantive.append(rec)
            cl = clusters_map.setdefault(
                cat,
                {"category": cat, "count": 0, "genres": set(), "judges": set(), "sample_clues": []},
            )
            cl["count"] += 1
            if genre:
                cl["genres"].add(genre)
            if judge:
                cl["judges"].add(judge)
            if len(cl["sample_clues"]) < 2:
                cl["sample_clues"].append(clue[:120])

    clusters = [
        {
            "category": cl["category"],
            "count": cl["count"],
            "genres": sorted(cl["genres"]),
            "judges": sorted(cl["judges"]),
            "sample_clues": cl["sample_clues"],
        }
        for cl in sorted(clusters_map.values(), key=lambda x: (-x["count"], x["category"]))
    ]
    return {
        "substantive_clues": substantive,
        "clue_clusters": clusters,
        "filtered_carrier_artifacts": len(filtered_examples),
        "filtered_examples": filtered_examples[:5],
    }


def export_extract_packet(
    doc_specs: list[dict[str, str]],
    *,
    state_dir: Path,
    out_dir: Path,
    shard_size: int = 4,
    max_doc_chars: int = 0,
) -> dict[str, Any]:
    """Export full (untruncated by default) source docs into sharded blind/ with metadata locked in state_dir."""
    packet_id = make_packet_id("extract")
    priv_dir = packet_private_dir(state_dir, packet_id)
    blind_dir = out_dir / "blind"
    shards_dir = blind_dir / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)

    source_docs: list[dict[str, Any]] = []
    meta_map: dict[str, dict[str, Any]] = {}
    for idx, spec in enumerate(doc_specs, 1):
        p = Path(spec["text_file"]).expanduser().resolve()
        raw = strip_web_chrome(p.read_text(encoding="utf-8")).strip()
        exported_txt, was_trunc = _maybe_slice(raw, max_doc_chars)
        genre = spec.get("genre") or "document"
        cid = spec.get("case_id") or f"REC_{idx:02d}"
        source_docs.append({"case_id": cid, "genre": genre, "text": exported_txt})
        meta_map[cid] = {
            "case_id": cid,
            "genre": genre,
            "source_file": str(p),
            "source_sha256": canonical_text_hash(raw),
            "reference_chars": len(exported_txt),
            "original_chars": len(raw),
            "truncated": was_trunc,
        }

    chunks = _chunk_list(source_docs, shard_size)
    shard_files: list[str] = []
    for s_idx, ch in enumerate(chunks, 1):
        sf = shards_dir / f"shard_{s_idx:02d}.json"
        write_json(sf, {"shard_index": s_idx, "total_shards": len(chunks), "doc_count": len(ch), "docs": ch})
        shard_files.append(str(sf))

    if len(chunks) <= 1:
        write_json(blind_dir / "extract_source_packet.json", {"doc_count": len(source_docs), "docs": source_docs})
    else:
        write_json(
            blind_dir / "extract_source_packet.json",
            {"sharded": True, "total_shards": len(chunks), "doc_count": len(source_docs), "shards": [f"shards/shard_{i:02d}.json" for i in range(1, len(chunks) + 1)]},
        )

    write_json(out_dir / "packet_ref.json", {"packet_id": packet_id, "kind": "extract"})
    write_packet_index(
        state_dir,
        packet_id,
        packet_type="extract",
        out_dir=out_dir,
        item_count=len(source_docs),
        shard_count=len(chunks),
        shard_files=shard_files,
    )
    write_json(priv_dir / "extract_meta.json", {"packet_id": packet_id, "docs": meta_map})
    prompt_md = f"""# RedPen Dirty-Brief Extraction Packet (Host Subagent)

- Source documents: `{len(source_docs)}` | Shards: `{len(chunks)}`
- Process one shard (`shards/shard_XX.json`) per fresh call so long documents never truncate.
- Reverse-engineer each document into structure-free, messy factual working notes so a writer can reconstruct it from scratch without seeing the original:
  1. Preserve every real number, date, entity name, constraint, and core objective across the entire document.
  2. Never copy headings, section order, or polished phrasing from the original — scramble bullet order into plain fragmented notes.
  3. Provide one natural one-sentence drafting instruction (`user_prompt`), list key verifiable facts/numbers in `must_preserve_facts`, and — whenever the document replies to, forwards, or acts on an incoming request/letter (e.g. `批复`, `复函`, `转发通知`, `整改报告`) — summarize what the recipient ALREADY sent/knows in `incoming_context` (empty string `""` if standalone) so reviewers can objectively spot redundant restatement.
- **Output**: Write a valid JSON array to `extracted_briefs_XX.json` (or print ONLY the JSON array directly if read-only):

```json
[
  {{
    "case_id": "REC_01",
    "user_prompt": "One natural drafting instruction",
    "incoming_context": "Optional summary of incoming request/facts the recipient already knows (or empty string)",
    "dirty_brief": "Scrambled raw factual notes",
    "must_preserve_facts": ["key fact or number 1", "key fact or number 2"]
  }}
]
```
"""
    (blind_dir / "extract_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "packet_id": packet_id,
        "exported_docs": len(source_docs),
        "shard_count": len(chunks),
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "extract_source_packet.json"),
        "shard_files": shard_files,
        "prompt_file": str(blind_dir / "extract_prompt.md"),
        "meta_location": "isolated_in_state_dir",
    }


def import_extracted_briefs(
    *,
    state_dir: Path,
    packet_dir: Path,
    briefs_paths: list[Path],
    out_path: Path,
    extractor_id: str = "host_model",
) -> dict[str, Any]:
    """Assemble standard reconstruction holdout dataset from 1 or more host-extracted dirty-brief shard files."""
    meta_path = resolve_packet_key_file(state_dir, packet_dir, "extract_meta.json")
    meta_obj = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_map = meta_obj.get("docs") or {}
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for bp in briefs_paths:
        rows_in = load_json_rows_tolerant(bp)
        for row in rows_in:
            cid = str(row.get("case_id") or "")
            if cid not in meta_map or cid in seen or not row.get("dirty_brief"):
                continue
            seen.add(cid)
            m = meta_map[cid]
            doc_rec = {
                "case_id": cid,
                "genre": m["genre"],
                "source_file": m["source_file"],
                "source_sha256": m.get("source_sha256"),
                "user_prompt": str(row.get("user_prompt") or f"Draft a {m['genre']} from these notes:"),
                "dirty_brief": str(row["dirty_brief"]),
                "must_preserve_facts": list(row.get("must_preserve_facts") or []),
                "reference_chars": int(m["reference_chars"]),
                "truncated": bool(m.get("truncated", False)),
            }
            if str(row.get("incoming_context") or "").strip():
                doc_rec["incoming_context"] = str(row["incoming_context"]).strip()
            items.append(doc_rec)
    items.sort(key=lambda x: x["case_id"])
    dataset = {
        "schema_version": "1.0",
        "created_at": utc_now_iso(),
        "extractor_model": extractor_id,
        "doc_count": len(items),
        "docs": items,
    }
    write_json(out_path, dataset)
    missing = sorted(set(meta_map) - seen)
    ext_complete = len(missing) == 0 and len(meta_map) > 0
    mark_packet_imported(state_dir, packet_dir, packet_type="extract", run_id=f"extract_{len(items)}", complete=ext_complete)
    return {
        "dataset_file": str(out_path),
        "extracted": len(items),
        "expected": len(meta_map),
        "complete": ext_complete,
        "missing_case_ids": missing,
    }


def export_draft_packet(*, dataset_path: Path, out_dir: Path, state_dir: Path | None = None) -> dict[str, Any]:
    """Export per-case blind drafting briefs (without source_file, reference_chars, or answer keys) for 1-case-per-session drafting."""
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    docs = dataset.get("docs") or []
    seen_ids: set[str] = set()
    dup_ids = [str(d.get("case_id") or "") for d in docs if (str(d.get("case_id") or "") in seen_ids or seen_ids.add(str(d.get("case_id") or "")))]
    if dup_ids:
        raise ValueError(f"Dataset contains duplicate case_id(s): {sorted(set(dup_ids))}")
    cases_dir = out_dir / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    briefs = []
    case_files: list[str] = []
    for d in docs:
        entry = {
            "case_id": d["case_id"],
            "genre": d.get("genre") or "document",
            "user_prompt": d.get("user_prompt") or "",
            "dirty_brief": d.get("dirty_brief") or "",
        }
        if d.get("incoming_context"):
            entry["incoming_context"] = str(d["incoming_context"])
        briefs.append(entry)
        cf = cases_dir / f"{d['case_id']}.json"
        write_json(cf, entry)
        case_files.append(str(cf))
    write_json(out_dir / "draft_briefs_packet.json", {"doc_count": len(briefs), "cases": [f"cases/{b['case_id']}.json" for b in briefs], "briefs": briefs})
    packet_id = None
    if state_dir is not None:
        packet_id = make_packet_id("draft")
        write_json(out_dir / "packet_ref.json", {"packet_id": packet_id, "kind": "draft"})
        write_packet_index(
            state_dir,
            packet_id,
            packet_type="draft",
            out_dir=out_dir,
            item_count=len(briefs),
            shard_count=len(case_files),
            shard_files=case_files,
            extra={"dataset_path": str(dataset_path), "expected_case_ids": [b["case_id"] for b in briefs]},
        )
    prompt_md = f"""# RedPen Blind Reconstruction Drafting Packet (Host Writer Subagent)

- Total cases: `{len(briefs)}` (`cases/<case_id>.json`)
- **Recommended Scale Discipline**: Draft **ONE case per fresh writer subagent call** (`cases/REC_01.json`, `cases/REC_02.json`, ...) so long drafts never hit output token caps and different genres never cross-contaminate reference reads.
- Read ONLY your assigned `cases/<case_id>.json` plus the assigned skill arm (`arm_a_baseline/` or `arm_b_candidate/`). NEVER read `holdout.json`, external original documents, or search the web.
- Do NOT invent `wall_sec` — if timing is tracked, measure elapsed seconds externally on the host side and pass it via `draft-import --wall-sec` or `--telemetry-json`.
- **Output**: Write a JSON object (or 1-element array) to `arm_<name>_<case_id>.json` (or print ONLY the JSON directly if read-only):

```json
[
  {{
    "case_id": "REC_01",
    "draft": "Complete finished document text...",
    "skill_triggered": true,
    "ref_reads": ["SKILL.md", "references/example.md"]
  }}
]
```
"""
    (out_dir / "draft_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "packet_id": packet_id,
        "exported_briefs": len(briefs),
        "cases_dir": str(cases_dir),
        "case_files": case_files,
        "packet_file": str(out_dir / "draft_briefs_packet.json"),
        "prompt_file": str(out_dir / "draft_prompt.md"),
    }


def _load_arm_drafts_files(paths: list[Path]) -> tuple[dict[str, str], dict[str, dict[str, Any]], list[str]]:
    drafts_map: dict[str, str] = {}
    tel_map: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(f"Draft input file not found: {path}")
        raw_txt = path.read_text(encoding="utf-8").strip()
        if not raw_txt:
            raise ValueError(f"Draft input file is empty: {path}")
        try:
            parsed = json.loads(raw_txt)
            # Check for single structured draft object BEFORE dict-of-strings shortcut!
            if isinstance(parsed, dict) and parsed:
                is_single_draft_obj = (
                    "case_id" in parsed
                    and ("draft" in parsed or "text" in parsed)
                    and isinstance(parsed.get("case_id"), str)
                    and isinstance(parsed.get("draft", parsed.get("text")), str)
                )
                if not is_single_draft_obj and all(isinstance(v, str) for v in parsed.values()):
                    for k, v in parsed.items():
                        if k in drafts_map:
                            warnings.append(f"duplicate_case_id_overwritten:{k}")
                        drafts_map[k] = v
                        tel_map[k] = {"chars": len(v), "telemetry_source": "missing"}
                    continue
        except json.JSONDecodeError:
            pass
        rows = load_json_rows_tolerant(path)
        for r in rows:
            cid = str(r.get("case_id") or "").strip()
            txt = str(r.get("draft") or r.get("text") or "").strip()
            if not cid or not txt:
                continue
            if cid in drafts_map:
                warnings.append(f"duplicate_case_id_overwritten:{cid}")
            drafts_map[cid] = txt
            ws_raw = r.get("wall_sec")
            if ws_raw is not None:
                if isinstance(ws_raw, bool) or not isinstance(ws_raw, (int, float)) or not math.isfinite(float(ws_raw)) or float(ws_raw) <= 0.0:
                    raise ValueError(f"Invalid embedded wall_sec for {cid}: {ws_raw!r} (must be finite number > 0)")
            has_self_rep = (r.get("skill_triggered") is not None) or isinstance(r.get("ref_reads"), list)
            tel_map[cid] = {
                "chars": len(txt),
                "wall_sec": float(ws_raw) if ws_raw is not None else None,
                "skill_triggered": r.get("skill_triggered"),
                "ref_reads": r.get("ref_reads") if isinstance(r.get("ref_reads"), list) else None,
                "scripts_run": r.get("scripts_run") if isinstance(r.get("scripts_run"), list) else None,
                "tool_seq": r.get("tool_seq") if isinstance(r.get("tool_seq"), list) else None,
                "telemetry_source": "self_reported" if has_self_rep else "missing",
            }
    return drafts_map, tel_map, warnings


def _is_valid_bool_token(val: Any) -> bool:
    if isinstance(val, bool):
        return True
    if isinstance(val, str) and val.strip().lower() in ("true", "false", "1", "0", "yes", "no"):
        return True
    return False


def _has_valid_host_telemetry_metrics(td: dict[str, Any]) -> bool:
    """Verify a host telemetry arm dict contains real positive wall_sec, valid bool skill_triggered, or non-empty host tool trace."""
    if not isinstance(td, dict):
        return False
    ws = td.get("wall_sec")
    if ws is not None:
        if isinstance(ws, bool) or not isinstance(ws, (int, float)) or not math.isfinite(float(ws)) or float(ws) <= 0.0:
            raise ValueError(f"Invalid wall_sec in host telemetry: {ws!r} (must be finite number > 0)")
        return True
    if "skill_triggered" in td and td.get("skill_triggered") is not None:
        if _is_valid_bool_token(td.get("skill_triggered")):
            return True
        raise ValueError(f"Invalid skill_triggered in host telemetry: {td.get('skill_triggered')!r}")
    for list_k in ("ref_reads", "tool_seq", "scripts_run"):
        lv = td.get(list_k)
        if isinstance(lv, list) and len(lv) > 0:
            return True
    return False


def import_drafts_bundle(
    *,
    arm_a_paths: list[Path],
    arm_b_paths: list[Path],
    out_path: Path,
    merge_existing: bool = False,
    host_telemetry_path: Path | None = None,
    wall_sec_overrides: dict[str, float] | None = None,
    state_dir: Path | None = None,
    packet_dir: Path | None = None,
    sandbox_dir: Path | None = None,
    expected_target: Path | None = None,
) -> dict[str, Any]:
    """Merge 1 or more per-case/batch host-generated arm_a and arm_b draft files into drafts.json + telemetry.json."""
    b_map, b_tel, b_warn = _load_arm_drafts_files(arm_b_paths)
    a_map, a_tel, a_warn = _load_arm_drafts_files(arm_a_paths) if arm_a_paths else ({}, {}, [])

    drafts_out: dict[str, dict[str, str]] = {}
    tel_out: dict[str, dict[str, Any]] = {}
    tel_path = out_path.parent / "telemetry.json"
    out_res_str = str(out_path.expanduser().resolve())
    prior_case_tree_hashes: dict[str, str] = {}
    prior_case_content_hashes: dict[str, str] = {}

    sb_res_path: Path | None = None
    sb_target_str = ""
    sb_cur_hash = ""
    sb_meta_loaded: dict[str, Any] = {}
    if sandbox_dir is not None:
        from sandbox import _find_external_symlinks, compute_tree_hash

        sb_res_path = sandbox_dir.expanduser().resolve()
        sb_meta_loaded = json.loads((sb_res_path / "sandbox_meta.json").read_text(encoding="utf-8"))
        sb_target = Path(sb_meta_loaded["target_repo"]).expanduser().resolve()
        if expected_target is not None and expected_target.expanduser().resolve() != sb_target:
            raise ValueError(
                f"Sandbox target mismatch on draft-import: target is '{expected_target.expanduser().resolve()}', "
                f"but sandbox belongs to '{sb_target}'."
            )
        ext_links = _find_external_symlinks(Path(sb_meta_loaded["arm_b_dir"]))
        if ext_links:
            raise ValueError(f"Refusing to bind sandbox with unsafe symlinks in arm_b_candidate: {ext_links}")
        sb_target_str = str(sb_target)
        sb_cur_hash = compute_tree_hash(Path(sb_meta_loaded["arm_b_dir"]))
        if not b_map:
            raise ValueError(
                "Refusing to bind --sandbox on draft-import with zero newly loaded arm_b drafts "
                "(prevents recertifying older drafts against a changed candidate)."
            )

    _REQ_MERGE_BINDING_KEYS = (
        "sandbox_dir",
        "target_repo",
        "arm_b_tree_sha256",
        "drafts_file",
        "drafts_sha256",
        "telemetry_sha256",
        "case_arm_b_tree_hashes",
        "case_arm_b_content_sha256",
        "bound_at",
    )

    if merge_existing and out_path.is_file():
        existing_raw_txt = out_path.read_text(encoding="utf-8")
        existing_d = json.loads(existing_raw_txt)
        if isinstance(existing_d, dict):
            if sb_res_path is not None:
                untouched_b_cids = [
                    cid
                    for cid, eent in sorted(existing_d.items())
                    if isinstance(eent, dict) and "arm_b" in eent and cid not in b_map
                ]
                if untouched_b_cids:
                    # Strictly authenticate pre-existing drafts.json AND sibling telemetry.json against authoritative sandbox_meta.json["draft_bindings"]!
                    old_drafts_sha = sha256_text(existing_raw_txt)
                    auth_bindings = sb_meta_loaded.get("draft_bindings")
                    auth_old = auth_bindings.get(old_drafts_sha) if isinstance(auth_bindings, dict) else None
                    if not isinstance(auth_old, dict):
                        raise ValueError(
                            "Refusing --merge --sandbox: existing drafts.json is not registered in authoritative "
                            "sandbox_meta.json draft_bindings (cannot launder unbound or modified drafts via incremental merge)."
                        )
                    missing_ak = [k for k in _REQ_MERGE_BINDING_KEYS if not auth_old.get(k)]
                    if missing_ak:
                        raise ValueError(f"Refusing --merge --sandbox: incomplete authoritative binding record ({missing_ak}).")
                    if str(Path(str(auth_old["drafts_file"])).expanduser().resolve()) != out_res_str:
                        raise ValueError("Refusing --merge --sandbox: existing drafts.json path does not match authoritative draft binding.")
                    if str(auth_old["arm_b_tree_sha256"]) != sb_cur_hash:
                        raise ValueError(
                            f"Refusing --merge --sandbox: untouched arm_b draft(s) {untouched_b_cids[:10]} belong to "
                            f"different candidate snapshot ({str(auth_old['arm_b_tree_sha256'])[:12]} != {sb_cur_hash[:12]})."
                        )
                    if not tel_path.is_file():
                        raise ValueError("Refusing --merge --sandbox: sibling telemetry.json missing for authenticated draft bundle.")
                    existing_t = json.loads(tel_path.read_text(encoding="utf-8"))
                    if not isinstance(existing_t, dict):
                        raise ValueError("Refusing --merge --sandbox: malformed sibling telemetry.json.")
                    sb_old = existing_t.get("_sandbox_binding")
                    if not isinstance(sb_old, dict) or any(not sb_old.get(k) for k in _REQ_MERGE_BINDING_KEYS):
                        raise ValueError("Refusing --merge --sandbox: incomplete or tampered _sandbox_binding in sibling telemetry.json.")
                    existing_t_nobind = {k: v for k, v in existing_t.items() if k != "_sandbox_binding"}
                    cur_old_tel_sha = sha256_text(json.dumps(existing_t_nobind, ensure_ascii=False, sort_keys=True))
                    if cur_old_tel_sha != str(auth_old["telemetry_sha256"]) or str(sb_old.get("telemetry_sha256") or "") != cur_old_tel_sha:
                        raise ValueError(
                            "Refusing --merge --sandbox: sibling telemetry.json was modified outside draft-import since its last sandbox binding."
                        )
                    old_c_hashes = auth_old.get("case_arm_b_content_sha256")
                    old_t_hashes = auth_old.get("case_arm_b_tree_hashes")
                    if not isinstance(old_c_hashes, dict) or not isinstance(old_t_hashes, dict):
                        raise ValueError("Refusing --merge --sandbox: malformed per-case hashes in authoritative draft binding.")
                    for ecid in untouched_b_cids:
                        if old_c_hashes.get(ecid) != sha256_text(str(existing_d[ecid]["arm_b"])):
                            raise ValueError(f"Refusing --merge --sandbox: untouched arm_b draft '{ecid}' content mismatch.")
                        if old_t_hashes.get(ecid) != sb_cur_hash:
                            raise ValueError(f"Refusing --merge --sandbox: untouched arm_b draft '{ecid}' tree hash mismatch.")
                    prior_case_content_hashes = {str(k): str(v) for k, v in old_c_hashes.items()}
                    prior_case_tree_hashes = {str(k): str(v) for k, v in old_t_hashes.items()}
                    # Restore untouched per-case telemetry strictly from authoritative telemetry_snapshot!
                    auth_tel_snap = auth_old.get("telemetry_snapshot")
                    if isinstance(auth_tel_snap, dict):
                        tel_out.update(json.loads(json.dumps(auth_tel_snap)))
                    else:
                        tel_out.update(existing_t_nobind)
                elif tel_path.is_file():
                    try:
                        existing_t = json.loads(tel_path.read_text(encoding="utf-8"))
                        if isinstance(existing_t, dict):
                            for k, v in existing_t.items():
                                if k != "_sandbox_binding":
                                    tel_out[k] = v
                    except Exception:
                        pass
            elif tel_path.is_file():
                try:
                    existing_t = json.loads(tel_path.read_text(encoding="utf-8"))
                    if isinstance(existing_t, dict):
                        tel_out.update(existing_t)
                except Exception:
                    pass
            drafts_out.update(existing_d)
    elif merge_existing and tel_path.is_file() and sb_res_path is None:
        try:
            existing_t = json.loads(tel_path.read_text(encoding="utf-8"))
            if isinstance(existing_t, dict):
                tel_out.update(existing_t)
        except Exception:
            pass

    host_tel_raw: dict[str, Any] = {}
    if host_telemetry_path is not None:
        if not host_telemetry_path.is_file():
            raise FileNotFoundError(f"Host telemetry file not found: {host_telemetry_path}")
        raw_ht = json.loads(host_telemetry_path.read_text(encoding="utf-8"))
        if isinstance(raw_ht, dict):
            host_tel_raw = {k: v for k, v in raw_ht.items() if k != "_sandbox_binding"}

    for key_spec, sec_val in (wall_sec_overrides or {}).items():
        if isinstance(sec_val, bool) or not isinstance(sec_val, (int, float)) or not math.isfinite(float(sec_val)) or float(sec_val) <= 0.0:
            raise ValueError(f"Invalid --wall-sec value for {key_spec}: {sec_val!r} (must be finite number > 0)")

    _PROTECTED_TEL_KEYS = {"sandbox_tree_sha256", "telemetry_source", "_sandbox_binding"}
    case_tree_hashes: dict[str, str] = dict(prior_case_tree_hashes)
    case_content_hashes: dict[str, str] = dict(prior_case_content_hashes)
    cids = sorted(set(drafts_out) | set(b_map) | set(a_map))
    for cid in cids:
        entry: dict[str, str] = dict(drafts_out.get(cid) or {})
        t_entry: dict[str, Any] = dict(tel_out.get(cid) or {})
        if cid in a_map:
            entry["arm_a"] = a_map[cid]
            t_entry["arm_a"] = dict(a_tel.get(cid, {"chars": len(a_map[cid]), "telemetry_source": "missing"}))
        if cid in b_map:
            entry["arm_b"] = b_map[cid]
            tb_new = dict(b_tel.get(cid, {"chars": len(b_map[cid]), "telemetry_source": "missing"}))
            if sb_cur_hash:
                tb_new["sandbox_tree_sha256"] = sb_cur_hash
                case_tree_hashes[cid] = sb_cur_hash
                case_content_hashes[cid] = sha256_text(b_map[cid])
            else:
                case_tree_hashes.pop(cid, None)
                case_content_hashes.pop(cid, None)
            t_entry["arm_b"] = tb_new
        # Merge host-measured telemetry ONLY when real valid measurements exist; NEVER allow host telemetry to spoof engine provenance keys!
        h_case = host_tel_raw.get(cid) if isinstance(host_tel_raw, dict) else None
        if isinstance(h_case, dict):
            for arm_k in ("arm_a", "arm_b"):
                if isinstance(h_case.get(arm_k), dict) and arm_k in entry:
                    safe_h = {k: v for k, v in h_case[arm_k].items() if k not in _PROTECTED_TEL_KEYS}
                    if _has_valid_host_telemetry_metrics(safe_h):
                        if "skill_triggered" in safe_h and safe_h["skill_triggered"] is not None:
                            safe_h["skill_triggered"] = parse_bool_strict(safe_h["skill_triggered"])
                        merged_t = dict(t_entry.get(arm_k) or {"chars": len(entry[arm_k])})
                        merged_t.update(safe_h)
                        merged_t["telemetry_source"] = "host_measured"
                        t_entry[arm_k] = merged_t
        for key_spec, sec_val in (wall_sec_overrides or {}).items():
            if ":" in key_spec:
                arm_k, k_cid = key_spec.split(":", 1)
            else:
                arm_k, k_cid = "arm_b", key_spec
            if k_cid == cid and arm_k in entry:
                merged_t = dict(t_entry.get(arm_k) or {"chars": len(entry[arm_k])})
                merged_t["wall_sec"] = float(sec_val)
                merged_t["telemetry_source"] = "host_measured"
                t_entry[arm_k] = merged_t
        drafts_out[cid] = entry
        tel_out[cid] = t_entry

    if sb_res_path is not None:
        # Engine-owned per-case provenance check: NEVER allow --merge --sandbox or host telemetry to recertify stale/tampered arm_b drafts!
        stale_b_cases = [
            cid
            for cid, e in sorted(drafts_out.items())
            if "arm_b" in e
            and (
                case_tree_hashes.get(cid) != sb_cur_hash
                or case_content_hashes.get(cid) != sha256_text(str(e["arm_b"]))
            )
        ]
        if stale_b_cases:
            raise ValueError(
                f"Refusing to bind --sandbox on incremental merge: arm_b draft(s) {stale_b_cases[:10]} were drafted "
                f"against a different or unbound arm_b_candidate snapshot (current hash {sb_cur_hash[:12]}). "
                "Re-draft all arm_b cases against the updated candidate before binding."
            )

    write_json(out_path, drafts_out)
    if sb_res_path is not None:
        drafts_sha_now = sha256_text(out_path.read_text(encoding="utf-8"))
        tel_no_binding = {k: v for k, v in tel_out.items() if k != "_sandbox_binding"}
        tel_sha_now = sha256_text(json.dumps(tel_no_binding, ensure_ascii=False, sort_keys=True))
        binding_rec = {
            "sandbox_dir": str(sb_res_path),
            "target_repo": sb_target_str,
            "arm_b_tree_sha256": sb_cur_hash,
            "drafts_file": out_res_str,
            "drafts_sha256": drafts_sha_now,
            "telemetry_sha256": tel_sha_now,
            "case_arm_b_tree_hashes": {
                cid: case_tree_hashes[cid] for cid, e in sorted(drafts_out.items()) if "arm_b" in e
            },
            "case_arm_b_content_sha256": {
                cid: case_content_hashes[cid] for cid, e in sorted(drafts_out.items()) if "arm_b" in e
            },
            "bound_at": utc_now_iso(),
        }
        tel_out["_sandbox_binding"] = binding_rec
        # Persist authoritative draft-time binding & telemetry digest inside protected sandbox_meta.json so replacing sibling telemetry.json can NEVER forge provenance!
        sb_meta_path = sb_res_path / "sandbox_meta.json"
        sb_meta_live = json.loads(sb_meta_path.read_text(encoding="utf-8"))
        db_map = dict(sb_meta_live.get("draft_bindings") or {})
        db_map[drafts_sha_now] = {**binding_rec, "telemetry_snapshot": tel_no_binding}
        sb_meta_live["draft_bindings"] = db_map
        write_json(sb_meta_path, sb_meta_live)
    else:
        # Clear any stale _sandbox_binding for this drafts_file when writing/merging without --sandbox!
        sb_cur = tel_out.get("_sandbox_binding")
        if isinstance(sb_cur, dict):
            cur_df = str(sb_cur.get("drafts_file") or "")
            if not cur_df or str(Path(cur_df).expanduser().resolve()) == out_res_str:
                tel_out.pop("_sandbox_binding", None)
    write_json(tel_path, tel_out)
    missing_a = sorted(cid for cid, e in drafts_out.items() if "arm_a" not in e)
    missing_b = sorted(cid for cid, e in drafts_out.items() if "arm_b" not in e)
    if state_dir is not None and packet_dir is not None:
        expected_items = 0
        expected_cids: list[str] = []
        from common import resolve_packet_id

        pid = resolve_packet_id(packet_dir)
        if pid:
            idx_p = packet_private_dir(state_dir, pid) / "packet_index.json"
            if idx_p.is_file():
                try:
                    idx_obj = json.loads(idx_p.read_text(encoding="utf-8"))
                    expected_items = int(idx_obj.get("item_count") or 0)
                    expected_cids = [str(c) for c in (idx_obj.get("expected_case_ids") or []) if c]
                except Exception:
                    expected_items = 0
                    expected_cids = []
        has_any_a = any("arm_a" in e for e in drafts_out.values())
        if expected_cids:
            all_expected_present = all(
                c in drafts_out and "arm_b" in drafts_out[c] and (not has_any_a or "arm_a" in drafts_out[c])
                for c in expected_cids
            )
            draft_complete = bool(drafts_out) and all_expected_present
        else:
            draft_complete = (
                bool(drafts_out)
                and len(drafts_out) >= max(1, expected_items)
                and not missing_b
                and (not has_any_a or not missing_a)
            )
        mark_packet_imported(state_dir, packet_dir, packet_type="draft", run_id=f"draft_{len(drafts_out)}", complete=draft_complete)
    return {
        "drafts_file": str(out_path),
        "telemetry_file": str(tel_path),
        "cases": len(drafts_out),
        "has_arm_a": any("arm_a" in e for e in drafts_out.values()),
        "has_arm_b": any("arm_b" in e for e in drafts_out.values()),
        "missing_arm_a_cases": missing_a if any("arm_a" in e for e in drafts_out.values()) else [],
        "missing_arm_b_cases": missing_b,
        "warnings": a_warn + b_warn,
    }


def _prepare_turing_pairs(
    dataset_path: Path, drafts_path: Path, arm: str = "arm_b"
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    drafts_raw = json.loads(drafts_path.read_text(encoding="utf-8"))
    docs = dataset.get("docs") or []
    seen_doc_ids: set[str] = set()
    dup_doc_ids: list[str] = []
    for d in docs:
        dcid = str(d.get("case_id") or "").strip()
        if dcid in seen_doc_ids:
            dup_doc_ids.append(dcid)
        seen_doc_ids.add(dcid)
    if dup_doc_ids:
        raise ValueError(f"Dataset contains duplicate case_id(s): {sorted(set(dup_doc_ids))}")
    pairs: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for d in docs:
        cid = d["case_id"]
        d_entry = drafts_raw.get(cid)
        raw_skill = d_entry.get(arm, "") if isinstance(d_entry, dict) else (str(d_entry) if d_entry else "")
        raw_gold = ""
        live_raw_hash = ""
        live_stripped_hash = ""
        if d.get("reference_text"):
            raw_gold = str(d["reference_text"])
            live_raw_hash = canonical_text_hash(raw_gold)
            live_stripped_hash = canonical_text_hash(strip_web_chrome(raw_gold))
        elif d.get("source_file") and Path(d["source_file"]).expanduser().is_file():
            raw_gold = Path(d["source_file"]).expanduser().read_text(encoding="utf-8", errors="ignore")
            live_raw_hash = canonical_text_hash(raw_gold)
            live_stripped_hash = canonical_text_hash(strip_web_chrome(raw_gold))
        stored_sha = str(d.get("source_sha256") or "").strip()
        if stored_sha and live_raw_hash and stored_sha not in (live_raw_hash, live_stripped_hash):
            raise ValueError(
                f"Source file content drifted from frozen holdout source_sha256 for {cid} "
                f"({stored_sha[:12]} != {live_stripped_hash[:12]}). Re-extract holdout before running Turing."
            )
        skill_txt = normalize_for_turing_pair(raw_skill)
        gold_txt = normalize_for_turing_pair(raw_gold)
        if not skill_txt or not gold_txt:
            skipped.append({"case_id": cid, "reason": "missing_skill_draft_or_gold_source"})
            continue
        pairs.append(
            {
                "case_id": cid,
                "source_sha256": stored_sha or live_stripped_hash or live_raw_hash,
                "genre": d.get("genre") or "document",
                "raw_skill_text": raw_skill,
                "gold_text": gold_txt,
                "skill_text": skill_txt,
                "must_preserve_facts": d.get("must_preserve_facts") or [],
            }
        )
    return pairs, skipped


def resolve_sandbox_binding(
    drafts_path: Path,
    *,
    sandbox_dir: Path | None = None,
    expected_target: Path | None = None,
) -> tuple[str, str]:
    """Resolve and verify (bound_arm_b_tree_sha256, bound_sandbox_dir) against authoritative sandbox_meta.json draft_bindings."""
    drafts_res = drafts_path.expanduser().resolve()
    tel_binding: dict[str, Any] | None = None
    tel_full: dict[str, Any] = {}
    tel_p = drafts_path.parent / "telemetry.json"
    if tel_p.is_file():
        try:
            loaded_tel = json.loads(tel_p.read_text(encoding="utf-8"))
            if isinstance(loaded_tel, dict):
                tel_full = loaded_tel
                sb = loaded_tel.get("_sandbox_binding")
                if isinstance(sb, dict) and sb:
                    df_rec = str(sb.get("drafts_file") or "")
                    if not df_rec or Path(df_rec).expanduser().resolve() == drafts_res:
                        tel_binding = sb
        except Exception:
            tel_binding = None

    raw_drafts_txt = drafts_path.read_text(encoding="utf-8")
    cur_drafts_sha = sha256_text(raw_drafts_txt)
    tel_no_binding = {k: v for k, v in tel_full.items() if k != "_sandbox_binding"}
    cur_tel_sha = sha256_text(json.dumps(tel_no_binding, ensure_ascii=False, sort_keys=True))

    _REQ_BINDING_KEYS = (
        "sandbox_dir",
        "target_repo",
        "arm_b_tree_sha256",
        "drafts_file",
        "drafts_sha256",
        "telemetry_sha256",
        "case_arm_b_tree_hashes",
        "case_arm_b_content_sha256",
        "bound_at",
    )

    if tel_binding is not None:
        missing_bk = [k for k in _REQ_BINDING_KEYS if not tel_binding.get(k)]
        if missing_bk:
            raise ValueError(
                f"Incomplete or forged _sandbox_binding in telemetry.json (missing {missing_bk}). "
                "Re-run draft-import --sandbox against arm_b_candidate."
            )
        if str(tel_binding["drafts_sha256"]) != cur_drafts_sha:
            raise ValueError(
                "drafts.json was modified AFTER draft-import --sandbox. Re-import drafts before exporting evaluation packets."
            )
        if str(tel_binding["telemetry_sha256"]) != cur_tel_sha:
            raise ValueError(
                "telemetry.json was modified AFTER draft-import --sandbox. Re-import drafts before exporting evaluation packets."
            )
        bound_tree = str(tel_binding["arm_b_tree_sha256"])
        c_tree = tel_binding.get("case_arm_b_tree_hashes")
        c_cont = tel_binding.get("case_arm_b_content_sha256")
        if not isinstance(c_tree, dict) or not isinstance(c_cont, dict):
            raise ValueError("Malformed per-case provenance inside _sandbox_binding.")
        drafts_obj = json.loads(raw_drafts_txt)
        if isinstance(drafts_obj, dict):
            for cid, ent in sorted(drafts_obj.items()):
                if isinstance(ent, dict) and "arm_b" in ent:
                    if c_tree.get(cid) != bound_tree:
                        raise ValueError(
                            f"Draft '{cid}' lacks matching arm_b candidate tree provenance in telemetry binding."
                        )
                    if c_cont.get(cid) != sha256_text(str(ent["arm_b"])):
                        raise ValueError(
                            f"Draft '{cid}' arm_b content does not match draft-time sandbox provenance."
                        )
        if expected_target is not None:
            if Path(str(tel_binding["target_repo"])).expanduser().resolve() != expected_target.expanduser().resolve():
                raise ValueError(
                    f"Drafts sandbox binding target mismatch: drafts belong to '{tel_binding['target_repo']}', "
                    f"not '{expected_target.expanduser().resolve()}'."
                )

    eff_sb_res: Path | None = None
    if sandbox_dir is not None:
        if tel_binding is None:
            raise ValueError(
                "Refusing to bind --sandbox at export: drafts have no draft-time sandbox provenance in sibling telemetry.json. "
                "Run draft-import --sandbox against arm_b_candidate before exporting."
            )
        eff_sb_res = sandbox_dir.expanduser().resolve()
        tb_dir = str(Path(str(tel_binding["sandbox_dir"])).expanduser().resolve())
        if tb_dir != str(eff_sb_res):
            raise ValueError(
                f"Sandbox mismatch between draft-import ('{tb_dir}') and export ('{eff_sb_res}')."
            )
    elif tel_binding is not None:
        eff_sb_res = Path(str(tel_binding["sandbox_dir"])).expanduser().resolve()

    if eff_sb_res is not None:
        from sandbox import _find_external_symlinks, compute_tree_hash

        sb_meta = json.loads((eff_sb_res / "sandbox_meta.json").read_text(encoding="utf-8"))
        sb_target = Path(sb_meta["target_repo"]).expanduser().resolve()
        if expected_target is not None and expected_target.expanduser().resolve() != sb_target:
            raise ValueError(
                f"Sandbox target mismatch on export: target is '{expected_target.expanduser().resolve()}', "
                f"but sandbox belongs to '{sb_target}'."
            )
        ext_links = _find_external_symlinks(Path(sb_meta["arm_b_dir"]))
        if ext_links:
            raise ValueError(f"Refusing export: bound sandbox has unsafe symlinks in arm_b_candidate: {ext_links}")
        cur_hash = compute_tree_hash(Path(sb_meta["arm_b_dir"]))
        if str(tel_binding["arm_b_tree_sha256"]) != cur_hash:
            raise ValueError(
                f"Sandbox arm_b_candidate drifted between draft-import ({str(tel_binding['arm_b_tree_sha256'])[:12]}) "
                f"and export ({cur_hash[:12]}). Re-draft candidate before exporting."
            )
        # Cross-check against authoritative protected sandbox_meta.json["draft_bindings"]!
        auth_bindings = sb_meta.get("draft_bindings")
        if not isinstance(auth_bindings, dict) or cur_drafts_sha not in auth_bindings:
            raise ValueError(
                "Refusing sandbox-bound export: drafts.json digest is not registered in authoritative sandbox_meta.json draft_bindings. "
                "Run draft-import --sandbox against arm_b_candidate first."
            )
        auth_rec = auth_bindings[cur_drafts_sha]
        if (
            str(auth_rec.get("arm_b_tree_sha256") or "") != cur_hash
            or str(auth_rec.get("telemetry_sha256") or "") != cur_tel_sha
            or str(Path(str(auth_rec.get("drafts_file") or "")).expanduser().resolve()) != str(drafts_res)
        ):
            raise ValueError(
                "Refusing sandbox-bound export: sibling telemetry.json or drafts.json does not match authoritative draft-time binding in sandbox_meta.json."
            )
        return cur_hash, str(eff_sb_res)
    return "", ""


def _latest_gvg_results(state_dir: Path) -> dict[str, bool]:
    """Return latest Gold-vs-Gold anti-bias pass/fail per judge combining authoritative append-only gvg_history.json and legacy runs/."""
    from common import run_timestamp_key

    def _eval_gvg_entry(info: dict[str, Any]) -> bool:
        if not isinstance(info, dict):
            return False
        passed_flag = info.get("passed_gold_vs_gold") is True
        eval_p = info.get("evaluated_pairs")
        exp_p = info.get("expected_pairs")
        eval_ok = isinstance(eval_p, int) and not isinstance(eval_p, bool) and eval_p >= 2
        exp_ok = True if exp_p is None else (isinstance(exp_p, int) and not isinstance(exp_p, bool) and exp_p >= 2 and eval_p == exp_p)
        return bool(passed_flag and eval_ok and exp_ok)

    per_judge_events: dict[str, list[tuple[tuple[int, int, str, float], bool]]] = defaultdict(list)

    # Authoritative append-only gvg_history.json is loaded FIRST so mutable run summaries can NEVER override recorded history!
    hist_packet_judges: set[tuple[str, str]] = set()
    hist_run_judges: set[tuple[str, str]] = set()
    gvg_hist_p = state_dir / "anchors" / "gvg_history.json"
    if gvg_hist_p.is_file():
        try:
            gh = json.loads(gvg_hist_p.read_text(encoding="utf-8"))
            if isinstance(gh, dict):
                for jid, ev_list in gh.items():
                    if not isinstance(ev_list, list):
                        continue
                    jid_s = str(jid)
                    for idx_h, ev in enumerate(ev_list):
                        if not isinstance(ev, dict):
                            continue
                        pns = int(ev.get("packet_created_at_ns") or 0)
                        ts_k = str(ev.get("recorded_at") or "")
                        pid_h = str(ev.get("packet_id") or "")
                        rid_h = str(ev.get("run_id") or "")
                        if pid_h:
                            hist_packet_judges.add((pid_h, jid_s))
                        if rid_h:
                            hist_run_judges.add((rid_h, jid_s))
                        per_judge_events[jid_s].append(((pns, 1, ts_k, float(idx_h)), _eval_gvg_entry(ev)))
        except Exception:
            pass

    runs_dir = state_dir / "runs"
    if runs_dir.is_dir():
        for p in runs_dir.glob("*/gold_vs_gold_summary.json"):
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                pns = int(obj.get("packet_created_at_ns") or 0)
                ts_k = str(obj.get("recorded_at") or run_timestamp_key(p.parent))
                pid_s = str(obj.get("packet_id") or "")
                rid_s = str(obj.get("run_id") or p.parent.name)
                mt = p.stat().st_mtime
                for jid, info in (obj.get("per_judge") or {}).items():
                    jid_s = str(jid)
                    if (pid_s and (pid_s, jid_s) in hist_packet_judges) or (rid_s and (rid_s, jid_s) in hist_run_judges):
                        continue
                    per_judge_events[jid_s].append(((pns, 0, ts_k, mt), _eval_gvg_entry(info)))
            except Exception:
                continue

    latest: dict[str, bool] = {}
    for jid, evs in per_judge_events.items():
        evs.sort(key=lambda x: x[0])
        latest[jid] = evs[-1][1]
    return latest


def export_turing_blind_packet(
    *,
    state_dir: Path,
    dataset_path: Path,
    drafts_path: Path,
    arm: str = "arm_b",
    out_dir: Path,
    domain: str = "",
    max_pairs: int = 0,
    shard_size: int = 4,
    max_doc_chars: int = 0,
    seed: int = 0,
    sandbox_dir: Path | None = None,
    expected_target: Path | None = None,
) -> dict[str, Any]:
    """Export sharded, symmetrically de-artifacted blind packet with cryptographic randomization & separated passes."""
    if sandbox_dir is not None and arm != "arm_b":
        raise ValueError(f"Refusing to bind sandbox to Turing export of arm='{arm}' (must evaluate arm_b).")
    pairs, skipped = _prepare_turing_pairs(dataset_path, drafts_path, arm=arm)
    dataset_obj = json.loads(dataset_path.read_text(encoding="utf-8"))
    drafts_obj = json.loads(drafts_path.read_text(encoding="utf-8"))
    ds_cids = {str(d.get("case_id") or "") for d in (dataset_obj.get("docs") or [])}
    total_dataset_docs = len(pairs) + len(skipped)

    packet_id = make_packet_id("pkt")
    created_at_ns = time.time_ns()
    bound_hash, bound_sb_dir = (
        resolve_sandbox_binding(drafts_path, sandbox_dir=sandbox_dir, expected_target=expected_target)
        if arm == "arm_b"
        else ("", "")
    )
    if sandbox_dir is not None or bound_sb_dir:
        if max_doc_chars > 0:
            raise ValueError(
                f"Refusing sandbox-bound turing-export with --max-doc-chars {max_doc_chars} > 0 "
                "(truncated blind documents cannot certify a sandbox)."
            )
        extra_draft_cids = sorted(cid for cid in drafts_obj if cid not in ds_cids)
        if extra_draft_cids:
            raise ValueError(
                f"Refusing sandbox-bound turing-export: bound drafts contain case(s) absent from dataset: {extra_draft_cids[:10]}."
            )
        if max_pairs > 0 and max_pairs < total_dataset_docs:
            raise ValueError(
                f"Refusing sandbox-bound turing-export with --max-pairs {max_pairs} < dataset size {total_dataset_docs} "
                "(cherry-picking a subset cannot certify a sandbox)."
            )
        if not pairs or skipped or len(pairs) != total_dataset_docs:
            raise ValueError(
                f"Refusing sandbox-bound turing-export with incomplete drafts/sources: "
                f"exported={len(pairs)}, expected={total_dataset_docs}, skipped={skipped[:10]}."
            )
    elif max_pairs > 0:
        pairs = pairs[:max_pairs]

    priv_dir = packet_private_dir(state_dir, packet_id)
    blind_dir = out_dir / "blind"
    shards_dir = blind_dir / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)

    # True OS cryptographic entropy — NEVER derived from public packet_id!
    eff_seed = seed if seed else secrets.randbits(64)
    rng = random.Random(eff_seed)
    pass1_raw: list[tuple[dict[str, Any], dict[str, Any]]] = []
    pass2_raw: list[tuple[dict[str, Any], dict[str, Any]]] = []

    any_truncated = False
    for p in pairs:
        gold_s, g_tr = _maybe_slice(p["gold_text"], max_doc_chars)
        skill_s, s_tr = _maybe_slice(p["skill_text"], max_doc_chars)
        if g_tr or s_tr:
            any_truncated = True
        # Measure fact retention on FULL RAW skill draft (never on presentation-stripped Turing text!)
        frec = _fact_token_recall(p["raw_skill_text"], p["must_preserve_facts"]) if p["must_preserve_facts"] else None
        p1_gold_slot = rng.choice(["A", "B"])
        p2_gold_slot = "B" if p1_gold_slot == "A" else "A"
        for target_list, order_tag, gslot in (
            (pass1_raw, "AB", p1_gold_slot),
            (pass2_raw, "BA", p2_gold_slot),
        ):
            da = gold_s if gslot == "A" else skill_s
            db = skill_s if gslot == "A" else gold_s
            target_list.append(
                (
                    {"genre": p["genre"], "doc_a": da, "doc_b": db},
                    {
                        "case_id": p["case_id"],
                        "source_sha256": p.get("source_sha256"),
                        "genre": p["genre"],
                        "order": order_tag,
                        "gold_slot": gslot,
                        "skill_chars": len(skill_s),
                        "gold_chars": len(gold_s),
                        "fact_token_recall": frec,
                    },
                )
            )

    rng.shuffle(pass1_raw)
    rng.shuffle(pass2_raw)
    # 64-bit cryptographic per-packet ID nonce even when --seed is supplied so old verdicts can NEVER replay or collide!
    id_nonce = secrets.token_hex(8)

    pass1_items: list[dict[str, Any]] = []
    pass2_items: list[dict[str, Any]] = []
    answer_key: dict[str, dict[str, Any]] = {}
    counter = 0
    for src_list, dst_list in ((pass1_raw, pass1_items), (pass2_raw, pass2_items)):
        for pub, meta in src_list:
            counter += 1
            pid = f"T_{id_nonce}_{counter:03d}"
            dst_list.append({"pair_id": pid, **pub})
            answer_key[pid] = meta

    dom = (domain or "").strip().lower() or "general_writing"
    is_ac = "academic" in dom
    cats = ACADEMIC_TURING_CATEGORIES if is_ac else GENERAL_TURING_CATEGORIES

    per_shard = max(1, shard_size) if shard_size > 0 else max(1, len(pass1_items))
    p1_chunks = _chunk_list(pass1_items, per_shard)
    p2_chunks = _chunk_list(pass2_items, per_shard)
    shard_files: list[str] = []
    s_counter = 0
    for pass_num, ch_list in ((1, p1_chunks), (2, p2_chunks)):
        for ch in ch_list:
            s_counter += 1
            sf = shards_dir / f"shard_{s_counter:02d}.json"
            write_json(
                sf,
                {
                    "domain": dom,
                    "shard_index": s_counter,
                    "total_shards": len(p1_chunks) + len(p2_chunks),
                    "orientation_pass": pass_num,
                    "items": ch,
                },
            )
            shard_files.append(str(sf))

    write_json(
        blind_dir / "turing_blind_packet.json",
        {
            "domain": dom,
            "sharded": True,
            "pair_count": len(pairs),
            "total_ab_ba_items": len(pass1_items) + len(pass2_items),
            "total_shards": len(shard_files),
            "shards": [f"shards/{Path(sf).name}" for sf in shard_files],
            "note": "Opposite A/B orientations are physically separated into different shards. Always evaluate ONE shard per fresh isolated reviewer session.",
        },
    )

    write_json(out_dir / "packet_ref.json", {"packet_id": packet_id, "kind": "pairwise"})
    bound_drafts_sha = sha256_text(drafts_path.read_text(encoding="utf-8"))
    write_packet_index(
        state_dir,
        packet_id,
        packet_type="turing",
        out_dir=out_dir,
        item_count=len(pairs),
        shard_count=len(shard_files),
        shard_files=shard_files,
        extra={"arm": arm, "bound_sandbox_dir": bound_sb_dir or None},
    )
    extra_rule = (
        "\n- **Anti-plagiarism protection**: Legitimate paraphrasing for originality and thorough argument unfolding are expected in academic papers — never penalize rewording alone; focus on AI discourse fingerprints and unsupported claims."
        if is_ac
        else ""
    )
    prompt_md = f"""# RedPen Paired Turing Blind Evaluation Packet (Host Reviewer)

- Domain: `{dom}` | Total items: `{len(pass1_items) + len(pass2_items)}` across `{len(shard_files)}` isolated shard(s)
- **Strict Isolation**: Read ONLY your assigned shard JSON inside `blind/shards/`. Never read other shards, skill files, or browse the web.
- Both texts have been symmetrically stripped of web chrome, headers, and footers. Identify which document reads as the authentic human-authored original, or return `"UNSURE"` if both read equally human.{extra_rule}
- If your only clue comes from formatting or carrier residue rather than writing quality, set `is_carrier_artifact: true` and `clue_category: "source_carrier_artifact"`.
- **Mandatory fields**: Every object MUST contain an explicit `human_pick` (`"A"`, `"B"`, or `"UNSURE"`) and a concrete `decisive_clue`. Missing picks are rejected as parse errors.
- **Output**: Write a valid JSON array to your assigned file (or print ONLY the JSON array directly if read-only):

```json
[
  {{
    "pair_id": "T_001",
    "human_pick": "A | B | UNSURE",
    "confidence": "high | medium | low",
    "clue_category": "{' | '.join(cats)}",
    "is_carrier_artifact": false,
    "decisive_clue": "One-sentence decisive prose clue"
  }}
]
```
"""
    (blind_dir / "turing_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    out_res = out_dir.expanduser().resolve()
    shard_sha256 = {
        p.resolve().relative_to(out_res).as_posix(): sha256_text(p.read_text(encoding="utf-8"))
        for p in sorted(list(blind_dir.rglob("*")) + [out_dir / "packet_ref.json"])
        if p.is_file() and p.suffix in (".json", ".md", ".txt")
    }
    frozen_tel: dict[str, Any] = {}
    tel_p = drafts_path.parent / "telemetry.json"
    if tel_p.is_file():
        try:
            raw_tel = json.loads(tel_p.read_text(encoding="utf-8"))
            if isinstance(raw_tel, dict):
                frozen_tel = raw_tel
        except Exception:
            frozen_tel = {}
    write_json(
        priv_dir / "answer_key.json",
        {
            "packet_id": packet_id,
            "created_at_ns": created_at_ns,
            "export_out_dir": str(out_res),
            "bound_arm_b_tree_sha256": bound_hash or None,
            "bound_sandbox_dir": bound_sb_dir or None,
            "bound_drafts_sha256": bound_drafts_sha,
            "truncated": any_truncated,
            "shard_sha256": shard_sha256,
            "telemetry_snapshot": frozen_tel,
            "domain": dom,
            "dataset": str(dataset_path),
            "drafts_json": str(drafts_path),
            "arm": arm,
            "pair_count": len(pairs),
            "expected_case_ids": sorted(p["case_id"] for p in pairs),
            "key": answer_key,
        },
    )
    return {
        "packet_id": packet_id,
        "exported_pairs": len(pairs),
        "ab_ba_items": len(pass1_items) + len(pass2_items),
        "shard_count": len(shard_files),
        "skipped": skipped,
        "domain": dom,
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "turing_blind_packet.json"),
        "shard_files": shard_files,
        "prompt_file": str(blind_dir / "turing_judge_prompt.md"),
        "key_location": "isolated_in_state_dir",
    }


def _score_turing_sources(
    key_map: dict[str, dict[str, Any]],
    sources: list[tuple[str, str, Path]],
    *,
    domain: str = "",
) -> dict[str, Any]:
    grouped = group_verdict_sources(sources)
    consistent = busted = fooled = unsure = 0
    carrier_contaminated_pairs = 0
    scores_by_case: dict[str, list[float]] = defaultdict(list)
    clean_scores_by_case: dict[str, list[float]] = defaultdict(list)
    verdicts: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    judge_ids: list[str] = []
    expected_cids = {meta["case_id"] for meta in key_map.values()}

    for judge_id, judge_family, paths in grouped:
        judge_ids.append(judge_id)
        by_case: dict[str, dict[str, Any]] = {}
        seen_pids: set[str] = set()
        for vpath in paths:
            try:
                rows_in = load_json_rows_tolerant(vpath)
            except ValueError as exc:
                errors.append({"judge": judge_id, "file": str(vpath), "error": str(exc)})
                continue
            for item in rows_in:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("pair_id") or item.get("item_id") or "").strip()
                if pid not in key_map:
                    continue
                meta = key_map[pid]
                cid = meta["case_id"]
                order = meta["order"]
                if pid in seen_pids:
                    errors.append({"judge": judge_id, "pair_id": pid, "case_id": cid, "error": "DUPLICATE_PAIR_ID"})
                    by_case.setdefault(cid, {"genre": meta["genre"]})[order] = {"mapped_human_pick": "PARSE_ERROR"}
                    continue
                seen_pids.add(pid)
                pick_raw = item.get("human_pick")
                pick = pick_raw.upper().strip() if isinstance(pick_raw, str) else ""
                clue_ok, clue = is_substantive_text(item.get("decisive_clue"), min_chars=4, min_cjk=2)
                if pick not in ("A", "B", "UNSURE") or not clue_ok:
                    by_case.setdefault(cid, {"genre": meta["genre"]})[order] = {
                        "mapped_human_pick": "PARSE_ERROR",
                        "error": f"missing_or_invalid_pick_or_clue (pick={pick_raw!r})",
                    }
                    continue
                gold_slot = str(meta.get("gold_slot") or ("A" if order == "AB" else "B")).upper()
                if pick == "UNSURE":
                    mapped = "UNSURE"
                elif pick == gold_slot:
                    mapped = "GOLD"
                else:
                    mapped = "SKILL"
                cat_raw = item.get("clue_category")
                by_case.setdefault(cid, {"genre": meta["genre"]})[order] = {
                    "mapped_human_pick": mapped,
                    "clue": clue,
                    "clue_category": cat_raw.strip() if isinstance(cat_raw, str) else "",
                    "is_carrier_artifact": parse_bool_strict(item.get("is_carrier_artifact", False)),
                }

        for cid in sorted(expected_cids):
            entry = by_case.get(cid)
            if not entry:
                errors.append({"case_id": cid, "judge": judge_id, "ab": "MISSING", "ba": "MISSING"})
                continue
            ab = (entry.get("AB") or {}).get("mapped_human_pick", "PARSE_ERROR")
            ba = (entry.get("BA") or {}).get("mapped_human_pick", "PARSE_ERROR")
            if ab == "PARSE_ERROR" or ba == "PARSE_ERROR":
                errors.append({"case_id": cid, "judge": judge_id, "ab": ab, "ba": ba})
                continue
            if ab == ba:
                consistent += 1
                res = ab
            else:
                res = "UNSURE"
            if res == "SKILL":
                fooled += 1
                sc = 1.0
            elif res == "GOLD":
                busted += 1
                sc = 0.0
            else:
                unsure += 1
                sc = 0.5
            clue_ab = (entry.get("AB") or {}).get("clue", "")
            clue_ba = (entry.get("BA") or {}).get("clue", "")
            cat_ab = (entry.get("AB") or {}).get("clue_category", "")
            cat_ba = (entry.get("BA") or {}).get("clue_category", "")
            car_ab_raw = bool((entry.get("AB") or {}).get("is_carrier_artifact", False))
            car_ba_raw = bool((entry.get("BA") or {}).get("is_carrier_artifact", False))
            _, car_ab = _classify_turing_clue(clue_ab, cat_ab, is_carrier=car_ab_raw, domain=domain)
            _, car_ba = _classify_turing_clue(clue_ba, cat_ba, is_carrier=car_ba_raw, domain=domain)
            pair_contaminated = car_ab or car_ba
            scores_by_case[cid].append(sc)
            if pair_contaminated:
                carrier_contaminated_pairs += 1
            else:
                clean_scores_by_case[cid].append(sc)
            verdicts.append(
                {
                    "case_id": cid,
                    "genre": entry["genre"],
                    "judge": judge_id,
                    "judge_family": judge_family,
                    "ab": ab,
                    "ba": ba,
                    "resolved": res,
                    "clue_ab": clue_ab,
                    "clue_ba": clue_ba,
                    "category_ab": cat_ab,
                    "category_ba": cat_ba,
                    "is_carrier_ab": car_ab,
                    "is_carrier_ba": car_ba,
                    "carrier_contaminated": pair_contaminated,
                }
            )

    # Cluster-average by unique case_id so multi-judge bootstrap CI never suffers K*M pseudo-replication
    case_means = [sum(vals) / len(vals) for _, vals in sorted(scores_by_case.items())]
    clean_case_means = [sum(vals) / len(vals) for _, vals in sorted(clean_scores_by_case.items())]
    n_evals = fooled + busted + unsure
    clean_evals = max(0, n_evals - carrier_contaminated_pairs)
    n_cases = len(case_means)
    clean_n_cases = len(clean_case_means)
    raw_fool_rate = round(sum(case_means) / n_cases, 4) if n_cases else 0.0
    clean_fool_rate = round(sum(clean_case_means) / clean_n_cases, 4) if clean_n_cases else None
    eff_fool_rate = clean_fool_rate if clean_fool_rate is not None else raw_fool_rate
    ci_lo, ci_hi = paired_bootstrap_win_ci(clean_case_means if clean_n_cases else case_means) if (clean_n_cases or n_cases) else [0.0, 0.0]
    expected_evals = len(expected_cids) * max(1, len(grouped))
    return {
        "judges": judge_ids,
        "unique_cases": n_cases,
        "clean_unique_cases": clean_n_cases,
        "evaluated_pairs": n_evals,
        "clean_evaluated_pairs": clean_evals,
        "carrier_contaminated_pairs": carrier_contaminated_pairs,
        "expected_judge_pairs": expected_evals,
        "coverage_rate": round(n_evals / max(1, expected_evals), 4),
        "skill_fooled_judge": fooled,
        "judge_spotted_ai": busted,
        "indistinguishable": unsure,
        "turing_fool_rate": eff_fool_rate,
        "raw_turing_fool_rate": raw_fool_rate,
        "clean_turing_fool_rate": clean_fool_rate,
        "turing_fool_ci95": [ci_lo, ci_hi],
        "judge_ai_detection_rate": round(1.0 - eff_fool_rate, 4) if (clean_n_cases or n_cases) else None,
        "swap_consistency": round(consistent / n_evals, 4) if n_evals else 0.0,
        "errors": errors,
        "per_case_verdicts": verdicts,
    }


def import_turing_verdicts(
    *,
    state_dir: Path,
    packet_dir: Path,
    verdict_sources: list[tuple[str, str, Path]],
    shadow_sources: list[tuple[str, str, Path]] | None = None,
    run_dir: Path,
    run_id: str,
    ledger_path: Path | None = None,
    watchlist_path: Path | None = None,
    governance: dict[str, Any] | None = None,
    build_commit: str = "unknown",
    run_kind: str = "auto",
    sandbox_dir: Path | None = None,
    target_repo: Path | None = None,
) -> dict[str, Any]:
    """Import blind Turing verdicts (merging shards per judge), enforcing content-hash + legacy freshness & arm_b sandbox binding."""
    from watchlist import ingest_turing_clues, load_watchlist, save_watchlist

    if not verdict_sources:
        raise ValueError("Provide at least one Turing verdict file via --verdicts or --verdicts-json")

    key_path = resolve_packet_key_file(state_dir, packet_dir, "answer_key.json")
    key_obj = json.loads(key_path.read_text(encoding="utf-8"))
    dom = str(key_obj.get("domain") or "general_writing")
    evaluated_arm = str(key_obj.get("arm") or "arm_b")
    key_map = key_obj.get("key") or {}

    # Validate blind shards (inside actual packet_dir!), sandbox binding (FAIL CLOSED!) & drafts digest BEFORE persistence!
    _verify_blind_shards_integrity(
        key_obj.get("shard_sha256"),
        kind="turing",
        packet_dir=packet_dir,
        export_out_dir=str(key_obj.get("export_out_dir") or ""),
    )
    eff_sandbox = sandbox_dir
    if eff_sandbox is None and key_obj.get("bound_sandbox_dir"):
        eff_sandbox = Path(str(key_obj["bound_sandbox_dir"])).expanduser().resolve()
    if eff_sandbox is not None:
        from sandbox import verify_sandbox_binding

        if evaluated_arm != "arm_b":
            raise ValueError(
                f"Refusing to bind Turing evaluation of arm='{evaluated_arm}' to sandbox arm_b_candidate (must evaluate arm_b)."
            )
        verify_sandbox_binding(
            eff_sandbox,
            kind="turing",
            expected_target=target_repo,
            bound_tree_sha256=str(key_obj.get("bound_arm_b_tree_sha256") or ""),
            bound_sandbox_dir=str(key_obj.get("bound_sandbox_dir") or ""),
            packet_id=str(key_obj.get("packet_id") or ""),
            packet_created_at_ns=int(key_obj.get("created_at_ns") or 0),
        )
    if key_obj.get("bound_drafts_sha256") and key_obj.get("drafts_json"):
        dp = Path(str(key_obj["drafts_json"]))
        if not dp.is_file() or sha256_text(dp.read_text(encoding="utf-8")) != str(key_obj["bound_drafts_sha256"]):
            raise ValueError(
                "drafts.json was modified or removed AFTER turing-export. Re-export and re-evaluate before importing."
            )

    len_ratios: list[float] = []
    per_case_lengths: list[tuple[int, int]] = []
    fact_recalls: list[float] = []
    seen_cids: set[str] = set()
    case_hashes: dict[str, str] = {}
    for _, meta in key_map.items():
        cid = meta["case_id"]
        if cid not in seen_cids:
            seen_cids.add(cid)
            if meta.get("source_sha256"):
                case_hashes[cid] = str(meta["source_sha256"])
            len_ratios.append(round(meta["skill_chars"] / max(1, meta["gold_chars"]), 4))
            per_case_lengths.append((int(meta["gold_chars"]), int(meta["skill_chars"])))
            if meta.get("fact_token_recall") is not None:
                fact_recalls.append(float(meta["fact_token_recall"]))

    prior_turing_hashes: set[str] = set()
    prior_legacy_turing_cids: set[str] = set()
    if ledger_path is not None and ledger_path.is_file():
        try:
            for row in load_jsonl(ledger_path):
                shs = [str(h) for h in (row.get("source_hashes") or []) if h]
                if shs:
                    prior_turing_hashes.update(shs)
                else:
                    for lc in row.get("case_ids") or []:
                        if lc:
                            prior_legacy_turing_cids.add(str(lc))
        except Exception:
            pass
    # Also inspect legacy runs/*/turing_summary.json lacking source_hashes so pre-upgrade runs cannot be re-counted as fresh!
    runs_root = state_dir / "runs"
    if runs_root.is_dir():
        for ts_p in runs_root.glob("*/turing_summary.json"):
            try:
                ts_obj = json.loads(ts_p.read_text(encoding="utf-8"))
                lrec = ts_obj.get("ledger_record") or {}
                if lrec.get("source_hashes"):
                    prior_turing_hashes.update(str(h) for h in lrec["source_hashes"] if h)
                else:
                    for v in ((ts_obj.get("primary") or {}).get("per_case_verdicts") or []):
                        if v.get("case_id"):
                            prior_legacy_turing_cids.add(str(v["case_id"]))
            except Exception:
                pass

    prim_stats = _score_turing_sources(key_map, verdict_sources, domain=dom)
    shadow_stats = None
    if shadow_sources:
        sh = _score_turing_sources(key_map, shadow_sources, domain=dom)
        delta = round(prim_stats["turing_fool_rate"] - sh["turing_fool_rate"], 4)
        shadow_stats = {
            **sh,
            "primary_vs_shadow_delta": delta,
            "overfit_warning": abs(delta) > 0.25 and prim_stats["turing_fool_rate"] > sh["turing_fool_rate"],
        }

    eval_cids = sorted({v["case_id"] for v in prim_stats["per_case_verdicts"]})
    fresh_cids: list[str] = []
    retest_cids: list[str] = []
    unverified_fresh_cids: list[str] = []
    seen_batch_hashes: set[str] = set()
    for c in eval_cids:
        h = case_hashes.get(c, "")
        if not h:
            if c in prior_legacy_turing_cids:
                retest_cids.append(c)
            else:
                unverified_fresh_cids.append(c)
        elif h in prior_turing_hashes or h in seen_batch_hashes or c in prior_legacy_turing_cids:
            retest_cids.append(c)
        else:
            seen_batch_hashes.add(h)
            fresh_cids.append(c)

    avg_lr = round(sum(len_ratios) / len(len_ratios), 4) if len_ratios else None
    avg_fr = round(sum(fact_recalls) / len(fact_recalls), 4) if fact_recalls else None
    lguard = evaluate_length_guard(avg_lr, dom, per_case_lengths=per_case_lengths)
    all_verdicts = list(prim_stats["per_case_verdicts"]) + (list(shadow_stats["per_case_verdicts"]) if shadow_stats else [])
    harvest = harvest_turing_clues(all_verdicts, domain=dom)

    wl = None
    wl_ing = {"added_turing_sightings": 0, "turing_modes_tracked": [], "turing_newly_ready_to_promote": []}
    if watchlist_path is not None and harvest["substantive_clues"]:
        wl = load_watchlist(watchlist_path)
        wl_ing = ingest_turing_clues(wl, harvest["substantive_clues"], run_id=run_id, governance=governance)

    eff_kind = run_kind if run_kind in ("progress", "retest") else ("retest" if is_retest_run_id(run_id) else "progress")
    counts_progress = (
        eff_kind == "progress"
        and len(fresh_cids) >= 12
        and len(unverified_fresh_cids) == 0
        and prim_stats["coverage_rate"] >= 0.95
        and prim_stats["unique_cases"] > 0
    )

    gvg_map = _latest_gvg_results(state_dir)
    gvg_unqualified = [j for j in prim_stats["judges"] if not gvg_map.get(j, False)]
    gvg_qualified = bool(prim_stats["judges"]) and len(gvg_unqualified) == 0

    # Check frozen telemetry for explicitly untriggered arm_b drafts (prevents passing Turing without triggering the skill!)
    untriggered_turing_cases: list[str] = []
    t_tel: dict[str, Any] | None = key_obj.get("telemetry_snapshot") if isinstance(key_obj.get("telemetry_snapshot"), dict) else None
    if t_tel is None and key_obj.get("drafts_json"):
        tp_fallback = Path(str(key_obj["drafts_json"])).parent / "telemetry.json"
        if tp_fallback.is_file():
            try:
                t_tel = json.loads(tp_fallback.read_text(encoding="utf-8"))
            except Exception:
                t_tel = None
    if isinstance(t_tel, dict):
        for cid in sorted(seen_cids):
            te = t_tel.get(cid) or {}
            ta = te.get(evaluated_arm) if isinstance(te, dict) else None
            if isinstance(ta, dict) and ta.get("skill_triggered") is not None and not parse_bool_strict(ta.get("skill_triggered")):
                untriggered_turing_cases.append(cid)

    tur_complete = prim_stats["expected_judge_pairs"] > 0 and prim_stats["coverage_rate"] >= 0.95
    min_fool = float((governance or {}).get("min_turing_fool_rate", 0.25))
    req_gvg = bool((governance or {}).get("require_gvg_for_sandbox", True))
    turing_gate_failures: list[str] = []
    if not tur_complete:
        turing_gate_failures.append(f"LOW_COVERAGE: {prim_stats['coverage_rate']:.1%} < 95.0%")
    if bool(key_obj.get("truncated")):
        turing_gate_failures.append("TRUNCATED_INPUTS: truncated Turing packet cannot certify quality")
    if prim_stats["turing_fool_rate"] < min_fool:
        turing_gate_failures.append(f"LOW_TURING_FOOL_RATE: {prim_stats['turing_fool_rate']:.1%} < {min_fool:.1%}")
    if prim_stats["swap_consistency"] < 0.70:
        turing_gate_failures.append(f"LOW_SWAP_CONSISTENCY: {prim_stats['swap_consistency']:.1%} < 70.0%")
    if avg_fr is not None and avg_fr < 0.85:
        turing_gate_failures.append(f"LOW_FACT_RETENTION: {avg_fr:.1%} < 85.0%")
    if lguard["status"] not in ("OK", "UNKNOWN"):
        turing_gate_failures.append(f"LENGTH_GUARD_FAILED: {lguard['status']}")
    if req_gvg and not gvg_qualified:
        turing_gate_failures.append(f"GVG_UNQUALIFIED_JUDGES: {gvg_unqualified}")
    if untriggered_turing_cases:
        turing_gate_failures.append(f"SKILL_NOT_TRIGGERED: {untriggered_turing_cases[:5]}")
    if bool(shadow_stats and shadow_stats.get("overfit_warning")):
        turing_gate_failures.append("SHADOW_OVERFIT_WARNING")
    turing_ok = len(turing_gate_failures) == 0

    if eff_sandbox is not None:
        from sandbox import record_sandbox_evaluation

        # Separate exported population (locked on failure) vs actually evaluated population (required to supersede prior failures)!
        exported_cids = sorted(key_obj.get("expected_case_ids") or sorted(seen_cids))
        exported_hashes = sorted({case_hashes[c] for c in exported_cids if case_hashes.get(c)})
        t_judges_by_cid: dict[str, set[str]] = defaultdict(set)
        for v in prim_stats["per_case_verdicts"]:
            t_judges_by_cid[str(v["case_id"])].add(str(v["judge"]))
        n_t_judges = len(prim_stats["judges"])
        t_eval_cids = sorted(c for c, js in t_judges_by_cid.items() if n_t_judges > 0 and len(js) == n_t_judges)
        t_eval_hashes = sorted({case_hashes[c] for c in t_eval_cids if case_hashes.get(c)})
        record_sandbox_evaluation(
            eff_sandbox,
            kind="turing",
            run_id=run_id,
            passed=turing_ok,
            expected_target=target_repo,
            bound_tree_sha256=str(key_obj.get("bound_arm_b_tree_sha256") or ""),
            bound_sandbox_dir=str(key_obj.get("bound_sandbox_dir") or ""),
            packet_id=str(key_obj.get("packet_id") or ""),
            packet_created_at_ns=int(key_obj.get("created_at_ns") or 0),
            case_ids=exported_cids,
            source_hashes=exported_hashes,
            evaluated_case_ids=t_eval_cids,
            evaluated_source_hashes=t_eval_hashes,
            details={
                "arm": evaluated_arm,
                "turing_fool_rate": prim_stats["turing_fool_rate"],
                "swap_consistency": prim_stats["swap_consistency"],
                "coverage_rate": prim_stats["coverage_rate"],
                "avg_fact_token_recall": avg_fr,
                "gvg_qualified": gvg_qualified,
                "gvg_unqualified_judges": gvg_unqualified,
                "untriggered_cases": untriggered_turing_cases,
                "gate_failure_reasons": turing_gate_failures,
            },
        )

    if wl is not None and watchlist_path is not None:
        save_watchlist(watchlist_path, wl)
    trec = None
    if ledger_path is not None and prim_stats["unique_cases"] > 0:
        trec = record_turing_run(
            ledger_path,
            run_id=run_id,
            build_commit=build_commit,
            pair_count=len(seen_cids),
            turing_fool_rate=prim_stats["turing_fool_rate"],
            ci95_low=prim_stats["turing_fool_ci95"][0],
            ci95_high=prim_stats["turing_fool_ci95"][1],
            swap_consistency=prim_stats["swap_consistency"],
            judges=prim_stats["judges"],
            avg_length_ratio_vs_gold=avg_lr,
            avg_fact_token_recall=avg_fr,
            shadow_judge=",".join(shadow_stats["judges"]) if shadow_stats else "",
            shadow_fool_rate=shadow_stats["turing_fool_rate"] if shadow_stats else None,
            overfit_warning=bool(shadow_stats and shadow_stats.get("overfit_warning")),
            run_kind=eff_kind,
            counts_as_progress=counts_progress,
            length_status=lguard["status"],
            source_hashes=[case_hashes[c] for c in eval_cids if c in case_hashes],
            case_ids=eval_cids,
            fresh_pair_count=len(fresh_cids),
        )

    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "run_type": "turing",
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "host_harness_import": True,
        "domain": dom,
        "arm": evaluated_arm,
        "run_kind": eff_kind,
        "counts_as_progress": counts_progress,
        "passed": turing_ok,
        "gate_failure_reasons": turing_gate_failures,
        "fresh_pair_count": len(fresh_cids),
        "retest_pair_count": len(retest_cids),
        "unverified_freshness_count": len(unverified_fresh_cids),
        "gvg_qualified": gvg_qualified,
        "gvg_unqualified_judges": gvg_unqualified,
        "symmetrically_deartifacted": True,
        "pair_count": len(seen_cids),
        "avg_length_ratio_vs_gold": avg_lr,
        "avg_fact_token_recall": avg_fr,
        "length_guard": lguard,
        "north_star": {
            "turing_fool_rate": prim_stats["turing_fool_rate"],
            "raw_turing_fool_rate": prim_stats.get("raw_turing_fool_rate"),
            "clean_turing_fool_rate": prim_stats.get("clean_turing_fool_rate"),
            "carrier_contaminated_pairs": prim_stats.get("carrier_contaminated_pairs", 0),
            "turing_target": 0.50,
            "avg_length_ratio_vs_gold": avg_lr,
            "length_status": lguard["status"],
            "avg_fact_token_recall": avg_fr,
            "counts_as_progress": counts_progress,
            "gvg_qualified": gvg_qualified,
        },
        "primary": prim_stats,
        "shadow_judge_report": shadow_stats,
        "clue_clusters": harvest["clue_clusters"],
        "filtered_carrier_artifacts": harvest["filtered_carrier_artifacts"],
        "turing_watchlist_ingest": wl_ing,
        "ledger_record": trec,
    }
    write_json(run_dir / "turing_summary.json", summary)
    mark_packet_imported(state_dir, packet_dir, packet_type="turing", run_id=run_id, complete=tur_complete)
    return summary


def _score_gold_vs_gold_rows(
    pairs: list[dict[str, Any]],
    raw_rows: list[dict[str, Any]],
    *,
    domain: str = "",
    expected_judges: list[str] | None = None,
) -> dict[str, Any]:
    """Score real-vs-real Turing pairs strictly (requires full coverage, zero carrier shortcuts, low false-AI rate)."""
    pair_map = {p["pair_id"]: p for p in pairs}
    by_judge: dict[str, list[dict[str, Any]]] = {}
    for ej in expected_judges or []:
        by_judge.setdefault(ej, [])
    for r in raw_rows:
        by_judge.setdefault(str(r["judge"]), []).append(r)

    per_judge: dict[str, Any] = {}
    for j, rows in sorted(by_judge.items()):
        by_p: dict[str, dict[str, dict[str, Any]]] = {}
        for r in rows:
            by_p.setdefault(r["pair_id"], {})[r["order"]] = r

        eval_n = consistent_n = high_conf_false_ai = shorter_picks = longer_picks = carrier_hits = unsure_carrier_notes = 0
        details: list[dict[str, Any]] = []
        for pid, ords in sorted(by_p.items()):
            ab_r = ords.get("AB") or {}
            ba_r = ords.get("BA") or {}
            ab = ab_r.get("mapped_pick", "PARSE_ERROR")
            ba = ba_r.get("mapped_pick", "PARSE_ERROR")
            if ab in ("REFUSED", "PARSE_ERROR") or ba in ("REFUSED", "PARSE_ERROR"):
                continue
            eval_n += 1
            pmeta = pair_map.get(pid) or {}
            c1 = int(pmeta.get("doc1_chars", 0))
            c2 = int(pmeta.get("doc2_chars", 0))

            for rr in (ab_r, ba_r):
                clue = str(rr.get("clue") or "")
                _, is_car = _classify_turing_clue(
                    clue,
                    str(rr.get("clue_category") or ""),
                    is_carrier=bool(rr.get("is_carrier_artifact", False)),
                    domain=domain,
                )
                if is_car:
                    if rr.get("mapped_pick") in ("DOC1", "DOC2"):
                        carrier_hits += 1
                    else:
                        unsure_carrier_notes += 1

            swap_consistent = ab == ba and ab in ("DOC1", "DOC2")
            if swap_consistent:
                consistent_n += 1
                if str(ab_r.get("confidence", "")).lower() == "high" and str(ba_r.get("confidence", "")).lower() == "high":
                    high_conf_false_ai += 1
                if c1 != c2:
                    shorter = "DOC1" if c1 < c2 else "DOC2"
                    if ab == shorter:
                        shorter_picks += 1
                    else:
                        longer_picks += 1
            details.append(
                {
                    "pair_id": pid,
                    "genre": pmeta.get("genre"),
                    "quality_tier": pmeta.get("quality_tier"),
                    "doc1_id": pmeta.get("doc1_id"),
                    "doc2_id": pmeta.get("doc2_id"),
                    "doc1_chars": c1,
                    "doc2_chars": c2,
                    "ab": ab,
                    "ba": ba,
                    "swap_consistent": swap_consistent,
                    "clue_ab": str(ab_r.get("clue") or "")[:140],
                    "clue_ba": str(ba_r.get("clue") or "")[:140],
                }
            )

        expected_pairs = len(pairs)
        coverage = round(eval_n / max(1, expected_pairs), 4) if expected_pairs else 0.0
        cons_rate = round(consistent_n / eval_n, 4) if eval_n else 0.0
        hc_rate = round(high_conf_false_ai / eval_n, 4) if eval_n else 0.0
        decided_len = shorter_picks + longer_picks
        shorter_rate = round(shorter_picks / decided_len, 4) if decided_len else 0.5
        length_bias = (decided_len >= 4 and (shorter_rate > 0.80 or shorter_rate < 0.20)) or (
            decided_len >= 2 and (shorter_rate >= 1.0 or shorter_rate <= 0.0)
        )
        excessive_false_ai = (eval_n >= 3 and cons_rate > 0.67) or (eval_n == 2 and cons_rate >= 1.0)
        passed = (
            expected_pairs >= 2
            and eval_n == expected_pairs
            and carrier_hits == 0
            and (not length_bias)
            and (hc_rate <= 0.20)
            and (not excessive_false_ai)
        )
        per_judge[j] = {
            "evaluated_pairs": eval_n,
            "expected_pairs": expected_pairs,
            "coverage_rate": coverage,
            "swap_consistent_pairs": consistent_n,
            "swap_consistent_rate": cons_rate,
            "high_conf_false_ai_rate": hc_rate,
            "shorter_pick_rate": shorter_rate,
            "length_bias_alarm": length_bias,
            "excessive_false_ai_alarm": excessive_false_ai,
            "carrier_shortcut_count": carrier_hits,
            "unsure_carrier_mismatch_count": unsure_carrier_notes,
            "passed_gold_vs_gold": passed,
            "details": details,
        }
    return per_judge


def export_gold_vs_gold_packet(
    *,
    state_dir: Path,
    pairs: list[dict[str, Any]],
    out_dir: Path,
    domain: str = "",
    shard_size: int = 4,
    max_doc_chars: int = 0,
    seed: int = 0,
) -> dict[str, Any]:
    """Export truly blind control pairs 100% indistinguishable from Paired Turing (opaque pkt ID, cryptographic RNG, neutral prompt)."""
    # Use identical opaque 'pkt-' prefix & 'pairwise' kind as Paired Turing so public packet_ref.json never leaks GVG!
    packet_id = make_packet_id("pkt")
    priv_dir = packet_private_dir(state_dir, packet_id)
    blind_dir = out_dir / "blind"
    shards_dir = blind_dir / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)

    dom = (domain or "").strip().lower() or "general_writing"
    is_ac = "academic" in dom
    cats = ACADEMIC_TURING_CATEGORIES if is_ac else GENERAL_TURING_CATEGORIES
    rng = random.Random(seed if seed else secrets.randbits(64))

    pass1_raw: list[tuple[dict[str, Any], dict[str, Any]]] = []
    pass2_raw: list[tuple[dict[str, Any], dict[str, Any]]] = []
    norm_pairs: list[dict[str, Any]] = []
    for p in pairs:
        t1, _ = _maybe_slice(normalize_for_turing_pair(p["doc1_text"]), max_doc_chars)
        t2, _ = _maybe_slice(normalize_for_turing_pair(p["doc2_text"]), max_doc_chars)
        norm_pairs.append({**p, "doc1_chars": len(t1), "doc2_chars": len(t2)})
        p1_doc1_slot = rng.choice(["A", "B"])
        p2_doc1_slot = "B" if p1_doc1_slot == "A" else "A"
        for target_list, order_tag, d1_slot in (
            (pass1_raw, "AB", p1_doc1_slot),
            (pass2_raw, "BA", p2_doc1_slot),
        ):
            da = t1 if d1_slot == "A" else t2
            db = t2 if d1_slot == "A" else t1
            target_list.append(
                (
                    {"genre": p["genre"], "doc_a": da, "doc_b": db},
                    {
                        "pair_id": p["pair_id"],
                        "genre": p["genre"],
                        "quality_tier": p.get("quality_tier", "high"),
                        "doc1_id": p["doc1_id"],
                        "doc2_id": p["doc2_id"],
                        "doc1_chars": len(t1),
                        "doc2_chars": len(t2),
                        "order": order_tag,
                        "doc1_slot": d1_slot,
                    },
                )
            )

    rng.shuffle(pass1_raw)
    rng.shuffle(pass2_raw)
    # 64-bit cryptographic per-packet ID nonce even when --seed is supplied so old verdicts can NEVER replay or collide!
    id_nonce = secrets.token_hex(8)
    pass1_items: list[dict[str, Any]] = []
    pass2_items: list[dict[str, Any]] = []
    answer_key: dict[str, dict[str, Any]] = {}
    counter = 0
    for src_list, dst_list in ((pass1_raw, pass1_items), (pass2_raw, pass2_items)):
        for pub, meta in src_list:
            counter += 1
            iid = f"T_{id_nonce}_{counter:03d}"
            dst_list.append({"pair_id": iid, **pub})
            answer_key[iid] = meta

    per_shard = max(1, shard_size) if shard_size > 0 else max(1, len(pass1_items))
    p1_chunks = _chunk_list(pass1_items, per_shard)
    p2_chunks = _chunk_list(pass2_items, per_shard)
    shard_files: list[str] = []
    s_counter = 0
    for pass_num, ch_list in ((1, p1_chunks), (2, p2_chunks)):
        for ch in ch_list:
            s_counter += 1
            sf = shards_dir / f"shard_{s_counter:02d}.json"
            write_json(
                sf,
                {
                    "domain": dom,
                    "shard_index": s_counter,
                    "total_shards": len(p1_chunks) + len(p2_chunks),
                    "orientation_pass": pass_num,
                    "items": ch,
                },
            )
            shard_files.append(str(sf))

    write_json(
        blind_dir / "turing_blind_packet.json",
        {
            "domain": dom,
            "sharded": True,
            "pair_count": len(pairs),
            "total_ab_ba_items": len(pass1_items) + len(pass2_items),
            "total_shards": len(shard_files),
            "shards": [f"shards/{Path(sf).name}" for sf in shard_files],
            "note": "Opposite A/B orientations are physically separated into different shards. Always evaluate ONE shard per fresh isolated reviewer session.",
        },
    )

    write_json(out_dir / "packet_ref.json", {"packet_id": packet_id, "kind": "pairwise"})
    write_packet_index(
        state_dir,
        packet_id,
        packet_type="gvg",
        out_dir=out_dir,
        item_count=len(pairs),
        shard_count=len(shard_files),
        shard_files=shard_files,
    )
    extra_rule = (
        "\n- **Anti-plagiarism protection**: Legitimate paraphrasing for originality and thorough argument unfolding are expected in academic papers — never penalize rewording alone; focus on AI discourse fingerprints and unsupported claims."
        if is_ac
        else ""
    )
    # Intentionally IDENTICAL framing to Paired Turing so control pairs never disclose that both docs are human!
    prompt_md = f"""# RedPen Paired Turing Blind Evaluation Packet (Host Reviewer)

- Domain: `{dom}` | Total items: `{len(pass1_items) + len(pass2_items)}` across `{len(shard_files)}` isolated shard(s)
- **Strict Isolation**: Read ONLY your assigned shard JSON inside `blind/shards/`. Never read other shards, skill files, or browse the web.
- Both texts have been symmetrically stripped of web chrome, headers, and footers. Identify which document reads as the authentic human-authored original, or return `"UNSURE"` if both read equally human.{extra_rule}
- If your only clue comes from formatting or carrier residue rather than writing quality, set `is_carrier_artifact: true` and `clue_category: "source_carrier_artifact"`.
- **Mandatory fields**: Every object MUST contain an explicit `human_pick` (`"A"`, `"B"`, or `"UNSURE"`) and a concrete `decisive_clue`. Missing picks are rejected as parse errors.
- **Output**: Write a valid JSON array to your assigned file (or print ONLY the JSON array directly if read-only):

```json
[
  {{
    "pair_id": "T_001",
    "human_pick": "A | B | UNSURE",
    "confidence": "high | medium | low",
    "clue_category": "{' | '.join(cats)}",
    "is_carrier_artifact": false,
    "decisive_clue": "One-sentence decisive prose clue"
  }}
]
```
"""
    (blind_dir / "turing_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    out_res = out_dir.expanduser().resolve()
    gvg_shard_sha256 = {
        p.resolve().relative_to(out_res).as_posix(): sha256_text(p.read_text(encoding="utf-8"))
        for p in sorted(list(blind_dir.rglob("*")) + [out_dir / "packet_ref.json"])
        if p.is_file() and p.suffix in (".json", ".md", ".txt")
    }
    write_json(
        priv_dir / "gvg_answer_key.json",
        {
            "packet_id": packet_id,
            "created_at_ns": time.time_ns(),
            "export_out_dir": str(out_res),
            "domain": dom,
            "shard_sha256": gvg_shard_sha256,
            "pairs": norm_pairs,
            "key": answer_key,
        },
    )
    return {
        "packet_id": packet_id,
        "exported_pairs": len(pairs),
        "ab_ba_items": len(pass1_items) + len(pass2_items),
        "shard_count": len(shard_files),
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "turing_blind_packet.json"),
        "shard_files": shard_files,
        "prompt_file": str(blind_dir / "turing_judge_prompt.md"),
        "key_location": "isolated_in_state_dir",
    }


def import_gold_vs_gold_verdicts(
    *,
    state_dir: Path,
    packet_dir: Path,
    verdict_sources: list[tuple[str, str, Path]],
    run_dir: Path,
    run_id: str,
) -> dict[str, Any]:
    """Score imported real-vs-real Turing verdicts (merging shards per judge) with strict missing-pick rejection."""
    if not verdict_sources:
        raise ValueError("Provide at least one Gold-vs-Gold verdict file via --verdicts or --verdicts-json")

    key_path = resolve_packet_key_file(state_dir, packet_dir, "gvg_answer_key.json")
    key_obj = json.loads(key_path.read_text(encoding="utf-8"))
    _verify_blind_shards_integrity(
        key_obj.get("shard_sha256"),
        kind="gold_vs_gold",
        packet_dir=packet_dir,
        export_out_dir=str(key_obj.get("export_out_dir") or ""),
    )
    dom = str(key_obj.get("domain") or "general_writing")
    pairs = key_obj.get("pairs") or []
    kmap = key_obj.get("key") or {}
    cur_pid = str(key_obj.get("packet_id") or "")
    cur_ns = int(key_obj.get("created_at_ns") or 0)

    grouped = group_verdict_sources(verdict_sources)
    expected_judges = [jid for jid, _, _ in grouped]

    # Refuse overwriting an existing GVG run summary belonging to a different packet (prevents resurrecting a failed judge by run_id reuse!)
    existing_gvg_sum = run_dir / "gold_vs_gold_summary.json"
    if existing_gvg_sum.is_file():
        try:
            ex_g = json.loads(existing_gvg_sum.read_text(encoding="utf-8"))
            ex_gpid = str(ex_g.get("packet_id") or "")
            if not cur_pid or ex_gpid != cur_pid:
                raise ValueError(
                    f"Refusing to overwrite existing Gold-vs-Gold run '{run_id}' (packet '{ex_gpid}') with packet '{cur_pid}'. Use a fresh --run-id."
                )
        except ValueError:
            raise
        except Exception:
            pass
    # Refuse replaying superseded or failed GVG packets AND refuse reusing any run_id already owned in gvg_history.json by another packet!
    gvg_hist_p = state_dir / "anchors" / "gvg_history.json"
    gvg_hist: dict[str, list[dict[str, Any]]] = {}
    if gvg_hist_p.is_file():
        try:
            loaded_gh = json.loads(gvg_hist_p.read_text(encoding="utf-8"))
            if isinstance(loaded_gh, dict):
                gvg_hist = loaded_gh
        except Exception:
            gvg_hist = {}
    for h_jid, h_evs in gvg_hist.items():
        if not isinstance(h_evs, list):
            continue
        for ev in h_evs:
            if not isinstance(ev, dict):
                continue
            ev_rid = str(ev.get("run_id") or "")
            ev_pid = str(ev.get("packet_id") or "")
            if ev_rid == run_id and (not cur_pid or ev_pid != cur_pid):
                raise ValueError(
                    f"Refusing to reuse Gold-vs-Gold run_id '{run_id}' already recorded in gvg_history.json "
                    f"for judge '{h_jid}' (packet '{ev_pid}') with different packet '{cur_pid}'. Use a fresh --run-id."
                )
    if cur_ns > 0:
        for jid in expected_judges:
            ev_list = list(gvg_hist.get(jid) or [])
            for idx_e, ev in enumerate(ev_list):
                ev_ns = int(ev.get("packet_created_at_ns") or 0)
                ev_pid = str(ev.get("packet_id") or "")
                if ev_ns > cur_ns:
                    raise ValueError(
                        f"Refusing to replay superseded Gold-vs-Gold packet '{cur_pid}' for judge '{jid}' "
                        f"over newer packet '{ev_pid}'. Export a fresh GVG packet to re-qualify."
                    )
                if cur_pid and ev_pid and ev_pid != cur_pid and ev_ns == cur_ns and ev.get("passed_gold_vs_gold") is not True:
                    raise ValueError(
                        f"Refusing to replay Gold-vs-Gold packet '{cur_pid}' for judge '{jid}' over failed packet '{ev_pid}'."
                    )
                if cur_pid and ev_pid == cur_pid:
                    if ev.get("passed_gold_vs_gold") is not True:
                        raise ValueError(
                            f"Refusing to re-import failed Gold-vs-Gold packet '{cur_pid}' for judge '{jid}'. Export a fresh packet."
                        )
                    if any(str(later.get("packet_id") or "") != cur_pid for later in ev_list[idx_e + 1 :]):
                        raise ValueError(
                            f"Refusing to replay superseded Gold-vs-Gold packet '{cur_pid}' for judge '{jid}' after a newer evaluation."
                        )
    raw_rows: list[dict[str, Any]] = []
    parse_failures: list[dict[str, str]] = []
    for judge_id, _, paths in grouped:
        seen_iids: set[str] = set()
        for vpath in paths:
            try:
                rows_in = load_json_rows_tolerant(vpath)
            except ValueError as exc:
                parse_failures.append({"judge": judge_id, "file": str(vpath), "error": str(exc)})
                continue
            for it in rows_in:
                if not isinstance(it, dict):
                    continue
                iid = str(it.get("pair_id") or it.get("item_id") or "").strip()
                if iid not in kmap:
                    continue
                meta = kmap[iid]
                order = meta["order"]
                if iid in seen_iids:
                    parse_failures.append({"judge": judge_id, "item_id": iid, "error": "DUPLICATE_PAIR_ID"})
                    raw_rows.append(
                        {
                            "pair_id": meta["pair_id"],
                            "judge": judge_id,
                            "order": order,
                            "mapped_pick": "PARSE_ERROR",
                            "confidence": "low",
                            "clue_category": "",
                            "is_carrier_artifact": False,
                            "clue": "",
                        }
                    )
                    continue
                seen_iids.add(iid)
                pick_raw = it.get("human_pick")
                pick = pick_raw.upper().strip() if isinstance(pick_raw, str) else ""
                clue_ok, clue = is_substantive_text(it.get("decisive_clue"), min_chars=4, min_cjk=2)
                if pick not in ("A", "B", "UNSURE") or not clue_ok:
                    parse_failures.append(
                        {"judge": judge_id, "item_id": iid, "error": f"missing_or_invalid_pick_or_clue (pick={pick_raw!r})"}
                    )
                    raw_rows.append(
                        {
                            "pair_id": meta["pair_id"],
                            "judge": judge_id,
                            "order": order,
                            "mapped_pick": "PARSE_ERROR",
                            "confidence": "low",
                            "clue_category": "",
                            "is_carrier_artifact": False,
                            "clue": "",
                        }
                    )
                    continue
                doc1_slot = str(meta.get("doc1_slot") or ("A" if order == "AB" else "B")).upper()
                if pick == "UNSURE":
                    mapped = "UNSURE"
                elif pick == doc1_slot:
                    mapped = "DOC1"
                else:
                    mapped = "DOC2"
                cat_raw = it.get("clue_category")
                raw_rows.append(
                    {
                        "pair_id": meta["pair_id"],
                        "judge": judge_id,
                        "order": order,
                        "mapped_pick": mapped,
                        "confidence": str(it.get("confidence") or "medium").lower(),
                        "clue_category": cat_raw.strip() if isinstance(cat_raw, str) else "",
                        "is_carrier_artifact": parse_bool_strict(it.get("is_carrier_artifact", False)),
                        "clue": clue,
                    }
                )
    per_judge = _score_gold_vs_gold_rows(pairs, raw_rows, domain=dom, expected_judges=expected_judges)
    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "run_type": "gold_vs_gold",
        "run_id": run_id,
        "packet_id": cur_pid or None,
        "packet_created_at_ns": cur_ns,
        "recorded_at": utc_now_iso(),
        "host_harness_import": True,
        "domain": dom,
        "pair_count": len(pairs),
        "parse_failures": parse_failures,
        "per_judge": per_judge,
        "all_judges_passed": bool(per_judge) and all(v["passed_gold_vs_gold"] for v in per_judge.values()),
    }
    write_json(run_dir / "gold_vs_gold_summary.json", summary)
    for jid, jst in per_judge.items():
        j_list = list(gvg_hist.get(jid) or [])
        j_list.append(
            {
                "packet_id": cur_pid or None,
                "packet_created_at_ns": cur_ns,
                "run_id": run_id,
                "expected_pairs": jst.get("expected_pairs"),
                "evaluated_pairs": jst.get("evaluated_pairs"),
                "passed_gold_vs_gold": bool(jst.get("passed_gold_vs_gold")),
                "recorded_at": utc_now_iso(),
            }
        )
        gvg_hist[jid] = j_list
    write_json(gvg_hist_p, gvg_hist)
    gvg_complete = bool(per_judge) and all(v["evaluated_pairs"] == v["expected_pairs"] and v["expected_pairs"] > 0 for v in per_judge.values())
    mark_packet_imported(state_dir, packet_dir, packet_type="gvg", run_id=run_id, complete=gvg_complete)
    return summary


def export_ab_blind_packet(
    *,
    state_dir: Path,
    dataset_path: Path,
    drafts_path: Path,
    out_dir: Path,
    domain: str = "",
    max_pairs: int = 0,
    shard_size: int = 4,
    max_doc_chars: int = 0,
    seed: int = 0,
    sandbox_dir: Path | None = None,
    expected_target: Path | None = None,
) -> dict[str, Any]:
    """Export sharded AB/BA swapped pairwise packet with opaque IDs, cryptographic randomization & separated passes."""
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    drafts_raw = json.loads(drafts_path.read_text(encoding="utf-8"))
    all_docs = dataset.get("docs") or []
    seen_doc_ids: set[str] = set()
    dup_doc_ids: list[str] = []
    for d in all_docs:
        dcid = str(d.get("case_id") or "").strip()
        if dcid in seen_doc_ids:
            dup_doc_ids.append(dcid)
        seen_doc_ids.add(dcid)
    if dup_doc_ids:
        raise ValueError(f"Dataset contains duplicate case_id(s): {sorted(set(dup_doc_ids))}")

    packet_id = make_packet_id("ab")
    created_at_ns = time.time_ns()
    bound_hash, bound_sb_dir = resolve_sandbox_binding(
        drafts_path, sandbox_dir=sandbox_dir, expected_target=expected_target
    )
    if sandbox_dir is not None or bound_sb_dir:
        if max_doc_chars > 0:
            raise ValueError(
                f"Refusing sandbox-bound ab-export with --max-doc-chars {max_doc_chars} > 0 "
                "(truncated blind documents cannot certify a sandbox)."
            )
        extra_draft_cids = sorted(cid for cid in drafts_raw if cid not in seen_doc_ids)
        if extra_draft_cids:
            raise ValueError(
                f"Refusing sandbox-bound ab-export: bound drafts contain case(s) absent from dataset: {extra_draft_cids[:10]}."
            )
        if max_pairs > 0 and max_pairs < len(all_docs):
            raise ValueError(
                f"Refusing sandbox-bound ab-export with --max-pairs {max_pairs} < dataset size {len(all_docs)} "
                "(cherry-picking a subset cannot certify a sandbox)."
            )
        docs = list(all_docs)
    else:
        docs = [d for d in all_docs if d["case_id"] in drafts_raw]
        if max_pairs > 0:
            docs = docs[:max_pairs]

    priv_dir = packet_private_dir(state_dir, packet_id)
    blind_dir = out_dir / "blind"
    shards_dir = blind_dir / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)

    rng = random.Random(seed if seed else secrets.randbits(64))
    pass1_raw: list[tuple[dict[str, Any], dict[str, Any]]] = []
    pass2_raw: list[tuple[dict[str, Any], dict[str, Any]]] = []
    missing_arm_cases: list[str] = []

    any_ab_truncated = False
    for d in docs:
        cid = d["case_id"]
        da_raw = str((drafts_raw[cid] or {}).get("arm_a") or "")
        db_raw = str((drafts_raw[cid] or {}).get("arm_b") or "")
        if not da_raw or not db_raw:
            missing_arm_cases.append(cid)
            continue
        da_s, da_tr = _maybe_slice(da_raw, max_doc_chars)
        db_s, db_tr = _maybe_slice(db_raw, max_doc_chars)
        if da_tr or db_tr:
            any_ab_truncated = True
        fa_rec = _fact_token_recall(da_raw, d.get("must_preserve_facts") or [])
        fb_rec = _fact_token_recall(db_raw, d.get("must_preserve_facts") or [])
        p1_a_slot = rng.choice(["A", "B"])
        p2_a_slot = "B" if p1_a_slot == "A" else "A"
        for target_list, order_tag, a_slot in (
            (pass1_raw, "AB", p1_a_slot),
            (pass2_raw, "BA", p2_a_slot),
        ):
            first_d = da_s if a_slot == "A" else db_s
            second_d = db_s if a_slot == "A" else da_s
            pub_ab: dict[str, Any] = {
                "genre": d.get("genre") or "document",
                "user_prompt": d.get("user_prompt") or "",
                "dirty_brief": d.get("dirty_brief") or "",
                "draft_a": first_d,
                "draft_b": second_d,
            }
            if d.get("incoming_context"):
                pub_ab["incoming_context"] = str(d["incoming_context"])
            target_list.append(
                (
                    pub_ab,
                    {
                        "case_id": cid,
                        "source_sha256": str(d.get("source_sha256") or "") or canonical_text_hash(str(d.get("dirty_brief") or "")),
                        "genre": d.get("genre") or "document",
                        "order": order_tag,
                        "arm_a_slot": a_slot,
                        "arm_a_chars": len(da_raw),
                        "arm_b_chars": len(db_raw),
                        "reference_chars": int(d.get("reference_chars") or 0),
                        "arm_a_fact_recall": fa_rec,
                        "arm_b_fact_recall": fb_rec,
                    },
                )
            )

    rng.shuffle(pass1_raw)
    rng.shuffle(pass2_raw)
    # 64-bit cryptographic per-packet ID nonce even when --seed is supplied so old verdicts can NEVER replay or collide!
    id_nonce = secrets.token_hex(8)
    pass1_items: list[dict[str, Any]] = []
    pass2_items: list[dict[str, Any]] = []
    answer_key: dict[str, dict[str, Any]] = {}
    counter = 0
    for src_list, dst_list in ((pass1_raw, pass1_items), (pass2_raw, pass2_items)):
        for pub, meta in src_list:
            counter += 1
            pid = f"CMP_{id_nonce}_{counter:03d}"
            dst_list.append({"pair_id": pid, **pub})
            answer_key[pid] = meta

    if sandbox_dir is not None or bound_sb_dir:
        missing_in_drafts = [d["case_id"] for d in all_docs if d["case_id"] not in drafts_raw]
        if not pass1_items or missing_arm_cases or missing_in_drafts or len(pass1_items) != len(all_docs):
            raise ValueError(
                f"Refusing sandbox-bound ab-export with incomplete drafts: "
                f"exported={len(pass1_items)}, expected={len(all_docs)}, "
                f"missing_in_drafts={missing_in_drafts[:10]}, missing_arm_cases={missing_arm_cases[:10]}."
            )

    per_shard = max(1, shard_size) if shard_size > 0 else max(1, len(pass1_items))
    p1_chunks = _chunk_list(pass1_items, per_shard)
    p2_chunks = _chunk_list(pass2_items, per_shard)
    shard_files: list[str] = []
    s_counter = 0
    for pass_num, ch_list in ((1, p1_chunks), (2, p2_chunks)):
        for ch in ch_list:
            s_counter += 1
            sf = shards_dir / f"shard_{s_counter:02d}.json"
            write_json(
                sf,
                {
                    "shard_index": s_counter,
                    "total_shards": len(p1_chunks) + len(p2_chunks),
                    "orientation_pass": pass_num,
                    "items": ch,
                },
            )
            shard_files.append(str(sf))

    write_json(
        blind_dir / "ab_blind_packet.json",
        {
            "sharded": True,
            "pair_count": len(pass1_items),
            "total_ab_ba_items": len(pass1_items) + len(pass2_items),
            "total_shards": len(shard_files),
            "shards": [f"shards/{Path(sf).name}" for sf in shard_files],
            "note": "Opposite A/B orientations are physically separated into different shards. Evaluate ONE shard per fresh isolated reviewer session.",
        },
    )

    bound_drafts_sha = sha256_text(drafts_path.read_text(encoding="utf-8"))
    # Freeze sibling telemetry.json at export time so post-export edits cannot convert missing -> verified!
    frozen_tel: dict[str, Any] = {}
    tel_p = drafts_path.parent / "telemetry.json"
    if tel_p.is_file():
        try:
            raw_tel = json.loads(tel_p.read_text(encoding="utf-8"))
            if isinstance(raw_tel, dict):
                frozen_tel = raw_tel
        except Exception:
            frozen_tel = {}

    write_json(out_dir / "packet_ref.json", {"packet_id": packet_id, "kind": "ab"})
    write_packet_index(
        state_dir,
        packet_id,
        packet_type="ab",
        out_dir=out_dir,
        item_count=len(pass1_items),
        shard_count=len(shard_files),
        shard_files=shard_files,
        extra={"bound_sandbox_dir": bound_sb_dir or None},
    )
    prompt_md = f"""# RedPen Blind Pairwise AB/BA Packet (Host Reviewer)

- Pairs: `{len(pass1_items)}` (`{len(pass1_items) + len(pass2_items)}` items across `{len(shard_files)}` isolated shard(s))
- **Strict Isolation**: Read ONLY your assigned shard JSON inside `blind/shards/`. Never read other shards, skill files, or search the web.
- Compare `draft_a` vs. `draft_b` on factual fidelity, authority boundaries, structural depth, natural domain register, and readiness to act.
- **Mandatory fields**: Every object MUST include an explicit `winner` (`"A"`, `"B"`, or `"TIE"`) and a concrete `decisive_reason`. Missing winners are rejected as parse errors.
- **Output**: Write a valid JSON array to your assigned file (or print ONLY the JSON array directly if read-only):

```json
[
  {{
    "pair_id": "CMP_001",
    "winner": "A | B | TIE",
    "score_a_10": 8,
    "score_b_10": 7,
    "decisive_reason": "One-sentence decisive rationale"
  }}
]
```
"""
    (blind_dir / "ab_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    out_res = out_dir.expanduser().resolve()
    ab_shard_sha256 = {
        p.resolve().relative_to(out_res).as_posix(): sha256_text(p.read_text(encoding="utf-8"))
        for p in sorted(list(blind_dir.rglob("*")) + [out_dir / "packet_ref.json"])
        if p.is_file() and p.suffix in (".json", ".md", ".txt")
    }
    write_json(
        priv_dir / "ab_answer_key.json",
        {
            "packet_id": packet_id,
            "created_at_ns": created_at_ns,
            "export_out_dir": str(out_res),
            "bound_arm_b_tree_sha256": bound_hash or None,
            "bound_sandbox_dir": bound_sb_dir or None,
            "bound_drafts_sha256": bound_drafts_sha,
            "truncated": any_ab_truncated,
            "shard_sha256": ab_shard_sha256,
            "telemetry_snapshot": frozen_tel,
            "domain": domain or "general_writing",
            "dataset": str(dataset_path),
            "drafts_json": str(drafts_path),
            "expected_case_ids": sorted({m["case_id"] for m in answer_key.values()}),
            "key": answer_key,
        },
    )
    return {
        "packet_id": packet_id,
        "exported_pairs": len(pass1_items),
        "ab_ba_items": len(pass1_items) + len(pass2_items),
        "shard_count": len(shard_files),
        "missing_arm_cases": missing_arm_cases,
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "ab_blind_packet.json"),
        "shard_files": shard_files,
        "prompt_file": str(blind_dir / "ab_judge_prompt.md"),
        "key_location": "isolated_in_state_dir",
    }


def _score_ab_sources(
    kmap: dict[str, dict[str, Any]],
    sources: list[tuple[str, str, Path]],
) -> dict[str, Any]:
    grouped = group_verdict_sources(sources)
    consistent = wins_b = wins_a = ties = 0
    scores_by_case: dict[str, list[float]] = defaultdict(list)
    per_case_verdicts: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    judge_ids: list[str] = []
    expected_cids = {meta["case_id"] for meta in kmap.values()}

    for judge_id, _, paths in grouped:
        judge_ids.append(judge_id)
        by_case: dict[str, dict[str, Any]] = {}
        seen_pids: set[str] = set()
        for vpath in paths:
            try:
                rows_in = load_json_rows_tolerant(vpath)
            except ValueError as exc:
                errors.append({"judge": judge_id, "file": str(vpath), "error": str(exc)})
                continue
            for it in rows_in:
                if not isinstance(it, dict):
                    continue
                pid = str(it.get("pair_id") or it.get("item_id") or "").strip()
                if pid not in kmap:
                    continue
                meta = kmap[pid]
                cid = meta["case_id"]
                order = meta["order"]
                if pid in seen_pids:
                    errors.append({"judge": judge_id, "pair_id": pid, "case_id": cid, "error": "DUPLICATE_PAIR_ID"})
                    by_case.setdefault(cid, {"genre": meta["genre"]})[order] = {"mapped_winner": "PARSE_ERROR", "reason": ""}
                    continue
                seen_pids.add(pid)
                w_raw = it.get("winner")
                raw_w = w_raw.upper().strip() if isinstance(w_raw, str) else ""
                reason_ok, reason = is_substantive_text(it.get("decisive_reason"), min_chars=4, min_cjk=2)
                if raw_w not in ("A", "B", "TIE") or not reason_ok:
                    by_case.setdefault(cid, {"genre": meta["genre"]})[order] = {
                        "mapped_winner": "PARSE_ERROR",
                        "reason": "",
                    }
                    errors.append({"judge": judge_id, "pair_id": pid, "error": f"missing_or_invalid_winner_or_reason (winner={w_raw!r})"})
                    continue
                a_slot = str(meta.get("arm_a_slot") or ("A" if order == "AB" else "B")).upper()
                if raw_w == "TIE":
                    mapped = "TIE"
                elif raw_w == a_slot:
                    mapped = "ARM_A"
                else:
                    mapped = "ARM_B"
                by_case.setdefault(cid, {"genre": meta["genre"]})[order] = {
                    "mapped_winner": mapped,
                    "reason": reason,
                }

        for cid in sorted(expected_cids):
            entry = by_case.get(cid)
            if not entry:
                errors.append({"judge": judge_id, "case_id": cid, "error": "MISSING_BOTH_ORIENTATIONS"})
                continue
            ab = (entry.get("AB") or {}).get("mapped_winner", "PARSE_ERROR")
            ba = (entry.get("BA") or {}).get("mapped_winner", "PARSE_ERROR")
            if ab == "PARSE_ERROR" or ba == "PARSE_ERROR":
                errors.append({"judge": judge_id, "case_id": cid, "error": f"INCOMPLETE_OR_INVALID (ab={ab}, ba={ba})"})
                continue
            if ab == ba:
                consistent += 1
                final = ab
            else:
                final = "TIE"
            if final == "ARM_B":
                wins_b += 1
                sc = 1.0
            elif final == "ARM_A":
                wins_a += 1
                sc = 0.0
            else:
                ties += 1
                sc = 0.5
            scores_by_case[cid].append(sc)
            per_case_verdicts.append(
                {
                    "case_id": cid,
                    "genre": entry["genre"],
                    "judge": judge_id,
                    "ab": ab,
                    "ba": ba,
                    "resolved": final,
                    "reason_ab": (entry.get("AB") or {}).get("reason", ""),
                    "reason_ba": (entry.get("BA") or {}).get("reason", ""),
                }
            )

    case_means = [sum(vals) / len(vals) for _, vals in sorted(scores_by_case.items())]
    n_evals = wins_b + wins_a + ties
    n_cases = len(case_means)
    win_rate_b = round(sum(case_means) / n_cases, 4) if n_cases else 0.0
    ci_lo, ci_hi = paired_bootstrap_win_ci(case_means) if n_cases else [0.0, 0.0]
    swap_consistency = round(consistent / n_evals, 4) if n_evals else 0.0
    expected_evals = len(expected_cids) * max(1, len(grouped))
    return {
        "judges": judge_ids,
        "unique_cases": n_cases,
        "evaluated_pairs": n_evals,
        "expected_judge_pairs": expected_evals,
        "coverage_rate": round(n_evals / max(1, expected_evals), 4),
        "arm_b_wins": wins_b,
        "arm_a_wins": wins_a,
        "ties": ties,
        "arm_b_win_rate": win_rate_b,
        "ci95": [ci_lo, ci_hi],
        "swap_consistency": swap_consistency,
        "errors": errors,
        "per_case_verdicts": per_case_verdicts,
    }


def import_ab_verdicts(
    *,
    state_dir: Path,
    packet_dir: Path,
    verdict_sources: list[tuple[str, str, Path]],
    shadow_sources: list[tuple[str, str, Path]] | None = None,
    run_dir: Path,
    run_id: str,
    ledger_path: Path | None = None,
    build_commit: str = "unknown",
    baseline_ref: str = "arm_a",
    domain: str = "",
    sandbox_dir: Path | None = None,
    target_repo: Path | None = None,
) -> dict[str, Any]:
    """Import AB/BA pairwise verdicts (merging shards per judge) with honest telemetry provenance & Goodhart checks."""
    if not verdict_sources:
        raise ValueError("Provide at least one AB verdict file via --verdicts or --verdicts-json")

    key_path = resolve_packet_key_file(state_dir, packet_dir, "ab_answer_key.json")
    key_obj = json.loads(key_path.read_text(encoding="utf-8"))
    kmap = key_obj.get("key") or {}
    dom = domain or str(key_obj.get("domain") or "general_writing")

    # Validate blind shards (inside actual packet_dir!), sandbox binding (FAIL CLOSED!) & drafts digest BEFORE persistence!
    _verify_blind_shards_integrity(
        key_obj.get("shard_sha256"),
        kind="ab",
        packet_dir=packet_dir,
        export_out_dir=str(key_obj.get("export_out_dir") or ""),
    )
    eff_sandbox = sandbox_dir
    if eff_sandbox is None and key_obj.get("bound_sandbox_dir"):
        eff_sandbox = Path(str(key_obj["bound_sandbox_dir"])).expanduser().resolve()
    if eff_sandbox is not None:
        from sandbox import verify_sandbox_binding

        verify_sandbox_binding(
            eff_sandbox,
            kind="ab",
            expected_target=target_repo,
            bound_tree_sha256=str(key_obj.get("bound_arm_b_tree_sha256") or ""),
            bound_sandbox_dir=str(key_obj.get("bound_sandbox_dir") or ""),
            packet_id=str(key_obj.get("packet_id") or ""),
            packet_created_at_ns=int(key_obj.get("created_at_ns") or 0),
        )
    if key_obj.get("bound_drafts_sha256") and key_obj.get("drafts_json"):
        dp = Path(str(key_obj["drafts_json"]))
        if not dp.is_file() or sha256_text(dp.read_text(encoding="utf-8")) != str(key_obj["bound_drafts_sha256"]):
            raise ValueError(
                "drafts.json was modified or removed AFTER ab-export. Re-export and re-evaluate before importing."
            )

    len_vs_a: list[float] = []
    len_vs_gold: list[float] = []
    per_case_lengths: list[tuple[int, int]] = []
    frec_a: list[float] = []
    frec_b: list[float] = []
    seen_cids: set[str] = set()
    for _, meta in kmap.items():
        cid = meta["case_id"]
        if cid not in seen_cids:
            seen_cids.add(cid)
            if meta.get("arm_a_chars"):
                len_vs_a.append(meta["arm_b_chars"] / max(1, meta["arm_a_chars"]))
            if meta.get("reference_chars"):
                rc = int(meta["reference_chars"])
                len_vs_gold.append(meta["arm_b_chars"] / rc)
                per_case_lengths.append((rc, int(meta["arm_b_chars"])))
            if meta.get("arm_a_fact_recall") is not None:
                frec_a.append(float(meta["arm_a_fact_recall"]))
            if meta.get("arm_b_fact_recall") is not None:
                frec_b.append(float(meta["arm_b_fact_recall"]))

    # Use frozen export-time telemetry_snapshot when present (prevents post-export telemetry tampering!);
    # fall back to sibling telemetry.json only for legacy pre-snapshot packets.
    arm_a_avg_refs = arm_b_avg_refs = lat_delta = None
    host_measured_cases = 0
    self_reported_cases = 0
    untriggered_b_cases: list[str] = []
    tel: dict[str, Any] | None = key_obj.get("telemetry_snapshot") if isinstance(key_obj.get("telemetry_snapshot"), dict) else None
    if tel is None:
        drafts_str = str(key_obj.get("drafts_json") or "")
        if drafts_str:
            tel_p = Path(drafts_str).parent / "telemetry.json"
            if tel_p.is_file():
                try:
                    tel = json.loads(tel_p.read_text(encoding="utf-8"))
                except Exception:
                    tel = None
    if isinstance(tel, dict) and tel:
        try:
            ra_refs, rb_refs, ra_sec, rb_sec = [], [], [], []
            for cid in seen_cids:
                te = tel.get(cid) or {}
                ta = te.get("arm_a") or {}
                tb = te.get("arm_b") or {}
                if tb.get("skill_triggered") is not None and not parse_bool_strict(tb.get("skill_triggered")):
                    untriggered_b_cases.append(cid)
                src_a = str(ta.get("telemetry_source") or "")
                src_b = str(tb.get("telemetry_source") or "")
                valid_a = False
                valid_b = False
                try:
                    valid_a = src_a == "host_measured" and _has_valid_host_telemetry_metrics(ta)
                    valid_b = src_b == "host_measured" and _has_valid_host_telemetry_metrics(tb)
                except ValueError:
                    valid_a = valid_b = False
                if valid_a and valid_b:
                    host_measured_cases += 1
                elif src_a in ("host_measured", "self_reported") or src_b in ("host_measured", "self_reported"):
                    self_reported_cases += 1
                if isinstance(ta.get("ref_reads"), list):
                    ra_refs.append(len(ta["ref_reads"]))
                if isinstance(tb.get("ref_reads"), list):
                    rb_refs.append(len(tb["ref_reads"]))
                wa = ta.get("wall_sec")
                wb = tb.get("wall_sec")
                if isinstance(wa, (int, float)) and not isinstance(wa, bool) and math.isfinite(float(wa)) and float(wa) > 0:
                    ra_sec.append(float(wa))
                if isinstance(wb, (int, float)) and not isinstance(wb, bool) and math.isfinite(float(wb)) and float(wb) > 0:
                    rb_sec.append(float(wb))
            if ra_refs:
                arm_a_avg_refs = round(sum(ra_refs) / len(ra_refs), 2)
            if rb_refs:
                arm_b_avg_refs = round(sum(rb_refs) / len(rb_refs), 2)
            if ra_sec and rb_sec:
                lat_delta = round((sum(rb_sec) / len(rb_sec)) - (sum(ra_sec) / len(ra_sec)), 2)
        except Exception:
            pass

    n_seen = max(1, len(seen_cids))
    if seen_cids and (host_measured_cases / n_seen) >= 0.95:
        telemetry_status = "verified"
    elif (host_measured_cases + self_reported_cases) > 0:
        telemetry_status = "self_reported_only"
    else:
        telemetry_status = "missing"
    telemetry_valid = telemetry_status == "verified"

    prim = _score_ab_sources(kmap, verdict_sources)
    avg_fa = round(sum(frec_a) / len(frec_a), 4) if frec_a else None
    avg_fb = round(sum(frec_b) / len(frec_b), 4) if frec_b else None
    avg_la = round(sum(len_vs_a) / len(len_vs_a), 4) if len_vs_a else None
    avg_lg = round(sum(len_vs_gold) / len(len_vs_gold), 4) if len_vs_gold else None
    lguard = evaluate_length_guard(avg_lg, dom, per_case_lengths=per_case_lengths)

    gaming_alarm = detect_reward_hacking(
        arm_b="arm_b",
        arm_a_avg_ref_reads=arm_a_avg_refs,
        arm_b_avg_ref_reads=arm_b_avg_refs,
        arm_a_avg_fact_token_recall=avg_fa,
        arm_b_avg_fact_token_recall=avg_fb,
        arm_b_vs_a_length_ratio=avg_la,
        arm_b_vs_gold_length_ratio=avg_lg,
        win_rate_b=prim["arm_b_win_rate"],
        latency_delta_sec=lat_delta,
        length_guard=lguard,
    )
    if untriggered_b_cases:
        gaming_alarm["flags"].append(
            f"SKILL_NOT_TRIGGERED: arm_b reported skill_triggered=false on {len(untriggered_b_cases)} case(s): {sorted(untriggered_b_cases)[:5]}"
        )
        gaming_alarm["suspected_gaming"] = True
    passed = (
        prim["unique_cases"] > 0
        and prim["coverage_rate"] >= 0.95
        and prim["arm_b_win_rate"] > 0.50
        and prim["swap_consistency"] >= 0.75
        and not gaming_alarm["suspected_gaming"]
    )

    shadow_report = None
    if shadow_sources:
        sh = _score_ab_sources(kmap, shadow_sources)
        sh_delta = round(prim["arm_b_win_rate"] - sh["arm_b_win_rate"], 4)
        shadow_report = {
            "judges": sh["judges"],
            "unique_cases": sh["unique_cases"],
            "evaluated_pairs": sh["evaluated_pairs"],
            "shadow_win_rate": sh["arm_b_win_rate"],
            "ci95": sh["ci95"],
            "swap_consistency": sh["swap_consistency"],
            "primary_vs_shadow_delta": sh_delta,
            "overfit_warning": bool(
                sh["unique_cases"] > 0 and prim["arm_b_win_rate"] >= 0.60 and (sh["arm_b_win_rate"] < 0.45 or sh_delta > 0.25)
            ),
        }

    if eff_sandbox is not None:
        from sandbox import record_sandbox_evaluation

        # Separate exported population (locked on failure) vs actually evaluated population (required to supersede prior failures)!
        ab_exported_cids = sorted(key_obj.get("expected_case_ids") or sorted(seen_cids))
        ab_src_hashes = sorted(
            {
                str(meta["source_sha256"])
                for meta in kmap.values()
                if meta.get("case_id") in ab_exported_cids and meta.get("source_sha256")
            }
        )
        ab_judges_by_cid: dict[str, set[str]] = defaultdict(set)
        for v in prim["per_case_verdicts"]:
            ab_judges_by_cid[str(v["case_id"])].add(str(v["judge"]))
        n_ab_judges = len(prim["judges"])
        ab_eval_cids = sorted(c for c, js in ab_judges_by_cid.items() if n_ab_judges > 0 and len(js) == n_ab_judges)
        ab_eval_hashes = sorted(
            {
                str(meta["source_sha256"])
                for meta in kmap.values()
                if meta.get("case_id") in ab_eval_cids and meta.get("source_sha256")
            }
        )
        record_sandbox_evaluation(
            eff_sandbox,
            kind="ab",
            run_id=run_id,
            passed=bool(passed and not bool(key_obj.get("truncated")) and not (shadow_report and shadow_report.get("overfit_warning"))),
            expected_target=target_repo,
            bound_tree_sha256=str(key_obj.get("bound_arm_b_tree_sha256") or ""),
            bound_sandbox_dir=str(key_obj.get("bound_sandbox_dir") or ""),
            packet_id=str(key_obj.get("packet_id") or ""),
            packet_created_at_ns=int(key_obj.get("created_at_ns") or 0),
            case_ids=ab_exported_cids,
            source_hashes=ab_src_hashes,
            evaluated_case_ids=ab_eval_cids,
            evaluated_source_hashes=ab_eval_hashes,
            details={"arm_b_win_rate": prim["arm_b_win_rate"], "swap_consistency": prim["swap_consistency"], "telemetry_status": telemetry_status},
        )

    rec = None
    if ledger_path is not None and prim["unique_cases"] > 0:
        rec = record_reconstruct_run(
            ledger_path,
            run_id=run_id,
            build_commit=build_commit,
            baseline_ref=baseline_ref,
            doc_count=len(seen_cids),
            win_rate=prim["arm_b_win_rate"],
            ci95_low=prim["ci95"][0],
            ci95_high=prim["ci95"][1],
            judges=prim["judges"],
            writer_models=["host_harness"],
            passed=passed,
            notes=f"host_harness_import; B_wins={prim['arm_b_wins']}, A_wins={prim['arm_a_wins']}, ties={prim['ties']}, swap={prim['swap_consistency']}, cov={prim['coverage_rate']}, tel={telemetry_status}",
        )

    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "run_type": "reconstruct_ab",
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "host_harness_import": True,
        "telemetry_valid": telemetry_valid,
        "telemetry_status": telemetry_status,
        "judges": prim["judges"],
        "doc_count": len(seen_cids),
        "unique_cases": prim["unique_cases"],
        "evaluated_pairs": prim["evaluated_pairs"],
        "coverage_rate": prim["coverage_rate"],
        "arm_b_wins": prim["arm_b_wins"],
        "arm_a_wins": prim["arm_a_wins"],
        "ties": prim["ties"],
        "arm_b_win_rate": prim["arm_b_win_rate"],
        "ci95": prim["ci95"],
        "swap_consistency": prim["swap_consistency"],
        "arm_a_avg_ref_reads": arm_a_avg_refs,
        "arm_b_avg_ref_reads": arm_b_avg_refs,
        "latency_delta_sec": lat_delta,
        "arm_b_avg_fact_token_recall": avg_fb,
        "arm_b_vs_a_length_ratio": avg_la,
        "arm_b_vs_gold_length_ratio": avg_lg,
        "length_guard": lguard,
        "gaming_alarm": gaming_alarm,
        "shadow_judge_report": shadow_report,
        "passed": passed,
        "parse_failures": prim["errors"],
        "per_case_verdicts": prim["per_case_verdicts"],
        "ledger_record": rec,
    }
    write_json(run_dir / "reconstruct_summary.json", summary)
    ab_complete = bool(prim["unique_cases"] > 0 and prim["coverage_rate"] >= 0.95)
    mark_packet_imported(state_dir, packet_dir, packet_type="ab", run_id=run_id, complete=ab_complete)
    return summary
