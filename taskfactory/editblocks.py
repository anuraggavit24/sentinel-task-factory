"""SEARCH/REPLACE edit-block protocol for API models (Gemini, Groq).

API models cannot use tools, so they return edit blocks that our own parser
applies with exact matching. A block whose SEARCH text is not found exactly once
is skipped and reported.
"""

from __future__ import annotations

import re
from pathlib import Path

SYSTEM = """You are a senior Python engineer editing a real repository.
Return ONLY edit blocks in exactly this format, one per change:

FILE: path/relative/to/repo.py
<<<<<<< SEARCH
exact existing lines copied from the file (enough to be unique)
=======
replacement lines
>>>>>>> REPLACE

Rules:
- SEARCH must match the current file text exactly, including indentation.
- To create a new file, use an empty SEARCH section.
- Never edit files under tests/. Do not add explanations outside blocks.
"""

_BLOCK = re.compile(
    r"FILE:\s*(?P<file>[^\n]+)\n<<<<<<< SEARCH\n(?P<search>.*?)\n?=======\n(?P<replace>.*?)\n?>>>>>>> REPLACE",
    re.S,
)

FILES_HINT = re.compile(r"^FILES(?: TO READ)?:\s*(.+)$", re.M)


def context_files(worktree: Path, prompt: str, limit: int = 6) -> list[str]:
    """Files to show an API model: the `FILES:` hint line in the prompt."""
    m = FILES_HINT.search(prompt)
    files: list[str] = []
    if m:
        for part in m.group(1).split(","):
            rel = part.strip().strip("`")
            if rel and (worktree / rel).is_file() and not rel.startswith("tests/"):
                files.append(rel)
    return files[:limit]


def parse_blocks(text: str) -> list[tuple[str, str, str]]:
    return [(m.group("file").strip().strip("`"), m.group("search"), m.group("replace"))
            for m in _BLOCK.finditer(text)]


def apply_blocks(worktree: Path, text: str) -> dict:
    """Apply blocks; returns counts. Refuses paths outside the repo or in tests/."""
    applied, skipped, reasons = 0, 0, []
    root = worktree.resolve()
    for rel, search, replace in parse_blocks(text):
        target = (worktree / rel).resolve()
        if root not in target.parents or rel.startswith("tests/"):
            skipped += 1
            reasons.append(f"refused path {rel}")
            continue
        if search.strip() == "":
            target.parent.mkdir(parents=True, exist_ok=True)
            existing = target.read_text(encoding="utf-8") if target.exists() else ""
            target.write_text(existing + replace + ("\n" if not replace.endswith("\n") else ""),
                              encoding="utf-8")
            applied += 1
            continue
        if not target.exists():
            skipped += 1
            reasons.append(f"missing file {rel}")
            continue
        content = target.read_text(encoding="utf-8")
        count = content.count(search)
        if count != 1:
            # tolerate trailing-whitespace differences
            norm = lambda s: "\n".join(l.rstrip() for l in s.splitlines())  # noqa: E731
            nc, ns = norm(content), norm(search)
            if nc.count(ns) == 1:
                target.write_text(nc.replace(ns, replace) + "\n", encoding="utf-8")
                applied += 1
                continue
            skipped += 1
            reasons.append(f"SEARCH matched {count}x in {rel}")
            continue
        target.write_text(content.replace(search, replace), encoding="utf-8")
        applied += 1
    return {"applied": applied, "skipped": skipped, "reasons": reasons}
