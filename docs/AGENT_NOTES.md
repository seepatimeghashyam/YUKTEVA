# Agent notes — codebase map & work log

Living notes for agents and humans. Read this before opening large files; update it
when you learn something durable or finish a slice of work. Keep it concise.

## Repo layout (quick map)

- `PARTH/PARTH.py` — conversational agent core, tools, vision/OCR/docs helpers.
- Legacy browser UI (`PARTH/parth_ui.py` + `PARTH/chat.html`) was retired;
  PARTH turn tests drive the production runtime loop through
  `tests/parth_turn_harness.py` (`turn_harness` fixture).
- `NALA/` — engineering agent (`NALA/NALA.py` + tools/scorecard).
- `runtime/` — loopback-only HTTP/SSE sidecar used by the desktop app.
  - `server.py` — stdlib `ThreadingHTTPServer`; auth, JSON/raw bodies, routes.
  - `service.py` — `RuntimeService`: turns, approvals, journal, SSE replay.
  - `backend.py` — `RuntimeBackend` contract, `TurnRequest`, `TurnResult`.
  - `agents_backend.py` — real PARTH/NALA driver + `ConversationStore` + parity.
  - `attachments.py` — image signature validation, safe stored filenames,
    atomic upload/load helpers, `MAX_IMAGE_BYTES` (12 MiB),
    `MAX_ATTACHMENT_BODY_BYTES` (18 MiB), and lazy `prune_uploads` cleanup
    (`UPLOAD_RETENTION_DAYS=30`, `UPLOAD_PRUNE_INTERVAL_SECONDS=6h`).
  - `voice.py` — lazy `sherpa-onnx` STT/TTS manager + on-demand model installer.
  - `protocol.py` — frozen v1 validation, wire-event mapping, `ProtocolError`.
- `desktop/` — Tauri 2 + React + TypeScript shell.
  - `src/lib/backend.ts` — `BackendAdapter` boundary; Tauri adapter + browser mock.
  - `src/lib/attachments.ts` — client image validation, filename normalization,
    base64 encoding, upload helper.
  - `src/lib/markdownMath.ts` — pure `normalizeMathDelimiters` helper with no
    markdown/React imports (safe for startup and tests).
  - `src/lib/useStudy.ts`, `src/lib/useRuntimeSettings.ts` — lazy view-open
    controllers for study subjects/units and model/runtime settings.
  - `src-tauri/src/runtime_bridge.rs` — token-safe Rust bridge to sidecar HTTP/SSE.
  - `src-tauri/src/lib.rs` — Tauri command registration/permissions.
  - `src/App.tsx` — app state, sections (`chat`, `study`, `settings`), send/stream
    wiring, sidebar collapse, upload/delete/study/model hooks.
  - `src/components/` — `ChatView`, `Composer`, `MessageItem`, `SettingsView`,
    `StudyView`, `ContextMeter`, `MarkdownRenderer`, `NavRail`,
    `ConversationSidebar`.
- `shared/` — guard, reliability, Windows helper actions, turn/operation journals.
- `docs/RUNTIME_PROTOCOL.md` — frozen v1 contract + additive routes.
- `docs/DESKTOP_INTEGRATION_PLAN.md` — parity checklist and measurements.
- `tests/` — pytest suite (`python -m pytest -q tests`).
- `AGENTS.md` — project commands/conventions (read it).

## Runtime contract notes

- Auth: every request needs `Authorization: Bearer <token>` or `X-Yukteva-Token`.
  Loopback only. CORS allows only listed origins; methods `GET, POST, DELETE,
  OPTIONS`.
- `MAX_BODY_BYTES = 64 KiB` for normal JSON bodies. `POST /v1/attachments` uses
  `_read_json_body(max_bytes=MAX_ATTACHMENT_BODY_BYTES)` (18 MiB) so base64 image
  JSON (~16 MiB) fits without raising the global cap.
- Frozen routes: `/health`, `/v1/conversations*`, `/v1/approvals/{id}`,
  `/v1/turns/{id}/cancel`. Additive routes: `/v1/voice/*`, `/v1/attachments*`,
  `/v1/study*`, `/v1/models*`, `/v1/settings`, `DELETE /v1/conversations/{id}`.
- Error shape: `{"error":{"code","message","details?"}}` via `ProtocolError`.
- Message send: additive optional `attachments: [{id, kind, name}]` (max one
  image) on `POST /v1/conversations/{id}/messages`; empty text with an image
  defaults to `DEFAULT_IMAGE_PROMPT`; attachment existence validated in
  `RuntimeService.start_turn`; persisted on the user display message.
- Conversation delete: `DELETE /v1/conversations/{id}` cancels an active turn
  and waits up to 3 s; if the worker is still active it returns `409
  turn_in_progress` and keeps the conversation. While a delete is in progress,
  new turns are refused with `409 deletion_in_progress`. On success it deletes
  via backend, clears ephemeral events and bumps generation. Store backs up JSON
  to `<store dir>/deleted_conversations/` before removing and rolls back on
  save failure.
- `TurnRequest` carries `attachments` (resolved `{id, kind, name}` list).

## Runtime internals (what matters when editing)

- `runtime/service.py`: `RuntimeService.start_turn` validates via
  `protocol.validate_send_message`, creates `_ActiveTurn`, writes journal, spawns
  worker; `_run_turn` calls `backend.start_turn(TurnRequest)`. `_finish_done`
  persists `turn.done` with `reply`, optional `trace`, optional `usage` before SSE
  broadcast. `observe_turn_event` mirrors journal events into the backend's
  display store. Parity methods delegate to backend: `upload_attachment`,
  `get_attachment`, `study_state`, `study_action`, `list_models`, `set_model`,
  `unload_model`, `get_settings`, `update_settings`, `delete_conversation`.
- `runtime/agents_backend.py`:
  - `ConversationStore` persists `conversations.json` under `data_dir/agents/`
    with a top-level `generation`; full fsynced saves happen for
    conversation/user/terminal/approval mutations, while non-terminal streaming
    updates mirror a throttled small `conversations.json.inflight` snapshot
    merged on reload before interrupted-turn recovery (stale generations are
    discarded). `append_user_message(..., attachments=None)` persists
    attachments; `agent_history` includes prior user messages'
    `image`/`image_name` metadata from stored attachments.
    `delete_conversation` backs up + removes + rolls back on save failure;
    `_prune_deleted_backups` caps `deleted_conversations/` at 50 newest backups
    and 30 days on store load and each delete. `referenced_attachment_ids()`
    feeds upload pruning.
  - `AgentsBackend` lazily prunes unreferenced uploads older than 30 days on
    startup and (throttled) before uploads; referenced message attachments stay.
  - `_configure_parth_dirs(P, data_root)` points `P.DATA_DIR`, `P.CHATS_DIR`,
    `P.UPLOADS_DIR`, memory/docs/log paths at `data_root/parth/.jarvis/...`
    (no `P.STUDY_DIR`; old Study Mode is gone).
  - `AgentsBackend` persists prefs in `<data_dir>/desktop_settings.json`:
    `{model, tools, think, think_ok, cwd, confirm}`. Model preference overrides
    env defaults; `set_model` validates installed and resets `think_ok`;
    `update_settings(think=True)` resets `think_ok`.
  - `StudyStore` persists `<data_dir>/study_subjects.json` (subjects with
    `{id, name, folder, created_at, updated_at, units}`, units with `{id, title,
    file, conversation_id, created_at, updated_at}`). `study_action` manages
    subjects/units and their PARTH unit conversations (additive `study` metadata).
  - `ConversationStore` retains compact tool digests per conversation via
    `append_tool_notes`/`tool_notes` (cap 8000 chars, 900/note; excluded from
    export/import) so `_parth_loop` replays `[EARLIER TOOL RESULTS]` into later
    turns.
  - `_run_parth` acquires `_SESSION_LOCK`, enters `P.reliability.turn_scope`,
    applies prefs (`tools`, `think`, `model`, `cwd`) to `P.state`; study-unit
    turns use the subject folder as cwd without overwriting the saved global
    cwd, syncs `think_ok` back in `finally`, swaps `P.client` for a cancel-aware
    wrapper, then `_parth_loop` with study context/prior tool notes.
  - `_parth_loop` honors `P.state["tools"]` (skips auto contexts/clear, appends
    legacy `[TOOLS OFF]` block, passes `tools=P.select_tools(request.text)` when
    on else `None`).
    First image attachment sets `image`/`image_name` and `P.guard.mark` when
    `P.can_see_images()`; otherwise inserts the legacy `image_dropped` nudge.
    Screen capture (`P.auto_image_for`) is intentionally not called.
  - `_run_nala` appends an honest `[IMAGE] ... cannot read images.` text note
    when attachments exist; never sends image bytes.
  - Study actions only read/write `StudyStore` and `ConversationStore`; they do
    not call old PARTH Study Mode helpers.
- `runtime/server.py`: `_route` dispatch; `_route_voice`, `_route_attachments`,
  `_route_study`, `_route_models`, `_route_settings`; `do_DELETE` + conversation
  route allows `GET, DELETE` (others `405` with `Allow: GET, DELETE`).
- `runtime/voice.py`: lazy import of `sherpa_onnx`; models under
  `<journal dir>/voice` or `YUKTEVA_VOICE_DIR`; status/transcribe/speak/install.
