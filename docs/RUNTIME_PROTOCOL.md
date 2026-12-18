# YUKTEVA Runtime Protocol (v1)

**Status:** Frozen for Phases 3–4 (implemented in `runtime/protocol.py`,
`runtime/service.py`, `runtime/server.py`).
**Protocol version:** `1` (`protocol_version`; runtime version `0.2.0`)

The desktop shell talks only to this loopback HTTP/SSE runtime. The runtime
owns transport, durable turn events, approvals, cancellation and replay; a
backend driver (`runtime/backend.py`) owns conversations, messages and agent
turn loops. In Phase 2 the bundled backend is still unwired and reports that
honestly (HTTP 503 / `available: false`); Phase 4 plugs PARTH and NALA into the
`TurnRequest` boundary without changing this contract.

---

## 1. Transport and authentication

- Bind: **loopback only** (`127.0.0.1`, port `0` by default → OS-assigned).
- Auth: every non-preflight request needs a per-launch bearer token:
  `Authorization: Bearer <token>` or `X-Yukteva-Token: <token>`.
  Missing/wrong token → `401` with error code `unauthorized`.
- Parent handshake: the runtime prints one line on stdout when listening:

  ```
  YUKTEVA_RUNTIME_READY {"event":"ready","host":"127.0.0.1","port":51234,"pid":1234,"service":"yukteva-runtime","version":"0.2.0","protocol_version":1}
  ```

  A parent-supplied token (`--token` or `YUKTEVA_RUNTIME_TOKEN`) is never
  echoed. If no token was supplied the generated token is included once in the
  ready JSON. `--journal-file` / `YUKTEVA_RUNTIME_JOURNAL` overrides the turn
  journal path (default `<repo>/.jarvis/turn_events.jsonl`; in a frozen build
  the fallback is `%LOCALAPPDATA%\YUKTEVA\.jarvis\turn_events.jsonl` or
  `$XDG_DATA_HOME/YUKTEVA/.jarvis/turn_events.jsonl`). The desktop supervisor
  always passes an explicit `YUKTEVA_RUNTIME_JOURNAL` (see §7).
- CORS: exact-origin allowlist for the Tauri/WebView and dev origins
  (`http://tauri.localhost`, `https://tauri.localhost`, `tauri://localhost`,
  `http://localhost:1420`, `http://127.0.0.1:1420`). Preflight `OPTIONS` needs
  no token and returns `204` for allowed origins; other origins get `403`
  `forbidden_origin` and no `Access-Control-Allow-Origin`.
- Content types: JSON responses are UTF-8; SSE responses are
  `text/event-stream; charset=utf-8`. JSON responses carry `Cache-Control:
  no-store` and `X-Content-Type-Options: nosniff`.
- Limits: request body ≤ 64 KiB (`413 payload_too_large`), message text ≤
  32,000 chars, ids ≤ 128 chars matching `[A-Za-z0-9._:-]+`, titles ≤ 200 chars.

### Error shape

All non-2xx JSON responses use the same envelope (including auth and 404/405):

```json
{"error": {"code": "invalid_request", "message": "human readable", "details": {"field": "text"}}}
```

`details` is optional. Common codes: `unauthorized`, `forbidden_origin`,
`invalid_json`, `invalid_request`, `length_required`, `payload_too_large`,
`not_found`, `method_not_allowed`, `conversation_not_found`,
`turn_in_progress`, `turn_not_active`, `unknown_turn`, `unknown_approval`,
`approval_already_resolved`, `backend_unavailable`, `persistence_error`,
`runtime_closing`, `backend_invalid`, `internal_error`.

---

## 2. Endpoints

Base prefix for data routes is `/v1`; `GET /health` is unversioned (like most
local service probes). All routes require auth unless noted.

### `GET /health`

```json
{
  "status": "ok",
  "service": "yukteva-runtime",
  "version": "0.2.0",
  "protocol_version": 1,
  "phase": 2,
  "mock": false,
  "turns_available": false,
  "agents": {
    "parth": {"available": false, "reason": "not_wired"},
    "nala": {"available": false, "reason": "not_wired"}
  }
}
```

Agent keys are lowercase (`parth`, `nala`), matching the desktop UI. With the
default unwired backend both agents are unavailable and `turns_available` is
`false`; nothing is faked. The desktop settings/connection indicator should
treat `turns_available: false` as "runtime reachable, agents not wired yet".

### `GET /v1/conversations`

`200 {"conversations": [Conversation, ...]}` — metadata list, newest first is
backend-defined. Unwired backend → `503 backend_unavailable`.

`Conversation`:

```json
{"id": "conv-1", "title": "Explain the architecture", "agent": "parth",
 "created_at": 1766000000, "updated_at": 1766000000}
```

