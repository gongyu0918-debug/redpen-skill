# Promotion Governance & Carrier Hierarchy SOP

Prevent noisy single-run reactions from bloating your skill into a brittle wall of negative rules.

## 1. Strict Fix-Carrier Priority

Route every verified defect to the lowest-cost, highest-determinism carrier:

1. **`L1_engine_or_script` (First Choice)**: Deterministic Python scripts or linters for arithmetic checks, date logic, citation correspondence, banned boilerplate, or formatting geometry. Never duplicate in prose what a zero-FP script already enforces.
2. **`L2_domain_leaf` (Second Choice)**: Genre-specific or industry-specific reference files loaded only on demand.
3. **`L3_core_rule` (Last Resort)**: Global principles in `SKILL.md` or core rules, tightly protected by character budgets.

## 2. Two-Strike / Cross-Family Watchlist

- **Deterministic Hard Defects (`P0` with `L1_engine_or_script`)**: Eligible for fast-track script fixes immediately, verified against an authoritative clean corpus (`corpus-gate`) to ensure zero false positives.
- **Soft Prose or Structural Findings (`P1` / Turing Clues / Out-of-Rubric Open Findings)**: Enter `watchlist.json` as `WATCHING` first. A failure mode transitions automatically to `READY_TO_PROMOTE` once confirmed across at least **2 distinct genres** OR independently by at least **2 distinct model families** (configurable in `config.json` for single-genre / single-family workflows).

## 3. Recurrence Alarms & Stop Signals

- **Recurrence Alarm**: If an already-promoted failure mode recurs across 2 consecutive rounds, stop adding stronger wording to Markdown rules. Switch carriers: move the check into a deterministic script, split an overloaded reference file, or fix routing.
- **Stop Signal**: Only fires when 2 consecutive rounds produce zero novel `P0` defects, zero cross-family confirmed `P1` defects, zero open adversarial rejections, executive red-pen surgery rate `<= 20%`, AND latest Paired Turing fool rate `>= 35%`. Otherwise keep iterating or re-engage the Outer Loop (`NEEDS_OUTER_RECALIBRATION`) and rotate in fresh real-world documents from `sealed`.
- **Multi-Gate Sandbox Promotion**: `sandbox promote` enforces all configured `governance.sandbox_required_gates` (default: `["audit", "ab", "turing"]`) passing on the exact current candidate snapshot hash so standalone 100% audit pass rates can never promote without comparative AB and Paired Turing verification.
