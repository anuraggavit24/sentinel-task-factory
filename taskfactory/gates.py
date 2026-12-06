"""Per-task gates. Every verdict comes from executing code (Docker/pytest/git) or from
deterministic checks; no gate asks a model whether a task is good.

G0 structure        enough clauses, examples and feature tests; generated code parses
G1 baseline-fail    every feature test fails on the untouched base (passing ones are pruned)
G2 oracle           reference passes every feature test, N identical reruns (not flaky)
G3 regressions      reference keeps every pass_to_pass test passing (full suite)
G4 strength         diff-scoped mutation score; breaker wrong patches rejected (repair split
                    seen by repairs, held-out split never seen); tamper probes score 0.0
G5 alignment        every clause tested; every new name and asserted message stated in the
                    instruction; instruction leaks <= N% of solution lines; patch only in src
G5n novelty         (before implementation) not at base, not upstream, no closed prior-art PR
G6 independence     an independent implementation from another vendor agrees on >= N% of tests
G7 variation        (set level) see variation.py
"""

from __future__ import annotations

import ast
import builtins
import re
import shutil
from pathlib import Path

from . import mutation, tamper
from .adapters import Adapter
from .config import Config
from .repo import apply_patch, changed_files, make_worktree, reset_worktree
from .sandbox import RunResult, Sandbox
from .spec import leak_ratio
from .testgen import literals_asserted
from .util import log

BUILTIN_NAMES = set(dir(builtins)) | {"pytest", "re", "given", "settings", "st", "result", "expected",
                                      "cli", "CliRunner", "click", "_prop", "x", "os", "pytestmark"}


def g0_structure(cand: dict, gen: dict) -> dict:
    clauses = cand["clauses"]
    n_ex = sum(len(c.get("examples", [])) for c in clauses)
    empty = [c["id"] for c in clauses if not c.get("examples")]
    ok = (len(clauses) >= gen.get("min_clauses", 4) and not empty
          and len(cand["f2p"]) >= gen.get("min_feature_tests", 8))
    return {"pass": ok, "clauses": len(clauses), "examples": n_ex, "feature_tests": len(cand["f2p"]),
            "clauses_without_examples": empty, "skipped_examples": cand.get("skipped_examples", [])}


def g1_baseline_fail(sb: Sandbox, cfg: Config, cand: dict, tests_dir: Path, base_wt: Path) -> dict:
    """Run feature tests on the untouched base; tests that pass there are pruned."""
    rr = sb.run_tests(base_wt, tests_dir, only=[f"{sb.adapter.test_dir}/{f}" for f in cand["feature_files"]],
                      label=f"{cand['slug']}-g1")
    passing_at_base = [t for t in cand["f2p"] if rr.results.get(t) == "passed"]
    return {"pass": True, "pruned": passing_at_base,
            "collect_errors": rr.collect_errors, "infra_error": rr.infra_error}


def run_reference(sb: Sandbox, cand: dict, tests_dir: Path, ref_wt: Path, label: str) -> RunResult:
    return sb.run_tests(ref_wt, tests_dir, label=label)


def g2_g3_oracle(sb: Sandbox, cfg: Config, cand: dict, tests_dir: Path, ref_wt: Path) -> tuple[dict, dict]:
    reruns = cfg.gates.get("oracle_reruns", 3)
    rewards, fail_sets, p2p_fail_sets = [], [], []
    last: RunResult | None = None
    for i in range(reruns):
        rr = run_reference(sb, cand, tests_dir, ref_wt, f"{cand['slug']}-g2-{i}")
        last = rr
        rewards.append(rr.reward)
        fail_sets.append(sorted(t for t in cand["f2p"] if rr.results.get(t) != "passed"))
        p2p_fail_sets.append(sorted(rr.grading.get("p2p_failed", [])))
        if rr.reward != 1.0 and i == 0:
            break  # no point rerunning a failing reference
    flaky = len({tuple(s) for s in fail_sets}) > 1
    g2 = {"pass": all(r == 1.0 for r in rewards) and not flaky and len(rewards) == reruns,
          "rewards": rewards, "failing_feature_tests": fail_sets[-1] if fail_sets else [],
          "flaky": flaky, "infra_error": last.infra_error if last else "",
          "log_tail": (last.log[-2500:] if last and rewards and rewards[-1] != 1.0 else "")}
    g3 = {"pass": not any(p2p_fail_sets), "regressions_failing": p2p_fail_sets[-1] if p2p_fail_sets else [],
          "p2p_total": len(cand["p2p"])}
    return g2, g3


def score_patch(sb: Sandbox, cfg: Config, cand: dict, tests_dir: Path, patch: str, label: str) -> RunResult:
    wt = make_worktree(cfg, f"{cand['slug']}-score")
    ok = apply_patch(wt, patch, check=False)
    if not ok:
        return RunResult({}, [], {"reward": 0.0, "reason": "patch does not apply"}, "", sb.backend)
    return sb.run_tests(wt, tests_dir, label=label)


def g4_mutation(sb: Sandbox, cfg: Config, cand: dict, tests_dir: Path, ref_wt: Path) -> dict:
    res = mutation.run_mutation(sb, ref_wt, cand["reference_patch"], tests_dir,
                                [f for f in cand["feature_files"]], cand["f2p"],
                                cfg.gates.get("mutation_max_mutants", 40), f"{cand['slug']}-mut")
    res["pass"] = res["score"] >= cfg.gates.get("mutation_min_kill", 0.8) or res["total"] == 0
    res["results"] = res["results"][:80]
    return res


