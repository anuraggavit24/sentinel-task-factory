"""Repository analysis (pure algorithm, Python AST): public API map, test map,
unwritten rules, and a symbol index at base and at upstream HEAD."""

from __future__ import annotations

import ast
from pathlib import Path

from .adapters import Adapter
from .config import Config
from .repo import ensure_base_snapshot, ensure_upstream, git
from .util import log, read_json, write_json


def _sig(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    try:
        args = ast.unparse(fn.args)
    except Exception:  # noqa: BLE001
        args = "..."
    ret = f" -> {ast.unparse(fn.returns)}" if fn.returns is not None else ""
    return f"{fn.name}({args}){ret}"


def module_api(path: Path, rel: str) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    classes, functions, constants = [], [], []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            methods = [_sig(n) for n in node.body
                       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and (not n.name.startswith("_") or n.name == "__init__")]
            bases = [ast.unparse(b) for b in node.bases]
            classes.append({"name": node.name, "bases": bases, "methods": methods,
                            "lineno": node.lineno,
                            "doc": (ast.get_docstring(node) or "").split("\n\n")[0][:240]})
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            functions.append({"sig": _sig(node), "lineno": node.lineno,
                              "doc": (ast.get_docstring(node) or "").split("\n\n")[0][:200]})
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.isupper():
                    constants.append(t.id)
    return {"module": rel, "classes": classes, "functions": functions, "constants": constants,
            "lines": len(path.read_text(encoding="utf-8").splitlines())}


def symbol_index(root: Path, src_glob: str = "src/**/*.py") -> set[str]:
    """Every top-level and class-level name defined in the source tree."""
    names: set[str] = set()
    for p in root.glob(src_glob):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.arg):
                names.add(node.arg)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        names.add(t.id)
                    elif isinstance(t, ast.Attribute):
                        names.add(t.attr)
    return names


def analyze(cfg: Config, adapter: Adapter) -> dict:
    base = ensure_base_snapshot(cfg)
    modules = []
    if hasattr(adapter, "api_modules"):
        modules = adapter.api_modules(base)
    else:
        for p in sorted(base.glob("src/**/*.py")):
            rel = p.relative_to(base).as_posix()
            if "/_" in rel and not rel.endswith("__init__.py"):
                continue  # private modules
            modules.append(module_api(p, rel))
    tests = {}
    for p in sorted(base.glob(f"{adapter.test_dir}/**/test_*.py")) if adapter.language == "python" else []:
        rel = p.relative_to(base).as_posix()
        tree = ast.parse(p.read_text(encoding="utf-8"))
        tests[rel] = sum(1 for n in ast.walk(tree)
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"))
    exported = []
    init = base / "src" / adapter.name / "__init__.py"
    if init.exists():
        for node in ast.parse(init.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.ImportFrom):
                exported += [a.asname or a.name for a in node.names]
    base_symbols = adapter.symbol_index(base) if hasattr(adapter, "symbol_index") else symbol_index(base)
    upstream_symbols: list[str] = []
    try:
        up = ensure_upstream(cfg)
        ref = cfg.repo.get("upstream_ref", "origin/main")
        pattern = r"(def|class) [A-Za-z_][A-Za-z0-9_]*" if adapter.language == "python" else r"(class|struct) [A-Za-z_][A-Za-z0-9_]*"
        res = git(["grep", "-h", "-o", "-E", pattern, ref, "--", *adapter.source_paths], up, check=False)
        upstream_symbols = sorted({line.split()[1] for line in res.stdout.splitlines() if " " in line})
    except Exception as exc:  # noqa: BLE001
        log(f"upstream symbol index unavailable: {exc}", level="warn")
    data = {"base_commit": cfg.repo["base_commit"], "modules": modules, "tests": tests,
            "exported": exported, "constraints": adapter.constraints(base),
            "base_symbols": sorted(base_symbols), "upstream_symbols": upstream_symbols,
            "taxonomy": adapter.taxonomy()}
    write_json(cfg.evidence / "analysis.json", data)
    log(f"analysis: {len(modules)} modules, {sum(tests.values())} test functions, "
        f"{len(base_symbols)} symbols, {len(data['constraints'])} constraints")
    return data


def load_analysis(cfg: Config, adapter: Adapter) -> dict:
    data = read_json(cfg.evidence / "analysis.json")
    if not data or data.get("base_commit") != cfg.repo["base_commit"]:
        data = analyze(cfg, adapter)
    return data


def api_digest(analysis: dict, focus: str | None = None, max_chars: int = 14000) -> str:
    """Compact text API map for prompts. Modules matching `focus` come first, in full."""
    mods = analysis["modules"]
    if focus:
        mods = sorted(mods, key=lambda m: 0 if m["module"] in focus else 1)
    out, size = [], 0
    for m in mods:
        lines = [f"## {m['module']} ({m['lines']} lines)"]
        for c in m["classes"]:
            lines.append(f"class {c['name']}({', '.join(c['bases'])}): {c['doc'][:120]}")
            for meth in c["methods"][:25]:
                lines.append(f"    def {meth}")
        for f in m["functions"]:
            lines.append(f"def {f['sig']}")
        block = "\n".join(lines)
        if size + len(block) > max_chars:
            out.append(f"## {m['module']} (omitted)")
            continue
        out.append(block)
        size += len(block)
    return "\n".join(out)
