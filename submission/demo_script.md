# Demo video script (target 4–5 minutes)

1. **Problem (20 s).** "Model builders need verifiable coding tasks. Hand-writing them is slow;
   automated factories produce broken, gameable or easy tasks. Ours fixes that."
2. **Principle (15 s).** Show README table "What makes it different". AI proposes, algorithms decide.
3. **Setup (30 s).** `python -m taskfactory setup` output: image, baseline 2,434 x3, analysis, issues.
4. **Self-test (40 s).** `python -m taskfactory selftest`: 7 corruptions caught; canary demo
   (import-hook attack scores 1.0 without the canary, 0.0 with it).
5. **One task end to end (90 s).** `python -m taskfactory build-one --cell param-types`, narrate the
   log: proposal from a real issue → novelty → examples → reference (Claude) + independent (Gemini)
   → repair round if any → breaker → mutation → tamper → blind solvers → band.
6. **A package (30 s).** Open `tasks/<slug>/instruction.md`, `task.toml`, `certificate.json`.
7. **Official matrix (30 s).** `python -m taskfactory harbor`: lint, nop 0.0, oracle 1.0.
8. **Evidence (30 s).** `report/dashboard.html`, REPORT.md, `evidence/funnel.jsonl`, `rejected/`.
9. **Judges (15 s).** `python -m taskfactory verify --harbor` and `replay`: no API key needed.
10. **Limits (10 s).** One honest sentence from docs/TECHNICAL.md §9.
