"""Git operations: clone, clean base snapshot, candidate worktrees, patches."""

from __future__ import annotations

import shutil
from pathlib import Path

from .config import Config
from .util import copytree, log, rmtree, run, sha256_text, tree_hash

GIT_ENV = {"GIT_AUTHOR_NAME": "taskfactory", "GIT_AUTHOR_EMAIL": "tf@local",
           "GIT_COMMITTER_NAME": "taskfactory", "GIT_COMMITTER_EMAIL": "tf@local",
           "GIT_CONFIG_NOSYSTEM": "1"}


NO_EOL = ["-c", "core.autocrlf=false", "-c", "core.eol=lf"]


def git(args: list[str], cwd: Path, check: bool = True, input_text: str | None = None):
    return run(["git", *NO_EOL, *args], cwd=cwd, env=GIT_ENV, check=check, input_text=input_text)


def ensure_upstream(cfg: Config) -> Path:
    """Full clone with history (needed for upstream novelty checks)."""
    dest = cfg.upstream_clone
    url = cfg.repo["url"]
    if not (dest / ".git").exists():
        log(f"cloning {url} (full history)")
        dest.parent.mkdir(parents=True, exist_ok=True)
        run(["git", *NO_EOL, "clone", "--quiet", url, str(dest)], check=True, timeout=900)
    else:
        git(["fetch", "--quiet", "--tags", "origin"], dest, check=False)
    commit = cfg.repo["base_commit"]
    resolved = git(["rev-parse", f"{cfg.repo['tag']}^{{commit}}"], dest).stdout.strip()
    if resolved != commit:
        raise RuntimeError(f"tag {cfg.repo['tag']} resolves to {resolved}, config says {commit}")
    return dest


def ensure_base_snapshot(cfg: Config) -> Path:
    """Repo at base_commit, history stripped (no future commits leak to agents)."""
    dest = cfg.base_src
    marker = dest / ".tf_base_commit"
    commit = cfg.repo["base_commit"]
    if marker.exists() and marker.read_text().strip() == commit:
        return dest
    up = ensure_upstream(cfg)
    rmtree(dest)
    dest.mkdir(parents=True)
    tar_path = cfg.work / "base.tar"
    run(["git", *NO_EOL, "-C", str(up), "archive", "--format=tar", "-o", str(tar_path), commit], check=True)
    run(["tar", "-xf", str(tar_path), "-C", str(dest)], check=True)
    tar_path.unlink(missing_ok=True)
    marker.write_text(commit + "\n")
    log(f"base snapshot ready at {dest}")
    return dest


def make_worktree(cfg: Config, name: str) -> Path:
    """Fresh copy of the base snapshot with a one-commit git repo ('base')."""
    base = ensure_base_snapshot(cfg)
    wt = cfg.work / "candidates" / name / "repo"
    copytree(base, wt)
    (wt / ".tf_base_commit").unlink(missing_ok=True)
    git(["init", "--quiet", "-b", "base"], wt)
    git(["add", "-A"], wt)
    git(["commit", "--quiet", "-m", "base"], wt)
    return wt


def reset_worktree(wt: Path) -> None:
    git(["reset", "--quiet", "--hard", "base"], wt)
    git(["clean", "-qfdx"], wt)


def apply_patch(wt: Path, patch: str, check: bool = True) -> bool:
    """Apply a unified diff. The patch goes through a binary temp file, never stdin:
    on Windows, text-mode stdin turns LF into CRLF and corrupts every hunk."""
    import tempfile
    if not patch.strip():
        return True
    data = patch.replace("\r\n", "\n")
    if not data.endswith("\n"):
        data += "\n"
    fd, tmp = tempfile.mkstemp(suffix=".patch")
    try:
        with open(fd, "wb") as fh:
            fh.write(data.encode("utf-8"))
        res = git(["apply", "--whitespace=nowarn", tmp], wt, check=False)
        if not res.ok:
            res = git(["apply", "--3way", "--whitespace=nowarn", tmp], wt, check=False)
        if not res.ok:
            res = git(["apply", "--ignore-whitespace", "--whitespace=nowarn", tmp], wt, check=False)
    finally:
        Path(tmp).unlink(missing_ok=True)
    if not res.ok and check:
        raise RuntimeError(f"patch did not apply: {res.stderr[-1500:]}")
    return res.ok


def diff(wt: Path, paths: list[str] | None = None) -> str:
    git(["add", "-A"], wt)
    args = ["diff", "--cached", "--binary", "base"]
    if paths:
        args += ["--", *paths]
    out = git(args, wt).stdout
    git(["reset", "--quiet"], wt)
    return out


def changed_files(patch: str) -> list[str]:
    files = []
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            files.append(line[6:].strip())
    return files


def added_lines(patch: str) -> dict[str, list[int]]:
    """Map file -> line numbers (in the new file) added by the patch."""
    out: dict[str, list[int]] = {}
    cur = None
    new_line = 0
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            cur = line[6:].strip()
            out.setdefault(cur, [])
        elif line.startswith("@@"):
            # @@ -a,b +c,d @@
            part = line.split("+", 1)[1].split(" ", 1)[0]
            new_line = int(part.split(",")[0])
        elif cur is not None:
            if line.startswith("+") and not line.startswith("+++"):
                out[cur].append(new_line)
                new_line += 1
            elif line.startswith("-") and not line.startswith("---"):
                pass
            else:
                new_line += 1
    return out


def tree_fingerprint(wt: Path) -> str:
    return tree_hash(wt, exclude=[".git"])


def patch_hash(patch: str) -> str:
    return sha256_text(patch)[:16]
