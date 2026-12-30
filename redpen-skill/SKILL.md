---
name: redpen-skill
description: >-
  Double-loop calibration and adversarial evaluation skill (RedPen / 淬文) for building, debugging,
  refining rules, and iterating on non-deterministic language and writing skills (official documents,
  academic papers, news, memos, social posts, reports). Activate whenever the user wants to calibrate
  reviewers/calipers against external real-world corpora and frozen counter-examples, run isolated
  blind cold review or Strict Recipient adversarial audits, run deterministic zero-FP corpus gates,
  run dirty-brief reconstruction AB/BA or Paired Turing / Gold-vs-Gold anti-bias tests, inspect a
  Caliper Health Scorecard, manage a two-strike watchlist, check human-edit diffs, audit generated
  writing-skill DOCX/XLSX visual/structural artifacts, or evolve writing-skill rules safely in an
  isolated sandbox without contaminating the live repository.
  当用户提到 RedPen、红笔、淬文、飞轮，或要对写作类 Skill 做冷审校准、盲审评测、严格收稿员对抗测试、
  真稿抽料重建、同题试写、AB/BA 或配对图灵测试、检验这轮改动有没有写得更好、跑零误报门禁（corpus-gate）、
  查卡尺健康表、管观察名单两击晋升、核验改稿复发率与真实交付速度、做公文排版/GB/T 9704/DOCX/XLSX
  视觉排版冷审、校验专家路由或在隔离沙箱中迭代优化写作规则时自动触发。
---

# RedPen (`redpen-skill`)

Dedicated Agent Skill and zero-dependency local Python engine (`<SKILL_DIR>/scripts/redpen.py`, Python 3.10+ stdlib only) for building, debugging, fixing rules, and rapidly iterating language and writing skills directly on your host harness's models.

> Define a shell function that works identically on **zsh** (macOS default) and **bash**:
> ```bash
> rp() { python3 "<SKILL_DIR>/scripts/redpen.py" "$@"; }
> ```
> Default external sidecar state lives in `<STATE_DIR>` (`~/.config/redpen/profiles/<skill>`). If your host restricts writes outside the workspace (e.g. Codex `--sandbox workspace-write`), set `export REDPEN_HOME="$PWD/.redpen_state"` (keep it gitignored — RedPen automatically excludes `.redpen_state/` from sandboxes) so `<STATE_DIR>` resolves to `$REDPEN_HOME/profiles/<skill>`, and place `--out-dir` inside a host-readable scratch folder.

---

## Step 0 · Always Start or Resume with `status --markdown`

Whenever you start working on a target writing skill — or resume across turns/sessions — run `status --markdown` first. It is strictly read-only (works even before `init`), lists pending unimported packets and exact shard paths, active rubric certifications, blockers, and copy-paste next commands:

```bash
rp --target <SKILL_REPO> status --markdown
```

---

## Mandatory Rule: Calibrate the Ruler Before Editing Any Writing Skill

Before using `redpen-skill` to iterate on a target writing skill (for example, a News Writing Assistant):
1. Clean, screen, and tier authentic real-world articles for that domain — e.g., top-tier outlets / renowned journalists / high-traffic benchmark stories as `high`, general outlets / regular reporters / mid-traffic stories as `medium`, and rougher pieces as `low` — stripping out ad embeds, sponsored advertorials, and web chrome. To steer the skill toward a specific style, load more high-quality originals in that target style into the `high` tier dataset.
2. Pair them with **frozen** external counter-examples — published corrections/errata, objective factual/logical contradictions, or universally poor baseline drafts. **Never label your own Skill's drafts as "AI" and feed them into the calibration set**: doing so trains reviewers to hunt surface fingerprints instead of real writing quality, makes the ruler drift with every Skill version, and drives false positives up on high-tier real documents.
3. Run Outer-Loop Calibration until **high-tier real articles reliably PASS while frozen counter-examples reliably FAIL with accurate defect localization**, and pass Gold-vs-Gold anti-bias checks for every Turing judge. Only then unlock Inner-Loop sandbox rule evolution, targeting higher **Paired Turing fool rate** and **fact token retention** with zero Goodhart gaming alarms (never optimize for standalone pass rate alone).

---

## Host-Harness Isolation & Anti-Bias Protocol (Works on Any Agent Host)

RedPen enforces **four structural guarantees** across Antigravity, Codex, OpenCode, DeepSeek Harness, WorkBuddy, Claude Code, Cursor, or any `SKILL.md` host:

