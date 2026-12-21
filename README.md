# SkyFall

Local-LLM multi-machine computer-use control plane (`cua-fleet`) built on [`trycua/cua`](https://github.com/trycua/cua), designed to let a local model (such as **GLM-5.3 with 1M context on DGX Spark**) drive macOS, Windows, and Linux machines over **Tailscale / LAN** with:

![SkyFall Web UI](docs/skyfall-ui.png)

- **Local Web UI + Live Viewer** (embedded H.264 WebCodecs viewer for Tier 1 `cua-spacesd` nodes; scoped window frames for Tier 2 sensitive nodes; human-in-the-loop Approval Drawer; global Emergency Stop).
- **On-Device Agent Triggering** via **Streamable-HTTP MCP (`/mcp`)**, a **stdio MCP bridge (`cua-fleet mcp`)**, and **REST API (`/api/v1/tasks`)** — so agents on your Macs, Windows PC, or Linux boxes can delegate tasks to GLM-5.3 or invoke policy-gated fleet tools directly.
- **3-Tier Machine Security** — sensitive machines never run `cua-spacesd` shell/files; they run standalone `cua-driver` in host-enforced `bounded` mode with a YAML capability manifest over Tailscale SSH.

## Quickstart (This Mac)

```bash
cd /path/to/SkyFall

# 1. Create your config from the starter template and edit DGX Spark URL + machine hosts
uv run cua-fleet init-config

# 2. (Optional) Set a bearer token for on-device MCP agents
export CUA_FLEET_AGENT_TOKEN="$(openssl rand -hex 24)"

# 3. Build the Web UI once
(cd frontend && npm install && npm run build)

# 4. Start the Control Plane + Local Web UI + Fleet MCP server
uv run cua-fleet serve --config config/fleet.yaml
```

Open **http://127.0.0.1:8490** in your browser.

To access the Web UI (with full WebCodecs H.264 & clipboard) and `/mcp` over HTTPS from any device on your Tailnet:

```bash
./scripts/setup-tailscale-https.sh 8490
```

## Roll Out Target Machines

| Tier | Script | What It Sets Up |
| --- | --- | --- |
| Tier 1 macOS (Full Dev) | `scripts/setup-node-tier1-mac.sh` | `cua-spacesd` on Tailscale (`--tailnet --share desktop`) + `CuaDriver.app` |
| Tier 1 Linux (Full Dev) | `scripts/setup-node-tier1-linux.sh` | `cua-spacesd` systemd unit + linger on Tailscale |
| Tier 1 Windows (Full Dev) | `scripts/setup-node-tier1-win.ps1` | `cua-spacesd` interactive logon task on Tailscale |
| Tier 2 Sensitive macOS | `scripts/setup-node-tier2-sensitive-mac.sh` | Standalone `cua-driver` in `bounded` mode with [sensitive-macos.yaml](config/manifests/sensitive-macos.yaml) (no shell, no files, no full desktop) |

For Tier 1 remote shell/file execution over native gRPC (without needing SSH fallback), install the optional Cua SDK extra:

```bash
uv sync --extra cua
```

## Connect On-Device Agents

See the **On-Device Agents** tab inside the Web UI for copy-pasteable configs, or register the stdio bridge in Claude Code / Codex:

```bash
claude mcp add --transport stdio cua-fleet -- \
  uv --directory /path/to/SkyFall run cua-fleet mcp \
  --url http://127.0.0.1:8490/mcp --caller claude@this-mac
```

## Development & Tests

```bash
uv run pytest
cd frontend && npm run build
```
