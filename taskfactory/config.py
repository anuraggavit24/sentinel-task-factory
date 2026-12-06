"""Load factory.toml into a typed, read-only view."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .util import ROOT, load_dotenv


@dataclass(frozen=True)
class Config:
    raw: dict[str, Any]
    root: Path

    # ---- convenience accessors -------------------------------------------------
    def get(self, section: str, key: str, default: Any = None) -> Any:
        return self.raw.get(section, {}).get(key, default)

    def path(self, key: str) -> Path:
        p = self.root / self.get("project", key)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def work(self) -> Path:
        return self.path("work_dir")

    @property
    def tasks(self) -> Path:
        return self.path("tasks_dir")

    @property
    def evidence(self) -> Path:
        return self.path("evidence_dir")

    @property
    def ledger(self) -> Path:
        return self.path("ledger_dir")

    @property
    def rejected(self) -> Path:
        return self.path("rejected_dir")

    @property
    def repo(self) -> dict[str, Any]:
        return self.raw["repo"]

    @property
    def sandbox(self) -> dict[str, Any]:
        return self.raw["sandbox"]

    @property
    def gates(self) -> dict[str, Any]:
        return self.raw["gates"]

    @property
    def generation(self) -> dict[str, Any]:
        return self.raw["generation"]

    @property
    def difficulty(self) -> dict[str, Any]:
        return self.raw["difficulty"]

    @property
    def models(self) -> dict[str, Any]:
        return self.raw["models"]

    @property
    def backend(self) -> str:
        return os.environ.get("TF_BACKEND", self.sandbox.get("backend", "docker"))

    # Clone locations -----------------------------------------------------------
    @property
    def upstream_clone(self) -> Path:
        """Full clone with history (novelty checks against upstream HEAD)."""
        return self.work / "upstream"

    @property
    def base_src(self) -> Path:
        """Clean snapshot of the repo at base_commit, no .git, history stripped."""
        return self.work / "base_src"


def load_config(path: Path | None = None) -> Config:
    root = ROOT
    cfg_path = path or Path(os.environ.get("TF_CONFIG", root / "factory.toml"))
    load_dotenv(root / ".env")
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    return Config(raw=raw, root=root)