1. **Opaque Blind IDs & Externalized Answer Keys**:
   - Every `export` replaces real identifiers (such as `VAL_CLEAN_01`, `errata_real_03`) with shuffled, channel-scoped opaque packet-local IDs (`BLIND_...`, `CHK_...`, `OPN_...`, `T_...`, `CMP_...`).
   - All answer keys, real ID mappings, and holdout datasets live strictly inside `<STATE_DIR>/packets/` and `<STATE_DIR>/datasets/`, never inside `--out-dir` or `/tmp/redpen_sandbox/`.
2. **Separated Orientation Shards & Indistinguishable Controls**:
   - Pairwise `ab-export`, `turing-export`, and `gvg-export` randomize A/B slot assignment per pair and place Pass 1 and Pass 2 in **separate shard files** (`shards/shard_01.json` .. `shard_k.json`) so a reviewer never sees both orientations in one call.
   - `gvg-export` uses identical opaque `T_xxx` IDs and identical neutral Paired Turing framing so judges cannot tell control pairs apart from real Turing pairs.
   - Draft **one case per fresh writer subagent call** (`cases/<case_id>.json`) and merge via repeatable `--arm-a-json` / `--arm-b-json` (or incrementally with `--merge`). Pass `--wall-sec` or `--telemetry-json` from the host to record verified latency telemetry; uninstrumented runs are honestly flagged `telemetry_valid: false`.
3. **Strict Validation — Zero Silent Fallbacks**:
   - Missing or invalid `verdict`, `human_pick`, `winner`, or blank evidence quotes/reasons are strictly **rejected** (never silently turned into `PASS`, `UNSURE`, or `TIE`).
   - Production `--require-certified` audits enforce **both** checklist and adversarial open channels, bound to the active rubric version and evidence-verified `val` coverage `>= 95%`.
4. **Tainted-Orchestrator & Snapshot-Bound Sandbox Promotion**:
   - If a read-only subagent returns raw verdicts in its reply to the orchestrator, **that orchestrator session is tainted** — spawn a separate clean writer subagent given ONLY `--writer-view` aggregate output and `arm_b_candidate/`.
   - `sandbox create` strips `.git`, `.redpen`, `.flywheel`, `.redpen_state`, `eval/review`, `eval/runs`, and any answer-key files.
   - `sandbox promote` verifies `--target` matches the sandbox, checks rule character budgets, and **refuses promotion** unless `arm_b_candidate` carries a passing evaluation stamped with `--sandbox` whose content tree hash still matches (never modified after judging).

---

## End-to-End Host-Native Command Reference

### Stage 0 · Initialize Sidecar & 4-Pool Real-Document + Counter-Example Conveyor
`init` creates a 4-dimension starter rubric for `--domain` (`general_writing`, `official_writing`, `academic_writing`, or custom). Both Chinese and English genres and authority tiers are supported automatically (or via `conveyor.genre_rules` / `conveyor.tier_rules` in `config.json`). Keep separate documents in `eval` (for inner-loop reconstruction) vs. `calibrate` (with `>= 2` same-genre/tier real docs so both `val`/`dev` splits and Gold-vs-Gold pairing stay populated):

