"""Frozen entry point for the YUKTEVA runtime sidecar (PyInstaller)."""

from __future__ import annotations

import sys

from runtime.server import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
