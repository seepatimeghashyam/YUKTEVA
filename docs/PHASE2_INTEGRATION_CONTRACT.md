# YUKTEVA — Reliability Phase 2: Turn Lifecycle & Event Log Integration Contract

**Version:** 1.0.0-draft  
**Status:** Draft — for PARTH (MiMo), NALA (DeepSeek), and frontend review  
**Scope:** Shared infrastructure only (`shared/`). No changes to `PARTH/` or `NALA/`.

---

## 1. Overview

Phase 2 adds a durable end-to-end turn lifecycle and event log on top of the
Phase 1 shared infrastructure (`shared/runtime_context.py` and
`shared/operation_journal.py`). It enables:

* Surviving application crashes with recovery of interrupted turns.
* Reliable SSE reconnection and event replay from a stable last-event ID.
* Correct persistence ordering: events are durable before they are available
  for replay; turn completion is durable before `done` is emitted.
* Recovery safety: replay delivers recorded events only — it never re-executes
  tool calls or external side effects. The Phase 1 operation journal remains
  authoritative for side-effect recovery.

All shared files live under `shared/`. PARTH and NALA integrate through the
published interface; neither agent directory is modified.

---

## 2. Identity Model

| Identity | Format | Owner | Purpose |
|----------|--------|-------|---------|
| `agent_id` | `"PARTH"` or `"NALA"` | Backend | Explicit agent identity (Phase 1 convention) |
| `conversation_id` | Opaque string | Backend | Groups all turns in one chat |
| `runtime turn_id` | Opaque string (e.g. `"PARTH:42"`) | Backend (`shared/runtime_context.py`) | Per-turn identity inside one agent |
| `SSE event_id` | `{conversation_id}:{seq}` (e.g. `"conv-abc:5"`) | Backend turn journal | Monotonically ordered per conversation; used for SSE `id` and reconnect replay |

**Rule C4:** The frontend event ID is **not** assumed to equal the runtime
`turn_id`. They are separate namespaces. The event log correlates them by
storing both `turn_id` and `event_id` on every event.

---

## 3. Event Log

### 3.1 Location

One append-only JSONL file outside both agent directories:

```
<repo>/.jarvis/turn_events.jsonl
```

Separate from the Phase 1 operation journal
(`.jarvis/operation_journal.jsonl`), which tracks side effects. The event log
records *what happened* (events); the operation journal records *what was done*
(operations).

### 3.2 Event ID

Event IDs are `{conversation_id}:{seq}` where `seq` is a per-conversation,
monotonically increasing integer persisted in the log itself. They are unique
within a conversation and stable across restarts.

### 3.3 Event Envelope

Every event is a single JSON object:

| Field | Type | Requirement | Description |
|-------|------|-------------|-------------|
| `event_id` | string | Required | `{conversation_id}:{seq}` |
| `turn_id` | string | Required | Runtime turn ID (correlated, not identical to event_id) |
| `conversation_id` | string | Required | Conversation scope |
| `agent_id` | string | Required | `PARTH` or `NALA` |
| `event_type` | string | Required | See §3.4 |
| `timestamp` | string (ISO-8601 UTC) | Required | Wall-clock when emitted |
| `seq` | integer | Required | Per-conversation sequence number |
| `data` | object | Required | Event-type-specific payload |
| `prev_event_id` | string | Optional | Previous event ID in this conversation |

### 3.4 Event Types

| Type | `data` contents | Terminal turn status? | Notes |
|------|----------------|----------------------|-------|
| `turn.start` | `{turn_id, conversation}` | No → `started` | Turn context activated |
| `turn.delta` | `{text, index}` | No → `started` | Streaming model chunk |
| `turn.status` | `{text}` | No → `started` | Slow-work announcement |
| `turn.confirm` | `{id, prompt, timeout}` | No → `started` | Approval request |
| `turn.done` | `{reply, trace?, usage?, chat?}` | Yes → `completed` | Terminal turn reply |
| `turn.error` | `{message, fatal?}` | Yes → `failed` | Turn-level error |
| `turn.interrupted` | `{reason}` | Yes → `interrupted` | Stop / timeout / cancel |
| `turn.uncertain` | `{detail}` | Yes → `uncertain` | Partial side effect possible |
| `session.info` | `{status, message}` | No (no `turn_id`) | `history_expired`, `replay_available`, `interrupted` |

