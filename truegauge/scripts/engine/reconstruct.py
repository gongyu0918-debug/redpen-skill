"""Offline external ground-truth anchor: blind extract/draft/AB/Turing/Gold-vs-Gold packets & Goodhart guards (zero APIs)."""
from __future__ import annotations

import json
from pathlib import Path
import random
import re
from typing import Any

from .calibrator import _is_cjk_heavy, strip_web_chrome
from .common import append_jsonl, infer_family_from_judge_id, load_json_rows_tolerant, load_jsonl, utc_now_iso, write_json

_FACT_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?%?")
_TURING_META_LINE_RE = re.compile(
    r"^(?:Document\s*ID|Ref(?:erence)?\s*No\.?|Published|Updated|Date|Author|Source|File\s*No\.?)\s*[:：]",
    re.I,
)
_TURING_FOOTER_RE = re.compile(
    r"^(?:Attachments?\s*[:：]|CC\s*[:：]|Distribution\s*[:：]|Printed\s+on\s*[:：]|End\s+of\s+Document)",
    re.I,
)
_CARRIER_ARTIFACT_RE = re.compile(
    r"(?:markdown|```|\*\*|__|\bhtml\b|web\s*chrome|navigation\s*bar|footer\s*artifact|breadcrumb|"
    r"格式标记|网页外壳|排版外壳|星号加粗|版记残片|落款日期|文号格式)",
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


def _fact_token_recall(draft: str, must_preserve_facts: list[str]) -> float | None:
    """Measure retention of critical numbers/percentages/named facts from the source brief."""
    if not must_preserve_facts:
        return None
    tokens: list[str] = []
    for f in must_preserve_facts:
        nums = _FACT_TOKEN_RE.findall(str(f))
        if nums:
            tokens.extend(nums)
        else:
            s = str(f).strip()
            if len(s) >= 2:
                tokens.append(s[:14])
    uniq = list(dict.fromkeys(tokens))
    if not uniq:
        return None
    hits = sum(1 for tok in uniq if tok in draft)
    return round(hits / len(uniq), 4)


def normalize_for_turing_pair(text: str) -> str:
    """Symmetrically de-artifact both human originals and AI drafts into plain prose before paired Turing comparison."""
    cleaned = strip_web_chrome(text or "")
    lines: list[str] = []
    for raw in cleaned.splitlines():
        s = raw.strip()
        if not s:
            continue
        if _TURING_META_LINE_RE.match(s):
            continue
        if _TURING_FOOTER_RE.match(s):
            break
        s = re.sub(r"^#{1,6}\s+", "", s)
        s = re.sub(r"^\s*[-*•]\s+", "", s)
        s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
        s = re.sub(r"__(.+?)__", r"\1", s)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
        if s:
            lines.append(s)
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
    short_ratios: list[float] = []
    long_ratios: list[float] = []
    for gold_c, skill_c in per_case_lengths or []:
        if gold_c <= 0:
            continue
        r = skill_c / gold_c
        if gold_c < 800:
            short_ratios.append(r)
        elif gold_c >= 2500:
            long_ratios.append(r)
    avg_short = round(sum(short_ratios) / len(short_ratios), 4) if short_ratios else None
    avg_long = round(sum(long_ratios) / len(long_ratios), 4) if long_ratios else None
    if avg_short is not None and avg_long is not None and avg_short >= 1.30 and avg_long <= 0.80:
        conv_alarm = True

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
        flag = f"CONVERGENCE_TO_MIDDLE_BIAS: short_ratio={avg_short} (>=1.30) while long_ratio={avg_long} (<=0.80)"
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
    arm_a_avg_ref_reads: float,
    arm_b_avg_ref_reads: float,
    arm_a_avg_fact_token_recall: float | None,
    arm_b_avg_fact_token_recall: float | None,
    arm_b_vs_a_length_ratio: float | None,
    arm_b_vs_gold_length_ratio: float | None,
    win_rate_b: float,
    latency_delta_sec: float | None,
) -> dict[str, Any]:
    """Detect Goodhart reward-hacking (rule chilling shrinkage, reference skipping, fact loss)."""
    flags: list[str] = []
    if arm_b != "bare" and arm_a_avg_ref_reads > 0 and arm_b_avg_ref_reads == 0:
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


