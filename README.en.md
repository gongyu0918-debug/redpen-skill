# RedPen

**A skill built for building language and writing skills — find bugs, fix rules, run blind audits, and iterate fast with real-world reference documents.**

[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab.svg)](redpen-skill/scripts/redpen.py)
[![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-2f855a.svg)](redpen-skill/scripts/redpen.py)
[![Format](https://img.shields.io/badge/format-Dedicated%20Agent%20Skill-7c3aed.svg)](redpen-skill/SKILL.md)

[简体中文](README.md) | English

Built a writing skill and then got stuck wondering how to maintain or update it? Agent skills are inherently low-feedback: users run them and walk away, leaving builders in the dark about what still feels off in real drafts, which rules to change, and how to make the skill consistently produce the kind of writing you actually want.

**RedPen** (`redpen-skill`) is a dedicated, zero-dependency Agent Skill built specifically to solve that problem — **a skill for building, debugging, refining rules, and rapidly iterating on language and writing skills**. Backed by external real-world reference documents and counter-examples, it calibrates your reviewers first, finds blind-spot bugs, runs isolated adversarial blind audits, and validates rule updates safely inside a temporary sandbox repository — all running natively on your current AI host harness.

![RedPen Double-Loop Calibration Architecture](assets/double-loop-en.svg)

## Scope & Sweet Spot

Most open-source agent evaluation tools target code generation or tool calling, where compilers and unit tests settle right vs. wrong automatically. Professional writing skills live in a different domain: there is no single exact answer, yet real-world readers enforce strict factual boundaries, authority lines, reasoning structure, and domain register.

- **Built for**: Non-deterministic professional writing and document-generation skills — official documents, academic papers, legal and compliance memos, incident postmortems, engineering RFCs, audit reports, business research, and public notices — in any language.
- **Not built for**: Replacing compilers or unit tests on coding skills, judging purely aesthetic creative fiction or poetry, or evaluating video/audio generation and long-horizon GUI automation.

## How to Start: Calibrate the Ruler First, Then Iterate with Your Agent

RedPen never encourages tuning writing rules with an uncalibrated judge. Follow three clean stages:

### Step 1 · Install `redpen-skill` into Your Host

Requires Python 3.10+ only (zero third-party packages). Drop the `redpen-skill/` folder into your AI host's skills directory (compatible with Antigravity, Codex, OpenCode, DeepSeek Harness, WorkBuddy, Claude Code, Cursor, or any `SKILL.md` host), or tell your assistant:

> Install `redpen-skill` from `https://github.com/gongyu0918-debug/redpen-skill` into my skills directory.

### Step 2 · Clean, Tier, and Calibrate Against Real Domain Articles + Dirty Counter-Examples

Before using RedPen to evolve your writing skill, calibrate the ruler for your target domain. Take a **News Writing Assistant** as a concrete example:

1. **Collect, tier, and clean authentic real-world news articles**: Label flagship stories from top-tier newsrooms, renowned journalists, and high-traffic benchmark articles as `high` tier; standard stories from general outlets and ordinary reporters with average readership as `medium` tier; and rougher general pieces as `low` tier. Strip out embedded advertisements, sponsored advertorials, mid-sentence truncations, and web chrome. If you want your writing skill to reinforce a specific editorial style (such as investigative reporting, sharp commentary, or narrative features), weight your `high` tier dataset with exemplary pieces in that style to steer the scoring system cleanly.
2. **Pair them with frozen counter-examples**: Include real published news corrections/errata, drafts with objective factual or logical contradictions, and universally poor baseline drafts as frozen negative controls. **Never label your own Skill's generated drafts as "AI" and feed them into the calibration set** — doing so teaches the reviewer to hunt surface fingerprints instead of writing quality, causes the ruler to drift on every skill update (breaking cross-version comparability), and drives false positives up against authentic high-tier prose.
3. **Verify both sides pass before freezing the ruler**: Run blind calibration until **high-tier authentic news articles pass reliably with low AI-signal scores, while frozen factual/logic defects are caught reliably with `FAIL` verdicts**, plus passing Real-vs-Real anti-bias checks.

### Step 3 · Iterate Directly Inside Your Writing Skill Repository

Once your calipers are certified, open your writing skill repository (for example, your News Writing Assistant repo) and instruct your agent in plain language:

> Use `redpen-skill` to run iterative blind evaluation on the current version and feed the results back into sandbox rule improvements until the Paired Turing fool rate and fact retention improve with zero anti-gaming alarms.

Your host agent will spin up an isolated sandbox (`arm_a_baseline/` vs. `arm_b_candidate/`), draft per-case reconstructions in fresh sessions, run sharded checklist + Strict Recipient blind audits and Paired Turing comparisons, feed redacted diagnostics to a clean writer session, and promote edits only after all gates clear. At any point in a long workflow, simply ask your agent where calibration or iteration currently stands and it will inspect progress, pending shards, and next actions automatically.

## Why Naive Self-Review Breaks Writing Skills

RedPen grew out of iterating two production writing skills — [Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill) and [Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill). Real blind testing exposed four structural failure modes:

1. **Absolute single-draft "AI-ness" scores are rubber stamps.** Drafts that passed strict standalone rubrics achieved only **0%–10% fool rate** in symmetrically de-artifacted Paired Turing tests against real originals, while inflating length by **20%–32%**.
2. **Same-session review and silent web lookup poison blind evaluation.** Asking one session to both write and judge — or letting a reviewer browse the original online — invalidates the measurement. RedPen physically isolates blind shards from answer keys and requires clean offline review sessions.
3. **Uncalibrated LLM judges falsely fail authentic benchmark documents.** Sending unmodified authoritative documents into an uncalibrated judge frequently produces false positives and blocking `FAIL` verdicts. Tuning a skill against a crooked ruler makes the skill worse.
4. **Penalty-only optimization induces defensive shrinking.** When only violation counts are tracked, skills learn to say less to avoid penalties, collapsing substantive arguments into thin, hollow shells.

## Double-Loop Architecture: Calibrate the Ruler Before Tuning the Skill

To break circular AI self-grading, RedPen separates **calibrating the evaluator** from **evolving the writing skill**.

### Outer Loop: Calibrate Reviewers Against Real Corpora & Counter-Examples

- **Four-Pool One-Way Document Conveyor**: Real public documents pass automated cleanliness screening (truncation, ad spam, OCR garble, page footers) and flow strictly one-way through `sealed -> eval -> calibrate -> retired`. Export guards block `sealed` and `eval` holdouts from leaking into calibration.
- **Three-Tier Authority Weighting & Counter-Example Recall**: Real controls carry tiered weights (`high = 1.0`, `medium = 0.6`, `low = 0.25`). Defect recall is verified against real published errata and dirty counter-example drafts (logic contradictions, heavy AI tone) rather than wishful prompting.
- **Permanent Disjoint `dev` / `val` Splits**: Rubric wording is tuned strictly on `dev`, while certification gates run strictly on `val` (`coverage >= 95%`, `defect_recall >= 80%`, `weighted_clean_fpr <= 10%`, zero high-tier `P0` false positives, zero rubric/severity-cap violations).
- **Real-vs-Real (Gold-vs-Gold) Anti-Bias Audit**: Pairs two unmodified real documents of the same genre and quality tier to catch judges with length bias, high-confidence false AI claims, or formatting-shortcut leakage.
- **Five-Bucket Length Distortion Scan**: Breaks calibration results across ultra-short, short, medium, long, and extra-long length buckets to expose tail distortion hidden inside aggregate averages.

### Inner Loop: In-Rubric Floor + Out-of-Rubric Adversarial Discovery

- **Frozen Checklist + Checklist-Free Adversarial Reviewer**: Documented domain standards form the frozen **in-rubric** checklist that guards against regressions. Alongside it runs a checklist-free adversarial tester — the **Strict Recipient** — whose objective directly opposes the writer: presume the draft is AI-written and hunt for quote-backed evidence of machine smoothness, authority drift, hollow padding, or logic breaks. These unwritten latent-space defects are **out-of-rubric** discoveries, where real capability leaps come from.
- **Dirty-Brief Reconstruction & Paired Turing Discrimination**: Strips structure and polish from real originals into scrambled factual notes, drafts baseline vs. candidate arms in isolated per-case sessions, and scores swapped AB/BA quality and Paired Turing fool rates with case-clustered 95% bootstrap confidence intervals.
- **Positive Utility & Goodhart Alarms**: Tracks fact token retention, decision readiness, and domain-aware length bounds. Fires automatically if defects drop while length collapses, facts disappear, readiness drops, or drafts converge toward a generic middle length.
- **Two-Strike Watchlist & Fix-Carrier Hierarchy**: Objective hard errors go straight into deterministic scripts (`corpus-gate` verified). Soft prose clues enter a watchlist and promote only after cross-genre or cross-family confirmation, strictly ordered: **deterministic script > domain leaf reference > core rule file**.
- **Human Final-Edit Weighting**: Diffs delivered drafts against real human final revisions (`anchor-diff`) to upweight dimensions humans actually rewrite and prune rules only models care about.

## Host-Native Isolation & Sharded Architecture

RedPen is packaged as a clean, strict two-level Agent Skill (`SKILL.md`, `references/`, `scripts/`) compatible with Antigravity, Codex, OpenCode, DeepSeek Harness, WorkBuddy, Claude Code, Cursor, or any `SKILL.md` host:

- **Multi-Model Cross-Family Review**: If your host exposes multiple models (e.g. Carbon + Neon in Antigravity, or multiple models in WorkBuddy, OpenCode, or Claude Code), run parallel blind subagents per model and merge all verdicts for cross-family consensus. Single-model hosts work out of the box too.
- **Externalized Answer Keys & Auto-Sharded Blind Packets**: Every `export` places only label-free shards in `--out-dir/blind/` (and splits dual-channel audits into separate `blind_checklist/` and `blind_open/` directories), while locking all answer keys and holdouts inside external `~/.config/redpen/profiles/`. Automatic `--shard-size` splitting handles 30–50 long documents without mid-document truncation or output-limit clipping.
- **Isolated Sandbox & Clean Writer Sessions**: `sandbox create` clones a frozen `arm_a_baseline/` and editable `arm_b_candidate/` in a temporary workspace. A clean writer session edits `arm_b_candidate/` using only `--writer-view` aggregate metrics; `sandbox promote` writes back to your live skill repo only after gates pass.
- **Zero-Dependency Local Engine**: Python 3.10+ stdlib only, with tolerant JSON extraction and truncated-array recovery for any host output format.

## Production Case Studies & Caliper Health Scorecard

RedPen powers two live writing skills, each plugging in its own external domain rubric and tiered real-world corpus:

- **[Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill)**: 9-dimension official writing rubric plus the checklist-free **Strict Recipient** adversarial tester, calibrated against 192 tiered public documents and published errata.
- **[Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill)**: 7-dimension academic rubric plus an academic **Strict Recipient** layered with **AI-fingerprint scrutiny** and **anti-plagiarism rewrite protection**, calibrated against 81 published core-journal papers across 11 disciplines (1,117 sections).

### Live Outer-Loop Caliper Health Scorecard (192 Tiered Real Documents · 31 Val Holdouts)

The table below comes from the first complete outer-loop health check across 192 four-pool real documents (109 `high`, 58 `medium`, 25 `low`) with 31 held-out validation controls and published errata. Model names are anonymized.

#### 1. Reviewer Caliper Certification

| Caliper | Status | Defect Recall | Real Errata Recall | Weighted Clean FPR | High-Tier FPR / P0 | Mid-Tier FPR | Low-Tier FPR | Monotonic |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Reasoning Model A · Checklist | **DEGRADED** | 100.0% | 100.0% | 10.6% | 8.3% / 0 | 0.0% | 66.7% | PASS |
| Reasoning Model A · Adversarial Open | **CERTIFIED** | 100.0% | 100.0% | 5.3% | 0.0% / 0 | 0.0% | 66.7% | PASS |
| Open Model B · Checklist | **CERTIFIED** | 100.0% | 100.0% | 2.6% | 0.0% / 0 | 0.0% | 33.3% | PASS |
| Open Model B · Adversarial Open | **CERTIFIED** | 100.0% | 100.0% | 9.3% | 8.3% / 0 | 0.0% | 50.0% | PASS |
| Open Model C · Adversarial Open | **DEGRADED** | 100.0% | — | 20.0% | — / 1 | — | — | — |

#### 2. Real-vs-Real (Gold-vs-Gold) Turing Anti-Bias Check

| Turing Judge | Status | Pairs | Consistent False-AI Rate | High-Conf False-AI | Shorter-Pick Rate | Carrier Shortcuts |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Reasoning Model A | **PASS** | 6 | 0.0% | 0.0% | 50.0% | 0 |
| Frontier Judge D | **PASS** | 6 | 0.0% | 0.0% | 50.0% | 0 |

#### 3. Five-Bucket Length Distortion Scan

| Caliper | Ultra-Short (<500) | Short (500–999) | Medium (1000–2499) | Long (2500–4999) | Extra-Long (5000+) | Tail Distortion |
| --- | --- | --- | --- | --- | --- | --- |
| Reasoning Model A · Open | 0/6 · 4.67 | 1/3 · 3.33 | 1/8 · 3.88 | 1/6 · 4.00 | 1/4 · 3.75 | Normal |
| Open Model B · Checklist | 0/6 | 1/3 | 0/8 | 1/6 | 0/4 | Normal |
| Open Model B · Open | 1/6 · 4.17 | 1/3 · 3.67 | 0/8 · 4.25 | 1/6 · 4.00 | 1/4 · 3.50 | **ALERT** |

## FAQ

### Why doesn't RedPen include built-in datasets?

1. **Copyright and compliance**: Authentic benchmark articles belong to their respective newsrooms, journals, institutions, or authors. An open-source skill repository should not package and redistribute third-party copyrighted corpora.
2. **Every builder has a different standard for great writing**: Even within the same domain (news, research, official memos, or technical writing), teams disagree on editorial voice, density, tone, and restraint. Bundling a single fixed dataset would pull your skill toward someone else's taste.
3. **Calibration exists to align the calipers and Strict Recipient to *your* standard**: Curating, cleaning, and tiering your own high-quality exemplars and dirty counter-examples trains the evaluator and Strict Recipient to mirror what *you* consider good writing — turning your taste into a reproducible ruler that drives every future rule update.

### What are the known limitations of this skill?

1. **Battle-tested in a narrow set of writing domains so far**: The author has only used RedPen to iterate and improve skills for **Chinese official writing, Chinese academic writing, and Weibo social-post writing**, where the pain points were sharpest. In the worst case, its proven effectiveness may be concentrated in those directions — treat other genres or languages as unverified until you validate on your own corpus.
2. **Ruler accuracy depends directly on dataset quality and what the Strict Recipient pays attention to**: If your calibration corpus is noisy, mis-tiered, or stylistically mixed — or if the Strict Recipient focuses on the wrong dimensions for your domain — the calibrated ruler itself will drift and push subsequent rule edits in the wrong direction.

## Repository Layout

```text
redpen-skill/
├── LICENSE                        # Apache License 2.0
├── README.md                      # Chinese documentation (default)
├── README.en.md                   # English documentation
├── assets/                        # Double-loop architecture diagrams
└── redpen-skill/                  # Installable Agent Skill (strict 2-level layout)
    ├── SKILL.md                   # Agent-facing orchestration SOP & calibration rules
    ├── references/                # Calibration, adversarial, governance docs & JSON Schemas
    └── scripts/                   # Zero-dependency offline Python engine
```

Agent-facing orchestration instructions and references live in [redpen-skill/SKILL.md](redpen-skill/SKILL.md) and `redpen-skill/references/`.

## License & Production Skills

Licensed under [Apache License 2.0](LICENSE). Public writing skills actively evolved with RedPen:

- [Chinese Official Writing Skill](https://github.com/gongyu0918-debug/chinese-official-writing-skill)
- [Chinese Academic Writing Skill](https://github.com/gongyu0918-debug/chinese-academic-writing-skill)
