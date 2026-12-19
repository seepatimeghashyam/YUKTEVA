"""Load bundled PARTH/NALA from their staged folders in the frozen app.

PyInstaller's default origin for top-level modules is ``_internal/<name>.pyc``,
which collapses both agents onto ``_internal`` for ``Path(__file__).parent``.
Both agents derive memory/persona/config/log paths from that directory, and
PARTH loads its ``reliability.py`` adapter by file path relative to it. Loading
the staged source copies gives each agent its own folder while the PYZ
``reliability`` module still belongs to NALA.
"""

from __future__ import annotations

import importlib.abc
import importlib.util
import sys
from pathlib import Path

_MEIPASS = Path(getattr(sys, "_MEIPASS", Path.cwd()))
_AGENTS = ("PARTH", "NALA")


class _AgentSourceFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname not in _AGENTS:
            return None
        source = _MEIPASS / fullname / f"{fullname}.py"
        if not source.is_file():
            return None
        return importlib.util.spec_from_file_location(fullname, source)


sys.meta_path.insert(0, _AgentSourceFinder())