def _resolve_priv_file(packet_dir: Path, filename: str) -> Path:
    priv = packet_dir / "private" / filename
    if priv.is_file():
        return priv
    return packet_dir / filename


def export_extract_packet(doc_specs: list[dict[str, str]], *, out_dir: Path) -> dict[str, Any]:
    """Export unmodified source documents into blind/ with metadata isolated in private/."""
    blind_dir = out_dir / "blind"
    priv_dir = out_dir / "private"
    blind_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)
    source_docs: list[dict[str, Any]] = []
    meta_map: dict[str, dict[str, Any]] = {}
    for idx, spec in enumerate(doc_specs, 1):
        p = Path(spec["text_file"]).expanduser().resolve()
        raw = strip_web_chrome(p.read_text(encoding="utf-8")).strip()
        genre = spec.get("genre") or "document"
        cid = spec.get("case_id") or f"REC_{idx:02d}"
        source_docs.append({"case_id": cid, "genre": genre, "text": raw[:6000]})
        meta_map[cid] = {
            "case_id": cid,
            "genre": genre,
            "source_file": str(p),
            "reference_chars": len(raw),
        }
    write_json(blind_dir / "extract_source_packet.json", {"doc_count": len(source_docs), "docs": source_docs})
    write_json(priv_dir / "extract_meta.json", {"docs": meta_map})
    prompt_md = f"""# TrueGauge Dirty-Brief Extraction Packet (Host Subagent)

- Source documents: `{len(source_docs)}`
- Read `extract_source_packet.json` and reverse-engineer each document into structure-free, messy factual working notes so a writer can reconstruct it from scratch without seeing the original.
- **Rules**:
  1. Preserve every real number, date, entity name, constraint, and core objective.
  2. Never copy headings, section order, or polished phrasing from the original — scramble bullet order into plain fragmented notes.
  3. Provide one natural one-sentence drafting instruction (`user_prompt`) and list key verifiable facts/numbers in `must_preserve_facts`.
- **Output**: Write a valid JSON array to `extracted_briefs.json` (or output ONLY the JSON array directly if read-only):

```json
[
  {{
    "case_id": "REC_01",
    "user_prompt": "One natural drafting instruction",
    "dirty_brief": "Scrambled raw factual notes",
    "must_preserve_facts": ["key fact or number 1", "key fact or number 2"]
  }}
]
```
"""
    (blind_dir / "extract_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "exported_docs": len(source_docs),
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "extract_source_packet.json"),
        "prompt_file": str(blind_dir / "extract_prompt.md"),
        "meta_file": str(priv_dir / "extract_meta.json"),
    }


def import_extracted_briefs(
    *,
    packet_dir: Path,
    briefs_json: Path,
    out_path: Path,
    extractor_id: str = "host_model",
) -> dict[str, Any]:
    """Assemble standard reconstruction holdout dataset from host-extracted dirty briefs."""
    meta_obj = json.loads(_resolve_priv_file(packet_dir, "extract_meta.json").read_text(encoding="utf-8"))
    meta_map = meta_obj.get("docs") or {}
    rows_in = load_json_rows_tolerant(briefs_json)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows_in:
        cid = str(row.get("case_id") or "")
        if cid not in meta_map or cid in seen or not row.get("dirty_brief"):
            continue
        seen.add(cid)
        m = meta_map[cid]
        items.append(
            {
                "case_id": cid,
                "genre": m["genre"],
                "source_file": m["source_file"],
                "user_prompt": str(row.get("user_prompt") or f"Draft a {m['genre']} from these notes:"),
                "dirty_brief": str(row["dirty_brief"]),
                "must_preserve_facts": list(row.get("must_preserve_facts") or []),
                "reference_chars": int(m["reference_chars"]),
            }
        )
    items.sort(key=lambda x: x["case_id"])
    dataset = {
        "schema_version": "1.0",
        "created_at": utc_now_iso(),
        "extractor_model": extractor_id,
        "doc_count": len(items),
        "docs": items,
    }
    write_json(out_path, dataset)
    return {"dataset_file": str(out_path), "extracted": len(items), "expected": len(meta_map)}


