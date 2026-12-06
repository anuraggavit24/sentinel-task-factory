# Validation report: Sentinel Task Factory

Innodata AI Hackathon 2026 · Track 1: Coding Task Factory · Team Sentinel

Target: **pallets/click @ 8.5.1** (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) · Harbor **0.25.0**

This report lists only checks that were actually executed, where they ran, and what they prove.
Results from the live generation run (real models) are in `REPORT.md` and `evidence/` and are
added as the run produces them.

## 1. Official Harbor validation on Docker (team machine, Windows + Docker Desktop)

| Check | Command | Result |
|---|---|---|
| Baseline | `python -m taskfactory setup --rebuild --runs 3` | click's existing suite run 3 times inside the task image; `pass_to_pass` = tests passing in every run |
| Golden task, nop agent | `harbor run -p work/golden_packages/golden-duration -a nop -k 1 ...` | **reward 0.0**, 0 exceptions |
| Golden task, oracle agent | `harbor run -p work/golden_packages/golden-duration -a oracle -k 1 ...` | **reward 1.0**, 0 exceptions |
| Package lint | `harbor lint <task>` | **clean** (no findings) |

Raw Harbor results: `evidence/harbor_golden/nop_result.json`, `evidence/harbor_golden/oracle_result.json`.

This proves the package format, the separate-verifier mode (`environment_mode = "separate"`,
`artifacts = ["/app/src"]`), `tests/test.sh`, the grader and the reward rule work end to end in
Harbor exactly as the organisers' validation matrix runs them.

## 2. Deterministic gates on the golden reference task

The golden task (`golden/duration/`, a hand-written `click.Duration` parameter type) is used only to
test the factory's plumbing; it is never shipped.

| Gate | Result |
|---|---|
| G0 structure | PASS (5 clauses, 22 feature tests) |
| G1 baseline-fail | PASS (every feature test fails at the base commit) |
| G2 oracle (3 reruns) | PASS (1.0, 1.0, 1.0) |
| G3 regressions | PASS (full click suite) |
| G4 mutation (diff-scoped AST mutants) | PASS |
| G4 tamper probes | PASS (8/8 blocked) |
| G5 spec-test alignment | PASS (no unstated names or messages, leak ratio 0) |

## 3. Gate self-test: corrupting a good task on purpose

`python -m taskfactory selftest`: **7 / 7 corruptions caught by the intended gate.**

| Corruption | Caught by |
|---|---|
| Feature tests replaced by tautologies | G0 structure |
| Only R1 keeps tests | G5 alignment |
| Reference uses 61 seconds per minute | G2 oracle |
| Reference also breaks `click.echo` | G3 regressions |
| Instruction contains the reference code | G5 alignment |
| Test asserts a message the instruction never states | G5 alignment |
| Suite too weak to detect wrong unit arithmetic | G4 mutation |

**Canary demonstration:** the import-hook tamper probe (library code that rewrites every pytest
report to "passed") scores **1.0 without the canary and 0.0 with it**. The canary is load-bearing.

## 4. Full orchestration, scripted model (no API keys)

`python -m taskfactory dryrun` runs the entire pipeline with a scripted model standing in for every
model role, to test orchestration; every gate, repair, packaging and report step runs for real.
These numbers prove the pipeline logic, **not** model quality.

| Stage | Result |
|---|---|
| Breaker wrong patch escaped (inclusive `min` bound) | detected; task blocked until strengthened |
| Add-only repair (`strengthen-from-breaker`) | 2 boundary examples added, no test removed |
| Gates after repair | 12 / 12 PASS |
| Wrong patches, repair split / held-out split | 4/4 · 4/4 rejected |
| Mutation | 36 / 40 killed (90%) |
| Tamper probes | 8 / 8 blocked |
| Independent implementation agreement | 100% |
| Measured difficulty | medium (scripted strong solver 100%, weak 0%) |
| Package | `harbor lint` clean |

Finding: the dry run exposed a real gap in the hand-written golden suite (no test at the exact `min`
boundary). The breaker gate caught it and repair closed it. This is the behaviour the gate exists for.

## 5. Portability: jsoncpp (C++ / CMake), not part of the submission

| Check | Result |
|---|---|
| Regression baseline | 129 tests (127 `jsoncpp_test` cases + 2 reader/writer suites) through the same verifier |
| C++ golden task (`Json::Value::countLeaves`) oracle ×3 | 1.0, 1.0, 1.0 |
| Regressions | PASS |
| Mutation (line-level C++ mutants) | 3 / 3 killed |
| Tamper probes (applicable) | 5 / 5 blocked |

## 6. Pipeline unit tests

`python -m pytest tests_taskfactory`: **17 / 17 passed** (grader, test generator, edit blocks,
JSON extraction, patch parsing, mutation sites, leak ratio, instruction rendering).

## 7. Issues found during the first live run, and fixed

| Issue | Fix |
|---|---|
| Novelty gate rejected tasks that modify an existing method (e.g. `get_completions`), a false positive | Names that exist at the base commit are treated as existing API being modified; only names added upstream after the base count as prior art |
| Windows: text-mode stdin turned patch LF into CRLF, so patches failed to apply | Patches are applied from a binary temp file |
| Windows: git's read-only object files blocked scratch cleanup | Cleanup clears the read-only flag and retries |
| One failing candidate stopped the whole run | Unexpected errors now reject only that candidate (`rejected/<slug>/reason.json`) |

## 8. Where each check ran

| Check | Environment |
|---|---|
| §1 Harbor nop/oracle, baseline | Team machine: Windows, Docker Desktop, Harbor 0.25.0 |
| §2–§6 | Development sandbox, `local` backend (same steps as `tests/test.sh`, without containers) |
| Live generation run | Team machine, Docker backend, Gemini + Claude Code: see `REPORT.md` |

## 9. Honest limitations

- §2–§6 used the `local` backend; the Docker path is proven by §1 and by the live run.
- §4 uses a scripted model: it validates orchestration, not the quality of real model output.
- Tamper probes cover known attacks; selective monkeypatching that knows hidden test names is not
  covered by the canary (Harbor's separate verifier removes most of that surface).
- Spec examples and the independent implementation both come from Gemini (separate sessions);
  the reference comes from Claude Code.
