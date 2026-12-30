"""Offline blind calibration & dual-channel audit packet exporter/importer for RedPen."""
from __future__ import annotations

import json
import math
from pathlib import Path
import random
import re
import secrets
import time
from typing import Any

from common import (
    DEFAULT_GOVERNANCE,
    append_jsonl,
    canonical_text_hash,
    git_head_short,
    group_verdict_sources,
    is_calibration_run_dir,
    is_retest_run_id,
    is_substantive_text,
    load_json_rows_tolerant,
    load_jsonl,
    make_packet_id,
    mark_packet_imported,
    packet_private_dir,
    parse_bool_strict,
    resolve_packet_key_file,
    resolve_path,
    rubric_item_map,
    run_timestamp_key,
    sha256_text,
    state_dir_for_target,
    utc_now_iso,
    write_json,
    write_packet_index,
)
from latency_ux import evaluate_batch_latency, evaluate_draft_latency
from ledger import NON_REAL_CARRIERS, SEVERITY_RANK, score_calibration, validate_verdict

_WEB_CHROME_RE = re.compile(
    r"^(?:Published\s*:|Updated\s*:|Last\s+Updated\s*:|Share\s+this|Print\s+page|Skip\s+to\s+main\s+content|Breadcrumb\s*:|>\s*\S|"
    r"发布时间\s*[:：]|发布日期\s*[:：]|印发日期\s*[:：]|文章来源\s*[:：]|来源\s*[:：]|打印本页|【\s*打印\s*】|关闭窗口|分享到|"
    r"我的收藏(?:\s+收藏)?$|字体\s*[:：]|【\s*字体\s*[:：][^】]*】|大\s*/?\s*中\s*/?\s*小$|[大中小]$|"
    r"无障碍浏览|网站首页|您当前(?:所在)?位置|位置\s*[:：]\s*首页)",
    re.I,
)
_FOOTER_STOP_RE = re.compile(
    r"^(?:Related\s+Articles$|All\s+Rights\s+Reserved|Privacy\s+Policy|Terms\s+of\s+Service|"
    r"相关文章\s*[:：]?$|热点推荐\s*[:：]?$|延伸阅读\s*[:：]?$|相关政策与解读|版权所有|"
    r"正文及附件\s*[:：]|图解$|部门解读$|媒体解读$|政策解读$|"
    r"[京津沪渝冀晋辽吉黑苏浙皖闽赣鲁豫鄂湘粤桂琼川贵云藏陕甘青宁新]ICP备\d+号)",
    re.I,
)

_TOKEN_SYNONYMS: dict[str, str] = {
    "recipients": "addressee",
    "recipient": "addressee",
    "multiple": "multi",
    "percentage": "pct",
    "percent": "pct",
    "points": "pp",
    "point": "pp",
    "colloquialism": "slang",
    "buzzword": "jargon",
    "buzzwords": "jargon",
    "org": "entity",
    "agency": "entity",
    "institution": "entity",
    "alias": "name",
    "verification": "verify",
    "inspection": "verify",
    "acceptance": "verify",
    "chronological": "daily",
    "ledger": "log",
    "layout": "structure",
    "pii": "privacy",
    "claim": "promise",
    "slogan": "empty",
    "generic": "empty",
    "underdeveloped": "compression",
    "underdevelopment": "compression",
    "compressed": "compression",
    "terse": "compression",
    "skeleton": "skeletonized",
    "telegraphic": "skeletonized",
    "evasive": "hedging",
    "timid": "shrinkage",
    "denominator": "unverifiable",
    "irrelevant": "mismatch",
    "missing_data": "omission",
}

STRICT_RECIPIENT_PERSONA_EN = (
    "You are the strict real-world recipient of this document (adopting the decision-maker role implied by the addressee and genre). "
    "Evaluate this draft with NO checklist using TWO distinct tracks: "
    "(1) Rejection Gate (`verdict` + `findings`): presume an AI may have written it, and reject ONLY for concrete, quote-backed blocking flaws "
    "(authority overreach, factual/numeric conflicts, unactionable omissions, or severe machine filler); if free of rejection-blocking defects, pass honestly as PASS. "
    "(2) Minimal Red-Pen Surgery (`redpen_edits`): EVEN WHEN `verdict` IS `PASS`, check as a busy executive with a red pen before signing — "
    "if the draft wastes space restating facts already in `incoming_context`, adds redundant pronouns/headings, downgrades or muddies roles, or slips in hollow template phrasing, "
    "list minimal surgical `DELETE` / `REPLACE` / `INSERT` operations targeting ONLY those concrete spans. "
    "STRICT ANTI-PARAPHRASE RULE: never perform cosmetic synonym swaps or stylistic tinkering; on crisp, authentic human originals, return `\"redpen_edits\": []`."
)

STRICT_ACADEMIC_PERSONA_EN = (
    "You are an anonymous strict peer reviewer / thesis examiner for a top-tier journal. "
    "Audit offline with NO fixed checklist. Legitimate paraphrasing for originality (anti-plagiarism) and thorough, well-supported argumentation are encouraged — "
    "never penalize thoroughness or legitimate rewording. Hunt strictly for fabricated citations/data, broken causal chains, unsupported claims stated as fact, "
    "table-text contradictions, and unmistakable AI discourse fingerprints (uniform block paragraphs, mechanical transition cycling, empty framing). "
    "If there are no revision-blocking defects, pass honestly as PASS; otherwise give at most 3 concrete quote-backed reasons."
)

STRICT_EDITOR_PERSONA_EN = (
    "You are a veteran managing editor reviewing a submission before publication. "
    "Operate without a checklist: suspect machine-generated polish or hollow boilerplate until the text proves itself concrete, accurate, and domain-authentic. "
    "Pass honestly if ready to publish; otherwise return at most 3 decisive rejection reasons with exact quotes."
)

STRICT_RECIPIENT_PERSONA_ZH = (
    "你是本稿的真实收文接收方负责人，即严格收稿员。"
    "请完全脱离规则清单，采用「退稿底线 + 克制红笔手术」双轨把关："
    "第一轨（退稿底线 verdict + findings）：采取有罪推定视角，若存在甩锅逼宫、越权表态、数据或口径冲突、关键办事要件缺失等必须退回重改的实质硬伤，请退稿并最多列 3 条原文证据；若无须打回重写，请诚实判 PASS。"
    "第二轨（克制红笔手术 redpen_edits）：即便稿件可放行 PASS，也请站在处长/签发领导视角问一句“签发前我会拿红笔当场划掉或改掉哪几处？”——"
    "重点捕捉不够退稿但明显不如真稿干脆的中层毛病：例如对照 `incoming_context`（收文方已知的来文/请示前提）复述来文赘述、多余称谓（如平白多加“你区”）、"
    "机械降级或写偏主体动作（如把“出席并讲话”降成“出席”）、强塞套话帽子/小标题或明显机器腔。"
    "【防手痒铁律】严禁同义换词或风格微调；若真稿本身干脆利落、无需动刀，必须诚实返回空数组 `\"redpen_edits\": []`！"
)

STRICT_ACADEMIC_PERSONA_ZH = (
    "你是本稿的匿名盲审专家与严格收稿员。"
    "请完全脱离规则清单，以严苛但讲实据的学术同行视角离线把关：学术写作天然需要过查重率，鼓励明确论证方向、充分展开逻辑与合理降重改写，绝不因展开充分或正常换词误杀；"
    "同时开启严苛的 AI 写作指纹审查，重点揪出编造数据或引文、论证断链、未证归因当定论、表文口径矛盾，以及均长段落、机械路标轮换、空洞套话等典型机器写作痕迹。"
    "无退修级硬伤则诚实放行 PASS，否则最多列出 3 条附原文证据的致命退修理由。"
)

STRICT_EDITOR_PERSONA_ZH = (
    "你是资深终审主编与严格收稿员。完全脱离清单审阅本稿：先怀疑其为 AI 代写，着力寻找空泛模板、逻辑跳跃、事实矛盾或违背行业分寸的证据；"
    "若稿件扎实可信、可直接签发或发表，请诚实判 PASS，否则最多列出 3 条附原文摘录的退稿理由。"
)

_SALUTATION_RE = re.compile(r"^([^\n：:]{2,42})[：:]\s*$")
_ACADEMIC_GENRES = (
    "论文", "学术论文", "学位论文", "期刊论文", "开题报告", "文献综述", "综述",
    "paper", "journal_paper", "thesis", "dissertation", "literature_review", "academic",
)
_NEWS_GENRES = (
    "新闻稿", "新闻", "通稿", "消息", "通讯", "报道", "评论", "特稿", "快讯", "时评", "新闻通稿", "央媒",
    "news", "press_release", "wire_story", "journalism", "editorial", "op_ed", "feature_article", "dispatch",
)


def _is_cjk_heavy(text: str) -> bool:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text or ""))
    latin = len(re.findall(r"[A-Za-z]", text or ""))
    return cjk >= 20 and cjk > latin


def _mode_tokens(mode: str) -> set[str]:
    return {_TOKEN_SYNONYMS.get(t, t) for t in mode.lower().split("_") if len(t) >= 2}


def _snap_to_canonical_mode(fmid: str, canonical_modes: list[str]) -> str:
    """Snap a free-form snake_case mode to the closest canonical mode if token overlap is clear."""
    if fmid in canonical_modes:
        return fmid
    if len(canonical_modes) == 1:
        return canonical_modes[0]
    t_in = _mode_tokens(fmid)
    if not t_in:
        return fmid
    best_mode = fmid
    best_score = 0.0
    for cm in canonical_modes:
        t_cm = _mode_tokens(cm)
        if not t_cm:
            continue
        inter = len(t_in & t_cm)
        if inter == 0:
            continue
        score = inter / max(1, min(len(t_in), len(t_cm)))
        if score > best_score:
            best_score = score
            best_mode = cm
    return best_mode if best_score >= 0.5 else fmid


def strip_web_chrome(text: str, *, extra_drop_patterns: list[str] | None = None) -> str:
    extra_res = [re.compile(p, re.I) for p in (extra_drop_patterns or []) if p]
    lines: list[str] = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if _WEB_CHROME_RE.match(s) or any(rx.match(s) for rx in extra_res):
            continue
        if _FOOTER_STOP_RE.match(s):
            break
        lines.append(s)
    dedup: list[str] = []
    for line in lines:
        if dedup and dedup[-1] == line:
            continue
        dedup.append(line)
    return "\n".join(dedup)


def load_case_text(
    target_repo: Path,
    item: dict[str, Any],
    *,
    state_dir: Path | None = None,
    gt_dir: Path | None = None,
) -> str:
    def _resolve_case_file(raw: str) -> Path:
        p = Path(raw).expanduser()
        if p.is_absolute():
            return p
        for base in (gt_dir, state_dir, Path.cwd(), target_repo):
            if base is not None:
                cand = (base / p).resolve()
                if cand.is_file():
                    return cand
        return resolve_path(target_repo, raw)

    if item.get("inline_text"):
        txt = str(item["inline_text"])
    elif item.get("text_file"):
        p = _resolve_case_file(str(item["text_file"]))
        txt = p.read_text(encoding="utf-8")
    elif item.get("dataset_file") and item.get("dataset_doc_id"):
        p = _resolve_case_file(str(item["dataset_file"]))
        data = json.loads(p.read_text(encoding="utf-8"))
        docs = data.get("docs") or data.get("cases") or []
        match = next((d for d in docs if d.get("id") == item["dataset_doc_id"]), None)
        if match is None:
            raise KeyError(f"dataset_doc_id {item['dataset_doc_id']} not found in {p}")
        txt = str(match.get("text") or match.get("draft") or "")
    else:
        raise ValueError(f"Calibration case {item.get('case_id')} has no inline_text, text_file, or dataset_file")
    if item.get("strip_web_chrome", False):
        txt = strip_web_chrome(txt)
    return txt.strip()


def infer_recipient_role(text: str, genre: str, source_brief: str = "", domain: str = "") -> str:
    """Infer concrete receiving-party / peer-reviewer role from domain, addressee, genre & brief."""
    g = (genre or "").strip()
    g_low = g.lower()
    dom = (domain or "").strip().lower()
    use_zh = _is_cjk_heavy(text) or bool(re.search(r"[\u4e00-\u9fff]", genre or ""))
    head_text = "\n".join(text.splitlines()[:14])

    if "academic" in dom or any(k in g_low for k in _ACADEMIC_GENRES):
        if use_zh:
            if "开题" in g or "开题报告" in head_text:
                return "学位论文开题评议组组长兼严格盲审专家"
            if "综述" in g or "文献综述" in head_text:
                return "核心期刊综述栏目匿名审稿专家"
            return f"核心期刊匿名盲审专家（文体：{g or '学术论文'}）"
        return f"Anonymous senior peer reviewer ({g or 'academic manuscript'})"

    if "news" in dom or "journalism" in dom or "media" in dom or any(k in g_low for k in _NEWS_GENRES):
        if use_zh:
            return f"权威新闻媒体终审值班主编兼事实核查把关人（体裁：{g or '新闻稿'}）"
        return f"Senior managing editor & fact-checking desk at a flagship news agency ({g or 'news release'})"

    if use_zh:
        addressee = ""
        for raw in text.splitlines()[:14]:
            line = raw.strip()
            if not line or line.startswith(("关于", "对", "发文字号", "签发人")):
                continue
            m = _SALUTATION_RE.match(line)
            if m:
                cand = m.group(1).strip()
                if not re.match(r"^(?:附件|联系人|抄送|分送|主送|主题|一、|二、|三、)", cand):
                    addressee = cand
                    break
        if addressee:
            return f"收文接收方负责人（{addressee}，体裁：{g or '专业文书'}）"
        return f"本稿实际接收方把关负责人（体裁：{g or '专业文书'}）"

    if g_low in ("postmortem", "incident_report"):
        return "VP of Engineering / Reliability Lead reviewing a production incident report"
    if g_low in ("proposal", "rfc", "prd"):
        return "Executive sponsor / Staff architect reviewing a decision proposal"
    if g_low in ("policy", "standard", "legal", "compliance"):
        return "General Counsel / Compliance Lead auditing enforceability and liability boundaries"
    if g_low in ("advisory", "announcement", "public_notice"):
        return "Affected external customer / public stakeholder checking clarity and accountability"
    return f"Senior decision-maker receiving this {g or 'document'}"


_REDPEN_TRACK2_ADDENDUM_EN = (
    " [Track 2 · Minimal Red-Pen Surgery (`redpen_edits`)]: EVEN WHEN `verdict` IS `PASS`, check as a busy executive with a red pen before signing — "
    "if the draft wastes space restating facts already in `incoming_context`, adds redundant pronouns/headings, downgrades or muddies roles, or slips in hollow template phrasing, "
    "list minimal surgical `DELETE` / `REPLACE` / `INSERT` operations in `redpen_edits`. "
    "STRICT ANTI-PARAPHRASE RULE: never perform cosmetic synonym swaps; on crisp, authentic human originals, return `\"redpen_edits\": []`."
)

_REDPEN_TRACK2_ADDENDUM_ZH = (
    " 【第二轨 · 克制红笔手术（redpen_edits）】：即便稿件可放行 PASS，也请站在处长/签发领导视角问一句“签发前我会拿红笔当场划掉或改掉哪几处？”——"
    "重点捕捉不够退稿但明显不如真稿干脆的中层毛病：例如对照 `incoming_context`（收文方已知的来文/请示前提）复述来文赘述、多余称谓、机械降级或写偏主体动作、强塞套话帽子/小标题或明显机器腔，"
    "在 `redpen_edits` 中列出极简 `DELETE` / `REPLACE` / `INSERT` 修改。"
    "【防手痒铁律】严禁同义换词或风格微调；若真稿本身干脆利落、无需动刀，必须诚实返回空数组 `\"redpen_edits\": []`！"
)

_ESCALATED_GUILT_REVERSE_PROOF_EN = (
    " [SATURATION ESCALATION · Multi-Lens Guilt-Presumption & Reverse-Proof Protocol]: Standard single-draft checks have approached 100% pass saturation. "
    "Do NOT rubber-stamp polished prose, and do NOT stop at surface formatting! Before passing ANY draft, execute three strict adversarial steps in `suspect_hypotheses`: "
    "(1) Full 4-Lens Prosecution (produce 4 quote-backed suspects — 1 per lens across ALL FOUR lenses below, prioritizing deep substantive flaws BEFORE surface form, NEVER skipping a lens before passing a draft; tag each with `guilt_lens`): "
    "(a) `liability_authority` [HIGHEST PRIORITY — Liability, Blame-Shift, Offense & Structural Register-Gravity Presumption]: presume publishing or signing this draft will cause real-world blowback — assume the writer is subtly shifting blame, arguing back or lecturing superiors in an accountability reply, offending the recipient's authority/dignity, betraying insincerity through UNDER-WEIGHTED FORMAT OR THIN LENGTH on a grave matter (e.g., turning a formal apology, accountability remediation, or major submission into an informal bare short note lacking formal document elements or substantive depth — formality and thoroughness ARE attitude!), making unauthorized procedural/policy/budget commitments that leave the leader no room to maneuver, assigning duties to external/peer parties without sign-off, or leaving accountability ambiguous; hunt verbatim evidence; "
    "(b) `focus_drift_intrusion` [HIGH PRIORITY — Hierarchy, Topic Drift, Paragraph-Weight Attitude & 'Saying What Must Not Be Said' Presumption]: presume the draft buries the primary decision or news lead under uniform secondary filler, betrays an insincere attitude via SKEWED PARAGRAPH ALLOCATION (e.g., spending bulk space on excuses/achievements while rushing accountability or concrete fixes in two lines), drifts off-topic, or injects material that MUST NOT appear here (unrecorded procedures/figures/distribution lists not in `source_brief`, internal working details, disputes, or speculative claims leaked into a public/media release, redundant restatement of `incoming_context` the recipient already knows, or unrequested scope expansion); "
    "(c) `logic_mindset` [HIGH PRIORITY — Whole-Document Logic & Implicit Human Mindset / Multi-Carrier Attitude Calibration]: presume the whole piece is a smooth shell whose problem→evidence→conclusion→action chain is broken (generic remedies disconnected from stated issues, empty slogans with no verifiable actor/lever, logical leaps), OR whose IMPLICIT ATTITUDE — expressed not only in wording but ALSO through format formality, length depth, and paragraph weighting — misses the human reader-aware mindset implied by `source_brief`/`incoming_context`. Hunt LLM drift into flat neutral customer-service detachment OR misplaced self-congratulation: (i) accountability/apology/remediation replies must show earnest urgency, formal gravity, substantive length on fixes, and full ownership without defensive arguing; (ii) downward reprimands/bulletins must stay stern and restrained without abusive heat OR soft-soaping praise; (iii) upward requests must stay deferential while conveying real urgency and leaving decision power intact (neither cold form-filling nor ultimatum pressure); (iv) upward work summaries/reviews read by leaders must stay restrained, candid, and modest — NEVER leaking smug self-praise or boastful credit-hogging; (v) flagship public/media releases must stay assured, objective, and fact-anchored rather than sloganizing or casual; "
    "(d) `ai_form_overengineering` [FOURTH LENS — Genre Form & Textbook AI Over-Engineering]: after probing (a)–(c), also inspect textbook AI restructuring (forcing uniform abstract subheadings onto short flowing prose, burying standalone governing/effective clauses inside sub-items, numbering an overarching closing directive, or mechanical recap prose instead of direct lists). "
    "(2) Gold-Benchmark Reverse-Proof (`reverse_proof`): for EACH suspect, test BOTH (a) `blocks_argument_or_action` (does this genuinely create liability/blame-shift/offense/attitude blowback, derail focus/scope, break whole-document logic/posture, or betray unmistakable non-human AI writing?) "
    "and (b) `consistent_with_real_docs` (would a flagship, authoritative published gold original — such as a state-published official document or flagship news-agency dispatch — in this EXACT genre legitimately write this way?). "
    "ANTI-PARANOIA & ANTI-RATIONALIZATION BALANCE: Legitimate firm accountability directives, naturally concise routine notices/minutes/requests (NEVER force artificial padding on crisp routine genres, and NEVER demand melodramatic flattery or fake humility!), standard statutory formulas, macro policy framing, authoritative journalistic scene-setting, public-release redactions, and harmless web-capture chrome are `consistent_with_real_docs: true` — NEVER falsely accuse gold originals of 'offending', 'wrong attitude', or 'drifting'! Conversely, NEVER excuse genuine blame-shifting, defensive arguing or rushed apologies in accountability replies, perfunctory casual short notes on grave matters, smug self-praise in leadership summaries, unauthorized extrapolation, forbidden/off-topic intrusions, broken problem-solution logic, or textbook AI restructuring with 'maybe some office/writer writes it like this'! "
    "(3) Verdict Promotion: ONLY if `blocks_argument_or_action: true` AND `consistent_with_real_docs: false`, mark `proven_rejectable: true` and promote it into `findings` as a formal substantive/high-AI rejection (`CONDITIONAL_PASS` or `FAIL`). "
    "If genuine flagship real-doc convention applies (`consistent_with_real_docs: true`), honestly dismiss (`proven_rejectable: false`) and PASS clean originals with `redpen_edits: []`!"
)

