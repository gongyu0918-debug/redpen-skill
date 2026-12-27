---
name: truegauge
description: >-
  Double-loop calibration and adversarial evaluation engine for non-deterministic writing and
  document-generation Agent Skills. Calibrates LLM reviewers against tiered real-world corpora
  and official errata before auditing skill outputs with frozen in-rubric checklists, checklist-free
  adversarial personas ("Strict Recipient"), paired Turing tests, two-strike watchlists, and
  human-edit diff weighting. Use when calibrating judges, verifying whether a skill change truly
  improved real writing quality, auditing drafts under writer-reviewer isolation, or generating
  a Caliper Health Scorecard.
---

# TrueGauge

Zero-dependency Python CLI and Agent Skill for evaluating and evolving non-deterministic writing skills.

Engine entry point: `scripts/truegauge.py` (Python 3.10+ standard library only; works with any OpenAI-compatible API, Anthropic API, or local offline CLI).

> **Core Principle**: Calibrate the ruler against unmodified real-world documents before using that ruler to grade or modify your skill. Keep evaluation corpora and rubrics isolated in an external sidecar directory (`~/.config/truegauge/profiles/<skill>/`) so the writer agent never reads the exam.

## Double-Loop Architecture

### Outer Loop: Calibrate the Caliper
1. **Four-Pool One-Way Real-Document Conveyor** (`conveyor`) — `references/calibration-sop.md`
   - Screen incoming real documents for truncation, ad spam, OCR garble, and page-footer noise.
   - Enforce strictly one-way pool transitions (`sealed -> eval -> calibrate -> retired`) to prevent test-set leakage.
   - Weight clean controls by source authority (`high=1.0`, `medium=0.6`, `low=0.25`) and include real published errata or correction notices for defect recall.
2. **Dev/Val Split Calibration & Gold-vs-Gold Anti-Bias Audit** (`calibrate` / `reconstruct turing-gold-vs-gold`)
   - Tune rubrics on `--split dev` only; certify reviewers exclusively on `--split val` (`recall >= 0.80`, `weighted_fpr <= 0.10`, `high_tier_p0 == 0`).
   - Run Real-vs-Real Turing checks to verify judges do not exploit length bias or formatting artifacts.
   - Output the unified `caliper-health --markdown` scorecard across quality tiers and five length buckets (`ultra_short` to `extra_long`).

### Inner Loop: Evolve the Skill
3. **In-Rubric Floor + Out-of-Rubric Adversarial Discovery** (`audit-drafts` / `open-diff` / `watchlist`) — `references/adversarial-review.md`
   - Pair a frozen rubric (in-rubric regression protection) with a checklist-free adversarial persona such as `strict_recipient` or `strict_academic` (out-of-rubric blind-spot discovery).
   - Track positive utility (`decision_readiness_1_5`, `fact_token_recall`, domain-aware length ratio) and fire a deterministic `gaming_alarm` if defects drop only because drafts got shorter or hollowed out.
   - Gate soft rules through a two-strike or cross-family watchlist (`watchlist`) and prioritize fix carriers in strict order: `L1_engine_or_script > L2_domain_leaf > L3_core_rule` — `references/promotion-and-governance.md`.
4. **Real-Document Reconstruction, Paired Turing & Human Edit Diffs** (`reconstruct` / `anchor-diff`)
   - Extract structure-free raw notes from real documents, draft before/after skill versions, and run AB/BA position-swapped blind evaluation plus symmetrically de-artifacted Paired Turing discrimination.
   - Diff delivered drafts against final human-edited versions to upweight dimensions humans actually rewrite and prune rubric noise humans ignore.

## Quick Commands

```bash
# 0. Initialize isolated sidecar profile for a target writing skill repo
python3 scripts/truegauge.py --target /path/to/my-writing-skill init --domain general_writing

# 1. Outer loop: 4-pool conveyor, weighted calibration, gold-vs-gold check, health table
python3 scripts/truegauge.py --target /path/to/my-writing-skill conveyor stats
python3 scripts/truegauge.py --target /path/to/my-writing-skill conveyor export-calibration --out cal_val.json --split val
python3 scripts/truegauge.py --target /path/to/my-writing-skill calibrate run --split val --models openai:gpt-4.1,openai:deepseek-chat --mode checklist
python3 scripts/truegauge.py --target /path/to/my-writing-skill reconstruct turing-gold-vs-gold --judges openai:gpt-4.1 --max-pairs 6
python3 scripts/truegauge.py --target /path/to/my-writing-skill caliper-health --markdown

# 2. Inner loop: real-doc reconstruction, paired Turing & dual-channel audit
python3 scripts/truegauge.py --target /path/to/my-writing-skill reconstruct extract --doc "report:/path/real.txt" --out holdout.json --extractor openai:gpt-4.1-mini
python3 scripts/truegauge.py --target /path/to/my-writing-skill reconstruct eval --dataset holdout.json --arm-a bare --arm-b /path/to/my-writing-skill --writer-model openai:gpt-4.1-mini --judges openai:gpt-4.1 --writer-view
python3 scripts/truegauge.py --target /path/to/my-writing-skill reconstruct turing --dataset holdout.json --drafts-json drafts.json --arm arm_b --judges openai:gpt-4.1 --writer-view
python3 scripts/truegauge.py --target /path/to/my-writing-skill audit-drafts --drafts-json drafts.json --dataset holdout.json --models openai:gpt-4.1 --open-models openai:gpt-4.1 --require-certified --writer-view

# 3. Governance: watchlist, open-vs-checklist diff, human edit diff
python3 scripts/truegauge.py --target /path/to/my-writing-skill watchlist list --ready
python3 scripts/truegauge.py --target /path/to/my-writing-skill open-diff verdicts.jsonl open_verdicts.jsonl
python3 scripts/truegauge.py --target /path/to/my-writing-skill anchor-diff extract --draft draft.txt --final human_final.txt --case-id H1
```

## Boundaries
- Never leak exam ground truth or per-case judge transcripts to the writer thread; pass `--writer-view` during skill iteration.
- Never commit private real-world corpora or holdout exams into public skill repositories.
