"""CI parity: the import order Ruff demands must not depend on the OS.

Windows resolves the module name ``FRIDAY`` to the ``friday/`` directory because
its filesystem is case-insensitive, so Ruff classifies it as first-party there
and third-party on Linux. The two OSes then disagree about import order, and CI
fails on a tree that lints clean locally. Copying the project without that case
fold reproduces the Linux classification on any machine, so the regression
cannot come back silently.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IGNORED_DIRS = {
    ".git", ".jarvis", ".jarvis_backups", "__pycache__", ".ruff_cache",
    ".pytest_cache", ".venv", "venv", "env", "models", "tempmodels", "sandbox",
    "node_modules",
}


def _ignore(directory, names):
    return [n for n in names if n in IGNORED_DIRS or n.endswith((".pyc", ".pyo"))]


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff is not installed")
def test_import_order_does_not_depend_on_case_insensitive_paths(tmp_path):
    tree = tmp_path / "repo"
    shutil.copytree(ROOT, tree, ignore=_ignore)
    # Remove the case fold: `friday_pkg` cannot be mistaken for the module FRIDAY.
    for old, new in (("friday", "friday_pkg"), ("jarvis", "jarvis_pkg")):
        if (tree / old).is_dir():
            (tree / old).rename(tree / new)

    proc = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--select", "I", str(tree)],
        capture_output=True, text=True,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
