# SkyFall

**Multi-machine AI computer-use control plane** built on [`trycua/cua`](https://github.com/trycua/cua). Connect **any OpenAI-compatible LLM** (local or cloud — vLLM, llama.cpp, Ollama, MLX, LiteLLM, LM Studio, OpenAI, etc.) to safely observe and drive **macOS, Windows, and Linux** machines over **Tailscale or LAN** from a single local Web UI and MCP server.

🌐 **Project Page:** https://cguldogan.github.io/SkyFall/

![SkyFall Web UI](docs/skyfall-ui.png)

## Key Features

- **Live Web UI & Desktop Streaming** — Embedded H.264 WebCodecs viewer for Tier 1 (`cua-spacesd`) machines, scoped window-frame capture for Tier 2 sensitive machines, collapsible Fleet/Console panes, and live WebSocket task streaming.
- **Any OpenAI-Compatible Model** — Accessibility-tree-first execution works great with fast text-only models and optionally enables screenshots for vision-language models (VLMs). Configure base URL, model ID, context window, and system prompt live in Settings.
- **Human-in-the-Loop Controls** — Approval Drawer for risky commands and sensitive targets, optional Auto-approve (always guarding high-risk operations), interactive agent question popups (`ask_user`) for mid-task clarifications, and a global **Emergency Stop**.
- **Privacy Mode** — One-click UI redaction that masks hostnames, IP addresses, emails, local paths, and tokens across the interface, plus optional stream blur for screen-sharing or demos.
- **Session Memory & Context Management** — Multi-turn per-machine conversation memory with live token usage tracking and one-click/automatic context compaction.
- **On-Device Agent Triggering (MCP + REST)** — Exposes a Streamable-HTTP MCP server (`/mcp`), a stdio MCP bridge (`cua-fleet mcp`), and a REST API (`/api/v1/tasks`) so external coding agents or scripts can delegate tasks or invoke policy-gated fleet tools.
- **Tiered Machine Security** — Sensitive machines (Tier 2) never expose remote shell or file I/O; they run standalone `cua-driver` in host-enforced `bounded` mode with a YAML capability manifest.

## Architecture Overview

| Security Tier | Transport | Capabilities | Best For |
| --- | --- | --- | --- |
| **Tier 1 (Full)** | `cua-spacesd` over Tailscale / LAN | Live H.264 stream, accessibility/GUI actions, native shell & file access (policy-gated) | Dedicated dev workstations, lab machines, VMs |
| **Tier 2 (Sensitive)** | Standalone `cua-driver` (local or SSH) | Allowlisted apps/windows only, zero remote shell/files, host-enforced YAML manifest | Primary laptops or machines with sensitive data |

## Quickstart

### Prerequisites

- Python **3.12+** and [`uv`](https://docs.astral.sh/uv/)
- Node.js **18+** and `npm` (for building the Web UI)
- An OpenAI-compatible LLM endpoint (local server, LiteLLM proxy, or hosted API)
- Optional: [Tailscale](https://tailscale.com/) for private cross-machine networking

### Install & Run

```bash
git clone https://github.com/cguldogan/SkyFall.git
cd SkyFall

# 1. Install backend dependencies
uv sync

# 2. Create your local config from the starter template
uv run cua-fleet init-config

# 3. Edit config/fleet.yaml with your LLM endpoint and target machines
#    (config/fleet.yaml is gitignored so local hostnames/IPs stay private)

# 4. (Optional) Set a bearer token for external MCP/REST agents
export CUA_FLEET_AGENT_TOKEN="$(openssl rand -hex 24)"

# 5. Build the Web UI
(cd frontend && npm install && npm run build)

# 6. Start the control plane, Web UI, and MCP server
uv run cua-fleet serve --config config/fleet.yaml
```

Open **http://127.0.0.1:8490** in your browser.

To expose the Web UI (with full HTTPS WebCodecs & clipboard support) and `/mcp` privately on your Tailnet:

```bash
./scripts/setup-tailscale-https.sh 8490
```

## Adding Target Machines

You can copy tailored setup commands directly from the **Setup** tab in the Web UI, or use the included rollout scripts:

| Platform / Tier | Script | What It Configures |
| --- | --- | --- |
| Tier 1 macOS | `scripts/setup-node-tier1-mac.sh` | `cua-spacesd` bound to Tailscale (`--tailnet --share desktop`) + `CuaDriver.app` |
| Tier 1 Linux | `scripts/setup-node-tier1-linux.sh` | `cua-spacesd` user systemd service + linger bound to Tailscale |
| Tier 1 Windows | `scripts/setup-node-tier1-win.ps1` | `cua-spacesd` interactive logon task + Tailscale-only firewall rules |
| Tier 2 Sensitive macOS | `scripts/setup-node-tier2-sensitive-mac.sh` | Standalone `cua-driver` in `bounded` mode with [sensitive-macos.yaml](config/manifests/sensitive-macos.yaml) |

Starter Tier 2 capability manifests for macOS, Windows, and Linux are in [`config/manifests/`](config/manifests/).

## Connecting External Agents (MCP & REST)

SkyFall exposes both Streamable-HTTP MCP at `/mcp` and a stdio MCP bridge (`cua-fleet mcp`) for MCP-compatible clients:

```bash
# Example: register the stdio MCP bridge with any MCP client
uv --directory /path/to/SkyFall run cua-fleet mcp \
  --url http://127.0.0.1:8490/mcp --caller agent@workstation
```

See the **Setup** tab in the Web UI for copy-pasteable MCP JSON and REST `curl` examples.

## Development & Tests

```bash
# Backend lint & unit tests
uv run ruff check backend tests
uv run pytest -v

# Frontend dev server / production build
cd frontend
npm run dev
npm run build
```
