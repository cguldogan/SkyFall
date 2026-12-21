#!/usr/bin/env bash
# Setup a Tier 2 SENSITIVE macOS node: standalone cua-driver in HOST-ENFORCED BOUNDED MODE.
# Installs NO cua-spacesd (zero remote shell or arbitrary file access).
set -euo pipefail

MANIFEST_SRC="${1:-$(cd "$(dirname "$0")/.." && pwd)/config/manifests/sensitive-macos.yaml}"
MANIFEST_DST="$HOME/.config/cua-driver/sensitive-manifest.yaml"

echo "==> Installing standalone cua-driver (MIT)..."
if ! command -v cua-driver >/dev/null 2>&1; then
  /bin/bash -c "$(curl -fsSL https://cua.ai/driver/install.sh)"
fi

mkdir -p "$(dirname "$MANIFEST_DST")"
if [ ! -f "$MANIFEST_DST" ]; then
  cp "$MANIFEST_SRC" "$MANIFEST_DST"
  echo "==> Copied starter manifest to $MANIFEST_DST (review & customize allowlisted apps!)"
else
  echo "==> Keeping existing manifest at $MANIFEST_DST"
fi

echo "==> Starting CuaDriver.app in bounded mode..."
open -n -g /Applications/CuaDriver.app --args serve \
  --permission-mode bounded \
  --capability-manifest "$MANIFEST_DST" \
  --approve-capability-manifest

echo ""
echo "==> Done! Verify permissions with: cua-driver permissions status --json"
echo "==> Add this machine as tier: 2, transport: ssh_driver in fleet.yaml."
