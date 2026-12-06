"""Real demand: open GitHub issues (feature ideas) and closed PRs (prior art for novelty).

Fetched once and committed to data/ so runs are reproducible offline. Set GITHUB_TOKEN
to raise the API rate limit (optional).
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request

from .config import Config
from .util import log, read_json, write_json

FEATURE_WORDS = re.compile(r"\b(add|allow|support|option|new|feature|ability|enable|provide|parameter)\b", re.I)


def _repo_slug(cfg: Config) -> str:
    m = re.search(r"github\.com/([^/]+/[^/.]+)", cfg.repo["url"])
    if not m:
        raise ValueError("repo url is not a GitHub url")
    return m.group(1)


def _search(q: str, pages: int) -> list[dict]:
    items: list[dict] = []
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "sentinel-task-factory"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    for page in range(1, pages + 1):
        url = "https://api.github.com/search/issues?" + urllib.parse.urlencode(
            {"q": q, "per_page": 100, "page": page, "sort": "updated"})
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        batch = data.get("items", [])
        items += batch
        if len(batch) < 100:
            break
    return items


def fetch(cfg: Config, refresh: bool = False) -> dict:
    path = cfg.root / "data" / f"issues_{cfg.repo.get('adapter', 'repo')}.json"
    cached = read_json(path)
    if cached and not refresh:
        return cached
    slug = _repo_slug(cfg)
    try:
        open_issues = _search(f"repo:{slug} is:issue is:open", pages=3)
        closed_prs = _search(f"repo:{slug} is:pr is:closed", pages=5)
        closed_issues = _search(f"repo:{slug} is:issue is:closed", pages=5)
    except Exception as exc:  # noqa: BLE001
        log(f"GitHub fetch failed ({exc}); continuing without issue data", level="warn")
        return cached or {"open_issues": [], "prior_art": []}
    def slim(i: dict) -> dict:
        return {"number": i["number"], "title": i["title"],
                "labels": [l["name"] for l in i.get("labels", [])],
                "body": (i.get("body") or "")[:1200], "state": i.get("state"),
                "is_pr": "pull_request" in i}
    data = {"repo": slug,
            "open_issues": [slim(i) for i in open_issues],
            "prior_art": [{"number": i["number"], "title": i["title"], "is_pr": "pull_request" in i}
                          for i in closed_prs + closed_issues]}
    write_json(path, data)
    log(f"issues: {len(data['open_issues'])} open, {len(data['prior_art'])} closed PR/issue titles")
    return data


def feature_requests(data: dict, limit: int = 40) -> list[dict]:
    """Open issues that read like feature requests (not bug reports or docs)."""
    out = []
    for i in data.get("open_issues", []):
        if i.get("is_pr"):
            continue
        labels = " ".join(i.get("labels", [])).lower()
        if any(w in labels for w in ("bug", "docs")) and "feature" not in labels:
            continue
        if FEATURE_WORDS.search(i["title"]) or "feature" in labels or "enhancement" in labels:
            out.append(i)
    return out[:limit]
