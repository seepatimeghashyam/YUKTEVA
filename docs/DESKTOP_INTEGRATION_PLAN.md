# YUKTEVA Desktop â†’ Main Project Integration Plan

Status: **Phases 1â€“5 complete** (branch `desktop-integration`, ready to merge).
The legacy browser UI stays as a PARTH-only fallback for voice, uploads and
screen capture, which have not been ported to the desktop shell yet.

## Goal

Make the Tauri desktop app the primary YUKTEVA UI, remove the legacy browser UI
(`PARTH/parth_ui.py`, `PARTH/chat.html`) once parity is proven, and ship the
app + real PARTH/NALA Python runtime in one Windows installer, like Ollama and
OpenCode:

```
YUKTEVA_x.y.z_x64-setup.exe
â”œâ”€ yukteva.exe                 Tauri shell (Rust + embedded React UI)
â””â”€ runtime/
   â”œâ”€ yukteva-runtime.exe      bundled Python runtime (PyInstaller onedir)
   â””â”€ ...                      Python runtime libraries
```

The desktop shell owns presentation. The runtime owns conversations, journals,
tools, approvals and model calls. The UI never duplicates backend storage.

## Resource budget (non-model: excluding GPU/VRAM)

Measured Phase 0 release desktop shell (1920x1200 @ 125%, 12 logical CPUs):

| Metric | Measured |
| --- | --- |
| Desktop startup to visible window | 477 ms |
| Desktop idle private working set (incl. WebView2 tree) | 101 MB |
| Desktop idle CPU | ~1â€“2.5% of one core |
| Desktop streaming peak / growth | 159 MB (+58 MB) |
| Desktop streaming CPU | ~30% of one core |
| Desktop close time | 37 ms |
| `yukteva.exe` / NSIS installer | 3.33 MB / 3.12 MB |

Measured runtime scaffold (`python -m runtime.server`, no agents imported):

| Metric | Phase 1 / baseline | Phase 2 (protocol + service) |
| --- | --- | --- |
| Time to ready line | ~130 ms | ~150 ms |
| Idle private memory / working set | 13.1 MB / 22.6 MB | 14.7 MB / 24.5 MB |
| Idle CPU | 0% | 0â€“0.3% of one core (5 s sample) |
| Threads at idle | 4 | 4 |
| Import cost of PARTH + NALA modules | ~200 ms, +~18 MB private | same (still lazy) |
| 150 single-event journal appends | 0.93 s (full-file re-read + fsync) | 0.73 s (incremental cache + fsync; ~5 ms/fsync dominates) |
| 20 streamed tokens â†’ journal events | 20 events (would be 20 fsyncs) | 1 coalesced `turn.delta` event |

**Measured packaged app â€” Phase 3 (installed NSIS build, 1920x1200 @ 125%, 12 logical CPUs, 8 cores):**

| Metric | Measured |
| --- | --- |
| Installer (`YUKTEVA_1.0.0_x64-setup.exe`) | 23,596,922 bytes = 22.5 MiB |
| Installed footprint (`%LOCALAPPDATA%\YUKTEVA`) | 58.1 MB (uninstall `EstimatedSize` 59,505 KB) |
| Shell exe / runtime folder | 3.6 MB / 54.6 MiB (`yukteva-runtime.exe` 8.6 MiB + `_internal` 46.0 MiB) |
| Launch (direct, warm cache) to visible window | 28â€“385 ms (sidecar spawn 280â€“613 ms, listening 540â€“930 ms after launch) |
| Crash restart to new sidecar | spawn 402â€“550 ms, listening 635â€“865 ms after kill (backoff 300/600/1200 ms) |
| Idle CPU, settled (> 12 s) | ~0.8â€“1.5% of one core total (WebView2 0.76â€“1.53%, shell 0â€“0.25%, runtime 0%) = < 0.1% of all 12 threads |
| Idle RAM (shell + 6 WebView2 processes + runtime + hidden conhost) | 435â€“468 MB working set / 252â€“307 MB private; WebView2 366â€“395 MB WS / 222â€“277 MB private; shell 24.7 MB WS / 5.4 MB private; runtime 37.7 MB WS / 23.6 MB private; conhost 7.1 MB / 1.2 MB |
| Threads at idle | 210 total (WebView2 174, shell 27, runtime 7, conhost 2) |
| Close time / runtime tree cleanup | 38â€“60 ms graceful; 32 ms when the shell is force-killed (Job Object) |
| Runtime auth | unauthenticated `GET /health` â†’ 401; old port closed after restart |
| Watchdog | 4 consecutive kills â†’ 3 auto-restarts then honest `error`; manual **Restart** in Settings recovers to `ready` |

