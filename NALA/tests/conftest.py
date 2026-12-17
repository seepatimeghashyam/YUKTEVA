import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _sub in ("NALA", "shared"):
    _p = ROOT / _sub
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


import NALA  # noqa: E402

_DEFAULTS = {
    "root": None,
    "confirm": False,
    "undo": [],
    "edited": [],
    "test_edited": [],
    "task_baselines": {},
    "task_history": [],
    "allow_test_edits": False,
    "verification": {"status": "NOT_RUN", "detail": "", "tests_changed": False},
    "completion": None,
    "task": "",
    "task_criteria": "",
    "task_verified": False,
    "headless": False,
    "auto_approve": False,
    "read_only": False,
    "last_error": None,
    "tainted": False,
    "untrusted": [],
    "turn": 0,
    "auto_commit": NALA.AUTO_COMMIT,
    "dirty_before": set(),
    "test_on": True,
    "calls": 0,
    "_operations": {},
    "conversation_id": None,
    "turn_id": None,
    "agent": "nala",
}


@pytest.fixture
def nala(tmp_path, monkeypatch):
    """Clean NALA state; the proxy is the production state object."""
    for key, value in _DEFAULTS.items():
        monkeypatch.setitem(NALA.state, key, tmp_path if key == "root" else copy.deepcopy(value))
    monkeypatch.setattr(NALA, "MEMORY_FILE", tmp_path / "memory.md")
    monkeypatch.setattr(NALA, "LOG_FILE", tmp_path / "nala_log.txt")
    return NALA


class FakeJournal:
    """Strict stand-in for Nemotron's shared.operation_journal."""

    def __init__(self):
        self.records = []
        self.unfinished_rows = []

    def begin(self, record):
        self.records.append(("begin", dict(record)))
        return f"handle-{len(self.records)}"

    def complete(self, handle, record):
        self.records.append(("complete", dict(record)))

    def fail(self, handle, record):
        self.records.append(("fail", dict(record)))

    def outcome_unknown(self, handle, record):
        self.records.append(("outcome_unknown", dict(record)))

    def unfinished(self, agent=None):
        self.records.append(("unfinished", {"agent": agent}))
        return list(self.unfinished_rows)

    def outcomes(self):
        return [kind for kind, _ in self.records if kind != "unfinished"]

    def record_for(self, kind):
        return [row for name, row in self.records if name == kind]


@pytest.fixture
def journal(monkeypatch):
    fake = FakeJournal()
    import shared
    monkeypatch.setitem(sys.modules, "shared.operation_journal", fake)
    monkeypatch.setattr(shared, "operation_journal", fake, raising=False)
    return fake
