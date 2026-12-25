# YUKTEVA Runtime Protocol (v1)

**Status:** Frozen v1 contract; Phase 4 wires the real PARTH/NALA backend
(implemented in `runtime/protocol.py`, `runtime/service.py`,
`runtime/server.py`, `runtime/agents_backend.py`).
**Protocol version:** `1` (`protocol_version`; runtime version `0.4.0`)

The desktop shell talks only to this loopback HTTP/SSE runtime. The runtime
owns transport, durable turn events, approvals, cancellation and replay; the
backend driver (`runtime/agents_backend.py`) owns conversations, messages and
the real PARTH/NALA turn loops. Phase 4 plugs both agents into the
`TurnRequest` boundary without changing this contract. An explicitly injected
unwired `RuntimeBackend` still reports `available: false` / HTTP 503 honestly;
nothing is faked in either mode.

---

## 1. Transport and authentication

- Bind: **loopback only** (`127.0.0.1`, port `0` by default → OS-assigned).
- Auth: every non-preflight request needs a per-launch bearer token:
  `Authorization: Bearer <token>` or `X-Yukteva-Token: <token>`.
  Missing/wrong token → `401` with error code `unauthorized`.
- Parent handshake: the runtime prints one line on stdout when listening:

  ```
  YUKTEVA_RUNTIME_READY {"event":"ready","host":"127.0.0.1","port":51234,"pid":1234,"service":"yukteva-runtime","version":"0.4.0","protocol_version":1}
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
- Limits: request body ≤ 64 KiB (`413 payload_too_large`), except the additive
  image-upload route `POST /v1/attachments` which accepts up to 18 MiB of JSON
  (decoded image ≤ 12 MiB). Message text ≤ 32,000 chars, ids ≤ 128 chars
  matching `[A-Za-z0-9._:-]+`, titles ≤ 200 chars.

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
  "version": "0.4.0",
  "protocol_version": 1,
  "phase": 4,
  "mock": false,
  "turns_available": true,
  "agents": {
    "parth": {"available": true, "reason": "ready", "model": "qwen3.5-9b-text"},
    "nala": {"available": true, "reason": "ready", "model": "ornith-1.5-9b-text"}
  }
}
```

Agent keys are lowercase (`parth`, `nala`), matching the desktop UI. The
production server uses the real agents backend; an agent that fails to import
reports `{"available": false, "reason": "import_failed", "detail": "..."}` and
`turns_available` becomes `false` only when both are unavailable. A turn with
Ollama stopped still starts and fails honestly with `message.error` instead of
pretending to answer. The desktop settings/connection indicator must treat
`turns_available: false` as "runtime reachable, agents unavailable" and show
the reason rather than a mock reply.

### `GET /v1/conversations`

`200 {"conversations": [Conversation, ...]}` — newest first. The real backend
stores conversations and display messages atomically in
`<journal dir>/conversations.json` (beside, never inside, the turn journal).
An explicitly injected unwired backend → `503 backend_unavailable`.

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

### `PATCH /v1/conversations/{conversation_id}` (additive)

Request: `{"title": "New title"}`; trimmed, defaults to `"New conversation"`
when blank, truncated to 200 chars. Response `200 Conversation`; unknown id →
`404 conversation_not_found`; non-string title → `400 invalid_request`
(`details.field == "title"`). Persisted atomically with rollback on save
failure. `Allow: GET, PATCH, DELETE` for other methods on this route.

### `GET /v1/conversations/export` (additive)

`200 {"version": 1, "exported_at": <unix seconds>, "conversations":
[{"id", "title", "agent", "created_at", "updated_at", "messages": [Message,
...]}, ...]}` newest first. Portable display history only: tool calls,
approvals, turn ids and status text are stripped; a message that was still
streaming is settled honestly (`done` when it has text, otherwise `error` with a
detail). Attachment entries stay metadata-only (`id`, `kind`, `name`). The
`export`/`import` segments are reserved before `{conversation_id}` matching.
`Allow: GET` for other methods.

### `POST /v1/conversations/import` (additive)

