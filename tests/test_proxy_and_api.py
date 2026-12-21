"""Tests for Secure-Context Live Viewer proxy CSP rewrite, Tier 2 proxy blocking, and REST API."""

from __future__ import annotations

from pathlib import Path

from cua_fleet.app import create_app, parse_windows_list
from cua_fleet.config import FleetConfig, MachineConfig
from cua_fleet.proxy import (
    decode_viewer_ticket_grpc_web,
    encode_create_viewer_ticket_grpc_web,
    rewrite_csp_for_embed,
)
from fastapi.testclient import TestClient


def test_viewer_ticket_grpc_web_codec() -> None:
    req_rw = encode_create_viewer_ticket_grpc_web(view_only=False, clipboard=True)
    assert req_rw == b"\x00\x00\x00\x00\x04\x10\x03\x18\x01"
    req_ro = encode_create_viewer_ticket_grpc_web(view_only=True, clipboard=True)
    assert req_ro == b"\x00\x00\x00\x00\x02\x10\x01"

    # Build a sample CreateViewerTicketResponse frame: field 1 = "tk_abc", field 3 = "/viewer/#ticket=tk_abc"
    t_bytes = b"tk_abc"
    p_bytes = b"/viewer/#ticket=tk_abc"
    msg = b"\x0a" + bytes([len(t_bytes)]) + t_bytes + b"\x1a" + bytes([len(p_bytes)]) + p_bytes
    frame = b"\x00" + len(msg).to_bytes(4, "big") + msg
    ticket, path = decode_viewer_ticket_grpc_web(frame)
    assert ticket == "tk_abc"
    assert path == "/viewer/#ticket=tk_abc"


def test_parse_windows_list_text_and_sorting() -> None:
    sample = (
        'Found 3 window(s).\n'
        '- Stats (pid 66544) "GPU" [window_id: 18848] [off-screen]\n'
        '- Google Chrome (pid 91759) "cua-fleet" [window_id: 68719]\n'
        '- Terminal (pid 1391) (no title) [window_id: 173] [off-screen]\n'
    )
    parsed = parse_windows_list(sample)
    assert len(parsed) == 3
    assert parsed[0]["app"] == "Google Chrome"
    assert parsed[0]["pid"] == 91759
    assert parsed[0]["window_id"] == "68719"
    assert parsed[0]["off_screen"] is False


def test_csp_rewrite_allows_same_origin_iframe() -> None:
    raw = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    rewritten = rewrite_csp_for_embed(raw)
    assert "frame-ancestors 'self'" in rewritten
    assert "frame-ancestors 'none'" not in rewritten


def test_proxy_rejects_tier2_sensitive_machines(tmp_path: Path) -> None:
    cfg = FleetConfig(
        server={"audit_log_path": str(tmp_path / "audit.jsonl")},  # type: ignore[arg-type]
        machines=[
            MachineConfig(
                id="sens-mac",
                name="Sensitive Mac",
                os="macos",
                tier=2,
                transport="local_driver",
            ),
        ],
    )
    app = create_app(cfg, probe_on_startup=False)
    with TestClient(app) as client:
        resp = client.get("/proxy/sens-mac/viewer/")
        assert resp.status_code == 403

        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["ok"] is True

        machines = client.get("/api/v1/machines")
        assert machines.status_code == 200
        assert machines.json()[0]["id"] == "sens-mac"
        assert machines.json()[0]["tier"] == 2

        # Settings API updates LLM and enforces Tier 2 policy invariants
        upd_llm = client.put(
            "/api/v1/settings/llm",
            json={"base_url": "http://127.0.0.1:8000/v1", "model": "glm-5.3", "max_steps": 25},
        )
        assert upd_llm.status_code == 200
        assert upd_llm.json()["llm"]["max_steps"] == 25

        upd_pol = client.put(
            "/api/v1/settings/machines/sens-mac/policy",
            json={"allow_shell": True, "allow_foreground": True},
        )
        assert upd_pol.status_code == 200
        # Tier 2 MUST keep allow_shell False even if caller passes True
        assert upd_pol.json()["policy"]["allow_shell"] is False
        assert upd_pol.json()["policy"]["allow_foreground"] is True

        # Clear endpoints succeed
        assert client.delete("/api/v1/tasks").status_code == 200
        assert client.delete("/api/v1/audit").status_code == 200