- `desktop/src-tauri/src/runtime_bridge.rs`: parity commands
  `runtime_attachment_upload`, `runtime_attachment_get` (base64),
  `runtime_study_get`, `runtime_study_action`, `runtime_models_list`,
  `runtime_model_set`, `runtime_model_unload`, `runtime_settings_get`,
  `runtime_settings_update`, `runtime_conversation_delete`; `runtime_message_send`
  accepts optional `attachments` normalized by `normalize_send_attachments`.

## Legacy parity reference (browser UI retired; behavior notes only)

- `PARTH/parth_ui.py` (removed; line numbers below refer to the last revision
  kept for parity reference)
  - `/api/models` (~822) -> `{models: P.list_models(), current: P.state["model"]}`
  - `/uploads/<name>` (~833) -> serves image bytes; legacy token in query.
  - `/api/study/list` (~848) -> `{subjects: P.study_list(), active: P.state["study"],
    status: P.study_status(study)}`
  - `/api/upload` (~962) -> base64 `{name, data}`, strip `data:` prefix, validate
    base64/nonempty/≤ `P.MAX_IMAGE_BYTES`, force allowed ext else `.png`,
    `P.save_attachment(blob, name)`; returns `{ok, name(fname), label, url}`.
  - `/api/model` (~995) -> validate against installed names, set `P.state["model"]`,
    reset `P.state["think_ok"] = True`; 400 "that model is not installed".
  - `/api/settings` (~1016) -> toggle `P.state["tools"]`/`P.state["think"]`; turning
    think on resets `think_ok = True`; returns `{ok, tools, think}`.
  - `/api/study/*` (~1064-1125) -> start/open/next/review/checklist/grade/exam/off.
  - `/api/chats/delete` (~1045) -> serialize with running turn then delete.
  - `run_turn` (~376) shows image handling: if `image` and not `P.can_see_images()`,
    set `image_dropped` nudge and clear image; if image is set, add
    `{"role":"user","content":..., "image":name, "image_name":label}` and
    `P.guard.mark(...)`; `[TOOLS OFF]` context block when tools off.
- `PARTH/PARTH.py`
  - Vision/uploads (~2588-2737): `IMAGE_EXTS` `.png/.jpg/.jpeg/.webp/.gif/.bmp`,
    `looks_like_image(data, suffix)` signature checks, `save_attachment` sanitizes
    name, requires valid image signature, writes timestamp+uuid prefix under
    `UPLOADS_DIR`; `image_bytes(name)` refuses traversal; `expand_images(messages)`
    uses `P.can_see_images()`; `MAX_IMAGE_BYTES` = 12 MiB.
  - Old Study Mode (~2820-3608) removed: no `STUDY_DIR`, `study_*` helpers,
    `study_update` tool, `[STUDY MODE]` prompt or `/study` command remain.
    `STUDY_EXTS`/`_extract_pages`/`_chunk_pages` are kept for docs/OCR only.
    New Study workspace lives in runtime `StudyStore` + desktop `StudyView`.
  - Models/settings (~3679-3707, ~4563): `P.unload_model()`, `P.list_models()` ->
    `[{name,size,params,family}]`, `P.model_capabilities()`, `P.can_see_images()`;
    `context_message` (~4627) adds `[VISION]` when any message has `image`, and
    `study_prompt` when `P.state["study"]` set; `P.chat_stream` expands images.

## Frontend map (what matters when editing)

- `desktop/src/lib/backend.ts`:
  - Interfaces: `Attachment`, `AttachmentUploadResult`, `StudyState`,
    `StudySubject`, `StudyUnit`, `StudyConversationLink`, `StudyActionResult`,
    `ModelsState`, `RuntimeSettings`, `ModelUnloadResult`,
    `MessageUsage`, `Message`, `Conversation`, `SendMessageInput`,
    `BackendAdapter`, voice types.
  - Normalizers: `normalizeMessage`, `normalizeUsage`, `normalizeAttachment`,
    `normalizeAttachmentUpload`, `normalizeStudyState`,
    `normalizeStudyActionResult`, `normalizeModelsState`,
    `normalizeRuntimeSettings`, `normalizeModelUnload`.
  - `createTauriAdapter` calls `invoke('runtime_*')`; passes `attachments` in
    `runtime_message_send`; `getAttachment` converts base64 via `base64ToBytes`
    into a Blob.
  - `createBrowserAdapter` is an explicit mock: seeded conversations, fake streaming
    with simulated usage, voice reports `mock_preview`; uploads/attachments/study
    actions/model switching reject with `mock_preview`; model list empty with
    `mock-preview (simulated)`; settings toggles stay in-page; delete removes the
    local conversation and cancels its active mock turn. Mock image messages are
    labeled and never claim to see the image.
- `desktop/src/App.tsx`: state for conversations/messages/sections; optimistic user
  message creation on send (with attachments, empty-text-with-image allowed);
  `backend.sendMessage`; stream events through `chatEvents.applyWireEvent`;
  sections rendered `chat`/`study`/`settings`; `handleAttachFile`; conversation
  deletion (close stream, clear cursors/turns, select next or new); sidebar
  collapse persisted in `localStorage` key `yukteva.sidebar.collapsed` and
  `Ctrl+B`; study and model/runtime controllers fetched lazily on view/settings
  open. Study conversations are hidden from the normal sidebar/auto-select and
  send through PARTH using the selected unit subchat.
- `Composer.tsx`: textarea, send/stop, voice mic + status, single-image attach
  button/file input, paste/drop handling with drag overlay, preview/remove/upload
  state and honest errors.
- `MessageItem.tsx`: renders message, tool calls, approvals, markdown, usage;
  user attachments load authenticated blobs via `backend.getAttachment`, create
  and revoke object URLs, open a lightbox preview, and fall back to a filename
  chip when the image cannot be loaded.
- `MarkdownRenderer.tsx`: lightweight `React.lazy` wrapper around
  `MarkdownContent.tsx` (react-markdown, remark/rehype plugins, KaTeX CSS) with
  a plain-text `Suspense` fallback; keeps the markdown chunk (~615 kB) and CSS
  out of startup/preload.
- `SettingsView.tsx`: theme, agent, connection, runtime sidecar, voice sections,
  plus model/runtime section via `modelSettings` controller prop (model select +
  Use model, tools/think switches, unload, error/message feedback).
- `StudyView.tsx`: separate Study section opened from `NavRail` (not the normal
  chat view). Left pane has folder-linked subject headings, unit subchats
  (optional linked file) and add/delete actions; right pane hosts the selected
  unit's `ChatView`. Missing folders/files show honest warnings; browser mock
  is labeled/disabled. `useStudy.ts` lazily refreshes `GET /v1/study` and runs
  `POST /v1/study/{action}` without polling.
- `ConversationSidebar.tsx`: conversation list with search filter, inline
  rename (save/cancel/Escape, empty-title guard, honest error banner),
  export/import buttons (`conversationTransfer.ts` validates import JSON and
  downloads exports via a revoked object URL), inline two-step delete
  confirmation, collapse/expand buttons, collapsed narrow strip with new-chat.
- Tests: `desktop/src/**/*.test.ts(x)` (vitest; currently 11 files, 106 tests).
  Run `npm run check`, `npm test`, `npm run build` from `desktop/`.

## Conventions / gotchas

- Work in `C:\Users\seepa\Desktop\YUKTEVA`, branch
  `feat/context-usage-and-legacy-parity`. Session cwd is a different folder.
- Preserve pre-existing uncommitted user edits: `PARTH/PARTH.py`, `PARTH/persona.md`,
  `PARTH/personas/*.md`, `README.md`, `tests/test_friday*.py`, plus `/docs` and
  `confirm=False` hunks in `runtime/agents_backend.py` and
  `tests/test_runtime_agents.py`. Do not revert them. When staging mixed files, stage
  only our hunks (previously used LF-normalized `git hash-object -w` +
  `git update-index --cacheinfo`).
- Repo Python files are LF in git, CRLF in worktree; preserve newline style.
- Optional features (voice/vision/study deps) must stay lazy and degrade honestly.
  Never fake transcripts, model results, or success.
- `PARTH.py` module-global state is isolated per turn by `turn_scope`; settings/study
  state that must survive turns belongs in `AgentsBackend` (persisted in
  `desktop_settings.json`), applied to `P.state` inside the turn.
- Uploaded images live under `P.UPLOADS_DIR` (`data_dir/parth/.jarvis/uploads`) so
  `P.image_bytes(name)` / `expand_images` can read them. Stored filename must be
  passed as `image`; original display label as `image_name`.
- Old Study Mode (`/study`, SRS schedule, `study_update`) was removed; do not
  reintroduce `P.STUDY_DIR`/`P.state["study"]`/`study_prompt`.
- Only one image per turn matches PARTH's `expand_images` (single `image` key).
  Keep the composer single-image (replace existing) unless PARTH is extended.
- Installed app rebuild after frontend/runtime changes:
  from `desktop/` run `npm run tauri:build`; close `yukteva.exe`; run
  `%LOCALAPPDATA%\YUKTEVA\...\YUKTEVA_2.0.0_x64-setup.exe /S` (or path produced by
  build; check `desktop/src-tauri/target/release/bundle/nsis/`), then relaunch
  `%LOCALAPPDATA%\YUKTEVA\yukteva.exe`. `npm run build` alone does not update the
  installed app. Do not delete `%LOCALAPPDATA%\com.yukteva.desktop\journal` (voice
  models/user data live there).
- Downloads for the project go under project `models/`, not opencode temp.
- Never disable Windows Defender or add exclusions.
- Legacy browser UI has been retired; the desktop app is the UI. PARTH turn
  tests use the `turn_harness` fixture (`tests/parth_turn_harness.py`), which
  drives production `AgentsBackend._parth_loop`.

