"""Render instruction.md from a proposal (algorithm, not a model).

The instruction is the only thing the solver sees. It states the motivation, the exact
public interface, numbered requirements R1..Rn (each with one illustrative example), and
the repository's unwritten rules (extracted from its own tests by the adapter).
"""

from __future__ import annotations

import textwrap


def _example_line(ex: dict) -> str:
    kind = ex.get("kind", "eval")
    exp = ex.get("expect") or {}
    setup = textwrap.dedent(ex.get("setup") or "").strip()
    if kind == "eval":
        expr = ex.get("expr", "")
        if "raises" in exp:
            msg = f" with a message containing `{exp['match']}`" if exp.get("match") else ""
            tail = f"raises `{exp['raises']}`{msg}"
        elif "value" in exp:
            tail = f"returns `{exp['value'] if isinstance(exp['value'], str) else repr(exp['value'])}`"
        else:
            tail = "is true"
        code = (setup + "\n" if setup else "") + expr
        return f"```python\n{code}\n```\n{tail}."
    if kind == "cli":
        args = " ".join(ex.get("args") or [])
        bits = []
        if "exit_code" in exp:
            bits.append(f"exits with code {exp['exit_code']}")
        for s in exp.get("output_contains", []) or []:
            bits.append(f"output contains `{s}`")
        return f"```python\n{setup}\n```\nInvoking it with `{args}` " + ", ".join(bits) + "."
    return ""


def render_instruction(prop: dict, constraints: list[str]) -> str:
    out = [f"# {prop['title']}", "", prop.get("motivation", "").strip(), ""]
    api = prop.get("public_api") or []
    if api:
        out += ["## Public interface", ""]
        for a in api:
            out.append(f"- `{a.get('signature') or a['name']}` ({a.get('kind', 'api')}): {a.get('description', '').strip()}")
        out.append("")
    out += ["## Requirements", "",
            "Every requirement below is checked by hidden tests. Follow the exact names, "
            "values and message texts given here.", ""]
    for c in prop["clauses"]:
        out.append(f"**{c['id']}.** {c['text'].strip()}")
        exs = c.get("examples") or []
        if exs:
            line = _example_line(exs[0])
            if line:
                out += ["", "Example:", line]
        out.append("")
    if constraints:
        out += ["## Constraints", ""]
        out += [f"- {c}" for c in constraints]
        out.append("")
    out += ["## Notes", "",
            "- The repository is checked out at `/app`. Implement the feature in the library source.",
            "- Existing behaviour that these requirements do not mention must not change.", ""]
    return "\n".join(out)


def leak_ratio(instruction: str, patch: str) -> float:
    """Share of the solution's added code lines that appear verbatim in the instruction."""
    added = [l[1:].strip() for l in patch.splitlines()
             if l.startswith("+") and not l.startswith("+++")]
    added = [l for l in added if len(l) > 12 and not l.startswith(("#", '"""', "'''"))]
    if not added:
        return 0.0
    hits = sum(1 for l in added if l in instruction)
    return hits / len(added)
