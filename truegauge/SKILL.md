---
name: truegauge
description: >-
  Double-loop calibration and adversarial evaluation Agent Skill for non-deterministic writing and
  document-generation skills. Orchestrates sharded blind packets in isolated host subagents or
  clean sessions alongside a temporary sandbox repository for safe baseline-vs-candidate skill
  evolution. Calibrates host models against tiered real-world corpora and published errata, runs
  frozen-checklist plus checklist-free adversarial ("Strict Recipient") audits, Paired Turing and
  Gold-vs-Gold anti-bias checks, two-strike watchlist gating, and unified Caliper Health Scorecards.
---

# TrueGauge

Dedicated Agent Skill and zero-dependency local Python engine (`<SKILL_DIR>/scripts/truegauge.py`, Python 3.10+ stdlib only) for calibrating and evolving non-deterministic writing skills directly on your host harness's models.

> Set `TG="python3 <SKILL_DIR>/scripts/truegauge.py"` (where `<SKILL_DIR>` is the directory containing this `SKILL.md`).
> If your host restricts writes outside the workspace (e.g. Codex `--sandbox workspace-write`), set `export TRUEGAUGE_HOME="$PWD/.truegauge_state"` (and keep it gitignored) and place `--out-dir` inside a host-readable scratch folder.

---

## Host-Harness Isolation & Scale Protocol (Works on Any Agent Host)

TrueGauge works on Antigravity, Codex, OpenCode, DeepSeek Harness, WorkBuddy, Claude Code, Cursor, or any `SKILL.md`-compatible harness by enforcing **three structural guarantees**:

### 1. Answer Keys & Holdout Datasets Never Enter Blind or Sandbox Folders
- Every `export` command writes **ONLY** label-free inputs, prompts, and a non-secret `packet_ref.json` into `--out-dir/blind/` (`blind_checklist/` and `blind_open/` for dual-channel audits).
- All answer keys (`calibration_key.json`, `audit_meta.json`, `ab_answer_key.json`, `answer_key.json`, `gvg_answer_key.json`, `extract_meta.json`) and extracted `holdout.json` datasets live strictly inside external `<state_dir>` (`~/.config/truegauge/profiles/<skill>/packets/` and `datasets/`), never inside `--out-dir` or `/tmp/tg_sandbox/`.

### 2. Automatic Sharding & 1-Case-Per-Session Drafting (No Context or Output Cliffs)
- Real evaluation sets (30–50 docs or 12–20 long papers) exceed single-read tool limits and output token caps if dumped into one JSON file.
- Every `export` command automatically splits packets into small shards (`blind/shards/shard_01.json`, `shard_02.json`, ..., default `--shard-size 5` for calibration/audit and `4` pairs for AB/Turing/GVG) with **zero mid-document truncation** (`--max-doc-chars 0` by default).
- Process **one shard per fresh blind reviewer call**, then pass all shard outputs for the same judge via repeatable `--verdicts model@family=shard_01.json --verdicts model@family=shard_02.json` — TrueGauge merges all shards per judge automatically.
- For reconstruction drafting (`reconstruct draft-export`), draft **one case per fresh writer subagent call** (`cases/REC_01.json`, ...) and merge via repeatable `--arm-a-json` / `--arm-b-json` in `draft-import`.

### 3. Tainted-Orchestrator & Temporary Sandbox Discipline
- **Reviewer isolation**: Run every blind shard in a fresh isolated subagent (or clean new session/CLI) pointed ONLY at that shard inside `blind/`, with web search disabled when the host supports it.
- **Multi-model cross-family review**: If your host subscription exposes multiple models (for example, Antigravity Carbon + Neon, or multiple models in WorkBuddy / OpenCode / Claude Code), run parallel isolated blind subagents per model and pass all outputs via repeatable `--verdicts <model>@<family>=<shard_out>`.
- **Tainted-orchestrator rule**: If a subagent is read-only and returns raw JSON verdicts in its reply to the orchestrator, **the orchestrator's context is now tainted** with exam transcripts. To edit `arm_b_candidate/`, you MUST spawn a **separate clean writer subagent** handed ONLY `--writer-view` aggregate metrics and `arm_b_candidate/`.
- **Sandbox evolution (`sandbox`)**: Never edit your live skill repo before verification. Use `sandbox create` (`arm_a_baseline/` + editable `arm_b_candidate/`), evaluate both arms blindly, and run `sandbox promote` only when all gates pass (else `sandbox clean`).

---

## End-to-End Host-Native Command Reference

