"""Runtime storage bounds: lazy upload pruning and bounded deletion backups."""

import os
import time

import runtime.agents_backend as backend_module
from runtime.agents_backend import (
    DELETED_BACKUP_LIMIT,
    AgentsBackend,
    ConversationStore,
    _prune_deleted_backups,
)
from runtime.attachments import UPLOAD_RETENTION_DAYS, prune_uploads

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _set_mtime(path, when):
    os.utime(path, (when, when))


def test_prune_uploads_removes_only_old_unreferenced_files(tmp_path):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    now = 1_800_000_000
    old = now - (UPLOAD_RETENTION_DAYS + 1) * 86400

    referenced = uploads / "keep-old.png"
    orphan = uploads / "old-orphan.png"
    fresh = uploads / "fresh-orphan.png"
    for path in (referenced, orphan, fresh):
        path.write_bytes(PNG_BYTES)
    _set_mtime(referenced, old)
    _set_mtime(orphan, old)
    nested = uploads / "nested.png"
    nested.mkdir()

    assert prune_uploads(uploads, {"keep-old.png"}, now=now) == 1
    assert referenced.is_file()
    assert not orphan.exists()
    assert fresh.is_file()
    assert nested.is_dir()


def test_backend_prunes_aged_unreferenced_uploads_on_startup(tmp_path):
    journal = tmp_path / "journal" / "turn_events.jsonl"
    data_dir = tmp_path / "data"
    backend = AgentsBackend(journal_file=journal, data_dir=data_dir)
    conv = backend.create_conversation("parth", "Uploads")
    saved = backend.save_attachment(PNG_BYTES, "photo.png")
    backend.store.append_user_message(
        conv["id"], "u-1", "what is this?", attachments=[saved]
    )

    uploads = data_dir / "parth" / ".jarvis" / "uploads"
    referenced = uploads / saved["id"]
    orphan = uploads / "20200101-orphan.png"
    fresh = uploads / "20261221-fresh.png"
    orphan.write_bytes(PNG_BYTES)
    fresh.write_bytes(PNG_BYTES)
    old = time.time() - (UPLOAD_RETENTION_DAYS + 1) * 86400
    _set_mtime(referenced, old)
    _set_mtime(orphan, old)

    restarted = AgentsBackend(journal_file=journal, data_dir=data_dir)
    assert referenced.is_file()
    assert not orphan.exists()
    assert fresh.is_file()
    assert restarted.get_attachment(saved["id"]) == PNG_BYTES


def test_upload_prunes_old_orphans_when_interval_elapses(tmp_path):
    backend = AgentsBackend(
        journal_file=tmp_path / "journal" / "turn_events.jsonl",
        data_dir=tmp_path / "data",
    )
    uploads = backend._uploads_dir()
    uploads.mkdir(parents=True, exist_ok=True)
    orphan = uploads / "old-orphan.png"
    orphan.write_bytes(PNG_BYTES)
    _set_mtime(orphan, time.time() - (UPLOAD_RETENTION_DAYS + 1) * 86400)
    backend._last_upload_prune = float("-inf")

    saved = backend.save_attachment(PNG_BYTES, "new.png")
    assert not orphan.exists()
    assert (uploads / saved["id"]).is_file()


def test_prune_deleted_backups_enforces_count_and_age(tmp_path):
    backups = tmp_path / "deleted_conversations"
    backups.mkdir()
    now = 1_800_000_000
    ages = {
        "a.json": now - 10,
        "b.json": now - 20,
        "c.json": now - 40 * 86400,
        "d.json": now - 50 * 86400,
        "e.json": now - 60 * 86400,
    }
    for name, mtime in ages.items():
        path = backups / name
        path.write_text("{}", encoding="utf-8")
        _set_mtime(path, mtime)

    removed = _prune_deleted_backups(backups, keep=4, max_age_days=30, now=now)
    assert removed == 3
    assert {path.name for path in backups.glob("*.json")} == {"a.json", "b.json"}


def test_deleting_conversation_caps_backup_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(backend_module, "DELETED_BACKUP_LIMIT", 3)
    assert DELETED_BACKUP_LIMIT >= 3
    store = ConversationStore(tmp_path / "conversations.json")
    backups = tmp_path / "deleted_conversations"
    backups.mkdir(exist_ok=True)
    now = time.time()
    for index in range(5):
        path = backups / f"20000101-00000{index}-old.json"
        path.write_text("{}", encoding="utf-8")
        _set_mtime(path, now - 100 - index)

    conv = store.create_conversation("parth", "Delete")
    assert store.delete_conversation(conv["id"]) is True
    files = list(backups.glob("*.json"))
    assert len(files) == 3
    assert any(path.name.endswith(f"-{conv['id']}.json") for path in files)