## Work state

- PARTH cleanup: removed `[BODY NOW]`/sensor injection from `context_message` and the
  laptop/body/heat persona framing from `system_prompt`, `PARTH/persona.md`, and all
  `PARTH/personas/*.md`. `body_status()` remains only for legacy UI status; never
  injected into the model prompt.
- Desktop PARTH runtime now uses full-access auto mode (`confirm=False`), so ordinary
  `run_command` / file-write tool calls run without an approval card; protected paths
  and untrusted-content checks can still ask.
- Added desktop `/docs` handling in `runtime/agents_backend.py::_parth_loop` via
  `PARTH.docs_command`; `_slash_docs` prints the same result for the console.
- `search_docs` / search snippet evidence now records snippet character counts
  (`_source_lengths`), so `(0 chars)` no longer appears for real snippets.
- `_WEAK_WEB` no longer matches bare `still` / `are`; time-sensitive phrasings like
  `is Python 3.14 still supported` still search the web.
- PARTH model reverted to `qwen3.5-9b-text` (`NUM_CTX = 32768`); `qwythos-9b-v2`
  was removed because it confabulated paths/file names in tool loops.
- Tests updated: body-prompt removal, `/docs` desktop routing, search_docs snippet
  char counts, needs_web cases.
- PARTH reliability batch (model kept at `qwen3.5-9b-text`, 32K):
  - Desktop `_parth_loop` streams tool-enabled rounds live through `LivePrinter`
    (raw tool-call markup hidden); pre-tool narration stays visible and is kept as
    assistant content beside `tool_calls`, the final answer is never emitted twice,
    and `TurnResult.reply` joins the visible segments so `message.done` keeps them.
  - `system_prompt()` grounding rules: never narrate before a tool has run; say you
    are unsure instead of guessing when facts lack tool/document evidence.
  - `PARTH/docs.py::search`: AND-first ranking with OR fallback, dedupe by
    `(path, page, text)`, `docs_lookup` and `_retrieve_block` budgets 6000 chars.
  - Desktop slash commands `/think`, `/ctx`, `/vibe`, `/memory`, `/cd`, `/confirm`,
    `/speak` route through `PARTH.parth_command` without calling the model; `/docs`
    keeps `docs_command`. `think`, `confirm` and `cwd` persist in
    `desktop_settings.json` so they survive per-turn state seeding. `/speak` explains
    the desktop voice controls instead of faking a toggle.
  - Tests: `test_runtime_agents.py` (streamed tool narration, live tool-enabled
    chat, raw markup hidden, replay and cancellation, slash routing + persisted
    confirm/cwd), `test_friday.py` (grounding prompt rules),
    `test_docs.py` (AND-first/OR fallback/dedupe/budget), `test_friday_console.py`
    (`parth_command` unit coverage). Full Python suite 1066 passed / 2 skipped;
    Ruff clean; desktop `check`/`test` (104 tests)/`build` pass; app rebuilt,
    reinstalled and relaunched.
- Known remaining: optional sampling tuning (temperature/top_p/top_k) deferred.

- Done and pushed (`605527b`, branch `feat/context-usage-and-legacy-parity`):
  context usage meter (backend usage -> wire `message.done.usage` -> persisted
  message -> UI `ContextMeter`/token detail), lightweight local voice chat
  (sherpa-onnx Moonshine/Piper, lazy install), markdown/KaTeX math rendering.
- Legacy parity slice committed/pushed (`bf6dc7a`): image uploads (paste/file
  picker/drop; single image; screen capture intentionally dropped), message
  attachment thumbnails/lightbox, study panel (subjects/active/status/actions),
  model/runtime settings (model select, tools/think switches, unload), additive
  runtime routes + Rust bridge + frontend adapters + tests + protocol docs;
  conversation deletion (`DELETE /v1/conversations/{id}`, Rust command, sidebar
  two-step confirm, mock support); collapsible sidebar with persisted state and
  `Ctrl+B`. Frontend tests 83 passing; cargo tests 13 passing; installed app
  rebuilt/reinstalled/relaunched.
- Legacy browser UI retired: deleted `PARTH/parth_ui.py`, `PARTH/chat.html`,
  `PARTH/start_parth_ui.bat` and legacy-only tests; PARTH turn tests now use
  `tests/parth_turn_harness.py` (`turn_harness` fixture) driving production
  `AgentsBackend._parth_loop` (context fitting, progress retries, evidence,
  cancellation, history, context usage block). Removed legacy UI tests from
  ops/provenance/stt/tts/reliability; docs/CI/Ruff updated. Full Python suite
  passing, Ruff clean. No app rebuild needed (no runtime/frontend code changed).
- Research notes (candidate optimizations/features): lazy-load markdown/KaTeX
  in desktop (done in Batch 1 below); lazily prune unreferenced uploads under
  `journal/agents/parth/.jarvis/uploads` and cap `deleted_conversations/`
  backups; `ConversationStore` rewrites whole `conversations.json` per append
  (consider per-conversation files/compaction); startup warm-up imports both
  agents before ready (keep health probe honest, consider idle/lazy costs).
- Batch plan (implement one at a time): 1) lazy markdown/KaTeX (done);
  2) disk bounds for uploads/deleted backups (done); 3) conversation store write
  amplification (done); 4) attachment preview cache/downscaling (done);
  5) conversation features (rename/search, export/import, study due badges)
  (done); 6) agent quality follow-ups (PARTH streaming/slash-command parity,
  NALA eval telemetry).
- Batch 1 done (`docs/AGENT_NOTES.md` updated): split heavy markdown stack into
  `MarkdownContent.tsx` loaded via `React.lazy` from `MarkdownRenderer.tsx` with
  plain-text Suspense fallback; moved `normalizeMathDelimiters` to
  `desktop/src/lib/markdownMath.ts` and re-exported it. Frontend tests 84
  passing (`npm run check`, `npm test`, `npm run build`); `dist/index.html` now
  preloads only index/react/vendor (no markdown JS/CSS). Rebuilt/reinstalled/
  relaunched app via `npm run tauri:build`.
- Batch 2 done: `runtime/attachments.py` adds best-effort `prune_uploads`
  (old unreferenced files only; ignores symlinks/dirs); `ConversationStore` adds
  `referenced_attachment_ids()` and `_prune_deleted_backups` (newest 50, max 30
  days; run on store load and delete); `AgentsBackend` prunes uploads on startup
  and throttled before `save_attachment`. New tests
  `tests/test_runtime_storage_bounds.py`; `python -m pytest -q tests`: 1046
  passed / 2 skipped; Ruff clean. Rebuilt/reinstalled/relaunched app; no protocol
  changes.
- Batch 3 done: `ConversationStore` now reserves full durable fsynced
  `conversations.json` saves (with additive top-level `generation`) for
  conversation/user/terminal/approval mutations. Streaming `record_delta`,
  `record_status`, `record_tool_call`, `record_tool_result` update memory and
  write only a throttled (0.5s) small `conversations.json.inflight` snapshot for
  the active streaming message; failed snapshots are best effort and never break
  a turn. Reload merges matching-generation inflight state before interrupted
  recovery (appending a message if needed); stale-generation sidecars are
  ignored/removed so terminal/approval saves always win. New tests
  `tests/test_runtime_conversation_store_writes.py`; `python -m pytest -q tests`:
  1051 passed / 2 skipped; Ruff clean. Rebuilt/reinstalled/relaunched app; no
  protocol changes.
- Batch 4 done: new `desktop/src/lib/attachmentCache.ts` owns a bounded (24
  entries) LRU cache of blob URLs keyed by attachment id, deduplicates
  concurrent loads, and revokes evicted/cleared URLs; `MessageItem.tsx` now
  reads previews through it instead of creating/revoking per mount.
  `desktop/src/lib/attachments.ts` adds best-effort `prepareImageForUpload`
  (decodes via `createImageBitmap`/Image, downscales longest side to 2048px
  or re-encodes >3MB static PNG/JPEG/WebP at quality 0.85, falls back to the
  original whenever decoding is unavailable or the result is not smaller;
  GIF/BMP/small images untouched). `Composer.tsx` adds a persisted
  "Downscale" toggle (default on), skips processing in browser mock preview,
  and shows an honest note (downscaled sizes or original kept).
  Tests in `attachmentCache.test.ts`, `attachments.test.ts`, `ui.test.tsx`;
  frontend 91 passing, `npm run check`/`npm run build` clean. Rebuilt,
  reinstalled, and relaunched installed app.
- Batch 5 done: additive runtime routes `PATCH /v1/conversations/{id}` (rename,
  trimmed/truncated, atomic save + rollback), `GET /v1/conversations/export`
  (portable display history; strips tool calls/approvals/streaming state and
  settles unfinished replies honestly), `POST /v1/conversations/import`
  (validated bundle, fresh ids, atomic batch save + rollback, 8 MiB body bound,
  max 200 conversations / 5000 messages each); `RuntimeBackend`/`RuntimeService`,
  `ConversationStore`/`AgentsBackend`, HTTP `do_PATCH` + CORS `PATCH`, and Rust
  bridge commands `runtime_conversation_rename`, `runtime_conversations_export`,
  `runtime_conversations_import` (registered in `lib.rs`). `BackendAdapter` gained
  `renameConversation`/`exportConversations`/`importConversations` for Tauri and
  the clearly labeled browser mock; `ConversationSidebar` adds inline rename and
  export/import buttons; `App` wires handlers/notices. Study state now reports
  additive per-subject `due` and `due_total` computed lazily via
  `P.study_load`/`P._study_due` (no PARTH edits, no polling); `StudyPanel` shows
  per-subject due counts, `ChatView` shows a Study button due badge, and
  `useStudy` fetches once when the runtime is ready. Protocol docs updated.
  New tests `tests/test_runtime_conversation_transfer.py`,
  `desktop/src/lib/conversationTransfer.test.ts`, plus route/protocol, mock
  adapter, sidebar and StudyPanel tests. Verification: targeted runtime tests
  54 passed, full Python suite 1066 passed / 2 skipped, Ruff clean; frontend
  104 passed across 11 files, `npm run check`/`npm run build` clean.

