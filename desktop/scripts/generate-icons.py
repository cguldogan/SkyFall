#!/usr/bin/env python3
"""Generate SkyFall desktop app icons (.png, .icns, .ico) and tray icons from SVG sources.

Uses macOS native qlmanage + sips + iconutil on macOS, with pure-Python ICO packing.
Run from repo root or desktop/:
    python3 desktop/scripts/generate-icons.py
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

DESKTOP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_DIR.parent
ASSETS_DIR = DESKTOP_DIR / "assets"
APP_SVG = REPO_ROOT / "frontend" / "public" / "favicon.svg"
TRAY_SVG = ASSETS_DIR / "trayTemplate.svg"


def render_svg_to_png(svg_path: Path, out_png: Path, size: int) -> None:
    """Render SVG to a square transparent PNG of the given pixel size."""
    if shutil.which("rsvg-convert"):
        subprocess.run(
            ["rsvg-convert", "-w", str(size), "-h", str(size), str(svg_path), "-o", str(out_png)],
            check=True,
        )
        return

    if sys.platform == "darwin" and shutil.which("qlmanage") and shutil.which("sips"):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            subprocess.run(
                ["qlmanage", "-t", "-s", str(max(size, 256)), "-o", str(tmp_dir), str(svg_path)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            rendered = tmp_dir / f"{svg_path.name}.png"
            if not rendered.exists():
                raise RuntimeError(f"qlmanage did not produce {rendered}")
            subprocess.run(
                ["sips", "-z", str(size), str(size), str(rendered), "--out", str(out_png)],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        return

    raise RuntimeError(
        "No SVG renderer found. Install librsvg (rsvg-convert) or run on macOS with qlmanage + sips."
    )


def resize_png(src_png: Path, dst_png: Path, size: int) -> None:
    if sys.platform == "darwin" and shutil.which("sips"):
        subprocess.run(
            ["sips", "-z", str(size), str(size), str(src_png), "--out", str(dst_png)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    else:
        render_svg_to_png(APP_SVG, dst_png, size)


def build_icns(master_png: Path, out_icns: Path) -> None:
    """Create a macOS .icns archive via iconutil."""
    if not shutil.which("iconutil"):
        print("Skipping icon.icns (iconutil not available on this OS)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "SkyFall.iconset"
        iconset.mkdir()
        entries = [
            ("icon_16x16.png", 16),
            ("icon_16x16@2x.png", 32),
            ("icon_32x32.png", 32),
            ("icon_32x32@2x.png", 64),
            ("icon_128x128.png", 128),
            ("icon_128x128@2x.png", 256),
            ("icon_256x256.png", 256),
            ("icon_256x256@2x.png", 512),
            ("icon_512x512.png", 512),
            ("icon_512x512@2x.png", 1024),
        ]
        for filename, px in entries:
            resize_png(master_png, iconset / filename, px)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out_icns)], check=True)


def build_ico(master_png: Path, out_ico: Path) -> None:
    """Pack multi-size PNG frames into a standard Windows .ico container."""
    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames: list[tuple[int, bytes]] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for px in sizes:
            frame_png = tmp_dir / f"ico_{px}.png"
            resize_png(master_png, frame_png, px)
            frames.append((px, frame_png.read_bytes()))

    # ICONDIR header (6 bytes) + ICONDIRENTRY (16 bytes each) + PNG payloads
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    directory = bytearray()
    payload = bytearray()
    for px, data in frames:
        dim = 0 if px >= 256 else px
        directory.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset))
        payload.extend(data)
        offset += len(data)
    out_ico.write_bytes(header + bytes(directory) + bytes(payload))


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    if not APP_SVG.exists():
        raise FileNotFoundError(f"Missing source SVG: {APP_SVG}")

    master_png = ASSETS_DIR / "icon.png"
    render_svg_to_png(APP_SVG, master_png, 1024)
    print(f"Generated {master_png}")

    # macOS .icns and Windows .ico
    build_icns(master_png, ASSETS_DIR / "icon.icns")
    if (ASSETS_DIR / "icon.icns").exists():
        print(f"Generated {ASSETS_DIR / 'icon.icns'}")

    build_ico(master_png, ASSETS_DIR / "icon.ico")
    print(f"Generated {ASSETS_DIR / 'icon.ico'}")

    # Tray icons: macOS template (18x18 & 36x36) + color tray icon (32x32) for Win/Linux
    if TRAY_SVG.exists():
        render_svg_to_png(TRAY_SVG, ASSETS_DIR / "trayTemplate.png", 18)
        render_svg_to_png(TRAY_SVG, ASSETS_DIR / "trayTemplate@2x.png", 36)
        print(f"Generated {ASSETS_DIR / 'trayTemplate.png'} and trayTemplate@2x.png")

    resize_png(master_png, ASSETS_DIR / "tray-color.png", 32)
    print(f"Generated {ASSETS_DIR / 'tray-color.png'}")


if __name__ == "__main__":
    main()
