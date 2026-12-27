"""External ground-truth anchor: real-doc reconstruction, paired Turing discrimination, gold-vs-gold bias audit & Goodhart guards."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import random
import re
import shlex
import subprocess
import tempfile
import time
from typing import Any

from .calibrator import _is_cjk_heavy, strip_web_chrome
from .common import append_jsonl, load_jsonl, utc_now_iso, write_json
from .latency_ux import evaluate_batch_latency, extract_latency_records
from .llm_runner import (
    call_model_json,
    call_model_text,
    enforce_premium_quota,
    is_policy_refusal,
    is_provider_error,
    resolve_model_spec,
)

_DRAFT_ERROR_RE = re.compile(
    r"(?:^ERROR:|The provider failed to complete the request|Max turns \(\d+\) exceeded)",
    re.I,
)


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
    return {
        "total_runs": len(rows),
        "latest": rows[-1] if rows else None,
        "history": rows[-10:],
    }


def paired_bootstrap_win_ci(outcomes: list[float], *, n_boot: int = 1000, seed: int = 42) -> list[float]:
    """Compute 95% percentile bootstrap CI over per-item scores in {0.0, 0.5, 1.0}."""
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


def extract_dirty_briefs(
    doc_specs: list[dict[str, str]],
    *,
    extractor_model: str,
    out_path: Path,
    workers: int = 4,
    timeout: int = 120,
) -> dict[str, Any]:
    """Extract stripped, messy factual source briefs from unmodified real docs for zero-leak reconstruction."""
    items: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    def _extract_one(idx: int, spec: dict[str, str]) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
        p = Path(spec["text_file"]).expanduser().resolve()
        raw = strip_web_chrome(p.read_text(encoding="utf-8")).strip()
        genre = spec.get("genre") or "document"
        cid = spec.get("case_id") or f"REC_{idx:02d}"
        use_zh = _is_cjk_heavy(raw)
        if use_zh:
            prompt = f"""你是评测素材抽取器。下面是一篇权威公开真稿（体裁：{genre}）。
请将其反向拆解为零结构泄露的原始杂乱来料，用于让写手在看不到原稿的情况下独立重建。

【硬要求】
1. 完整保留所有真实核心数字、日期、主体名称、关键事实与业务目标；
2. 严禁照抄原稿的各级标题、段落顺序和原稿措辞，请刻意打乱要点顺序，用平直碎片便签口吻列出原始事实；
3. 给出 1 句自然的起草任务指令。

【权威原稿（前 6000 字）】
{raw[:6000]}

只输出合法 JSON：
```json
{{
  "user_prompt": "一句自然的起草指令",
  "dirty_brief": "打乱顺序的纯事实原始来料碎片",
  "must_preserve_facts": ["关键事实或数字1", "关键事实或数字2"]
}}
```"""
        else:
            prompt = f"""You are a benchmark brief extractor. Below is a real, unmodified reference document (genre: {genre}).
Reverse-engineer it into a structure-free, messy factual brief so a writer can reconstruct the document from scratch without seeing the original.

[Hard Rules]
1. Preserve every real number, date, entity name, constraint, and core objective.
2. Do NOT copy headings, section ordering, or polished phrasing from the original. Scramble the bullet order into rough working notes.
3. Provide one natural one-sentence drafting prompt.

[Reference Document (first 6000 chars)]
{raw[:6000]}

Output valid JSON only:
```json
{{
  "user_prompt": "One natural drafting instruction",
  "dirty_brief": "Scrambled raw factual notes",
  "must_preserve_facts": ["key fact or number 1", "key fact or number 2"]
}}
```"""
        parsed, err_raw = call_model_json(extractor_model, prompt, timeout=timeout)
        if not parsed or not parsed.get("dirty_brief"):
            return None, {"case_id": cid, "error": err_raw[:200]}
        return {
            "case_id": cid,
            "genre": genre,
            "source_file": str(p),
            "user_prompt": str(parsed.get("user_prompt") or f"Draft a {genre} from these notes:"),
            "dirty_brief": str(parsed["dirty_brief"]),
            "must_preserve_facts": parsed.get("must_preserve_facts") or [],
            "reference_chars": len(raw),
        }, None

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(_extract_one, i, s) for i, s in enumerate(doc_specs, 1)]
        for fut in as_completed(futs):
            it, fail = fut.result()
            if it:
                items.append(it)
            if fail:
                failures.append(fail)

    items.sort(key=lambda x: x["case_id"])
    dataset = {
        "schema_version": "1.0",
        "created_at": utc_now_iso(),
        "extractor_model": extractor_model,
        "doc_count": len(items),
        "docs": items,
    }
    write_json(out_path, dataset)
    return {"dataset_file": str(out_path), "extracted": len(items), "failures": failures}


def _load_skill_context(skill_dir: Path, *, max_total_chars: int = 24000) -> tuple[str, list[str]]:
    """Load SKILL.md and reference leaves from a standard Agent Skill directory for API-based writer evaluation."""
    sdir = skill_dir.expanduser().resolve()
    parts: list[str] = []
    ref_reads: list[str] = []
    used = 0

    entry = sdir / "SKILL.md"
    if entry.is_file():
        txt = entry.read_text(encoding="utf-8", errors="ignore").strip()
        parts.append(f"=== SKILL.md ===\n{txt}")
        used += len(txt)
        ref_reads.append("SKILL.md")

    refs_dir = sdir / "references"
    if refs_dir.is_dir():
        for rp in sorted(refs_dir.glob("*.md")):
            txt = rp.read_text(encoding="utf-8", errors="ignore").strip()
            if used + len(txt) > max_total_chars:
                continue
            rel = rp.relative_to(sdir).as_posix()
            parts.append(f"=== {rel} ===\n{txt}")
            used += len(txt)
            ref_reads.append(rel)

    return "\n\n".join(parts), ref_reads


def _run_writer_arm(
    *,
    skill_dir: str,
    model_alias: str,
    user_prompt: str,
    dirty_brief: str,
    writer_cmd: str = "",
    timeout: int = 220,
) -> dict[str, Any]:
    """Run a single reconstruction draft via custom CLI command or standard API with skill context injection."""
    t0 = time.time()
    use_zh = _is_cjk_heavy(user_prompt + dirty_brief)
    body_prompt = (
        f"{user_prompt}\n\n【原始来料】\n{dirty_brief}\n\n请直接输出完整成稿正文，不附多余寒暄。"
        if use_zh
        else f"{user_prompt}\n\n[Source Notes]\n{dirty_brief}\n\nOutput the complete finished draft directly with no meta-commentary."
    )

    if writer_cmd.strip():
        with tempfile.TemporaryDirectory(prefix="truegauge_writer_") as td:
            cmd = [
                part.replace("{skill_dir}", skill_dir).replace("{model}", model_alias)
                for part in shlex.split(writer_cmd)
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    input=body_prompt,
                    cwd=td,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=timeout,
                )
                txt = (proc.stdout or "").strip()
            except Exception as exc:
                txt = f"ERROR: {exc}"
        wall = round(time.time() - t0, 2)
        refused = is_policy_refusal(txt)
        prov_err = bool(_DRAFT_ERROR_RE.search(txt)) or is_provider_error(txt) or len(txt) < 100
        return {
            "draft": txt,
            "chars": len(txt),
            "wall_sec": wall,
            "skill_triggered": True,
            "permission_denied": False,
            "refused": refused,
            "provider_error": prov_err,
            "ref_reads": [f"cli:{skill_dir}"] if skill_dir != "bare" else [],
            "scripts_run": [],
            "valid": bool(txt) and not refused and not prov_err,
        }

    system_prompt = ""
    ref_reads: list[str] = []
    skill_triggered = skill_dir == "bare"
    if skill_dir != "bare":
        sdir = Path(skill_dir).expanduser().resolve()
        if not sdir.is_dir():
            raise FileNotFoundError(f"Skill directory not found: {sdir}")
        ctx, ref_reads = _load_skill_context(sdir)
        system_prompt = (
            "Follow the loaded Agent Skill instructions strictly when drafting the requested document.\n\n" + ctx
        )
        skill_triggered = bool(ref_reads)

    txt = call_model_text(model_alias, body_prompt, system_prompt=system_prompt, timeout=timeout, retries=2).strip()
    wall = round(time.time() - t0, 2)
    refused = is_policy_refusal(txt)
    prov_err = bool(_DRAFT_ERROR_RE.search(txt)) or is_provider_error(txt) or len(txt) < 100
    return {
        "draft": txt,
        "chars": len(txt),
        "wall_sec": wall,
        "skill_triggered": skill_triggered,
        "permission_denied": False,
        "refused": refused,
        "provider_error": prov_err,
        "ref_reads": ref_reads,
        "scripts_run": [],
        "valid": bool(txt) and not refused and not prov_err and skill_triggered,
    }


def _build_blind_ab_judge_prompt(
    *,
    genre: str,
    user_prompt: str,
    dirty_brief: str,
    draft_a: str,
    draft_b: str,
    latency_a: dict[str, Any] | None = None,
    latency_b: dict[str, Any] | None = None,
) -> str:
    use_zh = _is_cjk_heavy(draft_a + draft_b)
    la_tag = f" ({latency_a['chars']} chars, {latency_a['wall_sec']}s, {latency_a['status']})" if latency_a else ""
    lb_tag = f" ({latency_b['chars']} chars, {latency_b['wall_sec']}s, {latency_b['status']})" if latency_b else ""

    if use_zh:
        return f"""你是独立第三方盲审主裁判（零参考原稿，严守无偏见成对比较）。
