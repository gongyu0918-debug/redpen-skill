# TrueGauge

**Calibrate the ruler before you grade the skill.**

[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab.svg)](pyproject.toml)
[![Dependencies](https://img.shields.io/badge/dependencies-zero%20stdlib%20only-2f855a.svg)](pyproject.toml)
[![Agent Skill](https://img.shields.io/badge/format-Agent%20Skill%20%2B%20CLI-7c3aed.svg)](truegauge/SKILL.md)

English | [简体中文](README.zh-CN.md)

TrueGauge is a lightweight, zero-dependency reference engine for double-loop calibration and adversarial evaluation of **non-deterministic professional writing and document-generation Agent Skills**. It ships as a standard Agent Skill alongside a standalone Python CLI, supporting standard OpenAI-compatible APIs, Anthropic APIs, and local CLIs without heavy platform dependencies.

![TrueGauge Double-Loop Architecture](assets/double-loop-en.svg)

## Where TrueGauge Fits

Most open-source agent evaluation tools target coding and tool-use benchmarks where unit tests give exact pass or fail answers. Professional writing skills live in a different space: there is no single exact string to match, yet real industries hold strict standards for factual integrity, authority boundaries, tone, structure, and domain conventions.

- **Designed for**: Non-deterministic text and professional document skills — official correspondence, academic papers, legal and compliance policies, incident postmortems, RFCs, audit reports, financial memos, and technical documentation in any language.
- **Not designed for**: Replacing unit tests on coding skills, judging purely subjective fiction or poetry, or evaluating audio, video, or long-horizon GUI agents.

## Why Conventional LLM-as-a-Judge Fails on Writing Skills

TrueGauge grew out of building and auditing two production writing skills — [Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill) and [Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill). Along the way, four common evaluation assumptions broke in real measurements:

1. **Absolute AI-ness scores give false confidence.** Drafts that scored high on single-document reviews and passed 100% of strict single-pass checks still scored only **0% to 10% fool rate** in a symmetrically de-artifacted Paired Turing Test against unmodified human originals, while routinely bloating **20% to 32%** longer than real documents.
2. **Blind reviewers leak via web search.** Frontier CLI agents silently query the web to locate original public documents unless network search is disabled at the process boundary. TrueGauge hard-disables web search on CLI judges and isolates all exam datasets outside the writer repository.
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
- **Real-Document Reconstruction & Paired Turing Test**: Extracts structure-free raw factual notes from real documents, drafts candidate versions under writer-reviewer isolation, runs AB/BA position-swapped blind comparisons, and measures **Paired Turing fool rate** approaching 50% as the north-star metric.
- **Goodhart & Chilling-Effect Guard**: Tracks positive utility — factual token retention, readiness-to-act score, and domain-aware length bounds — alongside `CONVERGENCE_TO_MIDDLE_BIAS` detection when short documents get padded while long documents get squeezed.
- **Two-Strike Watchlist & Fix-Carrier Hierarchy**: Deterministic `P0` defects fast-track straight to scripts. Soft `P1` prose findings and Turing clues enter `watchlist.json` and cannot become prose rules until confirmed across at least two genres or two model families. Fixes follow strict cost order: `L1 deterministic script > L2 domain reference file > L3 core rule`.
- **Human Edit Diff Weighting**: Diffs delivered drafts against real human final revisions to upweight dimensions humans actually rewrite and prune rubric noise humans ignore.

## Real-World Production Validation

TrueGauge is the active evaluation engine behind two production writing skills, where each skill plugs in its own external domain rubric and tiered real-world corpus profile:

- **[Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill)**: Pairs a 9-dimension official writing rubric — covering recipient targeting, authority and accountability boundaries against implicit coercion, upward overreach, or blame-shifting, prioritization over work-log lists, arithmetic and timeline consistency, public-vs-internal isolation, tone and commitment restraint, AI-polish removal, visual layout checks, and anti-false-positive grading — with the checklist-free **Strict Recipient** adversarial tester. Calibrated on a 192-document tiered real-world corpus and published official errata.
- **[Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill)**: Pairs a 7-dimension academic rubric — covering research-question alignment, evidence-tier boundaries and zero fabrication, structured review flow, statistical and table-text consistency, bidirectional citation checks, anti-AI discourse cadence, and anti-false-positive grading — with an academic **Strict Recipient** adversarial tester combining strict **AI-fingerprint scrutiny** and **plagiarism-safe paraphrasing protection**. Calibrated against 81 published core-journal papers and 1,117 real chapter slices across 11 disciplines.

### Verified Outer-Loop Calibration Scorecard

The tables below summarize a completed outer-loop pass on the **192-document four-pool corpus** — 109 high-tier, 58 medium-tier, and 25 low-tier documents — scored on a **31-case held-out validation split** containing real published errata. Model names are anonymized to keep provider routing decoupled.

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

## Exam Isolation & Lightweight Scope

- **External Sidecar State**: By default, TrueGauge stores rubrics, evaluation corpora, and per-case transcripts outside your skill repository in `~/.config/truegauge/profiles/<skill>/`. This prevents the writer agent from reading exam cases and avoids accidentally committing private evaluation sets to public repositories where crawlers could absorb them into training data.
- **Reference Engine Design**: TrueGauge intentionally stays a zero-dependency standard-library reference implementation built around OpenAI-compatible HTTP APIs, Anthropic HTTP APIs, and generic CLI runners, rather than a heavy hosted platform.

## Installation & Quickstart

### 1. Run the Zero-API-Key Offline Demo

Requires Python 3.10+ with zero third-party packages:

```bash
git clone https://github.com/gongyu0918-debug/truegauge.git
cd truegauge
python3 examples/minimal-demo/run_demo.py
```

The demo ingests four synthetic documents across three quality tiers plus one errata case, enforces one-way pool promotion, runs weighted validation scoring, compares checklist vs. adversarial open findings, updates the two-strike watchlist, and prints a full Markdown Caliper Health Scorecard.

### 2. Install as an Agent Skill

Copy `truegauge/` into your agent's skill directory — compatible with Claude Code, Codex, Cursor, Antigravity, WorkBuddy, and any `SKILL.md`-compatible harness — or ask your assistant directly:

> Install the `truegauge` folder from https://github.com/gongyu0918-debug/truegauge into my skills directory.

### 3. Configure Models

TrueGauge works natively with any OpenAI-compatible HTTP endpoint, Anthropic HTTP endpoint, Ollama, vLLM, or local offline CLI (`codex`, `claude`, `gemini`):

```bash
export OPENAI_API_KEY="your-key"
# Optional: point to DeepSeek, Moonshot, OpenRouter, Ollama, etc.
export OPENAI_BASE_URL="https://api.openai.com/v1"
```

For multi-provider cross-family setups, copy `examples/minimal-demo/models.example.json` to `~/.config/truegauge/models.json` and define your aliases.

### 4. Attach to Your Writing Skill Repository

```bash
# Initialize isolated external sidecar profile
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill init --domain general_writing

# Ingest real-world reference documents into the 4-pool conveyor
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill conveyor ingest \
  --doc-id HIGH_01 --title "Checkout Latency Postmortem" --file ./real_postmortem.txt --tier high --pool sealed

# Promote one-way after skill eval, export weighted val split, and calibrate judges
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill conveyor promote --doc-ids HIGH_01 --to-pool eval
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill conveyor promote --doc-ids HIGH_01 --to-pool calibrate
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill conveyor export-calibration --out cal_val.json --split val

python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill calibrate run \
  --split val --models openai:gpt-4.1,openai:deepseek-chat --mode checklist

# Generate unified Caliper Health Scorecard
python3 truegauge/scripts/truegauge.py --target /path/to/your-writing-skill caliper-health --markdown
```

See [docs/methodology.md](docs/methodology.md) and [truegauge/SKILL.md](truegauge/SKILL.md) for the complete inner-loop and outer-loop command reference.

## Repository Structure

```text
truegauge/
├── README.md                      # English overview & verified scorecard
├── README.zh-CN.md                # Simplified Chinese overview
├── LICENSE                        # Apache License 2.0
├── NOTICE                         # Attribution notice
├── pyproject.toml                 # Optional zero-dependency CLI install
├── assets/                        # Double-loop architecture diagrams
├── docs/methodology.md            # Deep dive into double-loop methodology
├── examples/minimal-demo/         # Zero-API-key runnable synthetic demo
├── tests/test_truegauge.py        # Unit & end-to-end test suite
└── truegauge/                     # Installable Agent Skill package
    ├── SKILL.md                   # Skill entry & command cheat sheet
    ├── references/                # Calibration, adversarial review & governance SOPs
    ├── schemas/                   # JSON Schemas for config, rubric, verdicts & watchlist
    └── scripts/                   # Zero-dependency Python CLI and engine
```

## License

Released under the [Apache License 2.0](LICENSE). Real-world skills built with TrueGauge: [Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill) and [Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill).