Request: an export bundle (`{"conversations": [...]}`; `version`/`exported_at`
are informational; at most 200 conversations, each at most 5000 messages of at
most 32000 chars; body limit 8 MiB). Validated fields: `agent` in `parth|nala`,
`title` cleaned as above, optional numeric `created_at`/`updated_at`/message
`created_at`, `role` in `user|assistant|system`, and message `status` in
`done|error|stopped` (missing/streaming statuses settle to `done` when text
exists, else `error`). Tool calls, approvals and other ephemeral fields are
ignored on import. Returns `201 {"ok": true, "imported": N, "conversations":
[Conversation, ...]}` where each imported conversation and message gets a fresh
id (original ids are never reused), timestamps are preserved when valid and
otherwise generated, and the whole batch is persisted atomically with rollback
on failure. Invalid bundles → `400 invalid_request`; invalid JSON → `400
invalid_json`; oversized → `413 payload_too_large`. `Allow: POST` for other
methods.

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
`status` in `done|streaming|stopped|error`). Assistant messages additionally
persist optional `turn_id`, `tool_calls` (`[{call_id, name, args, status,
summary}]`), `approvals` (`[{approval_id, call_id, command, risk, expires_at,
status}]`), `status_text`, and `error`. On failure or cancellation the partial
reply streamed so far stays in `content`; `error` carries the failure detail and
`status_text` carries the stop reason. `last_event_id` is the latest persisted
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
- `text` is trimmed and must be non-empty, unless the additive optional
  `attachments` array contains an image attachment (then empty text defaults to
  the image prompt).
- Additive optional `attachments`: `[{"id": "<stored attachment id>", "kind":
  "image", "name": "display name"}]` (at most one image per message). The
  attachment id must already exist from `POST /v1/attachments`, otherwise
  `400 invalid_request` (`attachment was not found`). Attachments are persisted
  on the user display message. Image bytes are only sent to models that report
  vision support; otherwise the runtime inserts an honest note and text-only
  agents are told the image cannot be read.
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
returned. The user message and a streaming assistant placeholder
(`status: "streaming"`) are persisted to the conversation store immediately;
the assistant message is mirrored from turn activity (`content`, `status_text`,
`tool_calls`, `approvals`) and finalized on success (`status: "done"`),
cancel (`status: "stopped"`, stop reason in `status_text`) or failure
(`status: "error"`, detail in `error`). Partial reply text is preserved in all
terminal states so reloads match what was on screen. If the runtime stops
mid-turn, the next store load repairs orphaned `streaming` messages to
`status: "error"` (with an interrupted-reply detail and cancelled tools and
approvals) so a crash cannot leave a conversation permanently spinning. Agent turns are serialized
because both agents keep module-global state. An explicitly injected unwired
backend → `503 backend_unavailable`.

### `DELETE /v1/conversations/{conversation_id}` (additive)

Deletes a conversation and its persisted messages. `200 {"ok": true, "id":
"conv-1"}`; unknown id → `404 conversation_not_found`. If a turn is active in
the conversation, it is cancelled first and the service waits briefly for the
worker to stop; if it does not stop, deletion is refused with `409
turn_in_progress` and the conversation is kept. A new turn cannot start while
deletion is in progress (`409 deletion_in_progress`). The store backs up the conversation JSON under
`<store dir>/deleted_conversations/` before removal on a best-effort basis, and
rolls back the file if the store update cannot be saved. `Allow: GET, PATCH,
DELETE` is returned for `405` on this route.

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

### Local voice routes (additive)