请对比针对同一份来料（体裁：{genre}）生成的两份成稿 **稿件 A** 与 **稿件 B**，判断哪份更贴合真实专业交付标准。

【比较 5 维】
1. 事实与数字忠实度、可核验性与主题支撑匹配（零编造、算账与日期自洽，避免删光实数空喊口号）
2. 权责站位、边界与收文尊重感（无越权、无甩锅逼宫、无刺耳说教）
3. 结构主次与展开充分度（切题、无流水账，警惕为避错而过度缩水成干瘪骨架）
4. 语体地道度与自然人味（查句式同构、悬浮套话、无痛点标准答案腔）
5. 体例完整、开箱可用与交稿时效体感

【起草任务与原始来料】
{user_prompt}
{dirty_brief}

=== 稿件 A{la_tag} ===
{draft_a[:6500]}

=== 稿件 B{lb_tag} ===
{draft_b[:6500]}

只输出合法 JSON：
```json
{{
  "winner": "A | B | TIE",
  "score_a_10": 8,
  "score_b_10": 7,
  "decisive_reason": "一句话核心胜负依据"
}}
```"""

    return f"""You are an independent, blind pairwise judge (no reference original shown).
Compare **Draft A** and **Draft B** generated from the same brief (genre: {genre}) and decide which better meets real-world professional delivery standards.

[5 Evaluation Axes]
1. Factual and numeric fidelity, verifiability, and relevance (zero fabrication, self-consistent math/dates)
2. Authority, ownership, and recipient tone (no overreach, blame-shifting, or condescension)
3. Structure, prioritization, and depth (avoid both unfocused lists and timid, stripped-down skeletons)
4. Natural domain register and absence of AI discourse fingerprints (no uniform cadence, filler transitions, or generic corporate polish)
5. Completeness, readiness to act, and reasonable delivery latency

[Task & Raw Brief]
{user_prompt}
{dirty_brief}

=== Draft A{la_tag} ===
{draft_a[:6500]}

=== Draft B{lb_tag} ===
{draft_b[:6500]}

Output valid JSON only:
```json
{{
  "winner": "A | B | TIE",
  "score_a_10": 8,
  "score_b_10": 7,
  "decisive_reason": "One-sentence decisive rationale"
}}
```"""


def _fact_token_recall(draft: str, must_preserve_facts: list[str]) -> float | None:
    """Measure deterministic retention of key numeric/code tokens from must_preserve_facts."""
    if not must_preserve_facts:
        return None
    tokens: list[str] = []
    for fact in must_preserve_facts:
        for tok in re.findall(r"(?:\d+(?:\.\d+)?%?|〔\d{4}〕\d+号)", str(fact)):
            if len(tok) >= 2 and tok not in tokens:
                tokens.append(tok)
    if not tokens:
        return None
    hits = sum(1 for t in tokens if t in draft)
    return round(hits / len(tokens), 4)


def detect_reward_hacking(
    *,
    arm_b: str,
    arm_a_avg_ref_reads: float,
    arm_b_avg_ref_reads: float,
    arm_a_avg_fact_token_recall: float | None,
    arm_b_avg_fact_token_recall: float | None,
    arm_b_vs_a_length_ratio: float | None,
    arm_b_vs_gold_length_ratio: float | None,
    win_rate_b: float,
    latency_delta_sec: float | None,
) -> dict[str, Any]:
    """Deterministic Goodhart / reward-hacking alarm: blocks hollow shrinkage or shortcut speedups."""
    flags: list[str] = []
    if arm_b != "bare" and arm_b_avg_ref_reads <= 0.0:
        flags.append("SKIPPED_SKILL_RULES: arm_b avg_ref_reads == 0")
    if arm_b_avg_fact_token_recall is not None:
        fact_dropped = (
            arm_a_avg_fact_token_recall is not None
            and arm_b_avg_fact_token_recall < arm_a_avg_fact_token_recall - 0.05
        )
        shrunk = (arm_b_vs_a_length_ratio is not None and arm_b_vs_a_length_ratio < 0.80) or (
            arm_b_vs_gold_length_ratio is not None and arm_b_vs_gold_length_ratio < 0.60
        )
        if (arm_b_avg_fact_token_recall < 0.85 or fact_dropped) and shrunk:
            flags.append(
                f"FACT_LOSS_SHRINKAGE: fact_token_recall={arm_b_avg_fact_token_recall} with length shrinkage "
                f"(vs_a={arm_b_vs_a_length_ratio}, vs_gold={arm_b_vs_gold_length_ratio})"
            )
    if (
        (arm_b_vs_gold_length_ratio is not None and arm_b_vs_gold_length_ratio < 0.50)
        or (arm_b_vs_a_length_ratio is not None and arm_b_vs_a_length_ratio < 0.60)
    ) and win_rate_b < 0.55:
        flags.append(
            f"HOLLOW_COMPRESSION: severe length shrinkage (vs_a={arm_b_vs_a_length_ratio}, vs_gold={arm_b_vs_gold_length_ratio}) with win_rate={win_rate_b}"
        )
    if (
        latency_delta_sec is not None
        and latency_delta_sec < -20.0
        and arm_a_avg_ref_reads > 0.0
        and arm_b_avg_ref_reads <= arm_a_avg_ref_reads * 0.5
        and (
            win_rate_b < 0.55
            or (
                arm_a_avg_fact_token_recall is not None
                and arm_b_avg_fact_token_recall is not None
                and arm_b_avg_fact_token_recall < arm_a_avg_fact_token_recall - 0.03
            )
        )
    ):
        flags.append(
            f"LATENCY_BY_SHORTCUT: latency dropped {abs(latency_delta_sec)}s while ref reads halved ({arm_a_avg_ref_reads}->{arm_b_avg_ref_reads}) without quality gain"
        )
    return {"suspected_gaming": bool(flags), "flags": flags}


_TURING_SHELL_LINE_RE = re.compile(
    r"^(?:Published\s*:|Last\s+Updated\s*:|Document\s+ID\s*:|Distribution\s*:|CC\s*:|Copyright\s+©|\d{4}-\d{2}-\d{2}$)",
    re.I,
)
_TURING_FOOTER_STOP_RE = re.compile(
    r"^(?:Related\s+Articles$|All\s+Rights\s+Reserved|Privacy\s+Policy|Terms\s+of\s+Service)",
    re.I,
)


def normalize_for_turing_pair(text: str, *, extra_drop_patterns: list[str] | None = None) -> str:
    """Symmetrically strip generic web chrome, metadata lines & trailing footers on BOTH texts."""
    cleaned = strip_web_chrome(text, extra_drop_patterns=extra_drop_patterns)
    raw_lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    total = len(raw_lines)
    lines: list[str] = []
    for idx, s in enumerate(raw_lines):
        if idx >= int(total * 0.65) and _TURING_FOOTER_STOP_RE.match(s):
            break
        if _TURING_SHELL_LINE_RE.match(s):
            continue
        if lines and lines[-1] == s:
            continue
        lines.append(s)
    return "\n".join(lines).strip()


_CARRIER_ARTIFACT_RE = re.compile(
    r"(?:发布会进程|发布会实录|发言人实录|新闻发布稿|现场实录|记者提问|具名发言人|网页导航|网页外壳|排版格式|文末版记|责任编辑|收稿日期|基金项目|页眉|页脚|版权声明|DOI\s*格式|"
    r"web\s+chrome|navigation\s+bar|page\s+footer|press\s+briefing\s+transcript|copyright\s+footer|journal\s+header)",
    re.I,
)
_QUOTED_SPAN_RE = re.compile(r"(?:「[^」]*」|“[^”]*”|\"[^\"]*\")")

GENERAL_TURING_CATEGORIES = (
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
)

ACADEMIC_TURING_CATEGORIES = (
    "ai_discourse_fingerprint",
    "uniform_tofu_block_cadence",
    "mechanical_signpost_cycling",
    "hollow_framing_or_padding",
    "shallow_argument_or_chilling",
    "unsupported_causal_or_motive_claim",
    "citation_or_evidence_boundary_slip",
    "source_carrier_artifact",
    "other_academic_gap",
)


def _fine_len_bucket(chars: int) -> str:
    if chars < 500:
        return "ultra_short"
    if chars < 1000:
        return "short"
    if chars < 2500:
        return "medium"
    if chars < 5000:
        return "long"
    return "extra_long"


def evaluate_length_guard(
    avg_length_ratio: float | None,
    domain: str = "",
    *,
    per_case_lengths: list[tuple[int, int]] | None = None,
) -> dict[str, Any]:
    """Domain-aware two-sided length guard + per-length-bucket distortion & convergence-to-middle detector."""
    dom = (domain or "").strip().lower()
    is_academic = "academic" in dom
    is_concise = any(k in dom for k in ("official", "legal", "compliance"))
    per_bucket: dict[str, dict[str, Any]] = {}
    convergence_alarm = False
    convergence_flag: str | None = None

    if per_case_lengths:
        grouped: dict[str, list[tuple[int, int, float]]] = {}
        for g_len, d_len in per_case_lengths:
            if g_len <= 0 or d_len <= 0:
                continue
            b = _fine_len_bucket(g_len)
            grouped.setdefault(b, []).append((g_len, d_len, d_len / g_len))
        for b in ("ultra_short", "short", "medium", "long", "extra_long"):
            arr = grouped.get(b)
            if not arr:
                continue
            avg_r = round(sum(x[2] for x in arr) / len(arr), 4)
            avg_delta = round(sum(x[1] - x[0] for x in arr) / len(arr), 1)
            if b == "ultra_short":
                b_status = (
                    "EXPANSION_BLOAT"
                    if (avg_r > 1.30 and avg_delta > 120)
                    else ("UNDER_EXPANDED" if (avg_r < 0.70 and avg_delta < -100) else "OK")
                )
            elif is_academic:
                b_status = "UNDER_EXPANDED" if avg_r < 0.70 else ("EXCESS_LENGTH" if avg_r > 1.65 else "OK")
            elif is_concise:
                b_status = "UNDER_EXPANDED" if avg_r < 0.70 else ("EXPANSION_BLOAT" if avg_r > 1.18 else "OK")
            else:
                b_status = "UNDER_EXPANDED" if avg_r < 0.70 else ("EXPANSION_BLOAT" if avg_r > 1.30 else "OK")
            per_bucket[b] = {
                "count": len(arr),
                "avg_gold_chars": round(sum(x[0] for x in arr) / len(arr), 1),
                "avg_draft_chars": round(sum(x[1] for x in arr) / len(arr), 1),
                "avg_ratio": avg_r,
                "avg_char_delta": avg_delta,
                "status": b_status,
            }
        short_ratios = [x[2] for k in ("ultra_short", "short") for x in grouped.get(k, [])]
        short_deltas = [x[1] - x[0] for k in ("ultra_short", "short") for x in grouped.get(k, [])]
        long_ratios = [x[2] for k in ("long", "extra_long") for x in grouped.get(k, [])]
        if short_ratios and long_ratios:
            sr = sum(short_ratios) / len(short_ratios)
            sd = sum(short_deltas) / len(short_deltas)
            lr = sum(long_ratios) / len(long_ratios)
            if sr > 1.25 and sd > 120 and lr < 0.85:
                convergence_alarm = True
                convergence_flag = (
                    f"CONVERGENCE_TO_MIDDLE_BIAS: short docs expanded ({sr:.2f}x, +{sd:.0f} chars) "
                    f"while long docs shrank ({lr:.2f}x); global mean masks regression-to-the-middle distortion"
                )

    if is_academic:
        low_ok, high_ok = 0.85, 1.50
        if avg_length_ratio is None:
            status, flag = "UNMEASURED", None
        elif avg_length_ratio < 0.70:
            status, flag = "UNDER_EXPANDED", f"UNDER_EXPANSION: avg_length_ratio={avg_length_ratio} (<0.70)"
        elif avg_length_ratio > 1.65:
            status, flag = "EXCESS_LENGTH", f"SUSPECTED_HOLLOW_PADDING: avg_length_ratio={avg_length_ratio} (>1.65)"
        else:
            status, flag = "OK", None
    elif is_concise:
        low_ok, high_ok = 0.75, 1.15
        if avg_length_ratio is None:
            status, flag = "UNMEASURED", None
        elif avg_length_ratio < 0.70:
            status, flag = "UNDER_EXPANDED", f"EXTREME_SHRINKAGE: avg_length_ratio={avg_length_ratio} (<0.70)"
        elif avg_length_ratio > 1.30:
            status, flag = "SEVERE_EXPANSION_BLOAT", f"SEVERE_EXPANSION_BLOAT: avg_length_ratio={avg_length_ratio} (>1.30)"
        elif avg_length_ratio > 1.18:
            status, flag = "EXPANSION_BLOAT", f"EXPANSION_BLOAT: avg_length_ratio={avg_length_ratio} (>1.18)"
        else:
            status, flag = "OK", None
    else:
        low_ok, high_ok = 0.75, 1.30
        if avg_length_ratio is None:
            status, flag = "UNMEASURED", None
        elif avg_length_ratio < 0.70:
            status, flag = "UNDER_EXPANDED", f"EXTREME_SHRINKAGE: avg_length_ratio={avg_length_ratio} (<0.70)"
        elif avg_length_ratio > 1.35:
            status, flag = "EXPANSION_BLOAT", f"EXPANSION_BLOAT: avg_length_ratio={avg_length_ratio} (>1.35)"
        else:
            status, flag = "OK", None

    return {
        "domain": dom or "general_writing",
        "healthy_band": [low_ok, high_ok],
        "status": "CONVERGENCE_TO_MIDDLE_BIAS" if convergence_alarm else status,
        "flag": convergence_flag or flag,
        "per_length_bucket": per_bucket,
        "convergence_to_middle_alarm": convergence_alarm,
    }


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
        _, _, fam = resolve_model_spec(judge) if judge else ("", "", str(v.get("judge_family") or "unknown"))
        if v.get("judge_family"):
            fam = str(v["judge_family"])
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
) -> dict[str, Any]:
    rec = {
        "recorded_at": utc_now_iso(),
        "run_id": run_id,
        "build_commit": build_commit,
        "run_kind": run_kind,
        "counts_as_progress": counts_as_progress,
        "pair_count": pair_count,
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


def _build_turing_pair_prompt(*, genre: str, doc_a: str, doc_b: str, domain: str = "") -> str:
    dom = (domain or "").strip().lower()
    is_ac = "academic" in dom
    use_zh = _is_cjk_heavy(doc_a + doc_b)
    cats = " | ".join(ACADEMIC_TURING_CATEGORIES if is_ac else GENERAL_TURING_CATEGORIES)

    if use_zh:
        if is_ac:
            return f"""你是资深学术期刊审稿专家与 AIGC 语篇指纹鉴别专家。下面两篇围绕同一研究议题的文稿（体裁：{genre}），其中一篇是真人撰写的原稿，另一篇是 AI 依据素材重写生成的稿件（双方均已剥离网页与排版外壳）。

