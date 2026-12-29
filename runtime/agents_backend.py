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
import math
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from shared.tool_validation import argument_retry_blocked, track_argument_retry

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
        self._last_prompt = 0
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
                if self._last_prompt:
                    self._owner.total_prompt_tokens += self._last_prompt
                    self._last_prompt = 0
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
        prompt_count = getattr(chunk, "prompt_eval_count", None)
        if prompt_count:
            try:
                self._last_prompt = int(prompt_count)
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
        self.total_prompt_tokens = 0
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
        prompt_count = getattr(result, "prompt_eval_count", None)
        if prompt_count:
            try:
                self.total_prompt_tokens += int(prompt_count)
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
        self.warnings: list[str] = []
        self._unreadable = False
        self._inflight: dict[str, dict[str, Any]] = {}
        self._inflight_dirty = False
        self._last_inflight_save = float("-inf")
        self._load()
        try:
            _prune_deleted_backups(self.path.parent / "deleted_conversations")
        except Exception:
            pass

    READ_ATTEMPTS = 3
    READ_RETRY_DELAY_SECONDS = 0.05

    def _warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def _read_store_text(self) -> str:
        """Read the durable store, retrying only transient OSError failures."""
        last: Optional[OSError] = None
        for attempt in range(self.READ_ATTEMPTS):
            try:
                return self.path.read_text(encoding="utf-8")
            except OSError as exc:
                last = exc
                if attempt + 1 < self.READ_ATTEMPTS:
                    time.sleep(self.READ_RETRY_DELAY_SECONDS)
        assert last is not None
        raise last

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
            try:
                text = self._read_store_text()
            except OSError as exc:
                # A permission/IO failure is not corruption: keep the durable
                # file byte-for-byte and refuse to overwrite it later instead
                # of quarantining data we could not even read.
                self._unreadable = True
                self._generation = 0
                self._data = {"version": 1, "conversations": {}}
                self._warn(
                    f"Could not read conversations: {exc}. The existing store "
                    "was left untouched and will not be overwritten."
                )
                self._discard_inflight_locked()
                return
            loaded = False
            try:
                raw = json.loads(text)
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
                # True corruption: quarantine the original bytes for inspection
                # and start clean rather than crashing the whole runtime.
                backup = None
                try:
                    backup = self.path.with_name(
                        f"{self.path.name}.corrupt-{int(time.time())}-"
                        f"{uuid.uuid4().hex[:8]}"
                    )
                    self.path.replace(backup)
                except OSError:
                    backup = None
                if backup is not None:
                    self._warn(
                        f"The conversation store was malformed and has been "
                        f"quarantined as {backup.name}."
                    )
                else:
                    self._unreadable = True
                    self._warn(
                        "The conversation store was malformed and could not be "
                        "quarantined; it was left untouched."
                    )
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
        if self._unreadable:
            raise BackendUnavailable(
                "Could not persist conversations: the store could not be read, "
                "so it was left untouched rather than overwritten.",
                "store_error",
            )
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
            self._warn(
                f"Could not persist conversations: {exc}. The previous store "
                "file was left intact."
            )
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
        public = {
            "id": conv.get("id"),
            "title": conv.get("title") or "New conversation",
            "agent": conv.get("agent"),
            "created_at": conv.get("created_at") or 0,
            "updated_at": conv.get("updated_at") or 0,
            "preview": preview,
            "message_count": len(messages),
        }
        study = conv.get("study")
        if (
            isinstance(study, dict)
            and isinstance(study.get("subject_id"), str)
            and isinstance(study.get("unit_id"), str)
        ):
            public["study"] = {
                "subject_id": study["subject_id"],
                "unit_id": study["unit_id"],
            }
        return public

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

    def create_conversation(
        self,
        agent: str,
        title: str,
        study: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        clean_title = (title or "New conversation").strip() or "New conversation"
        if len(clean_title) > MAX_TITLE_CHARS:
            clean_title = clean_title[:MAX_TITLE_CHARS].rstrip()
        now = _now_secs()
        conv: dict[str, Any] = {
            "id": f"conv-{uuid.uuid4().hex[:16]}",
            "title": clean_title,
            "agent": agent,
            "messages": [],
            "created_at": now,
            "updated_at": now,
        }
        if (
            isinstance(study, dict)
            and isinstance(study.get("subject_id"), str)
            and isinstance(study.get("unit_id"), str)
        ):
            conv["study"] = {
                "subject_id": study["subject_id"],
                "unit_id": study["unit_id"],
            }
        with self._lock:
            self._data["conversations"][conv["id"]] = conv
            self._save_locked()
            return self._public_conversation_locked(conv)

    def get_conversation_study(self, conversation_id: str) -> Optional[dict[str, str]]:
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return None
            study = conv.get("study")
            if (
                isinstance(study, dict)
                and isinstance(study.get("subject_id"), str)
                and isinstance(study.get("unit_id"), str)
            ):
                return {
                    "subject_id": study["subject_id"],
                    "unit_id": study["unit_id"],
                }
            return None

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
            # N10: keep only the most recent image payload; older images stay
            # visible as metadata/text placeholders instead of being resent.
            last_image = None
            for index, entry in enumerate(history):
                if entry.get("image"):
                    last_image = index
            for index, entry in enumerate(history):
                if "image" not in entry or index == last_image:
                    continue
                name = entry.get("image_name") or entry.get("image")
                entry.pop("image", None)
                entry.pop("image_name", None)
                note = (
                    f"[IMAGE earlier: {name} was attached earlier and is not "
                    "included again.]"
                )
                entry["content"] = (
                    (entry.get("content") or "") + "\n\n" + note
                ).strip()
            return history

    MAX_TOOL_NOTES_CHARS = 8000
    MAX_TOOL_NOTE_CHARS = 900
    MAX_READ_STAMPS = 128

    def append_tool_notes(self, conversation_id: str, notes: list[str]) -> None:
        """Keep compact tool-result digests so later turns can reuse evidence.

        The notes stay in memory here; the next durable save (the terminal turn
        save or any other mutation) writes them together with the conversation.
        """
        cleaned = []
        for note in notes or []:
            text = str(note or "").strip()
            if not text:
                continue
            if len(text) > self.MAX_TOOL_NOTE_CHARS:
                text = text[: self.MAX_TOOL_NOTE_CHARS] + "...[trimmed]"
            if cleaned and cleaned[-1] == text:
                continue
            cleaned.append(text)
        if not cleaned:
            return
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return
            stored = conv.get("tool_notes")
            if not isinstance(stored, list):
                stored = []
            for text in cleaned:
                read_key = _read_note_path(text)
                kept = []
                for item in stored:
                    existing = str(item or "")
                    if existing == text:
                        continue
                    old_key = _read_note_path(existing)
                    if read_key and old_key and (
                        _norm_path_text(read_key) == _norm_path_text(old_key)
                    ):
                        continue
                    kept.append(item)
                stored = kept
                stored.append(text)
            total = sum(len(str(item)) + 1 for item in stored)
            while total > self.MAX_TOOL_NOTES_CHARS and len(stored) > 1:
                total -= len(str(stored.pop(0))) + 1
            conv["tool_notes"] = stored

    def tool_notes(self, conversation_id: str) -> list[str]:
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return []
            notes = conv.get("tool_notes")
            if not isinstance(notes, list):
                return []
            return [str(item) for item in notes if isinstance(item, str) and item.strip()]

    def conversation_summary(self, conversation_id: str) -> dict[str, Any]:
        """Persisted rolling summary and how many leading history messages it covers."""
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return {"text": "", "upto": 0}
            text = conv.get("summary")
            if not isinstance(text, str):
                text = ""
            try:
                upto = max(0, int(conv.get("summary_upto") or 0))
            except (TypeError, ValueError):
                upto = 0
            return {"text": text, "upto": upto}

    def save_conversation_summary(
        self, conversation_id: str, text: str, upto: int
    ) -> None:
        clean_text = str(text or "")
        try:
            clean_upto = max(0, int(upto or 0))
        except (TypeError, ValueError):
            clean_upto = 0
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return
            if (
                conv.get("summary") == clean_text
                and conv.get("summary_upto") == clean_upto
            ):
                return
            conv["summary"] = clean_text
            conv["summary_upto"] = clean_upto
            self._save_locked()

    def record_read_stamps(
        self, conversation_id: str, stamps: dict[str, str]
    ) -> None:
        """Remember (path -> stat stamp) for unchanged reads in this conversation.

        Stamps are flushed by the next durable conversation save, like tool
        notes, so a turn does not rewrite the whole store per read.
        """
        cleaned = {
            str(path or "").strip(): str(stamp or "").strip()
            for path, stamp in (stamps or {}).items()
            if str(path or "").strip() and str(stamp or "").strip()
        }
        if not cleaned:
            return
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return
            stored = conv.get("read_stamps")
            if not isinstance(stored, dict):
                stored = {}
            for path, stamp in cleaned.items():
                stored.pop(path, None)
                stored[path] = stamp
            while len(stored) > self.MAX_READ_STAMPS:
                stored.pop(next(iter(stored)))
            conv["read_stamps"] = stored

    def read_stamps(self, conversation_id: str) -> dict[str, str]:
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return {}
            stamps = conv.get("read_stamps")
            if not isinstance(stamps, dict):
                return {}
            return {
                str(path): str(stamp)
                for path, stamp in stamps.items()
                if isinstance(path, str) and isinstance(stamp, str)
            }

    MAX_UNTRUSTED = 64

    @classmethod
    def _clean_untrusted(cls, records: Any) -> list[dict[str, Any]]:
        if not isinstance(records, list):
            return []
        cleaned: list[dict[str, Any]] = []
        for row in records:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or "").strip()
            if not rid:
                continue
            try:
                turn = int(row.get("turn") or 0)
            except (TypeError, ValueError):
                turn = 0
            cleaned.append(
                {
                    "id": rid[:64],
                    "source": str(row.get("source") or "")[:160],
                    "kind": str(row.get("kind") or "unknown")[:24],
                    "turn": max(0, turn),
                    "reviewed": bool(row.get("reviewed")),
                }
            )
        return cleaned[-cls.MAX_UNTRUSTED:]

    def untrusted_records(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return []
            return copy.deepcopy(self._clean_untrusted(conv.get("untrusted")))

    def save_untrusted_records(
        self, conversation_id: str, records: list[dict[str, Any]]
    ) -> None:
        cleaned = self._clean_untrusted(records)
        with self._lock:
            conv = self._data["conversations"].get(conversation_id)
            if not isinstance(conv, dict):
                return
            if self._clean_untrusted(conv.get("untrusted")) == cleaned:
                return
            conv["untrusted"] = cleaned
            self._save_locked()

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


def _configure_parth_dirs(
    P: Any, data_root: Path, conversations_path: Optional[Path] = None
) -> None:
    base = data_root / "parth"
    jarvis = base / ".jarvis"
    for path in (base, jarvis, jarvis / "chats", jarvis / "uploads"):
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    P.DATA_DIR = jarvis
    P.CHATS_DIR = jarvis / "chats"
    P.RUNTIME_CHATS_FILE = Path(conversations_path) if conversations_path else None
    P.UPLOADS_DIR = jarvis / "uploads"
    P.BACKUP_DIR = base / ".jarvis_backups"
    P.MEMORY_JSON = jarvis / "memory.json"
    P.DOCS_DB = jarvis / "docs.db"
    P.MEMORY_FILE = base / "memory.md"
    P.LOG_FILE = base / "jarvis_log.txt"
    invalidate = getattr(P, "_invalidate_chat_index", None)
    if callable(invalidate):
        invalidate()
    try:
        _seed_file(P.MEMORY_FILE, Path(P.BASE_DIR) / "memory.md")
    except Exception:
        pass


def _parth_keep_alive(P: Any) -> str:
    """One keep-alive setting for console and desktop; the env var wins."""
    value = os.environ.get("PARTH_KEEP_ALIVE") or getattr(P, "KEEP_ALIVE", "5m")
    return str(value).strip() or "5m"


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


def _load_conversation_untrusted(
    store: ConversationStore, conversation_id: str, current_turn: int
) -> list[dict[str, Any]]:
    """Restore pending provenance records for the turn about to start.

    Turn counters are global in the agent modules, so rebase the saved records
    onto this conversation's next turn while preserving their relative ages.
    """
    records = store.untrusted_records(conversation_id)
    if not records:
        return []
    newest = max(int(row.get("turn") or 0) for row in records)
    delta = int(current_turn) + 1 - newest
    for row in records:
        row["turn"] = max(0, int(row.get("turn") or 0) + delta)
    return records


def _recovery_notice(P: Any, _conversation_id: str = "") -> tuple[str, str]:
    """Return (context note, status text) for unfinished prior side effects."""
    try:
        getter = getattr(getattr(P, "reliability", None), "recovery_info", None)
        info = getter() if callable(getter) else None
    except Exception:
        return "", ""
    if not isinstance(info, dict):
        return "", ""
    rows = [row for row in (info.get("unfinished") or []) if isinstance(row, dict)]
    uncertain = [
        str(key) for key in (info.get("uncertain_this_process") or []) if key
    ]
    if not rows and not uncertain:
        return "", ""
    lines = []
    for row in rows[:10]:
        operation = row.get("operation") or "operation"
        outcome = row.get("outcome") or row.get("status") or "unfinished"
        kind = row.get("kind") or "?"
        ref = row.get("argument_ref") or ""
        detail = f"- {operation} [{kind}] outcome={outcome}"
        if ref:
            detail += f" ref={ref}"
        lines.append(detail)
    if len(rows) > 10:
        lines.append(f"- ... {len(rows) - 10} more unfinished operation(s)")
    for key in uncertain[:10]:
        lines.append(f"- outcome_unknown in this process: {key}")
    if len(uncertain) > 10:
        lines.append(f"- ... {len(uncertain) - 10} more uncertain operation(s)")
    note = (
        "[RECOVERY - unfinished side effect(s) from an earlier interrupted turn]\n"
        + "\n".join(lines)
        + "\nDo not replay these operations automatically. Inspect them with "
        "/recovery and confirm with the user whether the side effect actually "
        "happened before trying again."
    )
    status = str(info.get("message") or "unfinished operation(s) need review")
    return note, f"recovery: {status}"


def _read_file_stamp(P: Any, raw_path: Any) -> tuple[str, str]:
    """Return (resolved path key, size:mtime_ns stamp) for an existing file."""
    try:
        resolved = P.resolve(raw_path)
        stat = resolved.stat()
        if not resolved.is_file():
            return "", ""
        return str(resolved), f"{stat.st_size}:{stat.st_mtime_ns}"
    except Exception:
        return "", ""


_READ_NOTE_DOUBLED_RX = re.compile(r"^(\[read_file\])(?:\s+\1)+")


def _norm_path_text(value: Any) -> str:
    """Normalise a path for exact header comparison (case per platform)."""
    text = " ".join(str(value or "").strip().split())
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(text))