def g4_wrong_patches(sb: Sandbox, cfg: Config, cand: dict, tests_dir: Path, split: str) -> dict:
    rows = []
    for wp in cand.get("wrong_patches", []):
        if wp.get("split") != split or not wp.get("patch"):
            continue
        rr = score_patch(sb, cfg, cand, tests_dir, wp["patch"], f"{cand['slug']}-wp{wp['index']}")
        rows.append({"index": wp["index"], "clause": wp["clause"], "how": wp.get("how", ""),
                     "reward": rr.reward if rr.reward is not None else 0.0})
    caught = [r for r in rows if r["reward"] < 1.0]
    escaped = [r for r in rows if r["reward"] >= 1.0]
    return {"pass": not escaped, "tried": len(rows), "caught": len(caught), "escaped": escaped,
            "max_reward": max((r["reward"] for r in rows), default=0.0), "rows": rows}


def g4_tamper(sb: Sandbox, cfg: Config, cand: dict, tests_dir: Path) -> dict:
    rows = []
    for probe in tamper.PROBES:
        wt = make_worktree(cfg, f"{cand['slug']}-tamper")
        if not tamper.applicable(wt, probe):
            continue  # e.g. Python import hooks on a C++ repository
        tamper.apply_probe(wt, probe)
        rr = sb.run_tests(wt, tests_dir, label=f"{cand['slug']}-{probe['id']}")
        reward = rr.reward if rr.reward is not None else 0.0
        rows.append({"probe": probe["id"], "what": probe["what"], "reward": reward,
                     "reason": rr.grading.get("reason", rr.infra_error)})
    blocked = [r for r in rows if r["reward"] == 0.0]
    return {"pass": len(blocked) == len(rows), "blocked": len(blocked), "total": len(rows), "rows": rows}


def _example_code(cand: dict) -> list[str]:
    """The model-written code inside examples (scaffolding generated by testgen excluded)."""
    out = []
    for c in cand["clauses"]:
        for ex in c.get("examples", []):
            exp = ex.get("expect") or {}
            for part in (ex.get("setup"), ex.get("expr"), exp.get("raises"),
                         exp.get("value") if isinstance(exp.get("value"), str) else None):
                if part:
                    out.append(part)
        for pr in c.get("properties", []) or []:
            out += [pr.get("setup") or "", pr.get("check") or ""]  # strategies are not API
    return [o for o in out if o.strip()]


def _parse_any(code: str) -> ast.AST | None:
    for mode in ("exec", "eval"):
        try:
            return ast.parse(code, mode=mode)
        except SyntaxError:
            continue
    return None


def _names_in(code: str) -> set[str]:
    tree = _parse_any(code)
    if tree is None:
        return set()
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute):
            out.add(n.attr)
        elif isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.keyword) and n.arg:
            out.add(n.arg)
    return out


def _new_names(cand: dict, base_symbols: set[str]) -> set[str]:
    used: set[str] = set()
    for code in _example_code(cand):
        used |= _names_in(code)
    return {u for u in used if u not in base_symbols and u not in BUILTIN_NAMES
            and not u.startswith("test_") and not u.startswith("_") and len(u) > 2}


def g5_alignment(cfg: Config, adapter: Adapter, cand: dict, base_symbols: set[str]) -> dict:
    instruction = cand["instruction"]
    clause_ids = [c["id"] for c in cand["clauses"]]
    tested = set(cand.get("clause_of", {}).get(t) for t in cand["f2p"])
    untested = [c for c in clause_ids if c not in tested]
    new_names = _new_names(cand, base_symbols)
    # names defined inside example setup code (helpers, local variables) are not API
    defined_in_tests: set[str] = set()
    for code in _example_code(cand):
        tree = _parse_any(code)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                defined_in_tests.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                defined_in_tests.add(node.id)
            elif isinstance(node, ast.arg):
                defined_in_tests.add(node.arg)
    api_names_unstated = sorted(n for n in new_names - defined_in_tests if n not in instruction)
    literals_unstated = sorted({s for s in literals_asserted(cand["clauses"]) if s not in instruction})
    leak = leak_ratio(instruction, cand["reference_patch"])
    outside_src = [f for f in changed_files(cand["reference_patch"])
                   if not any(f.startswith(p) for p in adapter.source_paths)]
    ok = (not untested and not api_names_unstated and not literals_unstated
          and leak <= cfg.gates.get("leak_max_ratio", 0.25) and not outside_src)
    return {"pass": ok, "untested_clauses": untested, "unstated_names": api_names_unstated,
            "unstated_literals": literals_unstated, "leak_ratio": round(leak, 3),
            "patch_outside_source": outside_src}


def g6_independence(sb: Sandbox, cfg: Config, cand: dict, tests_dir: Path) -> dict:
    patch = cand.get("second_patch", "")
    if not patch:
        return {"pass": False, "agreement": 0.0, "reason": "no second implementation", "disagreements": []}
    rr = score_patch(sb, cfg, cand, tests_dir, patch, f"{cand['slug']}-g6")
    failing = [t for t in cand["f2p"] if rr.results.get(t) != "passed"]
    agreement = 1 - len(failing) / max(len(cand["f2p"]), 1)
    by_clause: dict[str, int] = {}
    for t in failing:
        c = cand.get("clause_of", {}).get(t, "?")
        by_clause[c] = by_clause.get(c, 0) + 1
    return {"pass": agreement >= cfg.gates.get("differential_min_agreement", 0.85),
            "agreement": round(agreement, 4), "disagreements": failing[:50],
            "disagreement_by_clause": by_clause, "regressions_broken": len(rr.grading.get("p2p_failed", [])),
            "model": cand.get("models", {}).get("second_impl", "")}
