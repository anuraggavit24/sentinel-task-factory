# Sentinel Task Factory

**Innodata AI Hackathon 2026 · Track 1: Coding Task Factory** · Team Sentinel (Anurag Namdeo Gavit)

A pipeline that turns a pinned open-source repository (**pallets/click @ 8.5.1**,
`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) into **validated feature-development tasks in the
Harbor 0.25 format**, for evaluating and training AI coding agents.

**Design principle: AI proposes, algorithms decide.** Models are used only where creativity is
needed (inventing features, writing a reference implementation, attacking the tests, solving the
task to measure difficulty). Everything that decides whether a task ships is deterministic code:
Docker, pytest, git, AST analysis and Harbor itself.

## Results

<!-- tf:results:start -->
Generated from `evidence/` by `python -m taskfactory report`. Base: `pallets/click` @ `8.5.1` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).

- Tasks shipped: **0** · candidates rejected: **0** · manual edits: **0**

| Task | Category | Clauses | F2P | P2P | Mutants killed | Wrong patches (repair / held-out) | Tamper blocked | Independent impl agreement | Harbor nop / oracle | Difficulty (strong / weak) |
|---|---|---|---|---|---|---|---|---|---|---|
<!-- tf:results:end -->

## What makes it different

| Problem documented in existing task factories | What this factory does |
|---|---|
| Underspecified tasks: tests check things the instruction never states (why OpenAI stopped reporting SWE-bench Verified) | **G5 alignment**: every new name and every asserted message in the hidden tests must appear verbatim in `instruction.md`; every numbered requirement must be tested |
| One model family writes the reference, the tests and the checks, so they share blind spots | **Cross-vendor checks**: tests come from examples written from the requirement text only (Gemini), the reference from Claude Code, an independent implementation from a separate Gemini session. **G6** requires the Claude reference and the Gemini implementation to agree |
| Weak / gameable tests (25–28% of SWE-bench Verified and R2E-Gym tasks accept wrong patches in published audits) | Diff-scoped **mutation testing**, **breaker wrong patches with a held-out half never shown to any repair**, Hypothesis properties, **tamper probes + canary** |
| Repair loops that loosen tests until the gates pass | **Add-only repair**: tests can only be added. An example is removed only if *both* independent implementations fail it (logged as contradicted) |
| Every shipped task is "easy" for frontier agents | **Measured difficulty**: strong + weak blind solvers, fixed band mapping, **escalation** of easy tasks, difficulty written into `task.toml` |
| Feature ideas from model imagination or hand-written seed lists | Ideas grounded in the repo's **real open GitHub issues** and an 8-cell variation taxonomy |
| Unwritten repository rules break correct solutions | Constraint tests are mined from the repo's own suite (click's import allow-list) and stated in every instruction |
| Reproducibility needs the author's keys | Every model call is in `ledger/`; `verify` and `replay` need **no API key** |

## Pipeline

```mermaid
flowchart LR
  A[analyze<br/>AST map, tests,<br/>unwritten rules] --> B[propose<br/>Gemini, real issues,<br/>taxonomy cell]
  B --> C{G5n novelty<br/>base · upstream · PRs}
  C --> D[examples from text only<br/>Gemini spec writer]
  D --> E[testgen + instruction<br/>algorithm]
  E --> F[reference impl<br/>Claude Code]
  E --> G[independent impl<br/>Gemini]
  F --> H{G0-G3, G5<br/>add-only repair}
  G --> H
  H --> I{G6 independence}
  I --> J[breaker wrong patches<br/>repair half / held-out half]
  J --> K{G4 mutation · wrong patches<br/>tamper probes + canary}
  K --> L[blind solvers<br/>strong + weak]
  L -->|easy| B2[escalate] --> D
  L --> M{G7 variation<br/>set level}
  M --> N[Harbor package<br/>+ certificate.json]
  N --> O{G8 harbor lint ·<br/>nop 0.0 · oracle 1.0}
```

Gates (all executed, none judged by a model):

| Gate | Check |
|---|---|
| G0 structure | ≥4 clauses, every clause has examples, ≥8 feature tests, generated code parses |
| G1 baseline-fail | every feature test fails at the base commit (tests passing there are pruned → nop = 0.0) |
| G2 oracle | reference passes every feature test in 3 identical reruns |
| G3 regressions | reference keeps every one of click's 2,434 passing tests passing |
| G4 strength | mutation score ≥ 0.80 on the patch's own lines; no breaker wrong patch (repair or held-out) scores 1.0; all tamper probes score 0.0 |
| G5 alignment | every clause tested; every new name and asserted message stated in the instruction; ≤25% solution lines quoted; patch only in `src/` |
| G5n novelty | not at base, not on upstream `main`, no closed PR/issue with a near-identical title |
| G6 independence | an implementation from another vendor passes ≥85% of the hidden tests |
| G7 variation | distinct taxonomy cells, no shared top-level symbol, instruction overlap <0.40, cross-task matrix |
| G8 Harbor | `harbor lint` clean, `harbor run -a nop` = 0.0, `-a oracle` = 1.0 |

## Quick start (Windows PowerShell + Docker Desktop)

Requirements: Docker Desktop (WSL2 backend, running), Python 3.12+, Git. For generation: a Gemini
key and Claude Code logged in. **Verification needs none of the keys.**

```powershell
git clone https://github.com/anuraggavit24/sentinel-task-factory.git
cd sentinel-task-factory
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[harbor,dev]"
copy .env.example .env      # then put your GEMINI_API_KEY in .env

python -m taskfactory setup --pin-digest   # clone, build image, baseline x3, analysis, issues
python -m taskfactory models --check       # ping every configured model
python -m taskfactory golden               # plumbing check on the hand-written golden task
python -m taskfactory selftest             # corrupt a good task 7 ways; gates must catch each
python -m taskfactory dryrun               # whole factory with a scripted model (no keys) -> dist/dryrun/
python -m taskfactory experiment           # does difficulty steering work? (evidence/experiment.json)
python -m taskfactory run                  # generate until 5 tasks pass every gate
python -m taskfactory harbor               # official matrix: lint + nop + oracle per task
python -m taskfactory report               # REPORT.md, report/dashboard.html, README block
```

macOS / Linux: same commands with `python3 -m venv .venv && source .venv/bin/activate`.
No Docker available? Add `--backend local` to any command (same steps without containers;
development only, reported as such in the evidence).

Portability demo (C++): `python -m taskfactory --config configs/jsoncpp.toml setup`, then
`golden --name jsoncpp-leaves`. Output goes to `portability/jsoncpp/`; it is not part of the submission.

### For judges: verify the shipped tasks (no model, no key)

```bash
pip install "harbor==0.25.*" "pytest==8.4.1" "hypothesis==6.170.28"
python -m taskfactory setup --runs 1
python -m taskfactory verify --harbor      # every gate re-executed + official Harbor runs
# or directly, per task:
harbor run -p tasks/<task> -a nop    -k 1 -o jobs/nop    --no-delete -y   # expect 0.0
harbor run -p tasks/<task> -a oracle -k 1 -o jobs/oracle --no-delete -y   # expect 1.0
python -m taskfactory replay               # rebuild every package from ledger/, compare hashes
```

## Task package (Harbor 0.25, schema 1.4)

```
tasks/<slug>/
├── instruction.md            the only file the solver sees: motivation, public interface,
│                             numbered requirements R1..Rn, the repo's unwritten rules
├── task.toml                 base_commit (40 chars), repo, licence, category, measured difficulty,
│                             models, provenance; separate verifier; verifier network off
├── environment/Dockerfile    click at base_commit, history stripped, deps pinned
├── solution/solve.sh + solution.patch
├── tests/test.sh             restore original tests, add hidden tests + canary, run as an
│                             unprivileged user with plugin autoload off, grade
├── tests/grade.py            any regression → 0.0; canary passed → 0.0; else share of F2P passing
├── tests/fail_to_pass.json · pass_to_pass.json · canary.json
├── tests/feature/*.py        hidden tests, named test_r<k>_* after the requirement they check
└── certificate.json          every gate number for this task + file hashes
```

The verifier runs in **Harbor's separate verifier mode**: only `/app/src` is collected from the
agent's container and graded in a fresh container, so the agent cannot touch the tests, the
runner or site-packages.

## Repository layout

| Path | Contents |
|---|---|
| `taskfactory/` | the pipeline (Python, standard library only) |
| `taskfactory/adapters/` | everything repo-specific: `click_adapter.py`, `jsoncpp_adapter.py` |
| `taskfactory/assets/` | files shipped in every task: `test.sh`, `grade.py`, `tf_recorder.py`, `solve.sh` |
| `factory.toml` | single source of truth: repo, base commit, gates, models, difficulty bands |
| `configs/jsoncpp.toml` | portability demo (C++ / CMake), output under `portability/` |
| `golden/` | hand-written reference tasks used to test the plumbing (never shipped) |
| `tasks/` | **shipped Harbor packages** |
| `evidence/` | every gate result, log, patch, mutation report, difficulty run, funnel |
| `rejected/` | every rejected candidate with `reason.json` |
| `ledger/` | every model call keyed by input hash (replay without keys) |
| `docs/TECHNICAL.md` | design decisions, assumptions, prior art, models, limitations |
| `submission/` | prototype brief, tech stack text, deck content, demo script |

## Models and tools (declared)

| Role | Default (edit `factory.toml`) |
|---|---|
| Feature proposer, spec writer (examples), breaker, independent implementation, auditor, weak blind solver | Gemini (free tier) |
| Reference implementation, strong blind solver | Claude Code (headless, Pro plan), read/edit tools only, cannot run code |
| Everything that decides | Python AST, git, Docker, pytest 8.4.1, Hypothesis 6.170.28, Harbor 0.25.0 |

The pipeline code was written with the help of Claude (Anthropic) as a coding assistant.

## Licence

Factory code: MIT. Generated tasks contain patches against pallets/click (BSD-3-Clause).
