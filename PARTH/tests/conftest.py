"""Fixtures for PARTH's own reliability tests.

Run them with::

    python -m pytest -q PARTH/tests

The suite lives inside PARTH/ because it owns PARTH-specific behaviour (turn
isolation, console/UI wrappers, tool journaling).  It never touches the real
shared journal: every test gets a throwaway journal file under ``tmp_path``.
"""

from __future__ import annotations

import copy
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# Order matters: shared/ must win for ``import guard``, PARTH/ must win for
# ``import PARTH`` (the repo root holds a PARTH/ directory, so it has to come
# after the PARTH/ entry or ``import PARTH`` would resolve to a namespace dir).
for _p in (ROOT, ROOT / "PARTH", ROOT / "shared"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# Keep the UI import light: no Sapi5/COM init during tests.
os.environ.setdefault("PARTH_NO_TTS", "1")


@pytest.fixture(autouse=True)
def isolated_shared_journal(tmp_path, monkeypatch):
    """Point the shared operation journal at a throwaway file.

    The real journal at <repo>/.jarvis/operation_journal.jsonl must never be
    written by tests.  The process-wide cached journal is restored afterwards.
    """
    import shared.operation_journal as journal

    saved = journal._default_journal
    monkeypatch.setattr(journal, "_default_journal", saved)
    path = tmp_path / "operation_journal.jsonl"
    journal.get_journal("parth", journal_file=path)
    yield path


@pytest.fixture
def parth(tmp_path, monkeypatch):
    """Import PARTH with throwaway data paths and pristine reliability state."""
    import PARTH as P

    data = tmp_path / ".parth"
    monkeypatch.setattr(P, "DATA_DIR", data)
    monkeypatch.setattr(P, "MEMORY_JSON", data / "memory.json")
    monkeypatch.setattr(P, "MEMORY_FILE", tmp_path / "memory.md")
    monkeypatch.setattr(P, "DOCS_DB", data / "docs.db")
    monkeypatch.setattr(P, "CHATS_DIR", data / "chats")
    monkeypatch.setattr(P, "STUDY_DIR", data / "study")
    monkeypatch.setattr(P, "UPLOADS_DIR", data / "uploads")
    monkeypatch.setattr(P, "BACKUP_DIR", tmp_path / ".parth_backups")
    monkeypatch.setattr(P, "LOG_FILE", tmp_path / "parth_log.txt")
    P._MEM_CACHE["items"] = None
    P._DOCS_STATS.update(at=0.0, value={})
    # File/web topic caches are process-wide; a test must not inherit a folder
    # or a search topic from whichever test ran before it.
    P._LAST_DIR.update(path="", at=0.0)
    P._FILE_CACHE.update(key=None, text="", at=0.0)
    P._CHAT_CACHE.update(key=None, text="", found=None, at=0.0)
    P._INDEXED_DIRS.clear()
    P._WEB_CACHE.update(key=None, text="", at=0.0)
    # These two probes talk to a live Ollama; tests must not depend on what is loaded.
    monkeypatch.setattr(P, "loaded_context", lambda: 0)
    monkeypatch.setattr(P, "model_capabilities", lambda: frozenset())

    # Reliability-owned process state starts clean for every test.  Replacing
    # the committed state with a deep copy means a turn commit inside a test
    # can never leak into the next one; monkeypatch restores the original.
    R = P.reliability
    monkeypatch.setattr(R, "_BASE_STATE", copy.deepcopy(R._BASE_STATE))
    monkeypatch.setattr(R, "_ACTIVE_TURNS", 0)
    monkeypatch.setattr(R, "_CONCURRENT_BATCH", False)
    monkeypatch.setattr(R, "_ACTIVE_OPERATIONS", set())
    monkeypatch.setattr(R, "_UNCERTAIN_KEYS", {})

    monkeypatch.setitem(P.state, "study", None)
    monkeypatch.setitem(P.state, "study_subject", None)
    monkeypatch.setitem(P.state, "summary", "")
    monkeypatch.setitem(P.state, "prompt_tokens", 0)
    monkeypatch.setitem(P.state, "eval_tokens", 0)
    monkeypatch.setitem(P.state, "confirm", False)
    monkeypatch.setitem(P.state, "tainted", False)
    monkeypatch.setitem(P.state, "untrusted", [])
    monkeypatch.setitem(P.state, "turn", 0)
    monkeypatch.setitem(P.state, "ui", False)
    monkeypatch.setitem(P.state, "_operations", {})
    return P
