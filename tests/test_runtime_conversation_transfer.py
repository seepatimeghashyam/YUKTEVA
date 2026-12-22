"""Batch 5 tests: conversation rename/export/import and study due counts."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.agents_backend import AgentsBackend  # noqa: E402
from runtime.backend import BackendUnavailable  # noqa: E402
from runtime.protocol import validate_import_bundle  # noqa: E402


def test_conversation_rename_export_and_import_round_trip(tmp_path, monkeypatch):
    journal = tmp_path / "journal" / "turn_events.jsonl"
    data_dir = tmp_path / "data"
    backend = AgentsBackend(journal_file=journal, data_dir=data_dir)

    conv = backend.create_conversation("parth", "Original title")
    renamed = backend.rename_conversation(conv["id"], "  Renamed title  ")
    assert renamed["title"] == "Renamed title"

    long_title = backend.rename_conversation(conv["id"], "x" * 300)
    assert len(long_title["title"]) == 200
    assert backend.rename_conversation("conv-missing", "Nope") is None

    backend.store.append_user_message(
        conv["id"],
        "u-1",
        "hello",
        [{"id": "img-1", "kind": "image", "name": "a.png"}],
    )
    backend.store.start_assistant_message(conv["id"], "a-1")
    backend.store.record_tool_call(
        conv["id"], "a-1", "call-1", "run_command", {"command": "echo hi"}, "done"
    )
    backend.store.record_delta(conv["id"], "a-1", "partial reply")

    other = backend.create_conversation("nala", "Energy")
    backend.store.append_user_message(other["id"], "u-2", "what is ATP?")
    backend.store.start_assistant_message(other["id"], "a-2")
    backend.store.finish_assistant_done(
        other["id"],
        "a-2",
        "Adenosine triphosphate.",
        usage={
            "prompt_tokens": 12,
            "completion_tokens": 4,
            "context_limit": 1000,
            "remaining_tokens": 988,
            "percent": 1.2,
            "estimated": False,
        },
    )

    exported = backend.export_conversations()
    assert exported["version"] == 1
    assert len(exported["conversations"]) == 2
    by_title = {entry["title"]: entry for entry in exported["conversations"]}
    exported_chat = by_title["x" * 200]
    assert [m["role"] for m in exported_chat["messages"]] == ["user", "assistant"]
    assert exported_chat["messages"][0]["attachments"][0] == {
        "id": "img-1",
        "kind": "image",
        "name": "a.png",
    }
    streamed = exported_chat["messages"][1]
    # Ephemeral turn state is stripped and the unfinished reply settles honestly.
    assert "tool_calls" not in streamed
    assert "approvals" not in streamed
    assert streamed["status"] == "done"
    assert streamed["content"] == "partial reply"
    energy = by_title["Energy"]
    assert energy["messages"][1]["status"] == "done"
    assert energy["messages"][1]["usage"]["remaining_tokens"] == 988

    validated = validate_import_bundle(exported)
    imported = backend.import_conversations(validated)
    assert imported["ok"] is True
    assert imported["imported"] == 2
    imported_ids = {entry["id"] for entry in imported["conversations"]}
    assert conv["id"] not in imported_ids
    assert other["id"] not in imported_ids

    imported_energy = next(
        entry for entry in imported["conversations"] if entry["title"] == "Energy"
    )
    messages = backend.list_messages(imported_energy["id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "what is ATP?"
    assert messages[1]["content"] == "Adenosine triphosphate."
    assert messages[1]["usage"]["prompt_tokens"] == 12
    assert messages[0]["id"] != "u-2"
    assert messages[1]["id"] != "a-2"

    # Reloaded store keeps the rename and the imported conversations.
    reloaded = AgentsBackend(journal_file=journal, data_dir=data_dir)
    reloaded_chat = reloaded.get_conversation(conv["id"])
    assert reloaded_chat["title"] == "x" * 200
    assert reloaded.get_conversation(imported_energy["id"])["title"] == "Energy"
    assert len(reloaded.list_conversations()) == 4

    # Failed saves roll back in-memory mutations instead of exposing half-state.
    def fail_save() -> None:
        raise BackendUnavailable("disk full")

    monkeypatch.setattr(backend.store, "_save_locked", fail_save)
    with pytest.raises(BackendUnavailable):
        backend.rename_conversation(conv["id"], "Should not stick")
    assert backend.get_conversation(conv["id"])["title"] == "x" * 200
    count_before = len(backend.list_conversations())
    with pytest.raises(BackendUnavailable):
        backend.import_conversations(validated[:1])
    assert len(backend.list_conversations()) == count_before


def test_study_state_reports_due_counts(tmp_path, monkeypatch):
    from runtime.agents_backend import _load_parth

    _load_parth()
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))
    notes = tmp_path / "notes"
    notes.mkdir()
    # One file keeps concept ids unique (legacy chunking restarts ids per file).
    (notes / "unit1.md").write_text(
        "# Cells\nCells are the basic unit of life.\n\n## Nucleus\nThe nucleus holds DNA.\n",
        encoding="utf-8",
    )
    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        data_dir=tmp_path / "data",
    )

    empty = backend.study_state()
    assert empty["due_total"] == 0
    assert empty["subjects"] == []

    started = backend.study_action("start", {"path": str(notes)})
    assert started["ok"] is True
    state = backend.study_state()
    assert len(state["subjects"]) == 1
    row = state["subjects"][0]
    assert row["slug"] == "notes"
    assert row["chunks"] >= 2
    assert row["due"] == row["chunks"]
    assert state["due_total"] == row["due"]
    assert state["due_total"] == sum(subject["due"] for subject in state["subjects"])

    # Grading one concept schedules its next review in the future, so the
    # due count drops by exactly one.
    graded = backend.study_action("grade", {"result": "correct"})
    assert graded["ok"] is True
    after = backend.study_state()
    after_row = after["subjects"][0]
    assert after_row["due"] == row["due"] - 1
    assert after["due_total"] == after_row["due"]
    assert after["due_total"] == sum(subject["due"] for subject in after["subjects"])
