"""Baseline: the full existing suite at base_commit, run N times in the task image.

pass_to_pass = tests that passed in every run (flaky or environment-dependent tests
are excluded and listed). The list is collected inside the sandbox, never on the host.
"""

from __future__ import annotations

from .adapters import Adapter
from .config import Config
from .repo import make_worktree
from .sandbox import Sandbox, scratch_tests_dir
from .util import log, read_json, write_json


def baseline_path(cfg: Config):
    return cfg.evidence / "baseline.json"


def compute_baseline(cfg: Config, adapter: Adapter, sandbox: Sandbox, runs: int = 3) -> dict:
    wt = make_worktree(cfg, "_baseline")
    tests_dir = scratch_tests_dir(cfg, adapter, "_baseline", {}, [], [], [])
    passed_sets, all_ids, outcomes = [], set(), []
    for i in range(runs):
        rr = sandbox.run_tests(wt, tests_dir, label=f"baseline{i}")
        if rr.infra_error:
            raise RuntimeError(f"baseline run failed: {rr.infra_error}\n{rr.log[-3000:]}")
        passed = {k for k, v in rr.results.items() if v == "passed"}
        passed_sets.append(passed)
        all_ids |= set(rr.results)
        outcomes.append({"passed": len(passed), "total": len(rr.results),
                         "failed": sorted(k for k, v in rr.results.items() if v in ("failed", "error"))})
        log(f"baseline run {i + 1}/{runs}: {len(passed)} passed of {len(rr.results)}")
    stable = set.intersection(*passed_sets)
    flaky = sorted(set.union(*passed_sets) - stable)
    data = {"base_commit": cfg.repo["base_commit"], "backend": sandbox.backend, "runs": outcomes,
            "pass_to_pass": sorted(stable), "flaky_excluded": flaky,
            "not_passing_at_base": sorted(all_ids - set.union(*passed_sets))}
    if any(o["failed"] for o in outcomes):
        log(f"WARNING: tests fail at base: {outcomes[0]['failed'][:10]}", level="warn")
    write_json(baseline_path(cfg), data)
    return data


def load_baseline(cfg: Config) -> dict:
    data = read_json(baseline_path(cfg))
    if not data or data.get("base_commit") != cfg.repo["base_commit"]:
        raise RuntimeError("no baseline for this base commit: run `python -m taskfactory setup` first")
    return data