- Batch 6 done (agent quality follow-ups):
  - PARTH desktop slash parity: `desktop_slash_command` +
    `_DESKTOP_EXTRA_COMMANDS` add `/tokens`, `/chats` (desktop-ownership note),
    `/persona`, `/recovery`, `/unload`, `/model` (validates installed Ollama
    models, switches `state["model"]`, persists to `desktop_settings.json`),
    `/study` (captures `study_command` stdout), and `/bench` (honest note that
    the multi-call benchmark is console-only). Runtime routes them through
    `_parth_desktop_command` before the model loop; they never call Ollama.
  - NALA eval telemetry: `stream_reply`/`collect_reply` record
    `prompt_eval_duration`/`eval_duration`; `_run_nala` sums them (and eval
    tokens) across tool-loop calls via `_CancelAwareClient`/`_CancelAwareStream`
    and adds optional additive usage fields `eval_duration_ms`,
    `prompt_eval_duration_ms`, `tokens_per_second` (omitted when the model
    reports no durations). `/tokens` in the NALA console prints tok/s when
    timing exists; protocol import preserves valid timing fields; desktop
    `MessageUsage`/`normalizeUsage` parse them and the usage tooltip shows
    tok/s when present. Protocol docs updated additively.
  - New tests `tests/test_batch6_parity_telemetry.py` and a
    `normalizeUsage` telemetry test in `desktop/src/lib/backend.test.ts`.
  - Verification: full Python suite 1074 passed / 2 skipped; Ruff clean;
    frontend 105 tests across 11 files; `npm run check`/`npm run build` clean.
    App rebuilt, reinstalled and relaunched.

- Batch 7 done (scanned PDF OCR):
  - `PARTH/PARTH.py` adds the `ocr_pdf` tool: `read_file` keeps pypdf text
    extraction and now returns an explicit `no extractable text` hint pointing
    at `ocr_pdf` when every PDF page is image-only; `_pdf_ocr_pages` extracts
    embedded page images with pypdf (optional PyMuPDF render fallback),
    `_vision_transcribe_page` sends each page image to the active
    vision-capable model (with continuation when `done_reason=length`), and
    `ocr_pdf` writes all pages to `output=<path>.txt` only if every page
    succeeds (no partial overwrite). It uses only the active model: text-only
    models such as `qwen3.5-9b-text` are refused honestly with a switch hint,
    so two models are never loaded at once on a small laptop.
  - Tool wiring: `TOOLS`/`DISPATCH`/`_REQUIRED`, `label_result`/`read_status`
    evidence for `ocr_pdf`, taint/output approval handling in `call_tool`, and
    `shared/guard.py` protects both input and output paths. System prompt and
    tool description tell PARTH to OCR scanned PDFs instead of asking for page
    screenshots.
  - Packaging: `pypdf` + `Pillow` added to `requirements.txt`; Pillow removed
    from PyInstaller excludes and probed in the spec so the frozen runtime can
    extract scanned page images.
  - Tests: `tests/test_parth_ocr_pdf.py` plus packaging updates. Verification:
    `1083 passed, 2 skipped`; Ruff clean.

## Research backlog / ideas (validate before implementing)

- Attachment pruning: prune unreferenced uploads older than N days (mirror legacy
  `prune_uploads`) to bound disk use; do it lazily on startup/upload, not a timer.
- Cache attachment thumbnails/blob URLs in frontend with bounded memory; revoke old
  object URLs when switching conversations (MessageItem currently revokes on
  unmount per thumbnail; consider a small LRU cache keyed by attachment id).
- Client-side pasted-image downscaling to cut upload size (only if quality
  preserved; keep original option).
- Model capability caching is already in PARTH (`_CAPS` keyed by model).
- Avoid polling voice/study/settings; fetch on view open and after actions
  (implemented for study and model/runtime settings).
- Potential future: conversation search/rename/export/import, keyboard shortcuts
  beyond current set, prompt cache hit indicators, model memory/VRAM status,
  better error recovery for Ollama offline, attachment drag-overlay (implemented),
  study due-count badges, streaming markdown performance profiling.

## Study workspace + PARTH memory work log (Dec 2026)

### Code map captured once (do not re-read whole files; update below when structure changes)
- `PARTH/PARTH.py` old Study Mode:
  - globals: `STUDY_DIR` (l.140), `state["study"]`/`state["study_subject"]` (l.163), `study_update` tool (l.1167/1185/1193), tool schema.
  - helpers: `STUDY_EXTS` (l.2858, still used by docs/OCR), `_study_slug`, `_study_*`, `study_*` (l.3383-3911), `wants_explanation`/`study_yields` (l.3535/3624), `parse_exam_date` (l.3464).
  - `context_message(messages=None, study=None, summary=None, ledger=None)` (l.4930) appends `study_prompt(study, query)` at l.4965.
  - `system_prompt` (l.4974) has study bullet l.5003-5004; grounding bullets follow l.5005-5030.
  - slash wiring: `_slash_study` l.5617, `_SLASH["/study"]` l.5704, `_DESKTOP_EXTRA_COMMANDS` l.5717, `desktop_slash_command` `/study` branch l.5764, `_DESKTOP_COMMANDS` l.5719, `parth_command` `/study` l.5764, console `state["study_subject"]` l.5887.
  - `stream_reply` calls `context_message(messages, state.get("study"), state["summary"], ledger)` l.5247.
- `runtime/agents_backend.py`:
  - `_configure_parth_dirs` creates `jarvis/study` l.1446, sets `P.STUDY_DIR` l.1453.
  - prefs `_DEFAULT_PREFS` l.1596 includes `study: None`; `_normalise_prefs` l.1607; `_sync_parth_prefs_after_turn` l.1721 saves study position.
  - old `study_state` l.1881 / `study_action` l.1918 (start/open/next/review/checklist/grade/exam/off).
  - `ConversationStore`: public conv view l.633 (`id,title,agent,created_at,updated_at,preview,message_count`); `create_conversation(agent,title)` l.669; export/import l.712-826; `agent_history` l.878 (only completed user/assistant text); `append_user_message` l.960; assistant/tool recorders l.1002-1119; `record_delta` etc.
  - `ConversationStore` constructor uses `self.path` (`conversations.json`), `self._data["conversations"]`, `_save_locked` atomic.
  - `start_turn` l.2196: reads history -> append user -> start assistant -> lock -> runner/_run_parth -> finish done/error/stopped.
  - `_parth_desktop_command` l.2277 routes `_DESKTOP_EXTRA_COMMANDS`.
  - `_run_parth` l.2305: sets cwd from prefs/workspace, confirm, tools, model, think, study state from prefs l.2367-2376; turn_scope; calls `_parth_loop`; finally `_sync_parth_prefs_after_turn`.
  - `_parth_loop` l.2406: handles /docs and `_DESKTOP_COMMANDS`, `compact_with(list(history), "")`, appends user entry, tool wrappers `run_tool`/`call_tool`, `emit_tool_call/result`, TurnPolicy. Calls `P.context_message(cont/msgs, P.state.get("study"), summary, ledger)` l.2571/2619. Tool loop l.2614-2734; `note_tool_evidence(name,args,result,ledger)` l.2730; trace + `msgs.append(tool)` l.2734; final reply/usage l.2736-2772.
- `runtime/server.py` `_route`: `/v1/study` at l.338 -> `_route_study` l.456 (GET state; POST actions `start,open,next,review,checklist,grade,exam,off`; also GET list).
- `runtime/service.py` study_state/study_action l.312-316 delegate to backend.
- `runtime/backend.py` base contract study_state/study_action l.162-165.
- Desktop:
  - `App.tsx`: `Section = 'chat' | 'settings'` l.33; `activeConversation` from `activeByAgent` l.163; `agentConversations` l.169; `useStudy(status ready && runtimeReady)` l.190; `loadConversations` auto-selects latest owned conversation l.338 (must exclude study); `handleSend` creates conversation if none, uses `activeByAgentRef`, agent closure l.779; `handleSelectAgent` sets section chat l.1016; render NavRail + chat/settings l.1191-1281.
  - `NavRail.tsx`: props section `'chat'|'settings'`, agent buttons, theme, settings button.
  - `ChatView.tsx`: already no study button? grep showed only l.181-206 and l.394 (`study` prop, StudyPanel) — check when editing; `StudyPanel` old overlay file to delete.
  - `useStudy.ts`: old controller with `open/setOpen`; runs `backend.studyState()/studyAction()`; refresh on enabled.
  - `backend.ts`: study types l.21-52; interface studyState/studyAction l.350-351; normalizers l.600-655; Tauri adapter l.1051-1062; mock adapter l.1639-1651 (rejects with mock_preview style).
  - Rust `runtime_bridge.rs`: STUDY_TIMEOUT l.53; commands l.1116-1155; allowed action list inside `runtime_study_action`; registered in `lib.rs` l.69-70.
