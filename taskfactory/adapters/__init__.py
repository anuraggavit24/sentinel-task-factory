"""Repository adapters: everything repo-specific lives here."""

from __future__ import annotations

from ..config import Config
from .base import Adapter


def get_adapter(cfg: Config) -> Adapter:
    name = cfg.repo.get("adapter", "click")
    if name == "click":
        from .click_adapter import ClickAdapter
        return ClickAdapter(cfg)
    if name == "jsoncpp":
        from .jsoncpp_adapter import JsoncppAdapter
        return JsoncppAdapter(cfg)
    raise ValueError(f"unknown adapter {name!r}")
