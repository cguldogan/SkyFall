"""Tests for upgrade-safe config migration, atomic backup saves, machine CRUD, and LLM test."""

from __future__ import annotations

from pathlib import Path

from cua_fleet.app import create_app
from cua_fleet.config import (
    CURRENT_SCHEMA_VERSION,
    FleetConfig,
    build_starter_config,
    dump_config_yaml,
    load_config,
    migrate_raw_config,
    save_config_atomic,
)
from fastapi.testclient import TestClient


def test_starter_config_adapts_to_host_os() -> None:
    mac_cfg = build_starter_config("darwin")
    win_cfg = build_starter_config("win32")
    linux_cfg = build_starter_config("linux")

    assert mac_cfg.schema_version == CURRENT_SCHEMA_VERSION
    assert len(mac_cfg.machines) == 1
    assert mac_cfg.machines[0].os == "macos"
    assert win_cfg.machines[0].os == "windows"
    assert linux_cfg.machines[0].os == "linux"
    assert "dgx-spark" not in mac_cfg.llm.base_url


def test_config_ignores_unknown_future_fields_and_migrates_legacy(tmp_path: Path) -> None:
    cfg_file = tmp_path / "fleet.yaml"
    cfg_file.write_text(
        """
server:
  host: "127.0.0.1"
  port: 8490
  future_unknown_flag: true
llm:
  base_url: "http://127.0.0.1:11434/v1"
  model: "qwen2.5:14b"
  some_future_knob: 42
machines: []
unknown_top_level_key: "kept-safe"
""",
        encoding="utf-8",
    )

    loaded = load_config(cfg_file)
    assert loaded.schema_version == CURRENT_SCHEMA_VERSION
    assert loaded.llm.model == "qwen2.5:14b"

    migrated, changed = migrate_raw_config({"llm": {"model": "test"}})
    assert changed is True
    assert migrated["schema_version"] == CURRENT_SCHEMA_VERSION


def test_save_config_atomic_creates_backup_and_strips_export_secrets(tmp_path: Path) -> None:
    cfg_file = tmp_path / "fleet.yaml"
    cfg = build_starter_config("darwin")
    cfg.llm.api_key_inline = "sk-super-secret-value"
    save_config_atomic(cfg, cfg_file, create_backup=True)
    assert cfg_file.exists()
    assert not (tmp_path / "fleet.yaml.bak").exists()

    # Second save creates .bak backup
    cfg.llm.model = "gpt-4o"
    save_config_atomic(cfg, cfg_file, create_backup=True)
    assert (tmp_path / "fleet.yaml.bak").exists()

    # Sanitized export must never include inline secrets
    exported = dump_config_yaml(cfg, include_secrets=False)
    assert "sk-super-secret-value" not in exported
    assert "gpt-4o" in exported


def test_machine_crud_llm_api_key_and_config_import_export(tmp_path: Path) -> None:
    cfg_file = tmp_path / "fleet.yaml"
    cfg = build_starter_config("darwin")
    save_config_atomic(cfg, cfg_file, create_backup=False)
    app = create_app(cfg, config_path=cfg_file, probe_on_startup=False)

    with TestClient(app) as client:
        # Create a new machine via REST
        create_resp = client.post(
            "/api/v1/machines",
            json={
                "id": "Dev Box 01",
                "name": "Dev Box 01",
                "os": "linux",
                "tier": 1,
                "transport": "spacesd",
                "host": "100.64.0.10",
                "port": 3211,
                "probe": False,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        assert created["id"] == "dev-box-01"
        assert created["persisted"] is True

        # Duplicate create fails with 409
        dup_resp = client.post(
            "/api/v1/machines",
            json={
                "id": "dev-box-01",
                "name": "Duplicate",
                "os": "linux",
                "tier": 1,
                "transport": "spacesd",
                "host": "100.64.0.11",
                "probe": False,
            },
        )
        assert dup_resp.status_code == 409

        # Update machine live
        upd_resp = client.put(
            "/api/v1/machines/dev-box-01",
            json={
                "id": "dev-box-01",
                "name": "Updated Linux Box",
                "os": "linux",
                "tier": 1,
                "transport": "spacesd",
                "host": "100.64.0.22",
                "port": 3211,
                "probe": False,
            },
        )
        assert upd_resp.status_code == 200
        assert upd_resp.json()["name"] == "Updated Linux Box"

        # Inline API key is saved but never echoed back raw
        llm_resp = client.put(
            "/api/v1/settings/llm",
            json={
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-4o",
                "api_key_env": "OPENAI_API_KEY",
                "api_key_inline": "sk-test-secret-123",
            },
        )
        assert llm_resp.status_code == 200
        assert "sk-test-secret-123" not in llm_resp.text
        assert llm_resp.json()["llm"]["api_key_source"] == "inline"

        # Export strips inline key
        exp_resp = client.get("/api/v1/settings/config/export")
        assert exp_resp.status_code == 200
        yaml_text = exp_resp.json()["yaml_text"]
        assert "sk-test-secret-123" not in yaml_text
        assert "Updated Linux Box" in yaml_text

        # Delete machine
        del_resp = client.delete("/api/v1/machines/dev-box-01")
        assert del_resp.status_code == 200
        assert len(client.get("/api/v1/machines").json()) == 1

        # Re-import exported YAML restores the machine while preserving inline API key
        imp_resp = client.post(
            "/api/v1/settings/config/import",
            json={"yaml_text": yaml_text},
        )
        assert imp_resp.status_code == 200, imp_resp.text
        assert imp_resp.json()["machines_count"] == 2
        assert cfg.llm.api_key_inline == "sk-test-secret-123"

        # Invalid YAML returns 422 cleanly without breaking live state
        bad_resp = client.post(
            "/api/v1/settings/config/import",
            json={"yaml_text": "machines: 'not-a-list'"},
        )
        assert bad_resp.status_code == 422
        assert isinstance(FleetConfig.model_validate(cfg.model_dump()), FleetConfig)