def export_draft_packet(*, dataset_path: Path, out_dir: Path) -> dict[str, Any]:
    """Export blind drafting briefs (without original reference texts) so host writer subagents draft arm_a / arm_b."""
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    docs = dataset.get("docs") or []
    out_dir.mkdir(parents=True, exist_ok=True)
    briefs = [
        {
            "case_id": d["case_id"],
            "genre": d.get("genre") or "document",
            "user_prompt": d.get("user_prompt") or "",
            "dirty_brief": d.get("dirty_brief") or "",
        }
        for d in docs
    ]
    write_json(out_dir / "draft_briefs_packet.json", {"doc_count": len(briefs), "briefs": briefs})
    prompt_md = f"""# TrueGauge Blind Reconstruction Drafting Packet (Host Writer Subagent)

- Cases: `{len(briefs)}`
- Read `draft_briefs_packet.json`. Draft one complete, publication-ready document per `case_id` using ONLY the given `user_prompt` and `dirty_brief` (plus the target skill's `SKILL.md` & `references/` if you are drafting a skill arm; do NOT read any external original documents or search the web).
- **Output**: Write a JSON array to `arm_<name>_drafts.json` (or print ONLY the JSON array if read-only):

```json
[
  {{
    "case_id": "REC_01",
    "draft": "Complete finished document text...",
    "skill_triggered": true,
    "ref_reads": ["SKILL.md", "references/example.md"],
    "wall_sec": 18.5
  }}
]
```
"""
    (out_dir / "draft_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "exported_briefs": len(briefs),
        "packet_file": str(out_dir / "draft_briefs_packet.json"),
        "prompt_file": str(out_dir / "draft_prompt.md"),
    }


def _load_arm_drafts_map(path: Path) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    raw_txt = path.read_text(encoding="utf-8").strip()
    try:
        parsed = json.loads(raw_txt)
        if isinstance(parsed, dict) and all(isinstance(v, str) for v in parsed.values()):
            return dict(parsed), {k: {"chars": len(v)} for k, v in parsed.items()}
    except json.JSONDecodeError:
        pass
    rows = load_json_rows_tolerant(path)
    drafts_map: dict[str, str] = {}
    tel_map: dict[str, dict[str, Any]] = {}
    for r in rows:
        cid = str(r.get("case_id") or "")
        txt = str(r.get("draft") or r.get("text") or "").strip()
        if not cid or not txt:
            continue
        drafts_map[cid] = txt
        tel_map[cid] = {
            "chars": len(txt),
            "wall_sec": r.get("wall_sec"),
            "skill_triggered": r.get("skill_triggered"),
            "ref_reads": r.get("ref_reads") if isinstance(r.get("ref_reads"), list) else None,
        }
    return drafts_map, tel_map