### Stage 0 · Initialize Sidecar & 4-Pool Real-Document Conveyor
`init` creates a 4-dimension starter rubric for `--domain` (`general_writing`, `official_writing`, `academic_writing`, or custom). Ingest both clean controls (across `high` / `medium` / `low` tiers) **and** at least one real errata / defect case so calibration recall is genuinely tested:

```bash
$TG --target <SKILL_REPO> init --domain general_writing

# Ingest unmodified real clean controls
$TG --target <SKILL_REPO> conveyor ingest --doc-id HIGH_01 --title "..." --file real_high.txt --tier high --genre report --pool sealed
$TG --target <SKILL_REPO> conveyor ingest --doc-id LOW_01  --title "..." --file real_low.txt  --tier low  --genre memo   --pool sealed

# Ingest real published errata / defect cases (required for val certification recall!)
$TG --target <SKILL_REPO> conveyor ingest --doc-id ERR_01 --title "..." --file errata.txt --tier high --genre memo \
  --source-kind official_errata --pool sealed \
  --errata-json '{"expected_verdict":"FAIL","expected_rubric_ids":["R1.1"],"error_summary":"Line items sum to 165, not 180"}'

# Strictly one-way promotion: sealed -> eval -> calibrate
$TG --target <SKILL_REPO> conveyor promote --doc-ids HIGH_01,LOW_01,ERR_01 --to-pool eval
$TG --target <SKILL_REPO> conveyor promote --doc-ids HIGH_01,LOW_01,ERR_01 --to-pool calibrate

# Export disjoint stratified dev and val calibration splits (never overlap!)
$TG --target <SKILL_REPO> conveyor export-calibration --split val --out cal_val.json
$TG --target <SKILL_REPO> conveyor export-calibration --split dev --out cal_dev.json
```

### Stage 1 · Outer Loop: Calibrate Your Host Models
Val certification strictly requires `coverage_rate >= 0.95`, `pos_n >= 1`, `neg_n >= 1`, `defect_recall >= 0.80`, `weighted_fpr <= 0.10`, zero high-tier `P0` false positives, and zero rubric/severity-cap violations:

```bash
# Checklist calibration (sharded automatically; repeat --verdicts per shard & per host model)
$TG --target <SKILL_REPO> calibrate export --split val --mode checklist --ground-truth cal_val.json --shard-size 5 --out-dir /tmp/tg_cal_chk
$TG --target <SKILL_REPO> calibrate import --packet-dir /tmp/tg_cal_chk \
  --verdicts model_a@family_a=/tmp/tg_cal_chk/out_a_s1.json \
  --verdicts model_b@family_b=/tmp/tg_cal_chk/out_b_s1.json

# Adversarial checklist-free ("Strict Recipient") calibration
$TG --target <SKILL_REPO> calibrate export --split val --mode open --open-persona strict_recipient --ground-truth cal_val.json --shard-size 5 --out-dir /tmp/tg_cal_open
$TG --target <SKILL_REPO> calibrate import --packet-dir /tmp/tg_cal_open \
  --verdicts model_a@family_a=/tmp/tg_cal_open/out_a_s1.json \
  --verdicts model_b@family_b=/tmp/tg_cal_open/out_b_s1.json

# Real-vs-Real (Gold-vs-Gold) anti-bias audit & Caliper Health Scorecard
$TG --target <SKILL_REPO> reconstruct gvg-export --pools calibrate --max-pairs 6 --shard-size 4 --out-dir /tmp/tg_gvg
$TG --target <SKILL_REPO> reconstruct gvg-import --packet-dir /tmp/tg_gvg \
  --verdicts model_a@family_a=/tmp/tg_gvg/out_a_s1.json
$TG --target <SKILL_REPO> caliper-health --markdown
```
*(Single-model hosts can pass `--verdicts-json <file> --judge-id <name> --judge-family <family>`, or repeat `--verdicts host@host=shard_01.json --verdicts host@host=shard_02.json` across shards.)*