The 101 MB Phase 0 figure was a pre-packaging shell baseline; the table above is
the authoritative measurement for the installed app and counts the whole
WebView2 process tree, the Rust shell, the hidden console host and the bundled
runtime. The runtime agents are still lazy/not wired, so streaming memory/CPU
with real PARTH/NALA turns will be measured again in Phase 5.

**Working estimate after Phase 3 (runtime agents still lazy):**

| State | Frontend (Tauri + WebView2) | Runtime sidecar | Total (non-model) |
| --- | --- | --- | --- |
| Cold start to window | 0.03â€“0.4 s | spawned after first paint; listening 0.5â€“0.9 s after launch | window usable with no blank wait |
| Idle RAM | ~370â€“400 MB WS / ~225â€“280 MB private | ~38 MB WS / ~24 MB private (+ ~7 MB conhost) | **~435â€“470 MB WS / ~250â€“310 MB private** |
| Idle CPU | ~0.8â€“1.5% of one core | ~0% | **~0.8â€“1.5% of one core** |
| Active streaming (local models) | remeasure in Phase 5 | ~40â€“60 MB while a turn runs (estimate) | **remeasure in Phase 5** |
| Streaming CPU | remeasure in Phase 5 | a few % (token forwarding, journal batching) | **remeasure in Phase 5** |

The earlier ~120â€“145 MB idle estimate was too optimistic once the full
packaged WebView2 tree was counted. If memory becomes a constraint, the largest
levers are WebView2 process/feature flags and reducing renderer/DOM work, not
the Python sidecar (~38 MB WS, ~24 MB private, 0% idle CPU).

Optimization rules for the integration: keep the runtime stdlib-only and
lazy-import PARTH/NALA; spawn it hidden after first paint; never stream every
token through `fsync` (journal deltas are batched, see Phase 2); avoid always-on
CSS animations; keep the frontend stream repaint throttled (~25 Hz). The
bundled runtime is currently 54.6 MiB; optional web-search extras (`primp`
14.7 MB, `lxml` 6.7 MB, `pydantic_core` 5.5 MB) are the largest removable
pieces if installer size needs trimming later.

## Phase 0 â€” Desktop prototype (completed in prototype repo)

- [x] Tauri 2 + Rust shell embedding React 19 / Vite 6 / Tailwind v4 UI.
- [x] PARTH/NALA identities, sidebar, markdown + code copy, streaming, states,
      settings, Obsidian + Ivory themes, keyboard shortcuts, window sizing/clamp.
- [x] Idle-animation/backdrop-blur cleanup; ~25 Hz streaming repaint throttle.
- [x] 18 unit/interaction tests; explicit development-mock labels; replaceable
      `BackendAdapter` boundary.
- [x] Release benchmark and visual verification; legacy prototype removed.

## Phase 1 â€” Move into main project (completed on `desktop-integration`)

- [x] Branch `desktop-integration` created from `main` (no history rewritten).
- [x] `desktop/` added to the repo (source only; build artifacts ignored).
- [x] `runtime/server.py` + `runtime/__init__.py`: loopback-only, token-authenticated
      stdlib HTTP sidecar scaffold (`GET /health`, honest capability report,
      `YUKTEVA_RUNTIME_READY` handshake line, no agent imports at startup).
- [x] `.gitignore`, CI (Python compile + new `desktop` job), README and AGENTS
      updated for the new layout.
- [x] `tests/test_runtime_server.py` (5 tests): auth, honest health payload,
      404 handling, loopback/token enforcement, CLI ready-line roundtrip.
- [x] Legacy browser UI left intact until parity (voice, uploads, screen capture,
      approvals are not yet in the desktop shell).
- [x] Merged to `main` (fast-forward from `desktop-integration`).

### Why the desktop shell replaces the browser UI

| | Legacy browser UI (`PARTH/parth_ui.py` + `chat.html`) | Tauri desktop shell |
| --- | --- | --- |
| Launch | Python process + terminal + browser tab on `127.0.0.1:8765` | One native `yukteva.exe`, no console/browser |
| UI | 81 KB hand-written HTML/JS, PARTH only | React UI: PARTH + NALA, markdown/code, history, settings |
| Themes | Single dark theme | Obsidian dark + Ivory light; titlebar follows theme |
| Tests | None for UI | 18 unit/interaction tests + typecheck |
| Features to keep at parity | STT, TTS `/api/speak`, uploads, screen capture, `/api/model`, `/api/stop`, `/api/confirm`, study list | **Not yet ported** â€” required before removing legacy UI |

