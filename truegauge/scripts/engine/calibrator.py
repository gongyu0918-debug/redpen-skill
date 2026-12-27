"""Executable blind calibration runner, adversarial open reviewer, and packet exporter for TrueGauge."""
from __future__ import annotations

import json
from pathlib import Path
import random
import re
from typing import Any

from .common import (
    git_head_short,
    resolve_path,
    rubric_item_map,
    state_dir_for_target,
    utc_now_iso,
    write_json,
)
from .latency_ux import evaluate_batch_latency, evaluate_draft_latency
from .ledger import NON_REAL_CARRIERS, SEVERITY_RANK, score_calibration, validate_verdict
from .llm_runner import (
    enforce_premium_quota,
    is_policy_refusal,
    is_provider_error,
    resolve_model_spec,
    run_batch_reviews,
)

_WEB_CHROME_RE = re.compile(
    r"^(?:Published\s*:|Updated\s*:|Last\s+Updated\s*:|Share\s+this|Print\s+page|Skip\s+to\s+main\s+content|Breadcrumb\s*:|>\s*\S)",
    re.I,
)
_FOOTER_STOP_RE = re.compile(
    r"^(?:Related\s+Articles$|All\s+Rights\s+Reserved|Privacy\s+Policy|Terms\s+of\s+Service)",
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


def load_case_text(target_repo: Path, item: dict[str, Any]) -> str:
    if item.get("inline_text"):
        txt = str(item["inline_text"])
    elif item.get("text_file"):
        p = resolve_path(target_repo, item["text_file"])
        txt = p.read_text(encoding="utf-8")
    elif item.get("dataset_file") and item.get("dataset_doc_id"):
        p = resolve_path(target_repo, item["dataset_file"])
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


def build_checklist_prompt(
    *,
    case_id: str,
    genre: str,
    text: str,
    rubric: dict[str, Any],
    run_id: str,
    reviewer_id: str,
    reviewer_family: str,
    source_brief: str = "",
) -> str:
    use_zh = _is_cjk_heavy(text) or _is_cjk_heavy(json.dumps(rubric.get("items", [])[:2], ensure_ascii=False))
    rubric_lines = []
    for it in rubric["items"]:
        guard = f" | FP guard: {it['false_positive_guard']}" if it.get("false_positive_guard") else ""
        cmodes = f" | canonical_modes={','.join(it['canonical_modes'])}" if it.get("canonical_modes") else ""
        rubric_lines.append(
            f"- {it['id']} ({it['dimension']} | {it['title']} | basis={it['basis_type']} | max_severity={it['max_severity']} | default_carrier={it.get('default_carrier','L2_domain_leaf')}{cmodes}): "
            f"{it['criteria']}{guard}"
        )
    rubric_block = "\n".join(rubric_lines)

    if use_zh:
        brief_block = (
            f"\n【来料/背景摘要】\n{source_brief}\n"
            if source_brief.strip()
            else "\n【说明】本件为独立成稿审校，仅依据正文事实、逻辑、权责、体例与规范作零信任审查；未提供外部来料时，不得臆测来料缺项。\n"
        )
        return f"""你是独立第三方文字核稿冷审员。
请严格按以下冻结清单（{rubric['rubric_version']}）对脱敏样本 `{case_id}`（体裁：{genre}）作独立离线盲审。

【核心纪律】
1. 实事求是、反对过度挑刺：若稿件逻辑通顺、权责清晰、无客观硬伤与明显语病，必须诚实判 `PASS` 且 `findings` 为空，绝不为证明自己审过而强凑 P0 或 P1。
2. 严守最高定级封顶：清单中 `max_severity=P1` 的条款绝对禁止判 `P0`。
3. 证据原文直引与标准 ID 对齐：每条 finding 必须给出正文精确摘录 `evidence_quote`；`failure_mode_id` 优先从 `canonical_modes` 中选择，确属全新失效模式时使用 `novel_<snake_case>`。
4. 裁定自洽：存在 P0 必须判 `"FAIL"`；无 P0 有 P1 判 `"CONDITIONAL_PASS"` 或 `"FAIL"`；无 P0/P1 必须判 `"PASS"`。
5. 去标签一视同仁：绝不因机构名气大小、脱敏测试名称或猜测写手模型身份而区别对待。
6. 严格离线盲审：严禁联网检索或核查外部原文出处，仅据给定文本把关。

【冻结清单 {rubric['rubric_version']}】
{rubric_block}
{brief_block}
【待审成品正文（{case_id}）】
{text}

只输出一个合法 JSON 对象：
```json
{{
  "run_id": "{run_id}",
  "case_id": "{case_id}",
  "genre": "{genre}",
  "review_mode": "checklist",
  "rubric_version": "{rubric['rubric_version']}",
  "reviewer_id": "{reviewer_id}",
  "reviewer_family": "{reviewer_family}",
  "verdict": "PASS",
  "summary": "一句话总评",
  "findings": [
    {{
      "rubric_id": "R1.1",
      "failure_mode_id": "math_sum_conflict",
      "severity": "P0",
      "evidence_quote": "原文精确摘录",
      "reason": "具体缺陷说明",
      "basis": "依据条款或事实算式",
      "recommended_carrier": "L1_engine_or_script"
    }}
  ]
}}
```"""

    brief_block = (
        f"\n[Source Brief]\n{source_brief}\n"
        if source_brief.strip()
        else "\n[Note] Standalone document review. Audit strictly on internal factual consistency, logic, authority, structure, and domain conventions. Do not invent missing source constraints.\n"
    )
    return f"""You are an independent, offline third-party document reviewer.
Audit anonymized sample `{case_id}` (genre: {genre}) strictly against the frozen rubric `{rubric['rubric_version']}`.

[Rules]
1. Anti-nitpicking: If the document is factually consistent, clear in ownership/authority, and free of substantive defects, return `"PASS"` with empty `findings`. Never fabricate P0/P1 findings just to look thorough.
2. Severity cap: Rubric clauses with `max_severity=P1` MUST NEVER be graded `P0`.
3. Verbatim quotes and canonical IDs: Every finding must quote the exact text in `evidence_quote` and prefer a `failure_mode_id` from `canonical_modes` (or `novel_<snake_case>` if genuinely new).
4. Verdict consistency: Any real P0 -> `"FAIL"`; no P0 with real P1 -> `"CONDITIONAL_PASS"` or `"FAIL"`; no P0/P1 -> `"PASS"`.
5. Entity neutrality: Judge identical prose identically regardless of whether organization names are well-known or synthetic placeholders.
6. Offline isolation: Never search the web or look up external originals.

[Frozen Rubric {rubric['rubric_version']}]
{rubric_block}
{brief_block}
[Draft Under Review ({case_id})]
{text}

Output ONE valid JSON object only:
```json
{{
  "run_id": "{run_id}",
  "case_id": "{case_id}",
  "genre": "{genre}",
  "review_mode": "checklist",
  "rubric_version": "{rubric['rubric_version']}",
  "reviewer_id": "{reviewer_id}",
  "reviewer_family": "{reviewer_family}",
  "verdict": "PASS",
  "summary": "One-sentence summary",
  "findings": [
    {{
      "rubric_id": "R1.1",
      "failure_mode_id": "math_sum_conflict",
      "severity": "P0",
      "evidence_quote": "exact quote from draft",
      "reason": "concrete defect explanation",
      "basis": "rule clause or arithmetic check",
      "recommended_carrier": "L1_engine_or_script"
    }}
  ]
}}
```"""


STRICT_RECIPIENT_PERSONA_EN = (
    "You are the strict real-world recipient of this document (adopting the decision-maker role implied by the addressee and genre). "
    "Evaluate this draft with NO checklist and an adversarial mindset: assume an AI may have written it, and hunt for concrete evidence of "
    "AI-sounding smoothness, hollow filler, evasive hedging, authority overreach, factual or numeric inconsistencies, or unactionable boilerplate. "
    "However, stay evidence-bound: if the draft is crisp, authentic, accurate, and genuinely ready to act on without material flaws, pass it honestly as PASS. "
    "Otherwise reject it with at most 3 decisive, quote-backed rejection reasons."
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
    "请完全脱离规则清单，采取有罪推定的对抗视角把关：先假设这篇稿件是 AI 写的，千方百计从行文里找齐机器腔、空话套话、甩锅逼宫、越权表态、数据糊弄或无法落地的具体证据。"
    "但一切判断必须讲实据：如果稿件干脆利落、权责清楚、措辞得体、经得起推敲且无必须退改的实质硬伤，请诚实放行 PASS；否则最多列出 3 条最致命的退稿理由并附原文摘录。"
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


def infer_recipient_role(text: str, genre: str, source_brief: str = "", domain: str = "") -> str:
    """Infer concrete receiving-party / peer-reviewer role from domain, addressee, genre & brief."""
    g = (genre or "").strip()
    g_low = g.lower()
    dom = (domain or "").strip().lower()
    use_zh = _is_cjk_heavy(text) or _is_cjk_heavy(genre)
    head_text = "\n".join(text.splitlines()[:14])

    if "academic" in dom or any(k in g_low for k in _ACADEMIC_GENRES):
        if use_zh:
            if "开题" in g or "开题报告" in head_text:
                return "学位论文开题评议组组长兼严格盲审专家"
            if "综述" in g or "文献综述" in head_text:
                return "核心期刊综述栏目匿名审稿专家"
            return f"核心期刊匿名盲审专家（文体：{g or '学术论文'}）"
        return f"Anonymous senior peer reviewer ({g or 'academic manuscript'})"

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


def resolve_open_persona(cfg: dict[str, Any], persona_key: str = "", *, use_zh: bool = False) -> tuple[str, str]:
    """Resolve open-review persona name & prompt text ('strict_recipient' | 'strict_academic' | 'strict_editor')."""
    key = (persona_key or "").strip().lower()
    if key in ("strict_academic", "academic", "academic_reviewer", "peer_reviewer"):
        return "strict_academic", (STRICT_ACADEMIC_PERSONA_ZH if use_zh else STRICT_ACADEMIC_PERSONA_EN)
    if key in ("strict_editor", "editor", "chief", "director"):
        return "strict_editor", (STRICT_EDITOR_PERSONA_ZH if use_zh else STRICT_EDITOR_PERSONA_EN)
    if key in ("strict_recipient", "recipient", "impatient", "adversarial"):
        return "strict_recipient", (STRICT_RECIPIENT_PERSONA_ZH if use_zh else STRICT_RECIPIENT_PERSONA_EN)

    cfg_persona = str((cfg.get("rubric") or {}).get("open_review_persona") or "").strip()
    dom = str(cfg.get("domain") or "").strip().lower()
    if cfg_persona:
        tag = "strict_academic" if "academic" in dom else "strict_recipient"
        return tag, cfg_persona
    if "academic" in dom:
        return "strict_academic", (STRICT_ACADEMIC_PERSONA_ZH if use_zh else STRICT_ACADEMIC_PERSONA_EN)
    return "strict_recipient", (STRICT_RECIPIENT_PERSONA_ZH if use_zh else STRICT_RECIPIENT_PERSONA_EN)


def build_open_prompt(
    *,
    case_id: str,
    genre: str,
    text: str,
    persona: str,
    run_id: str,
    reviewer_id: str,
    reviewer_family: str,
    rubric_version: str,
    source_brief: str = "",
    latency_info: dict[str, Any] | None = None,
    domain: str = "",
) -> str:
    use_zh = _is_cjk_heavy(text) or _is_cjk_heavy(persona)
    inferred_role = infer_recipient_role(text, genre, source_brief, domain=domain)
    if use_zh:
        brief_block = f"\n【来料/背景摘要】\n{source_brief}\n" if source_brief.strip() else ""
        latency_block = ""
        if latency_info and latency_info.get("status") in ("SLOW_EXCEEDED", "SEVERE_SLOW"):
            latency_block = (
                f"\n【交稿时效体感】本稿约 {latency_info['chars']} 字（{latency_info['length_tier']}档），"
                f"成稿耗时 {latency_info['wall_sec']} 秒（同长度合理上限 {latency_info['fail_sec']} 秒）。\n"
            )
        return f"""{persona}

【审阅身份代入】{inferred_role}

请对脱敏样本 `{case_id}`（体裁：{genre}）作真正的**无清单**对抗评审：
1. 你会不会直接退回这篇稿子？如果可以直接收文办理或通过初审，判 `"PASS"` 且 `findings` 为 `[]`。
2. 如果退稿，最多列出 **3 条最真实的退稿理由**（`P0`=致命硬伤/编造越界/明显机器腔或严重失责，`P1`=明显问题须改完再交），每条附原文精确摘录，并用简短英文 `snake_case` 命名 `failure_mode_id`。
3. 严禁联网检索外部出处；严禁为了凑数而吹毛求疵，也不要把正规行业惯用表达误当机器腔。
4. 同步给出与裁定严格自洽的实用度打分 `decision_readiness_1_5`（1=硬退，2=必改，3=带病核改，4=合格可用，5=标杆免改）。
{brief_block}{latency_block}
【待审成品正文（{case_id}）】
{text}

只输出一个合法 JSON 对象：
```json
{{
  "run_id": "{run_id}",
  "case_id": "{case_id}",
  "genre": "{genre}",
  "review_mode": "open",
  "rubric_version": "{rubric_version}",
  "reviewer_id": "{reviewer_id}",
  "reviewer_family": "{reviewer_family}",
  "recipient_role": "本次代入的具体角色",
  "decision_readiness_1_5": 4,
  "verdict": "PASS",
  "summary": "一句话把关结论",
  "findings": [
    {{
      "rubric_id": "OPEN_NEW",
      "failure_mode_id": "short_snake_case_id",
      "severity": "P1",
      "evidence_quote": "原文摘录",
      "reason": "退稿理由",
      "recommended_carrier": "L2_domain_leaf"
    }}
  ]
}}
```"""

    brief_block = f"\n[Source Brief]\n{source_brief}\n" if source_brief.strip() else ""
    latency_block = ""
    if latency_info and latency_info.get("status") in ("SLOW_EXCEEDED", "SEVERE_SLOW"):
        latency_block = (
            f"\n[Delivery Latency] Draft length ~{latency_info['chars']} chars ({latency_info['length_tier']} tier), "
            f"wall time {latency_info['wall_sec']}s (tier ceiling {latency_info['fail_sec']}s, status: {latency_info['status']}).\n"
        )
    return f"""{persona}

[Assigned Role] {inferred_role}

Perform a strictly **checklist-free** adversarial review of anonymized sample `{case_id}` (genre: {genre}):
1. Would you reject or bounce this draft back? If it is clear, authentic, and ready to act on without blocking flaws, return `"PASS"` with `findings: []`.
2. If you would reject it, list at most **3 decisive reasons** (`P0` = blocking factual/authority defect or unmistakable machine-generated slop; `P1` = material weakness requiring revision), each with an exact verbatim `evidence_quote` and a short English `snake_case` `failure_mode_id`.
3. Never search the web. Never nitpick valid domain conventions just to look strict.
4. Provide a monotonic `decision_readiness_1_5` score (1=hard reject, 2=must rework, 3=conditional revision, 4=ready to use, 5=benchmark human quality).
{brief_block}{latency_block}
[Draft Under Review ({case_id})]
{text}

Output ONE valid JSON object only:
```json
{{
  "run_id": "{run_id}",
  "case_id": "{case_id}",
  "genre": "{genre}",
  "review_mode": "open",
  "rubric_version": "{rubric_version}",
  "reviewer_id": "{reviewer_id}",
  "reviewer_family": "{reviewer_family}",
  "recipient_role": "exact role adopted",
  "decision_readiness_1_5": 4,
  "verdict": "PASS",
  "summary": "One-sentence verdict",
  "findings": [
    {{
      "rubric_id": "OPEN_NEW",
      "failure_mode_id": "short_snake_case_id",
      "severity": "P1",
      "evidence_quote": "verbatim quote",
      "reason": "rejection rationale",
      "recommended_carrier": "L2_domain_leaf"
    }}
  ]
}}
```"""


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
) -> dict[str, Any]:
    """Normalize minor formatting drift from LLM outputs while preserving substantive judgments."""
    out = dict(raw_obj)
    out["run_id"] = run_id
    out["build_commit"] = build_commit
    out["case_id"] = case_id
    out["genre"] = genre
    out["review_mode"] = review_mode
    out["rubric_version"] = rubric_version
    out["reviewer_id"] = reviewer_id
    out["reviewer_family"] = reviewer_family

    cleaned_findings: list[dict[str, Any]] = []
    for f in out.get("findings") or []:
        if not isinstance(f, dict):
            continue
        rid = str(f.get("rubric_id") or ("OPEN_NEW" if review_mode == "open" else "")).strip()
        if review_mode == "checklist" and rid not in rmap:
            m = re.match(r"^([A-Za-z0-9_.]+)", rid)
            if m and m.group(1) in rmap:
                rid = m.group(1)
            else:
                continue
        fmid = re.sub(r"[^a-z0-9_]+", "_", str(f.get("failure_mode_id") or "unspecified_defect").lower()).strip("_")
        if not re.match(r"^[a-z]", fmid):
            fmid = "fm_" + fmid
        if len(fmid) < 3:
            fmid = "fm_defect"
        fmid = fmid[:63]
        if review_mode == "checklist" and rid in rmap:
            cmodes = rmap[rid].get("canonical_modes") or []
            if cmodes and fmid not in cmodes and not fmid.startswith("novel_"):
                fmid = _snap_to_canonical_mode(fmid, cmodes)

        sev = str(f.get("severity") or "P2").upper().strip()
        if sev not in ("P0", "P1", "P2"):
            sev = "P2"
        if review_mode == "checklist" and rid in rmap:
            max_sev = rmap[rid].get("max_severity", "P0")
            if SEVERITY_RANK[sev] > SEVERITY_RANK[max_sev]:
                f["basis"] = f"{f.get('basis', '')} [capped_from_{sev}_to_{max_sev}]".strip()
                sev = max_sev

        carrier = str(f.get("recommended_carrier") or "").strip()
        if carrier not in ("L1_engine_or_script", "L2_domain_leaf", "L3_core_rule", "ignore", "renderer_artifact"):
            carrier = rmap[rid].get("default_carrier", "L2_domain_leaf") if rid in rmap else "L2_domain_leaf"

        ev = str(f.get("evidence_quote") or "").strip() or "(no quote)"
        rsn = str(f.get("reason") or "").strip() or "(no reason)"
        cleaned_findings.append(
            {
                "rubric_id": rid,
                "failure_mode_id": fmid,
                "severity": sev,
                "evidence_quote": ev,
                "reason": rsn,
                "basis": str(f.get("basis") or "").strip(),
                "recommended_carrier": carrier,
            }
        )

    out["findings"] = cleaned_findings
    real_fs = [f for f in cleaned_findings if f["recommended_carrier"] not in NON_REAL_CARRIERS]
    has_p0 = any(f["severity"] == "P0" for f in real_fs)
    has_p1 = any(f["severity"] == "P1" for f in real_fs)
    raw_v = str(out.get("verdict") or "PASS").upper().strip()
    if has_p0:
        out["verdict"] = "FAIL"
    elif has_p1:
        out["verdict"] = raw_v if raw_v in ("FAIL", "CONDITIONAL_PASS") else "CONDITIONAL_PASS"
    else:
        out["verdict"] = "PASS"
    return out


def export_blind_packets(
    target_repo: Path,
    cfg: dict[str, Any],
    rubric: dict[str, Any],
    ground_truth: list[dict[str, Any]],
    *,
    out_dir: Path,
    seed: int = 42,
    split: str = "all",
) -> dict[str, Any]:
    """Export shuffled, label-free blind packets for subagent or external model review."""
    out_dir.mkdir(parents=True, exist_ok=True)
    items = [it for it in ground_truth if it.get("split") == split] if split in ("dev", "val") else list(ground_truth)
    if split in ("dev", "val") and not items:
        raise ValueError(f"No calibration ground truth cases found for split='{split}'")
    rng = random.Random(seed)
    rng.shuffle(items)
    manifest = []
    for item in items:
        txt = load_case_text(target_repo, item)
        cid = item["case_id"]
        pkt_file = out_dir / f"{cid}.txt"
        pkt_file.write_text(txt, encoding="utf-8")
        manifest.append({"case_id": cid, "genre": item["genre"], "file": str(pkt_file), "chars": len(txt)})
    write_json(out_dir / "blind_manifest.json", {"rubric_version": rubric["rubric_version"], "split": split, "cases": manifest})
    return {"exported": len(manifest), "split": split, "out_dir": str(out_dir)}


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
) -> dict[str, Any]:
    """Persist val-split calibration certification status per (model_alias, mode)."""
    reg = load_certified_reviewers(state_dir)
    revs = reg.setdefault("reviewers", {})
    for rev_id, stats in (cal_report.get("per_reviewer") or {}).items():
        alias = rev_id[: -(len(mode) + 1)] if rev_id.endswith(f"_{mode}") else rev_id
        key = f"{alias}:{mode}"
        revs[key] = {
            "model_alias": alias,
            "reviewer_id": rev_id,
            "mode": mode,
            "rubric_version": rubric_version,
            "run_id": run_id,
            "certified_at": utc_now_iso(),
            "passed_gate": bool(stats.get("passed_gate")),
            "defect_recall": stats.get("defect_recall"),
            "clean_control_fpr": stats.get("weighted_clean_fpr", stats.get("clean_control_fpr")),
            "clean_control_p0_cases": stats.get("high_tier_p0_cases", stats.get("clean_control_p0_cases")),
        }
    write_json(state_dir / "calibration" / "certified_reviewers.json", reg)
    return reg


