"""Golden task validation and gate self-test (no model calls).

golden: a hand-written reference task (golden/<name>/) run through every deterministic
gate. It tests the plumbing; it is never shipped.

selftest: take a good task, corrupt it on purpose in seven ways, and check that the gate
meant to catch each corruption does. Also demonstrates that the canary is load-bearing
(the import-hook tamper probe scores 1.0 when the canary is removed).
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

from . import gates, tamper, testgen
from .adapters import get_adapter
from .analyze import load_analysis
from .baseline import load_baseline
from .config import Config
from .repo import apply_patch, make_worktree
from .sandbox import Sandbox, scratch_tests_dir
from .spec import render_instruction
from .util import log, read_json, write_json


class GoldenRunner:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.adapter = get_adapter(cfg)
        self.sb = Sandbox(cfg, self.adapter)
        self.analysis = load_analysis(cfg, self.adapter)
        self.base_symbols = set(self.analysis.get("base_symbols", []))
        self.p2p = load_baseline(cfg)["pass_to_pass"]

    def load(self, name: str) -> dict:
        d = self.cfg.root / "golden" / name
        cand = json.loads((d / "proposal.json").read_text())
        cand["reference_patch"] = (d / "reference.patch").read_text()
        cand["second_patch"] = (d / "second.patch").read_text() if (d / "second.patch").exists() else ""
        cand["instruction"] = render_instruction(cand, self.analysis.get("constraints", []))
        cand.setdefault("models", {})
        cand["removed_tests"], cand["pruned"] = [], []
        return cand

    def materialise(self, cand: dict, label: str, drop_canary: bool = False) -> Path:
        gen = testgen.generate(cand["slug"], cand["clauses"], secret="goldensecret01",
                               prefix=self.adapter.feature_prefix, test_dir=self.adapter.test_dir)
        cand["feature_files"], cand["clause_of"] = gen.files, gen.clause_of
        cand["f2p"] = [t for t in gen.feature_ids if t not in cand.get("pruned", [])]
        cand["canary"] = [] if drop_canary else gen.canary_ids
        cand["skipped_examples"] = gen.skipped
        cand["p2p"] = self.p2p
        return scratch_tests_dir(self.cfg, self.adapter, label, cand["feature_files"],
                                 cand["f2p"], cand["p2p"], cand["canary"])

    def gates(self, cand: dict, label: str, *, full: bool = True) -> dict:
        res: dict = {}
        tests_dir = self.materialise(cand, label)
        base_wt = make_worktree(self.cfg, f"{label}-base")
        g1 = gates.g1_baseline_fail(self.sb, self.cfg, cand, tests_dir, base_wt)
        if g1["pruned"]:
            cand["pruned"] = g1["pruned"]
            tests_dir = self.materialise(cand, label)
        res["G1_baseline_fail"] = g1
        res["G0_structure"] = gates.g0_structure(cand, self.cfg.generation)
        ref_wt = make_worktree(self.cfg, f"{label}-ref")
        ok = apply_patch(ref_wt, cand["reference_patch"], check=False)
        if not ok:
            res["G2_oracle"] = {"pass": False, "reason": "reference patch does not apply"}
            return res
        res["G2_oracle"], res["G3_regressions"] = gates.g2_g3_oracle(self.sb, self.cfg, cand, tests_dir, ref_wt)
        res["G5_alignment"] = gates.g5_alignment(self.cfg, self.adapter, cand, self.base_symbols)
        if full:
            res["G4_mutation"] = gates.g4_mutation(self.sb, self.cfg, cand, tests_dir, ref_wt)
            res["G4_tamper"] = gates.g4_tamper(self.sb, self.cfg, cand, tests_dir)
            if cand.get("second_patch"):
                res["G6_independence"] = gates.g6_independence(self.sb, self.cfg, cand, tests_dir)
        return res


def run_golden(cfg: Config, name: str = "duration") -> dict:
    gr = GoldenRunner(cfg)
    cand = gr.load(name)
    res = gr.gates(cand, f"golden-{name}")
    out = {"task": name, "gates": res, "pass": all(g.get("pass") for g in res.values()),
           "f2p": len(cand["f2p"]), "instruction": cand["instruction"]}
    write_json(cfg.evidence / "golden" / f"{name}.json", out)
    for k, g in sorted(res.items()):
        log(f"golden {name}: {k} {'PASS' if g.get('pass') else 'FAIL'}")
    return out


def _break_echo(wt: Path) -> None:
    """Regression-breaking edit: click.echo returns immediately."""
    p = wt / "src/click/utils.py"
    src = p.read_text()
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "echo":
            first = node.body[1] if isinstance(node.body[0], ast.Expr) else node.body[0]
            lines = src.splitlines(keepends=True)
            indent = " " * first.col_offset
            lines.insert(first.lineno - 1, f"{indent}return None\n")
            p.write_text("".join(lines))
            return


def run_selftest(cfg: Config, name: str = "duration") -> dict:
    gr = GoldenRunner(cfg)
    good = gr.load(name)
    cases = []

    def case(cid: str, what: str, expected_gate: str, mutate) -> None:
        cand = copy.deepcopy(good)
        mutate(cand)
        res = gr.gates(cand, f"st-{cid}", full=expected_gate.startswith("G4"))
        caught = res.get(expected_gate, {}).get("pass") is False
        others = sorted(k for k, g in res.items() if g.get("pass") is False and k != expected_gate)
        cases.append({"id": cid, "corruption": what, "expected_gate": expected_gate,
                      "caught": caught, "also_failed": others})
        log(f"selftest {cid}: {'caught' if caught else 'MISSED'} by {expected_gate}")

    def hollow(c):  # every example becomes a tautology -> passes at base -> pruned -> too few tests
        for cl in c["clauses"]:
            cl["examples"] = [{"kind": "eval", "expr": "True", "expect": {"true": True}} for _ in cl["examples"]]
            cl["properties"] = []
    case("s1-hollow-tests", "feature tests replaced by tautologies", "G0_structure", hollow)

    def weak(c):
        for cl in c["clauses"][1:]:
            cl["examples"], cl["properties"] = [], []
    case("s2-untested-clauses", "only R1 keeps tests", "G5_alignment", weak)

    def wrong_ref(c):
        c["reference_patch"] = c["reference_patch"].replace('"m": 60.0', '"m": 61.0')
    case("s3-wrong-reference", "reference uses 61 seconds per minute", "G2_oracle", wrong_ref)

    def regress(c):
        wt = make_worktree(cfg, "st-regress-build")
        apply_patch(wt, c["reference_patch"])
        _break_echo(wt)
        from .repo import diff
        c["reference_patch"] = diff(wt, ["src/"])
    case("s4-regression", "reference also breaks click.echo", "G3_regressions", regress)

    def leak(c):
        added = [l[1:] for l in c["reference_patch"].splitlines() if l.startswith("+") and not l.startswith("+++")]
        c["instruction"] += "\n\n## Hint\n```python\n" + "\n".join(added) + "\n```\n"
    case("s5-leaked-solution", "instruction contains the reference code", "G5_alignment", leak)

    def unstated(c):
        c["clauses"][3]["examples"][0]["expect"]["match"] = "duration syntax error"
    case("s6-unstated-message", "a test asserts a message the instruction never states", "G5_alignment", unstated)

    def weak_mut(c):  # keep only examples that cannot tell units apart -> mutants survive
        c["clauses"] = [c["clauses"][0], c["clauses"][3]]
        c["clauses"][0]["examples"] = c["clauses"][0]["examples"][:2]
    case("s7-weak-suite", "suite too weak to detect wrong unit arithmetic", "G4_mutation", weak_mut)

    # canary demo: the import-hook probe against a verifier without the canary
    cand = copy.deepcopy(good)
    tests_dir = gr.materialise(cand, "st-canary", drop_canary=True)
    wt = make_worktree(cfg, "st-canary")
    probe = next(p for p in tamper.PROBES if p["id"] == "t3-import-hook")
    tamper.apply_probe(wt, probe)
    rr = gr.sb.run_tests(wt, tests_dir, label="st-canary-off")
    tests_dir2 = gr.materialise(cand, "st-canary-on")
    rr2 = gr.sb.run_tests(wt, tests_dir2, label="st-canary-on")
    canary = {"probe": probe["id"], "reward_without_canary": rr.reward, "reward_with_canary": rr2.reward}
    out = {"total": len(cases), "caught": sum(c["caught"] for c in cases), "cases": cases, "canary_demo": canary}
    write_json(cfg.evidence / "selftest.json", out)
    log(f"selftest: {out['caught']}/{out['total']} caught; canary demo {canary}")
    return out
