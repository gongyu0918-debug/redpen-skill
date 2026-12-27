---
name: truegauge
description: >-
  Double-loop calibration and adversarial evaluation Agent Skill for non-deterministic writing and
  document-generation skills. Runs 100% on your host harness's built-in models with zero external
  API keys — orchestrating fresh isolated subagents or clean sessions for blind review and a
  temporary sandbox repository for safe baseline-vs-candidate skill evolution. Calibrates host
  models against tiered real-world corpora and published errata, runs frozen-checklist plus
  checklist-free adversarial ("Strict Recipient") audits, Paired Turing and Gold-vs-Gold anti-bias
  checks, two-strike watchlist gating, and unified Caliper Health Scorecards.
---

# TrueGauge

Dedicated Agent Skill and 100% offline, zero-dependency Python engine (`scripts/truegauge.py`, Python 3.10+ stdlib only) for calibrating and evolving non-deterministic writing skills using **only your host harness's own models — zero external API keys required**.

> **Core Principle**: Calibrate your host models against unmodified real-world documents before using them to grade or edit a skill. Never grade a skill in the same conversation context that wrote or edited it.

---

## Host-Harness Isolation Protocol (Works on Any Agent Host)

TrueGauge works on Antigravity, Codex, OpenCode, DeepSeek Harness, WorkBuddy, Claude Code, Cursor, or any `SKILL.md`-compatible harness by enforcing **two-way physical isolation**:

### 1. Blind Reviewer Isolation (`blind/` vs `private/`)
Every `export` command writes label-free inputs and prompts into a dedicated `blind/` directory (`blind_checklist/` and `blind_open/` for dual-channel audits) while placing answer keys in a separate `private/` directory.

For every blind review step:
- **Subagent-capable hosts** (e.g., Antigravity, Claude Code, Codex, OpenCode, WorkBuddy): Spawn a **fresh isolated subagent** with zero prior chat history and web search disabled. Instruct it to read **ONLY** the files inside `blind/` (never `private/`, never `SKILL.md` or reference files).
  - **Multi-model cross-family review**: If your host subscription exposes multiple models (for example, choosing two distinct models under Antigravity such as Carbon and Neon, or two distinct models in WorkBuddy / OpenCode / Claude Code), spawn parallel isolated blind subagents pinned to each model and pass all outputs via repeatable `--verdicts <model>@<family>=<file>`.
  - **Read-only subagents**: If the subagent cannot write files, let it print the JSON array directly in its final reply, save that reply text to a file, and pass it straight to `import` — TrueGauge's tolerant parser extracts the JSON automatically from raw text, Markdown fences, CLI JSON envelopes, or NDJSON streams.