def _read_note_path(note: Any) -> str:
    """Extract `path=...` from a `[read_file]` note header, or ''."""
    text = str(note or "").strip()
    if not text:
        return ""
    first = text.splitlines()[0].strip()
    first = _READ_NOTE_DOUBLED_RX.sub(r"\1", first)
    if not first.startswith("[read_file]"):
        return ""
    rest = first[len("[read_file]"):].strip()
    if not rest.startswith("path="):
        return ""
    value = rest[len("path="):]
    for key in ("folder", "query", "url", "command"):
        marker = f" {key}="
        cut = value.find(marker)
        if cut != -1:
            value = value[:cut]
    return value.strip()


def _path_text_matches(note_path: str, candidates: set[str]) -> bool:
    target = _norm_path_text(note_path)
    if not target:
        return False
    for candidate in candidates:
        if target == candidate:
            return True
        if "..." in target:
            left, right = target.split("...", 1)
            if left and right and candidate.startswith(left) and candidate.endswith(right):
                return True
    return False


def _prior_read_note(notes: list[str], raw_path: Any, resolved: str) -> str:
    """Find the newest earlier read_file note that matches this path."""
    needles = {
        _norm_path_text(raw_path),
        _norm_path_text(resolved),
    }
    needles.discard("")
    if not needles:
        return ""
    for note in reversed(list(notes or [])):
        text = str(note or "").strip()
        if not text:
            continue
        note_path = _read_note_path(text)
        if not note_path:
            continue
        if _path_text_matches(note_path, needles):
            if "...[trimmed]" in text:
                return ""
            return text
    return ""


