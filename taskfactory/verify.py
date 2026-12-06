"""Judge-side re-check of shipped packages, with no model and no API key.

For every tasks/<slug>: package hash vs certificate, F2P fail at base, oracle x3 and
regressions, mutation, recorded wrong patches (repair + held-out) re-scored, tamper
probes, cross-task matrix; optionally the official Harbor nop/oracle runs.

replay: re-run the whole factory with TF_MODE=replay (every model response read from
ledger/) and compare the rebuilt packages' hashes with tasks/.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import gates, harbor_check
from .adapters import get_adapter
from .config import Config
from .repo import apply_patch, make_worktree
from .sandbox import Sandbox
from .util import log, read_json, tree_hash, write_json
from .variation import check_set


def verify(cfg: Config, with_harbor: bool = False) -> dict:
    adapter = get_adapter(cfg)
    sb = Sandbox(cfg, adapter)
    sb.prepare()
    rows, cands, tests_dirs = [], [], {}
    for task_dir in sorted(p.parent for p in cfg.tasks.glob("*/task.toml")):
        slug = task_dir.name
        cert = read_json(task_dir / "certificate.json", {})
        cand = read_json(cfg.evidence / slug / "candidate.json", {})
        tests_dir = task_dir / "tests"
        row = {"task": slug, "hash": "match" if tree_hash(task_dir, exclude=["certificate.json"]) == cert.get("package_hash") else "MISMATCH"}
        cand["f2p"] = read_json(tests_dir / "fail_to_pass.json", [])
        cand["p2p"] = read_json(tests_dir / "pass_to_pass.json", [])
        cand["feature_files"] = {p.name: p.read_text() for p in sorted((tests_dir / "feature").glob("*.py"))}
        cand["reference_patch"] = (task_dir / "solution" / "solution.patch").read_text()
        cand.setdefault("slug", slug)
        base_wt = make_worktree(cfg, f"verify-{slug}-base")
        g1 = gates.g1_baseline_fail(sb, cfg, cand, tests_dir, base_wt)
        row["f2p_pass_at_base"] = len(g1["pruned"])
        ref_wt = make_worktree(cfg, f"verify-{slug}-ref")
        apply_patch(ref_wt, cand["reference_patch"])
        g2, g3 = gates.g2_g3_oracle(sb, cfg, cand, tests_dir, ref_wt)
        row["oracle"] = g2["rewards"]
        row["regressions"] = "ok" if g3["pass"] else f"{len(g3['regressions_failing'])} failing"
        row["mutation"] = gates.g4_mutation(sb, cfg, cand, tests_dir, ref_wt)["score"]
        rep = gates.g4_wrong_patches(sb, cfg, cand, tests_dir, "repair")
        held = gates.g4_wrong_patches(sb, cfg, cand, tests_dir, "heldout")
        row["wrong_patches"] = f"{rep['caught'] + held['caught']}/{rep['tried'] + held['tried']}"
        tam = gates.g4_tamper(sb, cfg, cand, tests_dir)
        row["tamper"] = f"{tam['blocked']}/{tam['total']}"
        if with_harbor and harbor_check.available():
            hb = harbor_check.check_task(cfg, task_dir, runs=1)
            row["harbor"] = {"nop": hb["nop"], "oracle": hb["oracle"], "lint": hb["lint"]["ok"]}
        row["pass"] = (row["hash"] == "match" and row["f2p_pass_at_base"] == 0 and g2["pass"] and g3["pass"]
                       and tam["blocked"] == tam["total"] and not rep["escaped"] and not held["escaped"])
        rows.append(row)
        cands.append(cand)
        tests_dirs[slug] = tests_dir
        log(f"verify {slug}: {'PASS' if row['pass'] else 'FAIL'} {row}")
    xs = check_set(cfg, sb, cands, tests_dirs) if len(cands) > 1 else {"pass": True}
    out = {"tasks": rows, "cross_task_ok": xs.get("pass"), "pass": all(r["pass"] for r in rows) and xs.get("pass", True),
           "backend": sb.backend, "harbor": with_harbor}
    write_json(cfg.evidence / "verify.json", out)
    log(f"verify: {'PASS' if out['pass'] else 'FAIL'}")
    return out


def replay(cfg: Config) -> dict:
    """Rebuild every package from the ledger (no model calls) and compare hashes."""
    from .config import load_config
    from .pipeline import Factory
    os.environ["TF_MODE"] = "replay"
    shipped = {p.parent.name: read_json(p, {}).get("package_hash")
               for p in cfg.tasks.glob("*/certificate.json")}
    replay_root = cfg.root / "dist" / "replay"
    if replay_root.exists():
        shutil.rmtree(replay_root)
    raw = dict(cfg.raw)
    raw["project"] = dict(raw["project"], tasks_dir="dist/replay/tasks", evidence_dir="dist/replay/evidence",
                          rejected_dir="dist/replay/rejected")
    rcfg = Config(raw=raw, root=cfg.root)
    for name in ("baseline.json", "analysis.json"):
        src = cfg.evidence / name
        if src.exists():
            (rcfg.evidence).mkdir(parents=True, exist_ok=True)
            shutil.copy(src, rcfg.evidence / name)
    Factory(rcfg).run()
    rebuilt = {p.parent.name: tree_hash(p.parent, exclude=["certificate.json"])
               for p in rcfg.tasks.glob("*/task.toml")}
    rows = [{"task": s, "shipped": h, "rebuilt": rebuilt.get(s), "identical": rebuilt.get(s) == h}
            for s, h in sorted(shipped.items())]
    out = {"identical": all(r["identical"] for r in rows) and bool(rows), "tasks": rows}
    write_json(cfg.evidence / "replay.json", out)
    log(f"replay: {'identical' if out['identical'] else 'DIFFERENT'}")
    return out