def import_drafts_bundle(
    *,
    arm_a_json: Path | None,
    arm_b_json: Path,
    out_path: Path,
) -> dict[str, Any]:
    """Merge host-generated arm_a (optional) and arm_b drafts into standard drafts.json + telemetry.json."""
    b_map, b_tel = _load_arm_drafts_map(arm_b_json)
    a_map: dict[str, str] = {}
    a_tel: dict[str, dict[str, Any]] = {}
    if arm_a_json is not None and arm_a_json.is_file():
        a_map, a_tel = _load_arm_drafts_map(arm_a_json)

    cids = sorted(set(b_map) | set(a_map))
    drafts_out: dict[str, dict[str, str]] = {}
    tel_out: dict[str, dict[str, Any]] = {}
    for cid in cids:
        entry: dict[str, str] = {}
        t_entry: dict[str, Any] = {}
        if cid in a_map:
            entry["arm_a"] = a_map[cid]
            t_entry["arm_a"] = a_tel.get(cid, {"chars": len(a_map[cid])})
        if cid in b_map:
            entry["arm_b"] = b_map[cid]
            t_entry["arm_b"] = b_tel.get(cid, {"chars": len(b_map[cid])})
        drafts_out[cid] = entry
        tel_out[cid] = t_entry

    write_json(out_path, drafts_out)
    tel_path = out_path.parent / "telemetry.json"
    write_json(tel_path, tel_out)
    return {
        "drafts_file": str(out_path),
        "telemetry_file": str(tel_path),
        "cases": len(drafts_out),
        "has_arm_a": bool(a_map),
        "has_arm_b": bool(b_map),
    }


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
    """Export symmetrically de-artifacted blind AB/BA packet for host-harness Turing judging."""
    pairs, skipped = _prepare_turing_pairs(dataset_path, drafts_path, arm=arm)
    if max_pairs > 0:
        pairs = pairs[:max_pairs]
    blind_dir = out_dir / "blind"
    priv_dir = out_dir / "private"
    blind_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)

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
    is_ac = "academic" in dom
    cats = ACADEMIC_TURING_CATEGORIES if is_ac else GENERAL_TURING_CATEGORIES
    write_json(
        blind_dir / "turing_blind_packet.json",
        {"domain": dom, "pair_count": len(pairs), "total_ab_ba_items": len(blind_items), "items": blind_items},
    )
    write_json(
        priv_dir / "answer_key.json",
        {
            "domain": dom,
            "dataset": str(dataset_path),
            "drafts_json": str(drafts_path),
            "arm": arm,
            "pair_count": len(pairs),
            "key": answer_key,
        },
    )
    extra_rule = (
        "\n- **Anti-plagiarism protection**: Legitimate paraphrasing for originality and thorough argument unfolding are expected in academic papers — never penalize rewording alone; focus on AI discourse fingerprints and unsupported claims."
        if is_ac
        else ""
    )
    prompt_md = f"""# TrueGauge Paired Turing Blind Evaluation Packet (Host Reviewer)

- Domain: `{dom}` | Pairs: `{len(pairs)}` (`{len(blind_items)}` AB/BA swapped items)
- **Strict Isolation**: Read ONLY `turing_blind_packet.json`. Do NOT read `answer_key.json` or any target skill files, and do NOT browse the web.
- Both texts have been symmetrically stripped of web chrome, headers, and footers. Identify which document reads as the authentic human-authored original, or return `"UNSURE"` if both read equally human.{extra_rule}
- If your only clue comes from formatting or carrier residue rather than writing quality, set `is_carrier_artifact: true` and `clue_category: "source_carrier_artifact"`.
- **Output**: Write a valid JSON array to your assigned file (e.g. `turing_verdicts_<model>.json`), or output ONLY the JSON array directly if running read-only:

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
    (blind_dir / "turing_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "exported_pairs": len(pairs),
        "ab_ba_items": len(blind_items),
        "skipped": skipped,
        "domain": dom,
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "turing_blind_packet.json"),
        "prompt_file": str(blind_dir / "turing_judge_prompt.md"),
        "answer_key_file": str(priv_dir / "answer_key.json"),
    }


def _score_turing_sources(
    key_map: dict[str, dict[str, Any]],
    sources: list[tuple[str, str, Path]],
) -> dict[str, Any]:
    consistent = busted = fooled = unsure = 0
    fool_scores: list[float] = []
    verdicts: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    judge_ids: list[str] = []

    for judge_id, judge_family, vpath in sources:
        judge_ids.append(judge_id)
        rows_in = load_json_rows_tolerant(vpath)
        by_case: dict[str, dict[str, Any]] = {}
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
    return {
        "judges": judge_ids,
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


def import_turing_verdicts(
    *,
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
) -> dict[str, Any]:
    """Import blind Turing verdicts from 1 or more host judges (+ optional shadow judge) and harvest clues."""
    from .watchlist import ingest_turing_clues, load_watchlist, save_watchlist

    if not verdict_sources:
        raise ValueError("Provide at least one Turing verdict file via --verdicts or --verdicts-json")

    key_obj = json.loads(_resolve_priv_file(packet_dir, "answer_key.json").read_text(encoding="utf-8"))
    dom = str(key_obj.get("domain") or "general_writing")
    key_map = key_obj.get("key") or {}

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

    prim_stats = _score_turing_sources(key_map, verdict_sources)
    shadow_stats = None
    if shadow_sources:
        sh = _score_turing_sources(key_map, shadow_sources)
        delta = round(prim_stats["turing_fool_rate"] - sh["turing_fool_rate"], 4)
        shadow_stats = {
            **sh,
            "primary_vs_shadow_delta": delta,
            "overfit_warning": abs(delta) > 0.25 and prim_stats["turing_fool_rate"] > sh["turing_fool_rate"],
        }

    avg_lr = round(sum(len_ratios) / len(len_ratios), 4) if len_ratios else None
    avg_fr = round(sum(fact_recalls) / len(fact_recalls), 4) if fact_recalls else None
    lguard = evaluate_length_guard(avg_lr, dom, per_case_lengths=per_case_lengths)
    all_verdicts = list(prim_stats["per_case_verdicts"]) + (list(shadow_stats["per_case_verdicts"]) if shadow_stats else [])
    harvest = harvest_turing_clues(all_verdicts, domain=dom)

    wl_ing = {"added_turing_sightings": 0, "turing_modes_tracked": [], "turing_newly_ready_to_promote": []}
    if watchlist_path is not None and harvest["substantive_clues"]:
        wl = load_watchlist(watchlist_path)
        wl_ing = ingest_turing_clues(wl, harvest["substantive_clues"], run_id=run_id, governance=governance)
        save_watchlist(watchlist_path, wl)

    eff_kind = run_kind if run_kind in ("progress", "retest") else ("retest" if re.search(r"retest|converged|smoke|fix", run_id, re.I) else "progress")
    counts_progress = eff_kind == "progress" and len(seen_cids) >= 12
    trec = None
    if ledger_path is not None and prim_stats["evaluated_pairs"] > 0:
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
        )

    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "host_harness_import": True,
        "domain": dom,
        "run_kind": eff_kind,
        "counts_as_progress": counts_progress,
        "symmetrically_deartifacted": True,
        "pair_count": len(seen_cids),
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
    """Export blind same-genre real-vs-real AB/BA packet into blind/ with keys isolated in private/."""
    blind_dir = out_dir / "blind"
    priv_dir = out_dir / "private"
    blind_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)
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
    write_json(blind_dir / "gvg_blind_packet.json", {"domain": dom, "pair_count": len(pairs), "items": items})
    write_json(priv_dir / "gvg_answer_key.json", {"domain": dom, "pairs": pairs, "key": answer_key})
    prompt_md = f"""# TrueGauge Blind Real-vs-Real Turing Anti-Bias Packet (Host Reviewer)

