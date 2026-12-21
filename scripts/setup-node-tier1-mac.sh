#!/usr/bin/env bash
# Setup a Tier 1 macOS node on Tailscale (cua-spacesd + CuaDriver, zero cua.ai relay).
set -euo pipefail

NODE_NAME="${1:-$(scutil --get ComputerName 2>/dev/null || hostname -s)}"

echo "==> Installing Cua CLI & Spacesd on macOS ($NODE_NAME)..."
if ! command -v cua >/dev/null 2>&1; then
  curl -fsSL https://cua.ai/install.sh | sh -s -- -y --select spaces,host --no-onboarding
fi

echo "==> Verifying Tailscale IP..."
TS_IP="$(tailscale ip -4)"
echo "    Tailscale IPv4: $TS_IP"

echo "==> Configuring cua-spacesd on Tailscale (no cloud relay, WhoIs auth)..."
cua host setup --tailnet --share desktop --name "$NODE_NAME"

echo ""
echo "==> IMPORTANT ONE-TIME MACOS CHECKS:"
echo "  1. Open System Settings -> Privacy & Security:"
echo "     - Grant Screen Recording to cua-spacesd and CuaDriver.app"
echo "     - Grant Accessibility to cua-spacesd and CuaDriver.app"
echo "  2. If headless, enable Automatic Login in Users & Groups so the LaunchAgent has a GUI session."
echo "  3. Verify from your controller Mac:"
echo "     curl -i http://${TS_IP}:3211/health"
