#!/usr/bin/env python3
"""Build the self-contained PyInstaller sidecar for SkyFall Desktop."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

DESKTOP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_DIR.parent
SPEC_FILE = DESKTOP_DIR / "pyinstaller" / "cua-fleet-server.spec"
DIST_DIR = DESKTOP_DIR / "pyinstaller-dist"
BUILD_DIR = DESKTOP_DIR / "pyinstaller-build"
FRONTEND_INDEX = REPO_ROOT / "frontend" / "dist" / "index.html"


def main() -> None:
    if not FRONTEND_INDEX.exists():
        print("frontend/dist not found; building frontend first...", flush=True)
        subprocess.run(["npm", "--prefix", str(REPO_ROOT / "frontend"), "run", "build"], check=True)

    uv_bin = shutil.which("uv")
    if not uv_bin:
        raise RuntimeError(
            "Could not find `uv` on PATH. Install uv (https://docs.astral.sh/uv/) to build the sidecar."
        )

    cmd = [
        uv_bin,
        "run",
        "--directory",
        str(REPO_ROOT),
        "--with",
        "pyinstaller",
        "pyinstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR),
        str(SPEC_FILE),
    ]
    print("Running:", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)

    exe_name = "cua-fleet-server.exe" if sys.platform == "win32" else "cua-fleet-server"
    out_exe = DIST_DIR / "cua-fleet-server" / exe_name
    if not out_exe.exists():
        raise RuntimeError(f"Expected sidecar binary at {out_exe}, but it was not created.")
    print(f"Built sidecar successfully: {out_exe}")


if __name__ == "__main__":
    main()
