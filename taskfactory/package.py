"""Harbor 0.25 (task.toml schema 1.4) package writer.

tasks/<slug>/
  instruction.md            the only file the solver sees
  task.toml                 metadata: repo, 40-char base_commit, licence, category, difficulty, provenance
  environment/Dockerfile    repo at base_commit, history stripped, deps pinned at build time
  solution/solve.sh         oracle: git apply solution.patch
  solution/solution.patch   reference implementation
  tests/test.sh             verifier entry point (restore tests, run, grade)
  tests/grade.py            reward rule
  tests/tf_recorder.py      per-test outcome recorder (pytest plugin)
  tests/pytest.ini          the repo's own pytest options, frozen
  tests/pristine_tests.tar.gz  original test suite, restored before grading
  tests/feature/*.py        hidden feature tests + canary
  tests/fail_to_pass.json   feature tests: fail at base, pass with the reference
  tests/pass_to_pass.json   every existing test passing at base (regressions)
  tests/canary.json         tamper canary id(s)
  certificate.json          every gate number for this task + file hashes
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from .adapters import Adapter
from .config import Config
from .repo import ensure_base_snapshot
from .util import ASSETS, rmtree, sha256_file, tree_hash, write_json


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    s = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{s}"'


def pristine_tar(cfg: Config, adapter: Adapter) -> Path:
    path = cfg.work / "pristine_tests.tar.gz"
    if not path.exists():
        adapter.pristine_tests_tar(ensure_base_snapshot(cfg), path)
    return path


def write_tests_dir(cfg: Config, adapter: Adapter, d: Path, feature_files: dict[str, str],
                    f2p: list[str], p2p: list[str], canary: list[str]) -> None:
    d.mkdir(parents=True, exist_ok=True)
    for name in ("grade.py", "tf_recorder.py"):
        shutil.copy(ASSETS / name, d / name)
    (d / "test.sh").write_text((ASSETS / "test.sh").read_text().replace("\r\n", "\n").replace("@@TESTDIR@@", adapter.test_dir),
                               encoding="utf-8")
    (d / "test.sh").chmod(0o755)
    (d / "pytest.ini").write_text(adapter.pytest_ini(ensure_base_snapshot(cfg)), encoding="utf-8")
    shutil.copy(pristine_tar(cfg, adapter), d / "pristine_tests.tar.gz")
    feat = d / "feature"
    feat.mkdir(exist_ok=True)
    for name, content in feature_files.items():
        (feat / name).write_text(content, encoding="utf-8")
    write_json(d / "fail_to_pass.json", sorted(f2p))
    write_json(d / "pass_to_pass.json", sorted(p2p))
    write_json(d / "canary.json", sorted(canary))


def write_package(cfg: Config, adapter: Adapter, cand: dict, dest: Path) -> Path:
    """cand: the candidate record produced by the pipeline (see pipeline.Candidate.to_record)."""
    rmtree(dest)
    dest.mkdir(parents=True)
    rp = cfg.repo
    (dest / "instruction.md").write_text(cand["instruction"], encoding="utf-8")

    env = dest / "environment"
    env.mkdir()
    (env / "Dockerfile").write_text(adapter.dockerfile(), encoding="utf-8")

    sol = dest / "solution"
    sol.mkdir()
    (sol / "solution.patch").write_text(cand["reference_patch"], encoding="utf-8")
    (sol / "solve.sh").write_text((ASSETS / "solve.sh").read_text().replace("\r\n", "\n"), encoding="utf-8")
    (sol / "solve.sh").chmod(0o755)

    write_tests_dir(cfg, adapter, dest / "tests", cand["feature_files"], cand["f2p"],
                    cand["p2p"], cand["canary"])

    meta = {
        "repository_url": rp["url"],
        "repository_tag": rp["tag"],
        "base_commit": rp["base_commit"],
        "license": rp.get("license", ""),
        "category": cand.get("category", ""),
        "change_kind": cand.get("change_kind", ""),
        "subsystem": cand.get("subsystem", ""),
        "clauses": len(cand.get("clauses", [])),
        "fail_to_pass_tests": len(cand["f2p"]),
        "pass_to_pass_tests": len(cand["p2p"]),
        "difficulty": cand.get("difficulty", {}).get("band", "not-measured"),
        "difficulty_source": cand.get("difficulty", {}).get("source", "none"),
        "generator_models": sorted(set(cand.get("models", {}).values())),
        "factory": "sentinel-task-factory",
        "human_edits": cand.get("human_edits", []),
    }
    # Separate verifier: Harbor collects only the agent's source tree and grades it in a fresh
    # container built from the same Dockerfile, so tests, runner and site-packages are untouchable.
    artifacts = [f"/app/{p.rstrip('/')}" for p in adapter.source_paths]
    lines = ['schema_version = "1.4"', f"artifacts = {_toml_value(artifacts)}", "", "[task]",
             f'name = "sentinel/{rp.get("adapter", "click")}-{cand["slug"]}"',
             f"description = {_toml_value(cand['title'])}",
             f"keywords = {_toml_value(['feature-development', rp.get('adapter', 'click'), cand.get('category', '')])}",
             "", "[metadata]"]
    lines += [f"{k} = {_toml_value(v)}" for k, v in meta.items()]
    lines += ["", "[verifier]", "timeout_sec = 900.0", 'environment_mode = "separate"',
              'network_mode = "no-network"',
              "", "[agent]", "timeout_sec = 1800.0",
              "", "[environment]", "build_timeout_sec = 1200.0",
              f"cpus = {cfg.sandbox.get('cpus', 2)}", f"memory_mb = {max(cfg.sandbox.get('memory_mb', 2048), 4096)}", ""]
    (dest / "task.toml").write_text("\n".join(lines), encoding="utf-8")

    cert = {
        "task": cand["slug"],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "base_commit": rp["base_commit"],
        "gates": cand.get("gates", {}),
        "difficulty": cand.get("difficulty", {}),
        "provenance": {"models": cand.get("models", {}), "human_edits": cand.get("human_edits", []),
                       "ledger_keys": cand.get("ledger_keys", [])},
        "package_hash": tree_hash(dest, exclude=["certificate.json"]),
        "file_hashes": {p.relative_to(dest).as_posix(): sha256_file(p)
                        for p in sorted(dest.rglob("*")) if p.is_file() and p.name != "certificate.json"},
    }
    write_json(dest / "certificate.json", cert)
    return dest