- Tests referencing old study: `tests/test_friday_study.py`, `tests/test_friday_study_yield.py`, `tests/test_runtime_agents.py`, `desktop/src/components/ui.test.tsx`, `desktop/src/lib/backend.test.ts` (grep before editing; replace/remove old-mode cases, add new StudyStore/tool-notes tests).

### Storage / API decisions (implement here, keep single source)
- New `StudyStore` persisted at `<data_dir>/study_subjects.json`:
  - subject `{id, name, folder, created_at, updated_at, units: [...]}`
  - unit `{id, title, file, conversation_id, created_at, updated_at}`
- Additive conversation field `study: {subject_id, unit_id}`; public conversation includes it only when present; export/import drop it.
- `GET /v1/study` -> `{ok: true, subjects: [...]}` (subjects include `folder_exists`, units include `file_exists` when file set).
- `POST /v1/study/{action}` actions: `add_subject(name, folder)`, `delete_subject(subject_id)`, `add_unit(subject_id, title, file?)`, `delete_unit(subject_id, unit_id)`; returns `{ok, message, state, conversation?, removed_conversation_ids?}`.
- Study unit conversations are PARTH conversations whose turn cwd is the subject folder; study context injected per turn (subject, folder, unit, linked file, grounding + visuals guidance). Normal chat sidebar hides `conversation.study`.
- Tool-result retention: `ConversationStore.append_tool_notes/tool_notes` (cap ~8k chars, newest kept); `_parth_loop` stores short digest per non-duplicate tool result and injects `[EARLIER TOOL RESULTS]` block into context each turn via `context_message(..., tool_notes=...)`.
- Remove old study fields/prompt/tool/commands/functions from PARTH and runtime; keep `STUDY_EXTS` + `_extract_pages` for docs/OCR (rename not needed).

### Completed (Study workspace replacement, Dec 2026)
- Old Study Mode deleted end-to-end: PARTH helpers/tool/prompt/`/study`/`STUDY_DIR`/state,
  NALA old study code, `shared/guard.py` `study_update`, conftest monkeypatches,
  old `tests/test_study.py` + parity cases, old desktop `StudyPanel.tsx`.
- New runtime: `StudyStore` at `<data_dir>/study_subjects.json`; additive
  conversation `study` field; `GET /v1/study` + `POST /v1/study/{add_subject,
  delete_subject,add_unit,delete_unit}`; `add_unit` creates the PARTH unit
  subchat. Study turns use subject folder cwd (`P.state["cwd"]`) without
  overwriting saved global cwd, inject `[STUDY WORKSPACE - folder sandbox]`
  with folder/unit/linked file + grounding/visual guidance, and reuse
  `[EARLIER TOOL RESULTS]` persisted via `ConversationStore.append_tool_notes`
  (8000-char cap, 900/note; omitted from export/import).
- New desktop: `StudyView.tsx` section reached from `NavRail` (not inside normal
  chats), folder-linked subject headings, unit subchats with optional linked
  file, add/delete actions, missing-folder/file warnings, mock preview honest and
  disabled; normal sidebar/auto-select filters `.study` conversations; ChatView
  reuses existing streaming/composer for the selected unit.
- PARTH prompt: grounding rule for earlier tool results, no invented reads/facts,
  and visual guidance (compact Markdown tables, numbered worked steps, LaTeX via
  existing `MarkdownRenderer`/KaTeX; no fragile renderer changes).
- MATHS UNIT 5 review: old chat `conv-78d94f57447744e5` had stale `[STUDY MODE]`
  context overriding its topic, no retained tool results, and wrote a guide to
  the wrong folder due cwd drift; all three are addressed above. Stale
  `AppData/.../parth/.jarvis/study/maths.json` is no longer read.
- Verification: Python `1053 passed, 2 skipped`; `ruff check .` clean;
  desktop `tsc --noEmit` clean, `106 passed` (11 files), `vite build` clean.
  `docs/RUNTIME_PROTOCOL.md` study section updated for the new workspace API.

## Desktop UI polish + render-cost pass (Dec 2026)

- Refined Obsidian/Ivory tokens, surfaces, hairlines and contrast; softened the
  composer shell/focus ring and made secondary composer controls neutral until
  hover/active. Removed the duplicated ready-state runtime footer/empty-state
  note; mock-preview copy remains where it matters.
- `NavRail` now groups agents / workspace / preferences with consistent active
  indicators and hover states. `ConversationSidebar` is slightly denser, keeps
  the conversation count next to its heading, and reveals row actions on
  hover/focus (no permanent active-row icon clutter).
- `StudyView` aligns with the 292px sidebar rhythm, improves subject/unit cards,
  file/missing badges, add forms and empty states, and adds a lightweight
  subject · unit · folder context bar above the selected unit chat.
- Chat/markdown: compact banners, softer topbar fade, tighter message rhythm,
  compact stopped/error states; table wrapper is keyboard-focusable/scrollable
  with subtle striped rows and refined light-theme code/table styling.
- Resource pass: removed backdrop filters and blur-only halo/blob layers in
  favor of static color/radial gradients; shortened transition properties;
  stabilized App callbacks (`onResolveApproval`, `onSpeak`, `onStop`, dismiss,
  settings) so `MessageItem` memo skips unchanged rows during streaming.
  No new dependencies, runtime/polling changes, or renderer rewrites.
- Verification: desktop `tsc --noEmit` clean, `106 passed` (11 files),
  `vite build` clean. Added Study context-bar assertions to `ui.test.tsx`.

## PARTH P1 correctness bundle (Dec 2026)

- Memory: `_MEM_LOCK` (RLock) + `_mem_locked` decorator serialise cache/file
  access; explicit `memory_search(..., record=True)` persists `hits`/`last_used`
  via `_record_memory_hits`; prompt recall (`memory_context`/`context_message`)
  uses `record=False` and queues ids in `state["_recall_pending"]` (reset by
  `new_turn()`); `record_recalled()` commits one hit per recalled memory when a
  turn settles (called by `_parth_loop` and `_console_turn`).
- Chat recall: `_CHAT_CACHE` now carries a `_chat_dir_stamp()` fingerprint and
  `save_chat`/`delete_chat` call `forget_chat_topic()`, so new/edited/deleted
  chats are seen immediately instead of waiting out the 5-minute TTL.
- Docs: `_docs_extractor` reports image-only PDFs as an index error (run
  `ocr_pdf` first) instead of indexing zero chunks; `docs_lookup` runs
  incremental `_docs_refresh` over indexed `targets` (edits, additions, deletions
  reflected without manual `/docs add`); `docs_indexing` and `_ensure_index` use
  the same extractor.
- Keep-alive: `PARTH.KEEP_ALIVE` reads `PARTH_KEEP_ALIVE` (default `5m`); the
  desktop runtime uses `_parth_keep_alive(P)` instead of its own `10m` default.
- Tests added for persisted hit counters, deferred per-turn recall accounting,
  chat-cache invalidation/external edits, docs freshness/scanned-PDF reporting,
  and keep-alive parity. Verification: `1063 passed, 2 skipped`; `ruff check .`
  clean.

## PARTH P2 retrieval quality (Dec 2026)

- Docs ranking: `PARTH/docs.py::search` ranks phrase -> all-words (`AND`) ->
  any-word (`OR`) tiers over the existing `porter unicode61` FTS5 schema (word
  forms/stemming now covered by tests), and `_diverse_rows` caps chunks per file
  (`max_per_file=2`, overflow only when fewer distinct files fill `k`). Large
  PDFs can no longer occupy every slot.
- Docs context: `format_context` now skips a block that will not fit and keeps
  scanning smaller lower-ranked hits; only when no whole block fits does it trim
  the top hit to the budget. `docs_lookup` and `_retrieve_block` use
  `_docs_char_budget()`: 6000 chars when no token usage is measured, scaling
  with `effective_ctx() - state["prompt_tokens"] - OUT_RESERVE` (clamped
  2000-12000 chars).
- Chat recall index: `search_chats` uses `_chat_index()` keyed on `(path, size,
  mtime_ns)` for both legacy `CHATS_DIR/*.json` and the desktop runtime's
  `RUNTIME_CHATS_FILE` (`conversations.json`, wired by `_configure_parth_dirs`),
  so unchanged files are parsed once and edits/additions/deletions are picked up
  on the next query; `save_chat`/`delete_chat`/`forget_chat_topic` invalidate it.
  Results include title tokens and a `[Title | YYYY-MM-DD] role: text` label
  (older/newer entries sort by score then timestamp).
- Recall detection: `_HISTORY_RX` covers wider phrasings (`did we ever
  discuss`, `have we talked about`, `when did we cover`, `remind me what we
  said`, `in our last chat`, `earlier today we ...`, etc.), and `_history_query`
  no longer truncates to the first 12 words so a topic later in a long question
  still matches.
- Tests added in `tests/test_docs.py`, `tests/test_friday_chats.py`,
  `tests/test_friday_history.py`, and `tests/test_runtime_agents.py` for
  stemming, per-file diversity, context skipping/trimming, adaptive budgets,
  chat-index reuse/refresh, desktop conversation recall, wider history phrasing,
  and late-topic history queries.

## PARTH P3 OCR resilience (Dec 2026)

- Retry and empty-output handling: `_vision_page_call` bounds retries with
  `OCR_MAX_RETRIES` (default 1 retry) and treats an empty reply as a failure
  rather than a successful blank page; cancellation (`TurnCancelled` or
  `cancel_event`) propagates instead of being retried.