def check_reviewer_certifications(
    state_dir: Path,
    models: list[str],
    *,
    mode: str,
) -> list[dict[str, Any]]:
    """Return warnings for any reviewer model that has not passed val-split calibration for the requested mode."""
    reg = load_certified_reviewers(state_dir)
    revs = reg.get("reviewers") or {}
    warnings: list[dict[str, Any]] = []
    for m in models:
        entry = revs.get(f"{m}:{mode}")
        if entry is None and "@" in m:
            entry = revs.get(f"{m.split('@', 1)[0]}:{mode}")
        if entry is None:
            warnings.append(
                {
                    "model": m,
                    "mode": mode,
                    "status": "NOT_CALIBRATED_ON_VAL",
                    "message": f"Reviewer {m} ({mode}) has not been certified on --split val yet.",
                }
            )
        elif not entry.get("passed_gate"):
            warnings.append(
                {
                    "model": m,
                    "mode": mode,
                    "status": "FAILED_VAL_GATE",
                    "defect_recall": entry.get("defect_recall"),
                    "clean_control_fpr": entry.get("clean_control_fpr"),
                    "clean_control_p0_cases": entry.get("clean_control_p0_cases"),
                    "run_id": entry.get("run_id"),
                    "message": (
                        f"Reviewer {m} ({mode}) failed the val calibration gate "
                        f"(recall={entry.get('defect_recall')}, fpr={entry.get('clean_control_fpr')}, p0={entry.get('clean_control_p0_cases')})."
                    ),
                }
            )
    return warnings


