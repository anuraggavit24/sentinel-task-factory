"""Step-4 difficulty experiment: does difficulty steering work at all?

Builds N candidates in different taxonomy cells (no escalation), measures each with the
strong and weak blind solvers, then escalates the first easy one and re-measures. The
result (evidence/experiment.json) decides whether steering stays the headline feature.
"""

from __future__ import annotations

from . import difficulty as diffmod
from . import propose
from .config import Config
from .pipeline import Factory, Rejected
from .util import log, write_json


def run_experiment(cfg: Config, n: int = 3) -> dict:
    raw = dict(cfg.raw)
    raw["difficulty"] = dict(raw["difficulty"], max_escalations=0)
    from .config import Config as C
    fac = Factory(C(raw=raw, root=cfg.root))
    rows, built = [], []
    for i, cell in enumerate(fac.adapter.taxonomy()[: n * 2]):
        if len(built) >= n:
            break
        try:
            prop = propose.propose(fac.llm, fac.analysis, cell, built, fac.feature_requests,
                                   cfg.repo["url"], cfg.repo["tag"], cfg.generation, variant=100 + i)
            cand = fac.build(prop, built)
        except Rejected as exc:
            rows.append({"cell": cell["id"], "rejected": exc.gate})
            continue
        built.append(cand)
        rows.append({"cell": cell["id"], "slug": cand["slug"], "difficulty": cand.get("difficulty")})
    escalation = None
    easy = next((c for c in built if c.get("difficulty", {}).get("band") == "easy"), None)
    if easy:
        cell = next(c for c in fac.adapter.taxonomy() if c["id"] == easy["category"])
        harder = propose.escalate(fac.llm, easy, easy["difficulty"], cell)
        try:
            cand2 = fac.build(harder, [b for b in built if b is not easy], depth=99)
            escalation = {"slug": easy["slug"], "before": easy["difficulty"], "after": cand2.get("difficulty"),
                          "clauses_before": len(easy["clauses"]), "clauses_after": len(cand2["clauses"]),
                          "still_valid": True}
        except Rejected as exc:
            escalation = {"slug": easy["slug"], "before": easy["difficulty"], "still_valid": False,
                          "rejected_at": exc.gate}
    verdict = "steering works" if escalation and escalation.get("still_valid") and \
        diffmod.in_target(escalation.get("after") or {}, cfg.difficulty) else "steering not demonstrated"
    out = {"candidates": rows, "escalation": escalation, "verdict": verdict}
    write_json(cfg.evidence / "experiment.json", out)
    log(f"experiment: {verdict}")
    return out