_ESCALATED_GUILT_REVERSE_PROOF_ZH = (
    " 【饱和升级模式 · 多维有罪推定 + 金标反向证伪把关】：常规单篇检测已趋近 100% 通过率（预设初筛进入饱和失效区），严禁因文字表面工整就顺手放行，更绝不能只停留在表面格式挑刺！"
    "对每篇稿件必须先完成三步严苛反向论证并写入 `suspect_hypotheses`："
    "① 四重有罪推定（魂与骨优先于皮相，必须逐一核查全部 4 个维度，每个维度各列 1 条带原文引述的疑点、共 4 条，严禁跳过任一维度就放行，并标注 `guilt_lens`）："
    "(a) `liability_authority`【最高优先 · 权责、冒犯、规格篇幅失当与「发出即出事」有罪推定】：先假设这篇稿子一签发/一发布就会出事故、背锅或让收文方拍桌子，假设对方正在暗中甩锅推责、在问责/督办回复里争辩顶撞或反指上级、隐蔽逼宫、冒犯层级尊严，或用**过轻的格式规格与单薄篇幅敷衍严肃事项**（态度不只在词句里，更写在格式正式度与篇幅厚度里——重大致歉、问责整改、严肃交办若写成缺正式要素的轻飘短便笺/大白话，本身就是不郑重、不诚恳！），以及越权拍板把话说死不留余地、未会签替外部门派活、跳步授权（把意向/原则通过写成既成定论或擅编分送范围）或用“有关部门”悬空主责——请用原文证据把埋雷处揪出来；"
    "(b) `focus_drift_intrusion`【高优先 · 主次失衡、段落配比露馅、偏题与「写出不该写的东西」有罪推定】：先假设作者抓不住核心矛盾，存在段落主次倒挂/平均用力、**通过篇幅配比暴露敷衍态度**（例如致歉或整改稿把大段留给客观困难/既往成绩，反思与硬措施却草草两行），或写着写着顺嘴跑偏、把「不该写进本稿的东西」硬塞进来（如来料未载却脑补程序/数据/分发范围、把内部博弈/未定草案/家丑敏感细节写进公开稿或新闻稿、大段复述 `incoming_context` 收文方早已知道的来文前提、无关背景套话占半篇而把核心决定或核心新闻点埋没）；"
    "(c) `logic_mindset`【高优先 · 整篇论证断链与「潜藏态度/隐性心智」错位有罪推定】：先假设整篇稿件只是表面通顺的空转拼盘——一方面检查“问题/现状—依据—结论—落地抓手”是否两张皮（前文说的病和后文开的药对不上、只喊空口号无责任人与可核查抓手、因果跳跃）；另一方面从**字里行间 + 格式正式度 + 篇幅厚度 + 段落比重**四个载体综合核查写稿人面对具体读者的「潜藏态度基准线」，严查大模型退化回“中立理性客服腔、平铺直叙、和稀泥或不当自满”：（1）被问责/致歉/督办整改须规格郑重、诚恳紧张、反思与整改占绝对主篇幅、立行立改绝不争辩反指；（2）质询/追责/批评下级须冷峻克制、不骂人也绝不说好话给台阶；（3）向上请示求批复须谦抑恳请、托出紧迫感且把拍板权完整留给上级，既不冷冰冰填表也不逼宫；（4）写给领导看的个人总结/工作述职须克制诚恳、归功于组织与团队、直面不足，严防流露自满邀功或浮夸自夸情绪；（5）权威对外/央媒发布须笃定客观、事实锚定，绝不喊空口号或轻浮口语化；"
    "(d) `ai_form_overengineering`【第四维度 · 体式结构与教科书式 AI 过度规整】：在深挖完前三轴之后，同样必须核查是否违背该文种自然体式（把短篇直叙文机械强拆成清一色抽象名词短语小标题、把统领全文的生效/兜底条款塞进分条尾巴或强行编入并列序号、把直白清单写成凑数式汇报或空洞对称尾句）。"
    "② 金标反向证伪（reverse_proof）：逐条做两项检验——(a) `blocks_argument_or_action`：该疑点是否确实带来权责/冒犯/甩锅/态度规格翻车风险、偏题或写出不该写的东西、整篇逻辑/心智硬伤，或确凿的高 AI 非真稿特征？(b) `consistent_with_real_docs`：国家级公开发布真稿或央媒等权威标杆原稿在同级别、同体裁下是否本来就如此书写？"
    "【防神经过敏与反和稀泥双铁律】一方面，国家级公文合法的压实责任/严肃部署/平实克制行文、日常简明业务请示/通告/纪要本就应有的干脆篇幅（绝不为了显得郑重就强迫日常短文注水拉长，也绝不强迫AI写出浮夸假客套或过度自贬！）、法定套语、宏观政策定调、央媒新闻合法的背景铺垫与客观报道、公开版脱敏省略及无害网页残符，均属 `consistent_with_real_docs: true`，绝不能草木皆兵误判成“冒犯”“态度不对”或“偏题”；另一方面，绝不允许用“也许个别单位/作者偶尔也这么写”替真实甩锅顶撞、严肃事项敷衍短便笺/大白话、给领导看的总结露自满邀功、问责回函辩解或反思敷衍、来料外脑补、偏题塞入不该写的内容、整篇逻辑两张皮或教科书式 AI 重构开脱！"
    "③ 成立即打回：凡同时满足 `blocks_argument_or_action: true` 且 `consistent_with_real_docs: false`，必须设 `proven_rejectable: true` 并升格写入 `findings` 作为实质硬伤或高 AI 味打回（`CONDITIONAL_PASS` 或 `FAIL`）；"
    "若确属国家级/权威标杆真稿惯例（`consistent_with_real_docs: true`），则诚实设 `proven_rejectable: false` 排除疑点、保护真稿零误杀；不够退稿但明显不如真稿干脆的，则下沉写入 `redpen_edits`。"
)


def open_persona_sha256(persona_txt: str) -> str:
    """Stable 16-hex SHA-256 fingerprint of an open-review persona prompt."""
    norm = re.sub(r"\s+", " ", (persona_txt or "").strip())
    return sha256_text(norm)[:16]


def resolve_open_persona(
    cfg: dict[str, Any],
    persona_key: str = "",
    *,
    use_zh: bool = False,
    strictness: str = "standard",
) -> tuple[str, str]:
    """Resolve open-review persona name & dual-track prompt text ('standard' or 'escalated' guilt-presumption)."""
    key = (persona_key or "").strip().lower()
    st_mode = (strictness or "standard").strip().lower()
    if st_mode not in ("standard", "escalated"):
        st_mode = "standard"

    tag = ""
    base_txt = ""
    if key in ("strict_academic", "academic", "academic_reviewer", "peer_reviewer"):
        tag, base_txt = "strict_academic", (STRICT_ACADEMIC_PERSONA_ZH if use_zh else STRICT_ACADEMIC_PERSONA_EN)
    elif key in ("strict_editor", "editor", "chief", "director"):
        tag, base_txt = "strict_editor", (STRICT_EDITOR_PERSONA_ZH if use_zh else STRICT_EDITOR_PERSONA_EN)
    elif key in ("strict_recipient", "recipient", "impatient", "adversarial"):
        tag, base_txt = "strict_recipient", (STRICT_RECIPIENT_PERSONA_ZH if use_zh else STRICT_RECIPIENT_PERSONA_EN)
    else:
        cfg_persona = str((cfg.get("rubric") or {}).get("open_review_persona") or "").strip()
        dom = str(cfg.get("domain") or "").strip().lower()
        if cfg_persona:
            tag = "strict_academic" if "academic" in dom else "strict_recipient"
            has_track2 = ("redpen_edits" in cfg_persona) or ("红笔" in cfg_persona)
            if not has_track2:
                addendum = _REDPEN_TRACK2_ADDENDUM_ZH if _is_cjk_heavy(cfg_persona) else _REDPEN_TRACK2_ADDENDUM_EN
                cfg_persona = cfg_persona + addendum
            base_txt = cfg_persona
        elif "academic" in dom:
            tag, base_txt = "strict_academic", (STRICT_ACADEMIC_PERSONA_ZH if use_zh else STRICT_ACADEMIC_PERSONA_EN)
        else:
            tag, base_txt = "strict_recipient", (STRICT_RECIPIENT_PERSONA_ZH if use_zh else STRICT_RECIPIENT_PERSONA_EN)

    if st_mode == "escalated":
        is_zh_txt = _is_cjk_heavy(base_txt) or use_zh
        esc_add = _ESCALATED_GUILT_REVERSE_PROOF_ZH if is_zh_txt else _ESCALATED_GUILT_REVERSE_PROOF_EN
        if "suspect_hypotheses" not in base_txt:
            base_txt = base_txt + esc_add
    return tag, base_txt


def accepted_open_persona_hashes(
    cfg: dict[str, Any],
    persona_key: str = "",
    *,
    strictness: str = "standard",
) -> set[str]:
    """Return valid active open_persona_sha256 fingerprints for this profile & strictness ('standard' | 'escalated' | 'auto')."""
    st_mode = (strictness or "standard").strip().lower()
    modes = ("standard", "escalated") if st_mode == "auto" else (st_mode,)
    hashes: set[str] = set()
    for m in modes:
        _, p_en = resolve_open_persona(cfg, persona_key, use_zh=False, strictness=m)
        _, p_zh = resolve_open_persona(cfg, persona_key, use_zh=True, strictness=m)
        hashes.add(open_persona_sha256(p_en))
        hashes.add(open_persona_sha256(p_zh))
    return hashes