```bash
rp --target <SKILL_REPO> init --domain general_writing

# Ingest cleaned unmodified real controls (exclude ads/advertorials) + separate eval docs
rp --target <SKILL_REPO> conveyor ingest --doc-id HIGH_01 --title "..." --file top_media_news_1.txt --tier high   --genre news --pool sealed
rp --target <SKILL_REPO> conveyor ingest --doc-id HIGH_02 --title "..." --file top_media_news_2.txt --tier high   --genre news --pool sealed
rp --target <SKILL_REPO> conveyor ingest --doc-id MID_01  --title "..." --file regular_news_1.txt   --tier medium --genre news --pool sealed
rp --target <SKILL_REPO> conveyor ingest --doc-id MID_02  --title "..." --file regular_news_2.txt   --tier medium --genre news --pool sealed
rp --target <SKILL_REPO> conveyor ingest --doc-id LOW_01  --title "..." --file rough_news_1.txt     --tier low    --genre news --pool sealed
rp --target <SKILL_REPO> conveyor ingest --doc-id EVAL_01 --title "..." --file fresh_news_1.txt     --tier high   --genre news --pool sealed
rp --target <SKILL_REPO> conveyor ingest --doc-id EVAL_02 --title "..." --file fresh_news_2.txt     --tier medium --genre news --pool sealed

# Ingest frozen dirty counter-examples, published errata, and subtle human_miss red-pen controls
rp --target <SKILL_REPO> conveyor ingest --doc-id ERR_01 --title "..." --file dirty_or_correction_1.txt --tier high --genre news \
  --source-kind official_errata --pool sealed \
  --errata-json '{"expected_verdict":"FAIL","expected_rubric_ids":["R1.1"],"error_summary":"Line items sum to 165, not 180"}'
rp --target <SKILL_REPO> conveyor ingest --doc-id ERR_02 --title "..." --file dirty_or_correction_2.txt --tier high --genre news \
  --source-kind official_errata --pool sealed \
  --errata-json '{"expected_verdict":"FAIL","expected_rubric_ids":["R2.1"],"error_summary":"Unapproved decision announced as final"}'
rp --target <SKILL_REPO> conveyor ingest --doc-id HM_01 --title "..." --file subtle_human_miss_1.txt --tier high --genre news \
  --source-kind human_miss --pool calibrate --incoming-context "Summary of facts recipient already knows" \
  --human-miss-json '{"expected_verdict":"PASS","expected_edit_categories":["redundancy_restating_incoming"],"expected_edit_keywords":["restates","redundant"]}'

# Strictly one-way promotion: sealed -> eval (keep EVAL_* in eval; promote calibration controls -> calibrate)
rp --target <SKILL_REPO> conveyor promote --doc-ids HIGH_01,HIGH_02,MID_01,MID_02,LOW_01,ERR_01,ERR_02,EVAL_01,EVAL_02 --to-pool eval
rp --target <SKILL_REPO> conveyor promote --doc-ids HIGH_01,HIGH_02,MID_01,MID_02,LOW_01,ERR_01,ERR_02 --to-pool calibrate

# Export permanent disjoint stratified dev and val splits, plus eval_batch.json for inner-loop extraction
rp --target <SKILL_REPO> conveyor export-calibration --split val --out cal_val.json
rp --target <SKILL_REPO> conveyor export-calibration --split dev --out cal_dev.json
rp --target <SKILL_REPO> conveyor export-eval --max-docs 12 --out eval_batch.json
```

### Stage 1 · Outer Loop: Calibrate Your Host Models (Continuous Ratchet)
`val` certification strictly requires `coverage_rate >= 0.95`, `pos_n >= 1`, `neg_n >= 1`, `defect_recall >= 0.80`, checklist `defect_localization_recall >= 0.50` (with non-empty `expected_rubric_ids`), `weighted_fpr <= 0.10`, zero high-tier `P0` false positives, zero length tail distortion (`length_distortion_alarm == false`), non-inverted tier monotonicity (`tier_monotonicity_ok != false`), active dual-track `open_persona_sha256` binding, `hard_human_miss_recall >= 0.70` & `clean_redpen_churn_rate <= 0.08` on `human_miss` controls, and zero rubric/schema/severity-cap violations. `status --markdown` and `caliper-health --markdown` automatically re-engage the Outer Loop (`NEEDS_OUTER_RECALIBRATION`) whenever a Caliber Blindness Scissor fires (single-draft prose pass `>= 90%` while Paired Turing `< 25%`), unresolved human surplus is logged, or `>= 3` out-of-rubric watchlist modes accumulate:

