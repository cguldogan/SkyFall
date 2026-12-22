"""Tests for frozen/source path resolution and --auto-init CLI behavior."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
from cua_fleet import cli, paths


def test_bundle_root_uses_meipass_when_frozen(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.delenv("CUA_FLEET_STATIC_DIR", raising=False)

    assert paths.is_frozen() is True
    assert paths.bundle_root() == tmp_path
    assert paths.example_config_path() == tmp_path / "config" / "fleet.example.yaml"
    assert paths.default_static_dir() == tmp_path / "frontend" / "dist"


def test_default_static_dir_env_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CUA_FLEET_STATIC_DIR", str(tmp_path))
    assert paths.default_static_dir() == tmp_path


def test_serve_auto_init_creates_missing_config(tmp_path: Path) -> None:
    target_cfg = tmp_path / "nested" / "fleet.yaml"
    assert not target_cfg.exists()

    runner = CliRunner()
    with patch("cua_fleet.cli.uvicorn.run") as mock_run:
        result = runner.invoke(
            cli.main,
            ["serve", "--config", str(target_cfg), "--auto-init", "--port", "9490"],
        )

    assert result.exit_code == 0, result.output
    assert target_cfg.exists()
    assert "Initialized starter config" in result.output
    mock_run.assert_called_once()
    _, kwargs = mock_run.call_args
    assert kwargs["port"] == 9490
