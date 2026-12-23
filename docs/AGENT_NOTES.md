# Agent notes — codebase map & work log

Living notes for agents and humans. Read this before opening large files; update it
when you learn something durable or finish a slice of work. Keep it concise.

## Repo layout (quick map)

- `PARTH/PARTH.py` — conversational agent core, tools, vision/study/docs helpers.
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
    controllers for study and model/runtime settings.
  - `src-tauri/src/runtime_bridge.rs` — token-safe Rust bridge to sidecar HTTP/SSE.
  - `src-tauri/src/lib.rs` — Tauri command registration/permissions.
  - `src/App.tsx` — app state, sections (`chat`, `settings`), send/stream wiring,
    sidebar collapse, upload/delete/study/model hooks.
  - `src/components/` — `ChatView`, `Composer`, `MessageItem`, `SettingsView`,
    `StudyPanel`, `ContextMeter`, `MarkdownRenderer`, `NavRail`,
    `ConversationSidebar`.
- `shared/` — guard, reliability, turn/operation journals.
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
  (waits up to 3 s), deletes via backend, clears ephemeral events and bumps
  generation. Store backs up JSON to `<store dir>/deleted_conversations/` before
  removing and rolls back on save failure.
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
    `P.STUDY_DIR`, `P.UPLOADS_DIR`, memory/docs/log paths at
    `data_root/parth/.jarvis/...`.
  - `AgentsBackend` persists prefs in `<data_dir>/desktop_settings.json`:
    `{model, tools, think, think_ok, study}`. Model preference overrides env
    defaults; `set_model` validates installed and resets `think_ok`;
    `update_settings(think=True)` resets `think_ok`.
  - `_run_parth` acquires `_SESSION_LOCK`, enters `P.reliability.turn_scope`,
    applies prefs (`tools`, `think`, `model`, `study`) to `P.state`, syncs study
    progress/`think_ok` back in `finally`, swaps `P.client` for a cancel-aware
    wrapper, then `_parth_loop`.
  - `_parth_loop` honors `P.state["tools"]` (skips auto contexts/clear, appends
    legacy `[TOOLS OFF]` block, passes `tools=P.TOOLS if tools_on else None`).
    First image attachment sets `image`/`image_name` and `P.guard.mark` when
    `P.can_see_images()`; otherwise inserts the legacy `image_dropped` nudge.
    Screen capture (`P.auto_image_for`) is intentionally not called.
  - `_run_nala` appends an honest `[IMAGE] ... cannot read images.` text note
    when attachments exist; never sends image bytes.
  - Study actions lazily call PARTH helpers under `_SESSION_LOCK`, configure dirs,
    set `P.state["cwd"] = _workspace_root()`.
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
  - Study (~2820-3608): `STUDY_EXTS`, `STUDY_INTERVALS=[1,3,7,16,35,70]`;
    `study_list/start/open/next/review/checklist/grade_current/set_study_exam/off`
    via `P.STUDY_DIR/*.json`; active session dict `{slug, current, mode}`;
    `study_prompt` is injected by `context_message` from `P.state["study"]`.
  - Models/settings (~3679-3707, ~4563): `P.unload_model()`, `P.list_models()` ->
    `[{name,size,params,family}]`, `P.model_capabilities()`, `P.can_see_images()`;
    `context_message` (~4627) adds `[VISION]` when any message has `image`, and
    `study_prompt` when `P.state["study"]` set; `P.chat_stream` expands images.

## Frontend map (what matters when editing)

- `desktop/src/lib/backend.ts`:
  - Interfaces: `Attachment`, `AttachmentUploadResult`, `StudyState`,
    `StudyActionResult`, `ModelsState`, `RuntimeSettings`, `ModelUnloadResult`,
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
  sections rendered `chat`/`settings`; `handleAttachFile`; conversation deletion
  (close stream, clear cursors/turns, select next or new); sidebar collapse
  persisted in `localStorage` key `yukteva.sidebar.collapsed` and `Ctrl+B`;
  study and model/runtime controllers fetched lazily on panel/settings open.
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
- `StudyPanel.tsx`: right-side drawer in `ChatView` (toggle button in top bar
  with additive due-count badge `due_total`) with status, active actions
  (next/review/checklist/grade/exam/off), subjects with Open and per-subject
  `due` counts, and Start subject form; disabled/honest in mock. `useStudy.ts`
  fetches study state once when the runtime becomes ready (no polling) and
  refreshes after actions.
- `ConversationSidebar.tsx`: conversation list with search filter, inline
  rename (save/cancel/Escape, empty-title guard, honest error banner),
  export/import buttons (`conversationTransfer.ts` validates import JSON and
  downloads exports via a revoked object URL), inline two-step delete
  confirmation, collapse/expand buttons, collapsed narrow strip with new-chat.
- Tests: `desktop/src/**/*.test.ts(x)` (vitest; currently 11 files, 104 tests).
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
- Legacy study `active` is `{slug, current, mode}`; `P.study_status` expects that.
- Only one image per turn matches PARTH's `expand_images` (single `image` key).
  Keep the composer single-image (replace existing) unless PARTH is extended.
- Installed app rebuild after frontend/runtime changes:
  from `desktop/` run `npm run tauri:build`; close `yukteva.exe`; run
  `%LOCALAPPDATA%\YUKTEVA\...\YUKTEVA_1.0.0_x64-setup.exe /S` (or path produced by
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
  char counts, needs_web cases; full suite 1111 passed / 2 skipped; Ruff clean.
- Known remaining: streamed hallucinated narration can still reach the UI before a
  native tool call is detected; desktop only routes `/docs`, not all slash commands.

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