`PARTH/start_parth_ui.bat` was fixed to launch `PARTH/parth_ui.py` again, and
README/AGENTS document the legacy UI as a PARTH-only fallback. Removing it is
deferred until voice, uploads and screen capture exist in the desktop app.

## Phase 2 â€” Runtime protocol (completed on `desktop-integration`)

Frozen contract: [`docs/RUNTIME_PROTOCOL.md`](RUNTIME_PROTOCOL.md). Code:
`runtime/protocol.py` (validation, wire mapping, SSE framing),
`runtime/backend.py` (driver boundary + default unwired backend),
`runtime/service.py` (journals, turns, approvals, cancel, replay, delta
flusher), `runtime/server.py` (auth, routing, CORS, SSE transport).

- [x] Versioned endpoints under `/v1`: `GET /health`, `GET/POST
      /v1/conversations`, `GET /v1/conversations/{id}`, `GET/POST
      /v1/conversations/{id}/messages`, `GET /v1/conversations/{id}/events`
      (SSE replay + live tail), `POST /v1/approvals/{id}`, `POST
      /v1/turns/{id}/cancel`.
- [x] `POST .../messages` returns `202 {accepted, turn_id, stream_url, ...}` and
      runs the turn on a worker; events are read from the durable journal over
      a single SSE stream per conversation. Reconnect uses `Last-Event-ID`
      (or `?after_event_id=`), never re-delivers `seq <= cursor`, and reports
      `session.info {status: "history_expired"}` for unknown cursors.
- [x] Wire events: `turn.start`, `message.delta`, `message.status`,
      `message.done`, `message.error`, `turn.cancelled`, `turn.uncertain`,
      `tool.call`, `tool.result`, `approval.request`, `approval.resolved`,
      `session.info` â€” mapped 1:1 from `shared/turn_journal.py` events and
      documented against desktop `BackendAdapter` events.
- [x] Structured error envelope (`{error: {code, message, details?}}`), request
      limits, exact-origin CORS allowlist for Tauri/dev origins, loopback-only
      bind, per-launch bearer token.
- [x] **Journal optimized:** `shared/turn_journal.py` now uses an incremental
      per-instance tail cache under the cross-process lock (O(1) amortized
      appends/queries, two agent instances in one process share a path RLock)
      instead of re-reading the whole JSONL file on every event.
- [x] **Deltas batched:** streamed tokens are coalesced into one `turn.delta`
      journal event per 80 ms window (background flusher, idle when no turn is
      streaming); status/tool/approval/terminal events flush pending deltas
      first. Fast turns collapse to a single delta event.
- [x] Approvals: persisted `turn.confirm` before resolvable; only explicit
      `allow` returns `True`; deny/timeout/cancelled all return `False` and
      persist `approval.resolved` (`deny` / `expired` / `cancelled`). Never
      auto-approve, never auto-retry, never fake success.
- [x] Cancellation: cooperative `cancel_event` + `is_cancelled()`; flushes
      partial text and persists `turn.interrupted` â†’ `turn.cancelled`; wakes
      pending approvals as `cancelled`.
- [x] Tests: `tests/test_runtime_protocol.py` (contract/HTTP/SSE/approval/
      cancel/batching/error paths), extended `tests/test_runtime_server.py`
      (transport, auth, CORS, honest 503/health, CLI handshake) and
      `test_turn_journal.py` (two instances sharing one file incrementally).
- [x] Desktop shell still uses its development adapter until Phase 4; no
      desktop journal copy exists. Default backend remains honestly unwired
      (`turns_available: false`, 503 on data routes) until PARTH/NALA are
      wired in Phase 4.

Remaining known limits for Phase 4: backend driver cancellation is cooperative
(a driver that ignores `is_cancelled()` delays its terminal event), and the
runtime does not delete conversations yet (no delete endpoint in v1).
Build/size measurements for this phase are in the Phase 2 report.

## Phase 3 â€” Packaging and lifecycle (completed on `desktop-integration`)

- [x] PyInstaller **onedir** sidecar (`desktop/packaging/runtime_entry.py`,
      `desktop/packaging/yukteva-runtime.spec`, `desktop/scripts/build_runtime.py`)
      with core deps only (`ollama`, `psutil`, optional `ddgs`); heavy
      TTS/STT/voice/image stacks and `fastapi`/`uvicorn`/`starlette`/`numpy`/
      `PIL`/`grpc`/`opentelemetry` excluded, keeping the base installer lean.
      PyInstaller pinned in `requirements-dev.txt`. Built output + staged
      runtime: **54.6 MiB**.
