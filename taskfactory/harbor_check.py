"""The organisers' validation matrix, run with the real Harbor CLI.

  harbor lint <task>
  harbor run -p <task> -a nop    -k 1 -o <out> --no-delete -y   -> expect 0.0
  harbor run -p <task> -a oracle -k 1 -o <out> --no-delete -y   -> expect 1.0
A null reward (environment crash) is retried, and recorded as an infra error, never as a verdict.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from .config import Config
from .util import log, read_json, rmtree, run, write_json


def available() -> bool:
    return shutil.which("harbor") is not None


def lint(task_dir: Path) -> dict:
    res = run(["harbor", "lint", str(task_dir)], timeout=300)
    return {"ok": res.ok, "output": (res.stdout + res.stderr)[-3000:]}


def _find_reward(out_dir: Path, since: float) -> float | None:
    cands = [p for p in out_dir.rglob("reward.txt") if p.stat().st_mtime >= since - 1]
    for p in sorted(cands, key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            return float(p.read_text().strip().splitlines()[0])
        except (ValueError, IndexError):
            continue
    for p in sorted(out_dir.rglob("result.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        if p.stat().st_mtime < since - 1:
            continue
        data = read_json(p, {})
        vr = (data or {}).get("verifier_result") or {}
        rewards = vr.get("rewards") or {}
        if "reward" in rewards:
            return float(rewards["reward"])
    return None


def run_agent(task_dir: Path, agent: str, out_dir: Path, retries: int = 3) -> dict:
    attempts = []
    for i in range(retries):
        start = time.time()
        res = run(["harbor", "run", "-p", str(task_dir), "-a", agent, "-k", "1", "-o", str(out_dir),
                   "--no-delete", "-y"], timeout=3600)
        reward = _find_reward(out_dir, start)
        attempts.append({"exit": res.code, "reward": reward, "seconds": round(res.seconds, 1),
                         "tail": (res.stdout + res.stderr)[-800:] if reward is None else ""})
        if reward is not None:
            return {"reward": reward, "attempts": attempts}
        log(f"harbor {agent} on {task_dir.name}: null reward (infra), retry {i + 1}/{retries}", level="warn")
    return {"reward": None, "attempts": attempts}


def check_task(cfg: Config, task_dir: Path, runs: int = 1) -> dict:
    out_root = cfg.root / cfg.get("harbor", "jobs_dir", "jobs") / task_dir.name
    retries = cfg.get("harbor", "null_reward_retries", 3)
    summary: dict = {"task": task_dir.name, "lint": lint(task_dir), "nop": [], "oracle": []}
    for i in range(runs):
        summary["nop"].append(run_agent(task_dir, "nop", out_root / f"nop{i}", retries)["reward"])
        summary["oracle"].append(run_agent(task_dir, "oracle", out_root / f"oracle{i}", retries)["reward"])
    summary["pass"] = (summary["lint"]["ok"] and all(r == 0.0 for r in summary["nop"])
                       and all(r == 1.0 for r in summary["oracle"]))
    write_json(cfg.evidence / task_dir.name / "harbor" / "summary.json", summary)
    cert_path = task_dir / "certificate.json"
    cert = read_json(cert_path, {})
    if cert:
        cert.setdefault("gates", {})["G8_harbor"] = {k: summary[k] for k in ("nop", "oracle", "pass")} | \
            {"lint_ok": summary["lint"]["ok"]}
        write_json(cert_path, cert)
    log(f"harbor {task_dir.name}: lint={'ok' if summary['lint']['ok'] else 'FAIL'} "
        f"nop={summary['nop']} oracle={summary['oracle']}")
    return summary


def clean_images(prefix: str = "hb__") -> None:
    """Remove images left behind by --no-delete runs."""
    res = run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"])
    for img in res.stdout.splitlines():
        if img.startswith(prefix):
            run(["docker", "image", "rm", "-f", img])