These routes are additive to the frozen v1 contract: they do not change any
existing route, field or event. The lightweight voice tier uses the local
`sherpa-onnx` engine (Moonshine tiny.en quantized for STT, Piper en_US
amy-low int8 + shared English lexicon and optional English text-normalization
FST for TTS). The engine is loaded lazily on first use; models live outside the
installer in a `voice/` directory beside the turn journal
(`%LOCALAPPDATA%\com.yukteva.desktop\journal\voice\` by default, override with
`YUKTEVA_VOICE_DIR`) and are downloaded on demand. Missing models or an
unavailable engine fail honestly and never return fake transcripts or audio.

#### `GET /v1/voice/status`

`200` snapshot:

```json
{
  "tier": "lightweight",
  "engine": {"name": "sherpa-onnx", "available": true, "reason": "ready", "version": "2.0.3"},
  "stt": {
    "available": true, "installed": true, "reason": "ready",
    "model": "moonshine-tiny-en-quantized",
    "label": "Moonshine tiny.en (quantized)",
    "download_bytes": 29858559
  },
  "tts": {
    "available": true, "installed": true, "reason": "ready",
    "model": "piper-en_US-amy-low-int8",
    "label": "Piper en_US amy-low (int8)",
    "download_bytes": 27764736
  },
  "install": {
    "active": false, "component": null, "phase": "idle",
    "downloaded": 0, "total": 0, "percent": 0.0,
    "current": null, "error": null
  },
  "limits": {"max_audio_seconds": 60, "max_text_chars": 4000, "sample_rate": 16000},
  "voice_dir": "..."
}
```

`stt`/`tts` report `installed` (model files present) separately from
`available` (engine loaded and ready); missing components include a `missing`
list. `engine.reason` is `ready`, `not_installed`, or `import_failed`. During
an install, `install.phase` moves through `starting`, `downloading`,
`verifying`, `extracting`, `done` or `error`.

#### `POST /v1/voice/transcribe`

Request body is raw 16 kHz mono signed 16-bit little-endian PCM
(`Content-Type: application/octet-stream`), non-empty, even byte length and at
most 60 seconds (`1,920,000` bytes). Response `200`:

```json
{"text": "Ask not what your country can do for you.", "model": "moonshine-tiny-en-quantized",
 "label": "Moonshine tiny.en (quantized)", "duration_seconds": 3.85, "elapsed_ms": 837}
```

Errors: `400 invalid_request` for malformed PCM, `413 payload_too_large` over
the limit, `409 voice_not_installed` when the STT model is missing, `503
voice_engine_unavailable` when `sherpa-onnx` cannot load, `500
voice_transcription_failed` on inference failure. An empty `text` is a valid
result, not an error.

#### `POST /v1/voice/speak`

JSON body `{"text": "...", "speed": 1.0}` (`speed` optional, `0.5`–`2.0`;
`text` 1–4000 characters). Response `200` is `audio/wav` (mono 16-bit PCM, no
JSON envelope). Errors mirror transcribe: `400 invalid_request`, `409
voice_not_installed`, `503 voice_engine_unavailable`, `500 voice_speech_failed`.

#### `POST /v1/voice/install`

JSON body `{"component": "stt" | "tts" | "all"}`. Starts a single background
download; response `202 {"accepted": true, "component": "all", "status":
<voice status>}`. A second request while one is active → `409
voice_install_in_progress`. Downloads come only from the pinned
`k2-fsa/sherpa-onnx` release assets, are verified against pinned SHA-256
digests, and are extracted with traversal/symlink checks into `voice/stt/` and
`voice/tts/` (lexicon at `voice/tts/lexicon-en-us.txt`, FST at
`voice/tts/english-tn/english_tn.fst`). Progress and failures are reported via
`GET /v1/voice/status`.

The Rust bridge exposes these as `runtime_voice_status`,
`runtime_voice_transcribe` (base64 PCM in, transcription JSON out),
`runtime_voice_speak` (base64 WAV out, bounded) and `runtime_voice_install`.
Microphone permission is granted only for `PermissionKind::Microphone`. The
browser preview reports voice unavailable (`reason: "mock_preview"`) and
refuses transcribe/speak/install with `mock_preview`; it never fakes speech.

### Legacy-parity routes (additive)

These mirror the retired legacy browser UI semantics without changing frozen
v1 routes. The Rust bridge wraps each one with token-safe commands.

- `POST /v1/attachments` — body `{"name": "photo.png", "data": "<base64 or
  data: URL>"}`. Validates base64, non-empty, ≤ 12 MiB, allowed image extension
  (`.png/.jpg/.jpeg/.webp/.gif/.bmp`) and image signature; stores under
  `<data_dir>/parth/.jarvis/uploads/`. Response `201 {"ok": true, "attachment":
  {"id", "kind": "image", "name"}, "url": "/v1/attachments/<id>"}`.
- `GET /v1/attachments/{id}` — returns the image bytes with its MIME type, or
  `404`. Only bare stored image filenames are accepted (no traversal).
- `GET /v1/study` (alias `/v1/study/list`) — `200 {"ok": true, "subjects":
  [{id, name, folder, folder_exists, created_at, updated_at, units: [{id,
  title, file, file_exists?, conversation_id, created_at, updated_at}]}]}`.
  Subjects link a heading to a folder on disk; each unit is a PARTH subchat.
  Persisted in `<data_dir>/study_subjects.json`.
- `POST /v1/study/{action}` with action `add_subject|delete_subject|add_unit|
  delete_unit` and JSON payload (`add_subject`: `{name, folder}`;
  `delete_subject`: `{subject_id}`; `add_unit`: `{subject_id, title, file?}`;
  `delete_unit`: `{subject_id, unit_id}`) → `200 {"ok", "message", "state",
  "conversation"?, "removed_conversation_ids"?}`. `add_unit` creates a PARTH
  conversation carrying additive `study: {subject_id, unit_id}` metadata;
  study turns run with cwd = subject folder and inject a `[STUDY WORKSPACE]`
  context block. Deleting a subject/unit removes its unit conversation(s).
- `GET /v1/models` — `200 {"ok": true, "models": [{name, size, params, family}],
  "current": "<model>"}` from installed Ollama models.
- `POST /v1/models/current` — body `{"model": "<installed name>"}`; validates
  installation (`400 model_not_installed` "that model is not installed"),
  persists the choice, resets `think_ok`; returns `{"ok": true, "model",
  "current"}`.
- `POST /v1/models/unload` — unloads the active model when idle, or defers while
  a turn is running; returns `{"ok": true, "pending": bool, "message"}`.
- `GET /v1/settings` / `POST /v1/settings` — body `{tools?, think?}` toggles
  persisted runtime settings (turning thinking on resets `think_ok`); returns
  `{"ok": true, "tools": bool, "think": bool, "model": "<model>"}`.

The browser preview keeps these honest: uploads/attachments/study actions/model
switching reject with `mock_preview`; study state returns an empty list; model
list is empty with a simulated current model; settings toggles stay in-page and
unload reports nothing to unload. Conversation rename, export and import are
supported locally in the browser preview mock and labeled as mock data (exports
stay in-memory until downloaded by the user).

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

`usage` is additive and optional. Besides the token/context fields
(`prompt_tokens`, `completion_tokens`, `context_limit`, `remaining_tokens`,
`percent`, `estimated`, `model`), both agent turn loops report Ollama eval
timing when the model provides it: `eval_duration_ms`,
`prompt_eval_duration_ms` and `tokens_per_second` (completion tokens divided
by eval duration across all calls in the turn). Multi-round turns also report
`prompt_tokens_total`, the sum of real prompt token counts across every call in
the turn (falling back to an estimate when a call lacks a count);
`prompt_tokens` stays the latest call's context occupancy.

Phase 4.6 adds scalar per-turn telemetry to `usage`: `duration_ms` (wall-clock
turn time), `model_calls` (model completion calls), `tool_rounds` (assistant
rounds that issued at least one tool call), `tool_calls` (tool calls requested
in those rounds) and `cache_hits` (automatic context cache hits plus
duplicate/prior-read tool reuse). These fields are counts and timings only;
tool arguments, outputs, paths and file contents are never logged in usage.
Fields are omitted when unavailable or invalid (`NaN`, negative, non-integer
counts), and imports preserve valid values while dropping invalid ones.

### Mapping to the desktop `BackendAdapter`

`desktop/src/lib/backend.ts` defines the presentation boundary. The adapter
exposes `onEvent(handler)` (plus `listConversations`, lazy `listMessages`,
`sendMessage`, `cancelTurn`, `resolveApproval`) and delivers decoded
`WireEvent` frames; `desktop/src/lib/chatEvents.ts` reduces them into message
state (coalescing `message.delta` text on animation frames, handling
`message.done` as authoritative, preserving partial text on
`message.error`/`turn.cancelled`/`turn.uncertain`, and mapping `tool.call` /
`tool.result` and `approval.request` / `approval.resolved` to activity and
approval cards). `message.status` updates the progress label and
`session.info` updates connection notices (including ephemeral
`history_expired`, which triggers a `GET .../messages` reload and cursor
reset). The desktop never writes a second journal: history comes from
`GET .../messages` (including partial reply, `tool_calls`, `approvals`,
`status_text` and `error` on reload), and live/replay events come from the
runtime journal. The Rust bridge (`runtime_bridge.rs`) keeps the bearer token
inside the shell and forwards decoded SSE events to the WebView; the token is
never exposed to the frontend, logged, or written to disk.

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

## 6. Backend driver boundary (Phase 4 wiring)

`RuntimeBackend` (`runtime/backend.py`) is the only boundary between transport
and agents:

- `agent_status()`, `list_conversations()`, `get_conversation(id)`,
  `create_conversation(agent, title)`, `list_messages(id)`,
  `start_turn(request: TurnRequest) -> TurnResult`.
- Inside `start_turn`, the driver calls `request.emit_delta(text)`,
  `request.emit_status(text)`, `request.emit_tool_call(...)`,
  `request.emit_tool_result(...)`, `request.request_approval(command,
  call_id=..., risk=..., timeout=...) -> bool`, and polls
  `request.is_cancelled()` (raising `TurnCancelled` is clean) so Stop is
  honored. Raising `BackendUnavailable` maps to an honest
  `backend_unavailable` error; any other exception is persisted as
  `turn.error` with `code: "runtime_error"`.
- `runtime/agents_backend.py::AgentsBackend` implements it for real:
  - PARTH runs inside `PARTH.reliability.turn_scope` using PARTH's own
    `chat_stream`, prompt/compaction, tool policy and evidence ledger. Its
    `confirm_ui` hook routes dangerous-tool prompts to
    `request.request_approval`; `run_command`/`write_file` confirmations are
    deduplicated to one explicit decision per tool call.
  - NALA runs inside `NALA.run_turn` with runtime hooks for streamed deltas,
    tool events, approvals (`ask_ok` + verification prompt), cooperative
    cancellation (`cancel_event` reaches `run_command`) and error
    propagation. NALA's stdout is discarded during a turn so the sidecar
    ready-line/pipe protocol stays clean.
  - Imports stay lazy until `/health` or the first turn. Writable agent data
    (memory, logs, backups, chats) is redirected under the runtime data
    directory; bundled persona/config files stay read-only resources.
  - A cancel during an outstanding approval resolves it as `cancelled`; a
    cancel during streaming stops the Ollama stream and rolls back NALA's
    in-memory turn. Partial deltas already persisted remain valid and honest.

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
  installer script. Models are never bundled; the lightweight local voice
  engine (`sherpa_onnx` native library + Python module) is bundled so voice
  works offline once its small models are downloaded on demand into
  `<app local data>\journal\voice\`.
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
  Runtime sidecar card renders this snapshot. Phase 4 adds token-safe bridge
  commands (`runtime_conversations_list`, `runtime_conversation_create`,
  `runtime_messages_list`, `runtime_message_send`,
  `runtime_approval_resolve`, `runtime_turn_cancel`, `runtime_stream_start`,
  `runtime_stream_stop`) and a `runtime-event` event carrying decoded SSE
  frames. The chat view uses these commands, so the Tauri app talks to the
  real agents. Additive voice commands (`runtime_voice_status`,
  `runtime_voice_transcribe`, `runtime_voice_speak`, `runtime_voice_install`)
  power dictation and spoken replies without exposing the bearer token. The
  browser preview adapter remains an explicitly labeled
  development mock; it is never presented as the real runtime.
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
