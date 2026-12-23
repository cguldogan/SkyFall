# SkyFall

[![Project Page](https://img.shields.io/badge/docs-GitHub%20Pages-38bdf8?style=flat-square)](https://cguldogan.github.io/SkyFall/)
[![License: MIT](https://img.shields.io/badge/license-MIT-34d399?style=flat-square)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-818cf8?style=flat-square)](pyproject.toml)

**SkyFall** is an open-source, self-hosted control plane for **multi-machine AI computer use**, built on [`trycua/cua`](https://github.com/trycua/cua). Connect **any OpenAI-compatible LLM** (local or cloud) to observe, stream, and automate **macOS, Windows, and Linux** machines across your private network from a single Web UI, REST API, and MCP server.

![SkyFall Desktop & Web UI](docs/skyfall-ui.png)

## Features

- **Live Web UI & Desktop Viewer** — Embedded H.264 desktop streaming for full-control nodes, scoped window-frame capture for restricted nodes, collapsible panels, and real-time task/audit logs.
- **Any OpenAI-Compatible LLM** — Works with local inference servers, API gateways, and hosted providers. Runs accessibility-first for text-only models, with optional screenshot support for vision-language models (VLMs).
- **Human-in-the-Loop Safety** — Approval Drawer for sensitive actions and risky shell commands, optional Auto-approve with high-risk guardrails, interactive mid-task question popups (`ask_user`), and a global **Emergency Stop**.
- **Privacy Mode** — One-click redaction of hostnames, IPs, paths, emails, and tokens across the UI, plus optional stream blur.
- **Session Memory & Context Control** — Per-machine multi-turn conversation history with token tracking, context compaction, and live-editable settings and system prompts.
- **Agent & Tool Interop (MCP + REST)** — Exposes a Streamable-HTTP MCP endpoint (`/mcp`), a stdio MCP bridge, and REST endpoints (`/api/v1/tasks`) so external agents or automation scripts can delegate tasks through the same policy engine.
- **Tiered Host Security** — Mix full-access workstations (Tier 1) and sensitive machines (Tier 2) in one fleet; Tier 2 hosts enforce an allowlist YAML manifest locally with zero remote shell or file access.

## Security Tiers

| Tier | Transport | Capabilities | Typical Use |
| --- | --- | --- | --- |
| **Tier 1 (Full)** | `cua-spacesd` over LAN / VPN | Live H.264 stream, GUI automation, policy-gated shell & file tools | Dev machines, test rigs, VMs, headless/GUI servers |
| **Tier 2 (Sensitive)** | Standalone `cua-driver` (local or SSH) | Allowlisted apps/windows only, no remote shell or file I/O | Personal laptops or restricted workstations |

## Quickstart

### Prerequisites

- Python **3.12+** and [`uv`](https://docs.astral.sh/uv/)
- Node.js **18+** and `npm`
- Any OpenAI-compatible LLM endpoint (local server, gateway, or cloud API)

### Setup & Run

```bash
git clone https://github.com/cguldogan/SkyFall.git
cd SkyFall

# 1. Install Python dependencies
uv sync

# 2. Generate a local config from config/fleet.example.yaml (gitignored)
uv run cua-fleet init-config

# 3. Edit config/fleet.yaml with your LLM endpoint and target machines

# 4. (Optional) Set a bearer token for external MCP/REST callers
export CUA_FLEET_AGENT_TOKEN="$(openssl rand -hex 24)"

# 5. Build the Web UI
(cd frontend && npm install && npm run build)

# 6. Start the server (Web UI, REST API, and MCP endpoint)
uv run cua-fleet serve --config config/fleet.yaml
```

Open **http://127.0.0.1:8490** in your browser.

> **Optional HTTPS over Tailscale:** If you access the Web UI from another device on a private Tailnet, run `./scripts/setup-tailscale-https.sh 8490` to publish over HTTPS (enables WebCodecs H.264 & clipboard in remote browsers).

## Desktop App (Electron + Self-Contained Backend)

SkyFall also includes a thin Electron desktop wrapper in [`desktop/`](desktop/) with:

- **Menu Bar / System Tray** — Live status, pending approval count + desktop notifications, one-click config/log access, **Choose Config File…**, MCP URL copy, **Check for Updates…**, and **Launch at Login**.
- **Global Emergency Stop** — Press `⌘⇧⎋` (macOS) or `Ctrl+Shift+Esc` (Windows/Linux) from anywhere to immediately cancel all active tasks, approvals, and prompts.
- **In-App Configuration & Safe Updates** — Configure LLM providers (Ollama, LM Studio, OpenAI, OpenRouter, vLLM/Custom), test connections, add/edit/remove fleet machines, and import/export `fleet.yaml` directly in **Settings** (automatic `.bak` backups and schema-versioned configs live in OS app-data outside the app bundle so upgrades never overwrite your setup).
- **Self-Contained Packaging & GitHub Releases** — Bundles the Python control plane via PyInstaller + built React UI into `.dmg` (macOS), `.exe` (Windows), or `.AppImage`/`.deb` (Linux). Pushing a `v*` tag triggers [`.github/workflows/release-desktop.yml`](.github/workflows/release-desktop.yml) to build and publish all platforms automatically.

```bash
cd desktop
npm install

# Run in dev mode (spawns local uv backend or attaches if already running)
npm run dev

# Build self-contained desktop installers
npm run dist:mac     # macOS .dmg + .zip
npm run dist:win     # Windows NSIS installer + portable .exe
npm run dist:linux   # Linux AppImage + .deb
```

Packaged builds automatically initialize their editable `fleet.yaml` in the OS app-data folder on first launch (`~/Library/Application Support/SkyFall/fleet.yaml` on macOS, `%APPDATA%\SkyFall\fleet.yaml` on Windows).

## Configuring Target Machines

Copy platform-specific setup commands from the **Setup** tab in the Web UI, or use the helper scripts in [`scripts/`](scripts/):

| Target | Helper Script / Manifest |
| --- | --- |
| Tier 1 macOS | [`scripts/setup-node-tier1-mac.sh`](scripts/setup-node-tier1-mac.sh) |
| Tier 1 Linux | [`scripts/setup-node-tier1-linux.sh`](scripts/setup-node-tier1-linux.sh) |
| Tier 1 Windows | [`scripts/setup-node-tier1-win.ps1`](scripts/setup-node-tier1-win.ps1) |
| Tier 2 Sensitive (macOS / Windows / Linux) | [`scripts/setup-node-tier2-sensitive-mac.sh`](scripts/setup-node-tier2-sensitive-mac.sh) & [`config/manifests/`](config/manifests/) |

## MCP & REST Integration

Connect any MCP-compatible client to `http://127.0.0.1:8490/mcp`, or use the included stdio bridge:

```bash
uv --directory /path/to/SkyFall run cua-fleet mcp \
  --url http://127.0.0.1:8490/mcp --caller agent@host
```

See the **Setup** tab in the Web UI for ready-to-paste MCP client JSON and REST `curl` examples.

## Development

```bash
# Lint & run unit tests
uv run ruff check backend tests
uv run pytest -v

# Frontend dev server / production build
cd frontend
npm run dev
npm run build
```

## License

Licensed under the [MIT License](LICENSE).
