"""Diff-scoped AST mutation testing (algorithm, no model).

Mutates only the lines the reference patch adds: comparison/boolean/arithmetic operator
swaps, constant tweaks (numbers, strings, booleans), negated conditions, removed raises,
and returns replaced by None. A mutant is killed when at least one feature test fails
(or the run crashes / times out). Survivors are listed for review.
"""

from __future__ import annotations

import ast
import copy
import random
import shutil
from pathlib import Path

from .repo import added_lines
from .sandbox import Sandbox
from .util import log

_CMP_SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
             ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In,
             ast.Is: ast.IsNot, ast.IsNot: ast.Is}
_BIN_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult,
             ast.Div: ast.Mult, ast.Mod: ast.FloorDiv}


def _on_lines(node: ast.AST, lines: set[int]) -> bool:
    return getattr(node, "lineno", -1) in lines


class _Collector(ast.NodeVisitor):
    def __init__(self, lines: set[int]):
        self.lines = lines
        self.sites: list[tuple[str, int]] = []   # (kind, ordinal among nodes of that visit order)
        self.i = 0
        self.docstrings: set[int] = set()

    def generic_visit(self, node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                self.docstrings.add(id(body[0].value))
        if _on_lines(node, self.lines) and id(node) not in self.docstrings:
            for kind in _kinds(node):
                self.sites.append((kind, self.i))
        self.i += 1
        super().generic_visit(node)


def _kinds(node: ast.AST) -> list[str]:
    k = []
    if isinstance(node, ast.Compare) and type(node.ops[0]) in _CMP_SWAP:
        k.append("cmp")
    if isinstance(node, ast.BoolOp):
        k.append("bool")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_SWAP:
        k.append("bin")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        k.append("not")
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            k.append("bool_const")
        elif isinstance(node.value, (int, float)):
            k.append("num")
        elif isinstance(node.value, str) and 0 < len(node.value) < 200:
            k.append("str")
    if isinstance(node, ast.If):
        k.append("if_neg")
    if isinstance(node, ast.Raise):
        k.append("raise_rm")
    if isinstance(node, ast.Return) and node.value is not None:
        k.append("return_none")
    return k


class _Mutator(ast.NodeTransformer):
    def __init__(self, target: int, kind: str):
        self.target, self.kind, self.i, self.done = target, kind, 0, False

    def generic_visit(self, node):
        idx = self.i
        self.i += 1
        if idx == self.target and not self.done:
            new = _apply(node, self.kind)
            if new is not None:
                self.done = True
                return new
        return super().generic_visit(node)


def _apply(node: ast.AST, kind: str):
    n = copy.deepcopy(node)
    if kind == "cmp":
        n.ops = [_CMP_SWAP[type(n.ops[0])]()] + n.ops[1:]
    elif kind == "bool":
        n.op = ast.Or() if isinstance(n.op, ast.And) else ast.And()
    elif kind == "bin":
        n.op = _BIN_SWAP[type(n.op)]()
    elif kind == "not":
        return n.operand
    elif kind == "bool_const":
        n.value = not n.value
    elif kind == "num":
        n.value = n.value + 1
    elif kind == "str":
        n.value = "XX" if n.value != "XX" else "YY"
    elif kind == "if_neg":
        n.test = ast.UnaryOp(op=ast.Not(), operand=n.test)
    elif kind == "raise_rm":
        return ast.Pass()
    elif kind == "return_none":
        n.value = ast.Constant(value=None)
    else:
        return None
    return n


_TEXT_SWAPS = [(" == ", " != "), (" != ", " == "), (" <= ", " < "), (" >= ", " > "),
               (" < ", " <= "), (" > ", " >= "), (" && ", " || "), (" || ", " && "),
               ("true", "false"), ("false", "true"), (" + 1", " - 1"), (" - 1", " + 1")]


def _text_mutants(path: Path, rel: str, lines: list[int]) -> list[dict]:
    """Line-level operator swaps for non-Python sources (e.g. C++)."""
    src = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    out = []
    for ln in lines:
        if ln - 1 >= len(src):
            continue
        line = src[ln - 1]
        if line.strip().startswith(("//", "/*", "*", "#")):
            continue
        for a, b in _TEXT_SWAPS:
            if a in line:
                new = src[:]
                new[ln - 1] = line.replace(a, b, 1)
                out.append({"file": rel, "kind": f"text:{a.strip()}", "site": ln, "source": "".join(new)})
        if line.strip().startswith("return ") and line.strip().endswith(";"):
            pass
    return out


def generate_mutants(worktree: Path, patch: str, max_mutants: int, seed: int = 7) -> list[dict]:
    mutants: list[dict] = []
    for rel, lines in added_lines(patch).items():
        p = worktree / rel
        if not p.exists() or not lines:
            continue
        if not rel.endswith(".py"):
            if rel.endswith((".cpp", ".h", ".hpp", ".cc", ".c")):
                mutants += _text_mutants(p, rel, lines)
            continue
        src = p.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        col = _Collector(set(lines))
        col.visit(tree)
        for kind, target in col.sites:
            m = _Mutator(target, kind)
            new_tree = m.visit(copy.deepcopy(tree))
            if not m.done:
                continue
            ast.fix_missing_locations(new_tree)
            try:
                new_src = ast.unparse(new_tree)
            except Exception:  # noqa: BLE001
                continue
            if new_src == ast.unparse(tree):
                continue
            mutants.append({"file": rel, "kind": kind, "site": target, "source": new_src})
    rng = random.Random(seed)
    if len(mutants) > max_mutants:
        mutants = rng.sample(mutants, max_mutants)
    mutants.sort(key=lambda m: (m["file"], m["site"], m["kind"]))
    for i, m in enumerate(mutants):
        m["id"] = f"m{i:03d}"
    return mutants


def run_mutation(sandbox: Sandbox, worktree_with_ref: Path, patch: str, tests_dir: Path,
                 feature_files: list[str], f2p: list[str], max_mutants: int, label: str) -> dict:
    mutants = generate_mutants(worktree_with_ref, patch, max_mutants)
    results = []
    work = worktree_with_ref.parent / "mutant"
    for m in mutants:
        if work.exists():
            shutil.rmtree(work)
        shutil.copytree(worktree_with_ref, work, ignore=shutil.ignore_patterns(".git"))
        (work / m["file"]).write_text(m["source"], encoding="utf-8")
        rr = sandbox.run_tests(work, tests_dir, only=[f"{sandbox.adapter.test_dir}/{f}" for f in feature_files],
                               label=f"{label}-{m['id']}")
        if rr.infra_error and not rr.results:
            killed, why = True, "crash/timeout"
        else:
            failing = [t for t in f2p if rr.results.get(t) != "passed"]
            killed, why = bool(failing), (failing[0] if failing else "survived")
        results.append({"id": m["id"], "file": m["file"], "kind": m["kind"], "killed": killed, "by": why})
    shutil.rmtree(work, ignore_errors=True)
    total = len(results)
    killed = sum(r["killed"] for r in results)
    score = killed / total if total else 1.0
    log(f"mutation {label}: {killed}/{total} killed ({score:.0%})")
    return {"total": total, "killed": killed, "score": round(score, 4),
            "survivors": [r for r in results if not r["killed"]], "results": results}
