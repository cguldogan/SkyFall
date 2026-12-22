"""PyInstaller entrypoint for the bundled SkyFall (cua-fleet) sidecar server."""

from __future__ import annotations

import multiprocessing

from cua_fleet.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
