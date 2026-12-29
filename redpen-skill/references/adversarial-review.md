# Dual-Channel Cold Review & Adversarial Discovery SOP

RedPen splits evaluation into two complementary channels that operate under strict writer-reviewer isolation.

## 1. Writer-Reviewer Isolation

- Store rubrics, calibration sets, holdout datasets, answer keys (`packets/`), and per-case verdicts strictly inside the external sidecar directory (`~/.config/redpen/profiles/<skill>/`), and isolate candidate edits inside a temporary `sandbox` workspace (`arm_a_baseline/` vs `arm_b_candidate/`) until verified.
- Every packet export replaces real identifiers with shuffled, channel-scoped opaque IDs (`CHK_...`, `OPN_...`, `T_...`, `CMP_...`), splits opposite A/B orientations into separate shard files (`pass1` vs `pass2`), and writes ONLY label-free review files into `--out-dir` with zero answer keys or latency telemetry inside the blind packet. Run each shard in a fresh isolated host subagent or clean session with web search disabled and zero access to `<state_dir>`, `SKILL.md`, rule files, or writer reasoning traces.
- Pass `--writer-view` when returning results to the skill-editing thread (aggregate category counts and metrics only — zero per-case transcripts or raw clue excerpts). If the orchestrator handled raw replies from read-only subagents, spawn a separate uncontaminated writer subagent given ONLY `--writer-view` output to edit `arm_b_candidate/`.
- Production `--require-certified` audits require BOTH checklist and adversarial open channels; checklist-only runs are marked exploratory and ineligible for progress curves or verified promotion.
- Pass `--sandbox <dir>` on `audit-import`, `ab-import`, and `turing-import` so passing verification gates are cryptographically bound to `arm_b_candidate`'s exact content tree hash before `sandbox promote`.

## 2. In-Rubric Floor vs. Out-of-Rubric Discovery

- **In-Rubric Checklist Review (`checklist`)**: Audits drafts against a frozen JSON rubric. Enforces severity caps (style and practice rules can never trigger `P0`) and snaps findings to canonical failure-mode IDs. Its job is regression protection.
- **Out-of-Rubric Adversarial Review (`open`)**: Uses a short, checklist-free dual-track persona (`strict_recipient` / `strict_academic` / `strict_editor`) with optional `incoming_context` (what the recipient already sent or knows):
  - **Track 1 (Rejection Gate)**: Presume the draft may be AI-written and reject ONLY for concrete, quote-backed blocking flaws; pass honestly if ready to act on.
  - **Track 2 (Minimal Red-Pen Surgery `redpen_edits`)**: Even when `verdict` is `PASS`, list minimal `DELETE` / `REPLACE` / `INSERT` strokes a real director would make before signing (e.g., deleting redundant restatement of `incoming_context`, superfluous pronouns, or role/order slips). Strict anti-paraphrase ban: return `[]` on crisp authoritative originals (enforced by `clean_redpen_churn_rate <= 8%`).

## 3. North-Star Metrics & Anti-Gaming Guards

Single-draft pass rates are treated as a **floor gate only**. Real progress is tracked on fresh batches (`>= 12` unseen cases, `--run-kind progress`) using:
- **Paired Turing Fool Rate (`clean_turing_fool_rate`)**: Symmetrically de-artifacted Real-vs-AI AB/BA discrimination excluding carrier-contaminated pairs from the clean denominator (target approaches `50%`, with `raw_turing_fool_rate` and `carrier_contaminated_pairs` reported transparently).
- **Red-Pen Delete Ratio (`avg_substantive_delete_ratio`) & Human Surplus (`human_surplus_findings`)**: Tracks how much redundant text the strict recipient crosses out and how many real issues humans still spot beyond the machine reviewer (target -> `0`).
- **Fact Token Retention** (`fact_token_recall`) and **Positive Readiness** (`decision_readiness_1_5`).
- **Domain-Aware Length Guard**: Detects both timid shrinkage (`< 0.70x`) and expansion bloat (e.g., `> 1.18x` for concise official/legal prose, while allowing `0.85–1.50x` for thorough academic unfolding) plus `CONVERGENCE_TO_MIDDLE_BIAS` (short drafts padded longer while long drafts shrink).
- **Goodhart Alarm (`gaming_alarm`)**: Fires automatically if penalty counts drop while draft length collapses, fact retention drops, readiness drops, or skill reference files stop being read.
