---
name: redpen-skill
description: >-
  Double-loop calibration and adversarial evaluation skill for building, debugging, refining rules,
  and iterating on non-deterministic language and writing skills (official documents, academic
  papers, news, memos, social posts, reports). Activate whenever the user wants to calibrate
  reviewers/calipers against external real-world corpora and frozen counter-examples, run isolated
  blind cold review or Strict Recipient adversarial audits, run dirty-brief reconstruction AB/BA or
  Paired Turing / Gold-vs-Gold anti-bias tests, inspect a Caliper Health Scorecard, manage a
  two-strike watchlist, check human-edit diffs, verify DOCX/XLSX artifacts, or evolve writing-skill
  rules safely in an isolated sandbox without contaminating the live repository.
  当用户要对写作类 Skill 做冷审校准、盲审评测、严格收稿员对抗测试、真稿抽料重建 AB/BA 或配对图灵测试、
  查卡尺健康表、管观察名单两击晋升、核验改稿复发率或在隔离沙箱中迭代优化写作规则时自动触发。
---

# RedPen (`redpen-skill`)

Dedicated Agent Skill and zero-dependency local Python engine (`<SKILL_DIR>/scripts/redpen.py`, Python 3.10+ stdlib only) for building, debugging, fixing rules, and rapidly iterating language and writing skills directly on your host harness's models.

> Set `RP="python3 <SKILL_DIR>/scripts/redpen.py"` (where `<SKILL_DIR>` is the directory containing this `SKILL.md`).
> If your host restricts writes outside the workspace (e.g. Codex `--sandbox workspace-write`), set `export REDPEN_HOME="$PWD/.redpen_state"` (keep it gitignored) and place `--out-dir` inside a host-readable scratch folder.

---

## Step 0 · Always Start or Resume with `status --markdown`

Whenever you start working on a target writing skill — or resume across turns/sessions — run `status --markdown` first. It is strictly read-only (works even before `init`), detects pending unimported packets, calibration readiness, blockers, and watchlist items, and prints exact copy-paste next commands:

```bash
$RP --target <SKILL_REPO> status --markdown
```

---

## Mandatory Rule: Calibrate the Ruler Before Editing Any Writing Skill

Before using `redpen-skill` to iterate on a target writing skill (for example, a News Writing Assistant):
1. Clean, screen, and tier authentic real-world articles for that domain — e.g., top-tier outlets / renowned journalists / high-traffic benchmark stories as `high`, general outlets / regular reporters / mid-traffic stories as `medium`, and rougher pieces as `low` — stripping out ad embeds, sponsored advertorials, and web chrome. To steer the skill toward a specific style, load more high-quality originals in that target style into the `high` tier dataset.
2. Pair them with **frozen** external counter-examples — published corrections/errata, objective factual/logical contradictions, or universally poor baseline drafts. **Never label your own Skill's drafts as "AI" and feed them into the calibration set**: doing so trains reviewers to hunt surface fingerprints instead of real writing quality, makes the ruler drift with every Skill version, and drives false positives up on high-tier real documents.
3. Run Outer-Loop Calibration until **high-tier real articles reliably PASS with low AI signal while frozen counter-examples reliably FAIL**, and pass Gold-vs-Gold anti-bias checks. Only then unlock Inner-Loop sandbox rule evolution, targeting higher **Paired Turing fool rate** and **fact token retention** with zero Goodhart gaming alarms (never optimize for standalone pass rate alone).

---

## Host-Harness Isolation & Scale Protocol (Works on Any Agent Host)

RedPen enforces **three structural guarantees** across Antigravity, Codex, OpenCode, DeepSeek Harness, WorkBuddy, Claude Code, Cursor, or any `SKILL.md` host:

1. **Answer Keys & Holdout Datasets Never Enter Blind or Sandbox Folders**:
   - Every `export` command writes ONLY label-free inputs, prompts, and a non-secret `packet_ref.json` into `--out-dir/blind/` (`blind_checklist/` and `blind_open/` for dual-channel audits).
   - All answer keys (`calibration_key.json`, `audit_meta.json`, `ab_answer_key.json`, `answer_key.json`, `gvg_answer_key.json`, `extract_meta.json`) and `holdout.json` live strictly inside external `<state_dir>` (`~/.config/redpen/profiles/<skill>/packets/` and `datasets/`), never inside `--out-dir` or `/tmp/redpen_sandbox/`.
2. **Automatic Sharding & 1-Case-Per-Session Drafting**:
   - Every `export` splits large corpora into small shards (`shards/shard_01.json`, ..., default `--shard-size 5` for calibration/audit and `4` pairs for AB/Turing/GVG) with zero mid-document truncation (`--max-doc-chars 0`).
   - Review **one shard per fresh blind reviewer call**, then pass all shard outputs for the same judge via repeatable `--verdicts model@family=shard_01.json --verdicts model@family=shard_02.json` — RedPen merges all shards per judge automatically.
   - For reconstruction drafting (`reconstruct draft-export`), draft **one case per fresh writer subagent call** (`cases/REC_01.json`, ...) and merge via repeatable `--arm-a-json` / `--arm-b-json`.