- Domain: `{dom}` | Total AB/BA items: `{len(items)}`
- **Strict Isolation**: Read ONLY `gvg_blind_packet.json`. Do NOT read `gvg_answer_key.json` or search the web.
- Judge which document reads more human-authored; if both read equally human, honestly pick `"UNSURE"`.
- **Output**: Write a valid JSON array to your assigned file (e.g. `gvg_verdicts_<model>.json`), or output ONLY the JSON array directly if running read-only:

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
    (blind_dir / "gvg_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "exported_pairs": len(pairs),
        "ab_ba_items": len(items),
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "gvg_blind_packet.json"),
        "prompt_file": str(blind_dir / "gvg_judge_prompt.md"),
        "answer_key_file": str(priv_dir / "gvg_answer_key.json"),
    }


def import_gold_vs_gold_verdicts(
    *,
    packet_dir: Path,
    verdict_sources: list[tuple[str, str, Path]],
    run_dir: Path,
    run_id: str,
) -> dict[str, Any]:
    """Score imported real-vs-real Turing verdicts from 1 or more host judges."""
    if not verdict_sources:
        raise ValueError("Provide at least one Gold-vs-Gold verdict file via --verdicts or --verdicts-json")

    key_obj = json.loads(_resolve_priv_file(packet_dir, "gvg_answer_key.json").read_text(encoding="utf-8"))
    dom = str(key_obj.get("domain") or "general_writing")
    pairs = key_obj.get("pairs") or []
    kmap = key_obj.get("key") or {}

    raw_rows: list[dict[str, Any]] = []
    for judge_id, _, vpath in verdict_sources:
        rows_in = load_json_rows_tolerant(vpath)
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
        "host_harness_import": True,
        "domain": dom,
        "pair_count": len(pairs),
        "per_judge": per_judge,
        "all_judges_passed": bool(per_judge) and all(v["passed_gold_vs_gold"] for v in per_judge.values()),
    }
    write_json(run_dir / "gold_vs_gold_summary.json", summary)
    return summary


