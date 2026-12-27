# TrueGauge

**Calibrate the ruler before you grade the skill.**

[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab.svg)](truegauge/scripts/truegauge.py)
[![Dependencies](https://img.shields.io/badge/dependencies-zero%20stdlib%20only-2f855a.svg)](truegauge/scripts/truegauge.py)
[![Format](https://img.shields.io/badge/format-Dedicated%20Agent%20Skill-7c3aed.svg)](truegauge/SKILL.md)

English | [简体中文](README.zh-CN.md)

TrueGauge is a dedicated, zero-dependency Agent Skill for double-loop calibration and adversarial evaluation of **non-deterministic professional writing and document-generation Agent Skills**. It makes **zero external API calls** and requires **no pay-as-you-go API keys** — every review, adversarial test, and candidate draft runs directly on the models already included in your host agent harness via isolated subagents, clean sessions, and temporary sandbox workspaces.

![TrueGauge Double-Loop Architecture](assets/double-loop-en.svg)

## Where TrueGauge Fits

Most agent evaluation tools focus on coding and tool-use benchmarks where compilers and unit tests give exact pass or fail answers. Professional writing skills live in a different space: there is no single exact string to match, yet real industries hold strict standards for factual integrity, authority boundaries, tone, structure, and domain conventions.

- **Designed for**: Non-deterministic text and professional document skills — official correspondence, academic papers, legal and compliance policies, incident postmortems, RFCs, audit reports, financial memos, and technical documentation in any language.
- **Not designed for**: Replacing unit tests on coding skills, judging purely subjective fiction or poetry, or evaluating audio, video, or long-horizon GUI agents.

## Host-Harness Native Design: Zero API Keys, Full Context Isolation

Paying extra per-token API fees just to evaluate a skill you already run inside an AI subscription harness adds unnecessary friction. TrueGauge is packaged purely as a host-native Agent Skill that runs on **whatever models your host harness already provides** — compatible with Antigravity, Codex, OpenCode, DeepSeek Harness, WorkBuddy, Claude Code, Cursor, or any `SKILL.md`-compatible agent:

- **Use Your Subscription Models Directly**: If your host subscription exposes multiple models — for example, selecting two distinct models inside Antigravity, WorkBuddy, OpenCode, or Claude Code — TrueGauge runs parallel blind reviewers across those host models and aggregates cross-family consensus automatically. On single-model hosts, every command works cleanly with one model too.
- **Physical `blind/` vs. `private/` Isolation**: Every exported evaluation packet puts only the anonymized texts and judge instructions inside `blind/` — and physically splits `blind_checklist/` from `blind_open/` during dual-channel audits — while answer keys remain locked inside `private/`. Fresh subagents or clean new sessions read only `blind/` with web search disabled.
- **Temporary `sandbox` Repository for Safe Skill Evolution**: `sandbox create` clones your target skill into an isolated temporary workspace with a frozen `arm_a_baseline/` snapshot and an editable `arm_b_candidate/` copy. The writer edits candidate rules inside `arm_b_candidate/` using only `--writer-view` aggregate feedback, compares both arms blindly, and calls `sandbox promote` only after all gates pass — leaving your main repository untouched whenever an experiment regresses.
- **Zero Network Calls in the Engine**: `truegauge/scripts/truegauge.py` uses Python 3.10+ standard library only, makes zero outbound HTTP requests, and tolerantly parses raw JSON, Markdown code fences, CLI JSON envelopes, or NDJSON streams from any host.

## Why Conventional LLM-as-a-Judge Fails on Writing Skills

TrueGauge grew out of building and auditing two production writing skills — [Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill) and [Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill). Along the way, four common evaluation assumptions broke in real measurements:

1. **Absolute AI-ness scores give false confidence.** Drafts that scored high on single-document reviews and passed 100% of strict single-pass checks still scored only **0% to 10% fool rate** in a symmetrically de-artifacted Paired Turing Test against unmodified human originals, while routinely bloating **20% to 32%** longer than real documents.
2. **Blind reviewers leak via web search and shared context.** Reviewing drafts inside the same chat session that wrote them — or letting a reviewer silently query the web for original public documents — invalidates blind evaluation. TrueGauge isolates blind packets physically outside the skill repository and instructs every host reviewer to run fresh and offline.
3. **Uncalibrated judges punish real human writing.** Without external calibration, strong models routinely issue blocking errors against unmodified authoritative documents. Changing your writing skill to satisfy an uncalibrated judge degrades the skill instead of improving it.
4. **Penalty-only optimization triggers Goodhart shrinkage.** If an evaluation only counts rule violations, the skill learns to write timid, stripped-down skeletons that dodge penalties by saying less — a failure mode we call the **rule chilling effect**.

## The Double-Loop Architecture

TrueGauge separates skill iteration from judge calibration into two distinct loops so the system never validates itself in a closed circle.

### Outer Loop: Calibrate the Ruler Against Reality

- **Four-Pool One-Way Conveyor**: Incoming real documents pass automated cleanliness screening — rejecting truncated excerpts, ad spam, OCR garble, and page-footer residue — and move strictly one way across `sealed -> eval -> calibrate -> retired`. Code-level guards forbid exporting `sealed` or `eval` documents into calibration sets, preventing benchmark contamination.
- **Three-Tier Authority Weighting and Real Errata**: Clean controls are weighted by source authority: `high` at `1.0`, `medium` at `0.6`, and `low` at `0.25`. Defect recall is tested not just with synthetic faults, but also with real published errata, corrigenda, and retraction notices.
- **Strict Dev/Val Split**: Rubric edits are tuned only on `--split dev`. Reviewer certification runs exclusively on `--split val` and requires `defect_recall >= 0.80`, `weighted_fpr <= 0.10`, and zero blocking false positives on high-tier originals.
- **Gold-vs-Gold Anti-Bias Audit**: Pairs two unmodified real documents of the same genre and quality tier to confirm Turing judges do not rely on length bias or formatting shortcuts.
- **Five-Bucket Length Distortion Check**: Tracks false-positive rates and readiness scores across `ultra_short`, `short`, `medium`, `long`, and `extra_long` documents to catch judges that distort extreme lengths.

### Inner Loop: Evolve the Skill Without Regression or Bloat

- **In-Rubric Floor + Out-of-Rubric Adversarial Discovery**: Known domain rules live in a frozen JSON rubric to guard against regressions. Alongside it runs a checklist-free adversarial tester — the **Strict Recipient** — whose objective is directly opposite the writer's: presume an AI wrote the draft and hunt for quote-backed proof of machine smoothness, authority overreach, factual drift, or hollow framing. Known rubric clauses protect the floor; out-of-rubric clues reveal where the skill truly needs to grow.
- **Real-Document Reconstruction & Paired Turing Test**: Extracts structure-free raw factual notes from real documents, drafts `arm_a` and `arm_b` inside an isolated temporary sandbox, runs AB/BA position-swapped blind comparisons, and measures **Paired Turing fool rate** approaching 50% as the north-star metric.
- **Goodhart & Chilling-Effect Guard**: Tracks positive utility — factual token retention, readiness-to-act score, and domain-aware length bounds — alongside `CONVERGENCE_TO_MIDDLE_BIAS` detection when short documents get padded while long documents get squeezed.
- **Two-Strike Watchlist & Fix-Carrier Hierarchy**: Deterministic `P0` defects fast-track straight to scripts. Soft `P1` prose findings and Turing clues enter `watchlist.json` and cannot become prose rules until confirmed across at least two genres or two model families. Fixes follow strict cost order: `L1 deterministic script > L2 domain reference file > L3 core rule`.
- **Human Edit Diff Weighting**: Diffs delivered drafts against real human final revisions to upweight dimensions humans actually rewrite and prune rubric noise humans ignore.

## Real-World Production Validation

TrueGauge is the active evaluation engine behind two production writing skills, where each skill plugs in its own external domain rubric and tiered real-world corpus profile:

- **[Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill)**: Pairs a 9-dimension official writing rubric — covering recipient targeting, authority and accountability boundaries against implicit coercion, upward overreach, or blame-shifting, prioritization over work-log lists, arithmetic and timeline consistency, public-vs-internal isolation, tone and commitment restraint, AI-polish removal, visual layout checks, and anti-false-positive grading — with the checklist-free **Strict Recipient** adversarial tester. Calibrated on a 192-document tiered real-world corpus and published official errata.
- **[Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill)**: Pairs a 7-dimension academic rubric — covering research-question alignment, evidence-tier boundaries and zero fabrication, structured review flow, statistical and table-text consistency, bidirectional citation checks, anti-AI discourse cadence, and anti-false-positive grading — with an academic **Strict Recipient** adversarial tester combining strict **AI-fingerprint scrutiny** and **plagiarism-safe paraphrasing protection**. Calibrated against 81 published core-journal papers and 1,117 real chapter slices across 11 disciplines.

### Verified Outer-Loop Calibration Scorecard

The tables below summarize a completed outer-loop pass on the **192-document four-pool corpus** — 109 high-tier, 58 medium-tier, and 25 low-tier documents — scored on a **31-case held-out validation split** containing real published errata. Model names are anonymized.

### Caliper Health Scorecard

| Caliper | Status | Defect Recall | Errata Recall | Weighted FPR | High-Tier FPR / P0 | Medium FPR | Low FPR | Monotonic |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Reasoning Model A — checklist | **DEMOTED** | 100.0% | 100.0% | 10.6% | 8.3% / 0 | 0.0% | 66.7% | True |
| Reasoning Model A — adversarial open | **CERTIFIED** | 100.0% | 100.0% | 5.3% | 0.0% / 0 | 0.0% | 66.7% | True |
| Open-Weight Model B — checklist | **CERTIFIED** | 100.0% | 100.0% | 2.6% | 0.0% / 0 | 0.0% | 33.3% | True |
| Open-Weight Model B — adversarial open | **CERTIFIED** | 100.0% | 100.0% | 9.3% | 8.3% / 0 | 0.0% | 50.0% | True |
| Open-Weight Model C — adversarial open | **DEMOTED** | 100.0% | — | 20.0% | — / 1 | — | — | — |

Two insights stand out immediately from real numbers:
- **Automatic demotion catches noisy calipers before they corrupt skill rules**: Open-Weight Model C reached 20% false positives including a blocking `P0` against an unmodified flagship document, and Reasoning Model A's checklist mode crossed the 10% weighted FPR ceiling at 10.6%. Both were automatically marked `DEMOTED`.
- **Tier weighting separates real quality sensitivity from false alarms**: Every calibrated caliper showed monotonic discrimination — near-zero false positives on high-tier and medium-tier originals, while legitimately catching quality lapses in 33% to 67% of low-tier drafts.

### Gold-vs-Gold Real-vs-Real Anti-Bias Check

| Turing Judge | Result | Pairs | Consistent False-AI | High-Conf False-AI | Shorter-Pick Rate | Carrier Shortcuts |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Reasoning Model A | **PASS** | 6 | 0.0% | 0.0% | 50.0% | 0 |
| Frontier Judge D | **PASS** | 6 | 0.0% | 0.0% | 50.0% | 0 |

### Five-Bucket Length Distortion Scan

| Caliper | Ultra-Short `<500` | Short `500–999` | Medium `1000–2499` | Long `2500–4999` | Extra-Long `>=5000` | Tail Distortion |
| --- | --- | --- | --- | --- | --- | --- |
| Reasoning Model A — adversarial open | 0/6 (0%) · 4.67 | 1/3 (33%) · 3.33 | 1/8 (12%) · 3.88 | 1/6 (17%) · 4.00 | 1/4 (25%) · 3.75 | OK |
| Open-Weight Model B — checklist | 0/6 (0%) | 1/3 (33%) | 0/8 (0%) | 1/6 (17%) | 0/4 (0%) | OK |
| Open-Weight Model B — adversarial open | 1/6 (17%) · 4.17 | 1/3 (33%) · 3.67 | 0/8 (0%) · 4.25 | 1/6 (17%) · 4.00 | 1/4 (25%) · 3.50 | **ALARM** |

Even though Open-Weight Model B passed overall weighted FPR in open mode, the five-bucket check caught a tail-distortion alarm where extra-long originals suffered a 25% false-positive rate and a readiness drop from 4.25 down to 3.50.

## Installation & Quickstart

Requires Python 3.10+ with zero third-party packages and zero external API keys.

### 1. Install the Skill Into Your Host Harness

Copy the `truegauge/` directory into your agent's skill folder — compatible with Antigravity, Codex, OpenCode, DeepSeek Harness, WorkBuddy, Claude Code, Cursor, and any `SKILL.md`-compatible host — or ask your assistant directly:

> Install the `truegauge` skill from https://github.com/gongyu0918-debug/truegauge into my skills directory.

### 2. Run Calibration & Sandbox Evolution Using Only Your Host Models

Once installed, ask your host agent to run TrueGauge using your preferred host models — for example, two different models under your subscription for cross-family cold review — or invoke the offline CLI directly:

```bash
# 1. Initialize external sidecar profile (~/.config/truegauge/profiles/<skill>/)
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill init --domain general_writing

# 2. Export blind calibration packet (label-free inputs in blind/, keys locked in private/)
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill calibrate export \
  --split val --mode open --open-persona strict_recipient --ground-truth cal_val.json --out-dir /tmp/tg_cal

# 3. Have isolated host subagent(s) or clean sessions read ONLY /tmp/tg_cal/blind/ and import their verdicts:
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill calibrate import \
  --packet-dir /tmp/tg_cal \
  --verdicts model_a@family_a=/tmp/tg_cal/verdicts_a.json \
  --verdicts model_b@family_b=/tmp/tg_cal/verdicts_b.json

# 4. Generate unified Caliper Health Scorecard
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill caliper-health --markdown

# 5. Create an isolated temporary sandbox repo to evolve and verify candidate skill edits safely
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill sandbox create --baseline HEAD --out-dir /tmp/tg_sandbox
```

See [truegauge/SKILL.md](truegauge/SKILL.md) and `truegauge/references/` for the complete end-to-end workflow covering `conveyor`, `calibrate`, `audit-export` / `audit-import`, `reconstruct`, `sandbox`, `watchlist`, and `anchor-diff`.

## Repository Structure

```text
truegauge/
├── LICENSE                        # Apache License 2.0
├── README.md                      # English overview & verified scorecard
├── README.zh-CN.md                # Simplified Chinese overview
├── assets/                        # Double-loop architecture diagrams
└── truegauge/                     # Drop-in Agent Skill package
    ├── SKILL.md                   # Host-native skill specification & workflow
    ├── references/                # Calibration, adversarial review & governance SOPs
    ├── schemas/                   # JSON Schemas for config, rubric, verdicts & watchlist
    └── scripts/                   # 100% offline, zero-dependency Python engine
```

## License

Released under the [Apache License 2.0](LICENSE). Real-world skills built with TrueGauge: [Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill) and [Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill).
