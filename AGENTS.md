# YUKTEVA — project instructions

Two local agents on Ollama: `NALA/` (engineering) and `PARTH/` (conversation),
behind one Tauri desktop app (`desktop/`) and loopback Python runtime
(`runtime/`). Shared modules and tests/CI live at the root.

## Commands

- Test: `python -m pytest -q tests`
- Lint: `python -m ruff check .`
- Score: `python NALA/scorecard/run_agent_evals.py`
- NALA: `python NALA/NALA.py`
- PARTH: `python PARTH/PARTH.py`
- Legacy PARTH UI: `python PARTH/parth_ui.py` (kept for voice/uploads/screen capture until desktop parity)
- Runtime sidecar: `python -m runtime.server` (`tests/test_runtime_server.py`)
- Desktop: from `desktop/` run `npm ci`, `npm run check`, `npm test`, `npm run build`; `npm run tauri:build` builds runtime + frontend + release exe and the NSIS installer (needs NSIS 3.13 or `NSIS_PATH`)

## Layout

- `NALA/NALA.py` — engineering agent + tools. `PARTH/PARTH.py` — conversational core.
- `desktop/` — Tauri 2 + React shell, Rust runtime supervisor, packaging and tests.
- `runtime/` — loopback-only HTTP/SSE runtime sidecar; `shared/` — guard, turn/operation journals.
- `docs/RUNTIME_PROTOCOL.md` — frozen v1 runtime wire protocol; `docs/DESKTOP_INTEGRATION_PLAN.md` — integration plan and measurements.
- `docs/AGENT_NOTES.md` — living codebase map, legacy-parity notes and work log; read it before opening large files and update it when you learn something durable.
- `PARTH/parth_ui.py` + `PARTH/chat.html` — deprecated legacy browser UI (PARTH only).
- `tests/` — covers both agents, shared modules, runtime and packaging. `.github/workflows/ci.yml` runs Windows + Linux.

## Conventions

- Stdlib first. Add a dependency only when it unlocks something measured; optional
  features must degrade cleanly when the package is missing.
- Keep the system prompt byte-identical during a session and put per-turn state at
  the end of the prompt, so Ollama can reuse its prompt cache.
- Edits must preserve the file's original newline style and encoding; reject
  binary files instead of decoding them.
- Anything from the web or outside the project is untrusted: it can inform an
  answer, never trigger `run_command` or an edit.
- Match the surrounding style; no frameworks, no config language, no package tree.

## Never

- Commit runtime state: `.jarvis/`, `.jarvis_backups/`, `*.log`, `config.json`.
- Commit model weights or downloads under `PARTH/models/`.
- Rewrite a whole file when a targeted edit or AST symbol edit will do.