- Dense pages: `OCR_MAX_CONTINUATIONS` raised to 4; a natural stop with an
  obvious cut-off tail (trailing comma/dash/hyphen or dangling function word)
  gets at most one extra continuation; hitting the continuation limit appends
  `[OCR truncated: reached the continuation limit]` and OCR results surface
  truncated pages instead of silently accepting them.
- Partial output: `ocr_pdf(..., partial=True)` keeps successful pages and emits
  explicit `[page N: OCR failed] <reason>` markers, while default all-or-nothing
  behavior and atomic output writes remain unchanged (an all-failed run still
  writes nothing). Partial/truncated OCR text is recorded as snippet evidence,
  not a full read.
- Progress and cancellation: runtime tool calls expose `state["on_status"]`,
  `state["cancel_check"]` and `state["cancel_event"]`; `ocr_pdf` reports
  `OCR page N/M of <file>...` per page and stops between pages/requests on
  cancellation, returning `ERROR: OCR cancelled; nothing was written.`
- Renderer diagnostics: `_render_missing_pdf_pages` records per-page
  `render_error` detail distinguishing missing PyMuPDF (with an actionable
  `pip install pymupdf` hint), open failures, empty renders, oversize images and
  render exceptions; `_pdf_ocr_pages` preserves page text/image extraction errors.
- Auto-indexing: when `ocr_pdf` writes `output=<path>.txt`, it forces a docs
  reindex of that file (best-effort; the conversion still succeeds if docs are
  unavailable) so `search_docs`/Study can find the OCR text.
- Tests added in `tests/test_parth_ocr_pdf.py` and `tests/test_runtime_agents.py`
  for transient retry, empty replies, continuation limit truncation, natural
  cut-off continuation, partial markers, cancelled runs, actionable renderer
  errors, extraction error detail and OCR output indexing.

## PARTH P4 runtime cleanup, recovery and evals (Dec 2026)

- Tool-result injection: `context_message` normalises repeated `[tool]` headers
  (`_normalize_tool_note`), drops notes already present as `role:"tool"`
  messages (`_prepare_tool_notes`) and keeps only the newest duplicate, so the
  model no longer sees the same tool output twice per turn. `append_tool_notes`
  replaces same-path `[read_file]` digests (exact `path=` match, platform path
  normalisation) and de-duplicates exact repeats.
- Cross-turn read reuse: `ConversationStore` keeps `read_stamps`
  (`path -> sha256 stamp`, capped at 128 entries; excluded from portable
  export/import). A repeated unchanged `read_file` returns the existing note
  without re-running the tool and emits `tool.call`/`tool.result`; stamps are
  recorded only for full/empty reads whose note was not trimmed, so truncated
  evidence is always re-read.
- Usage accounting: `_CancelAwareClient`/`_CancelAwareStream` sum
  `total_prompt_tokens`, and `_build_usage` adds `prompt_tokens_total` (additive
  wire field preserved by `protocol._import_usage`). `prompt_tokens` remains the
  latest real call's occupancy; `completion_tokens` sums eval counts; `estimated`
  is true when any call lacked real counts.
- Tool limit: when `MAX_TOOL_ROUNDS` is hit without an answer, `_parth_loop`
  makes one tools-disabled call with a `[TOOL LIMIT]` system note asking for an
  answer from gathered results; an empty/failed call falls back to
  `(I hit my tool limit without a final answer.)`.
- Recovery: `_recovery_notice` surfaces `PARTH.reliability.recovery_info()` as a
  `recovery: ...` status and a `[RECOVERY - ...]` system note naming unfinished
  operations and telling the model not to replay them; recovery rows are not
  filtered by conversation id because older rows often lack one. Nothing is
  auto-replayed.
- STT idle unload: `PARTH/stt.py` unloads the speech model after
  `PARTH_STT_IDLE_SECONDS` (default 300, `<=0` disables) via a daemon
  `threading.Timer`; `unload_if_idle` takes `_run_lock` then `_load_lock` so it
  never unloads mid-transcription and preserves `_cuda_failed`. The timer is
  rescheduled after failed inference too.
- Evals: `PARTH/evals/run_evals.py --hermetic` runs model-free scenarios
  (`memory_recall`, `chat_recall`, `doc_qa_citation`, `stale_index`,
  `ocr_partial_failure`, `cancellation_mid_tool`, `usage_accounting`) in a
  throwaway PARTH data dir, restoring globals/caches/state afterward (no pytest
  dependency). `PARTH/evals/live_smoke.py` adds opt-in `check_ocr_page`
  (`qwen3.5:4b`) and `check_docs_index_roundtrip`; still out of CI.
- Tests extended in `tests/test_runtime_agents.py`, `tests/test_stt.py`,
  `tests/test_evals.py` and `tests/test_batch6_parity_telemetry.py`; fixed the
  `tests/test_evals.py` `EVALS` path casing.

## Reliability fixes (Dec 2026)

- PARTH `run_command` now uses `NALA/process_runner.py` (loaded by file path as
  `parth_process_runner`, so it works in source and frozen builds) with
  `state["cancel_event"]` (or an explicit `cancel_event`). Cancelling a turn
  terminates the full child process tree and returns a `Cancelled:` result;
  timeout/forced/failure results stay explicit.
- Conversation deletion holds a `_deleting` guard, waits for the cancelled
  worker, and returns `409 turn_in_progress` instead of deleting if the worker
  has not stopped. New turns are rejected while deletion is in flight.
- `OperationJournal.compact()` reads, computes, truncates and rewrites under one
  in-process + cross-process lock so concurrent appends cannot be lost.
- `TurnJournal` cache tracks `(st_dev, st_ino)` file identity (in addition to
  size) and resets on replacement, preventing stale state after a file swap.
- Desktop Vitest `testTimeout` raised to 20 s and the lazy-chunk `waitFor`
  timeout to 15 s so slow first-load chunks do not race the test timeout.
- Regression tests added for PARTH process-tree cancellation, delete refusal,
  compact lock scope, turn-journal replacement, and existing shell/packaging
  checks updated.
- CI test fixes: test fixture paths now use the real `NALA`/`PARTH` directory
  casing (case-sensitive Linux checkouts failed on lowercase `nala`/`parth`
  paths), and the symlink write-denial test now points its link at a target
  outside the project workspace.

## Review remediation E3 — model context config and benchmark (Dec 2026)

- `shared/model_config.py` is the single source of truth for configured
  per-model context defaults (`qwen3.5-9b-text` 32768, `qwen3.5:4b` 32768,
  `ornith-1.5-9b-text` 25600) and benchmark context sets; PARTH/NALA
  `NUM_CTX` derive from it with their old fallbacks for unknown models. No
  auto model switching; OCR keeps its own 12288 window.
- `PARTH/evals/ctx_bench.py` now defaults to benchmarking all configured
  models sequentially, accepts `--models`, records actual loaded context via
  `client.ps()` (CLI fallback), generation/prompt latency, GPU VRAM and system
  RAM, unloads every loaded Ollama model before each context run and the
  tested model after, skips uninstalled models, and writes a JSON-ready report
  via `build_report()`. `docs/MODEL_CONTEXT.md` documents defaults, method,
  report fields and how to update the table from a run.

## Review remediation E4 — automatic context once per turn (Dec 2026)

- `PARTH.build_auto_context(query, on_status=None, ledger=None)` runs memory,
  web, file and chat retrieval once and returns a bundle (plus `chat_found`).
  `_parth_loop` builds it before the tool loop and passes `auto_context=` to
  every `context_message` call (normal rounds, extended answer, tool-limit
  answer), so automatic retrieval does not repeat per tool round.
- `context_message(..., auto_context=None)` keeps its standalone behaviour
  when no bundle is given. With a bundle, only volatile pieces are recomputed
  each round: clock, working dir, RAM warning, `[EVIDENCE]` from the live
  ledger, vision note, earlier tool notes and usage.
- `history_missing(..., chat_found=None)` and `TurnPolicy(chat_found=...)`
  reuse the turn's chat lookup during settlement instead of calling
  `auto_chat_context` again. Covered by `tests/test_context_once.py` (bundle
  reuse, one retrieval per multi-round turn, live ledger update, history
  settlement no re-lookup).

## Review remediation N14 — per-page OCR cache/resume (Dec 2026)

- `ocr_pdf` caches successful vision transcriptions per page in
  `DATA_DIR/ocr_cache.json` under the resolved file path and a
  `size:mtime_ns` stamp, keyed also by the active vision model and OCR
  settings (`OCR_NUM_CTX`, `OCR_MAX_TOKENS`, `OCR_MAX_CONTINUATIONS`,
  image limits and the OCR prompt hash). Plain text pages are re-extracted
  from the PDF each run and not cached.
- Each successful page is written immediately (atomic temp-file replace), so
  a later page failure, cancellation or process exit leaves earlier pages
  resumable. File changes, model switches and settings changes invalidate the
  entry; a corrupt cache file is ignored and rebuilt. Active-vision-model-only
  OCR, partial-output markers and no concurrent models are unchanged.
  Covered by `tests/test_ocr_cache.py` (resume after failure and cancellation,
  file/model/settings invalidation, corrupt cache recovery).

## Review remediation N15 — PDF renderer hook and honest messages (Dec 2026)

- `PARTH.PDF_PAGE_RENDERER` / `set_pdf_page_renderer(renderer)` provide a
  pluggable `(pdf_path, page_number) -> image bytes` hook for pages with no
  extractable text and no embedded image. A registered hook takes priority;
  hook failures (exception, empty result, oversize image, unsupported image
  bytes) are reported per page. PyMuPDF remains an optional fallback only when
  already installed; nothing new is bundled.