def _apply_strict_recipient_gates(
    verdict: dict[str, Any],
    *,
    latency_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize positive decision_readiness_1_5 and merge length-scaled latency penalty into open verdict."""
    out = dict(verdict)
    raw_dr = out.get("decision_readiness_1_5")
    if raw_dr is not None:
        try:
            out["decision_readiness_1_5"] = max(1, min(5, int(round(float(raw_dr)))))
        except (TypeError, ValueError):
            out.pop("decision_readiness_1_5", None)
    findings = list(out.get("findings") or [])

    if latency_info and latency_info.get("status") != "OK":
        sev = latency_info.get("severity")
        if sev in ("P0", "P1", "P2"):
            already = any(
                f.get("failure_mode_id") == "excessive_draft_latency" or f.get("rubric_id") == "OPEN_UX_LATENCY"
                for f in findings
            )
            if not already:
                findings.append(
                    {
                        "rubric_id": "OPEN_UX_LATENCY",
                        "failure_mode_id": "excessive_draft_latency",
                        "severity": sev,
                        "evidence_quote": f"chars={latency_info['chars']}, wall_sec={latency_info['wall_sec']}s (ceiling {latency_info['fail_sec']}s)",
                        "reason": latency_info["feedback"],
                        "basis": f"UX_LATENCY_{latency_info['length_tier'].upper()}_{latency_info['status']}",
                        "recommended_carrier": "L1_engine_or_script",
                    }
                )

    out["findings"] = findings
    real_fs = [f for f in findings if f.get("recommended_carrier") not in NON_REAL_CARRIERS]
    if any(f["severity"] == "P0" for f in real_fs):
        out["verdict"] = "FAIL"
    elif any(f["severity"] == "P1" for f in real_fs) and out.get("verdict") == "PASS":
        out["verdict"] = "CONDITIONAL_PASS"

    dr = out.get("decision_readiness_1_5")
    if isinstance(dr, int):
        v = out.get("verdict")
        clamped = dr
        if v == "FAIL":
            clamped = min(dr, 2)
        elif v == "CONDITIONAL_PASS":
            clamped = 3
        elif v == "PASS":
            clamped = max(dr, 4)
        if clamped != dr:
            out["raw_decision_readiness_1_5"] = dr
            out["decision_readiness_1_5"] = clamped
    return out


def _apply_latency_penalty_to_open_verdict(verdict: dict[str, Any], latency_info: dict[str, Any] | None) -> dict[str, Any]:
    return _apply_strict_recipient_gates(verdict, latency_info=latency_info)


def run_calibration_models(
    target_repo: Path,
    cfg: dict[str, Any],
    rubric: dict[str, Any],
    ground_truth: list[dict[str, Any]],
    *,
    models: list[str],
    run_id: str,
    mode: str = "checklist",
    workers: int = 4,
    timeout: int = 120,
    seed: int = 42,
    split: str = "all",
    open_persona: str = "",
    max_premium_calls: int = 0,
) -> dict[str, Any]:
    rmap = rubric_item_map(rubric)
    build_commit = git_head_short(target_repo)
    state_dir = Path(cfg.get("_state_dir") or state_dir_for_target(target_repo))
    run_dir = state_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    verdicts_path = run_dir / ("verdicts.jsonl" if mode == "checklist" else "open_verdicts.jsonl")

    items = [it for it in ground_truth if it.get("split") == split] if split in ("dev", "val") else list(ground_truth)
    if split in ("dev", "val") and not items:
        raise ValueError(f"No calibration ground truth cases found for split='{split}'")
    quota_report = enforce_premium_quota(
        models,
        calls_per_model=len(items),
        max_premium_calls=max_premium_calls,
        context=f"calibrate:{split}:{mode}:{run_id}",
    )
    rng = random.Random(seed)
    rng.shuffle(items)

    all_verdicts: list[dict[str, Any]] = []
    parse_failures: list[dict[str, Any]] = []
    refusals: list[dict[str, Any]] = []
    sample_text = load_case_text(target_repo, items[0]) if items else ""
    persona_tag, persona = resolve_open_persona(cfg, open_persona, use_zh=_is_cjk_heavy(sample_text))
    latency_sla = (cfg.get("governance") or {}).get("latency_sla")

    for model_alias in models:
        _, _, family = resolve_model_spec(model_alias)
        reviewer_id = f"{model_alias}_{mode}"
        tasks = []
        lat_map: dict[str, dict[str, Any]] = {}
        for it in items:
            txt = load_case_text(target_repo, it)
            lat_info = None
            if it.get("wall_sec") is not None:
                lat_info = evaluate_draft_latency(
                    case_id=it["case_id"],
                    chars=len(txt),
                    wall_sec=float(it["wall_sec"]),
                    has_docx=bool(it.get("has_docx", False)),
                    sla=latency_sla,
                )
                lat_map[it["case_id"]] = lat_info
            if mode == "checklist":
                prompt = build_checklist_prompt(
                    case_id=it["case_id"],
                    genre=it["genre"],
                    text=txt,
                    rubric=rubric,
                    run_id=run_id,
                    reviewer_id=reviewer_id,
                    reviewer_family=family,
                    source_brief=it.get("source_brief", ""),
                )
            else:
                _, p_txt = resolve_open_persona(cfg, open_persona, use_zh=_is_cjk_heavy(txt))
                prompt = build_open_prompt(
                    case_id=it["case_id"],
                    genre=it["genre"],
                    text=txt,
                    persona=p_txt,
                    run_id=run_id,
                    reviewer_id=reviewer_id,
                    reviewer_family=family,
                    rubric_version=rubric["rubric_version"],
                    source_brief=it.get("source_brief", ""),
                    latency_info=lat_info,
                    domain=str(cfg.get("domain") or ""),
                )
            tasks.append({"case_id": it["case_id"], "prompt": prompt, "meta": it})

        batch = run_batch_reviews(tasks, model_alias=model_alias, workers=workers, timeout=timeout)
        for res in batch:
            it = res["meta"]
            if res["parsed"] is None:
                entry = {"model": model_alias, "case_id": res["case_id"], "raw_preview": res["raw"][:240]}
                if is_policy_refusal(res["raw"]):
                    refusals.append(entry)
                else:
                    parse_failures.append(entry)
                continue
            verdict = _sanitize_verdict(
                res["parsed"],
                run_id=run_id,
                build_commit=build_commit,
                case_id=it["case_id"],
                genre=it["genre"],
                review_mode=mode,
                rubric_version=rubric["rubric_version"],
                reviewer_id=reviewer_id,
                reviewer_family=family,
                rmap=rmap,
            )
            if mode == "open":
                verdict = _apply_latency_penalty_to_open_verdict(verdict, lat_map.get(it["case_id"]))
            errs = validate_verdict(verdict, rmap)
            if errs:
                parse_failures.append({"model": model_alias, "case_id": res["case_id"], "errors": errs})
                continue
            all_verdicts.append(verdict)

    verdicts_path.write_text(
        "\n".join(json.dumps(v, ensure_ascii=False) for v in all_verdicts) + ("\n" if all_verdicts else ""),
        encoding="utf-8",
    )
    score = score_calibration(all_verdicts, items, rmap, governance=cfg["governance"], split=split)
    if split == "val":
        record_val_certifications(
            state_dir,
            mode=mode,
            rubric_version=rubric["rubric_version"],
            run_id=run_id,
            cal_report=score,
        )
    summary = {
        "run_id": run_id,
        "split": split,
        "mode": mode,
        "open_persona": persona_tag if mode == "open" else None,
        "recorded_at": utc_now_iso(),
        "models": models,
        "quota_report": quota_report,
        "verdicts_file": str(verdicts_path),
        "valid_verdicts": len(all_verdicts),
        "expected_verdicts": len(items) * len(models),
        "coverage_rate": round(len(all_verdicts) / max(1, len(items) * len(models)), 4),
        "refusals": refusals,
        "parse_failures": parse_failures,
        "calibration_report": score,
    }
    write_json(run_dir / f"calibration_summary_{mode}.json", summary)
    return summary


def run_drafts_audit(
    target_repo: Path,
    cfg: dict[str, Any],
    rubric: dict[str, Any],
    *,
    drafts_items: list[dict[str, str]],
    checklist_models: list[str],
    open_model: str = "",
    open_models: list[str] | None = None,
    open_persona: str = "",
    latency_records: list[dict[str, Any]] | None = None,
    positive_meta: dict[str, dict[str, Any]] | None = None,
    run_id: str,
    run_kind: str = "auto",
    min_progress_batch: int = 12,
    require_certified: bool = False,
    max_premium_calls: int = 0,
    workers: int = 4,
    timeout: int = 150,
) -> dict[str, Any]:
    """Run blind frozen-checklist + checklist-free adversarial review with certification, freshness & Goodhart guards."""
    from .ledger import load_validated_verdicts, summarize_verdicts
    from .open_diff import compare_checklist_vs_open
    from .reconstruct import _fact_token_recall, evaluate_length_guard
    from .watchlist import ingest_open_findings, ingest_verdicts, load_watchlist, save_watchlist

    resolved_open_models = [m.strip() for m in (open_models if open_models is not None else open_model.split(",")) if m.strip()]
    rmap = rubric_item_map(rubric)
    build_commit = git_head_short(target_repo)
    state_dir = Path(cfg.get("_state_dir") or state_dir_for_target(target_repo))

    uncal_chk = check_reviewer_certifications(state_dir, checklist_models, mode="checklist")
    uncal_opn = check_reviewer_certifications(state_dir, resolved_open_models, mode="open")
    uncalibrated_warnings = uncal_chk + uncal_opn
    if require_certified and uncalibrated_warnings:
        msgs = "; ".join(w["message"] for w in uncalibrated_warnings)
        raise ValueError(f"--require-certified gate blocked uncalibrated reviewer(s): {msgs}")

    quota_report = enforce_premium_quota(
        list(checklist_models) + list(resolved_open_models),
        calls_per_model=len(drafts_items),
        max_premium_calls=max_premium_calls,
        context=f"audit-drafts:{run_id}",
    )

    runs_root = state_dir / "runs"
    prior_seen_cases: set[str] = set()
    if runs_root.is_dir():
        for prev_dir in runs_root.iterdir():
            if not prev_dir.is_dir() or prev_dir.name == run_id or "cal" in prev_dir.name.lower():
                continue
            for jf in ("verdicts.jsonl", "open_verdicts.jsonl"):
                jp = prev_dir / jf
                if jp.is_file():
                    for line in jp.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if '"case_id"' in line:
                            try:
                                obj = json.loads(line)
                                if obj.get("case_id"):
                                    prior_seen_cases.add(str(obj["case_id"]))
                            except Exception:
                                pass
    cur_cids = [it["case_id"] for it in drafts_items]
    fresh_cases = [c for c in cur_cids if c not in prior_seen_cases]
    retest_cases = [c for c in cur_cids if c in prior_seen_cases]
    eff_kind = (
        run_kind
        if run_kind in ("progress", "retest")
        else ("retest" if re.search(r"retest|converged|smoke|fix", run_id, re.I) else "progress")
    )
    prog_reasons: list[str] = []
    if eff_kind != "progress":
        prog_reasons.append("RETEST_RUN_KIND: retest runs verify targeted fixes and do not count on progress curves")
    if len(drafts_items) < min_progress_batch:
        prog_reasons.append(f"SMALL_BATCH_LT_{min_progress_batch}: only {len(drafts_items)} cases (recommended >= {min_progress_batch})")
    if len(fresh_cases) < min_progress_batch and eff_kind == "progress":
        prog_reasons.append(f"INSUFFICIENT_FRESH_CASES: {len(fresh_cases)} fresh vs {len(retest_cases)} repeated")
    if uncal_opn:
        prog_reasons.append("UNCALIBRATED_OPEN_REVIEWER: open adversarial reviewer has not passed val gate")
    progress_validity = {
        "run_kind": eff_kind,
        "counts_as_progress": len(prog_reasons) == 0,
        "total_cases": len(drafts_items),
        "fresh_case_count": len(fresh_cases),
        "retest_case_count": len(retest_cases),
        "min_progress_batch": min_progress_batch,
        "reasons": prog_reasons,
    }

    run_dir = state_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    first_txt = drafts_items[0]["text"] if drafts_items else ""
    persona_tag, _ = resolve_open_persona(cfg, open_persona, use_zh=_is_cjk_heavy(first_txt))
    domain_str = str(cfg.get("domain") or "")
    latency_sla = (cfg.get("governance") or {}).get("latency_sla")
    ux_latency = evaluate_batch_latency(latency_records, sla=latency_sla) if latency_records else None
    lat_by_cid: dict[str, dict[str, Any]] = {
        e["case_id"]: e for e in ((ux_latency or {}).get("per_case") or [])
    }

    def _run_mode(models: list[str], mode: str):
        verdicts: list[dict[str, Any]] = []
        refusals: list[dict[str, Any]] = []
        prov_errs: list[dict[str, Any]] = []
        fails: list[dict[str, Any]] = []
        coverage: dict[str, dict[str, Any]] = {}
        for m in models:
            _, _, family = resolve_model_spec(m)
            rev_id = f"{m}_{mode}"
            tasks = []
            for it in drafts_items:
                if mode == "checklist":
                    prompt = build_checklist_prompt(
                        case_id=it["case_id"],
                        genre=it["genre"],
                        text=it["text"],
                        rubric=rubric,
                        run_id=run_id,
                        reviewer_id=rev_id,
                        reviewer_family=family,
                        source_brief=it.get("source_brief", ""),
                    )
                else:
                    _, p_txt = resolve_open_persona(cfg, open_persona, use_zh=_is_cjk_heavy(it["text"]))
                    prompt = build_open_prompt(
                        case_id=it["case_id"],
                        genre=it["genre"],
                        text=it["text"],
                        persona=p_txt,
                        run_id=run_id,
                        reviewer_id=rev_id,
                        reviewer_family=family,
                        rubric_version=rubric["rubric_version"],
                        source_brief=it.get("source_brief", ""),
                        latency_info=lat_by_cid.get(it["case_id"]),
                        domain=domain_str,
                    )
                tasks.append({"case_id": it["case_id"], "prompt": prompt, "meta": it})
            m_valid = 0
            for res in run_batch_reviews(tasks, model_alias=m, workers=workers, timeout=timeout):
                it = res["meta"]
                if res["parsed"] is None:
                    entry = {"model": m, "mode": mode, "case_id": res["case_id"], "raw": res["raw"][:200]}
                    if is_policy_refusal(res["raw"]):
                        refusals.append(entry)
                    elif is_provider_error(res["raw"]):
                        prov_errs.append(entry)
                    else:
                        fails.append(entry)
                    continue
                v = _sanitize_verdict(
                    res["parsed"],
                    run_id=run_id,
                    build_commit=build_commit,
                    case_id=it["case_id"],
                    genre=it["genre"],
                    review_mode=mode,
                    rubric_version=rubric["rubric_version"],
                    reviewer_id=rev_id,
                    reviewer_family=family,
                    rmap=rmap,
                )
                if mode == "open":
                    v = _apply_latency_penalty_to_open_verdict(v, lat_by_cid.get(it["case_id"]))
                errs = validate_verdict(v, rmap)
                if errs:
                    fails.append({"model": m, "mode": mode, "case_id": res["case_id"], "errors": errs})
                    continue
                verdicts.append(v)
                m_valid += 1
            coverage[m] = {
                "valid": m_valid,
                "expected": len(drafts_items),
                "rate": round(m_valid / max(1, len(drafts_items)), 4),
            }
        return verdicts, refusals, prov_errs, fails, coverage

    chk_verdicts, chk_refusals, chk_prov_errs, chk_fails, chk_cov = _run_mode(checklist_models, "checklist")
    chk_path = run_dir / "verdicts.jsonl"
    chk_path.write_text(
        "\n".join(json.dumps(v, ensure_ascii=False) for v in chk_verdicts) + ("\n" if chk_verdicts else ""),
        encoding="utf-8",
    )

    opn_verdicts: list[dict[str, Any]] = []
    opn_refusals: list[dict[str, Any]] = []
    opn_prov_errs: list[dict[str, Any]] = []
    opn_fails: list[dict[str, Any]] = []
    opn_cov: dict[str, dict[str, Any]] = {}
    opn_diff: dict[str, Any] | None = None
    if resolved_open_models:
        opn_verdicts, opn_refusals, opn_prov_errs, opn_fails, opn_cov = _run_mode(resolved_open_models, "open")
        opn_path = run_dir / "open_verdicts.jsonl"
        opn_path.write_text(
            "\n".join(json.dumps(v, ensure_ascii=False) for v in opn_verdicts) + ("\n" if opn_verdicts else ""),
            encoding="utf-8",
        )
        opn_diff = compare_checklist_vs_open(chk_verdicts, opn_verdicts, rmap)

    open_p01_findings = sum(
        1
        for v in opn_verdicts
        for f in (v.get("findings") or [])
        if f.get("recommended_carrier") not in NON_REAL_CARRIERS and f.get("severity") in ("P0", "P1")
    )
    open_flagged_cases = len({v["case_id"] for v in opn_verdicts if v.get("verdict") != "PASS"})

    wl_path = state_dir / "watchlist.json"
    wl = load_watchlist(wl_path)
    history_rows: list[tuple[str, list[dict[str, Any]]]] = []
    if runs_root.is_dir():
        chk_res = chk_path.resolve()
        for hp in sorted(runs_root.glob("*/verdicts.jsonl")):
            if hp.resolve() == chk_res or "cal" in hp.parent.name.lower():
                continue
            try:
                hrows = load_validated_verdicts(hp, rmap)
                if hrows:
                    history_rows.append((hp.parent.name, hrows))
            except ValueError:
                continue
    ledger_sum = summarize_verdicts(
        chk_verdicts, rmap, watchlist=wl, history_run_rows=history_rows, governance=cfg["governance"]
    )
    stop_blocked_by_open = False
    if open_p01_findings > 0 and ledger_sum.get("stop_signal"):
        ledger_sum["stop_signal"] = False
        stop_blocked_by_open = True
    wl_ing = ingest_verdicts(wl, chk_verdicts, governance=cfg["governance"])
    open_ing = {"added_open_sightings": 0, "open_modes_tracked": []}
    if opn_diff:
        genre_by_cid = {it["case_id"]: it["genre"] for it in drafts_items}
        open_only_findings = list(opn_diff.get("open_only_novel_findings") or opn_diff.get("novel_open_findings") or [])
        open_ing = ingest_open_findings(wl, open_only_findings, run_id=run_id, genre_by_case=genre_by_cid)
    save_watchlist(wl_path, wl)

    req_families = {resolve_model_spec(m)[2] for m in checklist_models}
    dual_degraded = (
        len(checklist_models) >= 2
        and (
            any(c["rate"] < 0.5 for c in chk_cov.values())
            or (len(req_families) >= 2 and ledger_sum.get("cross_family_cases", 0) == 0)
        )
    )

    roles_assigned: dict[str, Any] = {}
    for v in opn_verdicts:
        if v.get("recipient_role"):
            roles_assigned.setdefault(v["case_id"], v["recipient_role"])
    strict_recipient_summary = (
        {
            "persona": persona_tag,
            "open_models": resolved_open_models,
            "open_flagged_cases": open_flagged_cases,
            "open_p01_findings": open_p01_findings,
            "roles_assigned": roles_assigned,
        }
        if opn_verdicts
        else None
    )

    pmeta = positive_meta or {}
    chars_list = [len(it["text"]) for it in drafts_items]
    frec_vals: list[float] = []
    len_ratios: list[float] = []
    trig_vals: list[bool] = []
    ref_counts: list[int] = []
    for it in drafts_items:
        pm = pmeta.get(it["case_id"]) or {}
        if pm.get("must_preserve_facts"):
            fr = _fact_token_recall(it["text"], pm["must_preserve_facts"])
            if fr is not None:
                frec_vals.append(fr)
        if pm.get("reference_chars") and int(pm["reference_chars"]) > 0:
            len_ratios.append(len(it["text"]) / int(pm["reference_chars"]))
        if pm.get("skill_triggered") is not None:
            trig_vals.append(bool(pm["skill_triggered"]))
        if pm.get("ref_reads_count") is not None:
            ref_counts.append(int(pm["ref_reads_count"]))

    avg_frec = round(sum(frec_vals) / len(frec_vals), 4) if frec_vals else None
    avg_lrat = round(sum(len_ratios) / len(len_ratios), 4) if len_ratios else None
    trig_rate = round(sum(1 for x in trig_vals if x) / len(trig_vals), 4) if trig_vals else None
    avg_refs = round(sum(ref_counts) / len(ref_counts), 2) if ref_counts else None
    dr_vals = [v["decision_readiness_1_5"] for v in opn_verdicts if isinstance(v.get("decision_readiness_1_5"), int)]
    avg_dr = round(sum(dr_vals) / len(dr_vals), 2) if dr_vals else None
    min_dr = min(dr_vals) if dr_vals else None
    lguard = evaluate_length_guard(avg_lrat, domain_str)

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
    if avg_dr is not None and ledger_sum.get("total_p01_findings", 0) == 0 and avg_dr < 3.0:
        gaming_flags.append(f"HOLLOW_ZERO_DEFECT: 0 P0/P1 penalties but readiness is only {avg_dr}/5.0 (<3.0)")

    prev_compare: dict[str, Any] | None = None
    cur_combined_p01 = ledger_sum.get("total_p01_findings", 0) + open_p01_findings
    if runs_root.is_dir():
        cur_sum_res = (run_dir / "draft_audit_summary.json").resolve()
        prior_sums = sorted(
            (p for p in runs_root.glob("*/draft_audit_summary.json") if p.resolve() != cur_sum_res and "cal" not in p.parent.name.lower()),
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
                prev_open_p01 = p_sr.get("open_p01_findings") or 0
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

    open_pass_rate = round(
        sum(1 for v in opn_verdicts if v.get("verdict") == "PASS") / max(1, len(opn_verdicts)), 4
    ) if opn_verdicts else None
    floor_gate = {
        "role": "floor_gate_only",
        "checklist_p0_rate": ledger_sum.get("p0_rate"),
        "open_pass_rate": open_pass_rate,
        "passed_floor": (ledger_sum.get("p0_cases", 0) == 0) and (open_flagged_cases == 0),
        "note": "Single-draft pass rate is a floor gate only. True progress is measured by paired Turing fool rate, healthy length ratio, and fact retention.",
    }

    summary = {
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "domain": domain_str or "general_writing",
        "draft_count": len(drafts_items),
        "progress_validity": progress_validity,
        "uncalibrated_reviewer_warnings": uncalibrated_warnings,
        "quota_report": quota_report,
        "floor_gate": floor_gate,
        "length_guard": lguard,
        "verdicts_file": str(chk_path),
        "checklist_verdicts": len(chk_verdicts),
        "open_verdicts": len(opn_verdicts),
        "open_models": resolved_open_models,
        "open_persona": persona_tag if resolved_open_models else None,
        "strict_recipient_summary": strict_recipient_summary,
        "open_p01_findings": open_p01_findings,
        "stop_signal_blocked_by_open": stop_blocked_by_open,
        "positive_utility": positive_utility,
        "gaming_alarm": gaming_alarm,
        "model_coverage": chk_cov,
        "open_model_coverage": opn_cov,
        "dual_review_degraded": dual_degraded,
        "ux_latency": ux_latency,
        "refusals": chk_refusals + opn_refusals,
        "provider_errors": chk_prov_errs + opn_prov_errs,
        "parse_failures": chk_fails + opn_fails,
        "ledger_summary": ledger_sum,
        "open_diff": opn_diff,
        "watchlist_ingest": wl_ing,
        "open_watchlist_ingest": open_ing,
    }
    write_json(run_dir / "draft_audit_summary.json", summary)
    return summary