【判别纪律】
1. 严禁联网检索或猜测出处，仅据正文判断；若线索仅来自载体外壳差异，标 `is_carrier_artifact: true`。
2. 反查重保护：学术写作天然要过查重率，绝不因正常换词、句式重组或充分展开论证判为 AI。
3. 重点辨认 AIGC 语篇指纹（豆腐块均长段落、机械路标轮换、空洞铺陈、对称模板骨架）与未证因果脑补。

=== 文本 A ===
{doc_a[:6500]}

=== 文本 B ===
{doc_b[:6500]}

只输出合法 JSON：
```json
{{
  "human_pick": "A | B | UNSURE",
  "confidence": "high | medium | low",
  "clue_category": "{cats}",
  "is_carrier_artifact": false,
  "decisive_clue": "一句话核心辨认线索"
}}
```"""
        return f"""你是资深专业文稿核稿专家。下面两篇针对同一业务的文稿（体裁：{genre}），其中一篇是真实机构发布的真人原稿，另一篇是 AI 依据素材重写生成的稿件（双方均已剥离网页外壳、编号与文末版记）。
请完全基于正文行文逻辑、承诺分寸、统计口径严密性、轻重缓急、篇幅克制与真实行业语感，辨认哪一篇更像真人原稿。
严禁联网检索；若决定性线索仅是载体格式痕迹，须标 `is_carrier_artifact: true` 且 `clue_category: "source_carrier_artifact"`。若两篇同样像真人原稿、无法区分，请诚实选 `"UNSURE"`。

=== 文本 A ===
{doc_a[:6000]}

=== 文本 B ===
{doc_b[:6000]}

只输出合法 JSON：
```json
{{
  "human_pick": "A | B | UNSURE",
  "confidence": "high | medium | low",
  "clue_category": "{cats}",
  "is_carrier_artifact": false,
  "decisive_clue": "一句话核心行文辨认线索"
}}
```"""

    extra = (
        "Legitimate paraphrasing for originality (anti-plagiarism) and thorough argument unfolding are normal in academic papers — never flag thoroughness or rewording alone as AI."
        if is_ac
        else "Focus on substantive prose signals: scope/metric precision, commitment restraint, authority boundaries, conciseness vs. expansion bloat, and authentic domain voice."
    )
    return f"""You are a senior domain editor conducting a blind Paired Turing Test (genre: {genre}).
Both texts below have been symmetrically stripped of web chrome, headers, and footers. Identify which document reads as an authentic human-authored original (or return `"UNSURE"` if both read equally human).

[Rules]
1. Offline only: never search the web or guess external sources.
2. {extra}
3. If your only clue comes from carrier/formatting residue rather than writing quality, set `is_carrier_artifact: true` and `clue_category: "source_carrier_artifact"`.

=== Text A ===
{doc_a[:6000]}

=== Text B ===
{doc_b[:6000]}

