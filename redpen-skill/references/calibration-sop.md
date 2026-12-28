# Outer-Loop Calibration SOP

Before trusting any LLM reviewer to grade a writing skill, calibrate the reviewer against external real-world ground truth.

## 1. Four-Pool One-Way Conveyor

Organize real-world reference documents into four strictly one-way pools:

```
sealed (release holdout) -> eval (skill evaluation) -> calibrate (caliper tuning) -> retired (FP floor)
```

- `sealed` and `eval` documents are blocked in code from being exported into calibration sets.
- Every ingested document passes cleanliness screening (missing titles, mid-sentence truncation, ad spam, OCR garble, and inline PDF page footers) and SHA-256 deduplication.
- Tag documents by source authority tier:
  - `high` (weight `1.0`): flagship authoritative documents — strict zero-P0 false-positive floor.
  - `medium` (weight `0.6`): standard professional documents.
  - `low` (weight `0.25`): baseline or grassroots documents — used to verify tier monotonicity rather than as a zero-defect floor.
- Add frozen real published errata, corrigenda, retraction notices, or objective factual/logical defect cases (`source_kind: official_errata`) to test real-world defect recall instead of relying solely on synthetic error injection.
- **Hard Red Line — Never label your own Skill's drafts as "AI" inside the calibration set**:
  1. Reviewers will learn to spot surface fingerprints (length, cadence, pet phrases) instead of genuine writing flaws, pushing your skill toward fingerprint disguise rather than better prose.
  2. Every time your skill updates, its fingerprints shift — forcing the ruler to drift and destroying cross-version score comparability.
  3. Forcing 100% recall on Skill drafts tightens the judge until it falsely rejects authentic high-tier real documents. Keep the calibration ruler **frozen** on external real controls and objective defects; evaluate Skill drafts strictly inside the Inner Loop via same-material Paired Turing & AB/BA comparisons.

## 2. Strict Dev/Val Calibration Split

`conveyor export-calibration` assigns permanent, disjoint stratified `dev` and `val` splits by `(source_kind, quality_tier, genre)` so `dev` and `val` never overlap:

- Tune rubric wording and false-positive guards exclusively on `--split dev`.
- Certify host models exclusively on `--split val`, requiring:
  - `coverage_rate >= 0.95`
  - `pos_n >= 1` (real errata / defect controls present) and `neg_n >= 1`
  - `defect_recall >= 0.80`
  - `weighted_clean_fpr <= 0.10`
  - `high_tier_p0 == 0`
  - zero rubric-ID or severity-cap policy violations
- If a rubric clause triggers repeated false positives on high-tier real documents, tighten or delete the rubric clause first — never weaken the skill to appease a broken rubric.

## 3. Gold-vs-Gold Anti-Bias Audit & Length Distortion Check

- Pair two unmodified real documents of the same genre and quality tier using `reconstruct gvg-export` and `reconstruct gvg-import` in a fresh isolated host session. A trustworthy Turing judge must cover 100% of pairs, keep `high_conf_false_ai_rate <= 0.20`, avoid excessive swap-consistent false AI claims (`<= 0.67`), stay balanced on shorter-vs-longer picks, and make zero carrier-artifact shortcuts.
- Inspect the 5-bucket length distribution (`ultra_short`, `short`, `medium`, `long`, `extra_long`) in `caliper-health --markdown` to catch judges that unfairly penalize very short or very long documents.

## 4. Human Edit Diff Weighting

Compare delivered drafts against real human final revisions using `anchor-diff`:
- Upweight rubric dimensions that humans repeatedly rewrite.
- Downweight or prune rubric clauses that models frequently flag but humans leave untouched.