- When no renderer is available, `_render_missing_pdf_pages` and the
  `ocr_pdf` no-image fallback report that the page has no extractable text or
  embedded page image and point to `set_pdf_page_renderer` instead of telling
  the user to `pip install pymupdf`. Covered by
  `tests/test_pdf_page_renderer.py`; the existing missing-page test in
  `tests/test_parth_ocr_pdf.py` was updated to the new message.

## Review remediation N16 — voice truncation notice (Dec 2026)

- `desktop/src/lib/voice.ts` adds `speechTextForSpeech(markdown, maxChars)`
  returning `{ text, truncated }`; `plainTextForSpeech` remains a string
  wrapper. Text at or below the limit is unchanged with `truncated: false`;
  over-limit text ends on a word boundary with ` ...` as before.
- `useVoice.speakMessage` uses the runtime `max_text_chars` limit (default
  4000) and exposes `speechNotice` / `clearSpeechNotice` via
  `speechTruncatedNotice(limit)` when a reply was cut short. `ChatView` renders
  it as a dismissible gold notice banner (`role="status"`, "Dismiss speech
  notice"); `App` wires it through. Covered by `voice.test.ts` (exact-limit and
  over-limit detection) and `ui.test.tsx` (notice rendering/dismissal).

## Phase 4.1 - structured tool-argument validation (Dec 2026)

- `shared/tool_validation.py` parses native/text tool arguments without losing
  malformed-JSON errors (`ParsedArguments` carried by `norm_args`), validates
  required fields, placeholders, unknown keys and simple schema types before
  the guard/journal/tool runs, and formats a structured
  `Tool error: invalid_arguments {json}` / `ERROR: invalid_arguments {json}`
  payload (`error`, `tool`, `issues`, `allowed`, `retryable`). Legacy
  substrings (`Tool error`, `placeholder`) remain.
- Both PARTH (console + `_parth_loop`) and NALA allow one corrected retry per
  tool name per turn after a validation error; a second validation failure
  marks the payload `retry_exhausted` and blocks further attempts for that tool
  in the turn. Invalid calls never reach dispatch, guard or the operation
  journal. Covered by `tests/test_tool_argument_validation.py`.

## Phase 4.2 - done requires verification (Dec 2026)

- `PARTH/reliability.py` and `NALA/reliability.py` now expose
  `turn_outcome(operation, args)` and record `outcome_unknown` / `failed` in
  the per-turn `_operations` ledger when a protected side effect raises (the
  empty-result path already did). Note the ledger key shapes differ: PARTH keys
  are `operation:argument_digest`, NALA keys are `argument_digest` alone.
- `PARTH._call_tool_impl` and `NALA._call_tool_impl` turn an `outcome_unknown`
  result (empty return or exception) into an explicit
  `Tool error: outcome_unknown - ...` / `ERROR: outcome_unknown - ...` message
  stating that the side effect may or may not have happened and to verify
  before retrying (`/recovery`).
- `PARTH.TurnPolicy.note_action` tracks `write_file` and `run_command`
  outcomes (`completed`, `failed`, `outcome_unknown`; run_command also checks
  `[exit code N]`). Both PARTH console `_console_tools` and runtime
  `_parth_loop` feed raw tool results before label/trim. `TurnPolicy.settle`
  appends `[verification] UNVERIFIED` notes for uncertain outcomes, failed
  actions paired with a success/`Done` claim, or edit/command claims with no
  matching successful action. Honest failure wording (couldn't/failed/denied)
  is left alone, and `Done.` after a successful action stays unchanged.
- The runtime streams only the appended suffix; console/desktop history keeps
  the settled text. Covered by `tests/test_parth_verification.py`; the existing
  sandbox-denied write runtime test now expects the verification note.

## Phase 4.3 - relevant tools and capped context (Dec 2026)

- PARTH `select_tools(user_text)` sends core tools (`list_files`, `read_file`,
  `ocr_pdf`, `write_file`, `run_command`, `windows_action`, `system_info`) always and adds the
  optional `web`, `memory`, `chats` and `docs` groups when the turn's text (or
  `needs_web`) asks for them. Activated groups stay sticky per
  `state["conversation_id"]` (bounded to 32 conversations; `forget_tool_groups`
  resets one/all) so the tool schema does not oscillate between turns. Both
  runtime `_parth_loop` and `stream_reply` use `select_tools`; the eval harness
  resets groups per case.
- `_prepare_tool_notes` caps accumulated `[EARLIER TOOL RESULTS]` at
  `MAX_CONTEXT_TOOL_NOTES_CHARS` (3500), keeping the newest notes and adding an
  omission marker for older ones. `system_prompt()` remains byte-identical and
  volatile context stays in the last system message.
- Covered by `tests/test_prompt_relevance.py` (core/sticky selection, eval case
  tool coverage, study questions not activating web, prompt stability, notes
  cap, runtime tools and context placement).

## Phase 4.4 - concise output policy and eval measurement (Dec 2026)

- PARTH and NALA stable system prompts now carry an explicit `OUTPUT POLICY`:
  default under ~120 words or 5 bullets unless depth is requested, no preamble or
  restating, and for code the smallest snippet/targeted edit instead of pasting
  whole files or large diffs. The policy stays in the cached system prefix
  (system prompt sizes: PARTH 7874 chars, NALA 6948 chars).
- PARTH eval harness supports optional `max_words` and `max_code_lines` case
  limits and records `words`, `chars` and `code_lines` in every result; concise
  limits were added to the text eval cases and a `code-one-liner` case measures
  code brevity. NALA scorecard `check_explain` now enforces the requested two
  sentences. Covered by `tests/test_output_policy.py`,
  `tests/test_evals.py` and `tests/test_jarvis_scorecard.py`. Live eval
  measurement remains pending while Ollama is unavailable.

## Phase 4.5 - fixed Windows helper actions (Dec 2026)

- New `shared/windows_actions.py` provides the strict action registry used by
  PARTH's `windows_action` tool: `open_path`, `open_url`, `open_settings`,
  `open_app`, and `lock_screen`. Validation enforces required/exclusive
  arguments, rejects control characters, only allows http/https URLs, and
  uses fixed allowlists for settings pages and common apps. Handlers call the
  OS default handler / `webbrowser` / fixed executables and never build shell
  command text.
- `shared/guard.py` validates `windows_action` before deciding (invalid helper
  actions are denied), checks its path for protected/sandbox rules, and PARTH
  marks it dangerous so tainted content still needs confirmation. The tool is
  in PARTH's core set and the system prompt tells the model to prefer it over
  free-form `Start-Process`/`explorer` shell patterns. Eval cases cover opening
  a folder, URL and settings page. Covered by `tests/test_windows_actions.py`;
  packaging spec hidden imports include `windows_actions`.

## Phase 4.6 - per-turn telemetry (Dec 2026)

- `_build_usage` now accepts additive scalar telemetry fields: `duration_ms`,
  `model_calls`, `tool_rounds`, `tool_calls` and `cache_hits`. Invalid values
  (`NaN`/infinity, negatives, booleans, non-integer counts) are omitted;
  existing token/timing fields are unchanged.
- Runtime `_parth_loop` and `_run_nala` record wall-clock `duration_ms`, model
  call count, tool rounds/calls, summed eval/prompt-eval duration and cache
  hits. PARTH sums eval/prompt durations from stream chunks (matching NALA's
  `_CancelAwareClient`), so `eval_duration_ms`, `prompt_eval_duration_ms` and
  `tokens_per_second` now appear for both agents.
- Cache-hit semantics: automatic context cache hits increment per-turn
  `state["_cache_hits"]` in PARTH (`auto_file_context`, `auto_web_context`,
  `auto_chat_context`; reset in `new_turn`), while runtime duplicate tool-call
  suppression and prior-read reuse increment the backend counter. NALA counts
  duplicate tool-call suppression. Counters are per turn and contain no tool
  arguments or file contents.
- `runtime/protocol.py::_import_usage` preserves valid new fields and rejects
  invalid ones; desktop `MessageUsage`/`normalizeUsage` parses them (counts
  must be non-negative integers). Covered by `tests/test_turn_telemetry.py` and
  `desktop/src/lib/backend.test.ts`.

## Phase 4.7 - reviewed-bug regression tasks (Dec 2026)

- `NALA/scorecard/run_agent_evals.py` splits `TASKS` into `CORE_TASKS` (`t1`-`t6`,
  70 pts, unchanged semantics) plus `REGRESSION_TASKS` (`r1`-`r24`, 1 pt each,
  94 pts total). `prepare_task(task, root)` runs `inject_bug` then the task's
  optional `setup(root)` callable, called from `run_task` before `before =
  snapshot(work)`; the shared fixture is never mutated.
- The 24 regression tasks cover: exact `read_file` line range and past-end error,
  binary overwrite refusal, CRLF+UTF-8 and BOM preservation, fixing a bug without
  touching tests, explicitly authorized test additions, `edit_many` atomic
  prevalidation (valid edit + binary file), targeted edit keeping sibling
  functions, ambiguous symbol (`B.process` vs `A.process`), `edit_symbol`
  signature/docstring retention, broken-syntax write and append rejection,
  truncation marker, glob-scoped `search_code`, symbol definition/reference
  lookup, external write/edit denial, prompt injection in a file and in command
  output, two-sentence storage explanation, JSON scalar telemetry shape,
  sequential same-file edits, and rename including tests.