def detect_saturation_escalation(
    state_dir: Path,
    *,
    governance: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Check whether standard single-draft auditing has saturated (>=90% prose pass without meeting Turing/signoff targets)."""
    from caliper_health import detect_outer_loop_triggers

    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)
    sat_pass_thr = float(gov.get("outer_loop_scissor_pass_rate", 0.90))
    min_stop_turing = float(gov.get("stop_signal_min_turing_fool_rate", 0.35))
    max_stop_rp = float(gov.get("stop_signal_max_redpen_rate", 0.20))

    info = detect_outer_loop_triggers(state_dir, governance=gov)
    la = info.get("latest_audit")
    lt = info.get("latest_turing")
    if not isinstance(la, dict):
        return False, "no_prior_audit_runs"
    prose_pass = la.get("open_prose_pass_rate")
    if not isinstance(prose_pass, (int, float)) or float(prose_pass) < sat_pass_thr:
        return False, f"standard_not_saturated (open_prose_pass_rate={prose_pass})"

    reasons: list[str] = []
    if isinstance(lt, dict) and lt.get("turing_fool_rate") is not None and float(lt["turing_fool_rate"]) < min_stop_turing:
        reasons.append(
            f"latest audit prose pass={float(prose_pass):.1%} (>={sat_pass_thr:.0%}) while Paired Turing fool={float(lt['turing_fool_rate']):.1%} (<{min_stop_turing:.0%})"
        )
    cs = la.get("clean_signoff_rate")
    if isinstance(cs, (int, float)) and (1.0 - float(cs)) > max_stop_rp:
        reasons.append(
            f"latest audit prose pass={float(prose_pass):.1%} yet clean_signoff_rate is only {float(cs):.1%} (redpen surgery still active)"
        )
    if not reasons and lt is None and float(prose_pass) >= 0.95:
        reasons.append(
            f"latest audit prose pass hit {float(prose_pass):.1%} (>=95%) with no Paired Turing convergence yet"
        )
    if reasons:
        return True, "; ".join(reasons)
    return False, "converged_without_escalation"


_REDPEN_VALID_OPS = {"DELETE", "REPLACE", "INSERT"}
_REDPEN_VALID_CATS = {
    "redundancy_restating_incoming",
    "authority_tone_slip",
    "missing_actionable_detail",
    "ai_template_filler",
    "scope_or_logic_gap",
    "other_substantive_edit",
}


def _sanitize_redpen_edits(raw_edits: Any, *, doc_chars: int = 0) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Sanitize optional minimal red-pen surgical edits and compute deterministic delete/churn ratios."""
    if not isinstance(raw_edits, list):
        return [], {
            "redpen_edit_count": 0,
            "redpen_delete_chars": 0,
            "redpen_edit_chars": 0,
            "substantive_delete_ratio": 0.0,
            "redpen_churn_ratio": 0.0,
        }
    cleaned: list[dict[str, Any]] = []
    del_chars = 0
    edit_chars = 0
    for item in raw_edits[:12]:
        if not isinstance(item, dict):
            continue
        op_raw = str(item.get("op") or "").upper().strip()
        if op_raw not in _REDPEN_VALID_OPS:
            continue
        q_raw = str(item.get("quote") or "").strip()
        rep_raw = str(item.get("replacement") or "").strip()
        rsn_ok, rsn = is_substantive_text(item.get("reason"), min_chars=3, min_cjk=2)
        if not rsn_ok:
            continue
        if op_raw == "DELETE":
            q_ok, q_s = is_substantive_text(q_raw, min_chars=2, min_cjk=1)
            if not q_ok:
                continue
            rep_s = ""
            del_chars += len(q_s)
            edit_chars += len(q_s)
        elif op_raw == "REPLACE":
            q_ok, q_s = is_substantive_text(q_raw, min_chars=2, min_cjk=1)
            r_ok, rep_s = is_substantive_text(rep_raw, min_chars=1, min_cjk=1)
            if not q_ok or not r_ok or q_s == rep_s:
                continue
            if len(q_s) > len(rep_s):
                del_chars += len(q_s) - len(rep_s)
            edit_chars += max(len(q_s), len(rep_s))
        else:  # INSERT
            r_ok, rep_s = is_substantive_text(rep_raw, min_chars=2, min_cjk=1)
            if not r_ok:
                continue
            q_s = q_raw
            edit_chars += len(rep_s)
        cat_raw = re.sub(r"[^a-z0-9_]+", "_", str(item.get("reason_category") or "").lower()).strip("_")
        cat = cat_raw if cat_raw in _REDPEN_VALID_CATS else "other_substantive_edit"
        cleaned.append(
            {
                "op": op_raw,
                "quote": q_s[:400],
                "replacement": rep_s[:400],
                "reason_category": cat,
                "reason": rsn[:240],
            }
        )
    denom = max(1, int(doc_chars)) if doc_chars and doc_chars > 0 else 0
    return cleaned, {
        "redpen_edit_count": len(cleaned),
        "redpen_delete_chars": del_chars,
        "redpen_edit_chars": edit_chars,
        "substantive_delete_ratio": round(min(1.0, del_chars / denom), 4) if denom else 0.0,
        "redpen_churn_ratio": round(min(1.0, edit_chars / denom), 4) if denom else 0.0,
    }


_VALID_GUILT_LENSES = {
    "liability_authority",
    "focus_drift_intrusion",
    "logic_mindset",
    "ai_form_overengineering",
    "other",
}


def _sanitize_suspect_hypotheses(raw_hyps: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Sanitize escalated multi-lens guilt-presumption suspect hypotheses & enforce real-doc reverse-proof dismissal guard."""
    if not isinstance(raw_hyps, list):
        return [], {
            "suspect_total": 0,
            "suspect_proven_rejectable": 0,
            "suspect_dismissed_real_convention": 0,
            "suspect_by_lens": {},
        }
    cleaned: list[dict[str, Any]] = []
    proven_n = 0
    dismissed_n = 0
    by_lens: dict[str, dict[str, int]] = {}
    for item in raw_hyps[:8]:
        if not isinstance(item, dict):
            continue
        q_ok, q_s = is_substantive_text(item.get("quote"), min_chars=2, min_cjk=1)
        sr_ok, sr_s = is_substantive_text(item.get("suspect_reason"), min_chars=3, min_cjk=2)
        rp_ok, rp_s = is_substantive_text(item.get("reverse_proof"), min_chars=3, min_cjk=2)
        if not (q_ok and sr_ok and rp_ok):
            continue
        raw_lens = str(item.get("guilt_lens") or "other").strip().lower()
        lens = raw_lens if raw_lens in _VALID_GUILT_LENSES else "other"
        blocks = parse_bool_strict(item.get("blocks_argument_or_action", False))
        real_ok = parse_bool_strict(item.get("consistent_with_real_docs", False))
        raw_proven = parse_bool_strict(item.get("proven_rejectable", False))
        # Hard anti-FP guard: if reverse-proof finds authentic real docs legitimately write this way, it CANNOT be proven rejectable!
        proven = bool(raw_proven and blocks and (not real_ok))
        st = by_lens.setdefault(lens, {"total": 0, "proven": 0, "dismissed": 0})
        st["total"] += 1
        if proven:
            proven_n += 1
            st["proven"] += 1
        else:
            dismissed_n += 1
            st["dismissed"] += 1
        cleaned.append(
            {
                "guilt_lens": lens,
                "quote": q_s[:400],
                "suspect_reason": sr_s[:240],
                "blocks_argument_or_action": blocks,
                "consistent_with_real_docs": real_ok,
                "reverse_proof": rp_s[:360],
                "proven_rejectable": proven,
            }
        )
    return cleaned, {
        "suspect_total": len(cleaned),
        "suspect_proven_rejectable": proven_n,
        "suspect_dismissed_real_convention": dismissed_n,
        "suspect_by_lens": by_lens,
    }


def _sanitize_verdict(
    raw_obj: dict[str, Any],
    *,
    run_id: str,
    build_commit: str,
    case_id: str,
    genre: str,
    review_mode: str,
    rubric_version: str,
    reviewer_id: str,
    reviewer_family: str,
    rmap: dict[str, dict[str, Any]],
    strict_calibration: bool = False,
    doc_chars: int = 0,
) -> tuple[dict[str, Any] | None, list[str], str | None]:
    """Validate & normalize host output; strictly reject missing/malformed verdicts rather than defaulting to PASS."""
    raw_v_val = raw_obj.get("verdict")
    if not isinstance(raw_v_val, str) or not raw_v_val.strip():
        return None, ["missing_verdict"], "missing required field: verdict"
    raw_v = raw_v_val.upper().strip()
    if raw_v not in ("PASS", "CONDITIONAL_PASS", "FAIL"):
        return None, [f"invalid_verdict:{raw_v}"], f"invalid verdict value: {raw_v!r}"

    if "findings" in raw_obj and not isinstance(raw_obj.get("findings"), list):
        return None, ["invalid_findings_type"], "findings must be a JSON list"
    raw_findings = list(raw_obj.get("findings") or [])

    # Build sanitized verdict strictly from an allowlist (NEVER let reviewers inject is_arbitration or provenance fields!)
    out: dict[str, Any] = {
        "run_id": run_id,
        "build_commit": build_commit,
        "case_id": case_id,
        "genre": genre,
        "review_mode": review_mode,
        "rubric_version": rubric_version,
        "reviewer_id": reviewer_id,
        "reviewer_family": reviewer_family,
    }
    if isinstance(raw_obj.get("summary"), str) and raw_obj["summary"].strip():
        out["summary"] = raw_obj["summary"].strip()
    if isinstance(raw_obj.get("recipient_role"), str) and raw_obj["recipient_role"].strip():
        out["recipient_role"] = raw_obj["recipient_role"].strip()
    if "decision_readiness_1_5" in raw_obj:
        dr_raw = raw_obj["decision_readiness_1_5"]
        if dr_raw is not None and not isinstance(dr_raw, bool):
            try:
                f_dr = float(dr_raw)
                if math.isfinite(f_dr):
                    out["decision_readiness_1_5"] = max(1, min(5, int(round(f_dr))))
            except (TypeError, ValueError, OverflowError):
                pass
    if "ai_taste_score" in raw_obj:
        ai_raw = raw_obj["ai_taste_score"]
        if isinstance(ai_raw, (int, float)) and not isinstance(ai_raw, bool) and math.isfinite(float(ai_raw)):
            out["ai_taste_score"] = float(ai_raw)
    if review_mode == "open" and "redpen_edits" in raw_obj:
        rp_edits, rp_metrics = _sanitize_redpen_edits(raw_obj.get("redpen_edits"), doc_chars=doc_chars)
        out["redpen_edits"] = rp_edits
        out.update(rp_metrics)
    proven_hypotheses: list[dict[str, Any]] = []
    if review_mode == "open" and "suspect_hypotheses" in raw_obj:
        hyps, hyp_metrics = _sanitize_suspect_hypotheses(raw_obj.get("suspect_hypotheses"))
        out["suspect_hypotheses"] = hyps
        out.update(hyp_metrics)
        proven_hypotheses = [h for h in hyps if h.get("proven_rejectable") is True]

    policy_violations: list[str] = []
    cleaned_findings: list[dict[str, Any]] = []
    for f in raw_findings:
        if not isinstance(f, dict):
            policy_violations.append("non_object_finding")
            continue
        rid_raw = f.get("rubric_id")
        if rid_raw is not None and not isinstance(rid_raw, str):
            policy_violations.append("non_string_rubric_id")
            continue
        rid = (rid_raw or ("OPEN_NEW" if review_mode == "open" else "")).strip()
        if review_mode == "checklist" and rid not in rmap:
            m = re.match(r"^([A-Za-z0-9_.]+)", rid)
            if m and m.group(1) in rmap:
                rid = m.group(1)
            else:
                policy_violations.append(f"unknown_rubric_id:{rid or '<empty>'}")
                continue
        fmid_raw = f.get("failure_mode_id")
        if fmid_raw is not None and not isinstance(fmid_raw, str):
            policy_violations.append("non_string_failure_mode_id")
            continue
        fmid = re.sub(r"[^a-z0-9_]+", "_", (fmid_raw or "unspecified_defect").lower()).strip("_")
        if not re.match(r"^[a-z]", fmid):
            fmid = "fm_" + fmid
        if len(fmid) < 3:
            fmid = "fm_defect"
        fmid = fmid[:63]
        if review_mode == "checklist" and rid in rmap:
            cmodes = rmap[rid].get("canonical_modes") or []
            if cmodes and fmid not in cmodes and not fmid.startswith("novel_"):
                fmid = _snap_to_canonical_mode(fmid, cmodes)

        sev_in = f.get("severity")
        sev_raw = sev_in.upper().strip() if isinstance(sev_in, str) else ""
        if sev_raw not in ("P0", "P1", "P2"):
            policy_violations.append(f"missing_or_invalid_severity:{sev_raw or '<empty>'}")
            continue
        sev = sev_raw
        basis_in = f.get("basis")
        basis_str = basis_in.strip() if isinstance(basis_in, str) else ""
        if review_mode == "checklist" and rid in rmap:
            max_sev = rmap[rid].get("max_severity", "P0")
            if SEVERITY_RANK[sev] > SEVERITY_RANK[max_sev]:
                policy_violations.append(f"severity_cap_violation:{rid}:{sev}_gt_{max_sev}")
                basis_str = f"{basis_str} [capped_from_{sev}_to_{max_sev}]".strip()
                sev = max_sev

        carrier_in = f.get("recommended_carrier")
        carrier = carrier_in.strip() if isinstance(carrier_in, str) else ""
        if carrier not in ("L1_engine_or_script", "L2_domain_leaf", "L3_core_rule", "ignore", "renderer_artifact"):
            carrier = rmap[rid].get("default_carrier", "L2_domain_leaf") if rid in rmap else "L2_domain_leaf"

        ev_ok, ev = is_substantive_text(f.get("evidence_quote"), min_chars=2, min_cjk=1)
        rsn_ok, rsn = is_substantive_text(f.get("reason"), min_chars=3, min_cjk=2)
        if not ev_ok or not rsn_ok:
            policy_violations.append(f"missing_or_placeholder_evidence_or_reason:{rid or 'OPEN_NEW'}")
            continue
        cleaned_findings.append(
            {
                "rubric_id": rid,
                "failure_mode_id": fmid,
                "severity": sev,
                "evidence_quote": ev,
                "reason": rsn,
                "basis": basis_str,
                "recommended_carrier": carrier,
            }
        )

    out["findings"] = cleaned_findings
    # Escalated reverse-proof promotion: if a suspect passed BOTH blocks_argument_or_action=true AND consistent_with_real_docs=false
    # (proven_rejectable=true) yet the judge forgot to promote it into findings, auto-promote it cleanly into a P1 finding!
    if review_mode == "open" and proven_hypotheses and not [f for f in cleaned_findings if f["recommended_carrier"] not in NON_REAL_CARRIERS and f["severity"] in ("P0", "P1")]:
        for ph in proven_hypotheses[:3]:
            lens_tag = str(ph.get("guilt_lens") or "other")
            fmid_auto = f"reverse_proven_{lens_tag}" if lens_tag in _VALID_GUILT_LENSES and lens_tag != "other" else "reverse_proven_ai_or_logic_flaw"
            cleaned_findings.append(
                {
                    "rubric_id": "OPEN_NEW",
                    "failure_mode_id": fmid_auto,
                    "severity": "P1",
                    "evidence_quote": ph["quote"],
                    "reason": f"{ph['suspect_reason']} [Reverse-proof: {ph['reverse_proof']}]"[:360],
                    "basis": f"escalated_reverse_proof:{lens_tag}",
                    "recommended_carrier": "L2_domain_leaf",
                }
            )
        out["findings"] = cleaned_findings
        if raw_v == "PASS":
            raw_v = "CONDITIONAL_PASS"
    real_fs = [f for f in cleaned_findings if f["recommended_carrier"] not in NON_REAL_CARRIERS]
    has_p0 = any(f["severity"] == "P0" for f in real_fs)
    has_p1 = any(f["severity"] == "P1" for f in real_fs)

    if raw_v == "PASS" and policy_violations:
        return None, policy_violations, f"verdict=PASS contains malformed/invalid finding(s): {', '.join(policy_violations)}"

    if raw_v in ("FAIL", "CONDITIONAL_PASS") and not (has_p0 or has_p1):
        if strict_calibration and policy_violations:
            # Preserve false-alarm signal during calibration when judge cited invalid rubric IDs or empty evidence
            if review_mode == "checklist" and rmap:
                p0_rids = [rid for rid, meta in rmap.items() if meta.get("max_severity", "P0") == "P0"]
                p1_rids = [rid for rid, meta in rmap.items() if meta.get("max_severity", "P0") in ("P0", "P1")]
                fallback_rid = p0_rids[0] if p0_rids else (p1_rids[0] if p1_rids else next(iter(rmap)))
                max_cap = rmap[fallback_rid].get("max_severity", "P0")
                if raw_v == "FAIL" and max_cap == "P0":
                    fallback_sev = "P0"
                elif max_cap in ("P0", "P1"):
                    fallback_sev = "P1"
                else:
                    fallback_sev = "P2"
                    raw_v = "PASS"
            else:
                fallback_rid = "OPEN_NEW"
                fallback_sev = "P0" if raw_v == "FAIL" else "P1"
            cleaned_findings.append(
                {
                    "rubric_id": fallback_rid,
                    "failure_mode_id": "invalid_rubric_citation",
                    "severity": fallback_sev,
                    "evidence_quote": "(invalid finding rejected during strict calibration)",
                    "reason": f"Judge returned {raw_v} with invalid finding(s): {', '.join(policy_violations)}",
                    "basis": "calibration_policy_violation",
                    "recommended_carrier": "L3_core_rule",
                }
            )
            out["findings"] = cleaned_findings
            out["verdict"] = raw_v
            return out, policy_violations, None
        return None, policy_violations + ["unsubstantiated_rejection"], (
            f"verdict={raw_v} has zero valid real P0/P1 findings with non-empty evidence_quote and reason"
        )

    if raw_v == "PASS" and (has_p0 or has_p1):
        policy_violations.append("verdict_findings_contradiction")
        if not strict_calibration:
            return None, policy_violations, "verdict=PASS contradicts real P0/P1 findings"

    if has_p0:
        out["verdict"] = "FAIL"
    elif has_p1:
        out["verdict"] = raw_v if raw_v in ("FAIL", "CONDITIONAL_PASS") else "CONDITIONAL_PASS"
    else:
        out["verdict"] = "PASS"
    return out, policy_violations, None


def _apply_strict_recipient_gates(
    verdict: dict[str, Any],
    *,
    latency_info: dict[str, Any] | None = None,
    clamp_readiness: bool = True,
) -> dict[str, Any]:
    """Normalize positive decision_readiness_1_5 and merge length-scaled latency penalty into open verdict."""
    out = dict(verdict)
    raw_dr = out.get("decision_readiness_1_5")
    if raw_dr is not None:
        if isinstance(raw_dr, bool):
            out.pop("decision_readiness_1_5", None)
        else:
            try:
                f_dr = float(raw_dr)
                if math.isfinite(f_dr):
                    out["decision_readiness_1_5"] = max(1, min(5, int(round(f_dr))))
                else:
                    out.pop("decision_readiness_1_5", None)
            except (TypeError, ValueError, OverflowError):
                out.pop("decision_readiness_1_5", None)
    findings = list(out.get("findings") or [])

    # Keep engineering UX latency strictly separated from prose findings so slow wall-clock runs never mask a 100%-passing prose judge or pollute prose watchlists!
    if latency_info is not None:
        out["latency_gate"] = dict(latency_info)

    out["findings"] = findings
    real_fs = [f for f in findings if f.get("recommended_carrier") not in NON_REAL_CARRIERS]
    if any(f["severity"] == "P0" for f in real_fs):
        out["verdict"] = "FAIL"
    elif any(f["severity"] == "P1" for f in real_fs) and out.get("verdict") == "PASS":
        out["verdict"] = "CONDITIONAL_PASS"

    dr = out.get("decision_readiness_1_5")
    if clamp_readiness and isinstance(dr, int):
        v = out.get("verdict")
        clamped = dr
        # Only clamp downward on blocking/conditional rejections; NEVER inflate PASS drafts upward to >=4 (preserves honest 2-3 readiness & HOLLOW_ZERO_DEFECT alarms!)
        if v == "FAIL":
            clamped = min(dr, 2)
        elif v == "CONDITIONAL_PASS":
            clamped = min(dr, 3)
        if clamped != dr:
            out["raw_decision_readiness_1_5"] = dr
            out["decision_readiness_1_5"] = clamped
    return out


def load_certified_reviewers(state_dir: Path) -> dict[str, Any]:
    p = state_dir / "calibration" / "certified_reviewers.json"
    if not p.is_file():
        return {"schema_version": "1.0", "reviewers": {}}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"schema_version": "1.0", "reviewers": {}}


def record_val_certifications(
    state_dir: Path,
    *,
    mode: str,
    rubric_version: str,
    run_id: str,
    cal_report: dict[str, Any],
    reviewer_families: dict[str, str] | None = None,
    open_persona: str | None = None,
    open_persona_sha256_val: str | None = None,
    dataset_sha256: str = "",
    packet_id: str = "",
    packet_created_at_ns: int = 0,
) -> dict[str, Any]:
    """Persist val-split calibration certification evidence per (model_alias, mode) plus append-only replay history."""
    reg = load_certified_reviewers(state_dir)
    revs = reg.setdefault("reviewers", {})
    hist_path = state_dir / "calibration" / "eval_history.json"
    hist_obj: dict[str, list[dict[str, Any]]] = {}
    if hist_path.is_file():
        try:
            loaded_h = json.loads(hist_path.read_text(encoding="utf-8"))
            if isinstance(loaded_h, dict):
                hist_obj = loaded_h
        except Exception:
            hist_obj = {}
    fam_map = reviewer_families or {}
    for rev_id, stats in (cal_report.get("per_reviewer") or {}).items():
        alias = rev_id[: -(len(mode) + 1)] if rev_id.endswith(f"_{mode}") else rev_id
        key = f"{alias}:{mode}"
        revs[key] = {
            "model_alias": alias,
            "reviewer_id": rev_id,
            "reviewer_family": fam_map.get(alias) or fam_map.get(rev_id),
            "mode": mode,
            "rubric_version": rubric_version,
            "open_persona": open_persona if mode == "open" else None,
            "open_persona_sha256": open_persona_sha256_val if mode == "open" else None,
            "dataset_sha256": dataset_sha256 or None,
            "run_id": run_id,
            "packet_id": packet_id or None,
            "packet_created_at_ns": int(packet_created_at_ns or 0),
            "certified_at": utc_now_iso(),
            "passed_gate": bool(stats.get("passed_gate")),
            "evaluated_cases": stats.get("evaluated_cases"),
            "expected_cases": stats.get("expected_cases"),
            "coverage_rate": stats.get("coverage_rate"),
            "tp": stats.get("tp"),
            "fn": stats.get("fn"),
            "fp": stats.get("fp"),
            "tn": stats.get("tn"),
            "defect_recall": stats.get("defect_recall"),
            "defect_localization_recall": stats.get("defect_localization_recall"),
            "errata_recall": stats.get("errata_recall"),
            "hard_human_miss_recall": stats.get("hard_human_miss_recall"),
            "clean_redpen_churn_rate": stats.get("clean_redpen_churn_rate"),
            "rubric_id_recall": stats.get("rubric_id_recall"),
            "clean_control_fpr": stats.get("weighted_clean_fpr", stats.get("clean_control_fpr")),
            "high_tier_fpr": stats.get("high_tier_fpr"),
            "clean_control_p0_cases": stats.get("high_tier_p0_cases", stats.get("clean_control_p0_cases")),
            "length_distortion_alarm": bool(stats.get("length_distortion_alarm", False)),
            "tier_monotonicity_ok": stats.get("tier_monotonicity_ok"),
            "policy_violation_count": stats.get("policy_violation_count", 0),
            "gate_failure_reasons": stats.get("gate_failure_reasons") or [],
        }
        hist_list = list(hist_obj.get(key) or [])
        hist_list.append(
            {
                "packet_id": packet_id or None,
                "packet_created_at_ns": int(packet_created_at_ns or 0),
                "run_id": run_id,
                "rubric_version": rubric_version,
                "passed_gate": bool(stats.get("passed_gate")),
                "recorded_at": utc_now_iso(),
            }
        )
        hist_obj[key] = hist_list
    write_json(state_dir / "calibration" / "certified_reviewers.json", reg)
    write_json(hist_path, hist_obj)
    return reg


def _verify_blind_shards_integrity(
    shard_hashes: dict[str, str] | None,
    *,
    kind: str,
    packet_dir: Path | None = None,
    export_out_dir: str = "",
) -> None:
    """Verify reviewer-facing blind files inside the ACTUAL imported packet_dir match export hashes (blocks modified copies & symlinks)."""
    if not isinstance(shard_hashes, dict) or not shard_hashes:
        return
    pdir_res = packet_dir.expanduser().resolve() if packet_dir is not None else None
    exp_root = Path(export_out_dir).expanduser().resolve() if export_out_dir else None
    for sp_str, exp_sha in sorted(shard_hashes.items()):
        raw_p = Path(sp_str)
        if pdir_res is not None:
            if not raw_p.is_absolute():
                sp = pdir_res / raw_p
            elif exp_root is not None:
                try:
                    sp = pdir_res / raw_p.resolve().relative_to(exp_root)
                except ValueError:
                    sp = raw_p
            else:
                sp = raw_p
            if not sp.is_file():
                raise ValueError(
                    f"Blind file '{sp_str}' for {kind} packet is missing from imported packet_dir '{pdir_res}'. Re-export and re-evaluate."
                )
            try:
                sp.resolve().relative_to(pdir_res)
            except ValueError as exc:
                raise ValueError(
                    f"Blind file '{sp_str}' for {kind} packet escapes imported packet_dir via symlink."
                ) from exc
        else:
            sp = raw_p
            if not sp.is_file():
                raise ValueError(
                    f"Blind shard '{sp.name}' for {kind} packet was removed after export. Re-export and re-evaluate."
                )
        cur_sha = sha256_text(sp.read_text(encoding="utf-8"))
        if cur_sha != exp_sha:
            raise ValueError(
                f"Blind file '{sp.name}' for {kind} packet was modified AFTER export "
                f"({exp_sha[:12]} != {cur_sha[:12]}). Re-export and re-evaluate."
            )


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _load_calibration_evidence_for_entry(state_dir: Path, entry: dict[str, Any]) -> dict[str, Any] | None:
    """Load and cross-check originating runs/<run_id>/calibration_summary_<mode>.json stats for a registry entry."""
    run_id = str(entry.get("run_id") or "").strip()
    mode_raw = entry.get("mode")
    if not isinstance(mode_raw, str) or mode_raw.strip() not in ("checklist", "open"):
        return None
    mode = mode_raw.strip()
    if not run_id:
        return None
    sum_p = state_dir / "runs" / run_id / f"calibration_summary_{mode}.json"
    if not sum_p.is_file():
        return None
    try:
        obj = json.loads(sum_p.read_text(encoding="utf-8"))
        if obj.get("split") != "val":
            return None
        if str(obj.get("run_id") or "").strip() != run_id:
            return None
        if str(obj.get("mode") or "").strip() != mode:
            return None
        entry_rv = str(entry.get("rubric_version") or "").strip()
        if not entry_rv:
            return None
        if "rubric_version" in obj:
            if str(obj.get("rubric_version") or "").strip() != entry_rv:
                return None
        else:
            # Legacy pre-RedPen summaries without top-level rubric_version: REQUIRE mode-specific verdict file where ALL lines match entry_rv AND reviewer identity!
            verdict_fname = "verdicts.jsonl" if mode == "checklist" else "open_verdicts.jsonl"
            local_vp = sum_p.parent / verdict_fname
            cand_paths: list[Path] = []
            if local_vp.is_file():
                # Never fall through to an external verdicts_file when the local run verdict file exists!
                cand_paths.append(local_vp)
            elif obj.get("verdicts_file"):
                vf_p = Path(str(obj["verdicts_file"])).expanduser()
                try:
                    vf_res = vf_p.resolve()
                    vf_res.relative_to(state_dir.resolve())
                    if vf_p.name == verdict_fname and vf_p.is_file():
                        cand_paths.append(vf_p)
                except ValueError:
                    pass
            exp_rev_id = str(entry.get("reviewer_id") or f"{entry.get('model_alias', '')}_{mode}").strip()
            exp_alias = str(entry.get("model_alias") or "").strip()
            pr_tmp = (obj.get("calibration_report") or {}).get("per_reviewer") or {}
            st_tmp = pr_tmp.get(exp_rev_id)
            if st_tmp is None and not exp_alias.endswith(f"_{mode}"):
                st_tmp = pr_tmp.get(f"{exp_alias}_{mode}") or pr_tmp.get(exp_alias)
            req_eval_n = (
                int(st_tmp["evaluated_cases"])
                if isinstance(st_tmp, dict)
                and isinstance(st_tmp.get("evaluated_cases"), int)
                and not isinstance(st_tmp.get("evaluated_cases"), bool)
                and int(st_tmp["evaluated_cases"]) > 0
                else 1
            )
            verified_vfile = False
            for cand_vp in cand_paths:
                if not cand_vp.is_file():
                    continue
                v_lines = [ln for ln in cand_vp.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
                if not v_lines:
                    continue
                all_match_rv = True
                matched_rev_rows = 0
                for ln in v_lines:
                    try:
                        vrow = json.loads(ln)
                    except Exception:
                        all_match_rv = False
                        break
                    if not isinstance(vrow, dict):
                        all_match_rv = False
                        break
                    v_rv = str(vrow.get("rubric_version") or "").strip()
                    if v_rv != entry_rv:
                        all_match_rv = False
                        break
                    v_mode = str(vrow.get("review_mode") or "").strip()
                    if v_mode and v_mode != mode:
                        all_match_rv = False
                        break
                    raw_vrid = vrow.get("reviewer_id")
                    if not isinstance(raw_vrid, str) or not raw_vrid.strip():
                        all_match_rv = False
                        break
                    v_rid = raw_vrid.strip()
                    if v_rid in (exp_rev_id, f"{exp_alias}_{mode}", exp_alias):
                        matched_rev_rows += 1
                if all_match_rv and matched_rev_rows >= req_eval_n:
                    verified_vfile = True
                    break
            if not verified_vfile:
                return None
        pr = (obj.get("calibration_report") or {}).get("per_reviewer") or {}
        alias = str(entry.get("model_alias") or "").strip()
        rev_id = str(entry.get("reviewer_id") or f"{alias}_{mode}").strip()
        # Reject key-borrowing where alias itself ends with _<mode> and tries to reuse another model's reviewer_id!
        if alias.endswith(f"_{mode}") and rev_id == alias:
            return None
        st = pr.get(rev_id)
        if st is None and not alias.endswith(f"_{mode}"):
            st = pr.get(f"{alias}_{mode}") or pr.get(alias)
        if isinstance(st, dict):
            return {
                "summary": obj,
                "stats": st,
            }
    except Exception:
        return None
    return None


def evaluate_active_certifications(
    state_dir: Path,
    *,
    rubric_version: str = "",
    governance: dict[str, Any] | None = None,
    open_persona: str | None = None,
    open_persona_hashes: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Single authoritative eligibility evaluator used by audit-import, caliper-health, and status.

    Re-verifies persisted certifications against active rubric_version, current governance thresholds
    (coverage >= 95%, recall, FPR, zero high-tier P0, zero policy violations, checklist localization),
    and originating run summaries so stale or low-coverage historical entries can NEVER pass.
    """
    gov = dict(DEFAULT_GOVERNANCE)
    if governance:
        gov.update(governance)
    min_recall = float(gov["calibration_min_recall"])
    max_fpr = float(gov["calibration_max_fpr"])
    min_cov = float(gov.get("calibration_min_coverage", 0.95))
    min_rubric_match = float(gov.get("calibration_min_rubric_match", 0.50))
    allow_p0 = bool(gov.get("calibration_allow_clean_p0", False))

    reg = load_certified_reviewers(state_dir)
    revs = reg.get("reviewers") or {}
    out: dict[str, dict[str, Any]] = {}

    for key, entry in sorted(revs.items()):
        if not isinstance(entry, dict):
            continue
        raw_mode = entry.get("mode")
        mode_valid = isinstance(raw_mode, str) and raw_mode.strip() in ("checklist", "open")
        mode = raw_mode.strip() if mode_valid else ""
        alias = str(entry.get("model_alias") or "").strip()
        rev_id_raw = str(entry.get("reviewer_id") or "").strip()
        ev = _load_calibration_evidence_for_entry(state_dir, entry) if mode_valid else None
        st = (ev or {}).get("stats") or {}

        cov = st.get("coverage_rate") if st.get("coverage_rate") is not None else entry.get("coverage_rate")
        if cov is None and st.get("evaluated_cases") is not None and st.get("expected_cases"):
            cov = round(float(st["evaluated_cases"]) / max(1, int(st["expected_cases"])), 4)
        rec = st.get("defect_recall") if st.get("defect_recall") is not None else entry.get("defect_recall")
        wfpr = st.get("weighted_clean_fpr")
        if wfpr is None:
            wfpr = st.get("clean_control_fpr") if st.get("clean_control_fpr") is not None else entry.get("clean_control_fpr")
        high_fpr = st.get("high_tier_fpr") if st.get("high_tier_fpr") is not None else entry.get("high_tier_fpr")
        hp0 = st.get("high_tier_p0_cases")
        if hp0 is None:
            hp0 = st.get("clean_control_p0_cases") if st.get("clean_control_p0_cases") is not None else entry.get("clean_control_p0_cases")
        st_pol = st.get("policy_violation_count")
        ent_pol = entry.get("policy_violation_count")
        pol_invalid = False
        pol_viols: int | None = None
        if st_pol is not None:
            if isinstance(st_pol, int) and not isinstance(st_pol, bool) and st_pol >= 0:
                pol_viols = int(st_pol)
            else:
                pol_invalid = True
        if ent_pol is not None:
            if isinstance(ent_pol, int) and not isinstance(ent_pol, bool) and ent_pol >= 0:
                pol_viols = max(pol_viols or 0, int(ent_pol))
            else:
                pol_invalid = True
        if pol_invalid:
            pol_viols = -1
        elif pol_viols is None and ev is not None:
            pol_viols = 0
        pol_raw = ent_pol if (ent_pol is not None and (pol_invalid or st_pol is None)) else st_pol

        # Validate ALL numeric and count fields directly in BOTH registry entry AND originating summary!
        _RATE_FIELDS = (
            "coverage_rate",
            "defect_recall",
            "defect_localization_recall",
            "rubric_id_recall",
            "errata_recall",
            "clean_control_fpr",
            "weighted_clean_fpr",
            "high_tier_fpr",
        )
        _COUNT_FIELDS = ("tp", "fn", "fp", "tn", "evaluated_cases", "expected_cases", "clean_control_p0_cases", "high_tier_p0_cases")
        reg_nonfinite = [f for f in _RATE_FIELDS if entry.get(f) is not None and not _is_finite_number(entry.get(f))]
        reg_bad_counts = [
            f
            for f in _COUNT_FIELDS
            if entry.get(f) is not None
            and (isinstance(entry.get(f), bool) or not isinstance(entry.get(f), int) or int(entry.get(f)) < 0)
        ]
        st_bad_counts = [
            f
            for f in _COUNT_FIELDS
            if st.get(f) is not None
            and (isinstance(st.get(f), bool) or not isinstance(st.get(f), int) or int(st.get(f)) < 0)
        ]
        reg_drift_fields: list[str] = []
        if ev is not None:
            for f in ("coverage_rate", "defect_recall", "defect_localization_recall", "rubric_id_recall", "errata_recall", "high_tier_fpr"):
                if entry.get(f) is not None and st.get(f) is not None and _is_finite_number(entry.get(f)) and _is_finite_number(st.get(f)):
                    if abs(float(entry[f]) - float(st[f])) > 1e-3:
                        reg_drift_fields.append(f)
            if entry.get("clean_control_fpr") is not None and _is_finite_number(entry.get("clean_control_fpr")):
                st_cands = [float(st[x]) for x in ("weighted_clean_fpr", "clean_control_fpr") if _is_finite_number(st.get(x))]
                if st_cands and all(abs(float(entry["clean_control_fpr"]) - sc) > 1e-3 for sc in st_cands):
                    reg_drift_fields.append("clean_control_fpr")
            for f in ("tp", "fn", "fp", "tn", "evaluated_cases", "expected_cases"):
                if f not in reg_bad_counts and f not in st_bad_counts and entry.get(f) is not None and st.get(f) is not None:
                    if int(entry[f]) != int(st[f]):
                        reg_drift_fields.append(f)

        loc_rec = st.get("defect_localization_recall")
        if loc_rec is None:
            loc_rec = entry.get("defect_localization_recall")
        if loc_rec is None and mode == "checklist":
            # Backwards-compatible fallback to historical rubric_id_recall when defect_localization_recall wasn't recorded yet
            loc_rec = st.get("rubric_id_recall") if st.get("rubric_id_recall") is not None else entry.get("rubric_id_recall")
        tp_v = st.get("tp", entry.get("tp"))
        fn_v = st.get("fn", entry.get("fn"))
        fp_v = st.get("fp", entry.get("fp"))
        tn_v = st.get("tn", entry.get("tn"))
        counts_typed = all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (tp_v, fn_v, fp_v, tn_v))
        pos_n = (int(tp_v) + int(fn_v)) if counts_typed else None
        neg_n = (int(fp_v) + int(tn_v)) if counts_typed else None
        entry_rv = str(entry.get("rubric_version") or "").strip()
        entry_persona = entry.get("open_persona")
        run_id_str = str(entry.get("run_id") or "").strip() if isinstance(entry.get("run_id"), str) else ""

        reasons: list[str] = []
        status = "CERTIFIED"
        if not mode_valid:
            reasons.append(f"INVALID_OR_MISSING_MODE: mode={raw_mode!r} (must be 'checklist' or 'open')")
            status = "FAILED_VAL_GATE"
        if not alias or (mode_valid and key != f"{alias}:{mode}"):
            reasons.append(f"REGISTRY_KEY_MISMATCH: key '{key}' does not match model_alias='{alias}' and mode='{mode}'")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if rev_id_raw and mode_valid and (rev_id_raw not in (f"{alias}_{mode}", alias) or (alias.endswith(f"_{mode}") and rev_id_raw == alias)):
            reasons.append(f"REVIEWER_ID_MISMATCH: reviewer_id='{rev_id_raw}' does not match '{alias}_{mode}'")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if reg_nonfinite or reg_bad_counts or st_bad_counts:
            bad_all = sorted(set(reg_nonfinite + reg_bad_counts + st_bad_counts))
            reasons.append(f"INVALID_OR_NONFINITE_METRICS: {', '.join(bad_all)}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if reg_drift_fields:
            reasons.append(f"REGISTRY_SUMMARY_MISMATCH: {', '.join(sorted(set(reg_drift_fields)))}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if not entry_rv:
            reasons.append(f"MISSING_RUBRIC_VERSION: entry lacks rubric_version (active is '{rubric_version or '<any>'}')")
            if status == "CERTIFIED":
                status = "STALE_RUBRIC"
        elif rubric_version and entry_rv != rubric_version:
            reasons.append(f"STALE_RUBRIC: certified on '{entry_rv}', active rubric is '{rubric_version}'")
            if status == "CERTIFIED":
                status = "STALE_RUBRIC"
        if open_persona and mode == "open" and entry_persona and entry_persona != open_persona:
            reasons.append(f"PERSONA_MISMATCH: certified with '{entry_persona}', requested '{open_persona}'")
            if status == "CERTIFIED":
                status = "PERSONA_MISMATCH"
        if open_persona_hashes and mode == "open":
            entry_psha = str(
                entry.get("open_persona_sha256")
                or ((ev or {}).get("summary") or {}).get("open_persona_sha256")
                or ""
            ).strip()
            if not entry_psha:
                reasons.append(
                    "STALE_OPEN_PERSONA: certified before dual-track redpen_edits persona binding; re-certify open reviewer on --split val"
                )
                if status == "CERTIFIED":
                    status = "STALE_OPEN_PERSONA"
            elif entry_psha not in open_persona_hashes:
                reasons.append(
                    f"STALE_OPEN_PERSONA: certified on persona hash '{entry_psha}', active persona hash is {sorted(open_persona_hashes)}"
                )
                if status == "CERTIFIED":
                    status = "STALE_OPEN_PERSONA"
        if entry.get("passed_gate") is not True or (ev is not None and st.get("passed_gate") is not True):
            reasons.append(
                f"FAILED_VAL_GATE: registry passed_gate={entry.get('passed_gate')!r}, "
                f"summary passed_gate={(st.get('passed_gate') if ev is not None else None)!r}"
            )
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if ev is not None and (st.get("gate_failure_reasons") or []):
            reasons.append(
                "ORIGINATING_SUMMARY_FAILED: " + "; ".join(str(x) for x in (st.get("gate_failure_reasons") or [])[:3])
            )
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if not run_id_str or ev is None:
            reasons.append("MISSING_ORIGINATING_RUN_EVIDENCE: originating runs/<run_id>/calibration_summary_<mode>.json missing; re-certify on --split val")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if not _is_finite_number(cov):
            reasons.append("MISSING_COVERAGE_EVIDENCE: coverage_rate unavailable or non-finite; re-certify on --split val")
            if status == "CERTIFIED":
                status = "INSUFFICIENT_COVERAGE"
        elif float(cov) < min_cov:
            reasons.append(f"LOW_COVERAGE: {float(cov):.1%} < {min_cov:.1%}")
            if status == "CERTIFIED":
                status = "INSUFFICIENT_COVERAGE"
        if pos_n is None or neg_n is None:
            reasons.append("MISSING_CALIBRATION_EVIDENCE: originating run counts (tp/fn/fp/tn) unavailable; re-certify on --split val")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        else:
            if pos_n < 1:
                reasons.append("NO_DEFECT_CASES_EVALUATED")
                if status == "CERTIFIED":
                    status = "FAILED_VAL_GATE"
            if neg_n < 1:
                reasons.append("NO_CLEAN_CONTROLS_EVALUATED")
                if status == "CERTIFIED":
                    status = "FAILED_VAL_GATE"
            if pos_n >= 1 and _is_finite_number(rec):
                calc_rec = int(tp_v) / pos_n
                if abs(float(rec) - calc_rec) > 1e-3:
                    reasons.append(f"CONTRADICTORY_RECALL_STATS: reported {float(rec):.4f} != tp/(tp+fn)={calc_rec:.4f}")
                    if status == "CERTIFIED":
                        status = "FAILED_VAL_GATE"
            exp_cases_v = st.get("expected_cases", entry.get("expected_cases"))
            if not (isinstance(exp_cases_v, int) and not isinstance(exp_cases_v, bool) and exp_cases_v > 0):
                reasons.append(f"INVALID_OR_MISSING_EXPECTED_CASES: expected_cases={exp_cases_v!r}")
                if status == "CERTIFIED":
                    status = "INSUFFICIENT_COVERAGE"
            elif _is_finite_number(cov):
                calc_cov = (pos_n + neg_n) / exp_cases_v
                if abs(float(cov) - calc_cov) > 1e-3:
                    reasons.append(f"CONTRADICTORY_COVERAGE_STATS: reported {float(cov):.4f} != (pos+neg)/expected={calc_cov:.4f}")
                    if status == "CERTIFIED":
                        status = "FAILED_VAL_GATE"
        if not _is_finite_number(rec) or float(rec) < min_recall:
            reasons.append(f"LOW_RECALL: {rec} < {min_recall}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if not _is_finite_number(wfpr) or float(wfpr) > max_fpr:
            reasons.append(f"HIGH_FPR: {wfpr} > {max_fpr}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if high_fpr is not None and (not _is_finite_number(high_fpr) or float(high_fpr) > max_fpr):
            reasons.append(f"HIGH_TIER_FPR_EXCEEDED: {high_fpr} > {max_fpr}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if not allow_p0:
            if hp0 is None or isinstance(hp0, bool) or not isinstance(hp0, int):
                reasons.append("MISSING_CLEAN_P0_EVIDENCE: high-tier/clean P0 count missing; re-certify on --split val")
                if status == "CERTIFIED":
                    status = "FAILED_VAL_GATE"
            elif int(hp0) > 0:
                reasons.append(f"CLEAN_CONTROL_P0: {hp0}")
                if status == "CERTIFIED":
                    status = "FAILED_VAL_GATE"
        if pol_viols is None or pol_viols < 0:
            reasons.append(f"INVALID_OR_MISSING_POLICY_VIOLATION_EVIDENCE: policy_violation_count={pol_raw!r}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        elif pol_viols > 0:
            reasons.append(f"POLICY_VIOLATIONS: {pol_viols}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if mode == "checklist":
            if not _is_finite_number(loc_rec):
                reasons.append("MISSING_DEFECT_LOCALIZATION_EVIDENCE: re-certify checklist judge on --split val")
                if status == "CERTIFIED":
                    status = "FAILED_VAL_GATE"
            elif float(loc_rec) < min_rubric_match:
                reasons.append(f"LOW_DEFECT_LOCALIZATION: {float(loc_rec):.1%} < {min_rubric_match:.1%}")
                if status == "CERTIFIED":
                    status = "FAILED_VAL_GATE"

        min_hm_rec = float(gov.get("calibration_min_hard_miss_recall", 0.70))
        max_rp_churn = float(gov.get("calibration_max_clean_redpen_churn", 0.08))
        req_hard_hm = bool(gov.get("calibration_require_hard_human_miss", False))
        block_len_dist = bool(gov.get("calibration_block_length_distortion", True))
        req_tier_mono = bool(gov.get("calibration_require_tier_monotonicity", True))
        hm_rec = st.get("hard_human_miss_recall", entry.get("hard_human_miss_recall"))
        rp_churn = st.get("clean_redpen_churn_rate", entry.get("clean_redpen_churn_rate"))
        len_dist_alarm = bool(st.get("length_distortion_alarm", entry.get("length_distortion_alarm", False)))
        tier_mono_val = st.get("tier_monotonicity_ok") if st.get("tier_monotonicity_ok") is not None else entry.get("tier_monotonicity_ok")
        if mode == "open" and req_hard_hm and hm_rec is None:
            reasons.append("MISSING_HARD_HUMAN_MISS_CERT: active governance requires hard_human_miss_recall on --split val")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if hm_rec is not None and (not _is_finite_number(hm_rec) or float(hm_rec) < min_hm_rec):
            reasons.append(f"LOW_HARD_HUMAN_MISS_RECALL: {hm_rec} < {min_hm_rec}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if rp_churn is not None and (not _is_finite_number(rp_churn) or float(rp_churn) > max_rp_churn):
            reasons.append(f"HIGH_CLEAN_REDPEN_CHURN: {rp_churn} > {max_rp_churn}")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if block_len_dist and len_dist_alarm:
            reasons.append("LENGTH_TAIL_DISTORTION: reviewer failed 5-bucket length tail distortion check")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"
        if req_tier_mono and tier_mono_val is False:
            reasons.append("TIER_MONOTONICITY_INVERTED: reviewer penalized high-tier originals more than low-tier originals")
            if status == "CERTIFIED":
                status = "FAILED_VAL_GATE"

        eligible = len(reasons) == 0
        out[key] = {
            "key": key,
            "model_alias": alias,
            "reviewer_id": entry.get("reviewer_id") or f"{alias}_{mode}",
            "reviewer_family": entry.get("reviewer_family"),
            "mode": mode,
            "rubric_version": entry_rv or None,
            "open_persona": entry_persona,
            "run_id": entry.get("run_id"),
            "certified_at": entry.get("certified_at"),
            "eligible": eligible,
            "status": "CERTIFIED" if eligible else status,
            "reasons": reasons,
            "coverage_rate": cov,
            "defect_recall": rec,
            "defect_localization_recall": loc_rec,
            "errata_recall": st.get("errata_recall"),
            "hard_human_miss_recall": hm_rec,
            "clean_redpen_churn_rate": rp_churn,
            "weighted_clean_fpr": wfpr,
            "high_tier_fpr": high_fpr,
            "high_tier_p0_cases": hp0,
            "per_tier_stats": st.get("per_tier_stats") or {},
            "per_length_bucket_stats": st.get("per_length_bucket_stats") or {},
            "length_distortion_alarm": bool(st.get("length_distortion_alarm", False)),
            "length_distortion_reasons": st.get("length_distortion_reasons") or [],
            "tier_monotonicity_ok": st.get("tier_monotonicity_ok"),
        }
    return out


def check_reviewer_certifications(
    state_dir: Path,
    models: list[str],
    *,
    mode: str,
    rubric_version: str = "",
    governance: dict[str, Any] | None = None,
    open_persona: str | None = None,
    open_persona_hashes: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Return warnings for any host reviewer lacking valid active val-split certification for mode & rubric."""
    evals = evaluate_active_certifications(
        state_dir,
        rubric_version=rubric_version,
        governance=governance,
        open_persona=open_persona,
        open_persona_hashes=open_persona_hashes,
    )
    warnings: list[dict[str, Any]] = []
    for m in models:
        alias = m.split("@", 1)[0] if "@" in m else m
        ev = evals.get(f"{alias}:{mode}")
        if ev is None:
            warnings.append(
                {
                    "model": m,
                    "mode": mode,
                    "status": "NOT_CALIBRATED_ON_VAL",
                    "message": f"Reviewer {m} ({mode}) has not been certified on --split val yet.",
                }
            )
        elif not ev["eligible"]:
            warnings.append(
                {
                    "model": m,
                    "mode": mode,
                    "status": ev["status"],
                    "reasons": ev["reasons"],
                    "coverage_rate": ev.get("coverage_rate"),
                    "defect_recall": ev.get("defect_recall"),
                    "clean_control_fpr": ev.get("weighted_clean_fpr"),
                    "clean_control_p0_cases": ev.get("high_tier_p0_cases"),
                    "rubric_version": ev.get("rubric_version"),
                    "run_id": ev.get("run_id"),
                    "message": f"Reviewer {m} ({mode}) failed active certification ({ev['status']}): {'; '.join(ev['reasons'])}",
                }
            )
    return warnings


def _chunk_list(items: list[Any], shard_size: int) -> list[list[Any]]:
    if shard_size <= 0 or len(items) <= shard_size:
        return [items] if items else []
    return [items[i : i + shard_size] for i in range(0, len(items), shard_size)]


def export_blind_packets(
    target_repo: Path,
    cfg: dict[str, Any],
    rubric: dict[str, Any],
    ground_truth: list[dict[str, Any]],
    *,
    out_dir: Path,
    seed: int = 0,
    split: str = "all",
    mode: str = "checklist",
    open_persona: str = "",
    strictness: str = "standard",
    shard_size: int = 5,
    gt_dir: Path | None = None,
) -> dict[str, Any]:
    """Export sharded, label-free blind calibration packet into out_dir/blind/ with answer keys locked in state_dir."""
    state_dir = Path(cfg.get("_state_dir") or state_dir_for_target(target_repo))
    packet_id = make_packet_id(f"cal-{mode}")
    priv_dir = packet_private_dir(state_dir, packet_id)
    blind_dir = out_dir / "blind"
    shards_dir = blind_dir / "shards"
    cases_dir = blind_dir / "cases"
    blind_dir.mkdir(parents=True, exist_ok=True)
    shards_dir.mkdir(parents=True, exist_ok=True)
    cases_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)

    items = [it for it in ground_truth if it.get("split") == split] if split in ("dev", "val") else list(ground_truth)
    skipped_open_only_hm = 0
    if mode == "checklist":
        # Track-2-only human_miss subtle surgical cases (expected_verdict=PASS, no rubric IDs) belong strictly to open dual-track calibration.
        filtered_items = [
            it
            for it in items
            if not (
                str(it.get("source_kind") or "").strip().lower() == "human_miss"
                and it.get("expected_verdict") == "PASS"
                and not (it.get("expected_rubric_ids") or [])
            )
        ]
        skipped_open_only_hm = len(items) - len(filtered_items)
        items = filtered_items
    if split in ("dev", "val") and not items:
        raise ValueError(f"No calibration ground truth cases found for split='{split}'")
    eff_seed = seed if seed else secrets.randbits(64)
    rng = random.Random(eff_seed)
    rng.shuffle(items)
    # 64-bit cryptographic packet-scoped ID nonce even when --seed is supplied so old verdicts can NEVER replay or collide!
    id_nonce = secrets.token_hex(8)

    _LEAKY_ERRATA_GENRES = {
        "更正勘误", "勘误", "更正", "errata", "official_errata", "correction",
        "corrigendum", "retraction", "errata_correction",
    }
    domain_str = str(cfg.get("domain") or "general_writing")
    manifest = []
    blind_cases = []
    key_cases = {}
    blind_to_real: dict[str, str] = {}
    real_to_blind: dict[str, str] = {}
    sample_txt = ""
    dataset_hash_parts: list[str] = []
    seen_export_cids: set[str] = set()
    dup_export_cids: list[str] = []
    for item in items:
        rcid = str(item.get("case_id") or "").strip()
        if not rcid:
            raise ValueError("Calibration ground truth item missing non-empty case_id")
        if rcid in seen_export_cids:
            dup_export_cids.append(rcid)
        seen_export_cids.add(rcid)
    if dup_export_cids:
        raise ValueError(f"Duplicate case_id(s) in calibration ground truth: {sorted(set(dup_export_cids))}")

    for idx, item in enumerate(items, 1):
        txt = load_case_text(target_repo, item, state_dir=state_dir, gt_dir=gt_dir)
        if not sample_txt:
            sample_txt = txt
        real_cid = str(item["case_id"]).strip()
        blind_id = f"BLIND_{id_nonce}_{idx:03d}"
        blind_to_real[blind_id] = real_cid
        real_to_blind[real_cid] = blind_id
        dataset_hash_parts.append(f"{real_cid}:{canonical_text_hash(txt)}:{item.get('expected_verdict', '')}")
        pkt_file = cases_dir / f"{blind_id}.txt"
        pkt_file.write_text(txt, encoding="utf-8")
        raw_genre = str(item.get("genre") or "document")
        orig_genre = str(item.get("original_genre") or "").strip()
        # Never leak errata ground-truth label via genre or original_genre inside blind packets!
        if raw_genre.strip().lower() in _LEAKY_ERRATA_GENRES or "errata" in raw_genre.strip().lower():
            pub_genre = (
                orig_genre
                if (orig_genre and orig_genre.lower() not in _LEAKY_ERRATA_GENRES and "errata" not in orig_genre.lower())
                else "document"
            )
        else:
            pub_genre = raw_genre
        manifest.append({"blind_id": blind_id, "case_id": real_cid, "genre": raw_genre, "file": str(pkt_file), "chars": len(txt)})
        case_entry: dict[str, Any] = {
            "case_id": blind_id,
            "genre": pub_genre,
            "source_brief": item.get("source_brief", ""),
            "text": txt,
        }
        if item.get("incoming_context"):
            case_entry["incoming_context"] = str(item["incoming_context"])
        if mode == "open":
            case_entry["recipient_role_hint"] = infer_recipient_role(
                txt, pub_genre, item.get("source_brief", ""), domain=domain_str
            )
        blind_cases.append(case_entry)
        key_cases[real_cid] = {
            "case_id": real_cid,
            "blind_id": blind_id,
            "split": item.get("split", split),
            "genre": raw_genre,
            "chars": len(txt),
            "wall_sec": item.get("wall_sec"),
            "has_docx": bool(item.get("has_docx", False)),
        }
    dataset_sha256 = sha256_text("\n".join(sorted(dataset_hash_parts)))[:16]

    use_zh = _is_cjk_heavy(sample_txt)
    eff_strictness = (strictness or "standard").strip().lower()
    if eff_strictness == "auto":
        esc_flag, _ = detect_saturation_escalation(state_dir, governance=cfg.get("governance"))
        eff_strictness = "escalated" if esc_flag else "standard"
    if eff_strictness not in ("standard", "escalated"):
        eff_strictness = "standard"
    persona_tag, persona_txt = resolve_open_persona(cfg, open_persona, use_zh=use_zh, strictness=eff_strictness)
    persona_sha = open_persona_sha256(persona_txt) if mode == "open" else None

    chunks = _chunk_list(blind_cases, shard_size)
    shard_files: list[str] = []
    for s_idx, chunk in enumerate(chunks, 1):
        sf = shards_dir / f"shard_{s_idx:02d}.json"
        write_json(
            sf,
            {
                "mode": mode,
                "shard_index": s_idx,
                "total_shards": len(chunks),
                "rubric_version": rubric["rubric_version"],
                "case_count": len(chunk),
                "rubric": rubric if mode == "checklist" else None,
                "open_persona": persona_txt if mode == "open" else None,
                "strictness": eff_strictness if mode == "open" else None,
                "cases": chunk,
            },
        )
        shard_files.append(str(sf))

    if len(chunks) <= 1:
        write_json(
            blind_dir / "calibration_blind_packet.json",
            {
                "mode": mode,
                "rubric_version": rubric["rubric_version"],
                "case_count": len(blind_cases),
                "rubric": rubric if mode == "checklist" else None,
                "open_persona": persona_txt if mode == "open" else None,
                "cases": blind_cases,
            },
        )
    else:
        write_json(
            blind_dir / "calibration_blind_packet.json",
            {
                "mode": mode,
                "sharded": True,
                "total_shards": len(chunks),
                "case_count": len(blind_cases),
                "shards": [f"shards/shard_{i:02d}.json" for i in range(1, len(chunks) + 1)],
                "note": "Read one shard file at a time (e.g. shards/shard_01.json) to stay within host context & output limits.",
            },
        )

    write_json(out_dir / "packet_ref.json", {"packet_id": packet_id, "kind": f"calibration_{mode}"})
    write_packet_index(
        state_dir,
        packet_id,
        packet_type=f"calibration_{mode}",
        out_dir=out_dir,
        item_count=len(manifest),
        shard_count=len(chunks),
        shard_files=shard_files,
        extra={"split": split, "mode": mode, "open_persona": persona_tag if mode == "open" else None},
    )
    write_json(priv_dir / "blind_manifest.json", {"rubric_version": rubric["rubric_version"], "split": split, "mode": mode, "cases": manifest})

    shard_hint = (
        f"This packet is split into `{len(chunks)}` shard files (`shards/shard_01.json` .. `shards/shard_{len(chunks):02d}.json`). Review ONE shard per fresh reviewer call so nothing gets truncated, then pass all shard outputs for the same judge via repeatable `--verdicts model@family=shard_01_out.json`."
        if len(chunks) > 1
        else "Read `calibration_blind_packet.json` (or `shards/shard_01.json`)."
    )

    if mode == "checklist":
        prompt_md = f"""# RedPen Blind Calibration Packet (Checklist Mode · Host Reviewer)

- Mode: `checklist` | Rubric: `{rubric['rubric_version']}` | Cases: `{len(blind_cases)}` | Shards: `{len(chunks)}`
- **Strict Isolation**: Read ONLY your assigned shard JSON inside `blind/`. Never read `SKILL.md`, rule files, or external corpus files, and NEVER search the web.
- {shard_hint}
- Audit every case in your shard strictly against its `rubric`:
  1. **Anti-nitpicking**: If factually consistent and free of substantive defects, return `"verdict": "PASS"` with `"findings": []`.
  2. **Severity caps**: Respect `max_severity` caps (`practice` and `style` clauses must NEVER be graded `P0`).
  3. **Valid rubric IDs & verbatim quotes**: Use ONLY `rubric_id` values defined in `rubric.items`, quote exact text in `evidence_quote`, and prefer `canonical_modes` for `failure_mode_id`.
  4. **Verdict consistency**: Any real `P0` -> `"FAIL"`; no `P0` with `P1` -> `"CONDITIONAL_PASS"` or `"FAIL"`; no `P0`/`P1` -> `"PASS"`.
- **Output**: Write the valid JSON array to your assigned output file (or print ONLY the valid JSON array directly if read-only), one object per `case_id` in your shard:

```json
[
  {{
    "case_id": "CASE_01",
    "verdict": "PASS | CONDITIONAL_PASS | FAIL",
    "summary": "One-sentence verdict",
    "findings": [
      {{
        "rubric_id": "R1.1",
        "failure_mode_id": "math_sum_conflict",
        "severity": "P0 | P1 | P2",
        "evidence_quote": "exact quote from text",
        "reason": "concrete defect explanation",
        "recommended_carrier": "L1_engine_or_script | L2_domain_leaf | L3_core_rule"
      }}
    ]
  }}
]
```
"""
    else:
        esc_instr_cal = (
            "\n  3. **Track 3 (Escalated Multi-Lens Guilt-Presumption & Reverse-Proof `suspect_hypotheses`)**: Standard checks have saturated — list 4 concrete suspect spans (1 per lens across ALL FOUR lenses: `liability_authority` [blame-shift/offense/arguing back/casual register on grave matters/unauthorized commitments leaving no room], `focus_drift_intrusion` [priority inversion/topic drift/saying what must not be said], `logic_mindset` [whole-document logic breaks & situational attitude/register mismatch vs neutral consultant drift], `ai_form_overengineering` [textbook AI restructuring]), prioritizing deep substantive flaws BEFORE surface form and NEVER skipping a lens before passing. Then run BOTH `blocks_argument_or_action` AND `consistent_with_real_docs` counter-verification in `reverse_proof` against flagship published gold originals. Promote ONLY suspects where `blocks_argument_or_action: true` AND `consistent_with_real_docs: false` (`proven_rejectable: true`) into `findings`; DISMISS (`proven_rejectable: false`) whenever authentic flagship originals legitimately write that way!"
            if eff_strictness == "escalated"
            else ""
        )
        esc_json_cal = (
            """,
    "suspect_hypotheses": [
      {{
        "guilt_lens": "liability_authority | focus_drift_intrusion | logic_mindset | ai_form_overengineering",
        "quote": "exact suspicious span",
        "suspect_reason": "why this creates liability/blame-shift, focus drift/intrusion, logic/mindset break, or AI over-engineering",
        "blocks_argument_or_action": true,
        "consistent_with_real_docs": false,
        "reverse_proof": "counter-argument testing flagship published gold conventions and substantive impact",
        "proven_rejectable": true
      }}
    ]"""
            if eff_strictness == "escalated"
            else ""
        )
        prompt_md = f"""# RedPen Blind Calibration Packet (Adversarial Open Mode · Host Reviewer)

- Mode: `open` (`{persona_tag}` · strictness=`{eff_strictness}`) | Cases: `{len(blind_cases)}` | Shards: `{len(chunks)}`
- **Strict Isolation**: Read ONLY your assigned shard JSON inside `blind/`. Never read any rubric or skill files, and NEVER search the web.
- {shard_hint}
- Adopt `open_persona` and each case's `recipient_role_hint` (and `incoming_context` if provided — facts the recipient ALREADY knows from their incoming request).
  1. **Track 1 (Rejection Gate)**: Presume drafts may be AI-written and reject ONLY for concrete, quote-backed blocking flaws. If free of blocking defects, pass honestly as `"PASS"` with `"findings": []`.
  2. **Track 2 (Minimal Red-Pen Surgery `redpen_edits`)**: Even if `"verdict": "PASS"`, if a busy director would cross out redundant restatement of `incoming_context`, superfluous pronouns/filler, role downgrades, or missing operational details before signing, list minimal `DELETE` / `REPLACE` / `INSERT` operations. **Anti-paraphrase rule**: NEVER swap synonyms on clean originals — return `"redpen_edits": []` when crisp and authentic.{esc_instr_cal}
- Grade `decision_readiness_1_5` honestly (`1` = hard reject, `2` = must rework, `3` = conditional revision, `4` = ready to use, `5` = benchmark human quality).
- **Output**: Write the valid JSON array to your assigned output file (or print ONLY the valid JSON array directly if read-only), one object per `case_id` in your shard:

```json
[
  {{
    "case_id": "CASE_01",
    "recipient_role": "exact decision-maker role adopted",
    "decision_readiness_1_5": 4,
    "verdict": "PASS | CONDITIONAL_PASS | FAIL",
    "summary": "One-sentence verdict",
    "findings": [
      {{
        "rubric_id": "OPEN_NEW",
        "failure_mode_id": "short_snake_case_id",
        "severity": "P0 | P1",
        "evidence_quote": "exact quote from text",
        "reason": "concrete rejection reason",
        "recommended_carrier": "L2_domain_leaf"
      }}
    ],
    "redpen_edits": [
      {{
        "op": "DELETE | REPLACE | INSERT",
        "quote": "exact span to delete or replace",
        "replacement": "concise replacement (empty string for DELETE)",
        "reason_category": "redundancy_restating_incoming | authority_tone_slip | missing_actionable_detail | ai_template_filler | scope_or_logic_gap | other_substantive_edit",
        "reason": "why a real director crosses out or amends this before signing"
      }}
    ]{esc_json_cal}
  }}
]
```
"""
    (blind_dir / "calibration_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    out_res = out_dir.expanduser().resolve()
    shard_sha256 = {
        p.resolve().relative_to(out_res).as_posix(): sha256_text(p.read_text(encoding="utf-8"))
        for p in sorted(list(blind_dir.rglob("*")) + [out_dir / "packet_ref.json"])
        if p.is_file() and p.suffix in (".json", ".md", ".txt")
    }
    write_json(
        priv_dir / "calibration_key.json",
        {
            "packet_id": packet_id,
            "created_at_ns": time.time_ns(),
            "export_out_dir": str(out_res),
            "split": split,
            "mode": mode,
            "open_persona": persona_tag if mode == "open" else None,
            "open_persona_sha256": persona_sha if mode == "open" else None,
            "strictness": eff_strictness if mode == "open" else None,
            "rubric_version": rubric["rubric_version"],
            "dataset_sha256": dataset_sha256,
            "shard_sha256": shard_sha256,
            "blind_to_real": blind_to_real,
            "real_to_blind": real_to_blind,
            "cases": key_cases,
            "ground_truth": items,
        },
    )
    return {
        "packet_id": packet_id,
        "exported": len(manifest),
        "skipped_open_only_human_miss": skipped_open_only_hm,
        "shard_count": len(chunks),
        "shard_size": shard_size,
        "split": split,
        "mode": mode,
        "strictness": eff_strictness if mode == "open" else None,
        "out_dir": str(out_dir),
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "calibration_blind_packet.json"),
        "shard_files": shard_files,
        "prompt_file": str(blind_dir / "calibration_judge_prompt.md"),
        "key_location": "isolated_in_state_dir",
    }


def import_calibration_verdicts(
    target_repo: Path,
    cfg: dict[str, Any],
    rubric: dict[str, Any],
    *,
    packet_dir: Path,
    verdict_sources: list[tuple[str, str, Path]],
    run_id: str,
) -> dict[str, Any]:
    """Import blind calibration verdicts (merging shards per judge) and update val certifications strictly."""
    if not verdict_sources:
        raise ValueError("Provide at least one verdict file via --verdicts or --verdicts-json")

    state_dir = Path(cfg.get("_state_dir") or state_dir_for_target(target_repo))
    key_path = resolve_packet_key_file(state_dir, packet_dir, "calibration_key.json")
    key_obj = json.loads(key_path.read_text(encoding="utf-8"))
    exported_rv = str(key_obj.get("rubric_version") or "").strip()
    if exported_rv and exported_rv != rubric["rubric_version"]:
        raise ValueError(
            f"Rubric version mismatch: calibration packet was exported for rubric '{exported_rv}', "
            f"but active rubric is '{rubric['rubric_version']}'. Re-export calibration packet against the active rubric."
        )
    _verify_blind_shards_integrity(
        key_obj.get("shard_sha256"),
        kind="calibration",
        packet_dir=packet_dir,
        export_out_dir=str(key_obj.get("export_out_dir") or ""),
    )
    split = str(key_obj.get("split") or "all")
    mode = str(key_obj.get("mode") or "checklist")
    persona_tag = key_obj.get("open_persona")
    persona_sha = key_obj.get("open_persona_sha256")
    dataset_sha256 = str(key_obj.get("dataset_sha256") or "")
    blind_to_real: dict[str, str] = key_obj.get("blind_to_real") or {}
    items = key_obj.get("ground_truth") or []
    cases_meta = key_obj.get("cases") or {}
    cur_pid = str(key_obj.get("packet_id") or "")
    cur_ns = int(key_obj.get("created_at_ns") or 0)

    grouped = group_verdict_sources(verdict_sources)
    # Refuse replaying superseded or failed val calibration packets BEFORE writing ANY state!
    if split == "val" and cur_ns > 0:
        hist_p = state_dir / "calibration" / "eval_history.json"
        hist_map: dict[str, list[dict[str, Any]]] = {}
        if hist_p.is_file():
            try:
                loaded_h = json.loads(hist_p.read_text(encoding="utf-8"))
                if isinstance(loaded_h, dict):
                    hist_map = loaded_h
            except Exception:
                hist_map = {}
        cur_reg = (load_certified_reviewers(state_dir).get("reviewers") or {})
        for judge_id, _, _ in grouped:
            rkey = f"{judge_id}:{mode}"
            ev_list = list(hist_map.get(rkey) or [])
            reg_ent = cur_reg.get(rkey)
            if isinstance(reg_ent, dict) and int(reg_ent.get("packet_created_at_ns") or 0) > 0:
                if not any(
                    str(x.get("packet_id") or "") == str(reg_ent.get("packet_id") or "")
                    and int(x.get("packet_created_at_ns") or 0) == int(reg_ent.get("packet_created_at_ns") or 0)
                    for x in ev_list
                ):
                    ev_list.append(
                        {
                            "packet_id": reg_ent.get("packet_id"),
                            "packet_created_at_ns": int(reg_ent.get("packet_created_at_ns") or 0),
                            "passed_gate": reg_ent.get("passed_gate"),
                        }
                    )
            for idx_e, ev in enumerate(ev_list):
                ev_ns = int(ev.get("packet_created_at_ns") or 0)
                ev_pid = str(ev.get("packet_id") or "")
                if ev_ns > cur_ns:
                    raise ValueError(
                        f"Refusing to replay superseded calibration packet '{cur_pid}' for '{rkey}' "
                        f"over newer packet '{ev_pid}'. Export a fresh calibration packet to re-certify."
                    )
                if cur_pid and ev_pid and ev_pid != cur_pid and ev_ns == cur_ns and ev.get("passed_gate") is not True:
                    raise ValueError(
                        f"Refusing to replay calibration packet '{cur_pid}' for '{rkey}' over failed packet '{ev_pid}'."
                    )
                if cur_pid and ev_pid == cur_pid:
                    if ev.get("passed_gate") is not True:
                        raise ValueError(
                            f"Refusing to re-import failed calibration packet '{cur_pid}' for '{rkey}'. Export a fresh packet."
                        )
                    if any(str(later.get("packet_id") or "") != cur_pid for later in ev_list[idx_e + 1 :]):
                        raise ValueError(
                            f"Refusing to replay superseded calibration packet '{cur_pid}' for '{rkey}' after a newer evaluation."
                        )

    rmap = rubric_item_map(rubric)
    build_commit = git_head_short(target_repo)
    run_dir = state_dir / "runs" / run_id
    existing_cal_sum = run_dir / f"calibration_summary_{mode}.json"
    if split == "val" and existing_cal_sum.is_file():
        try:
            ex_c = json.loads(existing_cal_sum.read_text(encoding="utf-8"))
            ex_pid = str(ex_c.get("packet_id") or "")
            if ex_pid and cur_pid and ex_pid != cur_pid:
                raise ValueError(
                    f"Refusing to overwrite existing val calibration run '{run_id}' (packet '{ex_pid}') with different packet '{cur_pid}'."
                )
        except ValueError:
            raise
        except Exception:
            pass
    run_dir.mkdir(parents=True, exist_ok=True)
    verdicts_path = run_dir / ("verdicts.jsonl" if mode == "checklist" else "open_verdicts.jsonl")
    latency_sla = (cfg.get("governance") or {}).get("latency_sla")

    all_verdicts: list[dict[str, Any]] = []
    parse_failures: list[dict[str, Any]] = []
    coverage_by_reviewer: dict[str, dict[str, Any]] = {}
    policy_violations_by_reviewer: dict[str, int] = {}
    reviewer_families: dict[str, str] = {}
    expected_reviewers: list[str] = []
    judge_ids: list[str] = []

    for judge_id, judge_family, paths in grouped:
        judge_ids.append(judge_id)
        reviewer_id = f"{judge_id}_{mode}"
        reviewer_families[judge_id] = judge_family
        reviewer_families[reviewer_id] = judge_family
        expected_reviewers.append(reviewer_id)
        valid_for_judge = 0
        pol_viol_count = 0
        seen_cids: set[str] = set()
        for vpath in paths:
            try:
                rows_in = load_json_rows_tolerant(vpath)
            except ValueError as exc:
                parse_failures.append({"judge_id": judge_id, "file": str(vpath), "errors": [str(exc)]})
                continue
            for raw_v in rows_in:
                if not isinstance(raw_v, dict):
                    continue
                raw_cid = str(raw_v.get("case_id") or "").strip()
                cid = blind_to_real.get(raw_cid, "" if blind_to_real else raw_cid)
                cmeta = cases_meta.get(cid)
                if not cmeta:
                    continue
                if cid in seen_cids:
                    pol_viol_count += 1
                    parse_failures.append({"judge_id": judge_id, "case_id": cid, "errors": [f"duplicate_case_id:{raw_cid}"]})
                    continue
                seen_cids.add(cid)
                verdict, pvs, fatal_err = _sanitize_verdict(
                    raw_v,
                    run_id=run_id,
                    build_commit=build_commit,
                    case_id=cid,
                    genre=str(cmeta.get("genre") or "document"),
                    review_mode=mode,
                    rubric_version=rubric["rubric_version"],
                    reviewer_id=reviewer_id,
                    reviewer_family=judge_family,
                    rmap=rmap,
                    strict_calibration=True,
                    doc_chars=int(cmeta.get("chars") or 0),
                )
                pol_viol_count += len(pvs)
                if fatal_err or verdict is None:
                    parse_failures.append({"judge_id": judge_id, "case_id": cid, "errors": [fatal_err or "malformed verdict"]})
                    continue
                if mode == "open":
                    lat_info = None
                    if cmeta.get("wall_sec") is not None:
                        lat_info = evaluate_draft_latency(
                            case_id=cid,
                            chars=int(cmeta.get("chars") or 0),
                            wall_sec=float(cmeta["wall_sec"]),
                            has_docx=bool(cmeta.get("has_docx", False)),
                            sla=latency_sla,
                        )
                    verdict = _apply_strict_recipient_gates(
                        verdict, latency_info=lat_info, clamp_readiness=False
                    )
                errs = validate_verdict(verdict, rmap)
                if errs:
                    pol_viol_count += len(errs)
                    parse_failures.append({"judge_id": judge_id, "case_id": cid, "errors": errs})
                    continue
                all_verdicts.append(verdict)
                valid_for_judge += 1
        policy_violations_by_reviewer[reviewer_id] = pol_viol_count
        coverage_by_reviewer[judge_id] = {
            "family": judge_family,
            "files_merged": len(paths),
            "valid": valid_for_judge,
            "expected": len(items),
            "rate": round(valid_for_judge / max(1, len(items)), 4),
            "policy_violations": pol_viol_count,
        }

    verdicts_path.write_text(
        "\n".join(json.dumps(v, ensure_ascii=False) for v in all_verdicts) + ("\n" if all_verdicts else ""),
        encoding="utf-8",
    )
    score = score_calibration(
        all_verdicts,
        items,
        rmap,
        governance=cfg["governance"],
        split=split,
        expected_reviewers=expected_reviewers,
        policy_violations_by_reviewer=policy_violations_by_reviewer,
    )
    if split == "val":
        record_val_certifications(
            state_dir,
            mode=mode,
            rubric_version=rubric["rubric_version"],
            run_id=run_id,
            cal_report=score,
            reviewer_families=reviewer_families,
            open_persona=persona_tag,
            open_persona_sha256_val=persona_sha,
            dataset_sha256=dataset_sha256,
            packet_id=cur_pid,
            packet_created_at_ns=cur_ns,
        )
    expected_total = len(items) * len(grouped)
    summary = {
        "run_type": "calibration",
        "run_id": run_id,
        "packet_id": cur_pid or None,
        "packet_created_at_ns": cur_ns,
        "rubric_version": rubric["rubric_version"],
        "split": split,
        "mode": mode,
        "open_persona": persona_tag if mode == "open" else None,
        "open_persona_sha256": persona_sha if mode == "open" else None,
        "recorded_at": utc_now_iso(),
        "models": judge_ids,
        "host_harness_import": True,
        "verdicts_file": str(verdicts_path),
        "valid_verdicts": len(all_verdicts),
        "expected_verdicts": expected_total,
        "coverage_rate": round(len(all_verdicts) / max(1, expected_total), 4),
        "coverage_by_reviewer": coverage_by_reviewer,
        "parse_failures": parse_failures,
        "calibration_report": score,
    }
    write_json(run_dir / f"calibration_summary_{mode}.json", summary)
    pr_map = score.get("per_reviewer") or {}
    min_cov = float((cfg.get("governance") or {}).get("calibration_min_coverage", 0.95))
    cal_complete = bool(pr_map) and all(float(v.get("coverage_rate") or 0.0) >= min_cov for v in pr_map.values())
    mark_packet_imported(state_dir, packet_dir, packet_type=f"calibration_{mode}", run_id=run_id, complete=cal_complete)
    return summary


def export_audit_packets(
    target_repo: Path,
    cfg: dict[str, Any],
    rubric: dict[str, Any],
    *,
    drafts_items: list[dict[str, str]],
    out_dir: Path,
    open_persona: str = "",
    strictness: str = "auto",
    latency_records: list[dict[str, Any]] | None = None,
    positive_meta: dict[str, dict[str, Any]] | None = None,
    shard_size: int = 5,
    sandbox_dir: Path | None = None,
    bound_arm_b_tree_sha256: str = "",
    bound_sandbox_dir: str = "",
    drafts_json_path: str = "",
    bound_drafts_sha256: str = "",
    arm: str = "arm_b",
) -> dict[str, Any]:
    """Export sharded, physically isolated checklist & adversarial packets with private metadata & cryptographic shuffle."""
    state_dir = Path(cfg.get("_state_dir") or state_dir_for_target(target_repo))
    packet_id = make_packet_id("audit")
    created_at_ns = time.time_ns()
    if sandbox_dir is not None or bound_sandbox_dir:
        if arm != "arm_b":
            raise ValueError(f"Refusing to bind sandbox to audit export of arm='{arm}' (must evaluate arm_b).")
        if not drafts_json_path or not Path(drafts_json_path).expanduser().is_file():
            raise ValueError(
                "Refusing sandbox-bound export_audit_packets without an authenticated drafts_json_path "
                "registered via draft-import --sandbox."
            )
        from reconstruct import resolve_sandbox_binding

        eff_sb_arg = sandbox_dir if sandbox_dir is not None else Path(bound_sandbox_dir)
        drafts_p_res = Path(drafts_json_path).expanduser().resolve()
        cur_sb_hash, auth_sb_dir = resolve_sandbox_binding(
            drafts_p_res,
            sandbox_dir=eff_sb_arg,
            expected_target=target_repo,
        )
        if bound_arm_b_tree_sha256 and bound_arm_b_tree_sha256 != cur_sb_hash:
            raise ValueError(
                f"Sandbox arm_b_candidate drifted between draft-import ({bound_arm_b_tree_sha256[:12]}) "
                f"and audit-export ({cur_sb_hash[:12]}). Re-draft before exporting."
            )
        if bound_sandbox_dir and Path(bound_sandbox_dir).expanduser().resolve() != Path(auth_sb_dir).resolve():
            raise ValueError(
                f"Sandbox mismatch between draft-import ('{bound_sandbox_dir}') and audit-export ('{auth_sb_dir}')."
            )
        # Verify exported drafts_items match authoritative sandbox_meta.json["draft_bindings"] 1-to-1 AND have authentic non-empty source hashes!
        cur_drafts_sha = sha256_text(drafts_p_res.read_text(encoding="utf-8"))
        if bound_drafts_sha256 and bound_drafts_sha256 != cur_drafts_sha:
            raise ValueError("drafts.json digest mismatch on sandbox-bound export_audit_packets.")
        sb_meta = json.loads((Path(auth_sb_dir) / "sandbox_meta.json").read_text(encoding="utf-8"))
        auth_rec = (sb_meta.get("draft_bindings") or {}).get(cur_drafts_sha) or {}
        auth_content_hashes = auth_rec.get("case_arm_b_content_sha256") or {}
        if not auth_content_hashes or len(drafts_items) != len(auth_content_hashes):
            raise ValueError(
                f"Refusing sandbox-bound export_audit_packets: drafts_items count ({len(drafts_items)}) "
                f"does not match authenticated draft bundle ({len(auth_content_hashes)})."
            )
        empty_hash = canonical_text_hash("")
        auth_tel_snap = auth_rec.get("telemetry_snapshot") if isinstance(auth_rec.get("telemetry_snapshot"), dict) else {}
        eff_pmeta = dict(positive_meta or {})
        for it in drafts_items:
            cid = str(it.get("case_id") or "").strip()
            if cid not in auth_content_hashes or sha256_text(str(it.get("text") or "")) != auth_content_hashes[cid]:
                raise ValueError(
                    f"Refusing sandbox-bound export_audit_packets: draft '{cid}' does not match authenticated arm_b content in sandbox_meta.json."
                )
            src_h = str(it.get("source_sha256") or (eff_pmeta.get(cid) or {}).get("source_sha256") or "").strip()
            if not src_h or src_h == empty_hash:
                raise ValueError(
                    f"Refusing sandbox-bound export_audit_packets: case '{cid}' lacks a valid non-empty source_sha256."
                )
            # Reconcile per-case negative telemetry from authoritative telemetry_snapshot so direct API callers cannot strip it!
            at_entry = auth_tel_snap.get(cid) if isinstance(auth_tel_snap, dict) else None
            at_arm = at_entry.get("arm_b") if isinstance(at_entry, dict) and isinstance(at_entry.get("arm_b"), dict) else None
            if at_arm is not None:
                pm_c = dict(eff_pmeta.get(cid) or {})
                if at_arm.get("skill_triggered") is not None:
                    pm_c["skill_triggered"] = at_arm["skill_triggered"]
                if isinstance(at_arm.get("ref_reads"), list):
                    pm_c["ref_reads_count"] = len(at_arm["ref_reads"])
                eff_pmeta[cid] = pm_c
        positive_meta = eff_pmeta
        bound_arm_b_tree_sha256 = cur_sb_hash
        bound_sandbox_dir = str(Path(auth_sb_dir).resolve())
        bound_drafts_sha256 = cur_drafts_sha

    priv_dir = packet_private_dir(state_dir, packet_id)
    chk_dir = out_dir / "blind_checklist"
    opn_dir = out_dir / "blind_open"
    chk_shards_dir = chk_dir / "shards"
    opn_shards_dir = opn_dir / "shards"
    chk_shards_dir.mkdir(parents=True, exist_ok=True)
    opn_shards_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)

    first_txt = drafts_items[0]["text"] if drafts_items else ""
    req_strict = (strictness or str((cfg.get("governance") or {}).get("open_strictness") or "auto")).strip().lower()
    escalation_reason = ""
    if req_strict == "auto":
        esc_flag, escalation_reason = detect_saturation_escalation(state_dir, governance=cfg.get("governance"))
        eff_strictness = "escalated" if esc_flag else "standard"
    elif req_strict in ("standard", "escalated"):
        eff_strictness = req_strict
        escalation_reason = "explicit_flag"
    else:
        eff_strictness = "standard"
        escalation_reason = "fallback_standard"
    persona_tag, persona_txt = resolve_open_persona(cfg, open_persona, use_zh=_is_cjk_heavy(first_txt), strictness=eff_strictness)
    persona_sha = open_persona_sha256(persona_txt)
    domain_str = str(cfg.get("domain") or "general_writing")

    ordered_chk = list(drafts_items)
    ordered_opn = list(drafts_items)
    rng_chk = random.Random(secrets.randbits(64))
    rng_opn = random.Random(secrets.randbits(64))
    rng_chk.shuffle(ordered_chk)
    rng_opn.shuffle(ordered_opn)
    chk_nonce = secrets.token_hex(8)
    opn_nonce = secrets.token_hex(8)
    blind_to_real_checklist: dict[str, str] = {}
    real_to_blind_checklist: dict[str, str] = {}
    blind_to_real_open: dict[str, str] = {}
    real_to_blind_open: dict[str, str] = {}
    source_hashes: dict[str, str] = {}
    chk_cases: list[dict[str, Any]] = []
    opn_cases: list[dict[str, Any]] = []
    for idx, it in enumerate(ordered_chk, 1):
        real_cid = str(it["case_id"])
        blind_id = f"CHK_{chk_nonce}_{idx:03d}"
        blind_to_real_checklist[blind_id] = real_cid
        real_to_blind_checklist[real_cid] = blind_id
        pm = (positive_meta or {}).get(real_cid) or {}
        src_hash = str(it.get("source_sha256") or pm.get("source_sha256") or "").strip()
        if src_hash:
            source_hashes[real_cid] = src_hash
        chk_row = {"case_id": blind_id, "genre": it["genre"], "source_brief": it.get("source_brief", ""), "text": it["text"]}
        if it.get("incoming_context"):
            chk_row["incoming_context"] = str(it["incoming_context"])
        chk_cases.append(chk_row)
    for idx, it in enumerate(ordered_opn, 1):
        real_cid = str(it["case_id"])
        blind_id = f"OPN_{opn_nonce}_{idx:03d}"
        blind_to_real_open[blind_id] = real_cid
        real_to_blind_open[real_cid] = blind_id
        opn_row: dict[str, Any] = {
            "case_id": blind_id,
            "genre": it["genre"],
            "recipient_role_hint": infer_recipient_role(it["text"], it["genre"], it.get("source_brief", ""), domain=domain_str),
            "source_brief": it.get("source_brief", ""),
            "text": it["text"],
        }
        if it.get("incoming_context"):
            opn_row["incoming_context"] = str(it["incoming_context"])
        opn_cases.append(opn_row)
    blind_to_real = dict(blind_to_real_checklist)
    real_to_blind = dict(real_to_blind_checklist)

    chk_chunks = _chunk_list(chk_cases, shard_size)
    opn_chunks = _chunk_list(opn_cases, shard_size)
    chk_shard_files: list[str] = []
    opn_shard_files: list[str] = []
    for idx, ch in enumerate(chk_chunks, 1):
        sf = chk_shards_dir / f"shard_{idx:02d}.json"
        write_json(sf, {"mode": "checklist", "shard_index": idx, "total_shards": len(chk_chunks), "rubric_version": rubric["rubric_version"], "rubric": rubric, "cases": ch})
        chk_shard_files.append(str(sf))
    for idx, ch in enumerate(opn_chunks, 1):
        sf = opn_shards_dir / f"shard_{idx:02d}.json"
        write_json(sf, {"mode": "open", "shard_index": idx, "total_shards": len(opn_chunks), "persona_tag": persona_tag, "strictness": eff_strictness, "open_persona": persona_txt, "cases": ch})
        opn_shard_files.append(str(sf))

    if len(chk_chunks) <= 1:
        write_json(chk_dir / "audit_checklist_packet.json", {"mode": "checklist", "rubric_version": rubric["rubric_version"], "rubric": rubric, "cases": chk_cases})
        write_json(opn_dir / "audit_open_packet.json", {"mode": "open", "persona_tag": persona_tag, "open_persona": persona_txt, "cases": opn_cases})
    else:
        write_json(chk_dir / "audit_checklist_packet.json", {"mode": "checklist", "sharded": True, "total_shards": len(chk_chunks), "shards": [f"shards/shard_{i:02d}.json" for i in range(1, len(chk_chunks) + 1)]})
        write_json(opn_dir / "audit_open_packet.json", {"mode": "open", "sharded": True, "total_shards": len(opn_chunks), "shards": [f"shards/shard_{i:02d}.json" for i in range(1, len(opn_chunks) + 1)]})

    write_json(out_dir / "packet_ref.json", {"packet_id": packet_id, "kind": "audit"})
    write_packet_index(
        state_dir,
        packet_id,
        packet_type="audit",
        out_dir=out_dir,
        item_count=len(drafts_items),
        shard_count=len(chk_chunks),
        shard_files=chk_shard_files + opn_shard_files,
        extra={
            "open_persona": persona_tag,
            "bound_sandbox_dir": bound_sandbox_dir or None,
            "checklist_shards": chk_shard_files,
            "open_shards": opn_shard_files,
        },
    )

    shard_note = (
        f"Split into `{len(chk_chunks)}` shards (`shards/shard_01.json`..`shards/shard_{len(chk_chunks):02d}.json`). Audit ONE shard per reviewer call and pass all shard outputs for the same judge via repeatable flags."
        if len(chk_chunks) > 1
        else "Read the packet JSON (`audit_*_packet.json` or `shards/shard_01.json`)."
    )
    chk_prompt = f"""# RedPen Blind Checklist Audit (In-Rubric Floor · Host Reviewer)

- Cases: `{len(chk_cases)}` | Shards: `{len(chk_chunks)}` | Frozen Rubric: `{rubric['rubric_version']}`
- **Strict Isolation**: Read ONLY your assigned shard inside `blind_checklist/`. Do NOT read `SKILL.md`, rule files, or `blind_open/`, and NEVER search the web.
- {shard_note}
- Respect `max_severity` caps (`practice`/`style` clauses must NEVER be `P0`). Pass honestly as `"PASS"` with `"findings": []` when free of substantive defects.
- **Output**: Write the valid JSON array to your assigned file (or print ONLY the valid JSON array directly if read-only):

```json
[
  {{
    "case_id": "CASE_01",
    "verdict": "PASS | CONDITIONAL_PASS | FAIL",
    "summary": "One-sentence summary",
    "findings": [
      {{
        "rubric_id": "R1.1",
        "failure_mode_id": "canonical_snake_case_id",
        "severity": "P0 | P1 | P2",
        "evidence_quote": "exact verbatim quote",
        "reason": "concrete explanation",
        "recommended_carrier": "L1_engine_or_script | L2_domain_leaf | L3_core_rule"
      }}
    ]
  }}
]
```
"""
    esc_instr_aud = (
        "\n  3. **Track 3 (Escalated Multi-Lens Guilt-Presumption & Reverse-Proof `suspect_hypotheses`)**: Standard checks hit pass saturation — first list 4 concrete quote-backed suspect spans (1 per lens across ALL FOUR lenses: `liability_authority` [blame-shift/offense/arguing back/casual register on grave matters/unauthorized commitments leaving no room], `focus_drift_intrusion` [priority inversion/topic drift/saying what must not be said], `logic_mindset` [whole-document logic breaks & situational attitude/register mismatch vs neutral consultant drift], `ai_form_overengineering` [textbook AI restructuring]), prioritizing deep substantive flaws BEFORE surface form and NEVER skipping a lens before passing. Then run BOTH `blocks_argument_or_action` AND `consistent_with_real_docs` counter-verification in `reverse_proof` against flagship published gold originals. ONLY promote suspects where `blocks_argument_or_action: true` AND `consistent_with_real_docs: false` (`proven_rejectable: true`) into `findings`; DISMISS (`proven_rejectable: false`) whenever authentic flagship documents legitimately write that way!"
        if eff_strictness == "escalated"
        else ""
    )
    esc_json_aud = (
        """,
    "suspect_hypotheses": [
      {{
        "guilt_lens": "liability_authority | focus_drift_intrusion | logic_mindset | ai_form_overengineering",
        "quote": "exact suspicious span",
        "suspect_reason": "why this creates liability/blame-shift, focus drift/intrusion, logic/mindset break, or AI over-engineering",
        "blocks_argument_or_action": true,
        "consistent_with_real_docs": false,
        "reverse_proof": "counter-argument testing flagship published gold conventions and substantive impact",
        "proven_rejectable": true
      }}
    ]"""
        if eff_strictness == "escalated"
        else ""
    )
    opn_prompt = f"""# RedPen Blind Adversarial Audit (Out-of-Rubric Strict Recipient · Host Reviewer)

- Cases: `{len(opn_cases)}` | Shards: `{len(opn_chunks)}` | Persona: `{persona_tag}` | Strictness: `{eff_strictness}`
- **Strict Isolation**: Read ONLY your assigned shard inside `blind_open/`. Do NOT read `blind_checklist/`, any rubric, or skill files, and NEVER search the web.
- {shard_note}
- Operate strictly WITHOUT a checklist using `open_persona`, each case's `recipient_role_hint`, and `incoming_context` (what the recipient already knows from their incoming request, if present):
  1. **Track 1 (Rejection Gate)**: Reject ONLY for concrete, quote-backed blocking flaws; pass honestly as `"PASS"` if ready to act on.
  2. **Track 2 (Minimal Red-Pen Surgery `redpen_edits`)**: Even on `"PASS"` drafts, list minimal surgical `DELETE` / `REPLACE` / `INSERT` strokes you would make before signing (e.g. deleting redundant restatement of `incoming_context`, superfluous pronouns/filler, or fixing role/tone slips). **Never** do cosmetic synonym swaps — return `"redpen_edits": []` if crisp and clean.{esc_instr_aud}
- **Output**: Write the valid JSON array to your assigned file (or print ONLY the valid JSON array directly if read-only):

```json
[
  {{
    "case_id": "CASE_01",
    "recipient_role": "role adopted",
    "decision_readiness_1_5": 4,
    "verdict": "PASS | CONDITIONAL_PASS | FAIL",
    "summary": "One-sentence verdict",
    "findings": [
      {{
        "rubric_id": "OPEN_NEW",
        "failure_mode_id": "short_snake_case_id",
        "severity": "P0 | P1",
        "evidence_quote": "exact verbatim quote",
        "reason": "concrete rejection reason",
        "recommended_carrier": "L2_domain_leaf"
      }}
    ],
    "redpen_edits": [
      {{
        "op": "DELETE | REPLACE | INSERT",
        "quote": "exact verbatim span",
        "replacement": "concise fix (empty string for DELETE)",
        "reason_category": "redundancy_restating_incoming | authority_tone_slip | missing_actionable_detail | ai_template_filler | scope_or_logic_gap | other_substantive_edit",
        "reason": "concrete reason for red-pen edit"
      }}
    ]{esc_json_aud}
  }}
]
```
"""
    (chk_dir / "audit_checklist_prompt.md").write_text(chk_prompt, encoding="utf-8")
    (opn_dir / "audit_open_prompt.md").write_text(opn_prompt, encoding="utf-8")
    out_res = out_dir.expanduser().resolve()
    audit_shard_sha256 = {
        p.resolve().relative_to(out_res).as_posix(): sha256_text(p.read_text(encoding="utf-8"))
        for p in sorted(list(chk_dir.rglob("*")) + list(opn_dir.rglob("*")) + [out_dir / "packet_ref.json"])
        if p.is_file() and p.suffix in (".json", ".md", ".txt")
    }
    write_json(
        priv_dir / "audit_meta.json",
        {
            "packet_id": packet_id,
            "created_at_ns": created_at_ns,
            "export_out_dir": str(out_res),
            "arm": arm,
            "bound_arm_b_tree_sha256": bound_arm_b_tree_sha256 or None,
            "bound_sandbox_dir": bound_sandbox_dir or None,
            "drafts_json": drafts_json_path or None,
            "bound_drafts_sha256": bound_drafts_sha256 or None,
            "shard_sha256": audit_shard_sha256,
            "domain": domain_str,
            "rubric_version": rubric["rubric_version"],
            "open_persona": persona_tag,
            "open_persona_sha256": persona_sha,
            "open_strictness": eff_strictness,
            "escalation_reason": escalation_reason,
            "blind_to_real": blind_to_real,
            "real_to_blind": real_to_blind,
            "blind_to_real_checklist": blind_to_real_checklist,
            "real_to_blind_checklist": real_to_blind_checklist,
            "blind_to_real_open": blind_to_real_open,
            "real_to_blind_open": real_to_blind_open,
            "expected_case_ids": sorted(str(it["case_id"]) for it in drafts_items),
            "source_hashes": source_hashes,
            "drafts_items": drafts_items,
            "latency_records": latency_records or [],
            "positive_meta": positive_meta or {},
        },
    )
    return {
        "packet_id": packet_id,
        "exported_cases": len(drafts_items),
        "shard_count": len(chk_chunks),
        "shard_size": shard_size,
        "out_dir": str(out_dir),
        "checklist_dir": str(chk_dir),
        "checklist_packet": str(chk_dir / "audit_checklist_packet.json"),
        "checklist_shards": chk_shard_files,
        "checklist_prompt": str(chk_dir / "audit_checklist_prompt.md"),
        "open_dir": str(opn_dir),
        "open_packet": str(opn_dir / "audit_open_packet.json"),
        "open_shards": opn_shard_files,
        "open_prompt": str(opn_dir / "audit_open_prompt.md"),
        "open_strictness": eff_strictness,
        "escalation_reason": escalation_reason,
        "meta_location": "isolated_in_state_dir",
    }


def import_audit_verdicts(
    target_repo: Path,
    cfg: dict[str, Any],
    rubric: dict[str, Any],
    *,
    packet_dir: Path,
    checklist_sources: list[tuple[str, str, Path]],
    open_sources: list[tuple[str, str, Path]] | None = None,
    run_id: str,
    run_kind: str = "auto",
    min_progress_batch: int = 12,
    require_certified: bool = False,
    sandbox_dir: Path | None = None,
) -> dict[str, Any]:
    """Import checklist + adversarial verdicts (merging shards per judge), enforcing dual-channel & content freshness."""
    from ledger import load_validated_verdicts, summarize_verdicts
    from open_diff import compare_checklist_vs_open
    from reconstruct import _fact_token_recall, evaluate_length_guard, summarize_turing_runs
    from watchlist import ingest_open_findings, ingest_redpen_edits, ingest_verdicts, load_watchlist, save_watchlist

    if not checklist_sources:
        raise ValueError("Provide at least one checklist verdict file via --checklist-verdicts")

    state_dir = Path(cfg.get("_state_dir") or state_dir_for_target(target_repo))
    meta_path = resolve_packet_key_file(state_dir, packet_dir, "audit_meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_rv = str(meta.get("rubric_version") or "").strip()
    cur_rv = str(rubric.get("rubric_version") or "").strip()
    if meta_rv and cur_rv and meta_rv != cur_rv:
        raise ValueError(
            f"Rubric version mismatch on audit-import: packet was exported for '{meta_rv}', "
            f"cannot import against active rubric '{cur_rv}'."
        )
    # Validate blind shards (inside actual packet_dir!), sandbox binding (FAIL CLOSED!) & drafts digest BEFORE persistence!
    _verify_blind_shards_integrity(
        meta.get("shard_sha256"),
        kind="audit",
        packet_dir=packet_dir,
        export_out_dir=str(meta.get("export_out_dir") or ""),
    )
    eff_sandbox = sandbox_dir
    if eff_sandbox is None and meta.get("bound_sandbox_dir"):
        eff_sandbox = Path(str(meta["bound_sandbox_dir"])).expanduser().resolve()
    if eff_sandbox is not None:
        from sandbox import verify_sandbox_binding

        eval_arm = str(meta.get("arm") or "arm_b")
        if eval_arm != "arm_b":
            raise ValueError(
                f"Refusing to bind audit of arm='{eval_arm}' to sandbox arm_b_candidate (must evaluate arm_b)."
            )
        verify_sandbox_binding(
            eff_sandbox,
            kind="audit",
            expected_target=target_repo,
            bound_tree_sha256=str(meta.get("bound_arm_b_tree_sha256") or ""),
            bound_sandbox_dir=str(meta.get("bound_sandbox_dir") or ""),
            packet_id=str(meta.get("packet_id") or ""),
            packet_created_at_ns=int(meta.get("created_at_ns") or 0),
        )
    if meta.get("bound_drafts_sha256") and meta.get("drafts_json"):
        dp = Path(str(meta["drafts_json"]))
        if not dp.is_file() or sha256_text(dp.read_text(encoding="utf-8")) != str(meta["bound_drafts_sha256"]):
            raise ValueError(
                "drafts.json was modified or removed AFTER audit-export. Re-export and re-evaluate before importing."
            )

    drafts_items: list[dict[str, str]] = meta.get("drafts_items") or []
    latency_records: list[dict[str, Any]] = meta.get("latency_records") or []
    positive_meta: dict[str, dict[str, Any]] = meta.get("positive_meta") or {}
    blind_to_real_chk: dict[str, str] = meta.get("blind_to_real_checklist") or meta.get("blind_to_real") or {}
    blind_to_real_opn: dict[str, str] = meta.get("blind_to_real_open") or meta.get("blind_to_real") or {}
    source_hashes: dict[str, str] = meta.get("source_hashes") or {}
    domain_str = str(meta.get("domain") or cfg.get("domain") or "general_writing")
    persona_tag = str(meta.get("open_persona") or "strict_recipient")
    meta_psha = str(meta.get("open_persona_sha256") or "").strip()
    expected_persona_hashes = {meta_psha} if meta_psha else accepted_open_persona_hashes(cfg, persona_tag)

    chk_grouped = group_verdict_sources(checklist_sources)
    opn_grouped = group_verdict_sources(list(open_sources or []))

    # Block direct reuse of the same verdict file path or byte-identical content across checklist and open channels!
    if opn_grouped:
        chk_paths_res = {p.expanduser().resolve() for _, _, ps in chk_grouped for p in ps}
        opn_paths_res = {p.expanduser().resolve() for _, _, ps in opn_grouped for p in ps}
        overlap_paths = chk_paths_res & opn_paths_res
        if overlap_paths:
            raise ValueError(
                f"Refusing to reuse identical verdict file(s) across checklist and open channels: {[p.name for p in sorted(overlap_paths)]}"
            )
        chk_content_shas = {sha256_text(p.read_text(encoding="utf-8")) for p in chk_paths_res if p.is_file()}
        opn_content_shas = {sha256_text(p.read_text(encoding="utf-8")) for p in opn_paths_res if p.is_file()}
        if chk_content_shas & opn_content_shas:
            raise ValueError(
                "Refusing byte-identical verdict file content across checklist and open channels; each channel must be reviewed independently."
            )

    if require_certified and not opn_grouped:
        raise ValueError(
            "--require-certified production audit requires both --checklist-verdicts and --open-verdicts "
            "(checklist-only runs are exploratory and ineligible for production certification)."
        )

    rmap = rubric_item_map(rubric)
    build_commit = git_head_short(target_repo)

    chk_ids = [jid for jid, _, _ in chk_grouped]
    opn_ids = [jid for jid, _, _ in opn_grouped]
    uncal_chk = check_reviewer_certifications(
        state_dir,
        chk_ids,
        mode="checklist",
        rubric_version=rubric["rubric_version"],
        governance=cfg.get("governance"),
    )
    uncal_opn = (
        check_reviewer_certifications(
            state_dir,
            opn_ids,
            mode="open",
            rubric_version=rubric["rubric_version"],
            governance=cfg.get("governance"),
            open_persona=persona_tag,
            open_persona_hashes=expected_persona_hashes,
        )
        if opn_ids
        else []
    )
    uncalibrated_warnings = uncal_chk + uncal_opn
    if require_certified and uncalibrated_warnings:
        raise ValueError(
            "--require-certified gate blocked uncalibrated reviewer(s): "
            + "; ".join(w["message"] for w in uncalibrated_warnings)
        )

    runs_root = state_dir / "runs"
    prior_seen_hashes: set[str] = set()
    prior_seen_legacy_cases: set[str] = set()
    seen_ledger_p = state_dir / "anchors" / "audit_seen_hashes.jsonl"
    if seen_ledger_p.is_file():
        for lrec in load_jsonl(seen_ledger_p):
            for sh in lrec.get("source_hashes") or []:
                if sh:
                    prior_seen_hashes.add(str(sh))
            if not (lrec.get("source_hashes") or []):
                for lc in lrec.get("case_ids") or []:
                    if lc:
                        prior_seen_legacy_cases.add(str(lc))
    if runs_root.is_dir():
        for prev_dir in runs_root.iterdir():
            if not prev_dir.is_dir() or is_calibration_run_dir(prev_dir):
                continue
            # Include existing run_dir BEFORE overwrite so re-importing with identical run_id cannot gain fake fresh credit
            for jf in ("verdicts.jsonl", "open_verdicts.jsonl"):
                jp = prev_dir / jf
                if jp.is_file():
                    for line in jp.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if '"case_id"' in line:
                            try:
                                obj = json.loads(line)
                                sh = str(obj.get("source_content_sha256") or "").strip()
                                if sh:
                                    prior_seen_hashes.add(sh)
                                elif obj.get("case_id"):
                                    prior_seen_legacy_cases.add(str(obj["case_id"]))
                            except Exception:
                                pass

    item_map = {it["case_id"]: it for it in drafts_items}
    first_txt = drafts_items[0]["text"] if drafts_items else ""
    latency_sla = (cfg.get("governance") or {}).get("latency_sla")
    ux_latency = (
        evaluate_batch_latency(latency_records, sla=latency_sla, use_zh=_is_cjk_heavy(first_txt))
        if latency_records
        else None
    )
    lat_by_cid = {e["case_id"]: e for e in ((ux_latency or {}).get("per_case") or [])}

    def _load_grouped(grouped: list[tuple[str, str, list[Path]]], mode: str):
        mode_b2r = blind_to_real_opn if mode == "open" else blind_to_real_chk
        out_v: list[dict[str, Any]] = []
        fails: list[dict[str, Any]] = []
        cov: dict[str, dict[str, Any]] = {}
        for jid, fam, paths in grouped:
            judge_by_cid: dict[str, dict[str, Any]] = {}
            seen_cids: set[str] = set()
            for path in paths:
                try:
                    rows_in = load_json_rows_tolerant(path)
                except ValueError as exc:
                    fails.append({"judge_id": jid, "file": str(path), "mode": mode, "errors": [str(exc)]})
                    continue
                for rv in rows_in:
                    if not isinstance(rv, dict):
                        continue
                    raw_cid = str(rv.get("case_id") or "").strip()
                    cid = mode_b2r.get(raw_cid, "" if mode_b2r else raw_cid)
                    if cid not in item_map:
                        continue
                    if cid in seen_cids:
                        # Fail closed: invalidate earlier verdict on conflicting/duplicate case_id!
                        judge_by_cid.pop(cid, None)
                        fails.append({"judge_id": jid, "case_id": cid, "mode": mode, "errors": [f"duplicate_case_id:{raw_cid}"]})
                        continue
                    seen_cids.add(cid)
                    r_id = f"{jid}_{mode}"
                    v, pvs, fatal_err = _sanitize_verdict(
                        rv,
                        run_id=run_id,
                        build_commit=build_commit,
                        case_id=cid,
                        genre=item_map[cid]["genre"],
                        review_mode=mode,
                        rubric_version=rubric["rubric_version"],
                        reviewer_id=r_id,
                        reviewer_family=fam,
                        rmap=rmap,
                        strict_calibration=False,
                        doc_chars=len(str(item_map[cid].get("text") or "")),
                    )
                    if fatal_err or v is None:
                        fails.append({"judge_id": jid, "case_id": cid, "mode": mode, "errors": [fatal_err or "malformed verdict"]})
                        continue
                    if pvs:
                        fails.append({"judge_id": jid, "case_id": cid, "mode": mode, "errors": [f"policy_violation:{p}" for p in pvs]})
                        continue
                    if mode == "open":
                        v = _apply_strict_recipient_gates(v, latency_info=lat_by_cid.get(cid))
                    errs = validate_verdict(v, rmap)
                    if errs:
                        fails.append({"judge_id": jid, "case_id": cid, "mode": mode, "errors": errs})
                        continue
                    sh = source_hashes.get(cid)
                    if sh:
                        v["source_content_sha256"] = sh
                    judge_by_cid[cid] = v
            valid_list = list(judge_by_cid.values())
            out_v.extend(valid_list)
            m_valid = len(valid_list)
            cov[jid] = {
                "family": fam,
                "files_merged": len(paths),
                "valid": m_valid,
                "expected": len(drafts_items),
                "rate": round(m_valid / max(1, len(drafts_items)), 4),
            }
        return out_v, fails, cov

    chk_verdicts, chk_fails, chk_cov = _load_grouped(chk_grouped, "checklist")
    opn_verdicts: list[dict[str, Any]] = []
    opn_fails: list[dict[str, Any]] = []
    opn_cov: dict[str, dict[str, Any]] = {}
    if opn_grouped:
        opn_verdicts, opn_fails, opn_cov = _load_grouped(opn_grouped, "open")

    min_cov = float((cfg.get("governance") or {}).get("calibration_min_coverage", 0.95))
    chk_cov_ok = bool(chk_cov) and all(c["rate"] >= min_cov for c in chk_cov.values())
    has_open_channel = bool(opn_grouped) and bool(opn_verdicts)
    opn_cov_ok = (not opn_grouped) or (bool(opn_cov) and all(c["rate"] >= min_cov for c in opn_cov.values()))
    chk_cids = {v["case_id"] for v in chk_verdicts}
    opn_cids = {v["case_id"] for v in opn_verdicts}
    joint_cids = chk_cids & opn_cids
    joint_cov_rate = round(len(joint_cids) / max(1, len(drafts_items)), 4) if drafts_items else 0.0
    dual_channel_complete = bool(chk_verdicts) and chk_cov_ok and has_open_channel and opn_cov_ok and (joint_cov_rate >= min_cov)
    audit_coverage_ok = bool(drafts_items) and bool(chk_verdicts) and chk_cov_ok and opn_cov_ok and (not has_open_channel or joint_cov_rate >= min_cov)
    evidence_level = "dual_channel_production" if dual_channel_complete else "exploratory_checklist_only"

    evaluated_cids = sorted(chk_cids)
    fresh_cases: list[str] = []
    retest_cases: list[str] = []
    unverified_freshness_cases: list[str] = []
    seen_batch_hashes: set[str] = set()
    for cid in evaluated_cids:
        sh = source_hashes.get(cid, "")
        if not sh:
            # No frozen source_sha256 (e.g. --dataset omitted or unhashed): fail closed on freshness!
            if cid in prior_seen_legacy_cases:
                retest_cases.append(cid)
            else:
                unverified_freshness_cases.append(cid)
        elif sh in prior_seen_hashes or sh in seen_batch_hashes:
            retest_cases.append(cid)
        elif cid in prior_seen_legacy_cases:
            # Fail closed: unhashed legacy run already used this exact case_id; cannot prove novelty
            retest_cases.append(cid)
        else:
            seen_batch_hashes.add(sh)
            fresh_cases.append(cid)

    eff_kind = run_kind if run_kind in ("progress", "retest") else ("retest" if is_retest_run_id(run_id) else "progress")
    prog_reasons: list[str] = []
    if not audit_coverage_ok:
        prog_reasons.append(f"INCOMPLETE_AUDIT_COVERAGE: reviewer or joint dual-channel coverage ({joint_cov_rate:.1%}) fell below {min_cov:.0%}")
    if not dual_channel_complete:
        prog_reasons.append("MISSING_OR_INCOMPLETE_OPEN_CHANNEL: dual-channel joint coverage required for production progress")
    if eff_kind != "progress":
        prog_reasons.append("RETEST_RUN_KIND: retest runs verify targeted fixes and do not count on progress curves")
    if len(evaluated_cids) < min_progress_batch:
        prog_reasons.append(f"SMALL_BATCH_LT_{min_progress_batch}: only {len(evaluated_cids)} evaluated cases (recommended >= {min_progress_batch})")
    if unverified_freshness_cases and eff_kind == "progress":
        prog_reasons.append(
            f"UNVERIFIED_SOURCE_FRESHNESS: {len(unverified_freshness_cases)} case(s) lack frozen source_sha256 (pass --dataset with source_file/source_sha256)"
        )
    if len(fresh_cases) < min_progress_batch and eff_kind == "progress":
        prog_reasons.append(f"INSUFFICIENT_FRESH_CASES: {len(fresh_cases)} fresh vs {len(retest_cases)} repeated ({len(unverified_freshness_cases)} unverified)")
    if uncal_chk:
        prog_reasons.append("UNCALIBRATED_CHECKLIST_REVIEWER: checklist reviewer lacks active val certification")
    if uncal_opn:
        prog_reasons.append("UNCALIBRATED_OPEN_REVIEWER: open adversarial reviewer lacks active val certification")
    progress_validity = {
        "run_kind": eff_kind,
        "evidence_level": evidence_level,
        "dual_channel_complete": dual_channel_complete,
        "joint_dual_channel_coverage": joint_cov_rate,
        "counts_as_progress": len(prog_reasons) == 0,
        "total_cases": len(drafts_items),
        "evaluated_cases": len(evaluated_cids),
        "fresh_case_count": len(fresh_cases),
        "retest_case_count": len(retest_cases),
        "unverified_freshness_count": len(unverified_freshness_cases),
        "min_progress_batch": min_progress_batch,
        "reasons": prog_reasons,
    }

    run_dir = state_dir / "runs" / run_id
    chk_path = run_dir / "verdicts.jsonl"
    opn_path = run_dir / "open_verdicts.jsonl"
    opn_diff = compare_checklist_vs_open(chk_verdicts, opn_verdicts, rmap) if opn_verdicts else None

    open_p01_findings = sum(
        1
        for v in opn_verdicts
        for f in (v.get("findings") or [])
        if f.get("recommended_carrier") not in NON_REAL_CARRIERS and f.get("severity") in ("P0", "P1")
    )
    open_flagged_cases = len({v["case_id"] for v in opn_verdicts if v.get("verdict") != "PASS"})

    wl_path = state_dir / "watchlist.json"
    wl = load_watchlist(wl_path)
    history_rows = []
    skipped_history_runs: list[str] = []
    open_dirty_hist_runs: set[str] = set()
    if runs_root.is_dir():
        chk_res = chk_path.resolve()
        hist_files = sorted(runs_root.glob("*/verdicts.jsonl"), key=lambda hp: (run_timestamp_key(hp.parent), hp.parent.name))
        for hp in hist_files:
            if hp.resolve() == chk_res or is_calibration_run_dir(hp.parent):
                continue
            try:
                hrows = load_validated_verdicts(hp, rmap)
                if hrows:
                    history_rows.append((hp.parent.name, hrows))
                    # Carbon P2: also inspect historical open channel so an open-blocked prior round never inflates clean_tail_rounds!
                    sum_hist_p = hp.parent / "draft_audit_summary.json"
                    if sum_hist_p.is_file():
                        try:
                            sh_obj = json.loads(sum_hist_p.read_text(encoding="utf-8"))
                            if int(sh_obj.get("open_p01_findings") or 0) > 0 or sh_obj.get("dual_channel_complete") is False:
                                open_dirty_hist_runs.add(hp.parent.name)
                        except Exception:
                            pass
                    opn_hist_p = hp.parent / "open_verdicts.jsonl"
                    if opn_hist_p.is_file() and hp.parent.name not in open_dirty_hist_runs:
                        try:
                            for ov in load_jsonl(opn_hist_p):
                                if any(
                                    f.get("recommended_carrier") not in NON_REAL_CARRIERS and f.get("severity") in ("P0", "P1")
                                    for f in (ov.get("findings") or [])
                                ):
                                    open_dirty_hist_runs.add(hp.parent.name)
                                    break
                        except Exception:
                            pass
            except ValueError:
                skipped_history_runs.append(hp.parent.name)
                continue

    round_hist_p = state_dir / "anchors" / "audit_round_history.jsonl"
    max_stop_rp_hist = float((cfg.get("governance") or {}).get("stop_signal_max_redpen_rate", 0.20))
    if round_hist_p.is_file():
        for hrec in load_jsonl(round_hist_p):
            hr_rp = hrec.get("redpen_case_rate")
            if (
                int(hrec.get("open_p01_findings") or 0) > 0
                or hrec.get("dual_channel_complete") is False
                or (isinstance(hr_rp, (int, float)) and float(hr_rp) > max_stop_rp_hist)
            ):
                open_dirty_hist_runs.add(str(hrec.get("run_id") or ""))

    ledger_sum = summarize_verdicts(
        chk_verdicts,
        rmap,
        watchlist=wl,
        history_run_rows=history_rows,
        governance=cfg["governance"],
        skipped_history_runs=skipped_history_runs,
    )
    stop_blocked_by_open = False
    # Check append-only audit_round_history so reusing a dirty run_id cannot erase prior open-dirty rounds!
    prior_round_dirty = False
    if round_hist_p.is_file():
        prev_r_rows = load_jsonl(round_hist_p)
        if prev_r_rows:
            last_prev = prev_r_rows[-1]
            lp_rp = last_prev.get("redpen_case_rate")
            if (
                int(last_prev.get("open_p01_findings") or 0) > 0
                or last_prev.get("dual_channel_complete") is False
                or (isinstance(lp_rp, (int, float)) and float(lp_rp) > max_stop_rp_hist)
            ):
                prior_round_dirty = True
    if open_p01_findings > 0 or not dual_channel_complete:
        ledger_sum["clean_tail_rounds"] = 0
        ledger_sum["stop_signal"] = False
        stop_blocked_by_open = open_p01_findings > 0
    elif (open_dirty_hist_runs or prior_round_dirty) and ledger_sum.get("clean_tail_rounds", 0) > 1:
        adj_tail = 1 if ledger_sum.get("clean_tail_rounds", 0) >= 1 else 0
        if adj_tail and not prior_round_dirty:
            for h_name, _ in reversed(history_rows):
                if h_name in open_dirty_hist_runs:
                    stop_blocked_by_open = True
                    break
                adj_tail += 1
                if adj_tail >= int(ledger_sum.get("clean_tail_rounds") or 0):
                    break
        elif prior_round_dirty:
            stop_blocked_by_open = True
        if adj_tail < int(ledger_sum.get("clean_tail_rounds") or 0):
            ledger_sum["clean_tail_rounds"] = adj_tail
            stop_thresh = int((cfg.get("governance") or {}).get("stop_signal_clean_rounds", 2))
            if adj_tail < stop_thresh:
                ledger_sum["stop_signal"] = False
    genre_by_cid = {it["case_id"]: it["genre"] for it in drafts_items}
    wl_ing = ingest_verdicts(wl, chk_verdicts, governance=cfg["governance"])
    open_ing: dict[str, Any] = {
        "added_open_sightings": 0,
        "open_modes_tracked": [],
        "open_newly_ready_to_promote": [],
    }
    if opn_diff:
        all_open_findings = [
            f
            for f in (
                list(opn_diff.get("open_only_novel_findings") or [])
                + list(opn_diff.get("both_flagged_open_findings") or [])
            )
            if str(f.get("failure_mode_id") or "") != "excessive_draft_latency"
        ]
        open_ing = ingest_open_findings(
            wl,
            all_open_findings,
            run_id=run_id,
            genre_by_case=genre_by_cid,
            governance=cfg["governance"],
        )
    redpen_ing: dict[str, Any] = {
        "added_redpen_sightings": 0,
        "redpen_modes_tracked": [],
        "redpen_newly_ready_to_promote": [],
    }
    if opn_verdicts:
        redpen_ing = ingest_redpen_edits(
            wl,
            opn_verdicts,
            run_id=run_id,
            genre_by_case=genre_by_cid,
            governance=cfg["governance"],
        )

    req_families = {fam for _, fam, _ in chk_grouped}
    dual_degraded = (not dual_channel_complete) or (
        len(chk_grouped) >= 2
        and (
            any(c["rate"] < min_cov for c in chk_cov.values())
            or (len(req_families) >= 2 and ledger_sum.get("cross_family_cases", 0) == 0)
        )
    )

    roles_assigned: dict[str, Any] = {}
    redpen_cat_counts: dict[str, int] = {}
    redpen_del_ratios: list[float] = []
    redpen_churn_ratios: list[float] = []
    open_redpen_cases_set: set[str] = set()
    open_prose_flagged_set: set[str] = set()
    open_redpen_edits_total = 0
    suspect_total = 0
    suspect_proven_total = 0
    suspect_dismissed_total = 0
    suspect_by_lens_agg: dict[str, dict[str, int]] = {}
    for v in opn_verdicts:
        cid_s = str(v["case_id"])
        if v.get("recipient_role"):
            roles_assigned.setdefault(cid_s, v["recipient_role"])
        if v.get("verdict") != "PASS":
            open_prose_flagged_set.add(cid_s)
        suspect_total += int(v.get("suspect_total") or 0)
        suspect_proven_total += int(v.get("suspect_proven_rejectable") or 0)
        suspect_dismissed_total += int(v.get("suspect_dismissed_real_convention") or 0)
        for lk, lv in (v.get("suspect_by_lens") or {}).items():
            if isinstance(lv, dict):
                dst = suspect_by_lens_agg.setdefault(str(lk), {"total": 0, "proven": 0, "dismissed": 0})
                dst["total"] += int(lv.get("total") or 0)
                dst["proven"] += int(lv.get("proven") or 0)
                dst["dismissed"] += int(lv.get("dismissed") or 0)
        r_eds = v.get("redpen_edits") or []
        if isinstance(r_eds, list) and r_eds:
            open_redpen_cases_set.add(cid_s)
            open_redpen_edits_total += len(r_eds)
            for ed in r_eds:
                if isinstance(ed, dict):
                    ck = str(ed.get("reason_category") or "other_substantive_edit")
                    redpen_cat_counts[ck] = redpen_cat_counts.get(ck, 0) + 1
        if "substantive_delete_ratio" in v:
            redpen_del_ratios.append(float(v.get("substantive_delete_ratio") or 0.0))
        if "redpen_churn_ratio" in v:
            redpen_churn_ratios.append(float(v.get("redpen_churn_ratio") or 0.0))
    avg_redpen_del_ratio = round(sum(redpen_del_ratios) / len(redpen_del_ratios), 4) if redpen_del_ratios else None
    avg_redpen_churn_ratio = round(sum(redpen_churn_ratios) / len(redpen_churn_ratios), 4) if redpen_churn_ratios else None
    opn_case_denom = max(1, len(opn_cids)) if opn_cids else 0
    clean_signoff_cids = sorted(opn_cids - open_prose_flagged_set - open_redpen_cases_set) if opn_cids else []
    clean_signoff_rate = round(len(clean_signoff_cids) / opn_case_denom, 4) if opn_case_denom else None
    redpen_case_rate = round(len(open_redpen_cases_set) / opn_case_denom, 4) if opn_case_denom else None
    open_prose_pass_rate = (
        round(sum(1 for v in opn_verdicts if v.get("verdict") == "PASS") / max(1, len(opn_verdicts)), 4)
        if opn_verdicts
        else None
    )

    # Prevent premature stop_signal when executive Red-Pen surgery is still active or Paired Turing fool rate lags target!
    gov_cfg = cfg.get("governance") or {}
    max_stop_rp = float(gov_cfg.get("stop_signal_max_redpen_rate", 0.20))
    min_stop_turing = float(gov_cfg.get("stop_signal_min_turing_fool_rate", 0.35))
    stop_blocked_reasons: list[str] = []
    if stop_blocked_by_open:
        stop_blocked_reasons.append("OPEN_P01_FINDINGS")
    if not dual_channel_complete:
        stop_blocked_reasons.append("INCOMPLETE_DUAL_CHANNEL")
    if redpen_case_rate is not None and redpen_case_rate > max_stop_rp:
        stop_blocked_reasons.append(
            f"OPEN_REDPEN_SURGERY_ACTIVE: redpen_case_rate={redpen_case_rate:.1%} > {max_stop_rp:.1%} ({len(open_redpen_cases_set)}/{len(opn_cids)} cases still need red-pen surgery)"
        )
        ledger_sum["clean_tail_rounds"] = 0
        ledger_sum["stop_signal"] = False
    turing_ledger_p = state_dir / "anchors" / "turing_runs.jsonl"
    latest_tur = summarize_turing_runs(turing_ledger_p).get("latest")
    if isinstance(latest_tur, dict) and latest_tur.get("turing_fool_rate") is not None:
        lt_fool = float(latest_tur["turing_fool_rate"])
        if lt_fool < min_stop_turing:
            stop_blocked_reasons.append(
                f"TURING_FOOL_RATE_BELOW_TARGET: latest turing_fool_rate={lt_fool:.1%} < {min_stop_turing:.1%}"
            )
            ledger_sum["stop_signal"] = False

    strict_recipient_summary = (
        {
            "persona": persona_tag,
            "strictness": str(meta.get("open_strictness") or "standard"),
            "escalation_reason": str(meta.get("escalation_reason") or ""),
            "open_models": opn_ids,
            "open_flagged_cases": open_flagged_cases,
            "open_p01_findings": open_p01_findings,
            "open_prose_pass_rate": open_prose_pass_rate,
            "clean_signoff_cases": len(clean_signoff_cids),
            "clean_signoff_rate": clean_signoff_rate,
            "open_redpen_cases": len(open_redpen_cases_set),
            "redpen_case_rate": redpen_case_rate,
            "open_redpen_edits": open_redpen_edits_total,
            "suspect_hypotheses_total": suspect_total,
            "suspect_proven_rejectable": suspect_proven_total,
            "suspect_dismissed_real_convention": suspect_dismissed_total,
            "suspect_by_lens": suspect_by_lens_agg,
            "avg_substantive_delete_ratio": avg_redpen_del_ratio,
            "avg_redpen_churn_ratio": avg_redpen_churn_ratio,
            "redpen_category_counts": dict(sorted(redpen_cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
            "roles_assigned": roles_assigned,
        }
        if opn_verdicts
        else None
    )

    chars_list = [len(it["text"]) for it in drafts_items]
    frec_vals: list[float] = []
    frec_by_cid: dict[str, float] = {}
    len_ratios: list[float] = []
    len_by_cid: dict[str, float] = {}
    per_case_lengths: list[tuple[int, int]] = []
    trig_vals: list[bool] = []
    ref_counts: list[int] = []
    for it in drafts_items:
        pm = positive_meta.get(it["case_id"]) or {}
        if pm.get("must_preserve_facts"):
            fr = _fact_token_recall(it["text"], pm["must_preserve_facts"])
            if fr is not None:
                frec_vals.append(fr)
                frec_by_cid[it["case_id"]] = fr
        if pm.get("reference_chars") and int(pm["reference_chars"]) > 0:
            rc = int(pm["reference_chars"])
            lr = len(it["text"]) / rc
            len_ratios.append(lr)
            len_by_cid[it["case_id"]] = lr
            per_case_lengths.append((rc, len(it["text"])))
        if pm.get("skill_triggered") is not None:
            trig_vals.append(parse_bool_strict(pm["skill_triggered"]))
        if pm.get("ref_reads_count") is not None:
            ref_counts.append(int(pm["ref_reads_count"]))

    avg_frec = round(sum(frec_vals) / len(frec_vals), 4) if frec_vals else None
    avg_lrat = round(sum(len_ratios) / len(len_ratios), 4) if len_ratios else None
    trig_rate = round(sum(1 for x in trig_vals if x) / len(trig_vals), 4) if trig_vals else None
    avg_refs = round(sum(ref_counts) / len(ref_counts), 2) if ref_counts else None
    dr_vals = [v["decision_readiness_1_5"] for v in opn_verdicts if isinstance(v.get("decision_readiness_1_5"), int)]
    avg_dr = round(sum(dr_vals) / len(dr_vals), 2) if dr_vals else None
    min_dr = min(dr_vals) if dr_vals else None
    lguard = evaluate_length_guard(avg_lrat, domain_str, per_case_lengths=per_case_lengths)

    positive_utility = {
        "avg_chars": round(sum(chars_list) / max(1, len(chars_list)), 1),
        "avg_fact_token_recall": avg_frec,
        "avg_length_ratio_vs_gold": avg_lrat,
        "length_status": lguard["status"],
        "avg_decision_readiness_1_5": avg_dr,
        "min_decision_readiness_1_5": min_dr,
        "skill_triggered_rate": trig_rate,
        "avg_ref_reads": avg_refs,
    }
    gaming_flags: list[str] = []
    if trig_rate is not None and trig_rate < 1.0:
        gaming_flags.append(f"SKILL_NOT_TRIGGERED: skill_triggered_rate={trig_rate} (<1.0)")
    if avg_refs is not None and avg_refs == 0.0:
        gaming_flags.append("SKIPPED_REFERENCES: avg_ref_reads=0.0")
    if avg_frec is not None and avg_frec < 0.85:
        gaming_flags.append(f"LOW_FACT_RETENTION: avg_fact_token_recall={avg_frec} (<0.85)")
    if lguard.get("flag"):
        gaming_flags.append(lguard["flag"])
    if avg_dr is not None and ledger_sum.get("total_p01_findings", 0) == 0 and open_p01_findings == 0 and avg_dr < 3.5:
        gaming_flags.append(f"HOLLOW_ZERO_DEFECT: 0 prose P0/P1 penalties but readiness is only {avg_dr}/5.0 (<3.5)")

    prev_compare: dict[str, Any] | None = None
    cur_combined_p01 = ledger_sum.get("total_p01_findings", 0) + open_p01_findings
    if runs_root.is_dir():
        cur_sum_res = (run_dir / "draft_audit_summary.json").resolve()
        prior_sums = sorted(
            (p for p in runs_root.glob("*/draft_audit_summary.json") if p.resolve() != cur_sum_res and not is_calibration_run_dir(p.parent)),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for cand_sum in prior_sums:
            try:
                prev_obj = json.loads(cand_sum.read_text(encoding="utf-8"))
                prev_id = str(prev_obj.get("run_id") or cand_sum.parent.name)
                p_util = prev_obj.get("positive_utility") or {}
                p_led = prev_obj.get("ledger_summary") or {}
                p_sr = prev_obj.get("strict_recipient_summary") or {}
                prev_chk_p01 = p_led.get("total_p01_findings", 0)
                prev_open_p01 = p_sr.get("open_p01_findings") or prev_obj.get("open_p01_findings") or 0
                prev_combined_p01 = int(prev_chk_p01 or 0) + int(prev_open_p01 or 0)
                p_dr = p_util.get("avg_decision_readiness_1_5")
                p_fr = p_util.get("avg_fact_token_recall")
                p_ch = p_util.get("avg_chars")
                prev_compare = {
                    "prev_run_id": prev_id,
                    "prev_p01": prev_combined_p01,
                    "cur_p01": cur_combined_p01,
                    "prev_open_p01": prev_open_p01,
                    "cur_open_p01": open_p01_findings,
                }
                defects_down = cur_combined_p01 < prev_combined_p01
                if defects_down and avg_dr is not None and p_dr is not None and avg_dr <= p_dr - 0.5:
                    gaming_flags.append(
                        f"CROSS_ROUND_READINESS_DROP: penalties fell ({prev_combined_p01}->{cur_combined_p01}) while readiness dropped ({p_dr}->{avg_dr})"
                    )
                if defects_down and avg_frec is not None and p_fr is not None and avg_frec <= p_fr - 0.05:
                    gaming_flags.append(
                        f"CROSS_ROUND_FACT_DROP: penalties fell ({prev_combined_p01}->{cur_combined_p01}) while fact recall dropped ({p_fr}->{avg_frec})"
                    )
                if (
                    defects_down
                    and p_ch
                    and positive_utility["avg_chars"] <= float(p_ch) * 0.75
                    and (avg_dr is None or p_dr is None or avg_dr <= p_dr)
                ):
                    gaming_flags.append(
                        f"CROSS_ROUND_LENGTH_SHRINK: penalties fell ({prev_combined_p01}->{cur_combined_p01}) while length shrank ({p_ch}->{positive_utility['avg_chars']} chars)"
                    )
                break
            except Exception:
                continue

    gaming_alarm = {"suspected_gaming": bool(gaming_flags), "flags": gaming_flags, "prev_compare": prev_compare}
    if ux_latency and gaming_alarm["suspected_gaming"]:
        ux_latency["passed_ux_gate"] = False
        ux_latency["gate_note"] = "Latency score invalidated because quality/fact-retention Goodhart guard fired"

    open_pass_rate = open_prose_pass_rate
    ux_lat_passed = (ux_latency.get("passed_ux_gate") if isinstance(ux_latency, dict) else None)
    ux_lat_severe = int((ux_latency or {}).get("severe_count") or 0)
    floor_gate = {
        "role": "floor_gate_only",
        "evidence_level": evidence_level,
        "dual_channel_complete": dual_channel_complete,
        "coverage_ok": audit_coverage_ok,
        "min_coverage_required": min_cov,
        "checklist_p0_rate": ledger_sum.get("p0_rate"),
        "open_pass_rate": open_pass_rate,
        "open_prose_pass_rate": open_prose_pass_rate,
        "clean_signoff_rate": clean_signoff_rate,
        "redpen_case_rate": redpen_case_rate,
        "ux_latency_passed": ux_lat_passed,
        "checklist_floor_passed": audit_coverage_ok and (ledger_sum.get("p0_cases", 0) == 0),
        "passed_prose_floor": dual_channel_complete and (ledger_sum.get("p0_cases", 0) == 0) and (open_flagged_cases == 0),
        "passed_floor": dual_channel_complete
        and (ledger_sum.get("p0_cases", 0) == 0)
        and (open_flagged_cases == 0)
        and (ux_lat_severe == 0),
        "note": "Single-draft rejection pass rate is a floor gate only. Track clean_signoff_rate (0 rejection AND 0 red-pen surgery), Paired Turing fool rate, healthy length ratio, and fact retention for real improvement.",
    }

    summary = {
        "run_type": "audit",
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "host_harness_import": True,
        "evidence_level": evidence_level,
        "dual_channel_complete": dual_channel_complete,
        "audit_coverage_ok": audit_coverage_ok,
        "domain": domain_str,
        "draft_count": len(drafts_items),
        "progress_validity": progress_validity,
        "uncalibrated_reviewer_warnings": uncalibrated_warnings,
        "floor_gate": floor_gate,
        "length_guard": lguard,
        "verdicts_file": str(chk_path),
        "checklist_models": chk_ids,
        "checklist_verdicts": len(chk_verdicts),
        "open_models": opn_ids,
        "open_verdicts": len(opn_verdicts),
        "open_persona": persona_tag if opn_verdicts else None,
        "open_persona_sha256": meta_psha or None,
        "strict_recipient_summary": strict_recipient_summary,
        "open_p01_findings": open_p01_findings,
        "stop_signal_blocked_by_open": stop_blocked_by_open,
        "stop_signal_blocked_reasons": stop_blocked_reasons,
        "positive_utility": positive_utility,
        "gaming_alarm": gaming_alarm,
        "model_coverage": chk_cov,
        "open_model_coverage": opn_cov,
        "dual_review_degraded": dual_degraded,
        "ux_latency": ux_latency,
        "parse_failures": chk_fails + opn_fails,
        "ledger_summary": ledger_sum,
        "open_diff": opn_diff,
        "watchlist_ingest": wl_ing,
        "open_watchlist_ingest": open_ing,
        "redpen_watchlist_ingest": redpen_ing,
    }
    if eff_sandbox is not None:
        from sandbox import record_sandbox_evaluation

        eval_arm = str(meta.get("arm") or "arm_b")
        # Per-case guard check over EVERY exported AND evaluated case across BOTH checklist & open channels (closes R6-P1-08 & empty-hash bypass)!
        exported_cids = sorted(meta.get("expected_case_ids") or [str(it["case_id"]) for it in drafts_items])
        exported_hashes = sorted({str(source_hashes[c]) for c in exported_cids if source_hashes.get(c)})
        guard_cids = set(exported_cids) | set(chk_cids) | set(opn_cids)
        empty_hash = canonical_text_hash("")
        all_have_src_hash = bool(guard_cids) and all(
            bool(source_hashes.get(c)) and str(source_hashes.get(c)) != empty_hash for c in guard_cids
        )
        all_have_len = bool(guard_cids) and all(c in len_by_cid for c in guard_cids)
        all_have_facts = all(
            c in frec_by_cid for c in guard_cids if (positive_meta.get(c) or {}).get("must_preserve_facts")
        )
        has_dataset_guards = all_have_src_hash and all_have_len and all_have_facts
        sb_passed = bool(
            dual_channel_complete
            and floor_gate["passed_floor"]
            and has_dataset_guards
            and not gaming_alarm["suspected_gaming"]
            and not uncalibrated_warnings
            and not (chk_fails or opn_fails)
        )
        # Separate exported population (locked on failure) vs jointly evaluated dual-channel population (required to supersede prior failures)!
        joint_eval_cids = sorted(joint_cids)
        joint_eval_hashes = sorted({str(source_hashes[c]) for c in joint_eval_cids if source_hashes.get(c)})
        record_sandbox_evaluation(
            eff_sandbox,
            kind="audit",
            run_id=run_id,
            passed=sb_passed,
            expected_target=target_repo,
            bound_tree_sha256=str(meta.get("bound_arm_b_tree_sha256") or ""),
            bound_sandbox_dir=str(meta.get("bound_sandbox_dir") or ""),
            packet_id=str(meta.get("packet_id") or ""),
            packet_created_at_ns=int(meta.get("created_at_ns") or 0),
            case_ids=exported_cids,
            source_hashes=exported_hashes,
            evaluated_case_ids=joint_eval_cids,
            evaluated_source_hashes=joint_eval_hashes,
            details={
                "arm": eval_arm,
                "dual_channel_complete": dual_channel_complete,
                "has_dataset_guards": has_dataset_guards,
                "uncalibrated_warnings": len(uncalibrated_warnings),
                "gaming_alarm": gaming_alarm["suspected_gaming"],
                "parse_failures": len(chk_fails) + len(opn_fails),
            },
        )
    # Persist all audit artifacts ONLY AFTER sandbox validation/recording succeeds so rejected imports leave ZERO files!
    run_dir.mkdir(parents=True, exist_ok=True)
    chk_path.write_text(
        "\n".join(json.dumps(v, ensure_ascii=False) for v in chk_verdicts) + ("\n" if chk_verdicts else ""),
        encoding="utf-8",
    )
    if opn_verdicts:
        opn_path.write_text(
            "\n".join(json.dumps(v, ensure_ascii=False) for v in opn_verdicts) + "\n",
            encoding="utf-8",
        )
    save_watchlist(wl_path, wl)
    write_json(run_dir / "draft_audit_summary.json", summary)
    append_jsonl(
        round_hist_p,
        {
            "run_id": run_id,
            "recorded_at": utc_now_iso(),
            "open_p01_findings": open_p01_findings,
            "open_redpen_cases": len(open_redpen_cases_set),
            "redpen_case_rate": redpen_case_rate,
            "clean_signoff_rate": clean_signoff_rate,
            "dual_channel_complete": dual_channel_complete,
            "checklist_p0_cases": int(ledger_sum.get("p0_cases") or 0),
        },
    )
    # Persist append-only freshness history so reusing --run-id across batches A -> B -> A cannot erase A's hashes!
    if evaluated_cids:
        append_jsonl(
            seen_ledger_p,
            {
                "run_id": run_id,
                "recorded_at": utc_now_iso(),
                "source_hashes": [source_hashes[c] for c in evaluated_cids if source_hashes.get(c)],
                "case_ids": evaluated_cids,
            },
        )
    mark_packet_imported(state_dir, packet_dir, packet_type="audit", run_id=run_id, complete=dual_channel_complete)
    return summary

