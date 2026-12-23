"""Real PARTH/NALA backend driver for the YUKTEVA runtime (Phase 4).

The runtime service owns transport, journal durability, approvals, cancel and
SSE replay.  This module owns conversations/messages plus the adapter glue
that runs the real ``PARTH`` and ``NALA`` agents behind :class:`TurnRequest`.

Design notes
------------
* Conversations and their display messages are stored in
  ``conversations.json`` beside the turn-event journal.  The turn journal
  stays the single source of truth for turn/stream events; this store never
  duplicates journal records.
* Both agents keep module-global state, so agent turns are serialized with a
  process-wide lock.  PARTH runs inside ``parth_reliability.turn_scope`` (its
  own isolated working state); NALA runs inside its ``reliability.turn_scope``.
* While an agent turn runs, stdout is discarded so no library print can corrupt
  the sidecar ready-line protocol or block a full pipe.  Streamed tokens are
  forwarded explicitly through ``TurnRequest.emit_delta``.
* Approvals are routed through ``TurnRequest.request_approval``.  One explicit
  decision is requested per tool call (a repeat prompt inside the same call
  reuses that decision instead of prompting twice).
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from .attachments import (
    MAX_IMAGE_BYTES,
    UPLOAD_PRUNE_INTERVAL_SECONDS,
    UPLOAD_RETENTION_DAYS,
    load_image,
    safe_attachment_name,
    save_image,
)
from .attachments import (
    prune_uploads as prune_upload_files,
)
from .backend import (
    BackendUnavailable,
    RuntimeBackend,
    TurnCancelled,
    TurnRequest,
    TurnResult,
)
from .protocol import JOURNAL_AGENTS, MAX_TITLE_CHARS, ProtocolError

_UNSAFE_TRACE_RX = re.compile(r"<<<[^>]*>>>")
_SESSION_LOCK = threading.RLock()
_IMPORT_LOCK = threading.Lock()
_PARTH_MOD: Any = None
_NALA_MOD: Any = None
_IMPORT_ERRORS: dict[str, str] = {}

INTERRUPTED_REPLY_ERROR = (
    "The reply was interrupted when the runtime stopped. Send a new message to continue."
)

_AGENT_LOCK = threading.Lock()
_APPROVAL_TOOLS_HIGH = {
    "run_command",
    "write_file",
    "edit_file",
    "edit_many",
    "replace_all",
    "replace_lines",
    "insert_after",
    "replace_symbol",
    "edit_symbol",
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _now_secs() -> int:
    return int(time.time())


def _short(text: Any, limit: int = 240) -> str:
    cleaned = " ".join(str(text or "").split())
    return cleaned[:limit]


def _trace_line(result: Any, limit: int = 240) -> str:
    text = _UNSAFE_TRACE_RX.sub(" ", str(result or ""))
    return " ".join(text.split())[:limit]


def _safe_args(args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        return {"value": _short(args, 500)}
    out: dict[str, Any] = {}
    for key, value in list(args.items())[:24]:
        name = str(key)
        if isinstance(value, str) and len(value) > 2000:
            out[name] = value[:2000] + "...[truncated]"
            continue
        try:
            json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            out[name] = _short(repr(value), 500)
        else:
            out[name] = value
    return out


def _risk_for(tool: str) -> str:
    if tool in _APPROVAL_TOOLS_HIGH:
        return "high"
    if tool in {"read_file", "list_files", "search_code", "outline", "project_map",
                "symbol", "read_symbol", "find_files", "web_search", "read_webpage",
                "system_info", "search_docs"}:
        return "low"
    return "medium"


def _friendly_agent_error(exc: BaseException, model: str) -> str:
    text = str(exc).strip() or type(exc).__name__
    lowered = text.lower()
    if "connection" in lowered and ("refused" in lowered or "failed" in lowered):
        return (
            f"Could not reach Ollama at localhost:11434 ({type(exc).__name__}). "
            "Make sure Ollama is running."
        )
    if "not found" in lowered and ("model" in lowered or model.lower() in lowered):
        return (
            f"Ollama model '{model}' is not available. "
            f"Pull it first with: ollama pull {model}"
        )
    if "timed out" in lowered or "timeout" in lowered:
        return f"Ollama did not answer in time: {text}"
    return text


def _is_tool_error(result: Any) -> bool:
    text = str(result or "").strip()
    if not text:
        return True
    return text.startswith(
        (
            "Tool error:",
            "ERROR:",
            "Unknown tool:",
            "Confirmation needed:",
            "Cancelled by user.",
            "Cancelled:",
        )
    )


class _SinkWriter:
    """Discard agent stdout while a turn runs (keeps the sidecar pipe clean)."""

    encoding = "utf-8"
    errors = "replace"

    @property
    def buffer(self) -> "_SinkWriter":
        # Some libraries write bytes directly to sys.stdout.buffer.
        return self

    def write(self, text: Any) -> int:
        return len(text) if text else 0

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def readable(self) -> bool:
        return False

    def seekable(self) -> bool:
        return False


class _CancelAwareStream:
    """Iterator wrapper that stops a blocking model stream on cancellation."""

    def __init__(
        self, inner: Any, cancel_event: threading.Event, owner: Any = None
    ) -> None:
        self._inner = inner
        self._it = iter(inner)
        self._cancel = cancel_event
        self._owner = owner
        self._last_eval = 0
        self._last_eval_duration_ns = 0
        self._last_prompt_duration_ns = 0
        self._closed = False

    def __iter__(self) -> "_CancelAwareStream":
        return self

    def __next__(self) -> Any:
        if self._cancel.is_set():
            self.close()
            raise TurnCancelled()
        try:
            chunk = next(self._it)
        except StopIteration:
            if self._owner is not None:
                if self._last_eval:
                    self._owner.total_eval_tokens += self._last_eval
                    self._last_eval = 0
                if self._last_eval_duration_ns:
                    self._owner.total_eval_duration_ns += self._last_eval_duration_ns
                    self._last_eval_duration_ns = 0
                if self._last_prompt_duration_ns:
                    self._owner.total_prompt_eval_duration_ns += (
                        self._last_prompt_duration_ns
                    )
                    self._last_prompt_duration_ns = 0
            self.close()
            raise
        eval_count = getattr(chunk, "eval_count", None)
        if eval_count:
            try:
                self._last_eval = int(eval_count)
            except (TypeError, ValueError):
                pass
        eval_duration = getattr(chunk, "eval_duration", None)
        if eval_duration:
            try:
                self._last_eval_duration_ns = max(0, int(eval_duration))
            except (TypeError, ValueError):
                pass
        prompt_duration = getattr(chunk, "prompt_eval_duration", None)
        if prompt_duration:
            try:
                self._last_prompt_duration_ns = max(0, int(prompt_duration))
            except (TypeError, ValueError):
                pass
        if self._cancel.is_set():
            self.close()
            raise TurnCancelled()
        return chunk

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        closer = getattr(self._inner, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass


class _CancelAwareClient:
    """Proxy around the agents' Ollama client that checks cancellation."""

    def __init__(self, inner: Any, cancel_event: threading.Event) -> None:
        self._inner = inner
        self._cancel = cancel_event
        self.calls = 0
        self.total_eval_tokens = 0
        self.total_eval_duration_ns = 0
        self.total_prompt_eval_duration_ns = 0

    def chat(self, *args: Any, **kwargs: Any) -> Any:
        if self._cancel.is_set():
            raise TurnCancelled()
        self.calls += 1
        result = self._inner.chat(*args, **kwargs)
        if kwargs.get("stream"):
            return _CancelAwareStream(result, self._cancel, self)
        eval_count = getattr(result, "eval_count", None)
        if eval_count:
            try:
                self.total_eval_tokens += int(eval_count)
            except (TypeError, ValueError):
                pass
        eval_duration = getattr(result, "eval_duration", None)
        if eval_duration:
            try:
                self.total_eval_duration_ns += max(0, int(eval_duration))
            except (TypeError, ValueError):
                pass
        prompt_duration = getattr(result, "prompt_eval_duration", None)
        if prompt_duration:
            try:
                self.total_prompt_eval_duration_ns += max(0, int(prompt_duration))
            except (TypeError, ValueError):
                pass
        if self._cancel.is_set():
            raise TurnCancelled()
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _looks_cut_off(text: str) -> bool:
    tail = (text or "").rstrip()
    if not tail:
        return False
    return tail[-1] not in ".!?\"')]}`"


# --------------------------------------------------------------------------- #
# Conversation / message store
# --------------------------------------------------------------------------- #


def _resolve_store_path(journal_file: Optional[str | os.PathLike[str]]) -> Path:
    if journal_file is not None:
        return Path(journal_file).expanduser().resolve().parent / "conversations.json"
    try:
        from shared.turn_journal import _TURN_EVENTS_FILE

        return Path(_TURN_EVENTS_FILE).resolve().parent / "conversations.json"
    except Exception:
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "YUKTEVA" / ".jarvis" / "conversations.json"
        return Path.home() / ".yukteva" / ".jarvis" / "conversations.json"


DELETED_BACKUP_LIMIT = 50
DELETED_BACKUP_MAX_AGE_DAYS = 30


def _prune_deleted_backups(
    backup_dir: Path,
    *,
    keep: Optional[int] = None,
    max_age_days: Optional[int] = None,
    now: Optional[float] = None,
) -> int:
    """Keep only the newest bounded set of conversation-deletion backups.

    Best effort: only direct ``*.json`` regular files are considered, so a
    failed stat/unlink never blocks conversation deletion.
    """
    try:
        if not backup_dir.is_dir():
            return 0
        raw_files = list(backup_dir.glob("*.json"))
    except OSError:
        return 0
    limit = max(1, DELETED_BACKUP_LIMIT if keep is None else int(keep))
    age_days = DELETED_BACKUP_MAX_AGE_DAYS if max_age_days is None else int(max_age_days)
    cutoff = (now if now is not None else time.time()) - max(0, age_days) * 86400
    entries: list[tuple[float, str, Path]] = []
    for path in raw_files:
        try:
            if path.is_symlink() or not path.is_file():
                continue
            entries.append((path.stat().st_mtime, path.name, path))
        except OSError:
            continue
    entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    removed = 0
    for index, (mtime, _name, path) in enumerate(entries):
        if index < limit and (age_days < 0 or mtime >= cutoff):
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    return removed


INFLIGHT_SAVE_INTERVAL_SECONDS = 0.5