- **Single-session or GUI-only hosts**: Open a **clean new session** (or invoke the host's non-interactive CLI inside `blind/`), run the judge prompt on the blind packet JSON, save the output, and run `import`.

### 2. Candidate Skill Isolation (`sandbox`)
Never edit your live skill repository directly before a change is proven better:
1. Run `sandbox create` to build an isolated temporary workspace with `arm_a_baseline/` (frozen snapshot) and `arm_b_candidate/` (independent editable copy with its own local git history).
2. Let the writer session edit rules **ONLY** inside `arm_b_candidate/` using `--writer-view` aggregate summaries (never raw exam cases).
3. Draft `arm_a` and `arm_b` in fresh isolated sessions pointed at `arm_a_baseline/` vs. `arm_b_candidate/`.
4. Run blind AB/BA, Paired Turing, and Dual-Channel Audit on your calibrated host models.
5. Run `sandbox promote` **only if** all gates pass; otherwise run `sandbox clean` to discard without touching your main repo.

---

## End-to-End Host-Native Command Reference

All exam state defaults to an external sidecar directory (`~/.config/truegauge/profiles/<skill>/`) outside your skill repository.

### Stage 0 · Initialize Sidecar & 4-Pool Real-Document Conveyor
```bash
python3 scripts/truegauge.py --target <SKILL_REPO> init --domain general_writing
python3 scripts/truegauge.py --target <SKILL_REPO> conveyor ingest --doc-id HIGH_01 --title "..." --file real.txt --tier high --pool sealed
python3 scripts/truegauge.py --target <SKILL_REPO> conveyor promote --doc-ids HIGH_01 --to-pool eval
python3 scripts/truegauge.py --target <SKILL_REPO> conveyor promote --doc-ids HIGH_01 --to-pool calibrate
python3 scripts/truegauge.py --target <SKILL_REPO> conveyor export-calibration --out cal_val.json --split val
```

### Stage 1 · Outer Loop: Calibrate Your Host Models (Zero API Key)
```bash
# Checklist calibration
python3 scripts/truegauge.py --target <SKILL_REPO> calibrate export --split val --mode checklist --ground-truth cal_val.json --out-dir /tmp/tg_cal_chk
# -> Run isolated host subagent(s) ONLY on /tmp/tg_cal_chk/blind/ (e.g. two host models in parallel)
python3 scripts/truegauge.py --target <SKILL_REPO> calibrate import --packet-dir /tmp/tg_cal_chk \
  --verdicts model_a@family_a=/tmp/tg_cal_chk/verdicts_a.json \
  --verdicts model_b@family_b=/tmp/tg_cal_chk/verdicts_b.json

# Adversarial checklist-free ("Strict Recipient") calibration
python3 scripts/truegauge.py --target <SKILL_REPO> calibrate export --split val --mode open --open-persona strict_recipient --ground-truth cal_val.json --out-dir /tmp/tg_cal_open
# -> Run isolated host subagent(s) ONLY on /tmp/tg_cal_open/blind/
python3 scripts/truegauge.py --target <SKILL_REPO> calibrate import --packet-dir /tmp/tg_cal_open \
  --verdicts model_a@family_a=/tmp/tg_cal_open/verdicts_a.json \
  --verdicts model_b@family_b=/tmp/tg_cal_open/verdicts_b.json

# Real-vs-Real (Gold-vs-Gold) anti-bias audit & Caliper Health Scorecard
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct gvg-export --pools calibrate --max-pairs 6 --out-dir /tmp/tg_gvg
# -> Run isolated host subagent(s) ONLY on /tmp/tg_gvg/blind/
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct gvg-import --packet-dir /tmp/tg_gvg \
  --verdicts model_a@family_a=/tmp/tg_gvg/verdicts_a.json
python3 scripts/truegauge.py --target <SKILL_REPO> caliper-health --markdown
```
*(Single-model hosts can pass `--verdicts-json <file> --judge-id <name> --judge-family <family>` on any `import` command.)*

### Stage 2 · Inner Loop: Isolated Sandbox Evolution & Dual-Channel Evaluation
```bash
# 1. Create isolated temporary repo for safe candidate edits
python3 scripts/truegauge.py --target <SKILL_REPO> sandbox create --baseline HEAD --out-dir /tmp/tg_sandbox

# 2. Extract structure-free dirty briefs & draft arm_a (baseline) vs arm_b (candidate) via fresh host sessions
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct extract-export --doc report:real1.txt --out-dir /tmp/tg_ext
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct extract-import --packet-dir /tmp/tg_ext --briefs-json /tmp/tg_ext/briefs.json --out /tmp/tg_sandbox/holdout.json
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct draft-export --dataset /tmp/tg_sandbox/holdout.json --out-dir /tmp/tg_draft
# -> Draft arm_a using /tmp/tg_sandbox/arm_a_baseline and arm_b using /tmp/tg_sandbox/arm_b_candidate
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct draft-import --arm-a-json /tmp/tg_draft/arm_a.json --arm-b-json /tmp/tg_draft/arm_b.json --out /tmp/tg_sandbox/drafts.json

# 3. Dual-channel blind audit (physical split: blind_checklist/ vs blind_open/)
python3 scripts/truegauge.py --target <SKILL_REPO> audit-export --drafts-json /tmp/tg_sandbox/drafts.json --dataset /tmp/tg_sandbox/holdout.json --out-dir /tmp/tg_audit
python3 scripts/truegauge.py --target <SKILL_REPO> audit-import --packet-dir /tmp/tg_audit \
  --checklist-verdicts model_a@family_a=/tmp/tg_audit/chk_a.json \
  --checklist-verdicts model_b@family_b=/tmp/tg_audit/chk_b.json \
  --open-verdicts model_b@family_b=/tmp/tg_audit/open_b.json \
  --require-certified --writer-view

# 4. Pairwise AB/BA & Paired Turing discrimination (with optional --shadow-verdicts)
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct ab-export --dataset /tmp/tg_sandbox/holdout.json --drafts-json /tmp/tg_sandbox/drafts.json --out-dir /tmp/tg_ab
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct ab-import --packet-dir /tmp/tg_ab \
  --verdicts model_a@family_a=/tmp/tg_ab/ab_a.json --verdicts model_b@family_b=/tmp/tg_ab/ab_b.json --writer-view

python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct turing-export --dataset /tmp/tg_sandbox/holdout.json --drafts-json /tmp/tg_sandbox/drafts.json --out-dir /tmp/tg_turing
python3 scripts/truegauge.py --target <SKILL_REPO> reconstruct turing-import --packet-dir /tmp/tg_turing \
  --verdicts model_a@family_a=/tmp/tg_turing/t_a.json --verdicts model_b@family_b=/tmp/tg_turing/t_b.json --writer-view

# 5. Inspect sandbox diff & promote ONLY if all gates pass (else discard)
python3 scripts/truegauge.py --target <SKILL_REPO> sandbox diff --sandbox /tmp/tg_sandbox
python3 scripts/truegauge.py --target <SKILL_REPO> sandbox promote --sandbox /tmp/tg_sandbox
python3 scripts/truegauge.py --target <SKILL_REPO> sandbox clean --sandbox /tmp/tg_sandbox
```

### Stage 3 · Governance, Watchlist, Human Edit Diff & Multimodal Checks
```bash
python3 scripts/truegauge.py --target <SKILL_REPO> watchlist list --ready
python3 scripts/truegauge.py --target <SKILL_REPO> anchor-diff extract --draft draft.txt --final human_final.txt --case-id H1
python3 scripts/truegauge.py --target <SKILL_REPO> visual inspect report.docx
python3 scripts/truegauge.py --target <SKILL_REPO> measure --diff-against HEAD
```

See `references/calibration-sop.md`, `references/adversarial-review.md`, and `references/promotion-and-governance.md` for detailed rules.

## Hard Boundaries
- Never let any blind reviewer read `private/`, `*_key.json`, `ground_truth.json`, or the target skill's `SKILL.md` / `references/`.
- Never require external API keys; always run reviews and drafting on the host harness's own models.
- Always pass `--writer-view` when returning audit, AB, or Turing results to the skill-editing thread.
- Never commit private real-world corpora or holdout exams into public skill repositories.