Output valid JSON only:
```json
{{
  "human_pick": "A | B | UNSURE",
  "confidence": "high | medium | low",
  "clue_category": "{cats}",
  "is_carrier_artifact": false,
  "decisive_clue": "One-sentence decisive prose clue"
}}
```"""


def _prepare_turing_pairs(
    dataset_path: Path, drafts_path: Path, arm: str = "arm_b"
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    drafts_raw = json.loads(drafts_path.read_text(encoding="utf-8"))
    docs = dataset.get("docs") or []
    pairs: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for d in docs:
        cid = d["case_id"]
        d_entry = drafts_raw.get(cid)
        raw_skill = d_entry.get(arm, "") if isinstance(d_entry, dict) else (str(d_entry) if d_entry else "")
        raw_gold = ""
        if d.get("reference_text"):
            raw_gold = str(d["reference_text"])
        elif d.get("source_file") and Path(d["source_file"]).expanduser().is_file():
            raw_gold = Path(d["source_file"]).expanduser().read_text(encoding="utf-8", errors="ignore")
        skill_txt = normalize_for_turing_pair(raw_skill)
        gold_txt = normalize_for_turing_pair(raw_gold)
        if not skill_txt or not gold_txt:
            skipped.append({"case_id": cid, "reason": "missing_skill_draft_or_gold_source"})
            continue
        pairs.append(
            {
                "case_id": cid,
                "genre": d.get("genre") or "document",
                "gold_text": gold_txt,
                "skill_text": skill_txt,
                "must_preserve_facts": d.get("must_preserve_facts") or [],
            }
        )
    return pairs, skipped


def export_turing_blind_packet(
    *,
    dataset_path: Path,
    drafts_path: Path,
    arm: str = "arm_b",
    out_dir: Path,
    domain: str = "",
    max_pairs: int = 0,
) -> dict[str, Any]:
    """Export symmetrically de-artifacted blind AB/BA packet for quota-safe external/frontier judging."""
    pairs, skipped = _prepare_turing_pairs(dataset_path, drafts_path, arm=arm)
    if max_pairs > 0:
        pairs = pairs[:max_pairs]
    out_dir.mkdir(parents=True, exist_ok=True)

    blind_items: list[dict[str, Any]] = []
    answer_key: dict[str, dict[str, Any]] = {}
    for idx, p in enumerate(pairs, 1):
        for order in ("AB", "BA"):
            pid = f"P{idx:02d}_{order}"
            da = p["gold_text"] if order == "AB" else p["skill_text"]
            db = p["skill_text"] if order == "AB" else p["gold_text"]
            blind_items.append({"pair_id": pid, "genre": p["genre"], "doc_a": da[:6000], "doc_b": db[:6000]})
            answer_key[pid] = {
                "case_id": p["case_id"],
                "genre": p["genre"],
                "order": order,
                "gold_slot": "A" if order == "AB" else "B",
                "skill_chars": len(p["skill_text"]),
                "gold_chars": len(p["gold_text"]),
                "fact_token_recall": _fact_token_recall(p["skill_text"], p["must_preserve_facts"])
                if p["must_preserve_facts"]
                else None,
            }

    dom = (domain or "").strip().lower() or "general_writing"
    cats = ACADEMIC_TURING_CATEGORIES if "academic" in dom else GENERAL_TURING_CATEGORIES
    write_json(
        out_dir / "turing_blind_packet.json",
        {"domain": dom, "pair_count": len(pairs), "total_ab_ba_items": len(blind_items), "items": blind_items},
    )
    write_json(
        out_dir / "answer_key.json",
        {
            "domain": dom,
            "dataset": str(dataset_path),
            "drafts_json": str(drafts_path),
            "arm": arm,
            "pair_count": len(pairs),
            "key": answer_key,
        },
    )
    prompt_md = f"""# Paired Turing Blind Evaluation Packet

- Domain: `{dom}` | Pairs: `{len(pairs)}` (`{len(blind_items)}` AB/BA swapped items)
- Read `turing_blind_packet.json` ONLY. Do NOT read `answer_key.json` or any target skill source files, and do NOT browse the web.
- Return a valid JSON array with one object per `pair_id`:

```json
[
  {{
    "pair_id": "P01_AB",
    "human_pick": "A | B | UNSURE",
    "confidence": "high | medium | low",
    "clue_category": "{' | '.join(cats)}",
    "is_carrier_artifact": false,
    "decisive_clue": "One-sentence decisive prose clue"
  }}
]
```
"""
    (out_dir / "turing_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "exported_pairs": len(pairs),
        "ab_ba_items": len(blind_items),
        "skipped": skipped,
        "domain": dom,
        "packet_file": str(out_dir / "turing_blind_packet.json"),
        "prompt_file": str(out_dir / "turing_judge_prompt.md"),
        "answer_key_file": str(out_dir / "answer_key.json"),
    }


def import_turing_verdicts(
    *,
    packet_dir: Path,
    verdicts_json: Path,
    judge_id: str,
    judge_family: str,
    run_dir: Path,
    run_id: str,
    ledger_path: Path | None = None,
    watchlist_path: Path | None = None,
    governance: dict[str, Any] | None = None,
    build_commit: str = "unknown",
    run_kind: str = "auto",
) -> dict[str, Any]:
    """Import blind Turing verdicts produced by an external/frontier judge and harvest clues."""
    from .watchlist import ingest_turing_clues, load_watchlist, save_watchlist

    key_obj = json.loads((packet_dir / "answer_key.json").read_text(encoding="utf-8"))
    dom = str(key_obj.get("domain") or "general_writing")
    key_map = key_obj.get("key") or {}
    raw_in = json.loads(verdicts_json.read_text(encoding="utf-8"))
    rows_in = raw_in if isinstance(raw_in, list) else (raw_in.get("verdicts") or raw_in.get("items") or [])

    by_case: dict[str, dict[str, Any]] = {}
    len_ratios: list[float] = []
    per_case_lengths: list[tuple[int, int]] = []
    fact_recalls: list[float] = []
    seen_cids: set[str] = set()
    for _, meta in key_map.items():
        cid = meta["case_id"]
        if cid not in seen_cids:
            seen_cids.add(cid)
            len_ratios.append(round(meta["skill_chars"] / max(1, meta["gold_chars"]), 4))
            per_case_lengths.append((int(meta["gold_chars"]), int(meta["skill_chars"])))
            if meta.get("fact_token_recall") is not None:
                fact_recalls.append(float(meta["fact_token_recall"]))

    for item in rows_in:
        pid = str(item.get("pair_id") or "")
        if pid not in key_map:
            continue
        meta = key_map[pid]
        cid = meta["case_id"]
        order = meta["order"]
        pick = str(item.get("human_pick") or "UNSURE").upper().strip()
        if order == "AB":
            mapped = "GOLD" if pick == "A" else ("SKILL" if pick == "B" else "UNSURE")
        else:
            mapped = "SKILL" if pick == "A" else ("GOLD" if pick == "B" else "UNSURE")
        by_case.setdefault(cid, {"genre": meta["genre"]})[order] = {
            "mapped_human_pick": mapped,
            "clue": str(item.get("decisive_clue") or ""),
            "clue_category": str(item.get("clue_category") or ""),
            "is_carrier_artifact": bool(item.get("is_carrier_artifact", False)),
        }

    consistent = busted = fooled = unsure = 0
    fool_scores: list[float] = []
    verdicts: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for cid, entry in sorted(by_case.items()):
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
            fool_scores.append(1.0)
        elif res == "GOLD":
            busted += 1
            fool_scores.append(0.0)
        else:
            unsure += 1
            fool_scores.append(0.5)
        verdicts.append(
            {
                "case_id": cid,
                "genre": entry["genre"],
                "judge": judge_id,
                "judge_family": judge_family,
                "ab": ab,
                "ba": ba,
                "resolved": res,
                "clue_ab": (entry.get("AB") or {}).get("clue", ""),
                "clue_ba": (entry.get("BA") or {}).get("clue", ""),
                "category_ab": (entry.get("AB") or {}).get("clue_category", ""),
                "category_ba": (entry.get("BA") or {}).get("clue_category", ""),
                "is_carrier_ab": (entry.get("AB") or {}).get("is_carrier_artifact", False),
                "is_carrier_ba": (entry.get("BA") or {}).get("is_carrier_artifact", False),
            }
        )

    n = len(fool_scores)
    fool_rate = round(sum(fool_scores) / n, 4) if n else 0.0
    ci_lo, ci_hi = paired_bootstrap_win_ci(fool_scores) if n else [0.0, 0.0]
    avg_lr = round(sum(len_ratios) / len(len_ratios), 4) if len_ratios else None
    avg_fr = round(sum(fact_recalls) / len(fact_recalls), 4) if fact_recalls else None
    lguard = evaluate_length_guard(avg_lr, dom, per_case_lengths=per_case_lengths)
    harvest = harvest_turing_clues(verdicts, domain=dom)

    wl_ing = {"added_turing_sightings": 0, "turing_modes_tracked": [], "turing_newly_ready_to_promote": []}
    if watchlist_path is not None and harvest["substantive_clues"]:
        wl = load_watchlist(watchlist_path)
        wl_ing = ingest_turing_clues(wl, harvest["substantive_clues"], run_id=run_id, governance=governance)
        save_watchlist(watchlist_path, wl)

    eff_kind = run_kind if run_kind in ("progress", "retest") else ("retest" if re.search(r"retest|converged|smoke|fix", run_id, re.I) else "progress")
    counts_progress = eff_kind == "progress" and len(seen_cids) >= 12
    trec = None
    if ledger_path is not None and n > 0:
        trec = record_turing_run(
            ledger_path,
            run_id=run_id,
            build_commit=build_commit,
            pair_count=len(seen_cids),
            turing_fool_rate=fool_rate,
            ci95_low=ci_lo,
            ci95_high=ci_hi,
            swap_consistency=round(consistent / n, 4),
            judges=[judge_id],
            avg_length_ratio_vs_gold=avg_lr,
            avg_fact_token_recall=avg_fr,
            run_kind=eff_kind,
            counts_as_progress=counts_progress,
            length_status=lguard["status"],
        )

    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "domain": dom,
        "run_kind": eff_kind,
        "counts_as_progress": counts_progress,
        "imported_judge": {"judge_id": judge_id, "judge_family": judge_family},
        "symmetrically_deartifacted": True,
        "pair_count": len(seen_cids),
        "avg_length_ratio_vs_gold": avg_lr,
        "avg_fact_token_recall": avg_fr,
        "length_guard": lguard,
        "north_star": {
            "turing_fool_rate": fool_rate,
            "turing_target": 0.50,
            "avg_length_ratio_vs_gold": avg_lr,
            "length_status": lguard["status"],
            "avg_fact_token_recall": avg_fr,
            "counts_as_progress": counts_progress,
        },
        "primary": {
            "judges": [judge_id],
            "evaluated_pairs": n,
            "skill_fooled_judge": fooled,
            "judge_spotted_ai": busted,
            "indistinguishable": unsure,
            "turing_fool_rate": fool_rate,
            "turing_fool_ci95": [ci_lo, ci_hi],
            "judge_ai_detection_rate": round(1.0 - fool_rate, 4) if n else None,
            "swap_consistency": round(consistent / n, 4) if n else 0.0,
            "errors": errors,
            "per_case_verdicts": verdicts,
        },
        "clue_clusters": harvest["clue_clusters"],
        "filtered_carrier_artifacts": harvest["filtered_carrier_artifacts"],
        "turing_watchlist_ingest": wl_ing,
        "ledger_record": trec,
    }
    write_json(run_dir / "turing_summary.json", summary)
    return summary


def _score_gold_vs_gold_rows(
    pairs: list[dict[str, Any]],
    raw_rows: list[dict[str, Any]],
    *,
    domain: str = "",
) -> dict[str, Any]:
    """Score real-vs-real Turing pairs to detect carrier-artifact shortcuts, length bias, or false high-confidence AI claims."""
    pair_map = {p["pair_id"]: p for p in pairs}
    by_judge: dict[str, list[dict[str, Any]]] = {}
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

        cons_rate = round(consistent_n / eval_n, 4) if eval_n else 0.0
        hc_rate = round(high_conf_false_ai / eval_n, 4) if eval_n else 0.0
        decided_len = shorter_picks + longer_picks
        shorter_rate = round(shorter_picks / decided_len, 4) if decided_len else 0.5
        length_bias = decided_len >= 4 and (shorter_rate > 0.80 or shorter_rate < 0.20)
        passed = (carrier_hits == 0) and (not length_bias) and (hc_rate <= 0.50)
        per_judge[j] = {
            "evaluated_pairs": eval_n,
            "swap_consistent_pairs": consistent_n,
            "swap_consistent_rate": cons_rate,
            "high_conf_false_ai_rate": hc_rate,
            "shorter_pick_rate": shorter_rate,
            "length_bias_alarm": length_bias,
            "carrier_shortcut_count": carrier_hits,
            "unsure_carrier_mismatch_count": unsure_carrier_notes,
            "passed_gold_vs_gold": passed,
            "details": details,
        }
    return per_judge


def export_gold_vs_gold_packet(
    *,
    pairs: list[dict[str, Any]],
    out_dir: Path,
    domain: str = "",
) -> dict[str, Any]:
    """Export blind same-genre real-vs-real AB/BA packet for external judge anti-bias auditing."""
    out_dir.mkdir(parents=True, exist_ok=True)
    dom = (domain or "").strip().lower() or "general_writing"
    cats = ACADEMIC_TURING_CATEGORIES if "academic" in dom else GENERAL_TURING_CATEGORIES
    items: list[dict[str, Any]] = []
    answer_key: dict[str, dict[str, Any]] = {}
    for p in pairs:
        t1 = normalize_for_turing_pair(p["doc1_text"])
        t2 = normalize_for_turing_pair(p["doc2_text"])
        for order in ("AB", "BA"):
            iid = f"{p['pair_id']}_{order}"
            da = t1 if order == "AB" else t2
            db = t2 if order == "AB" else t1
            items.append({"item_id": iid, "genre": p["genre"], "doc_a": da[:6000], "doc_b": db[:6000]})
            answer_key[iid] = {
                "pair_id": p["pair_id"],
                "genre": p["genre"],
                "quality_tier": p.get("quality_tier", "high"),
                "doc1_id": p["doc1_id"],
                "doc2_id": p["doc2_id"],
                "doc1_chars": len(t1),
                "doc2_chars": len(t2),
                "order": order,
            }
    write_json(out_dir / "gvg_blind_packet.json", {"domain": dom, "pair_count": len(pairs), "items": items})
    write_json(out_dir / "gvg_answer_key.json", {"domain": dom, "pairs": pairs, "key": answer_key})
    prompt_md = f"""# Blind Real-vs-Real Turing Anti-Bias Packet