class ConversationStore:
    """Atomic JSON conversation store beside the runtime journal.

    Full durable saves are reserved for conversation/user/terminal/approval
    mutations. High-frequency streaming updates are mirrored to a small
    inflight snapshot file so a crash still recovers partial replies, status
    and tool activity without rewriting the whole store for every update.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {"version": 1, "conversations": {}}
        self._generation = 0
        self._inflight: dict[str, dict[str, Any]] = {}
        self._inflight_dirty = False
        self._last_inflight_save = float("-inf")
        self._load()
        try:
            _prune_deleted_backups(self.path.parent / "deleted_conversations")
        except Exception:
            pass

    def _inflight_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.inflight")

    def _discard_inflight_locked(self) -> None:
        self._inflight = {}
        self._inflight_dirty = False
        try:
            self._inflight_path().unlink(missing_ok=True)
        except OSError:
            pass

    def _apply_inflight_locked(self) -> int:
        """Merge a matching-generation inflight snapshot into memory.

        Returns the number of streaming assistant messages it refreshed. A
        stale snapshot (from before a newer durable save) is simply removed.
        """
        path = self._inflight_path()
        try:
            if not path.is_file():
                return 0
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._discard_inflight_locked()
            return 0
        entries = raw.get("entries") if isinstance(raw, dict) else None
        if (
            not isinstance(raw, dict)
            or raw.get("generation") != self._generation
            or not isinstance(entries, dict)
        ):
            self._discard_inflight_locked()
            return 0
        applied = 0
        for conversation_id, snapshots in entries.items():
            if not isinstance(conversation_id, str) or not isinstance(snapshots, dict):
                continue
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                continue
            messages = conv.get("messages")
            if not isinstance(messages, list):
                continue
            for message_id, snapshot in snapshots.items():
                if not isinstance(message_id, str) or not isinstance(snapshot, dict):
                    continue
                if snapshot.get("status") != "streaming":
                    continue
                found = False
                for msg in messages:
                    if isinstance(msg, dict) and msg.get("id") == message_id:
                        if msg.get("status") == "streaming":
                            msg.clear()
                            msg.update(copy.deepcopy(snapshot))
                            applied += 1
                        found = True
                        break
                if not found:
                    messages.append(copy.deepcopy(snapshot))
                    applied += 1
        if applied == 0:
            self._discard_inflight_locked()
        return applied

    def _load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._discard_inflight_locked()
                return
            loaded = False
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                conversations = raw.get("conversations") if isinstance(raw, dict) else None
                if not isinstance(conversations, dict):
                    raise ValueError("conversations must be an object")
                generation = raw.get("generation") if isinstance(raw, dict) else None
                if (
                    isinstance(generation, bool)
                    or not isinstance(generation, int)
                    or generation < 0
                ):
                    generation = 0
                self._generation = generation
                self._data = {"version": 1, "conversations": conversations}
                loaded = True
            except Exception:
                # Keep the unreadable file for inspection and start clean rather
                # than crashing the whole runtime on startup.
                try:
                    backup = self.path.with_name(
                        f"{self.path.name}.corrupt-{int(time.time())}"
                    )
                    self.path.replace(backup)
                except OSError:
                    pass
                self._generation = 0
                self._data = {"version": 1, "conversations": {}}
            if not loaded:
                self._discard_inflight_locked()
                return
            self._apply_inflight_locked()
            if self._recover_interrupted_locked(self._data["conversations"]):
                # Persist the recovery so later reloads see the same state even
                # if this process is killed again before the next turn starts.
                try:
                    self._save_locked()
                except BackendUnavailable:
                    pass

    @staticmethod
    def _recover_interrupted_locked(
        conversations: dict[str, Any]
    ) -> bool:
        """Mark orphaned in-flight assistant messages from a dead process.

        A ``streaming`` message loaded from disk cannot belong to a live turn:
        this store instance is the only writer, so the previous runtime process
        must have stopped mid-turn.  Leaving it streaming would make the UI show
        a permanent spinner and block new messages in that conversation.
        """
        changed = False
        for conv in conversations.values():
            if not isinstance(conv, dict):
                continue
            for msg in conv.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                if msg.get("role") != "assistant" or msg.get("status") != "streaming":
                    continue
                msg["status"] = "error"
                msg["error"] = INTERRUPTED_REPLY_ERROR
                msg["status_text"] = None
                for call in msg.get("tool_calls") or []:
                    if isinstance(call, dict) and call.get("status") == "running":
                        call["status"] = "cancelled"
                        if not call.get("summary"):
                            call["summary"] = "Interrupted when the runtime stopped."
                ConversationStore._cancel_pending_approvals_locked(msg)
                changed = True
        return changed

    def _save_locked(self) -> None:
        temp: Optional[Path] = None
        next_generation = self._generation + 1
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(f"{self.path.name}.tmp-{uuid.uuid4().hex[:10]}")
            payload = json.dumps(
                {
                    "version": 1,
                    "generation": next_generation,
                    "conversations": self._data["conversations"],
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            with temp.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp, self.path)
            self._generation = next_generation
            self._discard_inflight_locked()
        except OSError as exc:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            raise BackendUnavailable(
                f"Could not persist conversations: {exc}", "store_error"
            ) from exc

    def _write_inflight_locked(self, now: Optional[float] = None) -> None:
        if not self._inflight_dirty:
            return
        self._last_inflight_save = time.monotonic() if now is None else now
        temp: Optional[Path] = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(
                f"{self.path.name}.inflight.tmp-{uuid.uuid4().hex[:10]}"
            )
            payload = json.dumps(
                {
                    "version": 1,
                    "generation": self._generation,
                    "entries": self._inflight,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            with temp.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
            os.replace(temp, self._inflight_path())
            self._inflight_dirty = False
        except OSError:
            # Inflight snapshots are an optimization for crash recovery, not
            # authoritative state; a failed write must not break the live turn.
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _snapshot_inflight_locked(
        self, conversation_id: str, msg: dict[str, Any]
    ) -> None:
        if msg.get("status") != "streaming":
            # Late updates against an already-terminal message keep their old
            # durable semantics instead of being treated as a streaming hint.
            self._save_locked()
            return
        self._inflight.setdefault(conversation_id, {})[
            str(msg.get("id") or "")
        ] = copy.deepcopy(msg)
        self._inflight_dirty = True
        now = time.monotonic()
        if now - self._last_inflight_save >= INFLIGHT_SAVE_INTERVAL_SECONDS:
            self._write_inflight_locked(now)

    def _public_conversation_locked(self, conv: dict[str, Any]) -> dict[str, Any]:
        """Metadata view (no message bodies): messages load via list_messages."""
        messages = [m for m in (conv.get("messages") or []) if isinstance(m, dict)]
        preview = ""
        for msg in reversed(messages):
            text = str(msg.get("content") or "").strip()
            if text:
                preview = " ".join(text.split())[:160]
                break
        return {
            "id": conv.get("id"),
            "title": conv.get("title") or "New conversation",
            "agent": conv.get("agent"),
            "created_at": conv.get("created_at") or 0,
            "updated_at": conv.get("updated_at") or 0,
            "preview": preview,
            "message_count": len(messages),
        }

    def list_conversations(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [
                self._public_conversation_locked(conv)
                for conv in self._data["conversations"].values()
                if isinstance(conv, dict)
            ]
        items.sort(key=lambda c: (c.get("updated_at") or 0, c.get("created_at") or 0), reverse=True)
        return items

    def get_conversation(self, conversation_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return None
            return self._public_conversation_locked(conv)

    def create_conversation(self, agent: str, title: str) -> dict[str, Any]:
        clean_title = (title or "New conversation").strip() or "New conversation"
        if len(clean_title) > MAX_TITLE_CHARS:
            clean_title = clean_title[:MAX_TITLE_CHARS].rstrip()
        now = _now_secs()
        conv = {
            "id": f"conv-{uuid.uuid4().hex[:16]}",
            "title": clean_title,
            "agent": agent,
            "messages": [],
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._data["conversations"][conv["id"]] = conv
            self._save_locked()
            return self._public_conversation_locked(conv)

    def list_messages(self, conversation_id: str) -> Optional[list[dict[str, Any]]]:
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return None
            return copy.deepcopy(conv.get("messages") or [])

    def rename_conversation(self, conversation_id: str, title: str) -> Optional[dict[str, Any]]:
        clean_title = (title or "New conversation").strip() or "New conversation"
        if len(clean_title) > MAX_TITLE_CHARS:
            clean_title = clean_title[:MAX_TITLE_CHARS].rstrip()
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return None
            previous_title = conv.get("title")
            conv["title"] = clean_title
            try:
                self._save_locked()
            except BackendUnavailable:
                conv["title"] = previous_title
                raise
            return self._public_conversation_locked(conv)

    @staticmethod
    def _portable_export_conversation(conv: dict[str, Any]) -> dict[str, Any]:
        """Strip ephemeral turn state so an export is safe to re-import."""
        messages: list[dict[str, Any]] = []
        for msg in conv.get("messages") or []:
            if not isinstance(msg, dict):
                continue
            content = str(msg.get("content") or "")
            raw_status = msg.get("status")
            if raw_status in ("done", "error", "stopped"):
                status = raw_status
            else:
                status = "done" if content.strip() else "error"
            item: dict[str, Any] = {
                "id": msg.get("id"),
                "role": msg.get("role")
                if msg.get("role") in ("user", "assistant", "system")
                else "user",
                "content": content,
                "status": status,
                "attachments": [
                    copy.deepcopy(attachment)
                    for attachment in (msg.get("attachments") or [])
                    if isinstance(attachment, dict)
                ],
                "created_at": msg.get("created_at"),
            }
            if isinstance(msg.get("usage"), dict) and msg["usage"]:
                item["usage"] = copy.deepcopy(msg["usage"])
            if status == "error":
                detail = msg.get("error")
                if isinstance(detail, str) and detail.strip():
                    item["error"] = detail.strip()[:500]
                elif raw_status not in ("done", "error", "stopped"):
                    item["error"] = "Exported while the reply was still streaming."
                else:
                    item["error"] = "The reply did not finish."
            messages.append(item)
        return {
            "id": conv.get("id"),
            "title": conv.get("title") or "New conversation",
            "agent": conv.get("agent"),
            "created_at": conv.get("created_at") or 0,
            "updated_at": conv.get("updated_at") or 0,
            "messages": messages,
        }

    def export_conversations(self) -> dict[str, Any]:
        """Portable display-history bundle (attachments stay metadata-only)."""
        with self._lock:
            conversations = [
                self._portable_export_conversation(conv)
                for conv in self._data["conversations"].values()
                if isinstance(conv, dict)
            ]
        conversations.sort(
            key=lambda conv: (conv.get("updated_at") or 0, conv.get("created_at") or 0),
            reverse=True,
        )
        return {
            "version": 1,
            "exported_at": int(time.time()),
            "conversations": conversations,
        }

    def import_conversations(self, conversations: list[dict[str, Any]]) -> dict[str, Any]:
        """Insert validated portable conversations with fresh ids."""
        imported: list[dict[str, Any]] = []
        added_ids: list[str] = []
        now = _now_secs()
        with self._lock:
            for index, entry in enumerate(conversations):
                conversation_id = f"conv-{uuid.uuid4().hex[:16]}"
                while conversation_id in self._data["conversations"]:
                    conversation_id = f"conv-{uuid.uuid4().hex[:16]}"
                created_at = entry.get("created_at")
                updated_at = entry.get("updated_at")
                messages: list[dict[str, Any]] = []
                for message_index, message in enumerate(entry.get("messages") or []):
                    if not isinstance(message, dict):
                        continue
                    created = message.get("created_at")
                    stored: dict[str, Any] = {
                        "id": f"msg-{uuid.uuid4().hex[:16]}",
                        "role": message["role"],
                        "content": message.get("content") or "",
                        "status": message.get("status") or "done",
                        "attachments": copy.deepcopy(message.get("attachments") or []),
                        "created_at": created if isinstance(created, (int, float)) else now + message_index,
                    }
                    usage = message.get("usage")
                    if isinstance(usage, dict) and usage:
                        stored["usage"] = copy.deepcopy(usage)
                    error = message.get("error")
                    if isinstance(error, str) and error:
                        stored["error"] = error
                    messages.append(stored)
                conv = {
                    "id": conversation_id,
                    "title": entry.get("title") or "New conversation",
                    "agent": entry["agent"],
                    "messages": messages,
                    "created_at": created_at if isinstance(created_at, (int, float)) else now + index,
                    "updated_at": updated_at if isinstance(updated_at, (int, float)) else now + index,
                }
                self._data["conversations"][conversation_id] = conv
                added_ids.append(conversation_id)
                imported.append(self._public_conversation_locked(conv))
            if added_ids:
                try:
                    self._save_locked()
                except BackendUnavailable:
                    for conversation_id in added_ids:
                        self._data["conversations"].pop(conversation_id, None)
                    raise
        return {"ok": True, "imported": len(imported), "conversations": imported}

    def delete_conversation(self, conversation_id: str) -> bool:
        """Remove a conversation after a best-effort recoverable backup."""
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return False
            backup_dir = self.path.parent / "deleted_conversations"
            try:
                backup_dir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                backup = backup_dir / f"{stamp}-{conversation_id}.json"
                backup.write_text(
                    json.dumps(conv, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except OSError:
                # A failed backup must not block deleting the conversation.
                pass
            try:
                _prune_deleted_backups(backup_dir)
            except Exception:
                pass
            del self._data["conversations"][conversation_id]
            try:
                self._save_locked()
            except BackendUnavailable:
                self._data["conversations"][conversation_id] = conv
                raise
            return True

    def referenced_attachment_ids(self) -> set[str]:
        """Stored attachment ids referenced by any saved conversation message."""
        with self._lock:
            referenced: set[str] = set()
            for conv in self._data["conversations"].values():
                if not isinstance(conv, dict):
                    continue
                for msg in conv.get("messages") or []:
                    if not isinstance(msg, dict):
                        continue
                    attachments = msg.get("attachments")
                    if not isinstance(attachments, list):
                        continue
                    for attachment in attachments:
                        if not isinstance(attachment, dict):
                            continue
                        ident = str(attachment.get("id") or "").strip()
                        if ident:
                            referenced.add(ident)
            return referenced

    def agent_history(self, conversation_id: str) -> list[dict[str, Any]]:
        """Completed user/assistant turns for model context, oldest first."""
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return []
            history: list[dict[str, Any]] = []
            for msg in conv.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                if msg.get("role") not in ("user", "assistant"):
                    continue
                if msg.get("status") != "done":
                    continue
                content = str(msg.get("content") or "")
                if not content.strip():
                    continue
                entry: dict[str, Any] = {"role": msg["role"], "content": content}
                if msg["role"] == "user":
                    attachments = msg.get("attachments")
                    if isinstance(attachments, list):
                        for attachment in attachments:
                            if (
                                isinstance(attachment, dict)
                                and attachment.get("kind") == "image"
                                and attachment.get("id")
                            ):
                                entry["image"] = str(attachment["id"])
                                entry["image_name"] = str(
                                    attachment.get("name") or attachment["id"]
                                )
                                break
                history.append(entry)
            return history

    def _find_conversation_locked(self, conversation_id: str) -> dict[str, Any]:
        conv = self._data["conversations"].get(conversation_id)
        if not isinstance(conv, dict):
            raise BackendUnavailable(
                f"Conversation {conversation_id!r} was not found", "conversation_not_found"
            )
        return conv

    def _ensure_assistant_locked(
        self, conversation_id: str, message_id: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        conv = self._find_conversation_locked(conversation_id)
        messages = conv.setdefault("messages", [])
        for msg in messages:
            if isinstance(msg, dict) and msg.get("id") == message_id:
                msg.setdefault("tool_calls", [])
                msg.setdefault("approvals", [])
                msg.setdefault("status_text", None)
                msg.setdefault("error", None)
                return conv, msg
        now = _now_secs()
        message = {
            "id": message_id,
            "role": "assistant",
            "content": "",
            "status": "streaming",
            "attachments": [],
            "created_at": now,
            "tool_calls": [],
            "approvals": [],
            "status_text": None,
            "error": None,
        }
        messages.append(message)
        return conv, message

    @staticmethod
    def _cancel_pending_approvals_locked(msg: dict[str, Any]) -> None:
        approvals = msg.get("approvals")
        if not isinstance(approvals, list):
            return
        for approval in approvals:
            if isinstance(approval, dict) and approval.get("status") == "pending":
                approval["status"] = "cancelled"
                approval.pop("submitting", None)
                approval.pop("error", None)

    def append_user_message(
        self,
        conversation_id: str,
        message_id: str,
        text: str,
        attachments: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        now = _now_secs()
        stored_attachments: list[dict[str, str]] = []
        for item in attachments or []:
            if not isinstance(item, dict):
                continue
            attachment_id = str(item.get("id") or "").strip()
            if not attachment_id:
                continue
            stored_attachments.append(
                {
                    "id": attachment_id,
                    "kind": str(item.get("kind") or "image"),
                    "name": str(item.get("name") or attachment_id),
                }
            )
        message = {
            "id": message_id,
            "role": "user",
            "content": text,
            "status": "done",
            "attachments": stored_attachments,
            "created_at": now,
        }
        with self._lock:
            conv = self._find_conversation_locked(conversation_id)
            messages = conv.setdefault("messages", [])
            if not any(m.get("id") == message_id for m in messages if isinstance(m, dict)):
                messages.append(message)
            if str(conv.get("title") or "").strip() in ("", "New conversation"):
                title = " ".join(text.split())[:60].strip() or "New conversation"
                conv["title"] = title[:MAX_TITLE_CHARS]
            conv["updated_at"] = now
            self._save_locked()
            return copy.deepcopy(message)

    def start_assistant_message(
        self, conversation_id: str, message_id: str, turn_id: Optional[str] = None
    ) -> dict[str, Any]:
        """Create (or reset) the streaming assistant bubble for a turn."""
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            msg["role"] = "assistant"
            msg["content"] = ""
            msg["status"] = "streaming"
            msg["status_text"] = None
            msg["error"] = None
            msg["tool_calls"] = []
            msg["approvals"] = []
            msg.pop("usage", None)
            if turn_id:
                msg["turn_id"] = turn_id
            conv["updated_at"] = _now_secs()
            self._save_locked()
            return copy.deepcopy(msg)

    def record_delta(self, conversation_id: str, message_id: str, text: str) -> None:
        if not text:
            return
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            if msg.get("status") != "streaming":
                return
            msg["content"] = str(msg.get("content") or "") + text
            conv["updated_at"] = _now_secs()
            # Token deltas arrive at ~12 Hz; keep live in-memory history exact
            # and mirror only a throttled inflight snapshot. Terminal/approval
            # events perform a full durable save.
            self._snapshot_inflight_locked(conversation_id, msg)

    def record_status(self, conversation_id: str, message_id: str, text: str) -> None:
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            if msg.get("status") != "streaming":
                return
            msg["status_text"] = text or None
            conv["updated_at"] = _now_secs()
            self._snapshot_inflight_locked(conversation_id, msg)

    def record_tool_call(
        self,
        conversation_id: str,
        message_id: str,
        call_id: str,
        name: str,
        args: dict[str, Any],
        status: str = "running",
    ) -> None:
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            calls = msg.setdefault("tool_calls", [])
            existing = next(
                (
                    call
                    for call in calls
                    if isinstance(call, dict) and call.get("call_id") == call_id
                ),
                None,
            )
            if existing is not None:
                existing["name"] = name or existing.get("name", "")
                existing["args"] = dict(args or {})
                existing["status"] = status
            else:
                calls.append(
                    {
                        "call_id": call_id,
                        "name": name,
                        "args": dict(args or {}),
                        "status": status,
                        "summary": None,
                    }
                )
            conv["updated_at"] = _now_secs()
            self._snapshot_inflight_locked(conversation_id, msg)

    def record_tool_result(
        self,
        conversation_id: str,
        message_id: str,
        call_id: str,
        name: str,
        status: str,
        summary: str,
    ) -> None:
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            calls = msg.setdefault("tool_calls", [])
            existing = next(
                (
                    call
                    for call in calls
                    if isinstance(call, dict) and call.get("call_id") == call_id
                ),
                None,
            )
            if existing is not None:
                existing["name"] = name or existing.get("name", "")
                existing["status"] = status
                if summary:
                    existing["summary"] = summary
            else:
                calls.append(
                    {
                        "call_id": call_id,
                        "name": name,
                        "args": {},
                        "status": status,
                        "summary": summary or None,
                    }
                )
            conv["updated_at"] = _now_secs()
            self._snapshot_inflight_locked(conversation_id, msg)

    def record_approval_request(
        self,
        conversation_id: str,
        message_id: str,
        approval_id: str,
        *,
        call_id: Optional[str],
        command: str,
        risk: str,
        expires_at: Optional[str],
    ) -> None:
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            approvals = msg.setdefault("approvals", [])
            existing = next(
                (
                    approval
                    for approval in approvals
                    if isinstance(approval, dict)
                    and approval.get("approval_id") == approval_id
                ),
                None,
            )
            if existing is not None:
                existing["call_id"] = call_id
                existing["command"] = command
                existing["risk"] = risk
                existing["expires_at"] = expires_at
            else:
                approvals.append(
                    {
                        "approval_id": approval_id,
                        "call_id": call_id,
                        "command": command,
                        "risk": risk,
                        "expires_at": expires_at,
                        "status": "pending",
                    }
                )
            conv["updated_at"] = _now_secs()
            self._save_locked()

    def record_approval_resolved(
        self,
        conversation_id: str,
        message_id: str,
        approval_id: str,
        decision: str,
    ) -> None:
        status = decision
        if status == "canceled":
            status = "cancelled"
        if status not in {"allow", "deny", "cancelled", "expired"}:
            status = "deny"
        with self._lock:
            conv = self._find_conversation_locked(conversation_id)
            changed = False
            for msg in conv.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                approvals = msg.get("approvals")
                if not isinstance(approvals, list):
                    continue
                for approval in approvals:
                    if (
                        isinstance(approval, dict)
                        and approval.get("approval_id") == approval_id
                    ):
                        approval["status"] = status
                        approval.pop("submitting", None)
                        approval.pop("error", None)
                        changed = True
            if changed:
                conv["updated_at"] = _now_secs()
                self._save_locked()

    def finish_assistant_done(
        self,
        conversation_id: str,
        message_id: str,
        reply: str,
        *,
        usage: Optional[dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            msg["content"] = reply
            msg["status"] = "done"
            msg["status_text"] = None
            msg["error"] = None
            if isinstance(usage, dict) and usage:
                msg["usage"] = dict(usage)
            else:
                msg.pop("usage", None)
            self._cancel_pending_approvals_locked(msg)
            conv["updated_at"] = _now_secs()
            self._save_locked()

    def finish_assistant_error(
        self,
        conversation_id: str,
        message_id: str,
        content: str = "",
        *,
        status: str = "error",
    ) -> None:
        """Terminal error: keep any partial reply in ``content`` and the failure
        detail in ``error`` so reloads render both distinctly."""
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            error_text = str(content or "").strip()
            msg["error"] = error_text or None
            msg["status"] = status
            msg["status_text"] = None
            self._cancel_pending_approvals_locked(msg)
            conv["updated_at"] = _now_secs()
            self._save_locked()

    def finish_assistant_stopped(
        self,
        conversation_id: str,
        message_id: str,
        *,
        reason: str = "user_cancelled",
    ) -> None:
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            msg["status"] = "stopped"
            msg["error"] = None
            msg["status_text"] = (
                "Stopped by user." if reason == "user_cancelled" else "Cancelled before finishing."
            )
            self._cancel_pending_approvals_locked(msg)
            conv["updated_at"] = _now_secs()
            self._save_locked()

    def finish_assistant_uncertain(
        self,
        conversation_id: str,
        message_id: str,
        detail: str = "uncertain outcome",
    ) -> None:
        with self._lock:
            conv, msg = self._ensure_assistant_locked(conversation_id, message_id)
            warning = f"Uncertain outcome: {detail}. Review what happened before retrying."
            msg["error"] = warning
            msg["status"] = "error"
            msg["status_text"] = None
            self._cancel_pending_approvals_locked(msg)
            conv["updated_at"] = _now_secs()
            self._save_locked()


class _RecordingRequest:
    """TurnRequest proxy that mirrors streamed activity into display history.

    The turn journal stays authoritative for transport/replay; this proxy keeps
    ``conversations.json`` close enough to the journal that reloading a
    conversation (or reopening after cancel/error) shows the same partial reply,
    status text and tool activity. Approval events are mirrored through
    ``AgentsBackend.observe_turn_event`` because the service owns their ids.
    """

    def __init__(self, inner: Any, store: ConversationStore) -> None:
        self._inner = inner
        self._store = store
        self.conversation_id = inner.conversation_id
        self.turn_id = inner.turn_id
        self.assistant_message_id = inner.assistant_message_id
        self.text = inner.text
        self.agent = inner.agent
        self.agent_id = getattr(inner, "agent_id", str(inner.agent).lower())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def cancel_event(self) -> Any:
        return self._inner.cancel_event

    @property
    def cancelled(self) -> bool:
        return bool(self._inner.cancelled)

    def is_cancelled(self) -> bool:
        return bool(self._inner.is_cancelled())

    def emit_delta(self, text: str) -> None:
        if not text:
            return
        self._inner.emit_delta(text)
        self._store.record_delta(
            self.conversation_id, self.assistant_message_id, text
        )

    def emit_status(self, text: str) -> None:
        if not text:
            return
        self._inner.emit_status(text)
        self._store.record_status(
            self.conversation_id, self.assistant_message_id, text
        )

    def emit_tool_call(
        self,
        call_id: str,
        name: str,
        args: Optional[dict[str, Any]] = None,
        status: str = "running",
    ) -> None:
        self._inner.emit_tool_call(call_id, name, args or {}, status)
        self._store.record_tool_call(
            self.conversation_id,
            self.assistant_message_id,
            call_id,
            name,
            args or {},
            status,
        )

    def emit_tool_result(
        self,
        call_id: str,
        name: str,
        status: str,
        summary: str,
    ) -> None:
        self._inner.emit_tool_result(call_id, name, status, summary)
        self._store.record_tool_result(
            self.conversation_id,
            self.assistant_message_id,
            call_id,
            name,
            status,
            summary,
        )

    def request_approval(
        self,
        command: str,
        *,
        call_id: Optional[str] = None,
        risk: str = "medium",
        timeout: float = 120.0,
    ) -> bool:
        return bool(
            self._inner.request_approval(
                command, call_id=call_id, risk=risk, timeout=timeout
            )
        )


# --------------------------------------------------------------------------- #
# Agent loading (lazy; paths and writable data dirs configured once)
# --------------------------------------------------------------------------- #


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _ensure_agent_paths() -> None:
    root = _repo_root()
    wanted = [root, root / "shared", root / "NALA", root / "PARTH"]
    for path in reversed(wanted):
        text = str(path)
        if path.is_dir() and text not in sys.path:
            sys.path.insert(0, text)


def _load_parth() -> Any:
    global _PARTH_MOD
    with _IMPORT_LOCK:
        if _PARTH_MOD is not None:
            return _PARTH_MOD
        if "PARTH" in _IMPORT_ERRORS:
            raise BackendUnavailable(
                f"PARTH could not be loaded: {_IMPORT_ERRORS['PARTH']}", "import_failed"
            )
        _ensure_agent_paths()
        os.environ.setdefault("PARTH_NO_TTS", "1")
        os.environ.setdefault("PARTH_NO_PREWARM", "1")
        try:
            import PARTH as parth_mod  # type: ignore  # noqa: PLC0415
        except Exception as exc:  # pragma: no cover - depends on bundle state
            _IMPORT_ERRORS["PARTH"] = f"{type(exc).__name__}: {exc}"
            raise BackendUnavailable(
                f"PARTH could not be loaded: {_IMPORT_ERRORS['PARTH']}", "import_failed"
            ) from exc
        _PARTH_MOD = parth_mod
        return _PARTH_MOD


def _load_nala() -> Any:
    global _NALA_MOD
    with _IMPORT_LOCK:
        if _NALA_MOD is not None:
            return _NALA_MOD
        if "NALA" in _IMPORT_ERRORS:
            raise BackendUnavailable(
                f"NALA could not be loaded: {_IMPORT_ERRORS['NALA']}", "import_failed"
            )
        _ensure_agent_paths()
        try:
            import NALA as nala_mod  # type: ignore  # noqa: PLC0415
        except Exception as exc:  # pragma: no cover - depends on bundle state
            _IMPORT_ERRORS["NALA"] = f"{type(exc).__name__}: {exc}"
            raise BackendUnavailable(
                f"NALA could not be loaded: {_IMPORT_ERRORS['NALA']}", "import_failed"
            ) from exc
        _NALA_MOD = nala_mod
        return _NALA_MOD


def _seed_file(target: Path, source: Path) -> None:
    try:
        if not target.exists() and source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    except OSError:
        pass


def _configure_parth_dirs(P: Any, data_root: Path) -> None:
    base = data_root / "parth"
    jarvis = base / ".jarvis"
    for path in (base, jarvis, jarvis / "chats", jarvis / "study", jarvis / "uploads"):
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    P.DATA_DIR = jarvis
    P.CHATS_DIR = jarvis / "chats"
    P.STUDY_DIR = jarvis / "study"
    P.UPLOADS_DIR = jarvis / "uploads"
    P.BACKUP_DIR = base / ".jarvis_backups"
    P.MEMORY_JSON = jarvis / "memory.json"
    P.DOCS_DB = jarvis / "docs.db"
    P.MEMORY_FILE = base / "memory.md"
    P.LOG_FILE = base / "jarvis_log.txt"
    try:
        _seed_file(P.MEMORY_FILE, Path(P.BASE_DIR) / "memory.md")
    except Exception:
        pass


def _configure_nala_dirs(N: Any, data_root: Path) -> None:
    base = data_root / "nala"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        N.MEMORY_FILE = base / "memory.md"
        N.LOG_FILE = base / "jarvis_log.txt"
        _seed_file(N.MEMORY_FILE, Path(N.BASE_DIR) / "memory.md")
    except Exception:
        pass


def _workspace_root() -> Path:
    raw = os.environ.get("YUKTEVA_WORKSPACE", "").strip()
    if raw:
        try:
            path = Path(raw).expanduser()
            path.mkdir(parents=True, exist_ok=True)
            return path.resolve()
        except OSError:
            pass
    return Path.home()


def _parth_model(P: Any) -> str:
    return (
        os.environ.get("YUKTEVA_PARTH_MODEL", "").strip()
        or str(P.state.get("model") or P.MODEL)
    )


def _nala_model(N: Any) -> str:
    return (
        os.environ.get("YUKTEVA_NALA_MODEL", "").strip()
        or str(N.state.get("model") or N.MODEL)
    )


def _estimate_prompt_tokens(messages: Any) -> int:
    """Rough character-based prompt estimate when Ollama reports no counts."""
    total = 0
    if not isinstance(messages, list):
        return 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            try:
                content = json.dumps(content, default=str)
            except (TypeError, ValueError):
                content = str(content)
        total += len(content) // 3 + 4
    return total


def _effective_context_limit(agent: Any) -> int:
    getter = getattr(agent, "effective_ctx", None)
    if callable(getter):
        try:
            limit = int(getter() or 0)
        except Exception:
            limit = 0
        if limit > 0:
            return limit
    state = getattr(agent, "state", {}) or {}
    try:
        limit = int(state.get("ctx") or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit > 0:
        return limit
    try:
        return int(getattr(agent, "NUM_CTX", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _build_usage(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    context_limit: int,
    estimated: bool,
    model: str,
    eval_duration_ms: Optional[float] = None,
    prompt_eval_duration_ms: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    try:
        prompt = max(0, int(prompt_tokens or 0))
        completion = max(0, int(completion_tokens or 0))
        limit = max(0, int(context_limit or 0))
    except (TypeError, ValueError):
        return None
    if limit <= 0:
        return None
    usage: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "context_limit": limit,
        "remaining_tokens": max(0, limit - prompt),
        "percent": round(min(100.0, prompt * 100.0 / limit), 1),
        "estimated": bool(estimated),
        "model": str(model or ""),
    }
    if eval_duration_ms is not None:
        try:
            eval_ms = max(0.0, float(eval_duration_ms))
        except (TypeError, ValueError):
            eval_ms = 0.0
        if eval_ms > 0:
            usage["eval_duration_ms"] = int(round(eval_ms))
            if completion > 0:
                usage["tokens_per_second"] = round(completion / (eval_ms / 1000.0), 1)
    if prompt_eval_duration_ms is not None:
        try:
            prompt_ms = max(0.0, float(prompt_eval_duration_ms))
        except (TypeError, ValueError):
            prompt_ms = 0.0
        if prompt_ms > 0:
            usage["prompt_eval_duration_ms"] = int(round(prompt_ms))
    return usage


# --------------------------------------------------------------------------- #
# AgentsBackend
# --------------------------------------------------------------------------- #

_DEFAULT_PREFS: dict[str, Any] = {
    "model": None,
    "tools": True,
    "think": False,
    "think_ok": True,
    "study": None,
}


def _normalise_prefs(raw: Any) -> dict[str, Any]:
    prefs = dict(_DEFAULT_PREFS)
    if not isinstance(raw, dict):
        return prefs
    model = raw.get("model")
    if isinstance(model, str) and model.strip():
        prefs["model"] = model.strip()
    if isinstance(raw.get("tools"), bool):
        prefs["tools"] = raw["tools"]
    if isinstance(raw.get("think"), bool):
        prefs["think"] = raw["think"]
    if isinstance(raw.get("think_ok"), bool):
        prefs["think_ok"] = raw["think_ok"]
    study = raw.get("study")
    if isinstance(study, dict) and isinstance(study.get("slug"), str) and study["slug"].strip():
        try:
            current = max(0, int(study.get("current", 0) or 0))
        except (TypeError, ValueError):
            current = 0
        prefs["study"] = {
            "slug": study["slug"].strip(),
            "current": current,
            "mode": str(study.get("mode") or "learn"),
        }
    return prefs


class AgentsBackend(RuntimeBackend):
    """RuntimeBackend backed by the real PARTH and NALA agents."""

    def __init__(
        self,
        journal_file: Optional[str | os.PathLike[str]] = None,
        *,
        store_path: Optional[str | os.PathLike[str]] = None,
        data_dir: Optional[str | os.PathLike[str]] = None,
        runners: Optional[dict[str, Callable[[TurnRequest, list[dict[str, str]]], TurnResult]]] = None,
    ) -> None:
        resolved_store = (
            Path(store_path) if store_path is not None else _resolve_store_path(journal_file)
        )
        self.store = ConversationStore(resolved_store)
        self._data_dir = (
            Path(data_dir) if data_dir is not None else resolved_store.parent / "agents"
        )
        self._runners = {k.lower(): v for k, v in (runners or {}).items()}
        self._configured = {"PARTH": False, "NALA": False}
        self._prefs_lock = threading.RLock()
        self._prefs_path = self._data_dir / "desktop_settings.json"
        self._prefs = self._load_prefs()
        self._last_upload_prune = 0.0
        self._prune_uploads_lazy(force=True)

    # -- persisted desktop preferences (model, tools/think, active study) -- #

    def _load_prefs(self) -> dict[str, Any]:
        try:
            if not self._prefs_path.is_file():
                return dict(_DEFAULT_PREFS)
            raw = json.loads(self._prefs_path.read_text(encoding="utf-8"))
        except Exception:
            return dict(_DEFAULT_PREFS)
        return _normalise_prefs(raw)

    def _save_prefs_locked(self) -> None:
        temp: Optional[Path] = None
        try:
            self._prefs_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self._prefs_path.with_name(
                f"{self._prefs_path.name}.tmp-{uuid.uuid4().hex[:10]}"
            )
            payload = json.dumps(self._prefs, ensure_ascii=False, separators=(",", ":"))
            with temp.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp, self._prefs_path)
        except OSError as exc:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            raise BackendUnavailable(
                f"Could not persist settings: {exc}", "store_error"
            ) from exc

    def _update_prefs_locked(self, **changes: Any) -> None:
        self._prefs.update(changes)
        self._save_prefs_locked()

    def _prefs_snapshot(self) -> dict[str, Any]:
        with self._prefs_lock:
            return copy.deepcopy(self._prefs)

    def _uploads_dir(self) -> Path:
        return self._data_dir / "parth" / ".jarvis" / "uploads"

    def _configure_parth_locked(self, P: Any) -> None:
        if not self._configured["PARTH"]:
            _configure_parth_dirs(P, self._data_dir)
            self._configured["PARTH"] = True

    def _effective_parth_model(self, P: Any) -> str:
        configured = self._prefs.get("model")
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
        return _parth_model(P)

    def _sync_parth_prefs_after_turn(self, P: Any) -> None:
        """Persist PARTH mutations (think probe result, study position) after a turn."""
        try:
            with self._prefs_lock:
                changes: dict[str, Any] = {}
                think_ok = bool(P.state.get("think_ok", True))
                if think_ok != bool(self._prefs.get("think_ok", True)):
                    changes["think_ok"] = think_ok
                study = P.state.get("study")
                if isinstance(study, dict) and study.get("slug"):
                    try:
                        current = max(0, int(study.get("current", 0) or 0))
                    except (TypeError, ValueError):
                        current = 0
                    normalised = {
                        "slug": str(study["slug"]),
                        "current": current,
                        "mode": str(study.get("mode") or "learn"),
                    }
                    if normalised != self._prefs.get("study"):
                        changes["study"] = normalised
                elif study is None and self._prefs.get("study") is not None:
                    changes["study"] = None
                if changes:
                    self._update_prefs_locked(**changes)
        except Exception:
            pass

    # -- availability --------------------------------------------------- #

    def warm_up(self) -> None:
        """Import both agents ahead of the first health probe.

        ``create_server`` calls this for the bundled backend before the ready
        line is printed so the supervisor's short health timeout never lands
        on a cold Python import.  Import failures are recorded and reported
        honestly by :meth:`agent_status` instead of raising.
        """
        self.agent_status()

    def agent_status(self) -> dict[str, dict[str, Any]]:
        status: dict[str, dict[str, Any]] = {}
        for journal_agent in JOURNAL_AGENTS:
            api_agent = journal_agent.lower()
            if api_agent in self._runners:
                status[journal_agent] = {
                    "available": True,
                    "reason": "ready",
                    "model": os.environ.get(f"YUKTEVA_{journal_agent}_MODEL", "test-runner"),
                }
                continue
            try:
                if journal_agent == "PARTH":
                    P = _load_parth()
                    status[journal_agent] = {
                        "available": True,
                        "reason": "ready",
                        "model": self._effective_parth_model(P),
                    }
                else:
                    N = _load_nala()
                    status[journal_agent] = {
                        "available": True,
                        "reason": "ready",
                        "model": _nala_model(N),
                    }
            except BackendUnavailable as exc:
                status[journal_agent] = {
                    "available": False,
                    "reason": exc.reason,
                    "detail": _short(exc.message, 200),
                }
            except Exception as exc:  # pragma: no cover - defensive
                status[journal_agent] = {
                    "available": False,
                    "reason": "import_failed",
                    "detail": _short(f"{type(exc).__name__}: {exc}", 200),
                }
        return status

    # -- conversations -------------------------------------------------- #

    def list_conversations(self) -> list[dict[str, Any]]:
        return self.store.list_conversations()

    def get_conversation(self, conversation_id: str) -> Optional[dict[str, Any]]:
        return self.store.get_conversation(conversation_id)

    def create_conversation(self, agent: str, title: str) -> dict[str, Any]:
        return self.store.create_conversation(agent, title)

    def rename_conversation(
        self, conversation_id: str, title: str
    ) -> Optional[dict[str, Any]]:
        return self.store.rename_conversation(conversation_id, title)

    def export_conversations(self) -> dict[str, Any]:
        return self.store.export_conversations()

    def import_conversations(self, conversations: list[dict[str, Any]]) -> dict[str, Any]:
        return self.store.import_conversations(conversations)

    def list_messages(self, conversation_id: str) -> Optional[list[dict[str, Any]]]:
        return self.store.list_messages(conversation_id)

    def delete_conversation(self, conversation_id: str) -> bool:
        return self.store.delete_conversation(conversation_id)

    # -- additive legacy-parity surface ---------------------------------- #

    def save_attachment(self, blob: bytes, name: str) -> dict[str, Any]:
        self._prune_uploads_lazy()
        return save_image(self._uploads_dir(), blob, name)

    def prune_uploads(
        self, *, days: int = UPLOAD_RETENTION_DAYS, now: Optional[float] = None
    ) -> int:
        """Clean old unreferenced uploads from the desktop PARTH uploads dir."""
        try:
            referenced = self.store.referenced_attachment_ids()
            return prune_upload_files(
                self._uploads_dir(), referenced, days=days, now=now
            )
        except Exception:
            return 0

    def _prune_uploads_lazy(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_upload_prune < UPLOAD_PRUNE_INTERVAL_SECONDS:
            return
        self._last_upload_prune = now
        try:
            self.prune_uploads()
        except Exception:
            pass

    def get_attachment(self, attachment_id: str) -> Optional[bytes]:
        data = load_image(self._uploads_dir(), attachment_id)
        return data or None

    def attachment_exists(self, attachment_id: str) -> bool:
        raw = safe_attachment_name(attachment_id)
        if not raw:
            return False
        try:
            path = self._uploads_dir() / raw
            return path.is_file() and path.stat().st_size <= MAX_IMAGE_BYTES
        except OSError:
            return False

    def study_state(self) -> dict[str, Any]:
        with _SESSION_LOCK:
            P = _load_parth()
            self._configure_parth_locked(P)
            P.state["cwd"] = _workspace_root()
            active = self._prefs_snapshot().get("study")
            study = copy.deepcopy(active)
            subjects = P.study_list()
            if isinstance(subjects, list):
                now = time.time()
                due_total = 0
                for row in subjects:
                    if not isinstance(row, dict):
                        continue
                    due = 0
                    try:
                        subject = P.study_load(row.get("slug"))
                        if subject:
                            due = len(P._study_due(subject, now))
                    except Exception:
                        due = 0
                    row["due"] = due
                    due_total += due
            else:
                due_total = 0
            status = P.study_status(study)
            if active and study and study.get("current") != active.get("current"):
                with self._prefs_lock:
                    self._update_prefs_locked(study=study)
                active = study
            return {
                "subjects": subjects if isinstance(subjects, list) else [],
                "active": active,
                "status": status,
                "due_total": due_total,
            }

    def study_action(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
        with _SESSION_LOCK:
            P = _load_parth()
            self._configure_parth_locked(P)
            P.state["cwd"] = _workspace_root()
            active = copy.deepcopy(self._prefs_snapshot().get("study"))

            def status_for(study: Any) -> str:
                return str(P.study_status(copy.deepcopy(study)))

            if action == "start":
                path = payload.get("path") or ""
                exam = payload.get("exam")
                if not isinstance(path, str) or (exam is not None and not isinstance(exam, str)):
                    raise ProtocolError(
                        400, "invalid_request", "path and exam must be strings", {"field": "path"}
                    )
                subject, msg = P.study_start(path.strip(), (exam or "").strip() or None)
                if subject:
                    active = {"slug": subject["slug"], "current": 0, "mode": "learn"}
                    with self._prefs_lock:
                        self._update_prefs_locked(study=active)
                return {
                    "ok": bool(subject),
                    "message": msg,
                    "status": status_for(active),
                    "active": active,
                }

            if action == "exam":
                exam = payload.get("exam") or ""
                if not isinstance(exam, str):
                    raise ProtocolError(
                        400, "invalid_request", "exam must be a string", {"field": "exam"}
                    )
                msg = P.set_study_exam((active or {}).get("slug"), exam)
                return {
                    "ok": True,
                    "message": msg,
                    "status": status_for(active),
                    "active": active,
                }

            if action == "open":
                slug = payload.get("slug") or ""
                if not isinstance(slug, str):
                    raise ProtocolError(
                        400, "invalid_request", "slug must be a string", {"field": "slug"}
                    )
                slug = slug.strip()
                subject = P.study_load(slug) if slug else None
                if not subject and slug:
                    matches = [
                        row
                        for row in P.study_list()
                        if row["slug"].startswith(slug) or slug.lower() in row["title"].lower()
                    ]
                    subject = P.study_load(matches[0]["slug"]) if matches else None
                if subject:
                    active = {"slug": subject["slug"], "current": 0, "mode": "learn"}
                    with self._prefs_lock:
                        self._update_prefs_locked(study=active)
                return {
                    "ok": bool(subject),
                    "message": f"Opened {subject['title']}" if subject else f"No subject '{slug}'.",
                    "status": status_for(active),
                    "active": active,
                }

            if action == "next":
                study = copy.deepcopy(active)
                msg = P.study_next(study)
                if active is not None:
                    active = study
                    with self._prefs_lock:
                        self._update_prefs_locked(study=active)
                return {
                    "ok": True,
                    "message": msg,
                    "status": status_for(active),
                    "active": active,
                }

            if action == "review":
                study = copy.deepcopy(active)
                msg = P.study_review(study)
                if active is not None:
                    active = study
                    with self._prefs_lock:
                        self._update_prefs_locked(study=active)
                return {
                    "ok": True,
                    "message": msg,
                    "status": status_for(active),
                    "active": active,
                }

            if action == "checklist":
                subject = (
                    P.study_load(active.get("slug"))
                    if isinstance(active, dict) and active.get("slug")
                    else None
                )
                return {
                    "ok": True,
                    "message": P.study_checklist(subject) if subject else "No active subject.",
                    "status": status_for(active),
                    "active": active,
                }

            if action == "grade":
                result = payload.get("result") or "partial"
                note = payload.get("note") or ""
                if not isinstance(result, str) or not isinstance(note, str):
                    raise ProtocolError(
                        400,
                        "invalid_request",
                        "result and note must be strings",
                        {"field": "result"},
                    )
                study = copy.deepcopy(active)
                msg = P.study_grade_current(study, result, note)
                if active is not None:
                    active = study
                    with self._prefs_lock:
                        self._update_prefs_locked(study=active)
                return {
                    "ok": True,
                    "message": msg,
                    "status": status_for(active),
                    "active": active,
                }

            if action == "off":
                with self._prefs_lock:
                    self._update_prefs_locked(study=None)
                return {
                    "ok": True,
                    "message": "Study mode off.",
                    "status": "Study mode off.",
                    "active": None,
                }

            raise ProtocolError(404, "not_found", "Unknown study action")

    def list_models(self) -> dict[str, Any]:
        P = _load_parth()
        with _SESSION_LOCK:
            self._configure_parth_locked(P)
            current = self._effective_parth_model(P)
        models = P.list_models()
        return {
            "ok": True,
            "models": models if isinstance(models, list) else [],
            "current": current,
        }

    def set_model(self, model: str) -> dict[str, Any]:
        if not isinstance(model, str) or not model.strip():
            raise ProtocolError(
                400, "invalid_request", "model must be a non-empty string", {"field": "model"}
            )
        model = model.strip()
        P = _load_parth()
        with _SESSION_LOCK:
            self._configure_parth_locked(P)
        models = P.list_models()
        installed = {
            str(row.get("name"))
            for row in (models if isinstance(models, list) else [])
            if isinstance(row, dict) and row.get("name")
        }
        if model not in installed:
            raise ProtocolError(
                400, "model_not_installed", "that model is not installed", {"field": "model"}
            )
        with self._prefs_lock:
            self._update_prefs_locked(model=model, think_ok=True)
        return {"ok": True, "model": model, "current": model}

    def unload_model(self) -> dict[str, Any]:
        with _SESSION_LOCK:
            P = _load_parth()
            self._configure_parth_locked(P)
            model = self._effective_parth_model(P)
            P.state["model"] = model
            try:
                message = P.unload_model()
            except Exception as exc:
                message = f"Could not unload: {exc}"
            return {"ok": True, "pending": False, "message": str(message)}

    def get_settings(self) -> dict[str, Any]:
        prefs = self._prefs_snapshot()
        return {
            "ok": True,
            "tools": bool(prefs.get("tools", True)),
            "think": bool(prefs.get("think", False)),
            "model": prefs.get("model"),
        }

    def update_settings(
        self,
        *,
        tools: Optional[bool] = None,
        think: Optional[bool] = None,
    ) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        if tools is not None:
            if not isinstance(tools, bool):
                raise ProtocolError(
                    400, "invalid_request", "tools must be a boolean", {"field": "tools"}
                )
            changes["tools"] = tools
        if think is not None:
            if not isinstance(think, bool):
                raise ProtocolError(
                    400, "invalid_request", "think must be a boolean", {"field": "think"}
                )
            changes["think"] = think
            if think:
                changes["think_ok"] = True
        with self._prefs_lock:
            if changes:
                self._update_prefs_locked(**changes)
            prefs = copy.deepcopy(self._prefs)
        return {
            "ok": True,
            "tools": bool(prefs.get("tools", True)),
            "think": bool(prefs.get("think", False)),
            "model": prefs.get("model"),
        }

    # -- history mirror (called by RuntimeService for service-owned ids) -- #

    def observe_turn_event(
        self,
        conversation_id: str,
        turn_id: Optional[str],
        assistant_message_id: str,
        event_type: str,
        data: dict[str, Any],
    ) -> None:
        """Mirror approval lifecycle events (whose ids the service owns)."""
        if not isinstance(data, dict):
            return
        if event_type == "turn.confirm":
            approval_id = str(data.get("id") or data.get("approval_id") or "")
            if not approval_id:
                return
            self.store.record_approval_request(
                conversation_id,
                assistant_message_id,
                approval_id,
                call_id=data.get("call_id") if isinstance(data.get("call_id"), str) else None,
                command=str(data.get("prompt") or data.get("command") or ""),
                risk=str(data.get("risk") or "medium"),
                expires_at=(
                    str(data["expires_at"])
                    if data.get("expires_at") is not None
                    else None
                ),
            )
        elif event_type == "approval.resolved":
            approval_id = str(data.get("approval_id") or "")
            if not approval_id:
                return
            self.store.record_approval_resolved(
                conversation_id,
                assistant_message_id,
                approval_id,
                str(data.get("decision") or "deny"),
            )

    # -- turns ---------------------------------------------------------- #

    def start_turn(self, request: TurnRequest) -> TurnResult:
        if request.agent not in JOURNAL_AGENTS:
            raise BackendUnavailable(
                f"Unsupported agent: {request.agent}", "unsupported_agent"
            )
        if request.agent not in self._runners:
            if request.agent == "PARTH":
                _load_parth()
            else:
                _load_nala()

        history = self.store.agent_history(request.conversation_id)
        self.store.append_user_message(
            request.conversation_id,
            request.user_message_id,
            request.text,
            attachments=list(getattr(request, "attachments", []) or []),
        )
        self.store.start_assistant_message(
            request.conversation_id,
            request.assistant_message_id,
            request.turn_id,
        )
        request = _RecordingRequest(request, self.store)  # type: ignore[assignment]

        with _AGENT_LOCK:
            if request.is_cancelled():
                self.store.finish_assistant_stopped(
                    request.conversation_id, request.assistant_message_id
                )
                raise TurnCancelled()
            try:
                runner = self._runners.get(request.agent.lower())
                if runner is not None:
                    result = runner(request, history)
                elif request.agent == "PARTH":
                    result = self._run_parth(request, history)
                else:
                    result = self._run_nala(request, history)
            except TurnCancelled:
                self.store.finish_assistant_stopped(
                    request.conversation_id, request.assistant_message_id
                )
                raise
            except BackendUnavailable as exc:
                self.store.finish_assistant_error(
                    request.conversation_id,
                    request.assistant_message_id,
                    exc.message,
                )
                raise
            except Exception as exc:
                detail = str(exc).strip() or type(exc).__name__
                self.store.finish_assistant_error(
                    request.conversation_id,
                    request.assistant_message_id,
                    detail,
                )
                raise RuntimeError(detail) from exc
            if not isinstance(result, TurnResult):
                self.store.finish_assistant_error(
                    request.conversation_id,
                    request.assistant_message_id,
                    "Agent returned an invalid turn result",
                )
                raise RuntimeError("Agent returned an invalid turn result")
            if request.is_cancelled():
                self.store.finish_assistant_stopped(
                    request.conversation_id, request.assistant_message_id
                )
                raise TurnCancelled()
            self.store.finish_assistant_done(
                request.conversation_id,
                request.assistant_message_id,
                result.reply,
                usage=result.usage,
            )
            return result

    # -- PARTH ---------------------------------------------------------- #

    def _parth_desktop_command(
        self, P: Any, request: TurnRequest
    ) -> Optional[TurnResult]:
        """Route extra legacy slash commands without calling the model."""
        stripped = str(request.text or "").strip()
        parts = stripped.split(maxsplit=1)
        if not parts:
            return None
        cmd = parts[0].lower()
        handler = getattr(P, "desktop_slash_command", None)
        if cmd not in getattr(P, "_DESKTOP_EXTRA_COMMANDS", ()) or not callable(handler):
            return None
        try:
            reply = handler(stripped)
        except Exception as exc:
            reply = f"Command failed: {exc}"
        if reply is None:
            return None
        if cmd == "/model" and len(parts) > 1 and reply.startswith("Model: "):
            model = reply[len("Model: "):].strip()
            if model:
                with self._prefs_lock:
                    if model != self._prefs.get("model"):
                        self._update_prefs_locked(model=model, think_ok=True)
        if reply and callable(getattr(request, "emit_delta", None)):
            request.emit_delta(reply)
        return TurnResult(reply=reply, trace=[])

    def _run_parth(
        self, request: TurnRequest, history: list[dict[str, str]]
    ) -> TurnResult:
        P = _load_parth()
        with _SESSION_LOCK:
            if not self._configured["PARTH"]:
                _configure_parth_dirs(P, self._data_dir)
                self._configured["PARTH"] = True
            workspace = _workspace_root()
            prefs = self._prefs_snapshot()
            model = self._effective_parth_model(P)
            active_study = prefs.get("study")
            tool_ctx: dict[str, Any] = {
                "call_id": None,
                "name": None,
                "risk": "medium",
                "decision": None,
            }

            def approve(prompt: str) -> bool:
                if request.is_cancelled():
                    return False
                if tool_ctx["call_id"] is not None and tool_ctx["decision"] is not None:
                    return bool(tool_ctx["decision"])
                allow = request.request_approval(
                    str(prompt or "Approve action?"),
                    call_id=tool_ctx["call_id"],
                    risk=str(tool_ctx["risk"] or "medium"),
                )
                if tool_ctx["call_id"] is not None:
                    tool_ctx["decision"] = allow
                return allow

            with contextlib.redirect_stdout(_SinkWriter()):
                try:
                    with P.reliability.turn_scope(
                        agent="parth", conversation_id=request.conversation_id
                    ) as ctx:
                        P.state["conversation_id"] = ctx.conversation_id
                        P.state["turn_id"] = ctx.turn_id or request.turn_id
                        P.state["cwd"] = workspace
                        P.state["confirm"] = True
                        P.state["confirm_ui"] = approve
                        P.state["speak"] = False
                        P.state["ui"] = False
                        P.state["tools"] = bool(prefs.get("tools", True))
                        P.state["model"] = model
                        P.state["think"] = bool(prefs.get("think", False))
                        P.state["think_ok"] = bool(prefs.get("think_ok", True))
                        P.state["study"] = (
                            copy.deepcopy(active_study)
                            if isinstance(active_study, dict)
                            else None
                        )
                        P.state["study_subject"] = (
                            active_study.get("slug")
                            if isinstance(active_study, dict)
                            else None
                        )
                        P.state["tainted"] = False
                        P.state["untrusted"] = []
                        P.state["summary"] = ""
                        P.state["_operations"] = {}
                        for forget in (
                            "forget_web_topic",
                            "forget_file_topic",
                            "forget_chat_topic",
                        ):
                            fn = getattr(P, forget, None)
                            if callable(fn):
                                try:
                                    fn()
                                except Exception:
                                    pass
                        orig_client = P.client
                        P.client = _CancelAwareClient(orig_client, request.cancel_event)
                        try:
                            return self._parth_loop(P, request, history, tool_ctx)
                        finally:
                            self._sync_parth_prefs_after_turn(P)
                            P.client = orig_client
                except TurnCancelled:
                    raise
                except BackendUnavailable:
                    raise
                except Exception as exc:
                    raise RuntimeError(_friendly_agent_error(exc, model)) from exc

    def _parth_loop(
        self,
        P: Any,
        request: TurnRequest,
        history: list[dict[str, str]],
        tool_ctx: dict[str, Any],
    ) -> TurnResult:
        P.new_turn()
        extra_command = self._parth_desktop_command(P, request)
        if extra_command is not None:
            return extra_command
        ledger = P.EvidenceLedger()
        tools_on = bool(P.state.get("tools", True))
        image = ""
        image_label = ""
        for attachment in list(getattr(request, "attachments", []) or []):
            if (
                isinstance(attachment, dict)
                and attachment.get("kind") == "image"
                and attachment.get("id")
            ):
                image = str(attachment["id"]).strip()
                image_label = str(attachment.get("name") or image).strip() or image
                break
        image_dropped = ""
        if image and not P.can_see_images():
            # Sending a picture to a text-only model fails the whole turn; say so instead.
            image_dropped = (
                f"[IMAGE] {image_label or image} was attached, but this model cannot "
                f"read images. Say so plainly, and ask for a description or its text."
            )
            image = ""
        msgs, summary = P.compact_with(list(history), "")
        prior_answer = P.last_assistant_text(msgs)
        user_entry: dict[str, Any] = {"role": "user", "content": request.text}
        if image:
            user_entry["image"] = image
            user_entry["image_name"] = image_label or image
            try:
                P.guard.mark(P.state, image_label or image, "image", image)
            except Exception:
                pass
        msgs.append(user_entry)

        def on_delta(chunk: str) -> None:
            if chunk:
                request.emit_delta(chunk)

        def on_status(text: str) -> None:
            if text:
                request.emit_status(text)

        def check_cancel() -> None:
            if request.is_cancelled():
                raise TurnCancelled()

        def run_tool(name: str, args: Any) -> Any:
            check_cancel()
            call_id = f"call-{uuid.uuid4().hex[:16]}"
            request.emit_tool_call(call_id, str(name), _safe_args(args))
            tool_ctx.update(
                call_id=call_id,
                name=str(name),
                risk=_risk_for(str(name)),
                decision=None,
            )
            try:
                result = P.call_tool(name, args)
            except TurnCancelled:
                raise
            except Exception as exc:
                tool_ctx.update(call_id=None, name=None, decision=None)
                request.emit_tool_result(
                    call_id, str(name), "error", _short(f"{type(exc).__name__}: {exc}", 240)
                )
                raise
            finally:
                tool_ctx.update(call_id=None, name=None, decision=None)
            if request.is_cancelled():
                request.emit_tool_result(
                    call_id, str(name), "cancelled", "Stopped by user."
                )
                raise TurnCancelled()
            status = "error" if _is_tool_error(result) else "done"
            first = next((ln for ln in str(result).splitlines() if ln.strip()), "")
            request.emit_tool_result(call_id, str(name), status, _trace_line(first, 240))
            return result

        if tools_on and P.AUTO_WEB and P.needs_web(request.text):
            on_status("searching the web...")
        web_ctx = P.auto_web_context(request.text) if tools_on else ""
        check_cancel()
        file_ctx = P.auto_file_context(request.text, on_status, ledger) if tools_on else ""
        check_cancel()

        trace: list[dict[str, Any]] = []
        final_text, seen = "", {}
        final_truncated = False
        settled: list[str] = []
        answered = False
        turn_chars = 0
        streamed = [False]
        usage_tracker: dict[str, Any] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "estimated": True,
            "last_messages": msgs,
        }

        def record_call_usage(prompt_count: int, eval_count: int) -> None:
            if prompt_count:
                usage_tracker["prompt_tokens"] = int(prompt_count)
                usage_tracker["estimated"] = False
            if eval_count:
                usage_tracker["completion_tokens"] += int(eval_count)

        policy = P.TurnPolicy(
            request.text, prior_answer, file_ctx, web_ctx, tools_on=tools_on, ledger=ledger
        ).start()
        if image_dropped:
            policy.nudges.insert(0, image_dropped)
        nudges = policy.nudges

        def push(chunk: str) -> None:
            if chunk:
                streamed[0] = True
                on_delta(chunk)

        def extend_answer(text: str, current_msgs: list[dict[str, Any]]) -> str:
            nonlocal summary
            for _ in range(2):
                check_cancel()
                cont = current_msgs + [
                    {
                        "role": "user",
                        "content": (
                            "Your previous answer was cut off at the reply limit. Continue from "
                            "exactly where it stopped. Do not repeat anything you already wrote, "
                            "do not restart, and do not add a preamble."
                        ),
                    }
                ]
                sys_text = P.system_prompt()
                ctx = P.context_message(cont, P.state.get("study"), summary, ledger)
                call = P.fit_for_call(cont, sys_text, ctx["content"])
                push("\n\n")
                piece: list[str] = []
                generated = 0
                call_prompt = 0
                call_eval = 0
                usage_messages = [{"role": "system", "content": sys_text}] + call + [ctx]
                usage_tracker["last_messages"] = usage_messages
                for chunk in P.chat_stream(
                    think=False,
                    model=P.state["model"],
                    messages=usage_messages,
                    keep_alive=os.environ.get("PARTH_KEEP_ALIVE", "10m"),
                    options={
                        "num_ctx": P.state["ctx"],
                        "temperature": P.TEMPERATURE,
                        "num_predict": P.MAX_REPLY_TOKENS,
                    },
                ):
                    check_cancel()
                    if chunk.message.content:
                        piece.append(chunk.message.content)
                        push(chunk.message.content)
                    if getattr(chunk, "prompt_eval_count", None):
                        P.state["prompt_tokens"] = chunk.prompt_eval_count
                        P.state["usage_estimated"] = False
                        call_prompt = int(chunk.prompt_eval_count)
                    if getattr(chunk, "eval_count", None):
                        P.state["eval_tokens"] = chunk.eval_count
                        call_eval = int(chunk.eval_count)
                        generated = call_eval
                record_call_usage(call_prompt, call_eval)
                part = "".join(piece).strip()
                if not part:
                    break
                text = text.rstrip() + "\n\n" + part
                current_msgs[-1]["content"] = text
                if generated < P.MAX_REPLY_TOKENS:
                    break
                on_status("reply was long - still writing...")
            return text

        for round_no in range(P.MAX_TOOL_ROUNDS):
            check_cancel()
            if round_no and streamed[0]:
                on_delta("\n\n")
            sys_text = P.system_prompt()
            ctx = P.context_message(msgs, P.state.get("study"), summary, ledger)
            if not tools_on:
                ctx = {
                    "role": "system",
                    "content": ctx["content"]
                    + "\n\n[TOOLS OFF] Laptop tools are switched off for this chat. Answer from "
                    "the conversation and your own knowledge. If the request needs a file, the "
                    "screen, the web, or a command, say which tool you would need and that it is "
                    "off - never pretend you ran it.",
                }
            if nudges:
                ctx = {
                    "role": "system",
                    "content": ctx["content"] + "\n\n" + "\n".join(nudges),
                }
            call_source = P.without_last_assistant(msgs) if policy.drop_repeat else msgs
            policy.drop_repeat = False
            call_msgs = P.fit_for_call(call_source, sys_text, ctx["content"])
            full_call = [{"role": "system", "content": sys_text}] + call_msgs + [ctx]
            usage_tracker["last_messages"] = full_call
            truncated = False
            for attempt in range(2):
                parts: list[str] = []
                native: list[Any] = []
                printer = P.LivePrinter(emit=push)
                generated = 0
                call_prompt = 0
                call_eval = 0
                for chunk in P.chat_stream(
                    think=False if attempt else None,
                    model=P.state["model"],
                    messages=full_call,
                    tools=P.TOOLS if tools_on else None,
                    keep_alive=os.environ.get("PARTH_KEEP_ALIVE", "10m"),
                    options={
                        "num_ctx": P.state["ctx"],
                        "temperature": P.TEMPERATURE,
                        "num_predict": P.MAX_REPLY_TOKENS,
                    },
                ):
                    check_cancel()
                    m = chunk.message
                    if m.content:
                        parts.append(m.content)
                        printer.feed(m.content)
                    native.extend(m.tool_calls or [])
                    if getattr(chunk, "prompt_eval_count", None):
                        P.state["prompt_tokens"] = chunk.prompt_eval_count
                        P.state["usage_estimated"] = False
                        call_prompt = int(chunk.prompt_eval_count)
                    if getattr(chunk, "eval_count", None):
                        P.state["eval_tokens"] = chunk.eval_count
                        call_eval = int(chunk.eval_count)
                        generated = call_eval
                record_call_usage(call_prompt, call_eval)
                printer.finish()
                check_cancel()
                truncated = generated >= P.MAX_REPLY_TOKENS
                if "".join(parts).strip() or native or attempt:
                    break
                if not (P.state.get("think") and P.state.get("think_ok")):
                    break
                on_status("thinking filled the reply - answering directly...")
            text = "".join(parts).strip()
            text = re.sub(
                r"<tool_response>.*?(?:</tool_response>|$)", "", text, flags=re.DOTALL
            ).strip()
            calls = [
                (tc.function.name, P.norm_args(tc.function.arguments))
                for tc in native
            ]
            if not calls:
                calls, text = P.extract_tool_calls(text)
            if not tools_on:
                calls = []          # never run a tool the person switched off
            if not calls:
                if policy.retry(text):
                    continue
                text, settled = policy.settle(text)
                if "repeat_stop" in settled:
                    on_status("stopped a repeated answer")
                answered = True
            entry: dict[str, Any] = {
                "role": "assistant",
                "content": "" if calls else text,
            }
            if calls:
                entry["tool_calls"] = [
                    {"function": {"name": n, "arguments": a}} for n, a in calls
                ]
            msgs.append(entry)
            final_text, final_truncated = text, truncated
            if not calls:
                break
            for name, args in calls:
                check_cancel()
                sig = (name, json.dumps(args, sort_keys=True, default=str))
                seen[sig] = seen.get(sig, 0) + 1
                if seen[sig] >= 2:
                    result: Any = P.DUPLICATE_CALL
                else:
                    result = P.label_result(name, args, run_tool(name, args))
                    result, turn_chars = P.trim_tool_output(result, turn_chars)
                    P.note_tool_evidence(name, args, result, ledger)
                    policy.tool_ran(name, args)
                first = next((ln for ln in str(result).splitlines() if ln.strip()), "")
                trace.append({"tool": name, "result": _trace_line(first)})
                msgs.append({"role": "tool", "tool_name": name, "content": str(result)})

        check_cancel()
        if not answered:
            final_text, settled = policy.settle(final_text)
            if settled and final_text:
                msgs.append({"role": "assistant", "content": final_text})
                if "repeat_stop" in settled:
                    on_status("stopped a repeated answer")
        if (
            answered
            and final_truncated
            and final_text
            and not settled
            and _looks_cut_off(final_text)
        ):
            final_text = extend_answer(final_text, msgs)
            check_cancel()
            msgs[-1]["content"] = final_text
        P.state["summary"] = summary
        if final_text:
            reply = final_text
        elif trace:
            reply = "(I hit my tool limit without a final answer.)"
        else:
            reply = "(The model returned no answer. Try again, or switch thinking off and resend.)"
        if not usage_tracker["prompt_tokens"]:
            usage_tracker["prompt_tokens"] = _estimate_prompt_tokens(
                usage_tracker["last_messages"]
            )
            usage_tracker["estimated"] = True
        usage = _build_usage(
            prompt_tokens=usage_tracker["prompt_tokens"],
            completion_tokens=usage_tracker["completion_tokens"],
            context_limit=_effective_context_limit(P),
            estimated=bool(usage_tracker["estimated"]),
            model=str(P.state.get("model") or ""),
        )
        return TurnResult(reply=reply, trace=trace, usage=usage)

    # -- NALA ----------------------------------------------------------- #

    def _run_nala(
        self, request: TurnRequest, history: list[dict[str, str]]
    ) -> TurnResult:
        N = _load_nala()
        with _SESSION_LOCK:
            if not self._configured["NALA"]:
                _configure_nala_dirs(N, self._data_dir)
                self._configured["NALA"] = True
            workspace = _workspace_root()
            model = _nala_model(N)
            N.state["root"] = workspace
            N.state["confirm"] = True
            N.state["headless"] = False
            N.state["auto_approve"] = False
            N.state["read_only"] = False
            N.state["speak"] = False
            N.state["model"] = model
            N.state["last_error"] = None
            N.state["tainted"] = False
            N.state["untrusted"] = []
            N.state["_operations"] = {}
            N.state["best_of_n"] = 1

            tool_ctx: dict[str, Any] = {
                "call_id": None,
                "name": None,
                "risk": "medium",
                "decision": None,
            }

            def approve(prompt: str) -> bool:
                if request.is_cancelled():
                    return False
                if tool_ctx["call_id"] is not None and tool_ctx["decision"] is not None:
                    return bool(tool_ctx["decision"])
                allow = request.request_approval(
                    str(prompt or "Approve action?"),
                    call_id=tool_ctx["call_id"],
                    risk=str(tool_ctx["risk"] or "medium"),
                )
                if tool_ctx["call_id"] is not None:
                    tool_ctx["decision"] = allow
                return allow

            orig_live_printer = N.LivePrinter
            orig_ask_ok = N.ask_ok
            orig_call_tool = N.call_tool
            orig_client = N.client
            had_input = hasattr(N, "input")
            orig_input = getattr(N, "input", None)

            class RuntimeLivePrinter(orig_live_printer):  # type: ignore[misc, valid-type]
                def feed(self, tok: str) -> None:
                    if self.hidden:
                        return
                    self.pending += tok
                    match = N._TOOL_START.search(self.pending)
                    if match:
                        piece = self.pending[: match.start()]
                        if piece:
                            request.emit_delta(piece)
                        self.pending, self.hidden = "", True
                        return
                    cut = self._hold_from()
                    piece = self.pending[:cut]
                    if piece:
                        request.emit_delta(piece)
                    self.pending = self.pending[cut:]

                def finish(self) -> None:
                    if not self.hidden and self.pending:
                        request.emit_delta(self.pending)
                    self.pending = ""

            def runtime_ask_ok(prompt: str, force: bool = False) -> bool:
                if N.state.get("read_only"):
                    return False
                if N.state.get("headless"):
                    return bool(N.state.get("auto_approve"))
                if not (force or N.state.get("confirm")):
                    return True
                return approve(prompt)

            def runtime_input(_prompt: str = "") -> str:
                return "yes" if approve(_prompt) else "no"

            def wrapped_call_tool(
                name: str,
                args: Any,
                cancel_event: Any = None,
                force_event: Any = None,
            ) -> Any:
                if request.is_cancelled():
                    raise TurnCancelled()
                call_id = f"call-{uuid.uuid4().hex[:16]}"
                request.emit_tool_call(call_id, str(name), _safe_args(args))
                tool_ctx.update(
                    call_id=call_id,
                    name=str(name),
                    risk=_risk_for(str(name)),
                    decision=None,
                )
                try:
                    result = orig_call_tool(
                        name,
                        args,
                        cancel_event=request.cancel_event,
                        force_event=force_event,
                    )
                except TurnCancelled:
                    raise
                except Exception as exc:
                    tool_ctx.update(call_id=None, name=None, decision=None)
                    request.emit_tool_result(
                        call_id,
                        str(name),
                        "error",
                        _short(f"{type(exc).__name__}: {exc}", 240),
                    )
                    raise
                finally:
                    tool_ctx.update(call_id=None, name=None, decision=None)
                if request.is_cancelled():
                    request.emit_tool_result(
                        call_id, str(name), "cancelled", "Stopped by user."
                    )
                    raise TurnCancelled()
                status = "error" if getattr(N, "is_error")(result) else "done"
                first = next((ln for ln in str(result).splitlines() if ln.strip()), "")
                request.emit_tool_result(
                    call_id, str(name), status, _trace_line(first, 240)
                )
                return result

            N.LivePrinter = RuntimeLivePrinter
            N.ask_ok = runtime_ask_ok
            N.input = runtime_input
            N.call_tool = wrapped_call_tool
            cancel_client = _CancelAwareClient(orig_client, request.cancel_event)
            N.client = cancel_client
            nala_text = str(request.text or "")
            attachment_names = [
                str(item.get("name") or item.get("id"))
                for item in list(getattr(request, "attachments", []) or [])
                if isinstance(item, dict) and item.get("id")
            ]
            if attachment_names:
                nala_text = (
                    nala_text
                    + "\n\n[IMAGE] "
                    + ", ".join(attachment_names)
                    + " was attached, but this agent cannot read images. "
                    "Say so plainly and ask for a description or a copy of its text."
                ).strip()
            nala_history: list[dict[str, str]] = []
            for message in history:
                content = str(message.get("content") or "")
                if message.get("image"):
                    label = str(message.get("image_name") or message["image"])
                    content = (
                        content
                        + f"\n\n[IMAGE] {label} was attached, but this agent cannot read images."
                    ).strip()
                nala_history.append({"role": message["role"], "content": content})
            try:
                with contextlib.redirect_stdout(_SinkWriter()):
                    final_text = N.run_turn(
                        nala_text,
                        nala_history,
                        conversation_id=request.conversation_id,
                    )
            except TurnCancelled:
                raise
            except BackendUnavailable:
                raise
            except Exception as exc:
                raise RuntimeError(_friendly_agent_error(exc, model)) from exc
            finally:
                N.LivePrinter = orig_live_printer
                N.ask_ok = orig_ask_ok
                N.call_tool = orig_call_tool
                N.client = orig_client
                if had_input:
                    N.input = orig_input
                elif hasattr(N, "input"):
                    try:
                        delattr(N, "input")
                    except AttributeError:
                        pass

            if request.is_cancelled():
                raise TurnCancelled()
            last_error = N.state.get("last_error")
            if last_error:
                raise RuntimeError(_friendly_agent_error(RuntimeError(str(last_error)), model))
            reply = final_text if isinstance(final_text, str) else ""
            if not reply.strip():
                reply = "(The model returned no answer. Try again.)"
            eval_duration_ms = 0.0
            prompt_eval_duration_ms = 0.0
            if cancel_client.calls:
                usage_prompt = int(N.state.get("prompt_tokens") or 0)
                usage_eval = int(N.state.get("eval_tokens") or 0)
                if cancel_client.total_eval_tokens:
                    usage_eval = int(cancel_client.total_eval_tokens)
                eval_duration_ms = cancel_client.total_eval_duration_ns / 1_000_000.0
                prompt_eval_duration_ms = (
                    cancel_client.total_prompt_eval_duration_ns / 1_000_000.0
                )
                if not eval_duration_ms:
                    try:
                        eval_duration_ms = float(
                            N.state.get("eval_duration") or 0
                        ) / 1_000_000.0
                    except (TypeError, ValueError):
                        eval_duration_ms = 0.0
                if not prompt_eval_duration_ms:
                    try:
                        prompt_eval_duration_ms = float(
                            N.state.get("prompt_eval_duration") or 0
                        ) / 1_000_000.0
                    except (TypeError, ValueError):
                        prompt_eval_duration_ms = 0.0
            else:
                usage_prompt = 0
                usage_eval = 0
            usage_estimated = bool(N.state.get("usage_estimated")) or usage_prompt <= 0
            if usage_prompt <= 0:
                usage_prompt = (
                    _estimate_prompt_tokens(
                        [{"role": "system", "content": "system and tools overhead"}]
                        + [
                            {"role": m["role"], "content": m["content"]}
                            for m in nala_history
                        ]
                        + [{"role": "user", "content": nala_text}]
                    )
                    + 600
                )
                usage_estimated = True
            usage = _build_usage(
                prompt_tokens=usage_prompt,
                completion_tokens=usage_eval,
                context_limit=_effective_context_limit(N),
                estimated=usage_estimated,
                model=model,
                eval_duration_ms=eval_duration_ms,
                prompt_eval_duration_ms=prompt_eval_duration_ms,
            )
            return TurnResult(reply=reply, trace=[], usage=usage)
