"""Model-proposal stages ("AI proposes"): feature proposer, spec writer, escalation,
add-only test strengthening, and the instruction auditor. Every output is a structured
JSON object that deterministic code then validates and turns into artefacts."""

from __future__ import annotations

import json
import re

from .analyze import api_digest
from .llm import LLM
from .util import slugify

PROPOSER_SYSTEM = """You design realistic feature-development tasks for an existing open-source
library, used to evaluate AI coding agents. You never propose bug fixes.
A good task: a feature a real maintainer could accept; additive or a deliberate behaviour
change; fully testable through the public API with deterministic results; no network, no
real credentials, no reliance on terminal size, time of day or OS. Respond with JSON only."""

PROPOSER_PROMPT = """Repository: {repo} at release {tag}.

Design ONE new feature task in this area of the library:
- cell id: {cell_id}
- subsystem: {subsystem}
- focus: {focus}
- change kind: {change_kind}

The feature MUST NOT already exist in the library (now or upstream). Names that already exist
and therefore cannot be the new feature's main name include: {taken}.

Tasks already designed (yours must differ in behaviour, not wording, and must not change the same
top-level class or function): {existing}

Real open feature requests you may draw from (prefer grounding the task in one of these):
{issues}

Public API of the library at this release:
{api}

Rules the existing test suite enforces (the implementation must respect them):
{constraints}

Write {min_clauses}-{max_clauses} numbered requirement clauses. Each clause must be precise enough
that two independent engineers would write behaviourally identical code. Put every exact value,
default, error type and error-message fragment the tests will check in the clause text, in
backticks. Prefer requirements that interact with existing features (e.g. defaults, envvars,
multiple=True, help output, error reporting) over isolated helpers.

Return JSON:
{{"title": "Add ...", "slug": "short-kebab-name", "motivation": "2-4 sentences: who needs it and why",
  "issue_refs": [issue numbers used, or []],
  "public_api": [{{"name": "click.X", "kind": "class|function|method|parameter|attribute",
                  "signature": "X(a: int = 0)", "description": "..."}}],
  "files_to_touch": ["src/..."],
  "clauses": [{{"id": "R1", "text": "..."}}]}}"""

SPEC_WRITER_SYSTEM = """You write executable acceptance examples for a feature specification,
WITHOUT seeing any implementation. Every expected value must follow exactly from the requirement
text. Use only the public names given in the specification plus the library's existing API.
Respond with JSON only."""

SPEC_WRITER_PROMPT = """Feature specification:
{spec}

For EVERY clause write at least {min_ex} examples (normal cases, edge cases, error cases).
Example formats (Python code strings; `setup` may define helpers; import what you use inside setup):
  {{"kind": "eval", "setup": "import click\\nt = click.X()", "expr": "t.method(1)",
    "expect": {{"value": "Python literal, e.g. 3 or 'a' or (1, 2)"}}}}
  {{"kind": "eval", "setup": "...", "expr": "...", "expect": {{"raises": "click.BadParameter", "match": "exact message fragment from the clause text"}}}}
  {{"kind": "eval", "setup": "...", "expr": "boolean expression", "expect": {{"true": true}}}}
  {{"kind": "cli", "setup": "import click\\n@click.command()\\n@click.option('--n', type=int)\\ndef cli(n):\\n    click.echo(n)",
    "args": ["--n", "3"], "input": null,
    "expect": {{"exit_code": 0, "output_contains": ["3"], "output_not_contains": []}}}}
{extra_formats}
Optionally per clause (Python libraries only), Hypothesis properties: {{"strategy": "st.integers(0, 1000)", "setup": "import click", "check": "boolean expression over x"}}

Hard rules:
- `match` strings and `output_contains` strings MUST appear verbatim in the clause text.
- No randomness, no time, no network, no files outside tempfile, no terminal-size dependence.
- For `convert(value, param, ctx)` style calls pass None for param and ctx.
- Compare floats only when the value is exact (e.g. 1.5), never computed approximations.

Return JSON: {{"clauses": [{{"id": "R1", "examples": [...], "properties": [...]}}]}}"""

ESCALATE_PROMPT = """This task turned out too easy: {difficulty}.
Make it harder WITHOUT making it ambiguous. Keep every existing clause unchanged and add 2-3 new
clauses that require reasoning across existing features of the library (interaction with
defaults, environment variables, multiple values, error precedence, help rendering, or another
subsystem). Each new clause must be as precise as the existing ones, with exact values and
message fragments in backticks.

Current specification:
{spec}

Return JSON with the same shape as before: {{"title", "slug", "motivation", "issue_refs",
"public_api", "files_to_touch", "clauses"}} where clauses = old clauses + new ones."""

STRENGTHEN_PROMPT = """A deliberately WRONG implementation of the feature below passed all current
examples. It violates clause {clause_id}: "{clause_text}".
How it is wrong (from its author): {how}

Write 2-4 NEW examples for clause {clause_id} that a correct implementation passes and this wrong
one fails. Same formats and hard rules as before.

Specification:
{spec}

Return JSON: {{"examples": [...]}}"""

AUDIT_SYSTEM = """You review a task instruction for an AI coding benchmark. You only see the
instruction. Find places where two careful engineers could implement different observable
behaviour. Respond with JSON only."""

AUDIT_PROMPT = """Instruction:
{instruction}

Return JSON: {{"ambiguities": [{{"clause": "R1", "issue": "what is unclear", "severity": "high|low"}}],
"verdict": "clear|ambiguous"}}"""


