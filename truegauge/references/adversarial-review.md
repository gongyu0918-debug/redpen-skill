# Dual-Channel Cold Review & Adversarial Discovery SOP

TrueGauge splits evaluation into two complementary channels that operate under strict writer-reviewer isolation.

## 1. Writer-Reviewer Isolation

- Store rubrics, calibration sets, holdout datasets, answer keys (`packets/`), and per-case verdicts strictly inside the external sidecar directory (`~/.config/truegauge/profiles/<skill>/`), and isolate candidate edits inside a temporary `sandbox` workspace (`arm_a_baseline/` vs `arm_b_candidate/`) until verified.
- Every packet export writes ONLY label-free sharded review files (`blind/shards/`, `blind_checklist/shards/`, `blind_open/shards/`) into `--out-dir` with zero answer keys or latency telemetry inside the blind packet. Run each shard in a fresh isolated host subagent or clean session with web search disabled and zero access to `<state_dir>`, `SKILL.md`, rule files, or writer reasoning traces.
- Pass `--writer-view` when returning results to the skill-editing thread. If the orchestrator handled raw replies from read-only subagents, spawn a separate uncontaminated writer subagent given ONLY `--writer-view` output to edit `arm_b_candidate/`.

## 2. In-Rubric Floor vs. Out-of-Rubric Discovery

- **In-Rubric Checklist Review (`checklist`)**: Audits drafts against a frozen JSON rubric. Enforces severity caps (style and practice rules can never trigger `P0`) and snaps findings to canonical failure-mode IDs. Its job is regression protection.
- **Out-of-Rubric Adversarial Review (`open`)**: Uses a short, checklist-free adversarial persona — such as `strict_recipient` ("Strict Recipient"), `strict_academic` (anonymous strict peer reviewer with anti-plagiarism protection and strict AI-fingerprint scrutiny), or `strict_editor`. Its objective opposes the writer's: presume the draft was AI-written and find concrete, quote-backed evidence of machine smoothness, authority drift, hollow padding, or factual flaws. If none exist, pass honestly.

## 3. North-Star Metrics & Anti-Gaming Guards

Single-draft pass rates are treated as a **floor gate only**. Real progress is tracked on fresh batches (`>= 12` unseen cases, `--run-kind progress`) using:
- **Paired Turing Fool Rate**: Symmetrically de-artifacted Real-vs-AI AB/BA discrimination (target approaches `50%`).
- **Fact Token Retention** (`fact_token_recall`) and **Positive Readiness** (`decision_readiness_1_5`).
- **Domain-Aware Length Guard**: Detects both timid shrinkage (`< 0.70x`) and expansion bloat (e.g., `> 1.18x` for concise official/legal prose, while allowing `0.85–1.50x` for thorough academic unfolding) plus `CONVERGENCE_TO_MIDDLE_BIAS` (short drafts padded longer while long drafts shrink).
- **Goodhart Alarm (`gaming_alarm`)**: Fires automatically if penalty counts drop while draft length collapses, fact retention drops, readiness drops, or skill reference files stop being read.