### 3.4 Turn Lifecycle Statuses

Derived from the last event for a `turn_id`:

| Last event | Turn status |
|------------|-------------|
| `turn.start` / `turn.delta` / `turn.status` / `turn.confirm` | `started` |
| `turn.done` | `completed` |
| `turn.failed` | `failed` |
| `turn.interrupted` | `interrupted` |
| `turn.uncertain` | `uncertain` |

A turn is **unfinished** only while its last event status is `started`; turns whose last event is `turn.done`, `turn.error`, `turn.interrupted`, or `turn.uncertain` are finished.

---

## 4. Persistence Ordering

| Guarantee | Implementation |
|-----------|---------------|
| Atomic, crash-safe writes | Single `write()` + `flush()` + `os.fsync()` per event line |
| Concurrency safety | `threading.Lock` (in-process) + `fcntl.flock`/`msvcrt.locking` (cross-process) |
| Event durable before available | Event is fsync'd before `append_event()` returns |
| Turn completed before `done` | `turn.done` event is persisted before it is emitted to SSE |
| `done` means committed | `done` is only emitted after the `turn.done` event is durably written |
| Malformed-line tolerance | Partial lines from crashes are skipped during recovery |

---

## 5. Replay & Reconnect

### 5.1 Event Replay

The frontend (SSE client) tracks the last `event_id` it received. On reconnect
it sends `Last-Event-ID` (HTTP header or query parameter) with that opaque ID.
The server returns all events with `seq > last_seq` for that conversation, in
order. No event is delivered twice.

### 5.2 Incomplete History

If the requested `last-event-id` is no longer available (history expired,
conversation deleted, log compacted), the server reports incomplete history
via `session.info` with `status: "history_expired"` rather than pretending the
stream is complete.

### 5.3 Duplicate Delivery

Each event has a unique `event_id`. Clients track the last received ID and
only request events after it. The server never re-sends an event with `seq <=`
the client's last-seen ID.

---

## 6. Recovery Safety

| Principle | Implementation |
|-----------|---------------|
| No automatic replay of side effects | Replay delivers recorded events (delta, status, done) to the frontend only. It never calls `run_operation` or re-executes a tool. |
| Operation journal authoritative | Side-effect recovery uses `shared.operation_journal.unfinished()`; the event log is read-only for replay. |
| Replay ≠ re-execution | Replaying a `turn.delta` event redelivers text to the frontend; it does not re-run the model or any tool. |
| No exactly-once side effects | External side effects are never promised exactly-once. `outcome_unknown` turns require human inspection before retry. |

---

## 7. Public Contract (`shared/turn_journal.py`)

```python
from shared.turn_journal import (
    get_turn_journal,
    TurnJournal,
)

journal = get_turn_journal("PARTH")

# Turn lifecycle
event_id = journal.begin_turn("conv-123", "turn-7")
event_id = journal.append_event("turn-7", "turn.delta", {"text": "hello", "index": 1})
event_id = journal.complete_turn("turn-7", {"reply": "hi"})
event_id = journal.interrupt_turn("turn-7", "user_stop")
event_id = journal.fail_turn("turn-7", "model_timeout")
event_id = journal.uncertain_turn("turn-7", "partial write possible")
event_id = journal.session_info("conv-123", "history_expired", "...")

# Query
state = journal.get_turn_state("turn-7")
unfinished = journal.get_unfinished_turns(agent_id=None)
events = journal.replay_events("conv-123", after_event_id="conv-123:3")
last_id = journal.get_last_event_id("conv-123")
```

### 7.1 Method Reference