def _build_usage(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    context_limit: int,
    estimated: bool,
    model: str,
    prompt_tokens_total: Optional[int] = None,
    eval_duration_ms: Optional[float] = None,
    prompt_eval_duration_ms: Optional[float] = None,
    duration_ms: Optional[float] = None,
    model_calls: Optional[int] = None,
    tool_rounds: Optional[int] = None,
    tool_calls: Optional[int] = None,
    cache_hits: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    try:
        prompt = max(0, int(prompt_tokens or 0))
        completion = max(0, int(completion_tokens or 0))
        limit = max(0, int(context_limit or 0))
        prompt_total = (
            None if prompt_tokens_total is None
            else max(0, int(prompt_tokens_total or 0))
        )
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
    if prompt_total is not None:
        # prompt_tokens is the latest real call's context occupancy; this
        # additive field is the sum of every real prompt count in the turn.
        usage["prompt_tokens_total"] = max(prompt, prompt_total)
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
    # P4-6: per-turn telemetry is additive scalar metadata only (never tool
    # arguments, paths or file contents).
    if duration_ms is not None and not isinstance(duration_ms, bool):
        try:
            total_ms = float(duration_ms)
        except (TypeError, ValueError):
            total_ms = float("nan")
        if math.isfinite(total_ms) and total_ms >= 0:
            usage["duration_ms"] = int(round(total_ms))
    for key, value in (
        ("model_calls", model_calls),
        ("tool_rounds", tool_rounds),
        ("tool_calls", tool_calls),
        ("cache_hits", cache_hits),
    ):
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            if value >= 0:
                usage[key] = value
            continue
        if (
            isinstance(value, float)
            and math.isfinite(value)
            and value >= 0
            and value.is_integer()
        ):
            usage[key] = int(value)
    return usage


# --------------------------------------------------------------------------- #
# Study workspace store (subjects linked to folders, units as subchats)
# --------------------------------------------------------------------------- #


STUDY_UNIT_ID_PREFIX = "unit-"
STUDY_SUBJECT_ID_PREFIX = "study-"


class StudyStore:
    """Atomic JSON store for study subjects and their unit subchats.

    A subject is a name linked to a real folder; the folder is the read/write
    sandbox for every unit conversation under it. A unit is a subchat with an
    optional linked file and its own PARTH conversation id.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {"version": 1, "subjects": []}
        self.warnings: list[str] = []
        self._load()

    def _quarantine_corrupt_locked(self, reason: str) -> None:
        backup = self.path.with_name(
            f"{self.path.name}.corrupt-{int(time.time())}-{uuid.uuid4().hex[:8]}"
        )
        try:
            self.path.replace(backup)
        except OSError as exc:
            self.warnings.append(
                f"Study data at {self.path.name} is unreadable ({reason}) and "
                f"could not be quarantined: {exc}. The original file was kept."
            )
            return
        self.warnings.append(
            f"Study data was unreadable ({reason}); the original file was "
            f"preserved as {backup.name} and an empty subject list was loaded."
        )

    def _load(self) -> None:
        try:
            if not self.path.is_file():
                return
            text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            self.warnings.append(
                f"Could not read study data at {self.path.name}: {exc}. "
                "The original file was kept."
            )
            return
        try:
            raw = json.loads(text)
            subjects = raw.get("subjects") if isinstance(raw, dict) else None
            if not isinstance(subjects, list):
                raise ValueError("subjects must be a list")
            clean = []
            for row in subjects:
                if not isinstance(row, dict):
                    continue
                sid = row.get("id")
                name = row.get("name")
                folder = row.get("folder")
                if not (isinstance(sid, str) and sid.strip()):
                    continue
                if not (isinstance(name, str) and name.strip()):
                    continue
                if not (isinstance(folder, str) and folder.strip()):
                    continue
                units = []
                for unit in row.get("units") or []:
                    if not isinstance(unit, dict):
                        continue
                    uid = unit.get("id")
                    if not (isinstance(uid, str) and uid.strip()):
                        continue
                    units.append({
                        "id": uid,
                        "title": str(unit.get("title") or "Unit"),
                        "file": str(unit.get("file") or ""),
                        "conversation_id": str(unit.get("conversation_id") or ""),
                        "created_at": unit.get("created_at") or 0,
                        "updated_at": unit.get("updated_at") or 0,
                    })
                clean.append({
                    "id": sid,
                    "name": name.strip(),
                    "folder": folder,
                    "created_at": row.get("created_at") or 0,
                    "updated_at": row.get("updated_at") or 0,
                    "units": units,
                })
            self._data = {"version": 1, "subjects": clean}
        except (ValueError, TypeError) as exc:
            self._quarantine_corrupt_locked(str(exc))
            self._data = {"version": 1, "subjects": []}

    def _save_locked(self) -> None:
        temp: Optional[Path] = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(
                f"{self.path.name}.tmp-{uuid.uuid4().hex[:10]}"
            )
            payload = json.dumps(self._data, ensure_ascii=False, separators=(",", ":"))
            with temp.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp, self.path)
        except OSError as exc:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            raise BackendUnavailable(
                f"Could not persist study subjects: {exc}", "store_error"
            ) from exc

    def _public_subject_locked(self, subject: dict[str, Any]) -> dict[str, Any]:
        folder = str(subject.get("folder") or "")
        folder_path = Path(folder) if folder else None
        public = {
            "id": subject["id"],
            "name": subject["name"],
            "folder": folder,
            "folder_exists": bool(folder_path and folder_path.is_dir()),
            "created_at": subject.get("created_at") or 0,
            "updated_at": subject.get("updated_at") or 0,
            "units": [],
        }
        for unit in subject.get("units") or []:
            item = copy.deepcopy(unit)
            raw_file = str(item.get("file") or "")
            if raw_file:
                try:
                    item["file_exists"] = Path(raw_file).is_file()
                except OSError:
                    item["file_exists"] = False
            public["units"].append(item)
        return public

    def list_subjects(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public_subject_locked(s) for s in self._data["subjects"]]

    def get_subject(self, subject_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            subject = next(
                (s for s in self._data["subjects"] if s.get("id") == subject_id),
                None,
            )
            return copy.deepcopy(subject) if subject is not None else None

    def add_subject(self, name: str, folder: str) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ProtocolError(
                400, "invalid_request", "Subject name is required", {"field": "name"}
            )
        if len(clean_name) > MAX_TITLE_CHARS:
            clean_name = clean_name[:MAX_TITLE_CHARS].rstrip()
        raw_folder = str(folder or "").strip()
        if not raw_folder:
            raise ProtocolError(
                400, "invalid_request", "Folder path is required", {"field": "folder"}
            )
        try:
            resolved = Path(raw_folder).expanduser().resolve()
        except OSError as exc:
            raise ProtocolError(
                400, "invalid_request", f"Invalid folder path: {exc}", {"field": "folder"}
            ) from exc
        if not resolved.is_dir():
            raise ProtocolError(
                400, "invalid_request", f"Folder not found: {resolved}", {"field": "folder"}
            )
        now = _now_secs()
        subject = {
            "id": f"{STUDY_SUBJECT_ID_PREFIX}{uuid.uuid4().hex[:12]}",
            "name": clean_name,
            "folder": str(resolved),
            "created_at": now,
            "updated_at": now,
            "units": [],
        }
        with self._lock:
            self._data["subjects"].append(subject)
            self._save_locked()
            return self._public_subject_locked(subject)

    def delete_subject(self, subject_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            index = next(
                (i for i, s in enumerate(self._data["subjects"]) if s.get("id") == subject_id),
                None,
            )
            if index is None:
                return None
            removed = self._data["subjects"].pop(index)
            self._save_locked()
            return copy.deepcopy(removed)

    def add_unit(
        self,
        subject_id: str,
        title: str,
        file: str,
        conversation_id: str,
        unit_id: Optional[str] = None,
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        raw_file = str(file or "").strip()
        if not clean_title:
            clean_title = Path(raw_file).stem if raw_file else "Unit"
        if len(clean_title) > MAX_TITLE_CHARS:
            clean_title = clean_title[:MAX_TITLE_CHARS].rstrip()
        with self._lock:
            subject = next(
                (s for s in self._data["subjects"] if s.get("id") == subject_id),
                None,
            )
            if subject is None:
                raise ProtocolError(
                    404, "not_found", f"Study subject {subject_id!r} was not found"
                )
            folder = str(subject.get("folder") or "")
            resolved_file = ""
            if raw_file:
                try:
                    candidate = Path(raw_file).expanduser()
                    if not candidate.is_absolute() and folder:
                        candidate = Path(folder) / candidate
                    resolved_file = str(candidate.resolve())
                except OSError:
                    resolved_file = raw_file
            now = _now_secs()
            uid = unit_id or f"{STUDY_UNIT_ID_PREFIX}{uuid.uuid4().hex[:12]}"
            unit = {
                "id": uid,
                "title": clean_title,
                "file": resolved_file,
                "conversation_id": conversation_id,
                "created_at": now,
                "updated_at": now,
            }
            subject.setdefault("units", []).append(unit)
            subject["updated_at"] = now
            self._save_locked()
            public = self._public_subject_locked(subject)
            return next((u for u in public["units"] if u["id"] == uid), unit)

    def delete_unit(self, subject_id: str, unit_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            subject = next(
                (s for s in self._data["subjects"] if s.get("id") == subject_id),
                None,
            )
            if subject is None:
                return None
            units = subject.get("units") or []
            index = next(
                (i for i, u in enumerate(units) if u.get("id") == unit_id),
                None,
            )
            if index is None:
                return None
            removed = units.pop(index)
            subject["updated_at"] = _now_secs()
            self._save_locked()
            return copy.deepcopy(removed)

    def context_for(
        self, subject_id: str, unit_id: str
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            subject = next(
                (s for s in self._data["subjects"] if s.get("id") == subject_id),
                None,
            )
            if subject is None:
                return None
            unit = next(
                (u for u in subject.get("units") or [] if u.get("id") == unit_id),
                None,
            )
            if unit is None:
                return None
            folder = str(subject.get("folder") or "")
            file_path = str(unit.get("file") or "")
            return {
                "subject_id": subject_id,
                "subject_name": subject.get("name") or "",
                "folder": folder,
                "folder_exists": bool(folder and Path(folder).is_dir()),
                "unit_id": unit_id,
                "unit_title": unit.get("title") or "Unit",
                "file": file_path,
                "file_exists": bool(file_path and Path(file_path).is_file()),
            }


def _study_context_text(context: dict[str, Any]) -> str:
    lines = [
        "[STUDY WORKSPACE - folder sandbox]",
        f"Subject: {context.get('subject_name') or 'Study'}",
        f"Folder (read/write): {context.get('folder') or '(missing)'}",
        f"Unit: {context.get('unit_title') or 'Unit'}",
    ]
    folder = str(context.get("folder") or "")
    if folder and not context.get("folder_exists"):
        lines.append(
            "This linked folder is missing on disk. Say so plainly instead of "
            "writing files somewhere else."
        )
    file_path = str(context.get("file") or "")
    if file_path:
        state_note = "exists" if context.get("file_exists") else "missing"
        lines.append(f"Linked file: {file_path} ({state_note})")
    lines.append(
        "Work inside this folder: read materials with your tools and write any notes, "
        "guides or files there. Ground every fact in tool output you actually have "
        "(including [EARLIER TOOL RESULTS]); never claim to have read a file that is not "
        "in that output, and never invent numbers or quotes. Explain clearly, using compact "
        "Markdown tables, numbered worked steps and LaTeX formulas when they make the "
        "explanation easier to follow."
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# AgentsBackend
# --------------------------------------------------------------------------- #

_DEFAULT_PREFS: dict[str, Any] = {
    "model": None,
    "tools": True,
    "think": False,
    "think_ok": True,
    "confirm": False,
    "cwd": None,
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
    if isinstance(raw.get("confirm"), bool):
        prefs["confirm"] = raw["confirm"]
    cwd = raw.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        prefs["cwd"] = cwd.strip()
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
        self.study_store = StudyStore(self._data_dir / "study_subjects.json")
        self._runners = {k.lower(): v for k, v in (runners or {}).items()}
        self._configured = {"PARTH": False, "NALA": False}
        self._prefs_lock = threading.RLock()
        self._prefs_path = self._data_dir / "desktop_settings.json"
        self._prefs = self._load_prefs()
        self._last_upload_prune = 0.0
        self._prune_uploads_lazy(force=True)

    # -- persisted desktop preferences (model, tools/think, cwd) -- #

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
            _configure_parth_dirs(P, self._data_dir, self.store.path)
            self._configured["PARTH"] = True

    def _effective_parth_model(self, P: Any) -> str:
        configured = self._prefs.get("model")
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
        return _parth_model(P)

    def _sync_parth_prefs_after_turn(self, P: Any, *, save_cwd: bool = True) -> None:
        """Persist PARTH mutations (slash settings, think probe, cwd) after a turn."""
        try:
            with self._prefs_lock:
                changes: dict[str, Any] = {}
                for key in ("think", "think_ok", "confirm"):
                    value = bool(P.state.get(key, self._prefs.get(key)))
                    if value != bool(self._prefs.get(key)):
                        changes[key] = value
                if save_cwd:
                    cwd = P.state.get("cwd")
                    try:
                        resolved = str(Path(cwd).expanduser().resolve()) if cwd else None
                    except (OSError, TypeError, ValueError):
                        resolved = None
                    if resolved:
                        saved_cwd = None if Path(resolved) == _workspace_root() else resolved
                        if saved_cwd != self._prefs.get("cwd"):
                            changes["cwd"] = saved_cwd
                if changes:
                    self._update_prefs_locked(**changes)
        except Exception:
            pass

    def runtime_warnings(self) -> list[str]:
        warnings: list[str] = []
        for source in (self.study_store, self.store):
            raw = getattr(source, "warnings", None)
            if not isinstance(raw, list):
                continue
            for warning in raw:
                text = str(warning or "").strip()
                if text and text not in warnings:
                    warnings.append(text)
        return warnings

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
        return {"ok": True, "subjects": self.study_store.list_subjects()}

    def study_action(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
        if action == "add_subject":
            name = payload.get("name")
            folder = payload.get("folder")
            if not isinstance(name, str) or not isinstance(folder, str):
                raise ProtocolError(
                    400,
                    "invalid_request",
                    "name and folder must be strings",
                    {"field": "name"},
                )
            subject = self.study_store.add_subject(name, folder)
            return {
                "ok": True,
                "message": f"Subject '{subject['name']}' linked to {subject['folder']}.",
                "state": self.study_state(),
            }
        if action == "delete_subject":
            subject_id = payload.get("subject_id")
            if not isinstance(subject_id, str) or not subject_id.strip():
                raise ProtocolError(
                    400,
                    "invalid_request",
                    "subject_id is required",
                    {"field": "subject_id"},
                )
            removed = self.study_store.delete_subject(subject_id.strip())
            if removed is None:
                raise ProtocolError(
                    404, "not_found", f"Study subject {subject_id!r} was not found"
                )
            removed_ids: list[str] = []
            for unit in removed.get("units") or []:
                conversation_id = str(unit.get("conversation_id") or "")
                if conversation_id and self.store.delete_conversation(conversation_id):
                    removed_ids.append(conversation_id)
            return {
                "ok": True,
                "message": f"Subject '{removed.get('name', '')}' deleted.",
                "state": self.study_state(),
                "removed_conversation_ids": removed_ids,
            }
        if action == "add_unit":
            subject_id = payload.get("subject_id")
            title = payload.get("title")
            file = payload.get("file", "")
            if title is None:
                title = ""
            if not isinstance(subject_id, str) or not subject_id.strip():
                raise ProtocolError(
                    400,
                    "invalid_request",
                    "subject_id is required",
                    {"field": "subject_id"},
                )
            if not isinstance(title, str) or not isinstance(file, str):
                raise ProtocolError(
                    400,
                    "invalid_request",
                    "title and file must be strings",
                    {"field": "title"},
                )
            subject_id = subject_id.strip()
            subject = self.study_store.get_subject(subject_id)
            if subject is None:
                raise ProtocolError(
                    404, "not_found", f"Study subject {subject_id!r} was not found"
                )
            clean_title = title.strip() or (
                Path(file.strip()).stem if file.strip() else "Unit"
            )
            clean_title = clean_title[:MAX_TITLE_CHARS].rstrip()
            unit_id = f"{STUDY_UNIT_ID_PREFIX}{uuid.uuid4().hex[:12]}"
            conversation_title = (
                f"{subject.get('name') or 'Study'} - {clean_title}"[:MAX_TITLE_CHARS]
            )
            conversation = self.store.create_conversation(
                "parth",
                conversation_title,
                study={"subject_id": subject_id, "unit_id": unit_id},
            )
            try:
                unit = self.study_store.add_unit(
                    subject_id,
                    clean_title,
                    file,
                    conversation["id"],
                    unit_id=unit_id,
                )
            except Exception:
                try:
                    self.store.delete_conversation(conversation["id"])
                except Exception:
                    pass
                raise
            return {
                "ok": True,
                "message": f"Unit '{unit['title']}' added.",
                "state": self.study_state(),
                "conversation": conversation,
            }
        if action == "delete_unit":
            subject_id = payload.get("subject_id")
            unit_id = payload.get("unit_id")
            if not isinstance(subject_id, str) or not isinstance(unit_id, str):
                raise ProtocolError(
                    400,
                    "invalid_request",
                    "subject_id and unit_id must be strings",
                    {"field": "unit_id"},
                )
            removed = self.study_store.delete_unit(subject_id.strip(), unit_id.strip())
            if removed is None:
                raise ProtocolError(404, "not_found", "Study unit was not found")
            conversation_id = str(removed.get("conversation_id") or "")
            removed_ids = []
            if conversation_id and self.store.delete_conversation(conversation_id):
                removed_ids.append(conversation_id)
            return {
                "ok": True,
                "message": f"Unit '{removed.get('title', '')}' deleted.",
                "state": self.study_state(),
                "removed_conversation_ids": removed_ids,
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
                _configure_parth_dirs(P, self._data_dir, self.store.path)
                self._configured["PARTH"] = True
            workspace = _workspace_root()
            prefs = self._prefs_snapshot()
            model = self._effective_parth_model(P)
            study_meta = self.store.get_conversation_study(request.conversation_id)
            study_ctx = (
                self.study_store.context_for(
                    study_meta["subject_id"], study_meta["unit_id"]
                )
                if study_meta
                else None
            )
            prior_notes = self.store.tool_notes(request.conversation_id)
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
                        saved_cwd = prefs.get("cwd")
                        cwd = workspace
                        if study_ctx and study_ctx.get("folder_exists"):
                            try:
                                cwd = Path(study_ctx["folder"])
                            except (OSError, TypeError, ValueError):
                                cwd = workspace
                        elif isinstance(saved_cwd, str) and saved_cwd.strip():
                            try:
                                candidate = Path(saved_cwd).expanduser().resolve()
                                if candidate.is_dir():
                                    cwd = candidate
                            except OSError:
                                pass
                        P.state["cwd"] = cwd
                        # A study turn confines every path tool and command to
                        # the linked subject folder; a regular turn clears the
                        # flag so full access is unchanged (S5).
                        P.state["sandbox"] = bool(
                            study_ctx and study_ctx.get("folder_exists")
                        )
                        # Full access, auto mode by default: normal file writes
                        # and commands run without an approval card; /confirm on
                        # opts into approval cards, and protected paths or
                        # untrusted-content safety checks can still ask.
                        P.state["confirm"] = bool(prefs.get("confirm", False))
                        P.state["confirm_ui"] = approve
                        P.state["speak"] = False
                        P.state["ui"] = False
                        P.state["tools"] = bool(prefs.get("tools", True))
                        P.state["model"] = model
                        P.state["think"] = bool(prefs.get("think", False))
                        P.state["think_ok"] = bool(prefs.get("think_ok", True))
                        P.state["untrusted"] = _load_conversation_untrusted(
                            self.store,
                            request.conversation_id,
                            int(P.state.get("turn") or 0),
                        )
                        P.state["tainted"] = bool(
                            P.guard.pending(P.state)
                        ) if P.state["untrusted"] else False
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
                            return self._parth_loop(
                                P,
                                request,
                                history,
                                tool_ctx,
                                study_context=study_ctx,
                                prior_notes=prior_notes,
                            )
                        finally:
                            try:
                                self.store.save_untrusted_records(
                                    request.conversation_id,
                                    P.state.get("untrusted") or [],
                                )
                            except Exception:
                                pass
                            self._sync_parth_prefs_after_turn(
                                P, save_cwd=not bool(study_ctx)
                            )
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
        *,
        study_context: Optional[dict[str, Any]] = None,
        prior_notes: Optional[list[str]] = None,
    ) -> TurnResult:
        P.new_turn()
        started = time.monotonic()
        study_text = _study_context_text(study_context) if study_context else ""
        extra_command = self._parth_desktop_command(P, request)
        if extra_command is not None:
            return extra_command
        # The desktop sends typed /commands as ordinary turn text; handle /docs
        # here instead of letting the model guess what "/docs add <path>" means.
        stripped = str(request.text or "").strip()
        parts = stripped.split(maxsplit=1)
        if parts and parts[0].lower() == "/docs":
            arg = parts[1].strip() if len(parts) > 1 else ""
            try:
                cmd_reply = str(P.docs_command(arg))
            except Exception as exc:
                cmd_reply = f"Document command failed: {exc}"
            if cmd_reply and callable(getattr(request, "emit_delta", None)):
                request.emit_delta(cmd_reply)
            return TurnResult(reply=cmd_reply, trace=[])
        if parts and parts[0].lower() in getattr(P, "_DESKTOP_COMMANDS", ()):
            try:
                cmd_reply = P.parth_command(stripped)
            except Exception as exc:
                cmd_reply = f"Command failed: {exc}"
            if cmd_reply is not None:
                if cmd_reply and callable(getattr(request, "emit_delta", None)):
                    request.emit_delta(cmd_reply)
                return TurnResult(reply=cmd_reply, trace=[])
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
        store = getattr(self, "store", None)
        if store is not None:
            stored_summary = store.conversation_summary(request.conversation_id)
        else:
            stored_summary = {"text": "", "upto": 0}
        msgs, summary, summary_upto = P.compact_incremental(
            list(history), stored_summary["text"], stored_summary["upto"]
        )
        if store is not None and (
            summary != stored_summary["text"]
            or summary_upto != stored_summary["upto"]
        ):
            try:
                store.save_conversation_summary(
                    request.conversation_id, summary, summary_upto
                )
            except BackendUnavailable:
                pass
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

        recovery_note, recovery_status = _recovery_notice(
            P, str(getattr(request, "conversation_id", "") or "")
        )
        if recovery_status:
            on_status(recovery_status)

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
            prev_hooks = (
                P.state.get("on_status"),
                P.state.get("cancel_check"),
                P.state.get("cancel_event"),
            )
            P.state["on_status"] = on_status
            P.state["cancel_check"] = check_cancel
            P.state["cancel_event"] = getattr(request, "cancel_event", None)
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
                P.state["on_status"], P.state["cancel_check"], P.state["cancel_event"] = prev_hooks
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
        check_cancel()
        auto_ctx = P.build_auto_context(
            request.text, on_status=on_status, ledger=ledger
        )
        check_cancel()
        web_ctx = auto_ctx.get("web", "") if tools_on else ""
        file_ctx = auto_ctx.get("files", "") if tools_on else ""
        selector = getattr(P, "select_tools", None)
        selected_tools = (
            selector(request.text) if callable(selector) else P.TOOLS
        ) if tools_on else None

        trace: list[dict[str, Any]] = []
        turn_notes: list[str] = []
        arg_retries: dict[str, int] = {}
        arg_stopped: set[str] = set()
        try:
            prior_stamps = self.store.read_stamps(request.conversation_id)
        except Exception:
            prior_stamps = {}
        new_stamps: dict[str, str] = {}
        final_text, seen = "", {}
        final_truncated = False
        settled: list[str] = []
        answered = False
        turn_chars = 0
        streamed = [False]
        # E2: accepted visible assistant text from each round (pre-tool
        # narration, then the final answer), in the order the person saw it.
        visible_segments: list[str] = []
        usage_tracker: dict[str, Any] = {
            "prompt_tokens": 0,
            "prompt_tokens_total": 0,
            "completion_tokens": 0,
            "estimated": False,
            "last_messages": msgs,
            "model_calls": 0,
            "tool_rounds": 0,
            "tool_calls": 0,
            "cache_hits": 0,
            "eval_duration_ns": 0,
            "prompt_eval_duration_ns": 0,
        }

        def record_call_usage(
            prompt_count: int,
            eval_count: int,
            eval_duration_ns: int = 0,
            prompt_eval_duration_ns: int = 0,
        ) -> None:
            usage_tracker["model_calls"] += 1
            if eval_duration_ns:
                usage_tracker["eval_duration_ns"] += eval_duration_ns
            if prompt_eval_duration_ns:
                usage_tracker["prompt_eval_duration_ns"] += prompt_eval_duration_ns
            if prompt_count:
                count = int(prompt_count)
                usage_tracker["prompt_tokens"] = count
                usage_tracker["prompt_tokens_total"] += count
            else:
                usage_tracker["estimated"] = True
            if eval_count:
                usage_tracker["completion_tokens"] += int(eval_count)
            else:
                usage_tracker["estimated"] = True

        policy = P.TurnPolicy(
            request.text, prior_answer, file_ctx, web_ctx, tools_on=tools_on,
            ledger=ledger, messages=msgs,
            chat_found=auto_ctx.get("chat_found"),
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
                ctx = P.context_message(
                    cont, summary, ledger, tool_notes=prior_notes,
                    auto_context=auto_ctx,
                )
                if study_text:
                    ctx = {"role": "system", "content": ctx["content"] + "\n\n" + study_text}
                if recovery_note:
                    ctx = {
                        "role": "system",
                        "content": ctx["content"] + "\n\n" + recovery_note,
                    }
                call = P.fit_for_call(cont, sys_text, ctx["content"])
                push("\n\n")
                piece: list[str] = []
                generated = 0
                call_prompt = 0
                call_eval = 0
                call_eval_ns = 0
                call_prompt_ns = 0
                usage_messages = [{"role": "system", "content": sys_text}] + call + [ctx]
                usage_tracker["last_messages"] = usage_messages
                for chunk in P.chat_stream(
                    think=False,
                    model=P.state["model"],
                    messages=usage_messages,
                    keep_alive=_parth_keep_alive(P),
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
                    if getattr(chunk, "eval_duration", None):
                        try:
                            call_eval_ns = max(0, int(chunk.eval_duration))
                        except (TypeError, ValueError):
                            pass
                    if getattr(chunk, "prompt_eval_duration", None):
                        try:
                            call_prompt_ns = max(0, int(chunk.prompt_eval_duration))
                        except (TypeError, ValueError):
                            pass
                record_call_usage(
                    call_prompt, call_eval, call_eval_ns, call_prompt_ns
                )
                part = "".join(piece).strip()
                if not part:
                    break
                text = text.rstrip() + "\n\n" + part
                current_msgs[-1]["content"] = text
                if generated < P.MAX_REPLY_TOKENS:
                    break
                on_status("reply was long - still writing...")
            return text

        def answer_from_gathered_results() -> str:
            """After the tool-round budget, ask for a final answer without tools."""
            check_cancel()
            on_status("answering from the tool results...")
            sys_text = P.system_prompt()
            ctx = P.context_message(
                msgs, summary, ledger, tool_notes=prior_notes,
                auto_context=auto_ctx,
            )
            if study_text:
                ctx = {"role": "system", "content": ctx["content"] + "\n\n" + study_text}
            if recovery_note:
                ctx = {
                    "role": "system",
                    "content": ctx["content"] + "\n\n" + recovery_note,
                }
            limit_note = (
                "[TOOL LIMIT] You have reached the tool-step limit for this turn. "
                "Do not call any more tools. Answer the user's request now using "
                "only the tool results and conversation above. If a needed detail "
                "is missing, say so plainly instead of guessing."
            )
            ctx = {"role": "system", "content": ctx["content"] + "\n\n" + limit_note}
            call_msgs = P.fit_for_call(msgs, sys_text, ctx["content"])
            full_call = [{"role": "system", "content": sys_text}] + call_msgs + [ctx]
            usage_tracker["last_messages"] = full_call
            parts: list[str] = []
            call_prompt = 0
            call_eval = 0
            call_eval_ns = 0
            call_prompt_ns = 0
            try:
                for chunk in P.chat_stream(
                    think=False,
                    model=P.state["model"],
                    messages=full_call,
                    tools=None,
                    keep_alive=_parth_keep_alive(P),
                    options={
                        "num_ctx": P.state["ctx"],
                        "temperature": P.TEMPERATURE,
                        "num_predict": P.MAX_REPLY_TOKENS,
                    },
                ):
                    check_cancel()
                    m = chunk.message
                    if m and getattr(m, "content", None):
                        parts.append(m.content)
                    if getattr(chunk, "prompt_eval_count", None):
                        P.state["prompt_tokens"] = chunk.prompt_eval_count
                        P.state["usage_estimated"] = False
                        call_prompt = int(chunk.prompt_eval_count)
                    if getattr(chunk, "eval_count", None):
                        P.state["eval_tokens"] = chunk.eval_count
                        call_eval = int(chunk.eval_count)
                    if getattr(chunk, "eval_duration", None):
                        try:
                            call_eval_ns = max(0, int(chunk.eval_duration))
                        except (TypeError, ValueError):
                            pass
                    if getattr(chunk, "prompt_eval_duration", None):
                        try:
                            call_prompt_ns = max(0, int(chunk.prompt_eval_duration))
                        except (TypeError, ValueError):
                            pass
            except TurnCancelled:
                raise
            except Exception:
                return ""
            record_call_usage(call_prompt, call_eval, call_eval_ns, call_prompt_ns)
            text = "".join(parts).strip()
            return re.sub(
                r"<tool_response>.*?(?:</tool_response>|$)", "", text, flags=re.DOTALL
            ).strip()

        for round_no in range(P.MAX_TOOL_ROUNDS):
            check_cancel()
            if round_no and streamed[0]:
                on_delta("\n\n")
            sys_text = P.system_prompt()
            ctx = P.context_message(
                msgs, summary, ledger, tool_notes=prior_notes,
                auto_context=auto_ctx,
            )
            if study_text:
                ctx = {"role": "system", "content": ctx["content"] + "\n\n" + study_text}
            if recovery_note:
                ctx = {
                    "role": "system",
                    "content": ctx["content"] + "\n\n" + recovery_note,
                }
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
                call_eval_ns = 0
                call_prompt_ns = 0
                for chunk in P.chat_stream(
                    think=False if attempt else None,
                    model=P.state["model"],
                    messages=full_call,
                    tools=selected_tools,
                    keep_alive=_parth_keep_alive(P),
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
                        # Stream tool-enabled content live too; LivePrinter
                        # hides only raw tool-call markup (E2).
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
                    if getattr(chunk, "eval_duration", None):
                        try:
                            call_eval_ns = max(0, int(chunk.eval_duration))
                        except (TypeError, ValueError):
                            pass
                    if getattr(chunk, "prompt_eval_duration", None):
                        try:
                            call_prompt_ns = max(0, int(chunk.prompt_eval_duration))
                        except (TypeError, ValueError):
                            pass
                record_call_usage(
                    call_prompt, call_eval, call_eval_ns, call_prompt_ns
                )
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
            # Strip only explicit raw tool-call markup; ordinary prose stays.
            if "<tool_call" in text:
                text = re.sub(
                    r"<tool_call>.*?(?:</tool_call>|$)", "", text, flags=re.DOTALL
                ).strip()
            if not calls:
                if policy.retry(text):
                    continue
                before_settle = text
                text, settled = policy.settle(text)
                if "repeat_stop" in settled:
                    on_status("stopped a repeated answer")
                answered = True
                # Content was streamed live above; only emit text that settle
                # appended (e.g. a partial-read note), never the answer again.
                if text.startswith(before_settle) and len(text) > len(before_settle):
                    push(text[len(before_settle):])
                if text:
                    visible_segments.append(text)
            elif text:
                # E2: keep pre-tool narration when the round also calls a tool.
                visible_segments.append(text)
            entry: dict[str, Any] = {
                "role": "assistant",
                "content": text,
            }
            if calls:
                entry["tool_calls"] = [
                    {"function": {"name": n, "arguments": a}} for n, a in calls
                ]
            msgs.append(entry)
            final_text, final_truncated = text, truncated
            if not calls:
                break
            usage_tracker["tool_rounds"] += 1
            for name, args in calls:
                check_cancel()
                usage_tracker["tool_calls"] += 1
                sig = (name, json.dumps(args, sort_keys=True, default=str))
                seen[sig] = seen.get(sig, 0) + 1
                resolved_path, file_stamp = "", ""
                reused_note = ""
                if (
                    name == "read_file"
                    and isinstance(args, dict)
                    and args.get("path")
                ):
                    resolved_path, file_stamp = _read_file_stamp(P, args["path"])
                    if file_stamp and prior_stamps.get(resolved_path) == file_stamp:
                        reused_note = _prior_read_note(
                            prior_notes or [], args.get("path"), resolved_path
                        )
                if name in arg_stopped:
                    result: Any = P.label_result(
                        name, args, argument_retry_blocked(name)
                    )
                elif seen[sig] >= 2:
                    usage_tracker["cache_hits"] += 1
                    result = P.DUPLICATE_CALL
                elif reused_note:
                    usage_tracker["cache_hits"] += 1
                    result = P.label_result(
                        name,
                        args,
                        "Already read earlier in this conversation and the file has "
                        "not changed. Reuse the earlier [EARLIER TOOL RESULTS] note "
                        "instead of re-reading it.",
                    )
                    result, turn_chars = P.trim_tool_output(result, turn_chars)
                    P.note_tool_evidence(name, args, reused_note, ledger)
                    policy.tool_ran(name, args)
                    call_id = f"call-{uuid.uuid4().hex[:16]}"
                    request.emit_tool_call(call_id, str(name), _safe_args(args))
                    status = "error" if _is_tool_error(result) else "done"
                    first = next(
                        (ln for ln in str(result).splitlines() if ln.strip()), ""
                    )
                    request.emit_tool_result(
                        call_id, str(name), status, _trace_line(first, 240)
                    )
                else:
                    raw_result = run_tool(name, args)
                    raw_result = track_argument_retry(
                        name, raw_result, arg_retries, arg_stopped
                    )
                    policy.note_action(name, args, raw_result)
                    result = P.label_result(name, args, raw_result)
                    result, turn_chars = P.trim_tool_output(result, turn_chars)
                    P.note_tool_evidence(name, args, result, ledger)
                    policy.tool_ran(name, args)
                    if (name in P.STATE_MUTATING_TOOLS
                            and not P.reliability.result_is_error(raw_result)):
                        # N5: the world changed, so an identical later call is
                        # a legitimate repeat; identical reads stay deduped.
                        seen.clear()
                    note_text = str(result).strip()
                    note_trimmed = (
                        len(note_text) > ConversationStore.MAX_TOOL_NOTE_CHARS
                    )
                    if note_trimmed:
                        note_text = (
                            note_text[: ConversationStore.MAX_TOOL_NOTE_CHARS]
                            + "...[trimmed]"
                        )
                    if name == "read_file" and file_stamp and not note_trimmed:
                        try:
                            read_state = P.read_status(result)[0]
                        except Exception:
                            read_state = ""
                        if read_state in ("full", "empty"):
                            new_stamps[resolved_path] = file_stamp
                    if note_text:
                        turn_notes.append(note_text)
                first = next((ln for ln in str(result).splitlines() if ln.strip()), "")
                trace.append({"tool": name, "result": _trace_line(first)})
                msgs.append({"role": "tool", "tool_name": name, "content": str(result)})

        limit_answered = False
        if trace and not answered:
            limit_text = answer_from_gathered_results()
            check_cancel()
            if limit_text:
                final_text = limit_text
                final_truncated = False
                limit_answered = True

        if turn_notes or new_stamps:
            try:
                if turn_notes:
                    self.store.append_tool_notes(
                        getattr(request, "conversation_id", ""), turn_notes
                    )
                if new_stamps:
                    self.store.record_read_stamps(
                        getattr(request, "conversation_id", ""), new_stamps
                    )
            except Exception:
                pass
        check_cancel()
        if not answered:
            before_settle = final_text
            final_text, settled = policy.settle(final_text)
            if settled and final_text:
                msgs.append({"role": "assistant", "content": final_text})
                if "repeat_stop" in settled:
                    on_status("stopped a repeated answer")
            if limit_answered and final_text:
                if streamed[0] and visible_segments:
                    on_delta("\n\n")
                push(final_text)
                if not visible_segments or visible_segments[-1] != final_text:
                    visible_segments.append(final_text)
            elif settled and final_text:
                if (
                    not visible_segments
                    or visible_segments[-1] != final_text
                ):
                    visible_segments.append(final_text)
            elif final_text and not visible_segments:
                visible_segments.append(final_text)
            elif (
                not visible_segments
                and before_settle
                and final_text == before_settle
            ):
                visible_segments.append(final_text)
        if (
            answered
            and final_truncated
            and final_text
            and not settled
            and _looks_cut_off(final_text)
        ):
            previous_final = final_text
            final_text = extend_answer(final_text, msgs)
            check_cancel()
            msgs[-1]["content"] = final_text
            if visible_segments and visible_segments[-1] == previous_final:
                visible_segments[-1] = final_text
            elif final_text:
                visible_segments.append(final_text)
        P.state["summary"] = summary
        visible_reply = "\n\n".join(
            segment for segment in visible_segments if segment
        ).strip()
        if visible_reply:
            reply = visible_reply
        elif final_text:
            reply = final_text
        elif trace:
            reply = "(I hit my tool limit without a final answer.)"
        else:
            reply = "(The model returned no answer. Try again, or switch thinking off and resend.)"
        if not usage_tracker["prompt_tokens"]:
            estimated_prompt = _estimate_prompt_tokens(usage_tracker["last_messages"])
            usage_tracker["prompt_tokens"] = estimated_prompt
            if not usage_tracker["prompt_tokens_total"]:
                usage_tracker["prompt_tokens_total"] = estimated_prompt
            usage_tracker["estimated"] = True
        P.state["usage_estimated"] = bool(usage_tracker["estimated"])
        try:
            auto_cache_hits = max(0, int(P.state.get("_cache_hits") or 0))
        except (TypeError, ValueError):
            auto_cache_hits = 0
        usage = _build_usage(
            prompt_tokens=usage_tracker["prompt_tokens"],
            prompt_tokens_total=usage_tracker["prompt_tokens_total"],
            completion_tokens=usage_tracker["completion_tokens"],
            context_limit=_effective_context_limit(P),
            estimated=bool(usage_tracker["estimated"]),
            model=str(P.state.get("model") or ""),
            eval_duration_ms=usage_tracker["eval_duration_ns"] / 1_000_000.0,
            prompt_eval_duration_ms=(
                usage_tracker["prompt_eval_duration_ns"] / 1_000_000.0
            ),
            duration_ms=(time.monotonic() - started) * 1000.0,
            model_calls=usage_tracker["model_calls"],
            tool_rounds=usage_tracker["tool_rounds"],
            tool_calls=usage_tracker["tool_calls"],
            cache_hits=usage_tracker["cache_hits"] + auto_cache_hits,
        )
        P.record_recalled()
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
            N.state["untrusted"] = _load_conversation_untrusted(
                self.store,
                request.conversation_id,
                int(N.state.get("turn") or 0),
            )
            N.state["tainted"] = bool(
                N.guard.pending(N.state)
            ) if N.state["untrusted"] else False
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
                # B5: honour the NALA per-call approval scope even though
                # ask_ok was monkeypatched to this bridge.
                if N.approval_granted():
                    return True
                if N.approval_denied():
                    return False
                ok = approve(prompt)
                if ok:
                    N.approval_grant()
                else:
                    N.approval_deny()
                return ok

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
            started = time.monotonic()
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
                try:
                    self.store.save_untrusted_records(
                        request.conversation_id,
                        N.state.get("untrusted") or [],
                    )
                except Exception:
                    pass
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
            prompt_total = (
                int(cancel_client.total_prompt_tokens)
                if cancel_client.total_prompt_tokens else usage_prompt
            )

            def _state_count(key: str) -> int:
                try:
                    return max(0, int(N.state.get(key) or 0))
                except (TypeError, ValueError):
                    return 0

            usage = _build_usage(
                prompt_tokens=usage_prompt,
                prompt_tokens_total=prompt_total,
                completion_tokens=usage_eval,
                context_limit=_effective_context_limit(N),
                estimated=usage_estimated,
                model=model,
                eval_duration_ms=eval_duration_ms,
                prompt_eval_duration_ms=prompt_eval_duration_ms,
                duration_ms=(time.monotonic() - started) * 1000.0,
                model_calls=cancel_client.calls,
                tool_rounds=_state_count("tool_rounds"),
                tool_calls=_state_count("tool_calls"),
                cache_hits=_state_count("cache_hits"),
            )
            return TurnResult(reply=reply, trace=[], usage=usage)
