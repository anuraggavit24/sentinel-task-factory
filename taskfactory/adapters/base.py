"""Adapter interface. A new repository = a new subclass + a config block."""

from __future__ import annotations

import gzip
import tarfile
from pathlib import Path

from ..config import Config


class Adapter:
    name = "base"
    language = "python"
    test_dir = "tests"
    source_paths: list[str] = ["src/"]
    feature_prefix = "test_tf_"

    def __init__(self, cfg: Config):
        self.cfg = cfg

    # Environment ---------------------------------------------------------------
    def dockerfile(self) -> str:
        raise NotImplementedError

    def pytest_ini(self, base_src: Path) -> str:
        raise NotImplementedError

    def pristine_tests_tar(self, base_src: Path, dest: Path) -> None:
        """Tarball of the original test directory, restored before every grading run."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz, \
                tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
            def _norm(info: tarfile.TarInfo) -> tarfile.TarInfo:
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                info.mtime = 0
                return info
            for p in sorted((base_src / self.test_dir).rglob("*")):
                if "__pycache__" in p.parts:
                    continue
                tar.add(p, arcname=p.relative_to(base_src).as_posix(), recursive=False, filter=_norm)

    # Knowledge used by generation ---------------------------------------------
    def constraints(self, base_src: Path) -> list[str]:
        """Unwritten repository rules enforced by existing tests (stated in instructions)."""
        return []

    def taxonomy(self) -> list[dict]:
        """Variation design space: cells of (subsystem, change kind, depth)."""
        return []

    def module_for_symbol(self, symbol: str) -> str | None:
        return None
