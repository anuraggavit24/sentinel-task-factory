"""Model code-writing stages: reference implementation (Claude Code by default), an
independent second implementation (another vendor), breaker wrong patches (held-out split),
and blind solves for difficulty. All patches are restricted to the adapter's source paths."""

from __future__ import annotations

import json
from pathlib import Path

from .adapters import Adapter
from .config import Config
from .llm import LLM, LLMError
from .repo import apply_patch, diff, make_worktree, reset_worktree

IMPLEMENT_PROMPT = """You are implementing a new feature in this repository (current directory).

{instruction}

FILES: {files}

Rules:
- Edit only library source files (under {src}). Never create or edit tests.
- You cannot run code. Read the relevant source, then make the change carefully.
- Match the requirement texts exactly: names, defaults, error types, message fragments.
- Keep existing behaviour unchanged unless a requirement says otherwise.
{extra}"""

SOLVE_PROMPT = """You are an AI coding agent. Implement the following task in this repository
(current directory). Edit only library source files under {src}.

{instruction}

FILES: {files}
"""

BREAKER_PROMPT = """Below is a correct implementation (as a diff) of a feature, and its specification.
Create a SUBTLY WRONG variant of the implementation that still looks plausible and still satisfies
most requirements, but violates requirement {clause_id} exactly: "{clause_text}".
Edit the files as they are now (the correct implementation is already applied).
After your edit blocks, add one final line: HOW: <one sentence describing the mistake>.

Specification:
{instruction}

Correct implementation diff:
```diff
{patch}
```

FILES: {files}
"""


def _src(adapter: Adapter) -> str:
    return ", ".join(adapter.source_paths)


def implement_reference(llm: LLM, cfg: Config, adapter: Adapter, name: str, instruction: str,
                        files: list[str], *, notes: str = "", variant: int = 0,
                        role: str = "implementer") -> tuple[str, dict]:
    wt = make_worktree(cfg, f"{name}-impl-{role}-{variant}")
    extra = f"\nPrevious attempt problems to fix:\n{notes}\n" if notes else ""
    prompt = IMPLEMENT_PROMPT.format(instruction=instruction, files=", ".join(files),
                                     src=_src(adapter), extra=extra)
    patch, res = llm.agent_edit(role, prompt, wt, tag=f"{role}:{name}", variant=variant,
                                diff_paths=adapter.source_paths)
    return patch, {"model": res.model, "key": res.key, "tokens": res.tokens_in + res.tokens_out,
                   "cached": res.cached}


def blind_solve(llm: LLM, cfg: Config, adapter: Adapter, name: str, instruction: str,
                files: list[str], role: str, attempt: int) -> tuple[str, dict]:
    wt = make_worktree(cfg, f"{name}-solve-{role}-{attempt}")
    prompt = SOLVE_PROMPT.format(instruction=instruction, files=", ".join(files), src=_src(adapter))
    try:
        patch, res = llm.agent_edit(role, prompt, wt, tag=f"solve:{role}:{name}", variant=attempt,
                                    diff_paths=adapter.source_paths)
    except LLMError as exc:
        return "", {"error": str(exc)}
    return patch, {"model": res.model, "key": res.key, "cached": res.cached}


def wrong_patches(llm: LLM, cfg: Config, adapter: Adapter, name: str, instruction: str,
                  reference_patch: str, clauses: list[dict], files: list[str], n: int) -> list[dict]:
    """Breaker: n plausible-but-wrong patches, each violating one named clause."""
    out: list[dict] = []
    if not clauses:
        return out
    wt = make_worktree(cfg, f"{name}-breaker")
    for i in range(n):
        clause = clauses[i % len(clauses)]
        reset_worktree(wt)
        apply_patch(wt, reference_patch)
        prompt = BREAKER_PROMPT.format(clause_id=clause["id"], clause_text=clause["text"],
                                       instruction=instruction, patch=reference_patch[:20000],
                                       files=", ".join(files))
        try:
            patch, res = llm.agent_edit("breaker", prompt, wt, tag=f"breaker:{name}:{i}",
                                        variant=i, diff_paths=adapter.source_paths)
        except LLMError as exc:
            out.append({"index": i, "clause": clause["id"], "error": str(exc)})
            continue
        how = ""
        for line in reversed((res.text or "").splitlines()):
            if line.strip().upper().startswith("HOW:"):
                how = line.split(":", 1)[1].strip()
                break
        if not patch.strip() or patch.strip() == reference_patch.strip():
            out.append({"index": i, "clause": clause["id"], "error": "no effective change"})
            continue
        out.append({"index": i, "clause": clause["id"], "how": how, "patch": patch,
                    "split": "repair" if i % 2 == 0 else "heldout", "model": res.model})
    return out
