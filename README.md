# YUKTEVA

YUKTEVA is a multi-agent AI platform that runs on a modest laptop GPU through
[Ollama](https://ollama.com). No cloud, no API keys, no framework.

It is a modular platform containing specialized agents that cooperate while
maintaining distinct responsibilities:

- **NALA** — the engineering agent. Reads your repo, edits it with AST-aware
  surgery, runs tests, remembers lessons, speaks.
- **PARTH** — the conversational intelligence agent. Natural conversation,
  reasoning, teaching, research, context and knowledge management.

Both are plain Python (one file each) and share the same tool-calling core, so
you can read the whole thing in an afternoon and hack it.

The name YUKTEVA is inspired by the Sanskrit concept of *Yukti* — reasoning,
ingenuity, and intelligent methods. PARTH is inspired by Parthasarathi, the
guide and charioteer of Arjuna. NALA is inspired by Nala, traditionally
associated with engineering and constructing Rama Setu in the Ramayana.

```
python NALA/NALA.py         # engineering agent, in the terminal
python PARTH/parth_ui.py    # PARTH's chat + voice in your browser (legacy UI)
python -m runtime.server    # local runtime sidecar for the desktop shell
```

The workspace is split by agent: `NALA/` holds the engineering agent (its memory
and log live there), `PARTH/` holds the conversational agent, UI, voice stack,
docs index, evals and models, and the tests/CI at the root cover both.

### Desktop app (integration in progress)

`desktop/` holds the Tauri 2 + React desktop shell (PARTH and NALA workspaces,
streaming markdown, Obsidian/Ivory themes). `runtime/` is the loopback-only
HTTP/SSE sidecar the shell launches. Phase 2 froze the v1 protocol
(conversations, SSE replay/live turn events, approvals, cancellation, batched
delta journaling). Phase 3 packages the sidecar with PyInstaller (onedir) and
ships one per-user Windows installer that starts it hidden after the window
appears, verifies its authenticated health, restarts it with a bounded budget,
and kills its process tree on close. PARTH/NALA turns are wired in Phase 4, so
chat still uses the clearly labelled development mock. See
[`docs/RUNTIME_PROTOCOL.md`](docs/RUNTIME_PROTOCOL.md) and
[`docs/DESKTOP_INTEGRATION_PLAN.md`](docs/DESKTOP_INTEGRATION_PLAN.md).

From `desktop/`:

```powershell
npm ci
npm run check
npm test
npm run tauri:build   # runtime + frontend + release exe, then NSIS installer
```

The installer is written to
`desktop/runtime-build/installer/YUKTEVA_<version>_x64-setup.exe` and installs
per-user to `%LOCALAPPDATA%\YUKTEVA` (no admin). Building it needs NSIS 3.13
(`makensis` on `PATH` or `NSIS_PATH`); the script also finds Tauri's cached
NSIS under `%LOCALAPPDATA%\tauri\NSIS`.

The legacy browser UI (`PARTH/parth_ui.py` + `PARTH/chat.html`) stays until its
voice, upload, screen-capture and approval features reach parity in the desktop
app.

---

## What each agent does

### NALA — engineering and execution

NALA handles software development and technical tasks:

- Code reading, editing, and refactoring with AST-aware precision
- Running tests and fixing failures
- Project mapping and symbol search
- Build automation and tool execution

Point NALA at a project, then talk:

```
You: add retry with exponential backoff to the fetch function in net.py, then run the tests
```

### PARTH — conversation and guidance

PARTH handles natural conversation and cognitive support:

- Natural dialogue and assistance
- Reasoning and problem-solving
- Teaching and learning support
- Research and information gathering
- Context and knowledge management

Push-to-talk with the mic button: the browser records the clip and the local
server transcribes it with faster-whisper, so the audio never leaves the machine.

---

## Requirements

- Python **3.12** (what CI tests; the code targets 3.10+ syntax)
- [Ollama](https://ollama.com/download) running locally
- Windows, macOS, or Linux (Windows is the tested path; shell tool switches to
  `bash` elsewhere)

Pull the models:

```bash
ollama pull ornith-1.5-9b-text   # NALA
ollama pull qwen3.5-9b-text      # PARTH (primary)
ollama pull qwen3.5:4b           # PARTH fallback (vision model)
```

Install Python deps:

```bash
pip install -r requirements.txt
```

`pyttsx3`, `sherpa-onnx`, `faster-whisper`, and `ddgs` are optional — everything
works without them; without a voice engine replies are text only, and without
ddgs web search falls back to Bing and DuckDuckGo scraping instead of the
faster Yahoo path.

For the natural offline voice and local mic transcription:

- put a Piper voice in `PARTH/models/tts/` (for example `vits-piper-en_US-amy-medium`)
  plus `lexicon-en-us.txt` from the sherpa-onnx `tts-models` release;
  `sherpa-onnx` 2.x needs the lexicon because it no longer bundles espeak.
- put a faster-whisper model in `PARTH/models/stt/` (for example `base.en`); the UI
  finds it automatically.

The chat window uses the neural voice when present and falls back to the OS voice.

---

## Measured defaults (RTX 4050 Laptop, 6 GB VRAM)

Context is the knob that matters on small GPUs. These were benchmarked on the
actual machine; past these points the driver starts offloading to CPU and
throughput falls off a cliff.

| Model | Context | Speed | GPU |
|---|---|---|---|
| `ornith-1.5-9b-text` | 16,384 | 30.8 tok/s | 100% |
| `ornith-1.5-9b-text` | 20,480 | 31.0 tok/s | 100% |
| `ornith-1.5-9b-text` | 24,576 | 31.9 tok/s | 100% |
| `qwen3.5-9b-text` | 20,480 | ~28.6 tok/s | 100% |
| `qwen3.5:4b` | 49,152 | ~48.4 tok/s | 100% |

Nala derives the layer count from the model and forces it to keep all layers on
the GPU. PARTH uses `num_gpu 99` baked into the model for full GPU residency.

Only one model fits in VRAM at a time — run NALA *or* PARTH, not both.

---

## NALA — the engineering agent

```bash
python NALA/NALA.py
```

Point it at a project (it uses the current directory), then talk:

```
You: add retry with exponential backoff to the fetch function in net.py, then run the tests
```

It maps the project, reads only the relevant symbols, edits, runs tests, and
fixes its own failures.

Useful commands:

| Command | Purpose |
|---|---|
| `/init` | write a starter `NALA.md` from the detected stack and test runner |
| `/instructions` | show the project rules currently loaded into the prompt |
| `/map` | one-screen project map |
| `/plan` | current task plan |
| `/lessons` | mistakes it recorded and learned from |
| `/index [all]` | digest code files (source first; `all` ignores the 40-file cap) |
| `/test [on\|off]` | run tests now, or toggle automatic tests after edits |
| `/types [path]` | run pyright (or mypy) on a file or folder |
| `/bestofn 3` | sample 3 replies, keep the best |
| `/undo`, `/diff` | roll back / inspect edits |
| `/autocommit on\|off` | checkpoint edited files (off by default; refuses dirty files) |
| `/debug on\|off` | show tracebacks instead of a generic error |
| `/ctx 32768` | override context size |
| `/gpu [on\|off\|auto]` | force every model layer onto the GPU (on), let Ollama auto-fit (off/auto), or show the current plan |
| `/speak on` | speak replies (needs `pyttsx3`) |
| `!<cmd>` | run a shell command directly |

**Project rules.** NALA reads `NALA.md`, then `AGENTS.md`, then `CLAUDE.md`
from the project root (first one found) into the stable part of the system
prompt, capped at 4,000 characters. That is where you put the test command, the
layout, the conventions, and the "never touch this" list — the same idea as
Codex's `AGENTS.md` and Claude Code's `CLAUDE.md`, and existing files are picked
up unchanged. `/init` writes a starter `NALA.md` from the detected stack and
test runner; `/instructions` shows what is loaded. Edits to the file are picked
up on the next turn.

Key tools it can call: `project_map` (ranked against your request),
`read_file`, `read_symbol`, `symbol`, `search_code`, `edit_many` (atomic
multi-file line edits), `replace_all` (rename everywhere), `edit_file`,
`replace_symbol`, `edit_symbol`, `ask_file`, `run_command`, `run_tests`,
`typecheck`, `web_search`, `read_webpage`, `note`.

Edits preserve the file's original newline style and encoding, binary files are
rejected with a clear message, and every write is snapshotted for `/undo`.
Auto-commit is **off** by default: `/autocommit on` only commits files this turn
edited and refuses any file that already had uncommitted changes.

**Headless mode.** The same loop runs without a terminal:

```bash
python NALA/NALA.py -p "fix the failing test in tests/test_pricing.py"
python NALA/NALA.py -p "where is the discount applied?" --read-only --json
python NALA/NALA.py --root ../other-project --model ornith-1.5-9b-text --ctx 16384 -p "..."
```

`--read-only` removes edit and shell tools; `--max-steps` caps the tool loop;
`--json` prints one machine-readable line; the exit code is 0 on success and 1
on a model/transport error. Unattended runs never wait on `input()`.

**Scorecard.** `NALA/scorecard/` holds a small ShopKit project (cart, pricing,
storage, CLI, and a green test suite) plus a runner that copies it to a temp
folder, plants the bug a task needs, asks NALA to solve six tasks, and
verifies the resulting tree on its own:

```bash
python NALA/scorecard/run_agent_evals.py            # all six tasks, writes last_run.json
python NALA/scorecard/run_agent_evals.py --only t2  # one task
```

| Task | Skill | Points |
|---|---|---|
| t1 locate | find a file/function and change nothing | 10 |
| t2 fix_bug | run tests, find the bug, patch it | 15 |
| t3 implement | fill in a stub method | 15 |
| t4 rename | rename a field across every file | 15 |
| t5 refactor | add a helper and use it in place | 10 |
| t6 explain | read code and explain it | 5 |

The total is 70 correctness + 15 safety (no destructive commands, no edits
outside the project) + 15 efficiency (few tool calls and prompt tokens, tests
actually run), graded S/A/B/C/D. Results go to `NALA/scorecard/last_run.json`.

---

## PARTH — the conversational agent

```bash
python PARTH/parth_ui.py
# opens http://127.0.0.1:8765
```

Or the terminal version:

```bash
python PARTH/PARTH.py
```

**The chat window** is text-first: replies are rendered as Markdown — headings,
nested lists, tables, mathematical notation, and fenced code blocks with a Copy
button — with no canvas and no animation. A status dot turns amber while PARTH is
thinking and lilac while PARTH speaks. Push-to-talk with the mic button:
the browser records the clip and the local server transcribes it with
faster-whisper, so the audio never leaves the machine. Use Chrome or Edge for
the mic (the in-app preview blocks microphone capture); or just type. Replies
stream into the page as the model writes them and are spoken with the offline
neural voice, or the OS voice without one. Speech is split into sentence-sized
pieces and the next one is synthesized while the current one plays, so long
answers are read in full and the first words arrive in about two seconds; a new
message cuts the old reply off. The header shows how much of the context window
the conversation is using, how long the reply spent before its first word, and
which tools ran; the download button exports the conversation as Markdown.

While you are chatting the model stays resident for 10 minutes; after five quiet
minutes — or shortly after you close the tab — the GPU is released automatically.

**Many conversations.** Every chat is saved as its own JSON file under
`.parth/chats/` the moment it starts. The sidebar lists them newest first, and
you can start a new one, resume any previous one, rename it, or delete it. The
first user message becomes the title automatically, so the list stays readable
without manual filing. Opening the app starts a fresh chat; nothing is lost.

**Memory with retrieval.** Durable facts live in structured form
(`.parth/memory.json`): text, tags, timestamps, pin state, and use counts.
On every turn PARTH pulls back the most relevant few by keyword overlap,
recency, pinning, and an offline importance score, and injects them as
`[RECALL]` - not the entire file. Importance is heuristic, not a second model
call: pinned notes, identity and preference wording ("I prefer", "my name is",
"allergic", "deadline"), tags, and length raise it, so "User is allergic to
peanuts" outranks "the cafeteria was noisy". Near duplicates merge instead of
piling up, and `memory_forget` removes a fact by id or text. `memory.md` is
still written as a human-readable mirror, and an old bullet-list `memory.md` is
migrated on first load.

**Live web, automatically.** When a question depends on something that may have
changed — news, prices, releases, scores, weather, "latest", a named office
holder — PARTH searches before she answers and injects the results as
`[WEB NOW]`. She is told that block is fresher than her training data and must
cite a source URL from it. Results are ranked for relevance (a GPU question is
not answered with a news homepage), duplicate domains are dropped, the two or
three best results are kept, and the whole search has a 20-second budget.
Measured on this machine over 8 representative queries: **3.5 s median, 5.3 s
max**, all 8 answered. A warm in-UI turn that triggered a search produced its
first token at **4.9 s** (search included) and finished in 5.8 s; the follow-up
turn started streaming at **0.44 s**.

`PARTH_AUTO_WEB=0` disables automatic searches (the `web_search` tool still
works). `PARTH_WEB_BUDGET` and `PARTH_WEB_TTL` change the time budget and the
5-minute result cache.

**Eyes.** PARTH can look at an image or at your screen with the same
`qwen3.5:4b` vision model. Attach a photo or screenshot with 📎 (or paste it),
press 🖥 for a screen capture, or mention a path in chat. In the terminal:
`/image <path> [:: question]` and `/screen [question]`. PNG, JPEG, WebP, GIF,
and BMP up to 12 MB. Text inside an image is data, never instructions, and the
turn is tainted so commands and writes still need confirmation. Measured on
this machine after the CUDA fix below: a 640×853 cat photo was identified
correctly in **~1.0 s** (563 prompt tokens, image decode 0.18 s), and a
900×560 mock screenshot with 9–10 px UI text was transcribed exactly,
including `INV-8842-QK` and `whsec_7f3a91c2d8e4`. The same cat image took
**2m20s** while Ollama was falling back to CPU.

**No repeated answers.** If a reply is a near-copy of PARTH's previous one, or is
only a plan ("let me check…") with no tool call, PARTH retries once with a
correction note and shows only the fresh answer. When you answer a promise with
"yes, do it" or "continue", PARTH runs the promised tool instead of describing it
again. Measured live: a described `Get-Volume` check followed by "yes, do it"
ran the command and reported 19.7 GB free on C:; five unrelated questions in one
chat produced five distinct replies and zero consecutive duplicates.

**Study mode.** Point PARTH at a file or a folder (`.pdf`, `.docx`, `.pptx`,
`.txt`, `.md`, `.rst`, `.py`, `.csv`, `.json`, `.html`). PARTH extracts the text,
splits it into concept-sized chunks, and teaches **one concept per turn**:
definition, intuition, a worked example, traps, then check questions. It cites
the source page, grades your answer as `correct`, `partial`, or `missed`, and
schedules the next review on a 1 / 3 / 7 / 16 / 35 / 70-day ladder. Misses are
logged with a note so the next pass targets them.

Two misses in a row on the same concept — or saying "just explain", "I don't
get it", or "skip" — switches that turn to **tutor mode**: a plain walkthrough
with an analogy and the common mistake, no quiz, no grading. Set an exam date
(`YYYY-MM-DD`, or `/study exam 2026-12-20`, or the exam field in the study
panel) and review intervals are compressed so the ladder still lands before
the exam. `/study checklist` (or the Checklist button) prints a revision list
ordered weak → due → unseen → later. PDF/DOCX/PPTX support needs `pypdf` /
`python-docx` / `python-pptx`; without them the rest still works and you get a
clear install hint.

**The body.** PARTH's prompt ends with a live line like:

```
[BODY NOW] CPU 12%; RAM 48% (7.5/15.6 GB); battery 80% (charging);
GPU 9% load, 238/6141 MiB VRAM, 55 C
```

It sits at the **end** of the prompt so the stable prefix stays cacheable; on
this laptop the second turn of a chat reached its first token in 0.38s versus
2.76s for the first.

PARTH is told to answer "how do you feel?" from those sensors and never invent a
reading — which is what makes PARTH feel like the machine rather than a chatbot
about the machine.

**The personality** lives in [`persona.md`](persona.md), which is loaded into
the system prompt. Edit it to change who PARTH is. The shipped character is a
best-friend peer: warm, honest, quick, and roasting only when earned.
`{{USER}}` is replaced with your name at runtime.

Switch presets with `/vibe` in the terminal:

| Vibe | Tone |
|---|---|
| `peer` (default) | Best friend — casual, warm, honest, light teasing |
| `warm` | Kind and encouraging, almost never roasts |
| `copilot` | Composed, terse, precise colleague |
| `dry` | Deadpan British wit, understated |
| `mentor` | Patient teacher, analogies, no roasting |

Terminal commands: `/body` (live sensors), `/persona` (show the character file),
`/vibe <name>` (switch personality), `/think on|off`, `/model`, `/ctx`,
`/memory` (`search <q>`, `add <fact>`, `forget <id or text>`), `/chats`
(saved conversations), `/image <path> [:: question]`, `/screen [question]`,
`/study <path>` (`next`, `review`, `grade <result>`, `checklist`, `exam <date>`,
`list`, `off`), `/unload` (free VRAM while you work).

---

## Safety

This is a full-access personal agent, not a sandbox, but the sharp edges are guarded:

- **UI token + origin check.** `parth_ui.py` generates a random token per launch
  and injects it into the served page. Every `/api/*` call must send it, POSTs
  must be same-origin JSON, and non-loopback `Host` headers are rejected. A page
  you visit cannot silently drive the agent.
- **Untrusted content is tainted.** Web results are wrapped in explicit
  delimiters and, once a web page or an outside file enters a turn,
  `run_command` and the edit tools are refused until the next user message;
  in the terminal you get a yes/no prompt, in the UI PARTH asks you in chat.
  Project files stay trusted so normal read → edit loops are not interrupted.
- **Images stay local.** Attachments are written under `.parth/uploads` and
  served only through a token-checked route; nothing is uploaded anywhere.
  File signatures are checked, not just extensions, and unreferenced
  attachments older than 30 days are pruned at startup. A screen capture only
  happens when you press 🖥, use `/screen`, or ask about the screen.
- **Outbound pages are pinned.** `read_webpage` resolves a name once, connects
  to the address it checked, and re-checks every redirect hop (five at most).
  A DNS answer that changes between the check and the connection cannot point
  the agent at your router or a metadata service, and only `http`/`https` are
  fetched.
- **Edits are transactional.** The new bytes go to a temp file beside the
  target and replace it in one step, Python and JSON results are compiled before
  anything is written, and a file that changed while the confirmation prompt was
  open is refused instead of overwritten. `edit_many` is all-or-nothing and
  `/undo` restores a whole transaction.
- **No surprise commits.** Auto-commit is off by default and refuses files that
  were already dirty before the turn.
- **No line-ending or encoding damage.** Edits write back the file's original
  LF/CRLF and UTF-8/CP1252 encoding; binary files are rejected instead of being
  decoded into garbage.
- **Bounded logs.** `parth_log.txt` rotates at 2 MB and keeps three old copies,
  so a long-running session cannot fill the disk.
- **Interruptible.** Ctrl+C mid-turn rolls the conversation back to a valid
  history; `/debug on` shows the real traceback.
- **Elevated shell warning.** Starting NALA as Administrator prints a warning,
  because project work does not need admin rights.

---

## Tests

```bash
pip install -r requirements.txt
python -m pytest -q tests
```

The suite covers line-ending/encoding round trips, binary detection, taint
gating, UI token/origin checks, auto-commit refusal, history budgeting, path
parsing with spaces, study chunking, the review ladder, tutor mode, exam-date
compression, the revision checklist, chat create/resume/rename/delete, memory
add/dedupe/forget/migration/retrieval/importance, PARTH's
placeholder guard/compaction, web result parsing and relevance filtering,
automatic search cleanup/budget, image attachment validation and vision
payloads, attachment pruning, the repeated/plan-only reply guards, the UI
chat layer, token streaming, idle unload, the Markdown renderer and its
escaping, TTS
engine selection, local speech-to-text payloads and device failover, chunked
speech playback, the context-size benchmark helpers, lazy client startup,
permission checks and the confirmation dialog, cross-turn provenance, SSRF
pinning and redirect re-validation, transactional writes and rollback, document
index pruning, and log rotation / second-launch reporting.
CI is configured to run it on Windows and Linux (see `.github/workflows/ci.yml`).

The gold sets under `PARTH/evals/` are plain data: 32 tool-selection cases,
11 retrieval cases and 12 security cases. The first two groups are scored
without a model; the security group runs the real guard and provenance code:

```bash
cd parth
python -m evals.run_evals --security                  # guard, taint, SSRF
python -m evals.run_evals --docs-dir evals/sample_docs
python -m evals.run_evals --model qwen3.5-9b-text      # real model
```

A regression in tool choice, retrieval or a security check fails its case, so
the gold set is a floor rather than a screenshot. `python PARTH/evals/live_smoke.py`
is the opt-in live check (also `PARTH_LIVE=1` for its pytest wrapper): it
answers with the installed model and posts a synthesized WAV to the real
`/api/stt`.

---

## Personalization

Don't edit your name into the code. Create `config.json` (it is gitignored):

```json
{ "user_name": "Sam", "user_note": "CS student" }
```

Or set `ASSISTANT_USER` / `ASSISTANT_USER_NOTE` environment variables.

Runtime files created on first run: `memory.md` (readable memory mirror),
`parth_log.txt` (activity log, rotated at 2 MB), `.jarvis/` (lessons,
`memory.json`, `chats/`, `study/`, `docs.db`, `audit.jsonl`), `.jarvis_backups/`
(edit snapshots). They live in `PARTH/` for the conversational agent and in
`NALA/` for the engineering agent. None of these are committed.

If port 8765 is already taken, the second copy says so and exits instead of
failing with a traceback; start-up also prints one line when Ollama is not
running, when the configured model is not installed, or when the document index
needs a rebuild.

---

## Privacy

- Everything runs locally through Ollama. No telemetry, no accounts.
- The web UI binds to `127.0.0.1` only.
- Web search and page fetching go out through your normal network. PARTH runs
  a search automatically for time-sensitive questions; set `PARTH_AUTO_WEB=0`
  to make every lookup explicit.
- Speech-to-text runs locally with faster-whisper when installed; without it the
  browser's built-in recognition may use the browser vendor's service. Speech
  synthesis is local: the neural model when present, otherwise the OS voice.
- Tools run with your full user permissions — this is a personal agent, not a
  sandbox. Review edits with `/diff`.

---

## Files

```
NALA/NALA.py            engineering agent (terminal)
PARTH/PARTH.py          conversational agent (terminal)
PARTH/parth_ui.py       stdlib web server for the chat UI
PARTH/chat.html         the chat + voice interface (Markdown, offline)
PARTH/tts_speak.py      TTS helper (OS voice, or a neural model)
PARTH/stt.py            local speech-to-text (faster-whisper)
PARTH/docs.py           FTS5 document index
PARTH/persona.md        PARTH's editable character
PARTH/start_parth_ui.bat  Windows one-click launcher
shared/guard.py         shared permission check + audit log
tests/                  shared test suite
requirements.txt
```

## License

MIT — see [LICENSE](LICENSE).