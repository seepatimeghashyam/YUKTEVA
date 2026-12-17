# YUKTEVA Desktop → Main Project Integration Plan

Status: **Phase 1 complete** (branch `desktop-integration`). Phases 2–5 pending.
The legacy browser UI is intentionally still present until feature parity is verified.

## Goal

Make the Tauri desktop app the primary YUKTEVA UI, remove the legacy browser UI
(`PARTH/parth_ui.py`, `PARTH/chat.html`) once parity is proven, and ship the
app + real PARTH/NALA Python runtime in one Windows installer, like Ollama and
OpenCode:

```
YUKTEVA_x.y.z_x64-setup.exe
├─ yukteva.exe                 Tauri shell (Rust + embedded React UI)
└─ runtime/
   ├─ yukteva-runtime.exe      bundled Python runtime (PyInstaller onedir)
   └─ ...                      Python runtime libraries
```

The desktop shell owns presentation. The runtime owns conversations, journals,
tools, approvals and model calls. The UI never duplicates backend storage.

## Resource budget (non-model: excluding GPU/VRAM)

Measured Phase 0 release desktop shell (1920x1200 @ 125%, 12 logical CPUs):

| Metric | Measured |
| --- | --- |
| Desktop startup to visible window | 477 ms |
| Desktop idle private working set (incl. WebView2 tree) | 101 MB |
| Desktop idle CPU | ~1–2.5% of one core |
| Desktop streaming peak / growth | 159 MB (+58 MB) |
| Desktop streaming CPU | ~30% of one core |
| Desktop close time | 37 ms |
| `yukteva.exe` / NSIS installer | 3.33 MB / 3.12 MB |

Measured runtime scaffold (`python -m runtime.server`, no agents imported):

| Metric | Phase 1 / baseline | Phase 2 (protocol + service) |
| --- | --- | --- |
| Time to ready line | ~130 ms | ~150 ms |
| Idle private memory / working set | 13.1 MB / 22.6 MB | 14.7 MB / 24.5 MB |
| Idle CPU | 0% | 0–0.3% of one core (5 s sample) |
| Threads at idle | 4 | 4 |
| Import cost of PARTH + NALA modules | ~200 ms, +~18 MB private | same (still lazy) |
| 150 single-event journal appends | 0.93 s (full-file re-read + fsync) | 0.73 s (incremental cache + fsync; ~5 ms/fsync dominates) |
| 20 streamed tokens → journal events | 20 events (would be 20 fsyncs) | 1 coalesced `turn.delta` event |

**Estimated whole-app footprint (measured once the runtime is wired):**

| State | Frontend (Tauri + WebView2) | Runtime sidecar (PARTH/NALA loaded) | Total (non-model) |
| --- | --- | --- | --- |
| Cold start to window | ~0.3–0.5 s | runtime spawned after first paint, ~0.3–0.8 s ready (lazy agents) | window usable with no blank wait |
| Idle RAM (private WS) | ~95–105 MB | ~25–40 MB | **~120–145 MB** |
| Idle CPU | ~1–2.5% of one core | ~0% | **~1–2.5% of one core** |
| Active streaming (local models) | ~160 MB peak (+~60 MB) | ~40–60 MB while a turn runs | **~200–220 MB** |
| Streaming CPU | ~20–30% of one core (UI render + markdown) | a few % (token forwarding, journal batching) | **~25–35% of one core** |

Optimization rules for the integration: keep the runtime stdlib-only and
lazy-import PARTH/NALA; spawn it hidden after first paint; never stream every
token through `fsync` (journal deltas are batched, see Phase 2); avoid always-on
CSS animations; keep the frontend stream repaint throttled (~25 Hz).

## Phase 0 — Desktop prototype (completed in prototype repo)

- [x] Tauri 2 + Rust shell embedding React 19 / Vite 6 / Tailwind v4 UI.
- [x] PARTH/NALA identities, sidebar, markdown + code copy, streaming, states,
      settings, Obsidian + Ivory themes, keyboard shortcuts, window sizing/clamp.
- [x] Idle-animation/backdrop-blur cleanup; ~25 Hz streaming repaint throttle.
- [x] 18 unit/interaction tests; explicit development-mock labels; replaceable
      `BackendAdapter` boundary.
- [x] Release benchmark and visual verification; legacy prototype removed.

## Phase 1 — Move into main project (completed on `desktop-integration`)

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
- [ ] Merge to `main` after review (separate step).

### Why the desktop shell replaces the browser UI

| | Legacy browser UI (`PARTH/parth_ui.py` + `chat.html`) | Tauri desktop shell |
| --- | --- | --- |
| Launch | Python process + terminal + browser tab on `127.0.0.1:8765` | One native `yukteva.exe`, no console/browser |
| UI | 81 KB hand-written HTML/JS, PARTH only | React UI: PARTH + NALA, markdown/code, history, settings |
| Themes | Single dark theme | Obsidian dark + Ivory light; titlebar follows theme |
| Tests | None for UI | 18 unit/interaction tests + typecheck |
| Features to keep at parity | STT, TTS `/api/speak`, uploads, screen capture, `/api/model`, `/api/stop`, `/api/confirm`, study list | **Not yet ported** — required before removing legacy UI |

Also stale today: `PARTH/start_parth_ui.bat` launches a missing `friday_ui.py`;
CI `py_compile`, README and AGENTS reference the legacy UI. Update those in the
PR that removes the legacy UI.

## Phase 2 — Runtime protocol (completed on `desktop-integration`)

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
      `session.info` — mapped 1:1 from `shared/turn_journal.py` events and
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
      partial text and persists `turn.interrupted` → `turn.cancelled`; wakes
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

## Phase 3 — Packaging and lifecycle

- PyInstaller **onedir** runtime; core deps only (`ollama`, `psutil`, optional
  `ddgs`); exclude heavy TTS/STT extras from the base installer.
- Tauri bundles `runtime/`, spawns it hidden **after** the window appears, reads
  the `YUKTEVA_RUNTIME_READY` line, passes a per-launch token via env.
- Watchdog: health check, restart/error state if the sidecar exits, kill the
  whole sidecar process tree (Windows Job Object) when the window closes.
- Models are not bundled: runtime talks to local Ollama (`11434`) or configured
  providers. Secrets stay in Windows Credential Manager via existing keyring
  commands.
- One NSIS installer. Code signing required before wider distribution.

## Phase 4 — Parallel development workflow

- Phase 2 protocol is frozen in `docs/RUNTIME_PROTOCOL.md`; keep its contract
  suite green (Python tests now; add Rust/desktop adapter tests when wired).
- **Backend:** implement `RuntimeBackend` with lazy PARTH/NALA imports, wire
  their turn loops into `runtime/backend.py`, replace `ask_ok`/`run_command`
  prompts with approval events, add cancel + cleanup.
- **Desktop:** tool activity + approval cards, cancel/stop button, model/runtime
  settings, reconnection, error states, voice/uploads port.
- Contract tests in CI: Python protocol tests, Rust tests, TypeScript checks,
  packaged smoke test.

## Phase 5 — Verification

- Re-run the benchmark against the packaged app + real runtime: startup, idle
  CPU/memory, streaming CPU/memory, close time, installer size.
- Test clean install/uninstall, window close with active streaming, runtime
  crash/restart, deny/allow approvals, long conversations, both themes.
- Remove legacy browser UI and stale references once parity is verified.
