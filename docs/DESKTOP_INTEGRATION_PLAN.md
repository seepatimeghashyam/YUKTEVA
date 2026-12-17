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

Measured Phase 1 runtime scaffold (`python -m runtime.server`, no agents imported):

| Metric | Measured |
| --- | --- |
| Time to ready line | ~130 ms |
| Idle private memory / working set | 13.1 MB / 22.6 MB |
| Idle CPU | 0% |
| Import cost of PARTH + NALA modules | ~200 ms, +~18 MB private |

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

## Phase 2 — Runtime protocol (next)

Freeze before parallel work. Bind `127.0.0.1` on an OS-assigned port, per-launch
bearer token, single SSE stream per conversation, replay via `Last-Event-ID`.
Use the existing `shared/turn_journal.py` envelope (`turn.start`, `turn.delta`,
`turn.status`, `turn.confirm`, `turn.done`, `turn.error`, `turn.interrupted`,
`turn.uncertain`, `session.info`) and map it onto the desktop's
`BackendAdapter` events.

- `GET /health` → `{ status, version, agents, mock: false }`
- `GET /conversations` / `GET /conversations/{id}/messages` → read-only views
  derived from the backend journals (no desktop-side journal copy).
- `POST /conversations/{id}/messages`
  `{ agent, text, user_message_id, assistant_message_id }` → accepted; streams:
  - `message.delta { messageId, text }`
  - `message.done { messageId, reply }`
  - `message.error { messageId, error }`
  - `tool.call { callId, name, args, status }`
  - `tool.result { callId, status, summary }`
  - `approval.request { approvalId, callId, command, risk, expiresAt }`
  - `approval.resolved { approvalId, decision }`
  - `turn.cancelled { messageId }`
- `POST /approvals/{id}` → `{ decision: "allow" | "deny" }`
- `POST /turns/{id}/cancel`

**Performance caveat:** `shared/turn_journal.py` currently re-reads the whole
JSONL log on each append (`_read_all()` inside `_next_seq` /
`_conversation_id_for_turn`) and fsyncs every event. Do **not** call
`append_event` per token — batch deltas (for example persist `turn.done` plus a
final reply, or coalesce deltas every 250 ms) or optimize the journal first,
otherwise streaming turns become O(n²) on disk I/O.

Approvals never auto-approve; denied actions report denial; failures surface as
errors, never fake success. Keep frontend-generated message IDs so optimistic
UI matches streamed events without races.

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

- Freeze the Phase 2 protocol and keep a contract test suite (Rust mock and/or
  small Python mock server implementing it).
- **Backend:** wire PARTH/NALA turn loops into `runtime/server.py`, replace
  `ask_ok`/`run_command` prompts with approval events, add cancel + cleanup.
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