def spec_text(prop: dict) -> str:
    keep = {k: prop[k] for k in ("title", "motivation", "public_api") if k in prop}
    keep["clauses"] = [{"id": c["id"], "text": c["text"]} for c in prop["clauses"]]
    return json.dumps(keep, indent=2)


def propose(llm: LLM, analysis: dict, cell: dict, existing: list[dict], issues: list[dict],
            repo_name: str, tag: str, gen_cfg: dict, variant: int = 0) -> dict:
    taken = sorted({s for s in analysis.get("base_symbols", []) if s[:1].isupper()})[:150]
    existing_txt = "\n".join(f"- {e['title']} (changes: {', '.join(e.get('touched_symbols', [])) or 'n/a'})"
                             for e in existing) or "(none yet)"
    issues_txt = "\n".join(f"- #{i['number']}: {i['title']} -- {i['body'][:300].strip()!r}"
                           for i in issues[:25]) or "(none available)"
    prompt = PROPOSER_PROMPT.format(
        repo=repo_name, tag=tag, cell_id=cell["id"], subsystem=cell["subsystem"],
        focus=cell["focus"], change_kind=cell["change_kind"], taken=", ".join(taken),
        existing=existing_txt, issues=issues_txt,
        api=api_digest(analysis, focus=cell["subsystem"]),
        constraints="\n".join(f"- {c}" for c in analysis.get("constraints", [])),
        min_clauses=gen_cfg.get("min_clauses", 4), max_clauses=gen_cfg.get("max_clauses", 7))
    data, _ = llm.complete_json("proposer", PROPOSER_SYSTEM, prompt, temperature=0.7,
                                tag=f"propose:{cell['id']}", variant=variant)
    return normalise_proposal(data, cell)


def normalise_proposal(data: dict, cell: dict) -> dict:
    data = dict(data)
    data["slug"] = slugify(data.get("slug") or data.get("title", "task"), 40)
    data["category"] = cell["id"]
    data["change_kind"] = cell.get("change_kind", "")
    data["subsystem"] = cell.get("subsystem", "")
    clauses = []
    for i, c in enumerate(data.get("clauses", []), start=1):
        text = c.get("text") if isinstance(c, dict) else str(c)
        clauses.append({"id": f"R{i}", "text": (text or "").strip(),
                        "examples": c.get("examples", []) if isinstance(c, dict) else [],
                        "properties": c.get("properties", []) if isinstance(c, dict) else []})
    data["clauses"] = clauses
    data.setdefault("public_api", [])
    data.setdefault("files_to_touch", [])
    data.setdefault("issue_refs", [])
    return data


def write_examples(llm: LLM, prop: dict, min_ex: int, only: list[str] | None = None,
                   variant: int = 0, extra_formats: str = "") -> dict:
    """Spec writer fills examples for clauses (all, or only the ids given)."""
    target = dict(prop)
    if only:
        target = dict(prop, clauses=[c for c in prop["clauses"] if c["id"] in only])
    data, _ = llm.complete_json("spec_writer", SPEC_WRITER_SYSTEM,
                                SPEC_WRITER_PROMPT.format(spec=spec_text(target), min_ex=min_ex,
                                                          extra_formats=extra_formats),
                                temperature=0.2, tag=f"examples:{prop['slug']}", variant=variant)
    by_id = {c.get("id"): c for c in data.get("clauses", [])}
    for c in prop["clauses"]:
        if only and c["id"] not in only:
            continue
        got = by_id.get(c["id"], {})
        c["examples"] = list(got.get("examples", []))
        c["properties"] = list(got.get("properties", []))
    return prop


def escalate(llm: LLM, prop: dict, difficulty: dict, cell: dict, variant: int = 0) -> dict:
    data, _ = llm.complete_json("proposer", PROPOSER_SYSTEM,
                                ESCALATE_PROMPT.format(difficulty=json.dumps(difficulty), spec=spec_text(prop)),
                                temperature=0.5, tag=f"escalate:{prop['slug']}", variant=variant)
    new = normalise_proposal(data, cell)
    new["slug"] = prop["slug"]
    old_texts = {c["text"] for c in prop["clauses"]}
    # keep old clause examples; new clauses get examples from the spec writer
    old_by_text = {c["text"]: c for c in prop["clauses"]}
    for c in new["clauses"]:
        if c["text"] in old_by_text:
            c["examples"] = old_by_text[c["text"]]["examples"]
            c["properties"] = old_by_text[c["text"]].get("properties", [])
    new["escalated_from"] = len(prop["clauses"])
    new["new_clause_ids"] = [c["id"] for c in new["clauses"] if c["text"] not in old_texts]
    return new


def strengthen(llm: LLM, prop: dict, clause_id: str, how: str, variant: int = 0) -> list[dict]:
    clause = next((c for c in prop["clauses"] if c["id"] == clause_id), None)
    if clause is None:
        return []
    data, _ = llm.complete_json("spec_writer", SPEC_WRITER_SYSTEM,
                                STRENGTHEN_PROMPT.format(clause_id=clause_id, clause_text=clause["text"],
                                                         how=how, spec=spec_text(prop)),
                                temperature=0.3, tag=f"strengthen:{prop['slug']}:{clause_id}",
                                variant=variant)
    return list(data.get("examples", []))


def audit(llm: LLM, instruction: str, slug: str) -> dict:
    data, res = llm.complete_json("auditor", AUDIT_SYSTEM, AUDIT_PROMPT.format(instruction=instruction),
                                  temperature=0.0, tag=f"audit:{slug}")
    data["model"] = res.model
    return data


def clause_numbers(text: str) -> list[str]:
    return re.findall(r"\bR\d+\b", text)