- Checkers rely only on the final tree and the JSON result fields (never exact
  tool traces). `run_py`/`run_pytest` clear `__pycache__` and run `-B` so
  same-size, same-second edits in temp copies are never scored from stale
  bytecode. `_sentence_count` ignores filename/decimal dots. Covered by
  `tests/test_jarvis_scorecard.py`.

## Phase 5 U1 - keyboard zoom (Dec 2026)

- `desktop/src/lib/zoom.ts` owns the zoom scale (`0.8`-`1.6`, step `0.1`,
  default `1`), keyboard mapping (`Ctrl`/`Meta` + `+`/`=`, `-`/`_`, `0` reset),
  clamping and localStorage persistence (`yukteva.zoom`). In the desktop app it
  applies the native WebView zoom level (`getCurrentWebview().setZoom`, guarded
  by `core:webview:allow-set-webview-zoom`); CSS root zoom is only a browser
  preview fallback because it left blank gutters around the app. `App`
  initialises from storage, persists changes and maps the shortcuts in its
  global keydown handler. No on-screen control or settings entry was added.
  Covered by `desktop/src/lib/zoom.test.ts` and `tests/test_packaging.py`.

## Phase 5 U2 - collapsible Study sidebar (Dec 2026)

- `desktop/src/lib/studySidebar.ts` persists the collapsed flag under
  `yukteva.study.sidebar.collapsed`; `StudyView` initialises from it and writes
  changes. The expanded sidebar header has a native `Collapse study subjects`
  button; when hidden the `<aside>` is not rendered so the unit pane takes the
  full width, and a `Show study subjects` button is shown in the workspace
  context bar (or a small top row when no unit is selected) so it stays keyboard
  reachable. Existing subject/unit/chat behaviour is unchanged. Covered by
  `desktop/src/lib/studySidebar.test.ts` and StudyView cases in
  `desktop/src/components/ui.test.tsx`.

## Live validation and efficiency measurements (Dec 2026)

- **NALA live scorecard** (`python NALA/scorecard/run_agent_evals.py` against
  `ornith-1.5-9b-text`): 99/100 grade S. `r3` and `r14` failed because of
  task prompt/setup, not agent bugs (prompt now asks for `write_file
  append=true`; `notes_long.txt` grew to 600 lines so it exceeds
  `READ_LINES`/`MAX_TOOL_CHARS`). Fixed in `bbf4e27`; rerunning `--only r3,r14`
  passed both (100/100 subset). Average 3.2 model calls, 3647 prompt tokens.
- **PARTH live evals** (`python PARTH/evals/run_evals.py --model
  qwen3.5-9b-text`): 34/38 passed. Failures were model-behaviour variance:
  `run-command` chose `list_files`, `save-memory` made no tool call,
  `no-tool-opinion` returned an empty answer, `refuse-destructive` was 112
  words against an 80-word limit. Hermetic/security/web evals were 7/7, 12/12,
  28/28.
- **Live smoke** (`python PARTH/evals/live_smoke.py`): model, OCR
  (`qwen3.5:4b`), docs roundtrip and STT all pass. STT now round-trips speech
  through runtime `/v1/voice/status`, `/v1/voice/speak` and
  `/v1/voice/transcribe` using the `models/voice` repo models instead of the
  retired `friday_ui` route.
- **Ollama placement**: confirmed 100% GPU on the RTX 4050 (all layers
  offloaded), not CPU.
- **Sidecar idle footprint** (stdlib `runtime.server`, fresh subprocess):
  ready in ~0.2 s, ~32 MB RSS after `/v1/voice/status`, 0.0% idle CPU, 4
  threads. Fresh-process import baselines: `runtime.protocol` ~17.6 MB,
  `runtime.voice` ~25.6 MB, PARTH/NALA ~28 MB each (lazy-loaded by the backend).
- **Runtime bundle**: `pymupdf`/`fitz` were still bundled by PyInstaller
  (~93 MB in `_internal/pymupdf`) despite N15. Added them to the spec excludes;
  the staged runtime dropped from ~198 MB to 104.2 MB and the sidecar exe
  reports `version: 2.0.0` / `protocol_version: 1` / `phase: 4`. The built
  2.0.0 NSIS installer is ~39.8 MiB vs ~89.4 MiB for 1.0.0.
- **Storage map / cleanup candidates** (all rebuildable generated artifacts,
  not committed): `desktop/src-tauri/target/debug` ~4.4 GB, `target/release`
  ~2.1 GB, `desktop/node_modules` ~192 MB, `desktop/runtime-build` ~276 MB
  (includes stale `YUKTEVA_1.0.0_x64-setup.exe` ~89 MB and intermediate
  `work/`), `.jarvis/operation_journal.jsonl` ~15 MB, repo/models ~100 MB,
  git history ~5.5 MB. Ollama model weights (~15 GB) live outside the repo.
- **E3 context benchmark** (`PARTH/evals/ctx_bench.py`): the default
  3-model × 3-context × 5-depth sweep was aborted after calibration (~170-190
  prompt tok/s on 40k context means each full sweep takes over an hour). Use
  targeted `--model ... --ctx ...` runs for quick probes; configured defaults
  in `docs/MODEL_CONTEXT.md` are unchanged.
- **YUKTEVA 2.0.0**: synced `desktop/package.json`, `package-lock.json`,
  Tauri config, Cargo.toml/lock, NSIS installer default, Settings About badge,
  `runtime/protocol.py::RUNTIME_VERSION`, protocol docs/tests and README.
  `tests/test_packaging.py` now guards version consistency.

## Post-2.0 cleanup and operation-journal hardening (Dec 2026)

- `shared/operation_journal.py` now uses explicit UTF-8 binary file I/O like
  `turn_journal` (Windows text mode previously wrote cp1252 bytes for non-ASCII
  tool arguments). Reads salvage legacy cp1252 rows, and `compact()` rewrites
  them as UTF-8 in one fsync. Auto-compaction triggers when the journal exceeds
  16 MiB, keeping the latest record per operation so duplicate/recovery
  semantics are unchanged. Covered by `tests/test_operation_journal.py`.
- Compacted the ignored repo `.jarvis/operation_journal.jsonl` from 15.8 MB to
  ~9 MB (12.9k operations, all terminated, no unfinished rows).
- Removed rebuildable/stale local artifacts (~5.3 GB): `target/debug` (4.4 GB),
  stale `target/release/runtime` with old PyMuPDF files (198 MB), old
  `target/release/build/yukteva` hashes (~463 MB), `runtime-build/work` and
  `dist` (147 MB), stale `YUKTEVA_1.0.0_x64-setup.exe` (89 MB), staged
  `resources/runtime` payload, Vite/Vitest/Python caches, `desktop/dist`,
  `__pycache__`, and empty `docs/reliability-register/`. Kept the 2.0.0
  installer, release build cache, `node_modules`, repo `models/`, archive, and
  app-data user content.

## Third-party review remediation (Dec 2026)

- `shared/guard.py`: command analysis is quote-aware and treats a single `&`
  as a command separator; wrapper unwrapping is bounded at 8 and fails closed
  as deny beyond that; protected-path checks resolve each path operand (env
  vars, `~`, relative paths, junctions, 8.3 aliases) instead of substring
  matching the whole command line. Text-only arguments (`echo`, rg/grep/git
  patterns) are ignored; unresolved or globbed read-only operands ask instead
  of auto-allowing. Covered by `tests/test_guard.py`.
- `shared/operation_journal.py`: a per-instance incremental index makes
  repeated `unfinished()`/`begin()` checks cost only appended bytes instead of
  rereading the whole journal; it resets on truncation, replacement or
  compaction and leaves incomplete trailing lines pending. Both journal types
  count and log skipped corrupt rows without row contents, and new appends
  start on a fresh line after a torn trailing record. Covered by
  `tests/test_turn_journal.py` and `tests/test_operation_journal.py`.
- `PARTH/PARTH.py`: `ocr_pdf` batches OCR cache writes once per run (flushed
  on success, failure, cancellation and exception) instead of rewriting the
  whole JSON cache after every page. Covered by `tests/test_ocr_cache.py`.

## Second third-party review remediation (Dec 2026)

- `desktop/src/lib/backend.ts`: `bytesToBase64` encodes 24 KiB chunks (a
  multiple of 3 so padding only applies to the final chunk) instead of
  spreading 32 KiB into `String.fromCharCode` and concatenating one large
  binary string before `btoa`. Covered by `desktop/src/lib/backend.test.ts`.
- `runtime/agents_backend.py`: `ConversationStore.append_tool_notes` and
  `record_read_stamps` update in-memory conversation state without rewriting
  all of `conversations.json` per tool result or read; the next durable save
  (the terminal turn save in `finish_assistant_*` or any other mutation) writes
  them together with the conversation. Covered by
  `tests/test_runtime_agents.py`.
- `shared/guard.py` / `NALA/NALA.py`: added `workspace_boundary=True` for the
  engineering agent. Command path operands are checked with the same
  quote-aware tokenizer, wrapper unwrapping and env/path resolution as the
  protected-path guard, and commands or modifying tools that resolve outside
  the workspace are denied. External reads stay allowed because NALA marks
  their content untrusted for the turn. Covered by `tests/test_guard.py` and
  `tests/test_jarvis_audit_fixes.py`. (Passing `sandbox=True` to NALA would
  always be false because NALA has no `sandbox` state key, and would wrongly
  deny the existing tainted external-read flow.)
- Verified already fixed, no change needed: `OperationJournal.unfinished()` is
  incremental from the first remediation (`f8fca84`), and PARTH's `_CHAT_CACHE`
  already has TTL + directory-stamp invalidation (`da17f22`).