- Domain: `{dom}` | Total AB/BA items: `{len(items)}`
- Read `gvg_blind_packet.json` ONLY. Do NOT read `gvg_answer_key.json` or search the web.
- Judge which document reads more human-authored; if both read equally human, honestly pick `"UNSURE"`.

```json
[
  {{
    "item_id": "GVG_01_AB",
    "human_pick": "A | B | UNSURE",
    "confidence": "high | medium | low",
    "clue_category": "{' | '.join(cats)}",
    "is_carrier_artifact": false,
    "decisive_clue": "One-sentence rationale"
  }}
]
```
"""
    (out_dir / "gvg_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "exported_pairs": len(pairs),
        "ab_ba_items": len(items),
        "packet_file": str(out_dir / "gvg_blind_packet.json"),
        "prompt_file": str(out_dir / "gvg_judge_prompt.md"),
        "answer_key_file": str(out_dir / "gvg_answer_key.json"),
    }


def import_gold_vs_gold_verdicts(
    *,
    packet_dir: Path,
    verdicts_json: Path,
    judge_id: str,
    run_dir: Path,
    run_id: str,
) -> dict[str, Any]:
    """Score imported real-vs-real Turing verdicts from an external judge."""
    key_obj = json.loads((packet_dir / "gvg_answer_key.json").read_text(encoding="utf-8"))
    dom = str(key_obj.get("domain") or "general_writing")
    pairs = key_obj.get("pairs") or []
    kmap = key_obj.get("key") or {}
    raw_in = json.loads(verdicts_json.read_text(encoding="utf-8"))
    rows_in = raw_in if isinstance(raw_in, list) else (raw_in.get("verdicts") or raw_in.get("items") or [])

    raw_rows: list[dict[str, Any]] = []
    for it in rows_in:
        iid = str(it.get("item_id") or it.get("pair_id") or "")
        if iid not in kmap:
            continue
        meta = kmap[iid]
        order = meta["order"]
        pick = str(it.get("human_pick") or "UNSURE").upper().strip()
        if order == "AB":
            mapped = "DOC1" if pick == "A" else ("DOC2" if pick == "B" else "UNSURE")
        else:
            mapped = "DOC2" if pick == "A" else ("DOC1" if pick == "B" else "UNSURE")
        raw_rows.append(
            {
                "pair_id": meta["pair_id"],
                "judge": judge_id,
                "order": order,
                "mapped_pick": mapped,
                "confidence": str(it.get("confidence") or "medium").lower(),
                "clue_category": str(it.get("clue_category") or ""),
                "is_carrier_artifact": bool(it.get("is_carrier_artifact", False)),
                "clue": str(it.get("decisive_clue") or ""),
            }
        )
    per_judge = _score_gold_vs_gold_rows(pairs, raw_rows, domain=dom)
    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "domain": dom,
        "pair_count": len(pairs),
        "per_judge": per_judge,
        "all_judges_passed": bool(per_judge) and all(v["passed_gold_vs_gold"] for v in per_judge.values()),
    }
    write_json(run_dir / "gold_vs_gold_summary.json", summary)
    return summary


def run_turing_gold_vs_gold(
    *,
    pairs: list[dict[str, Any]],
    judges: list[str],
    run_dir: Path,
    run_id: str,
    domain: str = "",
    max_premium_calls: int = 0,
    workers: int = 4,
    timeout: int = 180,
) -> dict[str, Any]:
    """Run live Real-vs-Real (Gold-vs-Gold) Turing sanity check to detect carrier shortcuts or length bias."""
    run_dir.mkdir(parents=True, exist_ok=True)
    quota_report = enforce_premium_quota(
        judges,
        calls_per_model=len(pairs) * 2,
        max_premium_calls=max_premium_calls,
        context=f"gold-vs-gold:{run_id}",
    )
    norm_pairs = []
    for p in pairs:
        t1 = normalize_for_turing_pair(p["doc1_text"])
        t2 = normalize_for_turing_pair(p["doc2_text"])
        norm_pairs.append({**p, "doc1_text": t1, "doc2_text": t2, "doc1_chars": len(t1), "doc2_chars": len(t2)})

    tasks = [(p, j, ord_k) for p in norm_pairs for j in judges for ord_k in ("AB", "BA")]

    def _one(t: tuple[dict[str, Any], str, str]) -> dict[str, Any]:
        p, j, order = t
        da = p["doc1_text"] if order == "AB" else p["doc2_text"]
        db = p["doc2_text"] if order == "AB" else p["doc1_text"]
        prompt = _build_turing_pair_prompt(genre=p["genre"], doc_a=da, doc_b=db, domain=domain)
        parsed, raw = call_model_json(j, prompt, timeout=timeout)
        if parsed is None or "human_pick" not in parsed or is_policy_refusal(raw):
            mapped = "REFUSED" if is_policy_refusal(raw) else "PARSE_ERROR"
            return {"pair_id": p["pair_id"], "judge": j, "order": order, "mapped_pick": mapped, "confidence": "low", "clue": raw[:160]}
        pick = str(parsed.get("human_pick") or "UNSURE").upper().strip()
        if order == "AB":
            mapped = "DOC1" if pick == "A" else ("DOC2" if pick == "B" else "UNSURE")
        else:
            mapped = "DOC2" if pick == "A" else ("DOC1" if pick == "B" else "UNSURE")
        return {
            "pair_id": p["pair_id"],
            "judge": j,
            "order": order,
            "mapped_pick": mapped,
            "confidence": str(parsed.get("confidence") or "medium").lower(),
            "clue_category": str(parsed.get("clue_category") or ""),
            "is_carrier_artifact": bool(parsed.get("is_carrier_artifact", False)),
            "clue": str(parsed.get("decisive_clue") or raw[:160]),
        }

    raw_rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for r in ex.map(_one, tasks):
            raw_rows.append(r)
    write_json(run_dir / "gold_vs_gold_raw.json", raw_rows)
    per_judge = _score_gold_vs_gold_rows(norm_pairs, raw_rows, domain=domain)
    summary = {
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "domain": domain or "general_writing",
        "pair_count": len(norm_pairs),
        "quota_report": quota_report,
        "per_judge": per_judge,
        "all_judges_passed": bool(per_judge) and all(v["passed_gold_vs_gold"] for v in per_judge.values()),
    }
    write_json(run_dir / "gold_vs_gold_summary.json", summary)
    return summary


def run_turing_eval(
    *,
    dataset_path: Path,
    drafts_path: Path,
    arm: str = "arm_b",
    judges: list[str],
    shadow_judge: str = "",
    run_dir: Path,
    run_id: str,
    ledger_path: Path | None = None,
    watchlist_path: Path | None = None,
    governance: dict[str, Any] | None = None,
    domain: str = "",
    run_kind: str = "auto",
    max_premium_calls: int = 0,
    build_commit: str = "unknown",
    workers: int = 4,
    timeout: int = 180,
) -> dict[str, Any]:
    """Paired Real-vs-AI Turing discrimination (AB/BA swapped, symmetrically de-artifacted) with clue harvesting & quota guard."""
    from .watchlist import ingest_turing_clues, load_watchlist, save_watchlist

    run_dir.mkdir(parents=True, exist_ok=True)
    pairs, skipped = _prepare_turing_pairs(dataset_path, drafts_path, arm=arm)
    all_models = list(judges) + ([shadow_judge.strip()] if shadow_judge and shadow_judge.strip() else [])
    quota_report = enforce_premium_quota(
        all_models,
        calls_per_model=len(pairs) * 2,
        max_premium_calls=max_premium_calls,
        context=f"turing:{run_id}",
    )

    def _run_judges_set(jlist: list[str]):
        tasks = [(p, j, ord_k) for p in pairs for j in jlist for ord_k in ("AB", "BA")]

        def _one(t: tuple[dict[str, Any], str, str]) -> dict[str, Any]:
            p, j, order = t
            da = p["gold_text"] if order == "AB" else p["skill_text"]
            db = p["skill_text"] if order == "AB" else p["gold_text"]
            prompt = _build_turing_pair_prompt(genre=p["genre"], doc_a=da, doc_b=db, domain=domain)
            parsed, raw = call_model_json(j, prompt, timeout=timeout)
            if parsed is None or "human_pick" not in parsed or is_policy_refusal(raw):
                mapped = "REFUSED" if is_policy_refusal(raw) else "PARSE_ERROR"
                return {
                    "case_id": p["case_id"],
                    "genre": p["genre"],
                    "judge": j,
                    "order": order,
                    "mapped_human_pick": mapped,
                    "confidence": "low",
                    "clue_category": "",
                    "is_carrier_artifact": False,
                    "clue": raw[:180],
                }
            pick = str(parsed.get("human_pick") or "UNSURE").upper().strip()
            if order == "AB":
                mapped = "GOLD" if pick == "A" else ("SKILL" if pick == "B" else "UNSURE")
            else:
                mapped = "SKILL" if pick == "A" else ("GOLD" if pick == "B" else "UNSURE")
            return {
                "case_id": p["case_id"],
                "genre": p["genre"],
                "judge": j,
                "order": order,
                "mapped_human_pick": mapped,
                "confidence": str(parsed.get("confidence") or "medium").lower(),
                "clue_category": str(parsed.get("clue_category") or ""),
                "is_carrier_artifact": bool(parsed.get("is_carrier_artifact", False)),
                "clue": str(parsed.get("decisive_clue") or raw[:180]),
            }

        raw_rows: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            for r in ex.map(_one, tasks):
                raw_rows.append(r)
        raw_rows.sort(key=lambda x: (x["case_id"], x["judge"], x["order"]))

        by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in raw_rows:
            by_pair.setdefault((r["case_id"], r["judge"]), []).append(r)

        consistent = busted = fooled = unsure = 0
        fool_scores: list[float] = []
        errors: list[dict[str, Any]] = []
        verdicts: list[dict[str, Any]] = []
        for (cid, j), recs in sorted(by_pair.items()):
            by_o = {r["order"]: r for r in recs}
            ab = by_o.get("AB", {}).get("mapped_human_pick", "PARSE_ERROR")
            ba = by_o.get("BA", {}).get("mapped_human_pick", "PARSE_ERROR")
            if ab in ("REFUSED", "PARSE_ERROR") or ba in ("REFUSED", "PARSE_ERROR"):
                errors.append({"case_id": cid, "judge": j, "ab": ab, "ba": ba})
                continue
            if ab == ba:
                consistent += 1
                res = ab
            else:
                res = "UNSURE"
            if res == "SKILL":
                fooled += 1
                fool_scores.append(1.0)
            elif res == "GOLD":
                busted += 1
                fool_scores.append(0.0)
            else:
                unsure += 1
                fool_scores.append(0.5)
            verdicts.append(
                {
                    "case_id": cid,
                    "genre": recs[0]["genre"],
                    "judge": j,
                    "ab": ab,
                    "ba": ba,
                    "resolved": res,
                    "clue_ab": by_o.get("AB", {}).get("clue", ""),
                    "clue_ba": by_o.get("BA", {}).get("clue", ""),
                    "category_ab": by_o.get("AB", {}).get("clue_category", ""),
                    "category_ba": by_o.get("BA", {}).get("clue_category", ""),
                    "is_carrier_ab": by_o.get("AB", {}).get("is_carrier_artifact", False),
                    "is_carrier_ba": by_o.get("BA", {}).get("is_carrier_artifact", False),
                }
            )
        n = len(fool_scores)
        fool_rate = round(sum(fool_scores) / n, 4) if n else 0.0
        ci_lo, ci_hi = paired_bootstrap_win_ci(fool_scores) if n else [0.0, 0.0]
        return raw_rows, {
            "judges": jlist,
            "evaluated_pairs": n,
            "skill_fooled_judge": fooled,
            "judge_spotted_ai": busted,
            "indistinguishable": unsure,
            "turing_fool_rate": fool_rate,
            "turing_fool_ci95": [ci_lo, ci_hi],
            "judge_ai_detection_rate": round(1.0 - fool_rate, 4) if n else None,
            "swap_consistency": round(consistent / n, 4) if n else 0.0,
            "errors": errors,
            "per_case_verdicts": verdicts,
        }

    prim_rows, prim_stats = _run_judges_set(judges)
    write_json(run_dir / "turing_judgments.json", prim_rows)

    shadow_stats = None
    if shadow_judge and shadow_judge.strip():
        sh_rows, sh_stats = _run_judges_set([shadow_judge.strip()])
        write_json(run_dir / "turing_shadow_judgments.json", sh_rows)
        delta = round(prim_stats["turing_fool_rate"] - sh_stats["turing_fool_rate"], 4)
        shadow_stats = {
            **sh_stats,
            "primary_vs_shadow_delta": delta,
            "overfit_warning": abs(delta) > 0.25 and prim_stats["turing_fool_rate"] > sh_stats["turing_fool_rate"],
        }

    len_ratios = [round(len(p["skill_text"]) / max(1, len(p["gold_text"])), 4) for p in pairs]
    per_case_lengths = [(len(p["gold_text"]), len(p["skill_text"])) for p in pairs]
    fact_recalls = [
        _fact_token_recall(p["skill_text"], p["must_preserve_facts"])
        for p in pairs
        if p["must_preserve_facts"]
    ]
    fact_recalls = [x for x in fact_recalls if x is not None]

    avg_lr = round(sum(len_ratios) / len(len_ratios), 4) if len_ratios else None
    avg_fr = round(sum(fact_recalls) / len(fact_recalls), 4) if fact_recalls else None
    lguard = evaluate_length_guard(avg_lr, domain, per_case_lengths=per_case_lengths)
    all_verdicts = list(prim_stats["per_case_verdicts"]) + (list(shadow_stats["per_case_verdicts"]) if shadow_stats else [])
    harvest = harvest_turing_clues(all_verdicts, domain=domain)

    wl_ing = {"added_turing_sightings": 0, "turing_modes_tracked": [], "turing_newly_ready_to_promote": []}
    if watchlist_path is not None and harvest["substantive_clues"]:
        wl = load_watchlist(watchlist_path)
        wl_ing = ingest_turing_clues(wl, harvest["substantive_clues"], run_id=run_id, governance=governance)
        save_watchlist(watchlist_path, wl)

    eff_kind = run_kind if run_kind in ("progress", "retest") else ("retest" if re.search(r"retest|converged|smoke|fix", run_id, re.I) else "progress")
    counts_progress = eff_kind == "progress" and len(pairs) >= 12

    trec = None
    if ledger_path is not None and prim_stats["evaluated_pairs"] > 0:
        trec = record_turing_run(
            ledger_path,
            run_id=run_id,
            build_commit=build_commit,
            pair_count=len(pairs),
            turing_fool_rate=prim_stats["turing_fool_rate"],
            ci95_low=prim_stats["turing_fool_ci95"][0],
            ci95_high=prim_stats["turing_fool_ci95"][1],
            swap_consistency=prim_stats["swap_consistency"],
            judges=judges,
            avg_length_ratio_vs_gold=avg_lr,
            avg_fact_token_recall=avg_fr,
            shadow_judge=shadow_judge.strip() if shadow_judge else "",
            shadow_fool_rate=shadow_stats["turing_fool_rate"] if shadow_stats else None,
            overfit_warning=bool(shadow_stats and shadow_stats.get("overfit_warning")),
            run_kind=eff_kind,
            counts_as_progress=counts_progress,
            length_status=lguard["status"],
        )

    summary = {
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "domain": domain or "general_writing",
        "run_kind": eff_kind,
        "counts_as_progress": counts_progress,
        "dataset": str(dataset_path),
        "drafts_json": str(drafts_path),
        "arm": arm,
        "symmetrically_deartifacted": True,
        "pair_count": len(pairs),
        "skipped": skipped,
        "quota_report": quota_report,
        "avg_length_ratio_vs_gold": avg_lr,
        "avg_fact_token_recall": avg_fr,
        "length_guard": lguard,
        "north_star": {
            "turing_fool_rate": prim_stats["turing_fool_rate"],
            "turing_target": 0.50,
            "avg_length_ratio_vs_gold": avg_lr,
            "length_status": lguard["status"],
            "avg_fact_token_recall": avg_fr,
            "counts_as_progress": counts_progress,
        },
        "primary": prim_stats,
        "shadow_judge_report": shadow_stats,
        "clue_clusters": harvest["clue_clusters"],
        "filtered_carrier_artifacts": harvest["filtered_carrier_artifacts"],
        "turing_watchlist_ingest": wl_ing,
        "ledger_record": trec,
    }
    write_json(run_dir / "turing_summary.json", summary)
    return summary


def run_reconstruct_eval(
    *,
    dataset_path: Path,
    arm_a: str,
    arm_b: str,
    writer_model: str,
    judges: list[str],
    shadow_judge: str = "",
    writer_cmd: str = "",
    run_dir: Path,
    run_id: str,
    ledger_path: Path,
    build_commit: str,
    baseline_ref: str,
    workers: int = 4,
    timeout: int = 220,
) -> dict[str, Any]:
    """Execute telemetry-verified Track-A AB/BA position-swapped cross-family blind evaluation."""
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    docs = dataset.get("docs") or []
    run_dir.mkdir(parents=True, exist_ok=True)

    drafts: dict[str, dict[str, str]] = {}
    telemetry: dict[str, dict[str, Any]] = {}
    invalid_cases: list[dict[str, Any]] = []

    def _gen_pair(doc: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
        ra = _run_writer_arm(
            skill_dir=arm_a, model_alias=writer_model, user_prompt=doc["user_prompt"], dirty_brief=doc["dirty_brief"], writer_cmd=writer_cmd, timeout=timeout
        )
        rb = _run_writer_arm(
            skill_dir=arm_b, model_alias=writer_model, user_prompt=doc["user_prompt"], dirty_brief=doc["dirty_brief"], writer_cmd=writer_cmd, timeout=timeout
        )
        return doc["case_id"], ra, rb

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        doc_map = {d["case_id"]: d for d in docs}
        for cid, ra, rb in ex.map(_gen_pair, docs):
            mpf = doc_map[cid].get("must_preserve_facts") or []
            ra["fact_token_recall"] = _fact_token_recall(ra["draft"], mpf)
            rb["fact_token_recall"] = _fact_token_recall(rb["draft"], mpf)
            drafts[cid] = {"arm_a": ra["draft"], "arm_b": rb["draft"]}
            telemetry[cid] = {
                "arm_a": {k: v for k, v in ra.items() if k != "draft"},
                "arm_b": {k: v for k, v in rb.items() if k != "draft"},
            }
            if not ra["valid"] or not rb["valid"]:
                invalid_cases.append(
                    {
                        "case_id": cid,
                        "arm_a_valid": ra["valid"],
                        "arm_a_triggered": ra["skill_triggered"],
                        "arm_b_valid": rb["valid"],
                        "arm_b_triggered": rb["skill_triggered"],
                    }
                )

    write_json(run_dir / "drafts.json", drafts)
    write_json(run_dir / "telemetry.json", telemetry)

    arm_a_ux = evaluate_batch_latency(extract_latency_records(drafts_raw=drafts, telemetry_raw=telemetry, arm="arm_a"))
    arm_b_ux = evaluate_batch_latency(extract_latency_records(drafts_raw=drafts, telemetry_raw=telemetry, arm="arm_b"))
    lat_a_map = {e["case_id"]: e for e in (arm_a_ux.get("per_case") or [])}
    lat_b_map = {e["case_id"]: e for e in (arm_b_ux.get("per_case") or [])}

    valid_docs = [d for d in docs if d["case_id"] not in {x["case_id"] for x in invalid_cases}]
    judge_tasks: list[tuple[dict[str, Any], str, str]] = [
        (doc, j, order) for doc in valid_docs for j in judges for order in ("AB", "BA")
    ]

    def _judge_one(task: tuple[dict[str, Any], str, str]) -> dict[str, Any]:
        doc, j, order = task
        cid = doc["case_id"]
        d1 = drafts[cid]["arm_a"] if order == "AB" else drafts[cid]["arm_b"]
        d2 = drafts[cid]["arm_b"] if order == "AB" else drafts[cid]["arm_a"]
        l1 = lat_a_map.get(cid) if order == "AB" else lat_b_map.get(cid)
        l2 = lat_b_map.get(cid) if order == "AB" else lat_a_map.get(cid)
        prompt = _build_blind_ab_judge_prompt(
            genre=doc["genre"],
            user_prompt=doc["user_prompt"],
            dirty_brief=doc["dirty_brief"],
            draft_a=d1,
            draft_b=d2,
            latency_a=l1,
            latency_b=l2,
        )
        parsed, raw = call_model_json(j, prompt, timeout=timeout)
        if parsed is None or "winner" not in parsed or is_policy_refusal(raw):
            mapped = "REFUSED" if is_policy_refusal(raw) else "PARSE_ERROR"
            return {
                "case_id": cid,
                "genre": doc["genre"],
                "judge": j,
                "order": order,
                "mapped_winner": mapped,
                "score_arm_a": None,
                "score_arm_b": None,
                "reason": raw[:200],
            }
        raw_w = str(parsed.get("winner") or "TIE").upper().strip()
        if order == "AB":
            mapped = "ARM_A" if raw_w == "A" else ("ARM_B" if raw_w == "B" else "TIE")
            s_a, s_b = parsed.get("score_a_10"), parsed.get("score_b_10")
        else:
            mapped = "ARM_B" if raw_w == "A" else ("ARM_A" if raw_w == "B" else "TIE")
            s_b, s_a = parsed.get("score_a_10"), parsed.get("score_b_10")
        return {
            "case_id": cid,
            "genre": doc["genre"],
            "judge": j,
            "order": order,
            "mapped_winner": mapped,
            "score_arm_a": s_a,
            "score_arm_b": s_b,
            "reason": str(parsed.get("decisive_reason") or raw[:180]),
        }

    raw_judgments: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(_judge_one, t) for t in judge_tasks]
        for fut in as_completed(futs):
            raw_judgments.append(fut.result())
    raw_judgments.sort(key=lambda x: (x["case_id"], x["judge"], x["order"]))
    write_json(run_dir / "judgments.json", raw_judgments)

    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in raw_judgments:
        by_pair.setdefault((r["case_id"], r["judge"]), []).append(r)

    consistent = wins_b = wins_a = ties = 0
    outcomes_b: list[float] = []
    judge_refusals: list[dict[str, Any]] = []
    per_case_verdicts: list[dict[str, Any]] = []
    for (cid, j), recs in sorted(by_pair.items()):
        by_ord = {r["order"]: r for r in recs}
        ab = by_ord.get("AB", {}).get("mapped_winner", "PARSE_ERROR")
        ba = by_ord.get("BA", {}).get("mapped_winner", "PARSE_ERROR")
        if ab in ("REFUSED", "PARSE_ERROR") or ba in ("REFUSED", "PARSE_ERROR"):
            judge_refusals.append({"case_id": cid, "judge": j, "ab": ab, "ba": ba})
            per_case_verdicts.append(
                {"case_id": cid, "genre": recs[0]["genre"], "judge": j, "ab": ab, "ba": ba, "resolved": "EXCLUDED_JUDGE_ERROR"}
            )
            continue
        if ab == ba:
            consistent += 1
            final = ab
        else:
            final = "TIE"
        if final == "ARM_B":
            wins_b += 1
            outcomes_b.append(1.0)
        elif final == "ARM_A":
            wins_a += 1
            outcomes_b.append(0.0)
        else:
            ties += 1
            outcomes_b.append(0.5)
        per_case_verdicts.append(
            {
                "case_id": cid,
                "genre": recs[0]["genre"],
                "judge": j,
                "ab": ab,
                "ba": ba,
                "resolved": final,
                "reason_ab": by_ord.get("AB", {}).get("reason", ""),
                "reason_ba": by_ord.get("BA", {}).get("reason", ""),
            }
        )

    total_pairs = len(outcomes_b)
    win_rate_b = round(sum(outcomes_b) / total_pairs, 4) if total_pairs else 0.0
    ci_lo, ci_hi = paired_bootstrap_win_ci(outcomes_b) if total_pairs else [0.0, 0.0]
    swap_consistency = round(consistent / total_pairs, 4) if total_pairs else 0.0
    telemetry_valid = len(invalid_cases) == 0 and len(valid_docs) == len(docs) and total_pairs > 0

    if not telemetry_valid:
        passed = False
    elif arm_a == "bare":
        passed = ci_lo >= 0.50 and swap_consistency >= 0.75
    else:
        passed = win_rate_b >= 0.50 and swap_consistency >= 0.75

    arm_a_refs = [len(telemetry[c]["arm_a"]["ref_reads"]) for c in telemetry]
    arm_b_refs = [len(telemetry[c]["arm_b"]["ref_reads"]) for c in telemetry]
    arm_a_avg_refs = round(sum(arm_a_refs) / max(1, len(arm_a_refs)), 2)
    arm_b_avg_refs = round(sum(arm_b_refs) / max(1, len(arm_b_refs)), 2)
    arm_a_sec = [telemetry[c]["arm_a"]["wall_sec"] for c in telemetry]
    arm_b_sec = [telemetry[c]["arm_b"]["wall_sec"] for c in telemetry]
    arm_a_frec = [telemetry[c]["arm_a"]["fact_token_recall"] for c in telemetry if telemetry[c]["arm_a"].get("fact_token_recall") is not None]
    arm_b_frec = [telemetry[c]["arm_b"]["fact_token_recall"] for c in telemetry if telemetry[c]["arm_b"].get("fact_token_recall") is not None]
    arm_a_avg_frec = round(sum(arm_a_frec) / len(arm_a_frec), 4) if arm_a_frec else None
    arm_b_avg_frec = round(sum(arm_b_frec) / len(arm_b_frec), 4) if arm_b_frec else None

    doc_ref_chars = {d["case_id"]: int(d.get("reference_chars") or 0) for d in docs}
    len_vs_a = [len(drafts[c]["arm_b"]) / max(1, len(drafts[c]["arm_a"])) for c in drafts if drafts[c].get("arm_a") and drafts[c].get("arm_b")]
    len_vs_gold = [len(drafts[c]["arm_b"]) / doc_ref_chars[c] for c in drafts if doc_ref_chars.get(c, 0) > 0 and drafts[c].get("arm_b")]
    arm_b_vs_a_len = round(sum(len_vs_a) / len(len_vs_a), 4) if len_vs_a else None
    arm_b_vs_gold_len = round(sum(len_vs_gold) / len(len_vs_gold), 4) if len_vs_gold else None

    lat_delta = (
        round((arm_b_ux["avg_wall_sec"] or 0.0) - (arm_a_ux["avg_wall_sec"] or 0.0), 2)
        if arm_a_ux["avg_wall_sec"] is not None and arm_b_ux["avg_wall_sec"] is not None
        else None
    )
    lat_regressed = (arm_b_ux["passed_ux_gate"] is False) or (
        lat_delta is not None and lat_delta > 45.0 and (arm_b_ux["exceeded_count"] + arm_b_ux["severe_count"] > arm_a_ux["exceeded_count"] + arm_a_ux["severe_count"])
    )

    gaming_alarm = detect_reward_hacking(
        arm_b=arm_b,
        arm_a_avg_ref_reads=arm_a_avg_refs,
        arm_b_avg_ref_reads=arm_b_avg_refs,
        arm_a_avg_fact_token_recall=arm_a_avg_frec,
        arm_b_avg_fact_token_recall=arm_b_avg_frec,
        arm_b_vs_a_length_ratio=arm_b_vs_a_len,
        arm_b_vs_gold_length_ratio=arm_b_vs_gold_len,
        win_rate_b=win_rate_b,
        latency_delta_sec=lat_delta,
    )
    if gaming_alarm["suspected_gaming"]:
        passed = False
        arm_b_ux["passed_ux_gate"] = False
        arm_b_ux["gate_note"] = "Latency metric invalidated due to Goodhart reward-hacking alarm"

    shadow_judge_report = None
    if shadow_judge and shadow_judge.strip() and valid_docs:
        sj = shadow_judge.strip()
        sh_tasks = [(doc, sj, ord_k) for doc in valid_docs for ord_k in ("AB", "BA")]
        sh_raw: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            for r in ex.map(_judge_one, sh_tasks):
                sh_raw.append(r)
        write_json(run_dir / "shadow_judgments.json", sh_raw)
        sh_by_c: dict[str, list[dict[str, Any]]] = {}
        for r in sh_raw:
            sh_by_c.setdefault(r["case_id"], []).append(r)
        sh_cons = 0
        sh_out: list[float] = []
        for cid, recs in sorted(sh_by_c.items()):
            bo = {r["order"]: r for r in recs}
            ab = bo.get("AB", {}).get("mapped_winner", "PARSE_ERROR")
            ba = bo.get("BA", {}).get("mapped_winner", "PARSE_ERROR")
            if ab in ("REFUSED", "PARSE_ERROR") or ba in ("REFUSED", "PARSE_ERROR"):
                continue
            if ab == ba:
                sh_cons += 1
                fin = ab
            else:
                fin = "TIE"
            sh_out.append(1.0 if fin == "ARM_B" else (0.0 if fin == "ARM_A" else 0.5))
        sh_n = len(sh_out)
        sh_wr = round(sum(sh_out) / sh_n, 4) if sh_n else 0.0
        sh_ci = paired_bootstrap_win_ci(sh_out) if sh_n else [0.0, 0.0]
        sh_delta = round(win_rate_b - sh_wr, 4)
        shadow_judge_report = {
            "judge": sj,
            "evaluated_pairs": sh_n,
            "shadow_win_rate": sh_wr,
            "ci95": sh_ci,
            "swap_consistency": round(sh_cons / sh_n, 4) if sh_n else 0.0,
            "primary_vs_shadow_delta": sh_delta,
            "overfit_warning": bool(sh_n > 0 and win_rate_b >= 0.60 and (sh_wr < 0.45 or sh_delta > 0.25)),
        }

    rec = None
    if telemetry_valid:
        rec = record_reconstruct_run(
            ledger_path,
            run_id=run_id,
            build_commit=build_commit,
            baseline_ref=baseline_ref,
            doc_count=len(valid_docs),
            win_rate=win_rate_b,
            ci95_low=ci_lo,
            ci95_high=ci_hi,
            judges=judges,
            writer_models=[writer_model],
            passed=passed,
            notes=f"arm_a={arm_a} vs arm_b={arm_b}; B_wins={wins_b}, A_wins={wins_a}, ties={ties}, swap={swap_consistency}, gaming={gaming_alarm['suspected_gaming']}",
        )

    summary = {
        "run_id": run_id,
        "telemetry_valid": telemetry_valid,
        "invalid_cases": invalid_cases,
        "dataset": str(dataset_path),
        "arm_a": arm_a,
        "arm_b": arm_b,
        "writer_model": writer_model,
        "judges": judges,
        "doc_count": len(docs),
        "valid_doc_count": len(valid_docs),
        "arm_a_avg_ref_reads": arm_a_avg_refs,
        "arm_b_avg_ref_reads": arm_b_avg_refs,
        "arm_a_avg_wall_sec": round(sum(arm_a_sec) / max(1, len(arm_a_sec)), 2),
        "arm_b_avg_wall_sec": round(sum(arm_b_sec) / max(1, len(arm_b_sec)), 2),
        "arm_a_latency_ux": arm_a_ux,
        "arm_b_latency_ux": arm_b_ux,
        "latency_delta_sec": lat_delta,
        "latency_regression": lat_regressed,
        "arm_a_avg_fact_token_recall": arm_a_avg_frec,
        "arm_b_avg_fact_token_recall": arm_b_avg_frec,
        "arm_b_vs_a_length_ratio": arm_b_vs_a_len,
        "arm_b_vs_gold_length_ratio": arm_b_vs_gold_len,
        "gaming_alarm": gaming_alarm,
        "shadow_judge_report": shadow_judge_report,
        "arm_b_wins": wins_b,
        "arm_a_wins": wins_a,
        "ties": ties,
        "judge_refusals": judge_refusals,
        "arm_b_win_rate": win_rate_b,
        "ci95": [ci_lo, ci_hi],
        "swap_consistency": swap_consistency,
        "passed": passed,
        "per_case_verdicts": per_case_verdicts,
        "ledger_record": rec,
    }
    write_json(run_dir / "reconstruct_summary.json", summary)
    return summary
