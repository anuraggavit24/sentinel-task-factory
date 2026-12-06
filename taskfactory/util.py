"""Small shared helpers: logging, JSON I/O, hashing, subprocess, paths."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
ASSETS = Path(__file__).resolve().parent / "assets"

_LOG_FILE: Path | None = None


def set_log_file(path: Path) -> None:
    global _LOG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    _LOG_FILE = path


def log(msg: str, *, level: str = "info") -> None:
    stamp = time.strftime("%H:%M:%S")
    line = f"[{stamp}] {level.upper():5s} {msg}"
    print(line, file=sys.stderr, flush=True)
    if _LOG_FILE is not None:
        with _LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True, default=str) + "\n")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_hash(root: Path, exclude: Iterable[str] = ()) -> str:
    """Deterministic hash of every file under root (path + content)."""
    excl = set(exclude)
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel in excl or any(rel.startswith(e.rstrip("/") + "/") for e in excl):
            continue
        h.update(rel.encode())
        h.update(b"\0")
        h.update(sha256_file(p).encode())
        h.update(b"\n")
    return h.hexdigest()


@dataclass
class CmdResult:
    code: int
    stdout: str
    stderr: str
    seconds: float

    @property
    def ok(self) -> bool:
        return self.code == 0


def run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None,
        timeout: float | None = None, input_text: str | None = None,
        check: bool = False) -> CmdResult:
    """Run a command, capture output, never raise on non-zero unless check."""
    start = time.time()
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd) if cwd else None, env=full_env, input=input_text,
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        res = CmdResult(proc.returncode, proc.stdout, proc.stderr, time.time() - start)
    except subprocess.TimeoutExpired as exc:
        res = CmdResult(124, exc.stdout or "" if isinstance(exc.stdout, str) else "",
                        f"TIMEOUT after {timeout}s", time.time() - start)
    except FileNotFoundError as exc:
        res = CmdResult(127, "", str(exc), time.time() - start)
    if check and not res.ok:
        raise RuntimeError(f"command failed ({res.code}): {' '.join(cmd)}\n{res.stderr[-2000:]}")
    return res


def _force_writable(func, path, exc):
    """Windows: git marks object files read-only; clear the flag and retry the delete."""
    import stat
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


def _rmtree_force(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_writable)
    else:
        shutil.rmtree(path, onerror=_force_writable)


def copytree(src: Path, dst: Path, ignore_git: bool = False) -> None:
    if dst.exists():
        _rmtree_force(dst)
    ignore = shutil.ignore_patterns(".git") if ignore_git else None
    shutil.copytree(src, dst, ignore=ignore, symlinks=True)


def rmtree(path: Path) -> None:
    if path.exists():
        try:
            _rmtree_force(path)
        except OSError:
            shutil.rmtree(path, ignore_errors=True)


def slugify(text: str, max_len: int = 48) -> str:
    out = []
    for ch in text.lower():
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    return "".join(out).strip("-")[:max_len].strip("-") or "task"


def load_dotenv(path: Path) -> None:
    """Minimal .env loader (no dependency). Existing env vars win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key and val and key not in os.environ:
            os.environ[key] = val


def jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def words(text: str) -> list[str]:
    import re
    stop = {"the", "a", "an", "and", "or", "of", "to", "in", "is", "be", "for", "with",
            "that", "it", "as", "on", "by", "must", "should", "when", "if", "are", "this",
            "not", "from", "at", "its", "can", "will", "which", "each", "any", "into"}
    return [w for w in re.findall(r"[a-z_][a-z0-9_]+", text.lower()) if w not in stop]
