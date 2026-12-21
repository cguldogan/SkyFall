#!/usr/bin/env bash
# Setup a Tier 1 Linux node on Tailscale (cua-spacesd via systemd, zero cua.ai relay).
set -euo pipefail

NODE_NAME="${1:-$(hostname -s)}"

echo "==> Installing Cua CLI & Spacesd on Linux ($NODE_NAME)..."
if ! command -v cua >/dev/null 2>&1; then
  curl -fsSL https://cua.ai/install.sh | sh -s -- -y --select host --no-onboarding
fi

TS_IP="$(tailscale ip -4)"
echo "==> Tailscale IPv4: $TS_IP"

echo "==> Enabling systemd linger so cua-spacesd survives logout..."
sudo loginctl enable-linger "$USER" || true

echo "==> Configuring cua-spacesd on Tailscale..."
cua host setup --tailnet --share desktop --name "$NODE_NAME"

echo ""
echo "==> Done! Verify from your controller Mac:"
echo "    curl -i http://${TS_IP}:3211/health"
