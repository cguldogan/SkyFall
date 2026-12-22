# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the self-contained SkyFall (cua-fleet-server) sidecar."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
DESKTOP_DIR = SPEC_DIR.parent
REPO_ROOT = DESKTOP_DIR.parent

FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"
EXAMPLE_CONFIG = REPO_ROOT / "config" / "fleet.example.yaml"

if not (FRONTEND_DIST / "index.html").exists():
    raise FileNotFoundError(
        f"Missing built frontend at {FRONTEND_DIST}. Run `cd frontend && npm run build` first."
    )

datas = [
    (str(FRONTEND_DIST), "frontend/dist"),
    (str(EXAMPLE_CONFIG), "config"),
    *collect_data_files("certifi"),
]

hiddenimports = sorted(
    set(
        [
            *collect_submodules("cua_fleet"),
            *collect_submodules("uvicorn"),
            *collect_submodules("websockets"),
            *collect_submodules("anyio"),
            *collect_submodules("h11"),
            "httptools",
            "uvloop",
            "watchfiles",
            "multipart",
        ]
    )
)

a = Analysis(
    [str(SPEC_DIR / "entry.py")],
    pathex=[str(REPO_ROOT / "backend")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PIL", "pytest", "ruff"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="cua-fleet-server",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="cua-fleet-server",
)
