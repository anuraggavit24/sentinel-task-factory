"""Dry run: the full factory with a scripted model (no API keys, no network).

The scripted model answers every role from the golden task: the proposer returns the
golden proposal (without examples), the spec writer returns its examples, the
implementers apply the golden reference, the breaker returns wrong variants, the strong
solver solves and the weak solver fails. Everything else (gates, repair, packaging,
variation, report) runs for real. Used to test the orchestration end to end.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from . import repo
from .config import Config
from .llm import LLM, LLMResult

WRONG = [('"m": 60.0', '"m": 61.0'), ('"h": 3600.0', '"h": 3500.0'),
         ("seconds < self.min", "seconds <= self.min"), ('"d": 86400.0', '"d": 86000.0'),
         ("order.index(unit) <= last", "order.index(unit) < last"), ("float(value)", "int(value)")]


class ScriptedLLM(LLM):
    def __init__(self, cfg: Config, golden: str = "duration"):
        super().__init__(cfg)
        d = cfg.root / "golden" / golden
        self.golden = json.loads((d / "proposal.json").read_text())
        self.reference = (d / "reference.patch").read_text()

    def complete(self, role, system, prompt, *, json_mode=False, temperature=0.2, max_tokens=16000,
                 tag="", variant=0, spec=None):
        g = copy.deepcopy(self.golden)
        if tag.startswith("propose:"):
            out = {k: g[k] for k in ("title", "motivation", "public_api", "files_to_touch", "issue_refs")}
            out["slug"] = "duration-param-type"
            out["clauses"] = [{"id": c["id"], "text": c["text"]} for c in g["clauses"]]
            text = json.dumps(out)
        elif tag.startswith("examples:"):
            text = json.dumps({"clauses": [{"id": c["id"], "examples": c["examples"],
                                            "properties": c.get("properties", [])} for c in g["clauses"]]})
        elif tag.startswith("audit:"):
            text = json.dumps({"ambiguities": [{"clause": "R1", "issue": "bool input not specified",
                                                "severity": "low"}], "verdict": "clear"})
        elif tag.startswith("strengthen:"):
            # a boundary example the golden suite lacks (inclusive min / max)
            text = json.dumps({"examples": [
                {"kind": "eval", "setup": "import click", "expr": "click.Duration(min=10).convert('10', None, None)",
                 "expect": {"value": "10.0"}},
                {"kind": "eval", "setup": "import click", "expr": "click.Duration(max=60).convert('60', None, None)",
                 "expect": {"value": "60.0"}}]})
        elif tag.startswith("escalate:"):
            text = json.dumps({**g, "clauses": [{"id": c["id"], "text": c["text"]} for c in g["clauses"]]})
        else:
            text = "{}"
        res = LLMResult(text, "scripted:golden", 100, 100, 0.0, key=f"scripted-{tag}-{variant}")
        self._log_call(role, tag, res)
        return res

    def agent_edit(self, role, prompt, worktree: Path, *, tag="", variant=0, diff_paths=None):
        if role in ("implementer", "second_impl", "solver_strong"):
            repo.apply_patch(worktree, self.reference)
        elif role == "breaker":
            a, b = WRONG[variant % len(WRONG)]
            p = worktree / "src/click/types.py"
            p.write_text(p.read_text().replace(a, b, 1))
        # solver_weak: makes no change
        diff = repo.diff(worktree, paths=diff_paths)
        res = LLMResult(f"edited\nHOW: replaced {WRONG[variant % len(WRONG)][0]}" if role == "breaker" else "edited",
                        "scripted:golden", 50, 50, 0.0, key=f"scripted-{role}-{variant}")
        res.extra["diff"] = diff
        self._log_call(role, tag, res)
        return diff, res


def run_dry(cfg: Config) -> dict:
    from .pipeline import Factory
    raw = dict(cfg.raw)
    raw["project"] = dict(raw["project"], tasks_dir="dist/dryrun/tasks", evidence_dir="dist/dryrun/evidence",
                          rejected_dir="dist/dryrun/rejected", ledger_dir="dist/dryrun/ledger")
    raw["generation"] = dict(raw["generation"], target_tasks=1, max_candidates=1)
    dcfg = Config(raw=raw, root=cfg.root)
    for name in ("baseline.json", "analysis.json"):
        src = cfg.evidence / name
        if src.exists():
            (dcfg.evidence / name).write_text(src.read_text())
    fac = Factory(dcfg)
    fac.llm = ScriptedLLM(dcfg)
    return fac.run(1)
