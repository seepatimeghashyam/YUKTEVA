# YUKTEVA 2.0

YUKTEVA is a local multi-agent AI desktop app. It runs on a modest laptop GPU
through [Ollama](https://ollama.com): no cloud account, no API keys, no agent
framework. Two specialised agents share one machine and one installer:

- **PARTH** — conversational intelligence: natural dialogue, reasoning,
  teaching, research, memory, study mode and live web lookups.
- **NALA** — engineering: reads a repository, edits it with AST-aware surgery,
  runs tests and commands, remembers lessons, and can also run headless.

The name YUKTEVA comes from the Sanskrit *Yukti* — reasoning, ingenuity and
intelligent methods. PARTH is inspired by Parthasarathi, the guide and
charioteer of Arjuna. NALA is inspired by Nala, associated with engineering and
building Rama Setu.

## Desktop app

The primary interface is the Tauri 2 + React desktop app in `desktop/`. It
embeds the production frontend and starts a bundled Python runtime sidecar on
loopback; the runtime owns conversations, durable journals, tools, approvals and
model calls. The UI never duplicates backend storage.

Highlights:

- PARTH and NALA workspaces with streaming Markdown, syntax-highlighted code
  and one-click copy.
- Conversation history and search, persisted durably in
  `%LOCALAPPDATA%\com.yukteva.desktop\journal\`.
- Tool activity cards and explicit allow/deny approval prompts for protected
  actions, with strict command allowlisting and persisted untrusted-source taint.
- Stop/cancel, reconnect, runtime health and manual restart in Settings.
- **Obsidian** dark theme and **Ivory** light theme; the native titlebar follows
  the theme.
- Collapsible Study subject sidebar, keyboard zoom (`Ctrl`+`+`/`-`/`0`) and
  the other desktop shortcuts (`Ctrl+N`, `Ctrl+1`/`Ctrl+2`, `Ctrl+,`,
  `Enter`, `Shift+Enter`).
- Concise answer policy, structured tool-argument validation, verification
  notes before completion and per-turn timing/token telemetry.
- DOCX/PPTX table and header/footer extraction, partial OCR recovery and honest
  messages for image-only PDFs that need an optional renderer.
- The browser preview (`npm run dev`) uses a clearly labelled development mock;
  it never pretends to be a real runtime.

### Build and install

Prerequisites: Node 22, Python 3.12, Rust (MSVC toolchain on Windows), and
NSIS 3.13 (`makensis` on `PATH`, `NSIS_PATH`, or Tauri's cached NSIS). Models
are not bundled; the runtime talks to local Ollama at `localhost:11434`.

From `desktop/`:

```powershell
npm ci
npm run check
npm test
npm run build          # frontend only
npm run build:runtime  # PyInstaller onedir sidecar
npm run tauri:build    # release shell + runtime + NSIS installer
```

The installer is written to
`desktop/runtime-build/installer/YUKTEVA_<version>_x64-setup.exe`. It installs
per-user to `%LOCALAPPDATA%\YUKTEVA` (no admin rights), adds Start Menu
shortcuts, offers to remove local data on uninstall, and starts the runtime
hidden after the window appears. The Rust supervisor verifies the authenticated
health endpoint, restarts the sidecar with a bounded budget, and kills its
process tree on exit.

Runtime layout:

```
YUKTEVA.exe
runtime/
  yukteva-runtime.exe   # bundled Python runtime (PyInstaller onedir)
  _internal/            # Python runtime libraries
```

Frozen PARTH/NALA operation records and turn events are also redirected out of
the install directory into the per-user journal folder. The frozen v1 wire
contract is documented in [`docs/RUNTIME_PROTOCOL.md`](docs/RUNTIME_PROTOCOL.md);
the integration history and measurements are in
[`docs/DESKTOP_INTEGRATION_PLAN.md`](docs/DESKTOP_INTEGRATION_PLAN.md).

### Run the runtime without the shell

```powershell
python -m runtime.server --journal-file .jarvis/turn_events.jsonl
```

The sidecar prints one `YUKTEVA_RUNTIME_READY {...}` line with host, port and
(if auto-generated) token. All API requests require that bearer token.

### Desktop UI

The Tauri desktop app is the YUKTEVA UI; the legacy PARTH browser UI
(`PARTH/parth_ui.py` + `PARTH/chat.html`) was retired after voice, uploads,
study, settings and conversation management reached desktop parity.

## Agents

### PARTH — conversation and guidance

```powershell
python PARTH/PARTH.py           # terminal
```

PARTH handles natural dialogue, reasoning, teaching, research, context and
knowledge management. Highlights:

- **Memory:** durable facts in `.jarvis/memory.json` with keyword, recency,
  pin and importance retrieval injected as `[RECALL]`; human-readable mirror in
  `memory.md`.
- **Live web:** automatic searches for time-sensitive questions inject
  `[WEB NOW]` with source URLs. `PARTH_AUTO_WEB=0` disables automatic search
  (`web_search` still works); `PARTH_WEB_BUDGET` and `PARTH_WEB_TTL` tune
  budget and cache.
- **Study mode:** concept-at-a-time teaching over PDF/DOCX/PPTX/TXT/MD/CSV/JSON
  files with a 1/3/7/16/35/70-day review ladder, tutor fallback, exam-date
  compression and revision checklist. `/study ...` in the terminal.
- **Images and screen:** `qwen3.5:4b` vision can read attached images and
  screenshots; `/image <path>`, `/screen`, or mention a path. Untrusted content
  is tainted so commands/writes still require approval.
- **Personality:** [`PARTH/persona.md`](PARTH/persona.md) and `/vibe`
  presets (`peer`, `warm`, `copilot`, `dry`, `mentor`).
- **Terminal commands:** `/persona`, `/vibe`, `/think`, `/model`,
  `/ctx`, `/memory`, `/chats`, `/image`, `/screen`, `/study`, `/unload`.
- **Voice:** optional local speech-to-text with faster-whisper and
  offline/OS text-to-speech through `PARTH/stt.py` and `PARTH/tts_speak.py`.

### NALA — engineering and execution

```powershell
python NALA/NALA.py
python NALA/NALA.py -p "fix the failing test in tests/test_pricing.py"
python NALA/NALA.py -p "where is the discount applied?" --read-only --json
```

NALA handles software development and technical tasks: code reading, AST-aware
editing/refactoring, tests, project maps, symbol search, builds and shell
commands. It reads `NALA.md`, `AGENTS.md` or `CLAUDE.md` project rules.

Useful terminal commands: `/init`, `/instructions`, `/map`, `/plan`,
`/lessons`, `/index [all]`, `/test`, `/types`, `/bestofn 3`, `/undo`, `/diff`,
`/autocommit on|off`, `/debug on|off`, `/ctx`, `/gpu`, `/speak`, `!<cmd>`.

Headless flags: `--root`, `--model`, `--ctx`, `--read-only`, `--max-steps`,
`--json`. Exit code is 0 on success and 1 on a model/transport error; unattended
runs never wait on `input()`.

Key tools: `project_map`, `read_file`, `read_symbol`, `symbol`, `search_code`,
`edit_many` (atomic multi-file edits), `replace_all`, `edit_file`,
`replace_symbol`, `edit_symbol`, `ask_file`, `run_command`, `run_tests`,
`typecheck`, `web_search`, `read_webpage`, `note`.

**Scorecard** (`NALA/scorecard/`): copies a small ShopKit project to a temp
folder, plants each task's bug, runs six core tasks plus 24 reviewed-bug
regression tasks, and grades correctness, safety and efficiency:

```powershell
python NALA/scorecard/run_agent_evals.py
python NALA/scorecard/run_agent_evals.py --only t2
```

## Requirements and models

- Python **3.12** (code targets 3.10+ syntax)
- [Ollama](https://ollama.com/download) running locally
- Windows is the tested desktop path; Linux/macOS work for the terminal agents
  and runtime tests.

```powershell
ollama pull ornith-1.5-9b-text   # NALA
ollama pull qwen3.5-9b-text      # PARTH (primary)
ollama pull qwen3.5:4b           # PARTH vision/fallback
pip install -r requirements.txt
```

`pyttsx3`, `sherpa-onnx`, `faster-whisper` and `ddgs` are optional; without
them the agents still work with reduced voice/search features.

Measured on an RTX 4050 Laptop (6 GB VRAM): `ornith-1.5-9b-text` at 16k–24k
context runs fully on GPU at ~31 tok/s; `qwen3.5-9b-text` at 20k context runs
at ~28.6 tok/s. Only one model fits in VRAM at a time, so run NALA *or* PARTH.
Per-model safe context defaults live in `shared/model_config.py`; see
[`docs/MODEL_CONTEXT.md`](docs/MODEL_CONTEXT.md) for the table and the
repeatable local benchmark (`python PARTH/evals/ctx_bench.py`), which
unloads between models and never changes the active model.

## Repository layout

```
desktop/                Tauri 2 + React shell, Rust supervisor, packaging
runtime/                Loopback-only HTTP/SSE sidecar (Python)
shared/                 Guard, operation journal, turn journal
PARTH/                  Conversational agent, personas, docs index, voice helpers
NALA/                   Engineering agent, process runner, scorecard
tests/                  Python test suite (runtime, agents, security, packaging)
docs/RUNTIME_PROTOCOL.md     Frozen v1 runtime wire protocol
docs/DESKTOP_INTEGRATION_PLAN.md  Integration phases and measurements
.github/workflows/ci.yml     Windows + Linux tests, desktop build/tests
```

## Tests and lint

```powershell
python -m pytest -q tests
python -m ruff check .
```

From `desktop/`: `npm run check`, `npm test`, `npm run build`, and
`cargo test --lib --manifest-path src-tauri/Cargo.toml`.

## Safety and privacy

- Everything runs locally through Ollama. No telemetry, no accounts.
- The runtime sidecar binds to loopback only and requires a per-launch bearer
  token; the desktop app talks to it through the Rust bridge.
- Untrusted web/file content is wrapped as data and taints the turn; protected
  commands and edits require explicit approval.
- Edits are transactional, preserve original newlines/encoding, reject binary
  files, and are snapshotted for `/undo`. Auto-commit is off by default.
- Outbound page reads pin DNS and re-validate redirects (SSRF guard).
- Speech-to-text runs locally with faster-whisper when installed; speech
  synthesis is local.
- Tools run with your full user permissions — this is a personal agent, not a
  sandbox.

Runtime state (`memory.md`, `jarvis_log.txt`, `.jarvis/`, `.jarvis_backups/`,
`config.json`, model downloads) is never committed.

## License

MIT — see [LICENSE](LICENSE).