```bash
# Checklist calibration (repeat --verdicts for EVERY shard & EVERY host model)
rp --target <SKILL_REPO> calibrate export --split val --mode checklist --ground-truth cal_val.json --shard-size 5 --out-dir /tmp/redpen_cal_chk
rp --target <SKILL_REPO> calibrate import --packet-dir /tmp/redpen_cal_chk \
  --verdicts model_a@fam_a=/tmp/redpen_cal_chk/out_a_s01.json \
  --verdicts model_b@fam_b=/tmp/redpen_cal_chk/out_b_s01.json

# Adversarial checklist-free calibration (auto-resolves strict_recipient / strict_academic / strict_editor + newsroom desk; auto-escalates upon pass saturation to 4-lens guilt-presumption [liability_authority, focus_drift_intrusion, logic_mindset, ai_form_overengineering] + gold-benchmark reverse-proof)
rp --target <SKILL_REPO> calibrate export --split val --mode open --ground-truth cal_val.json --shard-size 5 --out-dir /tmp/redpen_cal_open
rp --target <SKILL_REPO> calibrate import --packet-dir /tmp/redpen_cal_open \
  --verdicts model_a@fam_a=/tmp/redpen_cal_open/out_a_s01.json \
  --verdicts model_b@fam_b=/tmp/redpen_cal_open/out_b_s01.json

# Real-vs-Real (Gold-vs-Gold) anti-bias audit: use a neutral output path; 4 pairs at shard-size 4 = 2 orientation shards (s01 pass1 + s02 pass2)
rp --target <SKILL_REPO> reconstruct gvg-export --pools calibrate,retired --max-pairs 4 --shard-size 4 --out-dir /tmp/redpen_pair_check
rp --target <SKILL_REPO> reconstruct gvg-import --packet-dir /tmp/redpen_pair_check \
  --verdicts model_a@fam_a=/tmp/redpen_pair_check/out_a_s01.json \
  --verdicts model_a@fam_a=/tmp/redpen_pair_check/out_a_s02.json \
  --verdicts model_b@fam_b=/tmp/redpen_pair_check/out_b_s01.json \
  --verdicts model_b@fam_b=/tmp/redpen_pair_check/out_b_s02.json
# Strictly read-only scorecard (pass --write or --out-dir to persist files)
rp --target <SKILL_REPO> caliper-health --markdown
```

### Stage 2 · Inner Loop: Isolated Sandbox Evolution & Dual-Channel Verification
```bash
# 1. Create isolated temporary sandbox (strips .git and exam files; falls back to WORKING_TREE if non-git)
rp --target <SKILL_REPO> sandbox create --baseline HEAD --out-dir /tmp/redpen_sandbox

# 2. Apply candidate rule edits ONLY inside /tmp/redpen_sandbox/arm_b_candidate/ (never edit arm_a_baseline/)
#    and verify character budget delta:
rp --target <SKILL_REPO> sandbox diff --sandbox /tmp/redpen_sandbox

# 3. Extract structure-free dirty briefs from eval_batch.json (or --doc) -> <STATE_DIR>/datasets/holdout.json
rp --target <SKILL_REPO> reconstruct extract-export --eval-json eval_batch.json --shard-size 4 --out-dir /tmp/redpen_ext
rp --target <SKILL_REPO> reconstruct extract-import --packet-dir /tmp/redpen_ext --briefs-json /tmp/redpen_ext/briefs_s01.json

# 4. Export per-case blind briefs -> draft 1 case per fresh writer session -> merge & bind --sandbox snapshot hash
rp --target <SKILL_REPO> reconstruct draft-export --dataset <STATE_DIR>/datasets/holdout.json --out-dir /tmp/redpen_draft
rp --target <SKILL_REPO> reconstruct draft-import --packet-dir /tmp/redpen_draft --sandbox /tmp/redpen_sandbox \
  --arm-a-json /tmp/redpen_draft/arm_a_EVAL_01.json --arm-a-json /tmp/redpen_draft/arm_a_EVAL_02.json \
  --arm-b-json /tmp/redpen_draft/arm_b_EVAL_01.json --arm-b-json /tmp/redpen_draft/arm_b_EVAL_02.json \
  --wall-sec arm_a:EVAL_01=35.2 --wall-sec arm_b:EVAL_01=31.8 --wall-sec arm_a:EVAL_02=29.4 --wall-sec arm_b:EVAL_02=27.1

# 5. Dual-channel blind audit (lock --sandbox at export AND import; latest-per-gate promotion check)
rp --target <SKILL_REPO> audit-export --drafts-json <STATE_DIR>/datasets/drafts.json \
  --dataset <STATE_DIR>/datasets/holdout.json --sandbox /tmp/redpen_sandbox --shard-size 5 --out-dir /tmp/redpen_audit
rp --target <SKILL_REPO> audit-import --packet-dir /tmp/redpen_audit \
  --checklist-verdicts model_a@fam_a=/tmp/redpen_audit/chk_a_s01.json \
  --checklist-verdicts model_b@fam_b=/tmp/redpen_audit/chk_b_s01.json \
  --open-verdicts model_b@fam_b=/tmp/redpen_audit/open_b_s01.json \
  --require-certified --sandbox /tmp/redpen_sandbox --writer-view

# 6. Pairwise AB/BA & Paired Turing discrimination (pass EVERY pass1 + pass2 shard; e.g. <=4 pairs at shard-size 4 = s01 + s02; lock --sandbox)
rp --target <SKILL_REPO> reconstruct ab-export --dataset <STATE_DIR>/datasets/holdout.json \
  --drafts-json <STATE_DIR>/datasets/drafts.json --sandbox /tmp/redpen_sandbox --shard-size 4 --out-dir /tmp/redpen_ab
rp --target <SKILL_REPO> reconstruct ab-import --packet-dir /tmp/redpen_ab \
  --verdicts model_a@fam_a=/tmp/redpen_ab/ab_a_s01.json --verdicts model_a@fam_a=/tmp/redpen_ab/ab_a_s02.json \
  --verdicts model_b@fam_b=/tmp/redpen_ab/ab_b_s01.json --verdicts model_b@fam_b=/tmp/redpen_ab/ab_b_s02.json \
  --sandbox /tmp/redpen_sandbox --writer-view

rp --target <SKILL_REPO> reconstruct turing-export --dataset <STATE_DIR>/datasets/holdout.json \
  --drafts-json <STATE_DIR>/datasets/drafts.json --sandbox /tmp/redpen_sandbox --shard-size 4 --out-dir /tmp/redpen_turing
rp --target <SKILL_REPO> reconstruct turing-import --packet-dir /tmp/redpen_turing \
  --verdicts model_a@fam_a=/tmp/redpen_turing/t_a_s01.json --verdicts model_a@fam_a=/tmp/redpen_turing/t_a_s02.json \
  --verdicts model_b@fam_b=/tmp/redpen_turing/t_b_s01.json --verdicts model_b@fam_b=/tmp/redpen_turing/t_b_s02.json \
  --sandbox /tmp/redpen_sandbox --writer-view

# 7. Promote ONLY after all required latest snapshot-bound gates pass (default: audit + ab + turing; refuses unevaluated, incomplete, failed, or modified sandboxes)
rp --target <SKILL_REPO> sandbox diff --sandbox /tmp/redpen_sandbox
rp --target <SKILL_REPO> sandbox promote --sandbox /tmp/redpen_sandbox
rp --target <SKILL_REPO> sandbox clean --sandbox /tmp/redpen_sandbox
```

