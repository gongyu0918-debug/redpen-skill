# TrueGauge Methodology: Double-Loop Calibration for Non-Deterministic Writing Skills

## 1. The Core Problem: Evaluating Skills Without Unit Tests

When you build a coding skill, compilers and test suites tell you immediately whether an edit made things better or worse. When you build a writing skill — drafting official correspondence, academic manuscripts, legal memos, or postmortems — no deterministic oracle defines the single "correct" text.

Teams typically progress through four stages before realizing why naive evaluation stalls:

1. **Manual Review Against Reference Samples**: Early on, comparing drafts against real documents by eye works well. However, human attention does not scale across dozens of genres, and regressions sneak in whenever rules grow.
2. **Structured Multi-Dimension LLM Cold Review**: Introducing an independent LLM reviewer with a structured rubric — for example, a 9-dimension official writing checklist or a 7-dimension academic checklist — lifts the skill from ad-hoc patches to coherent domain logic.
3. **Adversarial Checklist-Free Testing**: A rubric can only guard against failure modes you already know how to write down. To uncover blind spots hidden in latent prose patterns, TrueGauge pairs the frozen checklist (**in-rubric**, guarding against regressions) with a checklist-free **Adversarial Tester** — the **Strict Recipient** (**out-of-rubric**, discovering what truly needs to improve). Its objective opposes the skill's: presume the draft was AI-generated and hunt for quote-backed evidence of machine smoothness, subtle authority overreach, hollow padding, or domain-specific flaws. For academic writing, the adversarial reviewer also protects legitimate anti-plagiarism paraphrasing and thorough unfolding while hunting tightly for AI discourse fingerprints.
4. **Calibrating the Caliper Itself**: Relying on an uncalibrated LLM judge or adversarial tester creates a closed loop where AI grades AI. TrueGauge breaks that circle with an outer calibration loop anchored in unmodified, authority-tiered real-world documents, published errata, real-vs-real Turing checks, and real human edit diffs.

## 2. Outer Loop: Calibrating the Measuring Instrument

### 2.1 Four-Pool One-Way Conveyor
Every real-world document belongs to one of four pools that transition strictly forward:

```text
sealed  --->  eval  --->  calibrate  --->  retired
```

- `sealed`: Unseen documents reserved for pre-release checks.
- `eval`: Active evaluation set used to score candidate skill edits.
- `calibrate`: Documents retired from skill evaluation and reused to calibrate judges and tune rubrics.
- `retired`: Historical clean floor for regression checks.

`conveyor.py` rejects backward transitions and refuses to export `sealed` or `eval` documents into calibration manifests.

### 2.2 Authority-Tiered Weighted False-Positive Rate
Real-world documents are not uniformly flawless. Treating a hurriedly written grassroots note as equal to a flagship ministerial publication causes false alarms on valid reviewer critiques. TrueGauge assigns three weights:

- `high` (`1.0`): Flagship authoritative sources — strict `P0 = 0` false-positive floor.
- `medium` (`0.6`): Standard institutional publications.
- `low` (`0.25`): Baseline or grassroots sources — checks that a good judge flags more issues in low-tier texts than in high-tier texts (monotonic discrimination).

### 2.3 Real Errata Recall & Gold-vs-Gold Anti-Bias
- **Real Errata Recall**: Published official correction notices and journal corrigenda provide realistic, low-density real-world errors rather than cartoonish injected mistakes.
- **Gold-vs-Gold Turing Audit**: Pairing two unmodified real documents of the same genre and tier verifies that a Turing judge does not pick shorter texts automatically, make high-confidence false AI accusations, or cheat via residual formatting artifacts.
- **Five-Bucket Length Check**: Measuring FPR and readiness across `ultra_short`, `short`, `medium`, `long`, and `extra_long` catches tail distortions hidden by batch averages.

## 3. Inner Loop: Disciplined Skill Evolution

### 3.1 Writer-Reviewer Isolation
- Exam datasets, rubrics, and per-case transcripts live in an isolated external sidecar (`~/.config/truegauge/profiles/<skill>/`).
- Reviewers never read the skill's `SKILL.md` or rule files.
- Writer threads consume `--writer-view` summaries (aggregate metrics, failure clusters, and alarms) so edits fix underlying patterns rather than overfitting to individual test prompts.

### 3.2 North-Star Progress vs. Floor Gates
Single-draft pass rates are treated as a **floor gate** only. Progress is measured on fresh batches (`>= 12` unseen cases) using:
- **Paired Turing Fool Rate**: AB/BA swapped real-vs-AI discrimination after symmetric artifact stripping (ideal approaches `50%`).
- **Fact Token Retention** and **Decision Readiness (1–5)**.
- **Domain-Aware Length Guards**: Prevents both timid chilling-effect shrinkage (`< 0.70x`) and expansion bloat, while flagging `CONVERGENCE_TO_MIDDLE_BIAS` (short drafts padded longer while long drafts shrink).

### 3.3 Preventing Rule Bloat & Chilling Effects
1. **Carrier Hierarchy**: Fix deterministic hard errors in code (`L1_engine_or_script`) before touching domain leaves (`L2_domain_leaf`), and treat core rules (`L3_core_rule`) as the highest-cost carrier.
2. **Two-Strike Watchlist**: Soft prose findings and Turing clues cannot become rules on a single sighting. They require sightings across at least 2 genres or confirmation by at least 2 distinct model families.
3. **Recurrence Alarms**: When an already-promoted rule fails across 2 consecutive rounds, stop adding stronger wording to Markdown — move the constraint to a deterministic script or fix context routing.
4. **Stop Signals**: When 2 consecutive rounds yield zero novel `P0` defects, zero cross-family `P1` defects, and zero open adversarial rejections, stop tightening rules and rotate fresh documents from `sealed`.