3. **Tainted-Orchestrator & Temporary Sandbox Discipline**:
   - Run every blind shard in a fresh isolated subagent or clean session pointed ONLY at that shard inside `blind/`, with web search disabled when supported.
   - If your host exposes multiple models (e.g. Antigravity Carbon + Neon), run parallel isolated blind subagents per model and pass all outputs via repeatable `--verdicts <model>@<family>=<shard_out>`.
   - If a read-only subagent returns raw verdicts in its reply to the orchestrator, **that orchestrator session is now tainted**. Spawn a **separate clean writer subagent** given ONLY `--writer-view` aggregate output and `arm_b_candidate/` to make rule edits.
   - Never edit the live skill repo directly before verification: use `sandbox create` -> blind AB/Turing/audit verification -> `sandbox promote` (or `sandbox clean` on regression).

---

## End-to-End Host-Native Command Reference

### Stage 0 · Initialize Sidecar & 4-Pool Real-Document + Counter-Example Conveyor
`init` creates a 4-dimension starter rubric for `--domain` (`general_writing`, `official_writing`, `academic_writing`, or custom). Ingest cleaned authoritative clean controls (`high` / `medium` / `low` tiers) **and** dirty / logic-contradiction / AI-heavy / published errata counter-examples so defect recall is genuinely tested:

```bash
$RP --target <SKILL_REPO> init --domain general_writing

# Ingest cleaned unmodified real controls (e.g. top-tier vs regular news articles; exclude ads/advertorials)
$RP --target <SKILL_REPO> conveyor ingest --doc-id HIGH_01 --title "..." --file top_media_news.txt --tier high --genre news --pool sealed
$RP --target <SKILL_REPO> conveyor ingest --doc-id MID_01  --title "..." --file regular_news.txt   --tier medium --genre news --pool sealed
$RP --target <SKILL_REPO> conveyor ingest --doc-id LOW_01  --title "..." --file rough_news.txt     --tier low  --genre news --pool sealed

# Ingest dirty counter-examples (logic contradictions, heavy AI tone) and published corrections/errata
$RP --target <SKILL_REPO> conveyor ingest --doc-id ERR_01 --title "..." --file dirty_or_correction.txt --tier high --genre news \
  --source-kind official_errata --pool sealed \
  --errata-json '{"expected_verdict":"FAIL","expected_rubric_ids":["R1.1"],"error_summary":"Line items sum to 165, not 180"}'

# Strictly one-way promotion: sealed -> eval -> calibrate
$RP --target <SKILL_REPO> conveyor promote --doc-ids HIGH_01,MID_01,LOW_01,ERR_01 --to-pool eval
$RP --target <SKILL_REPO> conveyor promote --doc-ids HIGH_01,MID_01,LOW_01,ERR_01 --to-pool calibrate

# Export permanent disjoint stratified dev and val splits
$RP --target <SKILL_REPO> conveyor export-calibration --split val --out cal_val.json
$RP --target <SKILL_REPO> conveyor export-calibration --split dev --out cal_dev.json
```

### Stage 1 · Outer Loop: Calibrate Your Host Models
`val` certification strictly requires `coverage_rate >= 0.95`, `pos_n >= 1`, `neg_n >= 1`, `defect_recall >= 0.80`, `weighted_fpr <= 0.10`, zero high-tier `P0` false positives, and zero rubric/severity-cap violations:

```bash
# Checklist calibration (repeat --verdicts per shard & per host model)
$RP --target <SKILL_REPO> calibrate export --split val --mode checklist --ground-truth cal_val.json --shard-size 5 --out-dir /tmp/redpen_cal_chk
$RP --target <SKILL_REPO> calibrate import --packet-dir /tmp/redpen_cal_chk \
  --verdicts model_a@fam_a=/tmp/redpen_cal_chk/out_a_s1.json \
  --verdicts model_b@fam_b=/tmp/redpen_cal_chk/out_b_s1.json

# Adversarial checklist-free ("Strict Recipient") calibration
$RP --target <SKILL_REPO> calibrate export --split val --mode open --open-persona strict_recipient --ground-truth cal_val.json --shard-size 5 --out-dir /tmp/redpen_cal_open
$RP --target <SKILL_REPO> calibrate import --packet-dir /tmp/redpen_cal_open \
  --verdicts model_a@fam_a=/tmp/redpen_cal_open/out_a_s1.json \
  --verdicts model_b@fam_b=/tmp/redpen_cal_open/out_b_s1.json

# Real-vs-Real (Gold-vs-Gold) anti-bias audit & Caliper Health Scorecard
$RP --target <SKILL_REPO> reconstruct gvg-export --pools calibrate --max-pairs 6 --shard-size 4 --out-dir /tmp/redpen_gvg
$RP --target <SKILL_REPO> reconstruct gvg-import --packet-dir /tmp/redpen_gvg \
  --verdicts model_a@fam_a=/tmp/redpen_gvg/out_a_s1.json
$RP --target <SKILL_REPO> caliper-health --markdown
```

