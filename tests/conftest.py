import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _sub in ("PARTH", "NALA", "shared"):
    _p = ROOT / _sub
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# Keep the UI import light: no Sapi5/COM init during tests.
os.environ.setdefault("PARTH_NO_TTS", "1")

import NALA  # noqa: E402


@pytest.fixture
def parth(tmp_path, monkeypatch):
    import PARTH as P
    data = tmp_path / ".parth"
    monkeypatch.setattr(P, "DATA_DIR", data)
    monkeypatch.setattr(P, "MEMORY_JSON", data / "memory.json")
    monkeypatch.setattr(P, "MEMORY_FILE", tmp_path / "memory.md")
    monkeypatch.setattr(P, "DOCS_DB", data / "docs.db")
    monkeypatch.setattr(P, "CHATS_DIR", data / "chats")
    monkeypatch.setattr(P, "RUNTIME_CHATS_FILE", None)
    monkeypatch.setattr(P, "UPLOADS_DIR", data / "uploads")
    monkeypatch.setattr(P, "BACKUP_DIR", tmp_path / ".parth_backups")
    monkeypatch.setattr(P, "LOG_FILE", tmp_path / "parth_log.txt")
    P._MEM_CACHE["items"] = None
    P._DOCS_STATS.update(at=0.0, value={})
    # File/web topic caches are process-wide; a test must not inherit a folder
    # or a search topic from whichever test ran before it.
    P._LAST_DIR.update(path="", at=0.0)
    P._FILE_CACHE.update(key=None, text="", at=0.0)
    P._CHAT_CACHE.update(key=None, text="", found=None, at=0.0, stamp=None)
    P._CHAT_INDEX.update(signature=None, files={}, entries=[])
    P._INDEXED_DIRS.clear()
    monkeypatch.setitem(P.state, "summary", "")
    monkeypatch.setitem(P.state, "prompt_tokens", 0)
    monkeypatch.setitem(P.state, "eval_tokens", 0)
    monkeypatch.setitem(P.state, "confirm", False)
    monkeypatch.setitem(P.state, "confirm_ui", None)
    monkeypatch.setitem(P.state, "tainted", False)
    monkeypatch.setitem(P.state, "untrusted", [])
    monkeypatch.setitem(P.state, "turn", 0)
    monkeypatch.setitem(P.state, "ui", False)
    # N7: search exclusions and context caches are per conversation, so a test
    # must not inherit whichever conversation the previous test settled in.
    monkeypatch.setitem(P.state, "conversation_id", None)
    # The runtime loop assigns confirm_ui and the study sandbox every turn; a
    # test must not inherit whichever value the previous test left behind.
    monkeypatch.setitem(P.state, "sandbox", False)
    P._WEB_CACHE.update(key=None, text="", at=0.0)
    # These two probes talk to a live Ollama; tests must not depend on what is loaded.
    monkeypatch.setattr(P, "loaded_context", lambda: 0)
    monkeypatch.setattr(P, "model_capabilities", lambda: frozenset())
    return P


@pytest.fixture
def turn_harness(parth):
    """Drive PARTH turns through the production runtime loop (no legacy UI)."""
    from parth_turn_harness import ParthTurnHarness

    return ParthTurnHarness(parth)


@pytest.fixture
def nala(tmp_path, monkeypatch):
    """Import NALA and point its working state at a throwaway project."""
    monkeypatch.setitem(NALA.state, "root", tmp_path)
    monkeypatch.setitem(NALA.state, "confirm", False)
    monkeypatch.setitem(NALA.state, "undo", [])
    monkeypatch.setitem(NALA.state, "edited", [])
    monkeypatch.setitem(NALA.state, "test_edited", [])
    monkeypatch.setitem(NALA.state, "task_baselines", {})
    monkeypatch.setitem(NALA.state, "task_history", [])
    monkeypatch.setitem(NALA.state, "allow_test_edits", False)
    monkeypatch.setitem(NALA.state, "verification",
                        {"status": "NOT_RUN", "detail": "", "tests_changed": False})
    monkeypatch.setitem(NALA.state, "completion", None)
    monkeypatch.setitem(NALA.state, "task", "")
    monkeypatch.setitem(NALA.state, "task_criteria", "")
    monkeypatch.setitem(NALA.state, "task_verified", False)
    monkeypatch.setitem(NALA.state, "headless", False)
    monkeypatch.setitem(NALA.state, "auto_approve", False)
    monkeypatch.setitem(NALA.state, "read_only", False)
    monkeypatch.setitem(NALA.state, "last_error", None)
    monkeypatch.setitem(NALA.state, "tainted", False)
    monkeypatch.setitem(NALA.state, "untrusted", [])
    monkeypatch.setitem(NALA.state, "turn", 0)
    monkeypatch.setitem(NALA.state, "auto_commit", NALA.AUTO_COMMIT)
    monkeypatch.setitem(NALA.state, "dirty_before", set())
    monkeypatch.setitem(NALA.state, "test_on", True)
    monkeypatch.setattr(NALA, "MEMORY_FILE", tmp_path / "memory.md")
    monkeypatch.setattr(NALA, "LOG_FILE", tmp_path / "nala_log.txt")
    return NALA