- [x] Tauri embeds the production frontend and bundles `runtime/` via
      `bundle.resources`; `beforeBuildCommand` runs `npm run build:runtime &&
      npm run build`. `shared/turn_journal.py` frozen fallback writes to
      `%LOCALAPPDATA%\YUKTEVA\.jarvis` (or `XDG_DATA_HOME`) instead of the
      install directory.
- [x] `RuntimeManager` (`desktop/src-tauri/src/runtime_process.rs`): resolves
      the bundled exe (debug-only Python fallback; release never falls back),
      spawns it hidden (`CREATE_NO_WINDOW`) **after** `window.show()`, passes a
      per-launch bearer token via `YUKTEVA_RUNTIME_TOKEN` and journal path via
      `YUKTEVA_RUNTIME_JOURNAL` (`%LOCALAPPDATA%\com.yukteva.desktop\journal\
      turn_events.jsonl`), waits for `YUKTEVA_RUNTIME_READY`, and verifies
      authenticated `GET /health` before reporting `ready`.
- [x] Watchdog: 250 ms monitor, 5 s authenticated health poll, 3 consecutive
      failures rotate the sidecar, max 3 auto-restarts with 300/600/1200 ms
      backoff, then an honest `error` (reason + stderr tail) with no further
      respawns; manual `runtime_restart` resets the budget. Commands
      `runtime_status` / `runtime_restart` and event `runtime-status`.