### Stage 3 · Governance, Deterministic Corpus Gates, Watchlist, Human Diff & Visual Checks
```bash
# Deterministic zero-judge corpus FP gate & error-injection script benchmark
rp --target <SKILL_REPO> corpus-gate
rp --target <SKILL_REPO> corpus-gate --bench-dataset /path/to/error_injection.json

# Watchlist, open-vs-checklist diff, human edit diff & character budget
rp --target <SKILL_REPO> watchlist list --ready
rp --target <SKILL_REPO> open-diff <STATE_DIR>/runs/<run>/verdicts.jsonl <STATE_DIR>/runs/<run>/open_verdicts.jsonl
rp --target <SKILL_REPO> anchor-diff extract --draft draft.txt --final human_final.txt --case-id H1
rp --target <SKILL_REPO> measure --diff-against HEAD

# Multimodal DOCX/XLSX inspection (uses profile visual.render_cmd / visual.structural_audit_cmd + CJK fontconfig)
rp --target <SKILL_REPO> visual inspect report.docx
rp --target <SKILL_REPO> visual inspect workbook.xlsx
rp --target <SKILL_REPO> visual calibrate visual_verdicts.jsonl --ground-truth visual_gt.json
rp --target <SKILL_REPO> visual merge <STATE_DIR>/runs/<run>/verdicts.jsonl visual_verdicts.jsonl
```
*(Single-genre or single-family hosts can lower `watchlist_min_genres` / `watchlist_min_families` to `1` in `<STATE_DIR>/config.json`, or use `watchlist promote --force` once corroborated across independent rounds.)*

See `references/calibration-sop.md`, `references/adversarial-review.md`, `references/promotion-and-governance.md`, and the JSON contract schemas in `references/*.schema.json`.

## Hard Boundaries
- Never let any blind reviewer read `<STATE_DIR>`, `holdout.json`, `ground_truth*.json`, or the target skill's `SKILL.md` / `references/`.
- Never place `holdout.json` inside `/tmp/redpen_sandbox/`.
- If the orchestrator reads raw subagent verdicts directly, never let that same tainted session edit `arm_b_candidate/` — spawn a clean writer subagent given ONLY `--writer-view` output.
- Always run reviews and drafting directly on the host harness's models inside isolated subagents or clean sessions.