`created_at`/`updated_at` are Unix seconds (same unit as the desktop
`Conversation` type). Conversation ids must satisfy the id grammar.

### `POST /v1/conversations`

Request: `{"agent": "parth" | "nala", "title": "optional"}` (`title` defaults to
`"New conversation"`, is trimmed, and truncated to 200 chars).
Response `201 Conversation`.

### `GET /v1/conversations/{conversation_id}`

`200 Conversation` or `404 conversation_not_found`.

### `GET /v1/conversations/{conversation_id}/messages`

```json
{
  "conversation_id": "conv-1",
  "messages": [
    {"id": "u-1", "role": "user", "content": "hello", "status": "done",
     "attachments": [], "created_at": 1766000000},
    {"id": "a-1", "role": "assistant", "content": "Echo: hello", "status": "done",
     "attachments": [], "created_at": 1766000001}
  ],
  "last_event_id": "conv-1:3"
}
```

`Message` matches the desktop `Message` shape (`role` in `user|assistant|system`,
`status` in `done|streaming|error`). `last_event_id` is the latest persisted
turn-journal event for the conversation (or `null`), so a client can subscribe
to `/events` with `Last-Event-ID` and miss nothing.

### `POST /v1/conversations/{conversation_id}/messages`

Request:

```json
{
  "agent": "parth",
  "text": "hello",
  "user_message_id": "u-1",
  "assistant_message_id": "a-1"
}
```

- `agent` is optional when it matches the conversation's agent; a mismatch is
  `400 invalid_request` (`details.field == "agent"`).
- `text` is trimmed and must be non-empty.
- Both message ids are required client-generated ids (optimistic UI matches
  streamed events without races) and must differ.

Response `202 Accepted` — the turn runs on a worker thread and events are
delivered on the conversation's SSE stream:

```json
{
  "accepted": true,
  "conversation_id": "conv-1",
  "turn_id": "turn-9f2c...",
  "agent": "parth",
  "user_message_id": "u-1",
  "assistant_message_id": "a-1",
  "stream_url": "/v1/conversations/conv-1/events"
}
```

A second message while a turn is active in the same conversation returns
`409 turn_in_progress`. The turn journal persists `turn.start` before `202` is
returned. Unwired backend → `503 backend_unavailable`.

### `GET /v1/conversations/{conversation_id}/events` (SSE)

Opens a `text/event-stream`. The server first replays persisted events from the
journal, then tails live events. Opening the stream after `POST .../messages`
is safe: no event can be missed because turn events are durably logged before
they are broadcast.

Replay cursor precedence:

1. Query parameter `?after_event_id=<event_id>`
2. Header `Last-Event-ID: <event_id>`
3. No cursor → replay **all** persisted events for the conversation.

Event ids have the form `{conversation_id}:{seq}` with per-conversation
monotonic `seq`. On reconnect the client should pass the last id it processed;
the server never re-sends an event with `seq <=` that cursor.

If the requested cursor is unknown/expired for this conversation, the server
first emits an **ephemeral** `session.info` event with
`data.status == "history_expired"` (no SSE `id:` and `event_id: null`), then
replays all available events. Ephemeral frames never move the client's cursor.

The stream starts with `: connected` and sends `: ping` comment frames on the
heartbeat interval (default 15 s) while idle. Closing the client connection
does not cancel the turn; reconnecting replays the persisted events.

### `POST /v1/approvals/{approval_id}`

Body: `{"decision": "allow" | "deny"}`. Only `allow` lets a blocked tool
proceed; `deny` reports failure/denial to the agent. Response `200
{"approval_id": "...", "decision": "allow" | "deny"}`. Unknown/expired →
`404 unknown_approval`; already resolved while the turn is active → `409
approval_already_resolved`; invalid body decision → `400 invalid_request`.

The decision is persisted as an `approval.resolved` journal event **before**
the waiting turn is unblocked. If the turn is cancelled or the approval times
out, the runtime persists `approval.resolved` itself with `decision:
"cancelled"` or `"expired"` and the waiting agent receives "not allowed".
Approvals never auto-approve and never auto-retry.

### `POST /v1/turns/{turn_id}/cancel`

No body required. Response `202 {"turn_id": "...", "status":
"cancel_requested"}`; the agent notices cancellation cooperatively and the
stream ends with `turn.cancelled` (persisted as `turn.interrupted`). Cancelling
an already-finished turn → `409 turn_not_active`; unknown id → `404
unknown_turn`. Cancellation while an approval is pending resolves it as
`cancelled` and unblocks the agent with "not allowed".

---

## 3. SSE wire events

Each frame:

```
id: conv-1:3
event: message.delta
data: {"event_id":"conv-1:3","seq":3,"conversation_id":"conv-1","turn_id":"turn-...","type":"message.delta","timestamp":"2026-12-18T00:00:00Z","data":{"message_id":"a-1","text":"Echo: "}}
```

Persisted events always have `id:` and a non-null `event_id`; ephemeral
`session.info` / persistence-failure `message.error` frames omit `id:` and have
`event_id: null`. The JSON `type` always equals the SSE `event:` name.

| Wire `type` | Journal `event_type` | `data` payload | Meaning |
| --- | --- | --- | --- |
| `turn.start` | `turn.start` | `{agent}` | Turn accepted and persisted; `agent` is lowercase. |
| `message.delta` | `turn.delta` | `{message_id, text}` | Streamed reply chunk (coalesced, see §5). Concatenate in order; on replay start from `GET .../messages` or from the first event of the turn. |
| `message.status` | `turn.status` | `{message_id, text}` | Slow-work / progress announcement. |
| `message.done` | `turn.done` | `{message_id, reply, trace?, usage?, chat?}` | Terminal success, persisted before emitted. `reply` is the authoritative full text. |
| `message.error` | `turn.error` | `{message_id, error, code?}` | Terminal failure. Never fake success; errors are reported verbatim. |
| `turn.cancelled` | `turn.interrupted` | `{message_id, reason}` | Terminal cancellation (`user_cancelled` / `cancelled`); partial deltas already delivered remain valid. |
| `turn.uncertain` | `turn.uncertain` | `{message_id, detail}` | Terminal uncertain outcome after a partial side effect; requires human inspection, never auto-retried. |
| `tool.call` | `tool.call` | `{call_id, name, args, status}` | Tool activity began. |
| `tool.result` | `tool.result` | `{call_id, name, status, summary}` | Tool activity finished (`status` e.g. `ok` / `denied` / `error`). |
| `approval.request` | `turn.confirm` | `{approval_id, call_id, command, risk, expires_at}` | Human approval required before a risky action. `risk` in `low|medium|high`; `expires_at` is ISO-8601 UTC. |
| `approval.resolved` | `approval.resolved` | `{approval_id, decision, reason?}` | `decision`: `allow`, `deny`, `expired`, or `cancelled`. Only `allow` permits the action. |
| `session.info` | `session.info` | `{status, message}` | Session lifecycle notice; `history_expired` is ephemeral when emitted on reconnect. |

### Mapping to the desktop `BackendAdapter`

`desktop/src/lib/backend.ts` already defines the presentation boundary:
`onDelta({messageId, text})` ← `message.delta` (`messageId = data.message_id`);
`onDone({messageId, reply})` ← `message.done`. `turn.start` / `message.status`
map to connection/status indicators; `tool.call` / `tool.result` to tool
activity cards; `approval.request` / `approval.resolved` to approval cards;
`message.error` / `turn.cancelled` to terminal error/cancelled states. The
desktop never writes a second journal: history comes from
`GET .../messages`, live/replay events come from the runtime journal.

---

## 4. Durability, ordering and replay

- Every persisted event is written by `shared/turn_journal.py` with flush +
  `fsync` **before** it is broadcast or returned. `turn.done` means committed.
- `shared/turn_journal.py` was optimized in Phase 2: each `TurnJournal`
  instance keeps an incremental tail cache (ingesting only newly appended
  bytes under the cross-process file lock) and multiple agent instances in one
  process share an in-process path lock. Appends and queries are O(1) amortized
  per event instead of re-reading and re-parsing the whole file every time.
- One turn per conversation at a time; per-conversation sequence numbers give
  a total order across turns of both agents.
- The journal is the single source of truth for replay. SSE handlers re-read
  the journal after every wake-up; there is no second in-memory event log.
- Replay never re-executes a turn or tool. Side-effect recovery remains the
  job of `shared/operation_journal.py`; `turn.uncertain` turns require human
  inspection before retry.

---

## 5. Streaming performance contract

Streamed deltas are buffered in memory and coalesced for
`delta_flush_seconds` (default **80 ms**, ~12.5 journal flushes per second)
before being written as one `turn.delta` event; a background flusher runs only
while a turn has buffered text. `emit_status`, tool events, approval requests
and terminal events flush any buffered deltas first to preserve order.

This keeps disk I/O O(1) in the number of model tokens (one small fsync per
80 ms, not per token) while the desktop repaints at ~25 Hz. With a fast
backend that finishes inside one window, all deltas collapse into a single
`turn.delta` event. Default heartbeat is 15 s; idle CPU is ~0% because SSE
readers block on a condition until a generation changes or the heartbeat is
due.

