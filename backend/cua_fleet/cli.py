"""CLI entrypoints for cua-fleet: serve, mcp (stdio bridge), run, machines, init-config."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import click
import httpx
import uvicorn

from cua_fleet.app import create_app
from cua_fleet.config import build_starter_config, load_config, save_config_atomic
from cua_fleet.paths import default_config_path, example_config_path

DEFAULT_CONFIG_PATH = default_config_path()
EXAMPLE_CONFIG_PATH = example_config_path()


@click.group()
def main() -> None:
    """SkyFall (cua-fleet): Multi-machine AI computer-use control plane."""


@main.command("init-config")
@click.option("--output", "-o", type=click.Path(), default=str(DEFAULT_CONFIG_PATH))
@click.option("--force", is_flag=True, help="Overwrite existing config file")
def init_config(output: str, force: bool) -> None:
    """Copy fleet.example.yaml to fleet.yaml."""
    dst = Path(output).expanduser()
    if dst.exists() and not force:
        raise click.ClickException(f"{dst} already exists (pass --force to overwrite)")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(EXAMPLE_CONFIG_PATH, dst)
    click.echo(f"Created {dst}")


@main.command("serve")
@click.option(
    "--config",
    "-c",
    type=click.Path(),
    default=lambda: os.environ.get("CUA_FLEET_CONFIG", str(DEFAULT_CONFIG_PATH)),
    help="Path to fleet.yaml",
)
@click.option("--host", default=None, help="Bind host override")
@click.option("--port", type=int, default=None, help="Bind port override")
@click.option(
    "--static-dir",
    type=click.Path(),
    default=None,
    help="Optional path to built Web UI static directory (frontend/dist)",
)
@click.option(
    "--auto-init",
    is_flag=True,
    default=False,
    help="Create the config file from fleet.example.yaml if it does not exist yet",
)
def serve(
    config: str,
    host: str | None,
    port: int | None,
    static_dir: str | None,
    auto_init: bool,
) -> None:
    """Start the cua-fleet Control Plane, Local Web UI, Live Viewer Proxy, and Fleet MCP server."""
    cfg_path = Path(config).expanduser()
    example_path = example_config_path()
    if not cfg_path.exists():
        if auto_init:
            starter = build_starter_config()
            save_config_atomic(starter, cfg_path, create_backup=False)
            click.echo(f"Initialized starter config at {cfg_path}")
        else:
            click.echo(f"Config {cfg_path} not found; falling back to {example_path}", err=True)
            cfg_path = example_path
    cfg = load_config(cfg_path)
    bind_host = host or cfg.server.host
    bind_port = port or cfg.server.port
    resolved_static = Path(static_dir).expanduser() if static_dir else None
    app = create_app(cfg, config_path=cfg_path, static_dir=resolved_static)
    click.echo(f"cua-fleet listening on http://{bind_host}:{bind_port}")
    click.echo(f"  Web UI : http://{bind_host}:{bind_port}/")
    click.echo(f"  MCP    : http://{bind_host}:{bind_port}/mcp")
    click.echo(f"  LLM    : {cfg.llm.model} @ {cfg.llm.base_url} (vision={cfg.llm.vision})")
    uvicorn.run(app, host=bind_host, port=bind_port, log_level="info")


@main.command("mcp")
@click.option(
    "--url",
    default=lambda: os.environ.get("CUA_FLEET_MCP_URL", "http://127.0.0.1:8490/mcp"),
    help="cua-fleet Streamable-HTTP /mcp URL",
)
@click.option(
    "--token",
    default=lambda: os.environ.get("CUA_FLEET_AGENT_TOKEN", ""),
    help="Bearer token for caller authentication",
)
@click.option(
    "--caller",
    default=lambda: os.environ.get("CUA_FLEET_CALLER", ""),
    help="Caller label shown in Web UI & audit log (e.g. claude-code@mac-2)",
)
def mcp_stdio_bridge(url: str, token: str, caller: str) -> None:
    """Stdio-to-HTTP MCP bridge for on-device agents (Claude Code, Codex, Cursor, Antigravity)."""
    session_id: str | None = None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if caller:
        headers["X-Cua-Caller"] = caller

    with httpx.Client(timeout=300.0) as client:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            req_headers = dict(headers)
            if session_id:
                req_headers["Mcp-Session-Id"] = session_id
            try:
                resp = client.post(url, json=payload, headers=req_headers)
                if "mcp-session-id" in resp.headers:
                    session_id = resp.headers["mcp-session-id"]
                if resp.status_code == 202 or not resp.content:
                    continue
                if resp.status_code >= 400:
                    err_obj = {
                        "jsonrpc": "2.0",
                        "id": payload.get("id"),
                        "error": {"code": -32000, "message": f"HTTP {resp.status_code}: {resp.text}"},
                    }
                    sys.stdout.write(json.dumps(err_obj) + "\n")
                else:
                    sys.stdout.write(resp.text.strip() + "\n")
                sys.stdout.flush()
            except Exception as exc:
                if payload.get("id") is not None:
                    err_obj = {
                        "jsonrpc": "2.0",
                        "id": payload.get("id"),
                        "error": {"code": -32000, "message": f"Bridge error: {exc}"},
                    }
                    sys.stdout.write(json.dumps(err_obj) + "\n")
                    sys.stdout.flush()


@main.command("run")
@click.argument("goal")
@click.option("--machine", "-m", default=None, help="Target machine ID")
@click.option("--url", default=lambda: os.environ.get("CUA_FLEET_URL", "http://127.0.0.1:8490"))
@click.option("--token", default=lambda: os.environ.get("CUA_FLEET_AGENT_TOKEN", ""))
@click.option("--vision/--no-vision", default=None)
def run_task(goal: str, machine: str | None, url: str, token: str, vision: bool | None) -> None:
    """Trigger a computer-use task via the running SkyFall control plane."""
    headers = {"X-Cua-Caller": "cli"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {"goal": goal, "target_machine": machine, "vision": vision, "wait": True}
    with httpx.Client(timeout=600.0) as client:
        resp = client.post(f"{url.rstrip('/')}/api/v1/tasks", json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    click.echo(f"Task {data['id']} -> {data['status']}")
    if data.get("final_answer"):
        click.echo(data["final_answer"])
    if data.get("error"):
        click.echo(f"Error: {data['error']}", err=True)
        sys.exit(1)


@main.command("machines")
@click.option("--url", default=lambda: os.environ.get("CUA_FLEET_URL", "http://127.0.0.1:8490"))
@click.option("--probe", is_flag=True, help="Probe live health before listing")
def list_machines_cmd(url: str, probe: bool) -> None:
    """Show machines registered in cua-fleet."""
    base = url.rstrip("/")
    with httpx.Client(timeout=20.0) as client:
        if probe:
            client.post(f"{base}/api/v1/machines/probe").raise_for_status()
        resp = client.get(f"{base}/api/v1/machines")
        resp.raise_for_status()
        machines = resp.json()
    for m in machines:
        h = m.get("health") or {}
        status = f"ONLINE ({h.get('latency_ms')}ms)" if h.get("online") else f"OFFLINE ({h.get('error')})"
        click.echo(f"{m['id']:16s} tier={m['tier']} os={m['os']:7s} transport={m['transport']:12s} {status}")


if __name__ == "__main__":
    main()