### Stage 2 · Inner Loop: Isolated Sandbox Evolution & Dual-Channel Evaluation
```bash
# 1. Create isolated temporary repo (falls back cleanly to WORKING_TREE if non-git)
$RP --target <SKILL_REPO> sandbox create --baseline HEAD --out-dir /tmp/redpen_sandbox

# 2. Extract structure-free dirty briefs -> holdout.json inside <state_dir>/datasets/
$RP --target <SKILL_REPO> reconstruct extract-export --doc report:real1.txt --shard-size 4 --out-dir /tmp/redpen_ext
$RP --target <SKILL_REPO> reconstruct extract-import --packet-dir /tmp/redpen_ext --briefs-json /tmp/redpen_ext/briefs_s1.json

# 3. Export per-case blind briefs -> draft 1 case per fresh writer session -> merge drafts.json
$RP --target <SKILL_REPO> reconstruct draft-export --dataset ~/.config/redpen/profiles/<skill>/datasets/holdout.json --out-dir /tmp/redpen_draft
$RP --target <SKILL_REPO> reconstruct draft-import \
  --arm-a-json /tmp/redpen_draft/arm_a_REC_01.json \
  --arm-b-json /tmp/redpen_draft/arm_b_REC_01.json

# 4. Dual-channel blind audit (physical split: blind_checklist/ vs blind_open/)
$RP --target <SKILL_REPO> audit-export --drafts-json ~/.config/redpen/profiles/<skill>/datasets/drafts.json \
  --dataset ~/.config/redpen/profiles/<skill>/datasets/holdout.json --shard-size 5 --out-dir /tmp/redpen_audit
$RP --target <SKILL_REPO> audit-import --packet-dir /tmp/redpen_audit \
  --checklist-verdicts model_a@fam_a=/tmp/redpen_audit/chk_a_s1.json \
  --checklist-verdicts model_b@fam_b=/tmp/redpen_audit/chk_b_s1.json \
  --open-verdicts model_b@fam_b=/tmp/redpen_audit/open_b_s1.json \
  --require-certified --writer-view

# 5. Pairwise AB/BA & Paired Turing discrimination (cluster-bootstrapped 95% CI per unique case)
$RP --target <SKILL_REPO> reconstruct ab-export --dataset ~/.config/redpen/profiles/<skill>/datasets/holdout.json \
  --drafts-json ~/.config/redpen/profiles/<skill>/datasets/drafts.json --shard-size 4 --out-dir /tmp/redpen_ab
$RP --target <SKILL_REPO> reconstruct ab-import --packet-dir /tmp/redpen_ab \
  --verdicts model_a@fam_a=/tmp/redpen_ab/ab_a_s1.json --verdicts model_b@fam_b=/tmp/redpen_ab/ab_b_s1.json --writer-view

$RP --target <SKILL_REPO> reconstruct turing-export --dataset ~/.config/redpen/profiles/<skill>/datasets/holdout.json \
  --drafts-json ~/.config/redpen/profiles/<skill>/datasets/drafts.json --shard-size 4 --out-dir /tmp/redpen_turing
$RP --target <SKILL_REPO> reconstruct turing-import --packet-dir /tmp/redpen_turing \
  --verdicts model_a@fam_a=/tmp/redpen_turing/t_a_s1.json --verdicts model_b@fam_b=/tmp/redpen_turing/t_b_s1.json --writer-view

# 6. Inspect diff & promote ONLY if all gates pass (else clean)
$RP --target <SKILL_REPO> sandbox diff --sandbox /tmp/redpen_sandbox
$RP --target <SKILL_REPO> sandbox promote --sandbox /tmp/redpen_sandbox
$RP --target <SKILL_REPO> sandbox clean --sandbox /tmp/redpen_sandbox
```

### Stage 3 · Governance, Watchlist, Human Edit Diff & Multimodal Checks
```bash
$RP --target <SKILL_REPO> watchlist list --ready
$RP --target <SKILL_REPO> anchor-diff extract --draft draft.txt --final human_final.txt --case-id H1
$RP --target <SKILL_REPO> visual inspect report.docx
$RP --target <SKILL_REPO> measure --diff-against HEAD
```
*(Single-genre or single-family hosts can lower `watchlist_min_genres` / `watchlist_min_families` to `1` in `<state_dir>/config.json`, or use `watchlist promote --force` once corroborated across independent rounds.)*

See `references/calibration-sop.md`, `references/adversarial-review.md`, `references/promotion-and-governance.md`, and the JSON contract schemas in `references/*.schema.json`.

## Hard Boundaries
- Never let any blind reviewer read `<state_dir>`, `holdout.json`, `ground_truth*.json`, or the target skill's `SKILL.md` / `references/`.
- Never place `holdout.json` inside `/tmp/redpen_sandbox/`.
- If the orchestrator reads raw subagent verdicts directly, never let that same tainted session edit `arm_b_candidate/` — spawn a clean writer subagent given ONLY `--writer-view` output.
- Always run reviews and drafting directly on the host harness's models inside isolated subagents or clean sessions.
