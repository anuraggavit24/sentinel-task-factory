"""Set-level variation (G7), measured on behaviour rather than names.

- distinct taxonomy cells (subsystem x change kind)
- no two tasks change the same top-level symbol (computed from the patches' AST)
- instruction word overlap (Jaccard) below a threshold
- cross-task matrix: task j's reference run against task i's feature tests; a task whose
  tests are satisfied by another task's solution is a duplicate. (A matrix of zeros is
  necessary but not sufficient: differently named APIs score 0 trivially, hence the
  symbol and module overlap checks above.)
"""

from __future__ import annotations

import ast
from itertools import combinations
from pathlib import Path

from .config import Config
from .repo import added_lines, apply_patch, make_worktree
from .sandbox import Sandbox
from .util import jaccard, words


def touched_symbols(worktree_with_patch: Path, patch: str) -> list[str]:
    """Top-level def/class (and Class.method) names that enclose lines the patch adds."""
    out: set[str] = set()
    for rel, lines in added_lines(patch).items():
        p = worktree_with_patch / rel
        if not rel.endswith(".py") or not p.exists():
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        line_set = set(lines)
        for node in tree.body:
            end = getattr(node, "end_lineno", node.lineno)
            if not any(node.lineno <= l <= end for l in line_set):
                continue
            if isinstance(node, ast.ClassDef):
                hit_method = False
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        e = getattr(sub, "end_lineno", sub.lineno)
                        if any(sub.lineno <= l <= e for l in line_set):
                            out.add(f"{rel}:{node.name}.{sub.name}")
                            hit_method = True
                if not hit_method:
                    out.add(f"{rel}:{node.name}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.add(f"{rel}:{node.name}")
            else:
                out.add(f"{rel}:<module>")
    return sorted(out)


def check_set(cfg: Config, sb: Sandbox, cands: list[dict], tests_dirs: dict[str, Path]) -> dict:
    maxj = cfg.gates.get("variation_max_jaccard", 0.40)
    pairs = []
    problems = []
    for a, b in combinations(cands, 2):
        jw = jaccard(words(a["instruction"]), words(b["instruction"]))
        shared = sorted(set(s for s in a.get("touched_symbols", []) if not s.endswith("<module>"))
                        & set(s for s in b.get("touched_symbols", []) if not s.endswith("<module>")))
        pairs.append({"a": a["slug"], "b": b["slug"], "instruction_jaccard": round(jw, 3),
                      "shared_symbols": shared})
        if jw > maxj:
            problems.append(f"{a['slug']} / {b['slug']}: instruction overlap {jw:.2f} > {maxj}")
        if shared:
            problems.append(f"{a['slug']} / {b['slug']}: both change {', '.join(shared)}")
    cells = [c.get("category") for c in cands]
    if len(set(cells)) < len(cells):
        problems.append(f"repeated taxonomy cells: {cells}")
    matrix: dict[str, dict[str, float]] = {}
    for ti in cands:
        row = {}
        for tj in cands:
            if ti["slug"] == tj["slug"]:
                row[tj["slug"]] = 1.0
                continue
            wt = make_worktree(cfg, f"xk-{tj['slug']}")
            if not apply_patch(wt, tj["reference_patch"], check=False):
                row[tj["slug"]] = 0.0
                continue
            rr = sb.run_tests(wt, tests_dirs[ti["slug"]],
                              only=[f"{sb.adapter.test_dir}/{f}" for f in ti["feature_files"]], label=f"xk-{ti['slug']}-{tj['slug']}")
            passed = sum(1 for t in ti["f2p"] if rr.results.get(t) == "passed")
            row[tj["slug"]] = round(passed / max(len(ti["f2p"]), 1), 3)
        matrix[ti["slug"]] = row
    dupes = [f"{i} satisfied by {j}" for i, row in matrix.items() for j, v in row.items() if i != j and v >= 1.0]
    problems += dupes
    return {"pass": not problems, "problems": problems, "pairs": pairs, "cross_task_matrix": matrix,
            "cells": cells}
