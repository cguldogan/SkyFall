#!/usr/bin/env bash
# Expose cua-fleet on your Tailnet over real HTTPS (required for WebCodecs H.264 viewer
# from other browsers on your network + Tailscale-authenticated on-device MCP calls).
set -euo pipefail

PORT="${1:-8490}"

echo "==> Publishing http://127.0.0.1:${PORT} over Tailscale HTTPS..."
tailscale serve --bg "$PORT"
tailscale serve status
