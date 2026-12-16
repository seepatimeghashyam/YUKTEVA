import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _sub in ("FRIDAY", "JARVIS", "shared"):
    _p = ROOT / _sub
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# Keep the UI import light: no Sapi5/COM init during tests.
os.environ.setdefault("FRIDAY_NO_TTS", "1")

import JARVIS  # noqa: E402


@pytest.fixture
def friday(tmp_path, monkeypatch):
    import FRIDAY as F
    data = tmp_path / ".jarvis"
    monkeypatch.setattr(F, "DATA_DIR", data)
    monkeypatch.setattr(F, "MEMORY_JSON", data / "memory.json")
    monkeypatch.setattr(F, "MEMORY_FILE", tmp_path / "memory.md")
    monkeypatch.setattr(F, "DOCS_DB", data / "docs.db")
    monkeypatch.setattr(F, "CHATS_DIR", data / "chats")
    monkeypatch.setattr(F, "STUDY_DIR", data / "study")
    monkeypatch.setattr(F, "UPLOADS_DIR", data / "uploads")
    monkeypatch.setattr(F, "BACKUP_DIR", tmp_path / ".jarvis_backups")
    monkeypatch.setattr(F, "LOG_FILE", tmp_path / "jarvis_log.txt")
    F._MEM_CACHE["items"] = None
    F._DOCS_STATS.update(at=0.0, value={})
    # File/web topic caches are process-wide; a test must not inherit a folder
    # or a search topic from whichever test ran before it.
    F._LAST_DIR.update(path="", at=0.0)
    F._FILE_CACHE.update(key=None, text="", at=0.0)
    F._CHAT_CACHE.update(key=None, text="", found=None, at=0.0)
    F._INDEXED_DIRS.clear()
    monkeypatch.setitem(F.state, "study", None)
    monkeypatch.setitem(F.state, "study_subject", None)
    monkeypatch.setitem(F.state, "summary", "")
    monkeypatch.setitem(F.state, "prompt_tokens", 0)
    monkeypatch.setitem(F.state, "eval_tokens", 0)
    monkeypatch.setitem(F.state, "confirm", False)
    monkeypatch.setitem(F.state, "tainted", False)
    monkeypatch.setitem(F.state, "untrusted", [])
    monkeypatch.setitem(F.state, "turn", 0)
    monkeypatch.setitem(F.state, "ui", False)
    F._WEB_CACHE.update(key=None, text="", at=0.0)
    # These two probes talk to a live Ollama; tests must not depend on what is loaded.
    monkeypatch.setattr(F, "loaded_context", lambda: 0)
    monkeypatch.setattr(F, "model_capabilities", lambda: frozenset())
    return F


@pytest.fixture
def jarvis(tmp_path, monkeypatch):
    """Import JARVIS and point its working state at a throwaway project."""
    monkeypatch.setitem(JARVIS.state, "root", tmp_path)
    monkeypatch.setitem(JARVIS.state, "confirm", False)
    monkeypatch.setitem(JARVIS.state, "undo", [])
    monkeypatch.setitem(JARVIS.state, "edited", [])
    monkeypatch.setitem(JARVIS.state, "test_edited", [])
    monkeypatch.setitem(JARVIS.state, "task_baselines", {})
    monkeypatch.setitem(JARVIS.state, "task_history", [])
    monkeypatch.setitem(JARVIS.state, "allow_test_edits", False)
    monkeypatch.setitem(JARVIS.state, "verification",
                        {"status": "NOT_RUN", "detail": "", "tests_changed": False})
    monkeypatch.setitem(JARVIS.state, "completion", None)
    monkeypatch.setitem(JARVIS.state, "task", "")
    monkeypatch.setitem(JARVIS.state, "task_criteria", "")
    monkeypatch.setitem(JARVIS.state, "task_verified", False)
    monkeypatch.setitem(JARVIS.state, "headless", False)
    monkeypatch.setitem(JARVIS.state, "auto_approve", False)
    monkeypatch.setitem(JARVIS.state, "read_only", False)
    monkeypatch.setitem(JARVIS.state, "last_error", None)
    monkeypatch.setitem(JARVIS.state, "tainted", False)
    monkeypatch.setitem(JARVIS.state, "untrusted", [])
    monkeypatch.setitem(JARVIS.state, "turn", 0)
    monkeypatch.setitem(JARVIS.state, "auto_commit", JARVIS.AUTO_COMMIT)
    monkeypatch.setitem(JARVIS.state, "dirty_before", set())
    monkeypatch.setitem(JARVIS.state, "test_on", True)
    monkeypatch.setattr(JARVIS, "MEMORY_FILE", tmp_path / "memory.md")
    monkeypatch.setattr(JARVIS, "LOG_FILE", tmp_path / "jarvis_log.txt")
    return JARVIS