### Stage 2 · Inner Loop: Isolated Sandbox Evolution & Dual-Channel Evaluation
```bash
# 1. Create isolated temporary repo (falls back cleanly to WORKING_TREE if target is non-git)
$TG --target <SKILL_REPO> sandbox create --baseline HEAD --out-dir /tmp/tg_sandbox

# 2. Extract structure-free dirty briefs -> holdout.json stored inside <state_dir>/datasets/ (NEVER inside sandbox!)
$TG --target <SKILL_REPO> reconstruct extract-export --doc report:real1.txt --shard-size 4 --out-dir /tmp/tg_ext
$TG --target <SKILL_REPO> reconstruct extract-import --packet-dir /tmp/tg_ext --briefs-json /tmp/tg_ext/briefs_s1.json

# 3. Export per-case blind briefs -> draft 1 case per fresh writer subagent -> merge into <state_dir>/datasets/drafts.json
$TG --target <SKILL_REPO> reconstruct draft-export --dataset ~/.config/truegauge/profiles/<skill>/datasets/holdout.json --out-dir /tmp/tg_draft
$TG --target <SKILL_REPO> reconstruct draft-import \
  --arm-a-json /tmp/tg_draft/arm_a_REC_01.json \
  --arm-b-json /tmp/tg_draft/arm_b_REC_01.json

# 4. Dual-channel blind audit (physical split: blind_checklist/ vs blind_open/)
$TG --target <SKILL_REPO> audit-export --drafts-json ~/.config/truegauge/profiles/<skill>/datasets/drafts.json \
  --dataset ~/.config/truegauge/profiles/<skill>/datasets/holdout.json --shard-size 5 --out-dir /tmp/tg_audit
$TG --target <SKILL_REPO> audit-import --packet-dir /tmp/tg_audit \
  --checklist-verdicts model_a@family_a=/tmp/tg_audit/chk_a_s1.json \
  --checklist-verdicts model_b@family_b=/tmp/tg_audit/chk_b_s1.json \
  --open-verdicts model_b@family_b=/tmp/tg_audit/open_b_s1.json \
  --require-certified --writer-view

# 5. Pairwise AB/BA & Paired Turing discrimination (cluster-bootstrapped per unique case + optional --shadow-verdicts)
$TG --target <SKILL_REPO> reconstruct ab-export --dataset ~/.config/truegauge/profiles/<skill>/datasets/holdout.json \
  --drafts-json ~/.config/truegauge/profiles/<skill>/datasets/drafts.json --shard-size 4 --out-dir /tmp/tg_ab
$TG --target <SKILL_REPO> reconstruct ab-import --packet-dir /tmp/tg_ab \
  --verdicts model_a@family_a=/tmp/tg_ab/ab_a_s1.json --verdicts model_b@family_b=/tmp/tg_ab/ab_b_s1.json --writer-view

$TG --target <SKILL_REPO> reconstruct turing-export --dataset ~/.config/truegauge/profiles/<skill>/datasets/holdout.json \
  --drafts-json ~/.config/truegauge/profiles/<skill>/datasets/drafts.json --shard-size 4 --out-dir /tmp/tg_turing
$TG --target <SKILL_REPO> reconstruct turing-import --packet-dir /tmp/tg_turing \
  --verdicts model_a@family_a=/tmp/tg_turing/t_a_s1.json --verdicts model_b@family_b=/tmp/tg_turing/t_b_s1.json --writer-view

# 6. Inspect sandbox diff & promote ONLY if all gates pass (else discard)
$TG --target <SKILL_REPO> sandbox diff --sandbox /tmp/tg_sandbox
$TG --target <SKILL_REPO> sandbox promote --sandbox /tmp/tg_sandbox
$TG --target <SKILL_REPO> sandbox clean --sandbox /tmp/tg_sandbox
```

### Stage 3 · Governance, Watchlist, Human Edit Diff & Multimodal Checks
```bash
$TG --target <SKILL_REPO> watchlist list --ready
$TG --target <SKILL_REPO> anchor-diff extract --draft draft.txt --final human_final.txt --case-id H1
$TG --target <SKILL_REPO> visual inspect report.docx
$TG --target <SKILL_REPO> measure --diff-against HEAD
```
*(Note: If you evaluate a single-genre skill on a single-family host, set `"watchlist_min_genres": 1` or `"watchlist_min_families": 1` in `<state_dir>/config.json`, or use `watchlist promote --force` once corroborated across independent rounds.)*

See `references/calibration-sop.md`, `references/adversarial-review.md`, and `references/promotion-and-governance.md` for detailed rules.

## Hard Boundaries
- Never let any blind reviewer read `<state_dir>`, `holdout.json`, `ground_truth*.json`, or the target skill's `SKILL.md` / `references/`.
- Never place `holdout.json` inside `/tmp/tg_sandbox/`.
- If the orchestrator reads raw subagent verdicts directly, never let that same tainted session edit `arm_b_candidate/` — spawn a clean writer subagent given ONLY `--writer-view` output.
- Always run reviews and drafting directly on the host harness's models inside isolated subagents or clean sessions.
