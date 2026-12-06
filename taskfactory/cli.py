"""Command line: python -m taskfactory <command>"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .config import load_config
from .util import log


def cmd_setup(cfg, a) -> None:
    from .adapters import get_adapter
    from .analyze import analyze
    from .baseline import compute_baseline
    from .issues import fetch
    from .repo import ensure_base_snapshot, ensure_upstream
    from .sandbox import Sandbox
    adapter = get_adapter(cfg)
    sb = Sandbox(cfg, adapter)
    ensure_upstream(cfg)
    ensure_base_snapshot(cfg)
    if a.pin_digest and sb.backend == "docker":
        digest = sb.pin_digest()
        print(f"python image digest: {digest}\n-> put it in factory.toml [sandbox] python_image_digest")
    sb.prepare(force=a.rebuild)
    compute_baseline(cfg, adapter, sb, runs=a.runs)
    analyze(cfg, adapter)
    fetch(cfg, refresh=a.refresh_issues)
    log("setup complete")


def cmd_models(cfg, a) -> None:
    from .llm import LLM
    llm = LLM(cfg)
    seen = set()
    for role, spec in cfg.models.items():
        specs = spec if isinstance(spec, list) else [spec]
        for s in specs:
            if s in seen:
                continue
            seen.add(s)
            if a.check:
                ok, msg = llm.ping(s)
                print(f"{'OK  ' if ok else 'FAIL'} {s:45s} {msg}")
            else:
                print(f"{role:14s} {s}")


def cmd_run(cfg, a) -> None:
    from .pipeline import Factory
    print(json.dumps(Factory(cfg).run(a.target), indent=2))


def cmd_build_one(cfg, a) -> None:
    from . import propose
    from .pipeline import Factory, Rejected
    fac = Factory(cfg)
    cell = next(c for c in fac.adapter.taxonomy() if c["id"] == a.cell)
    prop = propose.propose(fac.llm, fac.analysis, cell, [], fac.feature_requests,
                           cfg.repo["url"], cfg.repo["tag"], cfg.generation, variant=a.variant)
    try:
        cand = fac.build(prop, [])
        print(json.dumps({k: cand[k] for k in ("slug", "title", "gates", "difficulty") if k in cand},
                         indent=2, default=str)[:6000])
    except Rejected as exc:
        print(f"rejected at {exc.gate}: {json.dumps(exc.detail, default=str)[:3000]}")


def cmd_experiment(cfg, a) -> None:
    from .experiment import run_experiment
    print(json.dumps(run_experiment(cfg, a.n), indent=2, default=str)[:8000])


def cmd_golden(cfg, a) -> None:
    from .selftest import run_golden
    r = run_golden(cfg, a.name)
    print(json.dumps({k: {"pass": v.get("pass")} for k, v in r["gates"].items()}, indent=2))
    sys.exit(0 if r["pass"] else 1)


def cmd_selftest(cfg, a) -> None:
    from .selftest import run_selftest
    r = run_selftest(cfg, a.name)
    for c in r["cases"]:
        print(f"{'caught' if c['caught'] else 'MISSED':7s} {c['expected_gate']:16s} {c['corruption']}")
    print("canary demo:", r["canary_demo"])
    sys.exit(0 if r["caught"] == r["total"] else 1)


def cmd_harbor(cfg, a) -> None:
    from . import harbor_check
    if not harbor_check.available():
        sys.exit("harbor CLI not found: pip install 'harbor==0.25.*'")
    dirs = [cfg.tasks / t for t in a.tasks] if a.tasks else sorted(p.parent for p in cfg.tasks.glob("*/task.toml"))
    results = [harbor_check.check_task(cfg, d, runs=a.runs) for d in dirs]
    if a.clean:
        harbor_check.clean_images()
    print(json.dumps([{k: r[k] for k in ("task", "nop", "oracle", "pass")} for r in results], indent=2))
    sys.exit(0 if all(r["pass"] for r in results) else 1)


def cmd_verify(cfg, a) -> None:
    from .verify import verify
    r = verify(cfg, with_harbor=a.harbor)
    print(json.dumps(r, indent=2, default=str))
    sys.exit(0 if r["pass"] else 1)


def cmd_replay(cfg, a) -> None:
    from .verify import replay
    r = replay(cfg)
    print(json.dumps(r, indent=2))
    sys.exit(0 if r["identical"] else 1)


def cmd_review(cfg, a) -> None:
    from .review import render
    for pkg in sorted((cfg.root / "review").glob("*/task.toml")) or sorted(cfg.tasks.glob("*/task.toml")):
        print(render(cfg, pkg.parent.name, pkg.parent))


def cmd_approve(cfg, a) -> None:
    from .review import decide
    decide(cfg, a.slug, True, reviewer=a.reviewer)


def cmd_reject(cfg, a) -> None:
    from .review import decide
    decide(cfg, a.slug, False, reason=a.reason, reviewer=a.reviewer)


def cmd_ship(cfg, a) -> None:
    from .review import ship
    print(ship(cfg))


def cmd_report(cfg, a) -> None:
    from .report import sync_readme, write_report
    if a.check:
        ok = sync_readme(cfg, check=True)
        print("README results block is up to date" if ok else "README results block is STALE: run `python -m taskfactory report`")
        sys.exit(0 if ok else 1)
    write_report(cfg)
    sync_readme(cfg)
    print("wrote REPORT.md, report/dashboard.html, README results block")


def cmd_package_golden(cfg, a) -> None:
    """Write the golden task as a Harbor package under work/ (to test harbor lint/run locally)."""
    from .package import write_package
    from .selftest import GoldenRunner
    gr = GoldenRunner(cfg)
    cand = gr.load(a.name)
    gr.materialise(cand, f"pkg-{a.name}")
    dest = cfg.work / "golden_packages" / cand["slug"]
    write_package(cfg, gr.adapter, cand, dest)
    print(dest)


def cmd_dryrun(cfg, a) -> None:
    from .dryrun import run_dry
    print(json.dumps(run_dry(cfg), indent=2, default=str))


def cmd_status(cfg, a) -> None:
    from .util import read_json
    print(json.dumps({
        "backend": cfg.backend, "mode": os.environ.get("TF_MODE", "live"),
        "baseline": bool(read_json(cfg.evidence / "baseline.json")),
        "analysis": bool(read_json(cfg.evidence / "analysis.json")),
        "shipped": sorted(p.parent.name for p in cfg.tasks.glob("*/task.toml")),
        "rejected": sorted(p.parent.name for p in cfg.rejected.glob("*/reason.json")),
        "keys": {k: bool(os.environ.get(k)) for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "GITHUB_TOKEN")},
    }, indent=2))


def cmd_clean(cfg, a) -> None:
    from .util import rmtree
    rmtree(cfg.work / "candidates")
    rmtree(cfg.work / "runs")
    rmtree(cfg.work / "scratch_tests")
    if a.images:
        from . import harbor_check
        harbor_check.clean_images()
    print("cleaned work/ scratch")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="taskfactory", description="Coding task factory (Harbor 0.25)")
    ap.add_argument("--config", default=None)
    ap.add_argument("--backend", choices=["docker", "local"], default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup", help="clone, build image, baseline, analysis, issues")
    p.add_argument("--pin-digest", action="store_true")
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--refresh-issues", action="store_true")
    p.add_argument("--runs", type=int, default=3)
    p.set_defaults(fn=cmd_setup)
    p = sub.add_parser("models", help="list model roles; --check pings each provider")
    p.add_argument("--check", action="store_true")
    p.set_defaults(fn=cmd_models)
    p = sub.add_parser("run", help="generate tasks until the target is reached")
    p.add_argument("--target", type=int, default=None)
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("build-one", help="propose and build one task in a taxonomy cell")
    p.add_argument("--cell", required=True)
    p.add_argument("--variant", type=int, default=0)
    p.set_defaults(fn=cmd_build_one)
    p = sub.add_parser("experiment", help="difficulty-steering experiment (step 4)")
    p.add_argument("--n", type=int, default=3)
    p.set_defaults(fn=cmd_experiment)
    p = sub.add_parser("golden", help="run the hand-written golden task through every deterministic gate")
    p.add_argument("--name", default="duration")
    p.set_defaults(fn=cmd_golden)
    p = sub.add_parser("selftest", help="corrupt a good task on purpose; check the gates catch it")
    p.add_argument("--name", default="duration")
    p.set_defaults(fn=cmd_selftest)
    p = sub.add_parser("package-golden", help="write the golden task as a Harbor package (for harbor lint/run)")
    p.add_argument("--name", default="duration")
    p.set_defaults(fn=cmd_package_golden)
    p = sub.add_parser("harbor", help="harbor lint + nop/oracle on shipped tasks")
    p.add_argument("tasks", nargs="*")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--clean", action="store_true")
    p.set_defaults(fn=cmd_harbor)
    p = sub.add_parser("verify", help="re-check every shipped task with no model calls")
    p.add_argument("--harbor", action="store_true")
    p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("replay", help="rebuild packages from the ledger and compare hashes")
    p.set_defaults(fn=cmd_replay)
    p = sub.add_parser("review", help="write HTML review pages")
    p.set_defaults(fn=cmd_review)
    p = sub.add_parser("approve")
    p.add_argument("slug")
    p.add_argument("--reviewer", default=os.environ.get("USER", ""))
    p.set_defaults(fn=cmd_approve)
    p = sub.add_parser("reject")
    p.add_argument("slug")
    p.add_argument("--reason", required=True)
    p.add_argument("--reviewer", default=os.environ.get("USER", ""))
    p.set_defaults(fn=cmd_reject)
    p = sub.add_parser("ship", help="move approved review packages into tasks/")
    p.set_defaults(fn=cmd_ship)
    p = sub.add_parser("report", help="REPORT.md + dashboard + README block")
    p.add_argument("--check", action="store_true")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("dryrun", help="full factory with a scripted model (no keys): tests the orchestration")
    p.set_defaults(fn=cmd_dryrun)
    p = sub.add_parser("status")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("clean")
    p.add_argument("--images", action="store_true")
    p.set_defaults(fn=cmd_clean)
    a = ap.parse_args(argv)
    if a.backend:
        os.environ["TF_BACKEND"] = a.backend
    if a.config:
        os.environ["TF_CONFIG"] = a.config
    cfg = load_config()
    a.fn(cfg, a)


if __name__ == "__main__":
    main()
