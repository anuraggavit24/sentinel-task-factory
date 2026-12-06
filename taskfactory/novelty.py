"""Novelty gate (algorithm): the feature must not exist at the base commit, on upstream
HEAD, or as a closed upstream PR/issue (prior art)."""

from __future__ import annotations

import re

from .config import Config
from .repo import git
from .util import jaccard, words


def _short(name: str) -> str:
    return re.split(r"[.(]", name.strip())[-1] if "(" not in name else name.split("(")[0].split(".")[-1]


def check(cfg: Config, prop: dict, analysis: dict, prior_art: list[dict]) -> dict:
    reasons: list[str] = []
    warnings: list[str] = []
    base_defs = set(analysis.get("base_symbols", []))
    upstream_defs = set(analysis.get("upstream_symbols", []))
    for api in prop.get("public_api", []):
        name = _short(api.get("name", ""))
        if not name:
            continue
        kind = api.get("kind", "")
        if kind in ("class", "function"):
            if name in upstream_defs and name not in base_defs:
                reasons.append(f"`{name}` already defined on upstream {cfg.repo.get('upstream_ref')}")
            elif name in base_defs and name[:1].isupper():
                reasons.append(f"`{name}` already exists at base")
        else:
            # parameters/methods: look for an existing definition in the files the task touches
            for rel in prop.get("files_to_touch", []):
                p = cfg.base_src / rel
                if p.exists() and re.search(rf"\bdef {re.escape(name)}\b|\b{re.escape(name)}\s*:", p.read_text()):
                    warnings.append(f"`{name}` already appears in {rel} at base (check it is new behaviour)")
    # upstream full-text check for distinctive names
    try:
        up = cfg.upstream_clone
        ref = cfg.repo.get("upstream_ref", "origin/main")
        for api in prop.get("public_api", []):
            name = _short(api.get("name", ""))
            if name in base_defs:
                continue  # exists at the base commit: the task modifies existing API (allowed)
            if len(name) >= 6 and api.get("kind") in ("class", "function", "method"):
                res = git(["grep", "-l", "-w", f"def {name}", ref, "--", "src/"], up, check=False)
                res2 = git(["grep", "-l", "-w", f"class {name}", ref, "--", "src/"], up, check=False)
                if res.stdout.strip() or res2.stdout.strip():
                    reasons.append(f"`{name}` exists on upstream {ref}")
    except Exception:  # noqa: BLE001
        warnings.append("upstream clone unavailable for full-text novelty check")
    # prior art: closed PRs / issues with a near-identical title
    title_words = words(prop.get("title", ""))
    best, best_title = 0.0, ""
    for pa in prior_art:
        s = jaccard(title_words, words(pa["title"]))
        if s > best:
            best, best_title = s, f"#{pa['number']} {pa['title']}"
    threshold = cfg.gates.get("novelty_pr_similarity", 0.55)
    if best >= threshold:
        reasons.append(f"prior art: closed upstream {best_title!r} (title similarity {best:.2f})")
    return {"ok": not reasons, "reasons": sorted(set(reasons)), "warnings": warnings,
            "prior_art_max": round(best, 3), "prior_art_closest": best_title}
