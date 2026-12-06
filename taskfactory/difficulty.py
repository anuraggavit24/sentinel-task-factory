"""Measured difficulty and steering.

A strong and a weak blind solver each attempt the task k times from instruction.md and
a clean checkout only (never the tests or the reference). Every patch is graded by the
task's own verifier. Band mapping is fixed in factory.toml before any run:
  share of all attempts scoring 1.0 >= easy_at -> easy, >= medium_at -> medium, else hard.
Steering: tasks outside the target bands are escalated (more interacting requirements),
regenerated and re-gated, up to max_escalations times.
"""

from __future__ import annotations

from pathlib import Path

from .adapters import Adapter
from .config import Config
from .gates import score_patch
from .implement import blind_solve
from .llm import LLM
from .sandbox import Sandbox
from .util import log


def band_for(share: float, dcfg: dict) -> str:
    if share >= dcfg.get("easy_at", 0.667):
        return "easy"
    if share >= dcfg.get("medium_at", 0.334):
        return "medium"
    return "hard"


def calibrate(llm: LLM, cfg: Config, adapter: Adapter, sb: Sandbox, cand: dict, tests_dir: Path) -> dict:
    dcfg = cfg.difficulty
    k = int(dcfg.get("attempts_per_solver", 3))
    attempts = []
    for role in ("solver_strong", "solver_weak"):
        for a in range(k):
            patch, meta = blind_solve(llm, cfg, adapter, cand["slug"], cand["instruction"],
                                      cand.get("files_to_touch", []), role, a)
            if not patch.strip():
                attempts.append({"solver": role, "attempt": a, "reward": 0.0,
                                 "model": meta.get("model", ""), "note": meta.get("error", "empty patch")})
                continue
            rr = score_patch(sb, cfg, cand, tests_dir, patch, f"{cand['slug']}-solve-{role}-{a}")
            attempts.append({"solver": role, "attempt": a, "reward": rr.reward if rr.reward is not None else 0.0,
                             "model": meta.get("model", ""), "reason": rr.grading.get("reason", "")})
    full = [a for a in attempts if a["reward"] >= 1.0]
    share = len(full) / len(attempts) if attempts else 0.0
    strong = [a for a in attempts if a["solver"] == "solver_strong"]
    weak = [a for a in attempts if a["solver"] == "solver_weak"]
    rate = lambda xs: sum(1 for x in xs if x["reward"] >= 1.0) / len(xs) if xs else 0.0  # noqa: E731
    mean = lambda xs: sum(x["reward"] for x in xs) / len(xs) if xs else 0.0  # noqa: E731
    result = {
        "band": band_for(share, dcfg), "source": "measured", "share_full_reward": round(share, 3),
        "strong_solve_rate": round(rate(strong), 3), "weak_solve_rate": round(rate(weak), 3),
        "strong_mean_reward": round(mean(strong), 3), "weak_mean_reward": round(mean(weak), 3),
        "discrimination": round(rate(strong) - rate(weak), 3),
        "attempts": attempts,
        "possibly_underspecified": bool(strong) and max(a["reward"] for a in strong) < 0.5,
    }
    log(f"difficulty {cand['slug']}: {result['band']} (strong {result['strong_solve_rate']:.0%}, "
        f"weak {result['weak_solve_rate']:.0%})")
    return result


def in_target(diff: dict, dcfg: dict) -> bool:
    return diff.get("band") in dcfg.get("target_bands", ["medium", "hard"])
