"""Runtime path resolution for both source checkouts and PyInstaller-frozen sidecar builds."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def bundle_root() -> Path:
    """Return the root directory containing bundled assets (frontend/dist, config/)."""
    if is_frozen():
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[2]


def default_config_path() -> Path:
    return bundle_root() / "config" / "fleet.yaml"


def example_config_path() -> Path:
    return bundle_root() / "config" / "fleet.example.yaml"


def default_static_dir() -> Path:
    override = os.environ.get("CUA_FLEET_STATIC_DIR")
    if override:
        return Path(override).expanduser()
    return bundle_root() / "frontend" / "dist"