| Method | Signature | Purpose |
|--------|-----------|---------|
| `get_turn_journal(agent_id="nala", journal_file=None)` | → `TurnJournal` | Get/create per-agent journal |
| `journal.begin_turn(conversation_id, turn_id)` | → `event_id` (str) | Persist `turn.start`; fail-closed on persistence failure |
| `journal.append_event(turn_id, event_type, data)` | → `event_id` (str) | Append any event; persisted before return |
| `journal.complete_turn(turn_id, result_summary=None)` | → `event_id` (str) | Persist `turn.done` terminal event |
| `journal.interrupt_turn(turn_id, reason=None)` | → `event_id` (str) | Persist `turn.interrupted` terminal event |
| `journal.fail_turn(turn_id, detail=None)` | → `event_id` (str) | Persist `turn.failed` terminal event |
| `journal.uncertain_turn(turn_id, detail=None)` | → `event_id` (str) | Persist `turn.uncertain` terminal event |
| `journal.session_info(conversation_id, status, message)` | → `event_id` (str) | Persist `session.info` event (no `turn_id`) |
| `journal.get_turn_state(turn_id)` | → `dict \| None` | Current status, last_event_id, agent, conversation |
| `journal.get_unfinished_turns(agent_id=None)` | → `list[dict]` | Turns still in the `started` state (all terminal statuses excluded) |
| `journal.replay_events(conversation_id, after_event_id=None)` | → `list[dict]` | Events after `after_event_id` (exclusive) |
| `journal.get_last_event_id(conversation_id)` | → `str \| None` | Last event ID for a conversation |

### 7.2 Exceptions

| Exception | When raised |
|-----------|-------------|
| `TurnJournalPersistenceError` (subclass of `OSError`) | Journal cannot be read or written |
| `DuplicateTurnError` (subclass of `TurnJournalPersistenceError`) | `begin_turn` called with a `turn_id` that already exists |
| `ValueError` | `append_event`, `complete_turn`, `interrupt_turn`, `fail_turn`, or `uncertain_turn` called with a `turn_id` that is not in the journal |

---

## 8. Integration Points

### 8.1 PARTH (`PARTH/parth_ui.py`)

The existing `/api/chat?stream=1` SSE endpoint should:

1. Call `journal.begin_turn(chat_id, turn_id)` at turn start.
2. Call `journal.append_event(turn_id, "turn.delta", ...)` for each streamed chunk.
3. Call `journal.complete_turn(turn_id, result)` before emitting the SSE `done` event.
4. Call `journal.interrupt_turn(turn_id, "cancelled")` on `/api/stop`.
5. On SSE reconnect (`Last-Event-ID`), call `journal.replay_events(chat_id, after_event_id=last_id)` and replay missed events.
6. Report `session.info` with `history_expired` if history is unavailable.

### 8.2 NALA (`NALA/NALA.py`)

NALA's `run_turn` should:

1. Call `journal.begin_turn(...)` at turn start.
2. Call `journal.append_event(...)` for tool results and status changes.
3. Call `journal.complete_turn(...)` or `journal.uncertain_turn(...)` based on outcome.
4. Expose `recovery_info()` that includes unfinished turns from the turn journal.

### 8.3 Frontend (desktop UI)

The SSE client should:

1. Track the last `event_id` received per conversation.
2. On reconnect, send `Last-Event-ID` and replay missed events.
3. Display `session.info` with `history_expired` when history is unavailable.
4. Never re-execute tool calls based on replayed events alone.

---

## 9. What Is NOT in Scope

* Modifying `PARTH/` or `NALA/` source (agent owners integrate later).
* UI implementation (desktop shell prototype remains separate).
* Local frontend persistence duplicating backend state.
* Exactly-once guarantees for external side effects.
* HTTP transport implementation (SSE transport is a separate concern; this contract defines the event envelope and replay semantics only).

---

## 10. Files

| File | Purpose |
|------|---------|
| `shared/turn_journal.py` | Durable turn lifecycle + event log (this contract's implementation) |
| `tests/test_turn_journal.py` | Shared tests for the turn journal |
| `docs/PHASE2_INTEGRATION_CONTRACT.md` | This document |

---

## 11. Relationship to Phase 1

| Phase 1 artifact | Phase 2 relationship |
|------------------|---------------------|
| `shared/runtime_context.py` | `turn_id` in events correlates with runtime context `turn_id`; they are separate namespaces |
| `shared/operation_journal.py` | Separate file; tracks side effects. Turn journal tracks events. Recovery uses both: turn journal for event replay, operation journal for side-effect recovery. |
| `shared/guard.py` | Unchanged; permission checks continue to gate tool execution before journaling |