def export_ab_blind_packet(
    *,
    dataset_path: Path,
    drafts_path: Path,
    out_dir: Path,
    max_pairs: int = 0,
) -> dict[str, Any]:
    """Export AB/BA position-swapped pairwise packet for host-harness blind comparison."""
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    drafts_raw = json.loads(drafts_path.read_text(encoding="utf-8"))
    docs = [d for d in (dataset.get("docs") or []) if d["case_id"] in drafts_raw]
    if max_pairs > 0:
        docs = docs[:max_pairs]
    blind_dir = out_dir / "blind"
    priv_dir = out_dir / "private"
    blind_dir.mkdir(parents=True, exist_ok=True)
    priv_dir.mkdir(parents=True, exist_ok=True)

    items: list[dict[str, Any]] = []
    answer_key: dict[str, dict[str, Any]] = {}
    for idx, d in enumerate(docs, 1):
        cid = d["case_id"]
        da_raw = str((drafts_raw[cid] or {}).get("arm_a") or "")
        db_raw = str((drafts_raw[cid] or {}).get("arm_b") or "")
        if not da_raw or not db_raw:
            continue
        for order in ("AB", "BA"):
            pid = f"AB{idx:02d}_{order}"
            first_d = da_raw if order == "AB" else db_raw
            second_d = db_raw if order == "AB" else da_raw
            items.append(
                {
                    "pair_id": pid,
                    "genre": d.get("genre") or "document",
                    "user_prompt": d.get("user_prompt") or "",
                    "dirty_brief": d.get("dirty_brief") or "",
                    "draft_a": first_d[:6500],
                    "draft_b": second_d[:6500],
                }
            )
            answer_key[pid] = {
                "case_id": cid,
                "genre": d.get("genre") or "document",
                "order": order,
                "arm_a_chars": len(da_raw),
                "arm_b_chars": len(db_raw),
                "reference_chars": int(d.get("reference_chars") or 0),
                "arm_a_fact_recall": _fact_token_recall(da_raw, d.get("must_preserve_facts") or []),
                "arm_b_fact_recall": _fact_token_recall(db_raw, d.get("must_preserve_facts") or []),
            }

    write_json(blind_dir / "ab_blind_packet.json", {"pair_count": len(answer_key) // 2, "items": items})
    write_json(
        priv_dir / "ab_answer_key.json",
        {"dataset": str(dataset_path), "drafts_json": str(drafts_path), "key": answer_key},
    )
    prompt_md = f"""# TrueGauge Blind Pairwise AB/BA Packet (Host Reviewer)

- Pairs: `{len(answer_key) // 2}` (`{len(items)}` AB/BA swapped items)
- **Strict Isolation**: Read ONLY `ab_blind_packet.json`. Do NOT read `ab_answer_key.json` or any target skill files, and do NOT search the web.
- Compare `draft_a` vs. `draft_b` on factual fidelity, authority boundaries, structural depth, natural domain register, and readiness to act.
- **Output**: Write a valid JSON array to your assigned file (e.g. `ab_verdicts_<model>.json`), or output ONLY the JSON array directly if running read-only:

```json
[
  {{
    "pair_id": "AB01_AB",
    "winner": "A | B | TIE",
    "score_a_10": 8,
    "score_b_10": 7,
    "decisive_reason": "One-sentence decisive rationale"
  }}
]
```
"""
    (blind_dir / "ab_judge_prompt.md").write_text(prompt_md, encoding="utf-8")
    return {
        "exported_pairs": len(answer_key) // 2,
        "ab_ba_items": len(items),
        "blind_dir": str(blind_dir),
        "packet_file": str(blind_dir / "ab_blind_packet.json"),
        "prompt_file": str(blind_dir / "ab_judge_prompt.md"),
        "answer_key_file": str(priv_dir / "ab_answer_key.json"),
    }


def _score_ab_sources(
    kmap: dict[str, dict[str, Any]],
    sources: list[tuple[str, str, Path]],
) -> dict[str, Any]:
    consistent = wins_b = wins_a = ties = 0
    outcomes_b: list[float] = []
    per_case_verdicts: list[dict[str, Any]] = []
    judge_ids: list[str] = []

    for judge_id, _, vpath in sources:
        judge_ids.append(judge_id)
        rows_in = load_json_rows_tolerant(vpath)
        by_case: dict[str, dict[str, Any]] = {}
        for it in rows_in:
            pid = str(it.get("pair_id") or "")
            if pid not in kmap:
                continue
            meta = kmap[pid]
            cid = meta["case_id"]
            order = meta["order"]
            raw_w = str(it.get("winner") or "TIE").upper().strip()
            if order == "AB":
                mapped = "ARM_A" if raw_w == "A" else ("ARM_B" if raw_w == "B" else "TIE")
            else:
                mapped = "ARM_B" if raw_w == "A" else ("ARM_A" if raw_w == "B" else "TIE")
            by_case.setdefault(cid, {"genre": meta["genre"]})[order] = {
                "mapped_winner": mapped,
                "reason": str(it.get("decisive_reason") or ""),
            }

        for cid, entry in sorted(by_case.items()):
            ab = (entry.get("AB") or {}).get("mapped_winner", "PARSE_ERROR")
            ba = (entry.get("BA") or {}).get("mapped_winner", "PARSE_ERROR")
            if ab == "PARSE_ERROR" or ba == "PARSE_ERROR":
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
                    "genre": entry["genre"],
                    "judge": judge_id,
                    "ab": ab,
                    "ba": ba,
                    "resolved": final,
                    "reason_ab": (entry.get("AB") or {}).get("reason", ""),
                    "reason_ba": (entry.get("BA") or {}).get("reason", ""),
                }
            )

    total = len(outcomes_b)
    win_rate_b = round(sum(outcomes_b) / total, 4) if total else 0.0
    ci_lo, ci_hi = paired_bootstrap_win_ci(outcomes_b) if total else [0.0, 0.0]
    swap_consistency = round(consistent / total, 4) if total else 0.0
    return {
        "judges": judge_ids,
        "evaluated_pairs": total,
        "arm_b_wins": wins_b,
        "arm_a_wins": wins_a,
        "ties": ties,
        "arm_b_win_rate": win_rate_b,
        "ci95": [ci_lo, ci_hi],
        "swap_consistency": swap_consistency,
        "per_case_verdicts": per_case_verdicts,
    }