---

## 6. Backend driver boundary (Phase 4 hook)

Implement `RuntimeBackend` (`runtime/backend.py`):

- `agent_status()`, `list_conversations()`, `get_conversation(id)`,
  `create_conversation(agent, title)`, `list_messages(id)`,
  `start_turn(request: TurnRequest) -> TurnResult`.
- Inside `start_turn`, the driver may call `request.emit_delta(text)`,
  `request.emit_status(text)`, `request.emit_tool_call(...)`,
  `request.emit_tool_result(...)`, `request.request_approval(command,
  call_id=..., risk=..., timeout=...) -> bool`, and must poll
  `request.is_cancelled()` (raising `TurnCancelled` is clean) so Stop is
  honored. Raising `BackendUnavailable` maps to an honest
  `backend_unavailable` error; any other exception is persisted as
  `turn.error` with `code: "runtime_error"`.
- Phase 4 will wrap PARTH's `run_turn(..., on_delta, on_status, image,
  image_label, is_cancelled)` and NALA's turn loop behind this interface and
  route `ask_ok`/`run_command` confirmation prompts through
  `request.request_approval`. Real agent imports stay lazy until then.

---

## 7. Packaging and process lifecycle

- **Distribution:** one per-user NSIS installer
  (`YUKTEVA_<version>_x64-setup.exe`, no elevation) installs `yukteva.exe` and
  the PyInstaller **onedir** runtime under `%LOCALAPPDATA%\YUKTEVA\`:
  `runtime\yukteva-runtime.exe` + `runtime\_internal\...`. Tauri bundles
  `runtime/` as a resource directory; `desktop/scripts/build_runtime.py` builds
  and stages it, and `desktop/scripts/build_installer.py` compiles
  `desktop/packaging/installer.nsi` with stock NSIS/MUI2 (no third-party NSIS
  plugins). `npm run tauri:build` runs `tauri build --no-bundle` and then the
  installer script. Models are never bundled.
- **Spawn:** `RuntimeManager` (`desktop/src-tauri/src/runtime_process.rs`)
  spawns the bundled sidecar hidden (`CREATE_NO_WINDOW`) after the main window
  is shown, with `--host 127.0.0.1 --port 0`, a per-launch
  `YUKTEVA_RUNTIME_TOKEN`, and `YUKTEVA_RUNTIME_JOURNAL` set to
  `<app local data>\journal\turn_events.jsonl`
  (`%LOCALAPPDATA%\com.yukteva.desktop\journal\turn_events.jsonl` on Windows).
  Debug builds may fall back to the repo's `python -m runtime.server`; release
  builds never fall back to Python.
- **Readiness:** the shell waits up to 10 s for the
  `YUKTEVA_RUNTIME_READY {...}` stdout line (loopback host and non-zero port
  enforced), then probes `GET /health` with the bearer token and only then
  publishes `status: "ready"`. The token is never logged, emitted to the
  frontend, or written to disk.
- **Supervision:** the monitor wakes every 250 ms and polls authenticated
  `/health` every 5 s; 3 consecutive failures rotate the sidecar. Unexpected
  exits or failed launches trigger at most 3 automatic restarts with
  300 / 600 / 1200 ms backoff; after the budget is spent the state becomes an
  honest `error` with the reason (including the last stderr line when
  available) and no further respawns happen until the user invokes Restart.
  Manual restart resets the budget.
- **Frontend surface:** snapshot
  `{status, endpoint, port, pid, version, protocolVersion, phase, mock,
  turnsAvailable, restartCount, error}`; states
  `starting | ready | restarting | error | stopped`; Tauri commands
  `runtime_status`, `runtime_restart`; event `runtime-status`. The Settings →
  Runtime sidecar card renders this snapshot. Turns stay unwired until
  Phase 4 (`turnsAvailable: false`; chat still uses the development mock).
- **Shutdown:** the sidecar is assigned to a Windows Job Object with
  `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (fallback `taskkill /T /F`), and the
  manager closes it on `RunEvent::Exit` and `Drop`. Closing the window — or
  force-killing the shell — kills the whole sidecar tree; no orphan stays
  resident. Verified close time ~38–60 ms and force-kill containment ~32 ms.
- **Data locations:** install dir `%LOCALAPPDATA%\YUKTEVA`; app local data
  `%LOCALAPPDATA%\com.yukteva.desktop` (journal, logs, WebView2 profile); window
  state `%APPDATA%\com.yukteva.desktop\.window-state.json`. Uninstall removes
  the install dir, registry entry and shortcuts, and keeps local data unless
  the user opts to delete it interactively. The supervisor creates the journal
  directory; the journal file itself is created lazily on the first turn.