- [x] Windows Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` contains the
      whole sidecar tree (fallback `taskkill /T /F`); shutdown on
      `RunEvent::Exit` and `Drop`. Verified 38â€“60 ms graceful close and 32 ms
      containment after a forced shell kill; no orphaned processes.
- [x] Frontend: browser-safe `desktop/src/lib/runtime.ts` hook and Settings â†’
      **Runtime sidecar** card showing starting/ready/restarting/error/stopped,
      endpoint, version, protocol, turn-wiring status, error details, and a
      working Restart button. Browser preview shows â€œPreview onlyâ€; chat still
      uses the clearly labelled development mock until Phase 4 (no duplicated
      desktop journal).
- [x] One per-user NSIS installer (`desktop/packaging/installer.nsi`,
      `desktop/scripts/build_installer.py`; `npm run tauri:build` =
      `tauri build --no-bundle && python scripts/build_installer.py`): no admin
      elevation, installs to `%LOCALAPPDATA%\YUKTEVA`, Start Menu shortcuts,
      running-app check, uninstaller that keeps local data unless the user opts
      to delete it interactively. Uses only stock NSIS/MUI2 instructions (no
      third-party NSIS plugins) because Tauri's `nsis_tauri_utils` helper
      download was blocked by Windows Defender on the development machine.
      Output: `desktop/runtime-build/installer/YUKTEVA_<version>_x64-setup.exe`
      (**22.5 MiB** for 1.0.0).
- [x] Tests: `tests/test_packaging.py` (spec/tauri/installer/package contract,
      handshake contract, frozen journal fallback), 5 Rust unit tests in
      `runtime_process.rs`, `desktop/src/lib/runtime.test.ts` and Settings
      runtime tests; CI compiles packaging scripts and the desktop CI job runs
      `cargo test --lib`.
- [x] Installed-app verification: silent install â†’ launch â†’ bundled runtime
      ready in Settings â†’ auth 401 without token â†’ kill/auto-restart â†’ 3-restart
      budget error â†’ manual restart recovery â†’ graceful close / force-kill
      containment â†’ silent uninstall keeps local data â†’ silent reinstall.
      Measurements in the table above.
- [x] Merged to `main` (fast-forward from `desktop-integration`).
- Models are not bundled: runtime talks to local Ollama (`11434`) or configured
  providers. Secrets stay in Windows Credential Manager via existing keyring
  commands. Code signing is still required before wider distribution.

## Phase 4 â€” Real agents and desktop bridge (completed on `desktop-integration`)

- [x] `runtime/agents_backend.py`: `AgentsBackend(RuntimeBackend)` lazily
      imports PARTH/NALA (serialized under one process lock), runs turns inside
      each agent's `turn_scope`, forwards streamed deltas, persists display
      messages in `conversations.json` beside the turn journal, and never
      duplicates journal records. `create_server` warms both agents before the
      ready line; import failures are reported honestly by `agent_status`.
- [x] Human-in-the-loop tools (commands, file writes/edits) emit
      `approval.request` / `approval.resolved`; only explicit `allow` runs the
      action, `deny` returns a tool error ("The action was not run.") and never
      auto-retries. Cancellation flushes partial text and marks the turn
      interrupted. A runtime killed mid-stream is reconciled on restart with an
      honest interrupted-reply error; a fresh turn works immediately after.
- [x] Frozen packaging loads PARTH and NALA from their staged source folders
      (`desktop/packaging/runtime_hook_agents.py`) so each agent resolves its
      own persona/memory/config/reliability paths. Operation journal records are
      redirected beside the turn journal in app-data (`configure_journal_file`
      from `runtime/server.py:main`), never into the install directory.
- [x] Desktop: tool activity cards, allow/deny approval cards, Stop/Cancel,
      reconnect/replay via `after_event_id`, error states, runtime status and
      manual restart in Settings. Streamed deltas repaint at ~25 Hz; syntax
      highlighting is deferred until a reply settles.
- [x] Tests: `tests/test_runtime_agents.py`, `tests/test_runtime_context.py`,
      extended protocol/HTTP/SSE/journal/operation-journal tests, desktop
      `chatEvents`/`backend`/UI tests, Rust supervisor tests. Full Python suite:
      1103 passed, 2 skipped; Ruff clean; `npm run check` and 43 desktop tests
      clean.

## Phase 5 â€” Verification and optimization (completed on `desktop-integration`)

Measured on the installed NSIS build with the real bundled runtime and local
Ollama (RTX 4050 Laptop, 1920x1200 @ 125%, 12 logical CPUs):

| Benchmark | Measured |
| --- | --- |
| Installer (`YUKTEVA_1.0.0_x64-setup.exe`) | 27,757,811 bytes = **26.5 MiB** |
| Installed footprint (`%LOCALAPPDATA%\YUKTEVA`) | **65.3 MB** (runtime **61.7 MB**) |
| Launch to visible window / bundled runtime spawned | **366 ms** / **819 ms** |
| Runtime ready handshake (cold, agents warmed) | **~1.9 s** |
| Idle 15 s (full app + WebView2 + runtime) | 8 processes, **449.3 MB** WS / **290.2 MB** private, **0.62%** of one core (0.05% of all cores) |
| Runtime idle | **48.0 MB** WS / **35.0 MB** private, 8 threads |
| Runtime streaming turn (2054 chars, 161 coalesced delta events, 28.6 s) | first delta **10.2 s** (model latency), peak RSS **62.7 MB**, CPU **3.19 s** = **11.2%** of one core |
| Close during active streaming (`WM_CLOSE` on the app window) | app exited **134 ms**, runtime **70 ms**, **no orphaned runtime** |
| Browser dev preview | clearly labelled mock; packaged app has no mock/preview labels |

- [x] Startup, idle, streaming, close, size and journal benchmarks re-run
      against the packaged runtime (`bench_phase5.ps1`, `bench_runtime.py`).
- [x] Live packaged-runtime checks (`live_phase5.py`): deny-approval persisted
      (`approval.resolved=deny`, `tool.result` error, marker file not created),
      operation journal in app-data with no stray install-dir file, 3-message
      multi-turn history persisted, kill-mid-stream + restart recovery marked
      the interrupted reply honestly, and a fresh turn after restart succeeded.
- [x] Window close during active streaming kills the whole runtime tree; runtime
      crash/restart and root-cause fixes for frozen agent loading verified.
- [x] Both themes captured from the installed app (Obsidian dark, Ivory light)
      and checked for contrast, alignment and readable streaming state; long
      scrollback and code blocks render correctly.
- [x] Clean install/uninstall smoke: ready in Settings, auth 401 without token,
      graceful close with no orphan process, uninstall keeps local data unless
      opted out, reinstall works.
- [x] Micro-optimizations: PyInstaller `optimize=1`; streaming markdown skips
      syntax highlighting until settled; Vite split the 688.7 kB single JS chunk
      into app 98.5 kB + react 223.2 kB + markdown 342.2 kB + vendor 36.8 kB
      (no chunk-size warning, smaller startup chunk). Runtime size floor is set
      by the optional `ddgs` search stack (`primp` 14.7 MB, `lxml` 6.7 MB),
      Ollama's `pydantic_core` 5.5 MB and `python-docx`; all remain required
      for packaged web search / document features.
- [x] Legacy browser UI decision: core chat/tool/approval parity is complete,
      but voice, uploads and screen capture are not yet ported, so
      `PARTH/parth_ui.py` + `PARTH/chat.html` remain as a documented legacy
      fallback (with tests still green) instead of being deleted.
- [x] Removed stale handoff/audit/research/validation docs; README and AGENTS
      now describe the desktop-first layout, runtime, build and tests.
- [x] Merged to `main` (fast-forward from `desktop-integration`).
