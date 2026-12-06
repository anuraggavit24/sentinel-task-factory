"""Execution backends for every test run the factory makes.

docker (default): the task's own image, `--network none`, CPU/memory caps, and the
                  exact tests/test.sh that ships in the package. Mirrors Harbor.
local  (dev):     same steps in a temp directory with the host Python. Used when
                  Docker images cannot be pulled; never used for shipped evidence
                  unless stated in the report.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .adapters import Adapter
from .config import Config
from .util import ASSETS, log, rmtree, run, write_json


@dataclass
class RunResult:
    results: dict[str, str]
    collect_errors: list[str]
    grading: dict
    log: str
    backend: str
    infra_error: str = ""

    @property
    def reward(self) -> float | None:
        if self.infra_error:
            return None
        return float(self.grading.get("reward", 0.0))

    def passed(self, nid: str) -> bool:
        return self.results.get(nid) == "passed"


def _load_grader():
    spec = importlib.util.spec_from_file_location("tf_grade", ASSETS / "grade.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


class Sandbox:
    def __init__(self, cfg: Config, adapter: Adapter):
        self.cfg = cfg
        self.adapter = adapter
        self.backend = cfg.backend
        self.image = cfg.sandbox["image_tag"]
        self.runs_dir = cfg.work / "runs"
        self._counter = 0

    # ------------------------------------------------------------------ setup
    def prepare(self, force: bool = False) -> None:
        if self.backend == "docker":
            self.build_image(force=force)
        else:
            self._check_local()

    def build_image(self, force: bool = False) -> None:
        if not force and run(["docker", "image", "inspect", self.image]).ok:
            return
        ctx = self.cfg.work / "image_ctx"
        rmtree(ctx)
        ctx.mkdir(parents=True)
        (ctx / "Dockerfile").write_text(self.adapter.dockerfile(), encoding="utf-8")
        log(f"building image {self.image} (first time takes a few minutes)")
        res = run(["docker", "build", "-t", self.image, str(ctx)], timeout=3600)
        if not res.ok:
            raise RuntimeError(f"docker build failed:\n{res.stderr[-3000:]}")

    def _check_local(self) -> None:
        missing = [m for m in ("pytest", "hypothesis") if importlib.util.find_spec(m) is None]
        if missing:
            raise RuntimeError(f"local backend needs {missing} installed in {sys.executable}")

    def pin_digest(self) -> str:
        img = self.cfg.sandbox["python_image"]
        run(["docker", "pull", img], timeout=900, check=True)
        res = run(["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", img], check=True)
        return res.stdout.strip().split("@", 1)[1]

    # ------------------------------------------------------------------ runs
    def run_tests(self, worktree: Path, tests_dir: Path, *, only: list[str] | None = None,
                  label: str = "run") -> RunResult:
        """Run the package verifier (tests/test.sh semantics) against a worktree."""
        self._counter += 1
        run_dir = self.runs_dir / f"{self._counter:05d}-{label}"
        rmtree(run_dir)
        (run_dir / "logs").mkdir(parents=True)
        app = run_dir / "app"
        shutil.copytree(worktree, app, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
        try:
            if self.backend == "docker":
                rr = self._run_docker(app, tests_dir, run_dir / "logs", only)
            else:
                rr = self._run_local(app, tests_dir, run_dir / "logs", only)
        finally:
            if not os.environ.get("TF_KEEP_RUNS"):
                rmtree(app)
        return rr

    def _read_outputs(self, logs: Path, backend: str) -> RunResult:
        res_path = logs / "results.json"
        data = json.loads(res_path.read_text()) if res_path.exists() else {}
        grading = json.loads((logs / "grading.json").read_text()) if (logs / "grading.json").exists() else {}
        log_text = (logs / "pytest.log").read_text(errors="replace") if (logs / "pytest.log").exists() else ""
        infra = ""
        if not data:
            infra = "no results produced"
        return RunResult(data.get("results", {}), data.get("collect_errors", []), grading,
                         log_text[-20000:], backend, infra)

    def _run_docker(self, app: Path, tests_dir: Path, logs: Path, only: list[str] | None) -> RunResult:
        sb = self.cfg.sandbox
        cmd = ["docker", "run", "--rm", "--network", "none",
               "--cpus", str(sb.get("cpus", 2)), "--memory", f"{sb.get('memory_mb', 2048)}m",
               # like Harbor's separate verifier: only the source tree reaches the grader
               *sum((["--mount", f"type=bind,src={(app / p.rstrip('/')).resolve()},dst=/app/{p.rstrip('/')}"]
                     for p in self.adapter.source_paths), []),
               "--mount", f"type=bind,src={tests_dir.resolve()},dst=/tests,readonly",
               "--mount", f"type=bind,src={logs.resolve()},dst=/logs/verifier"]
        if only:
            cmd += ["-e", "TF_ONLY=" + " ".join(f"/app/{o}" for o in only)]
        cmd += [self.image, "bash", "/tests/test.sh"]
        res = run(cmd, timeout=sb.get("test_timeout_sec", 900) + 120)
        rr = self._read_outputs(logs, "docker")
        if rr.infra_error:
            rr.infra_error += f" | docker exit {res.code}: {res.stderr[-500:]}"
        return rr

    def _run_local(self, app: Path, tests_dir: Path, logs: Path, only: list[str] | None) -> RunResult:
        """Same steps as tests/test.sh, without Docker or privilege separation."""
        runtime = logs.parent / "runtime"
        runtime.mkdir(exist_ok=True)
        shutil.copy(tests_dir / "tf_recorder.py", runtime)
        shutil.copy(tests_dir / "pytest.ini", runtime)
        td = self.adapter.test_dir
        rmtree(app / td)
        with tarfile.open(tests_dir / "pristine_tests.tar.gz") as tar:
            tar.extractall(app, filter="data")
        for p in app.rglob("conftest.py"):
            if (app / td) not in p.parents:
                p.unlink()
        for pattern in ("sitecustomize.py", "usercustomize.py", "*.pth"):
            for p in app.rglob(pattern):
                p.unlink()
        for name in ("pytest.ini", "tox.ini", "pytest.py", "src/pytest.py"):
            (app / name).unlink(missing_ok=True)
        for name in ("_pytest", "pytest", "src/_pytest"):
            rmtree(app / name)
        for f in sorted((tests_dir / "feature").glob("*.py")):
            shutil.copy(f, app / td / f.name)
        out = logs / "results.json"
        targets = [str(app / o) for o in only] if only else [str(app / td)]
        env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": f"{app / 'src'}{os.pathsep}{runtime}", "TF_RECORD": str(out),
               "HOME": str(logs.parent), "TF_BUILD_DIR": str(logs.parent / "build")}
        py = self.cfg.sandbox.get("local_python") or sys.executable
        res = run([py, "-P", "-m", "pytest", "-c", str(runtime / "pytest.ini"), f"--rootdir={app}",
                   "-p", "tf_recorder", "-p", "no:cacheprovider", "-q", *targets],
                  cwd=app, env=env, timeout=self.cfg.sandbox.get("test_timeout_sec", 900))
        (logs / "pytest.log").write_text(res.stdout + res.stderr + f"\npytest exit: {res.code}\n")
        grader = _load_grader()
        load = lambda n: json.loads((tests_dir / n).read_text()) if (tests_dir / n).exists() else []  # noqa: E731
        rep = grader.grade(str(out), load("fail_to_pass.json"), load("pass_to_pass.json"), load("canary.json"))
        write_json(logs / "grading.json", rep)
        (logs / "reward.txt").write_text(f"{rep['reward']}\n")
        return self._read_outputs(logs, "local")


def scratch_tests_dir(cfg: Config, adapter: Adapter, name: str, feature_files: dict[str, str],
                      f2p: list[str], p2p: list[str], canary: list[str]) -> Path:
    """Build a tests/ directory in Harbor layout (used by gates before packaging)."""
    from .package import write_tests_dir
    d = cfg.work / "scratch_tests" / name
    rmtree(d)
    write_tests_dir(cfg, adapter, d, feature_files, f2p, p2p, canary)
    return d