def import_ab_verdicts(
    *,
    packet_dir: Path,
    verdict_sources: list[tuple[str, str, Path]],
    shadow_sources: list[tuple[str, str, Path]] | None = None,
    run_dir: Path,
    run_id: str,
    ledger_path: Path | None = None,
    build_commit: str = "unknown",
    baseline_ref: str = "arm_a",
) -> dict[str, Any]:
    """Import AB/BA pairwise verdicts from 1 or more host judges (+ optional shadow judge)."""
    if not verdict_sources:
        raise ValueError("Provide at least one AB verdict file via --verdicts or --verdicts-json")

    key_obj = json.loads(_resolve_priv_file(packet_dir, "ab_answer_key.json").read_text(encoding="utf-8"))
    kmap = key_obj.get("key") or {}

    len_vs_a: list[float] = []
    len_vs_gold: list[float] = []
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
                len_vs_gold.append(meta["arm_b_chars"] / meta["reference_chars"])
            if meta.get("arm_a_fact_recall") is not None:
                frec_a.append(float(meta["arm_a_fact_recall"]))
            if meta.get("arm_b_fact_recall") is not None:
                frec_b.append(float(meta["arm_b_fact_recall"]))

    prim = _score_ab_sources(kmap, verdict_sources)
    avg_fa = round(sum(frec_a) / len(frec_a), 4) if frec_a else None
    avg_fb = round(sum(frec_b) / len(frec_b), 4) if frec_b else None
    avg_la = round(sum(len_vs_a) / len(len_vs_a), 4) if len_vs_a else None
    avg_lg = round(sum(len_vs_gold) / len(len_vs_gold), 4) if len_vs_gold else None

    gaming_alarm = detect_reward_hacking(
        arm_b="arm_b",
        arm_a_avg_ref_reads=1.0,
        arm_b_avg_ref_reads=1.0,
        arm_a_avg_fact_token_recall=avg_fa,
        arm_b_avg_fact_token_recall=avg_fb,
        arm_b_vs_a_length_ratio=avg_la,
        arm_b_vs_gold_length_ratio=avg_lg,
        win_rate_b=prim["arm_b_win_rate"],
        latency_delta_sec=None,
    )
    passed = (
        prim["evaluated_pairs"] > 0
        and prim["arm_b_win_rate"] >= 0.50
        and prim["swap_consistency"] >= 0.75
        and not gaming_alarm["suspected_gaming"]
    )

    shadow_report = None
    if shadow_sources:
        sh = _score_ab_sources(kmap, shadow_sources)
        sh_delta = round(prim["arm_b_win_rate"] - sh["arm_b_win_rate"], 4)
        shadow_report = {
            "judges": sh["judges"],
            "evaluated_pairs": sh["evaluated_pairs"],
            "shadow_win_rate": sh["arm_b_win_rate"],
            "ci95": sh["ci95"],
            "swap_consistency": sh["swap_consistency"],
            "primary_vs_shadow_delta": sh_delta,
            "overfit_warning": bool(
                sh["evaluated_pairs"] > 0 and prim["arm_b_win_rate"] >= 0.60 and (sh["arm_b_win_rate"] < 0.45 or sh_delta > 0.25)
            ),
        }

    rec = None
    if ledger_path is not None and prim["evaluated_pairs"] > 0:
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
            notes=f"host_harness_import; B_wins={prim['arm_b_wins']}, A_wins={prim['arm_a_wins']}, ties={prim['ties']}, swap={prim['swap_consistency']}",
        )

    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "run_id": run_id,
        "recorded_at": utc_now_iso(),
        "host_harness_import": True,
        "telemetry_valid": prim["evaluated_pairs"] > 0,
        "judges": prim["judges"],
        "doc_count": len(seen_cids),
        "evaluated_pairs": prim["evaluated_pairs"],
        "arm_b_wins": prim["arm_b_wins"],
        "arm_a_wins": prim["arm_a_wins"],
        "ties": prim["ties"],
        "arm_b_win_rate": prim["arm_b_win_rate"],
        "ci95": prim["ci95"],
        "swap_consistency": prim["swap_consistency"],
        "arm_b_avg_fact_token_recall": avg_fb,
        "arm_b_vs_a_length_ratio": avg_la,
        "arm_b_vs_gold_length_ratio": avg_lg,
        "gaming_alarm": gaming_alarm,
        "shadow_judge_report": shadow_report,
        "passed": passed,
        "per_case_verdicts": prim["per_case_verdicts"],
        "ledger_record": rec,
    }
    write_json(run_dir / "reconstruct_summary.json", summary)
    return summary
