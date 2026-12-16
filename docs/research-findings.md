# twIn Agents: Architecture and Reliability Roadmap

Nemotron — independent research and audit specialist.
Status: research report only. No implementation, no commits, no source changes.
Hardware basis: Intel Core 5 210H (8c/12t), NVIDIA RTX 4050 Laptop GPU 6 GB VRAM,
16 GB system RAM, Windows 11, Ollama 0.40.22 (native Windows, `127.0.0.1:11434`).

---

## 0. Executive summary

twIn Agents is two single-file local agents — FRIDAY (conversational assistant,
`friday/FRIDAY.py` + `friday/friday_ui.py`) and JARVIS (coding agent,
`jarvis/JARVIS.py`) — sharing one stdlib permission/provenance module at the
repo root (`guard.py`). The design is deliberately minimal: stdlib first, no
frameworks, no package tree, stable prompt prefix for Ollama prefix-cache reuse,
and per-turn state appended at the end of the prompt.

The codebase already contains several good architectural decisions that a
long-term roadmap should build on rather than replace:

- A single shared guard layer (`guard.py`) with `Decision(allow/ask/deny)`,
  protected directories, credential-name denial, destructive-command detection,
  taint/provenance marking (`TAINT_WINDOW = 8`, `TAINT_KEEP = 64`), and an
  audit trail that stores argument digests, never file contents or command text.
- FRIDAY's `EvidenceLedger` (FRIDAY.py:1249), `read_status` (1453) and
  `note_tool_evidence` (1604), which distinguish a full `read_file` from a
  folder-opening preview, a snippet, a failure, or an unread file, and gate
  summaries on `ledger.has_full()`. Wired into both the console (`console_turn`)
 and the browser (`friday_ui.run_turn`) through a per-turn ledger. 151
  evidence/file-read/policy tests pass.
- JARVIS's CPU-first, token-economy design: AST repo map, line-range atomic
  `edit_many`, per-file `ask_file`, automatic syntax + pytest verification loop,
  `OUT_RESERVE`, context ladder stepping down 32K→28K→24K→20K→16K→12K with a
  12K floor, and `best-of-N` sampling.
- Ollama measured facts on this hardware: both `qwen3.5-9b-text` (20K) and
  `qwen2.5-coder:7b` (32K) load 100% GPU-resident when the server discovers
  CUDA at boot; the 9B decodes ~25 tok/s at 20K, the 7B ~38 tok/s at 32K, both
  fully on the 6 GB card with headroom to spare. A boot-race can leave Ollama
  CPU-only (no GPU discovered until a restart) — this is the largest observed
  reliability risk and is operational, not architectural.

This report recommends extending and measuring, not rewriting. No component is
proposed for removal; the roadmap adds small, gated, measurable pieces.

---

## 1. Ideal long-term architecture for FRIDAY and JARVIS

### 1.1 Current architecture (verified)

Both agents are single-file Python programs with a thin HTTP/SSE front end for
FRIDAY (`friday_ui.py`) and a console REPL for both. The import graph is a clean
DAG: `guard`/`docs` → `FRIDAY` → `friday_ui`; JARVIS imports only `guard` from
outside itself (`jarvis/JARVIS.py:62`). Each agent owns:

- `state`: one mutable dict (FRIDAY has 19+ keys; JARVIS has `root`, `confirm`,
  `undo`, `edited`, `tainted`, `untrusted`, `turn`, …).
- `TOOLS`/`DISPATCH` schema + `call_tool` dispatch, guarded by `guard.check`.
- A system prompt (stable prefix, byte-identical per session) plus a volatile
  per-turn context block appended at the end (`context_message`).
- A turn loop: assemble context → stream model → run tools → feed results back
  → retry/settle policy (`TurnPolicy`) → compact history → speak.

FRIDAY additionally has automatic web context (`auto_web_context`),
automatic local file context (`auto_file_context`), saved-chat recall
(`auto_chat_context`), a document/FTS5 index (`docs.py`), study mode, vision,
TTS/STT, and a debug trace layer (`dbg`, `state_snapshot`, `--self-check`).

JARVIS additionally has a repo map/index (`project_map`, `repo_index`),
symbol lookup (`find_definition`/`find_references`), atomic multi-hunk edits
(`edit_many`), a verification loop (syntax + ruff + pytest), lessons learned
(`.jarvis/lessons.md`), and a headless CLI (`-p/--print`, `--json`,
`--read-only`, `--max-steps`).

### 1.2 Ideal long-term shape (evolutionary, not a rewrite)

Keep both agents single-file and independent; do not merge them into one
program or one class hierarchy. The ideal shape is:

- **Two single-file agents**, each with a clear internal layering
  (config → helpers → tools → context gatherers → turn policy → transport),
  matching the module map already documented in `friday/FRIDAY.py` and the
  `MODULARIZATION.md` phase structure.
- **One shared permission/provenance module** (`guard.py`) at the root, extended
  only additively (new risk levels, new protected patterns), never restructured
  into a package.
- **Two transports** per agent where useful (console + browser for FRIDAY;
  console + headless `-p` for JARVIS) sharing one turn-policy implementation.
- **One deterministic evidence ledger per turn**, owned by the transport, not
  the module, so two interleaved requests cannot share or reset each other's
  evidence (already the FRIDAY design; extend to JARVIS `read_file`/`ask_file`).
- **Context budgeting as code, not as prompt advice**: token estimation
  (`est`/`msg_tokens`), `fit_history` with protected newest tool output,
  `OUT_RESERVE`, and per-call budgets (`estimate_call_budget`) already exist in
  both agents; keep them explicit and measurable via `prompt_eval_count`.

This is an extension of the existing design, not a rewrite. The `MODULARIZATION.md`
roadmap (phases 0–4) already prescribes exactly this: shared literals via
`TurnPolicy`, then `console_turn`/`handle_slash` splits, then one `run_agent_turn`
with two thin transports, then extraction only if it earns it. That roadmap is
sound and should be the basis.

### 1.3 Confirmed finding: no package tree, ever

- **Finding:** Introducing a `friday/` or `jarvis/` package with `__init__.py`
  and cross-imports would break the existing monkeypatch test contract
  (47 module attributes patched on `F` by the suite, e.g. `F._connect_to`,
  `F.web_search`, `F.system_prompt`) and risk import cycles, because nearly every
  extraction candidate touches `state`, `client`, `TOOLS`, or `print`.
- **Affected component:** `friday/FRIDAY.py`, `jarvis/JARVIS.py`, test monkeypatch contract.
- **Evidence:** `MODULARIZATION.md` §3 "Circular-import risk" and §4 "The monkeypatch
  contract"; `tests/conftest.py` resets `_LAST_DIR`, `_FILE_CACHE`, `_CHAT_CACHE`,
  `_MEM_CACHE`, `_DOCS_STATS`, `_WEB_CACHE` by name.
- **Severity:** Medium (architectural constraint).
- **Validation:** `grep` for `setattr(F,` / `setitem(F.state` across `tests/`;
  attempted extraction of `read_webpage`/`_connect_to` would turn safe unit tests
  into live network calls.
- **Suggested correction:** Keep `FRIDAY.py` and `JARVIS.py` single-file. If a
  section later exceeds ~5K lines or becomes unreadable, extract only a *leaf*
  module that imports stdlib + `guard` + `docs` and never imports `FRIDAY` or
  `friday_ui` (per `MODULARIZATION.md` layer rule).
- **Regression risk:** Low if the leaf rule is obeyed; high if a module imports
  `FRIDAY` while `FRIDAY` imports it.
- **Confidence:** High (directly observed in test suite and import graph).

---

## 2. How they could share infrastructure safely

### 2.1 What is already shared (verified)

- `guard.py` — the single shared rulebook: risk levels per tool (READ/LOW/MODIFY/
  HIGH), protected directories, credential names, destructive-command regex,
  provenance/taint records (`state["untrusted"]` with `{id, source, kind, turn,
  reviewed}`), `mark`/`pending`/`review`/`describe`, `audit` writing digests to
  `audit.jsonl`.
- `docs.py` — FTS5 document index used by FRIDAY (`stats()`, `search`,
  `format_context`, `reindex`, `targets` table, `FAST_SCAN_LIMIT = 400`).
- Repo root conventions: `AGENTS.md`, `config.json` (gitignored), `.gitignore`
  excluding `.jarvis/`, `*.log`, `config.json`, models.

### 2.2 Safe sharing extensions (recommendations)

- **Shared evidence-ledger primitive:** FRIDAY's `EvidenceLedger` /
  `read_status` / `note_tool_evidence` should be factored into `guard.py` as a
  small, dependency-free class so JARVIS can record full/partial/failed reads of
  `read_file`/`ask_file` without copying ~120 lines. This is additive and keeps
  `guard.py` stdlib-only.
- **Shared context-budgeting helpers:** `est`, `msg_tokens`, `fit_history`,
  `trim_tool_output`, `_elided_note` are near-duplicates across agents. Extract
  pure functions (no `state`, no `print`) into `guard.py` or a new leaf module;
  both agents call them with their own budgets.
- **Shared turn policy:** `TurnPolicy` (nudges, `settle`, `tool_ran`, retry
  branches) should have one implementation invoked by both FRIDAY transports and,
  eventually, by JARVIS's turn loop. `MODULARIZATION.md` phase 3 already targets
  this for FRIDAY; extend the same class to JARVIS.
- **Shared audit + provenance format:** `state["untrusted"]` records and
  `audit(audit_dir, event)` already define the shape; JARVIS should record its
  file/tool provenance in the same `{id, source, kind, turn, reviewed}` shape so
  the audit UI/reporting is uniform.

### 2.3 What must NOT be shared (recommendation)

- **Model instances / Ollama sessions:** each agent keeps its own `client` /
  `_LazyClient`, `MODEL`, `NUM_CTX`, `KEEP_ALIVE`. Sharing a loaded model across
  agents would couple their context windows and make preemption unpredictable.
- **Conversation history:** separate `.jarvis/` data dirs per agent/project;
  never merge FRIDAY chats with JARVIS sessions.
- **Transport:** FRIDAY's browser/SSE and JARVIS's headless CLI remain separate.

- **Finding:** Both agents currently duplicate context-budgeting and turn-policy
  logic (~200–300 lines each). Extracting pure helpers to `guard.py` is the
  smallest safe sharing step.
- **Affected component:** `guard.py`, `friday/FRIDAY.py`, `jarvis/JARVIS.py`.
- **Severity:** Low (maintainability).
- **Validation:** `diff`-like comparison of `fit_history`/`trim_tool_output`/
  `TurnPolicy` bodies across the two files; confirm extracted functions are pure
  (no `state`/`client`/`print`).
- **Suggested correction:** Move `est`/`msg_tokens`/`_elided_note`/turn-policy
  literals to `guard.py` as pure functions; keep ownership of `state` in each
  agent.
- **Regression risk:** Medium — tests monkeypatch agent-specific names; extracted
  helpers must keep the same signatures and be importable by both agents without
  cycles.
- **Confidence:** High (pure functions are trivially shareable; verified by
  reading both files).

---

## 3. How specialist models should be selected and coordinated

### 3.1 Current model assignment (verified from `api_tags`/`api_show`)

| Agent | Model | Quant | Size | Native max ctx | Configured ctx | Capabilities |
|---|---|---|---|---|---|---|
| FRIDAY | `qwen3.5-9b-text:latest` | Q4_K_M | 5.29 GB | 262,144 | 20,480 | completion, tools, thinking |
| JARVIS | `qwen2.5-coder:7b` | Q4_K_M | 4.36 GB | 32,768 | 32,768 | completion, tools, insert |
| (fallback) | `qwen35-4b-text:latest` | Q4_K_M | 2.47 GB | 262,144 | 32,768 (baked) | completion, tools, thinking |
| (vision) | `qwen3.5:4b` | Q4_K_M | 3.10 GB | 262,144 | — | completion, vision, tools, thinking |

Both FRIDAY's 9B and JARVIS's 7B load **100% GPU-resident** on the RTX 4050
(6 GB) when CUDA is discovered at server boot: `size_vram == size`, `offloaded
33/33 layers` (9B) / `29 layers forced` (7B). Measured decode: 9B ~25 tok/s at
20K; 7B ~38 tok/s at 32K. VRAM footprints: 9B ~5.3 GB model + ~340 MB KV at 20K
(≈5.7 GB total, fits 6 GB with ~200–300 MB headroom); 7B ~2.5 GB model + KV.

### 3.2 Model selection and coordination (recommendations)

- **Route by task, not by size:**
  - FRIDAY conversation/study: `qwen3.5-9b-text` at 20K (best reasoning/tool
    reliability on this card; proven 5/5 needle at 50% and 95% depth per code
    comments). Do **not** raise above ~22K — prefill collapses to ~124 tok/s at
    24K.
  - JARVIS coding/repo work: `qwen2.5-coder:7b` at 32K (coding-specialized,
    native max, fits with headroom; `ask_file` keeps big files out of the main
    chat).
  - FRIDAY long single-document sessions (>22K): fall back to `qwen35-4b-text` at
    32K–49K (~4 GB fully on GPU, ~50 tok/s), accepting weaker synthesis and more
    tool mistakes.
- **Never run two models concurrently:** `OLLAMA_NUM_PARALLEL = 1`, one slot,
  `MAX_LOADED_MODELS = 0` (auto). A second model evicts/reloads (8–12 s). On 6 GB
  VRAM, a 9B + 7B cannot coexist; serialization is correct.
- **Fallback chain:** 9B → 4B → CPU-only (degraded, ~5 tok/s). The 4B is the
  documented FRIDAY fallback ("Keep `qwen3.5-9b-text` as FRIDAY default; 4B
  remains fallback").
- **Context-size overrides are per-request** (`num_ctx` on every generate call);
  the server-wide `OLLAMA_CONTEXT_LENGTH=65536` is decorative. Both agents
  already pass `num_ctx` explicitly and `effective_ctx()`/`loaded_context()`
  read back what Ollama actually allocated.
- **GPU discovery boot race:** Ollama can start before the NVIDIA driver is ready
  and register only `id=cpu`, silently running at ~5 tok/s. There is no in-app
  detection today. Add a startup/read-only health check that calls `/api/ps` and
  refuses/ warns when `size_vram == 0` for the configured model (see §5).

- **Finding:** Model selection is hard-coded per agent (`MODEL = ...` at module
  top) with per-request `num_ctx` overrides; there is no runtime router, no
  health check for GPU residency, and no automatic fallback when a model loads
  onto CPU.
- **Affected component:** `friday/FRIDAY.py:84-88`, `jarvis/JARVIS.py:66-75`.
- **Severity:** Medium (silent 5× slowdown if GPU discovery fails).
- **Validation:** `curl http://127.0.0.1:11434/api/ps` — `size_vram` must equal
  `size`; observed CPU-only state after boot before driver readiness.
- **Suggested correction:** Add a read-only startup check (`--self-check` for
  FRIDAY; `run_turn` entry for JARVIS) that verifies `size_vram == size` and
  prints a warning, plus a `/model` switch that re-checks. Do not auto-switch
  models without user consent (agent philosophy: the model acts, then reports;
  don't silently change the person's tool).
- **Regression risk:** Low — additive health check only.
- **Confidence:** High (measured via `nvidia-smi` + `/api/ps` + `llama.cpp`
  `load_tensors` logs showing `offloaded 33/33 layers to GPU`).

---

## 4. How memory, evidence, context and task state should work

### 4.1 Memory (verified)

- FRIDAY: `memory.md` + `memory.json` (`.jarvis/`), `memory_add`/`memory_search`
  /`memory_forget`/`memory_context`, importance scoring, trust by source, pinned
  items; `search_chats` over saved chats in `.jarvis/chats/`. JARVIS:
  `.jarvis/` per project (brief, notes, plan, lessons, file digests),
  `lessons.md` auto-records fixed mistakes, `AUTO_LESSONS = True`.
- Both: memory survives restarts; nothing is invented without a source ([RECALL]
  / saved-chat evidence required by system prompt).

### 4.2 Evidence (verified — FRIDAY only today)

- FRIDAY `EvidenceLedger` (FRIDAY.py:1249): per turn, per resolved path,
  records `app_preloaded_full`, `tool_read_full`, `opening`, `snippet`, `failed`
  / `unread` with method + why; records only upgrade (status rank, then method
  rank); `_FILE_CACHE` replays deltas as `method: cache` without upgrading.
- `read_status` (1453) judges the *visible* text (strips label/taint envelopes,
  checks `ERROR:`/`Not a file:`/size-limit/truncation markers).
- `note_tool_evidence` (1604) records only a `read_file` result judged `full`;
  truncated → `snippet`; error/binary/over-limit/empty → `failed`; `search_docs`
  → `snippet` per `[source: path pN]`; `run_command` plain single-file content
  reads → evidence when complete.
- `context_message` (4548) appends a deterministic `[EVIDENCE]` block listing
  status/method/size per file, failed/unread paths with reasons, and the rules
  (summarize only FULL files, name PARTIAL, say UNREAD/FAILED were not read,
  never claim `read_file` unless listed).
- `TurnPolicy.read_happened` (4949) = `ledger.has_full()`; no empty-ledger
  fallback to `file_ctx`. `settle` names `requested_gaps()` when a multi-file
  task is incomplete (`PARTIAL_NOTE` + "Not fully read: …").
- JARVIS has **no equivalent**: `read_file`/`ask_file` results are not recorded
  as evidence, and there is no ledger gate on summaries.

- **Finding:** Evidence-ledger discipline exists in FRIDAY (87 evidence cases,
  151 passing tests) but is absent from JARVIS, so JARVIS can summarize a file
  it only listed or partially read.
- **Affected component:** `jarvis/JARVIS.py` (missing), `friday/FRIDAY.py` (present).
- **Severity:** Medium (unsupported file-access claims in JARVIS coding answers).
- **Validation:** `grep` for `EvidenceLedger`/`note_tool_evidence` in
  `jarvis/JARVIS.py` — absent; present 7 times in `friday/FRIDAY.py`.
- **Suggested correction:** Port FRIDAY's `EvidenceLedger`/`read_status`/
  `note_tool_evidence` into `guard.py` (shared) and wire JARVIS's `read_file`/
  `ask_file` through `note_tool_evidence` with a per-turn ledger before its
  summary/plan steps.
- **Regression risk:** Low — additive; JARVIS's existing `call_tool`/`guard`
  ordering is unchanged.
- **Confidence:** High (FRIDAY implementation is tested and passing).

### 4.3 Context (verified)

- Both agents estimate tokens (`est` = chars//3 + 4), fit history under
  `effective_ctx() - OUT_RESERVE`, protect newest tool output (`fit_history`
  protects `tool_idx[-2:]`), cap tool results (`MAX_TOOL_CHARS`: FRIDAY 24K,
  JARVIS 3.5K; `MAX_TURN_TOOL_CHARS` 48K FRIDAY), and reserve reply tokens
  (`MAX_REPLY_TOKENS` 1600 FRIDAY, `OUT_RESERVE` 900 JARVIS).
- FRIDAY `effective_ctx()`/`loaded_context()` reads `/api/ps` `context_length`
  and never plans against a size Ollama has already shrunk. JARVIS `ctx_ladder()`
  steps down until it fits.
- Volatile context (clock, cwd, memory, web, files, chats, study, evidence) is
  appended at the end of the prompt so the stable prefix is cacheable
  (`AGENTS.md` convention; `MODULARIZATION.md` phase D8).

### 4.4 Task state (verified + gaps)

- FRIDAY: `MAX_TOOL_ROUNDS = 10`, `drop_repeat` / repeat guard, `settle`
  replacements, `context_usage_line`. JARVIS: `MAX_TOOL_ROUNDS = 14`,
  `MAX_TEST_RETRIES = 2`, `AUTO_COMMIT = False`, `BEST_OF_N = 1`, `plan_set`/
  `plan_done`, stall risk noted (R6 "stall detector" is an open Phase 2 item).
- **Finding:** Neither agent has a stall detector ("no new file/symbol progress
  for N steps → nudge or stop") or a per-turn token budget enforced as a hard
  stop. JARVIS UPGRADE_PLAN.md Phase 2 lists a stall detector as todo.
- **Severity:** Low–Medium (loop risk on long autonomous runs).
- **Suggested correction:** Add a step counter + "no new path/symbol touched for
  N steps" nudge/stop in both turn loops; gate on `eval_tokens`/`turn_chars`
  budgets already computed.
- **Confidence:** High (open item in UPGRADE_PLAN.md Phase 2).

---

## 5. How to achieve reliable autonomous operation

### 5.1 Reliability mechanisms already in place (verified)

- Permissions: `guard.check` allow/ask/deny per tool; dangerous tools
  (`write_file`, `run_command`) require confirmation when tainted; protected
  dirs and credentials denied outright.
- Provenance: untrusted text (web/document/command output) marked with source +
  turn; re-confirmed on later turns until reviewed or aged out (`TAINT_WINDOW`).
- Transactions: FRIDAY `write_text_preserve`/`atomic_bytes`/`commit_write` hash
  check + temp-then-`os.replace`; JARVIS `edit_many` atomic all-or-nothing with
  backups and `/undo`; destructive-edit refusal (erase-most-of-file guard).
- Verification loops: JARVIS runs syntax + ruff + pytest after edits (≤2 retries)
  and feeds failures back for self-correction; FRIDAY `/bench` measures tool
  calling + tok/s.
- Context guards: `effective_ctx()` never plans above the loaded window; output
  truncation with `...[truncated, N chars total]`; `_elided_note` keeps head/tail
  + true size when compacting.
- Turn policy: `TurnPolicy` retry/settle (read nudge, web nudge, plan nudge,
  repeat stop, no-read refusal, invented-history refusal) shared by both FRIDAY
  transports.

### 5.2 Gaps and recommendations

- **GPU-residency health check** (§3.2): add read-only `/api/ps` `size_vram == size`
  check at startup and `/model` switch. Silent CPU-only mode is the #1 observed
  performance regression.
- **Stall detector** (JARVIS UPGRADE_PLAN.md Phase 2, todo): no-progress-for-N-
  steps nudge/stop.
- **Headless CI mode** (JARVIS Phase 0 `[x]`): `run_turn(user_text, messages)`
  without `input()`, exit code 0/1, `--read-only` — enables unattended evals and
  recoverable reruns.
- **Session persistence** (JARVIS Phase 3, todo): append messages + minimal state
  to `.jarvis/sessions/<ts>.jsonl`; `/sessions`, `/resume [id]`, `--continue`.
  FRIDAY already persists chats; JARVIS should match.
- **Deterministic guards over prompt advice** (UPGRADE_PLAN.md D13): destructive
  edit refusal, glob/dotted-name resolution, path hints — each removes a failure
  mode a prompt line failed to fix. Continue this pattern for SSRF (already
  ported to JARVIS `read_webpage`, `JARVIS_ALLOW_LOCAL_WEB=1` opt-out) and for
  file-evidence claims.
- **Fail loud, stop early** (optimization doctrine #7): add a per-turn token
  budget hard stop and surface `eval_duration`/`prompt_eval_count` to the user
  (`/tokens` already shows real vs estimated).

- **Finding:** Reliability is strong on permissions/transactions/verification;
  weaker on session resume, GPU-health detection, and stall detection.
- **Confidence:** High (direct code reading + UPGRADE_PLAN.md risk register R1–R7).

---

## 6. What should remain simple rather than abstracted

This is the project's core philosophy (`AGENTS.md`: "Stdlib first... no
frameworks, no config language, no package tree"; JARVIS optimization doctrine:
"Deterministic CPU work first," "simplicity beats scaffold complexity").

- **Single-file agents:** Do not split `FRIDAY.py`/`JARVIS.py` into a package.
  Extract only leaf modules that import stdlib + `guard` (+`docs`) and never
  import the agent (`MODULARIZATION.md` layer rule). The only justified leaf
  today (~80 pure comparison helpers) fails the "worth it" test unless JARVIS
  needs the same loop guards.
- **No vector RAG / embeddings:** JARVIS UPGRADE_PLAN.md non-goals — the ranked
  repo map (personalized PageRank, pure Python, mtime cache) covers the same need
  without VRAM. FRIDAY's `docs.py` FTS5 index is already sufficient.
- **No speculative decoding, no context beyond native max** (32K for the 7B;
  RoPE extrapolation degrades quality). `qwen35-4b-text` at 49K is a FRIDAY
  fallback, not a target.
- **No browser automation / vision / multi-user / cloud sync for JARVIS**
  (non-goals). FRIDAY keeps vision (`can_see_images`, `read_image`) and TTS/STT
  as optional, degraded-cleanly features.
- **No MCP before it is measured** (JARVIS D6): advertise names only, fetch
  schema on first use, hard allowlist cap; deferred to Phase 4.
- **No speculative model routing:** hard-code `MODEL` per agent with a documented
  fallback chain; per-request `num_ctx` override; no runtime router that could
  silently switch models mid-task.

- **Finding:** The "simple first" rule is already the governing constraint and
  should remain so; every abstraction proposed in this report is additive and
  gated on a measured win.
- **Confidence:** High (stated in `AGENTS.md`, `UPGRADE_PLAN.md` D9/D10, and the
  optimization doctrine).

---

## 7. Which improvements are realistic on our hardware

| Improvement | Realistic? | Basis |
|---|---|---|
| FRIDAY 9B @ 20K, 100% GPU, ~25 tok/s | Yes — measured | `load_tensors: offloaded 33/33 layers`, `/api/ps` size_vram==size |
| JARVIS 7B @ 32K, 100% GPU, ~38 tok/s | Yes — measured | forced 29 layers, 294 MB free after load |
| FRIDAY 4B @ 32K–49K fallback | Yes — measured | ~4 GB fully on GPU, ~50 tok/s, ~52 tok/s at 49K observed |
| Running 9B + 7B concurrently | No | 5.3 + 2.5 GB > 6 GB VRAM; `NUM_PARALLEL=1` |
| Vector RAG / embeddings | No value | adds VRAM/RAM; ranked map + FTS5 suffices |
| Context beyond 32K (JARVIS) | No | native max; RoPE extrapolation degrades |
| Speculative decoding | No | draft model won't fit beside 7B at 32K on 6 GB |
| GPU health check at startup | Yes — trivial | read-only `/api/ps`, no model change |
| Evidence ledger for JARVIS | Yes — pure code | port tested FRIDAY code (~120 lines) |
| Session resume (JARVIS) | Yes — pure code | JSONL append, `.jarvis/` already used |
| Stall detector | Yes — pure code | step counter + progress tracking |
| Headless CI mode | Yes — done (JARVIS Phase 0) | `run_turn`, `--read-only`, exit codes |

- **Finding:** Every high-impact improvement is pure code or a read-only health
  check; none requires new hardware, new models, or new dependencies. The only
  hard ceiling is 6 GB VRAM (one model at a time, 9B at ≤~22K, 7B at 32K).
- **Confidence:** High (measured on this machine via `nvidia-smi` and Ollama logs).

---

## 8. Prioritized 3-stage development roadmap

### Stage 1 — Reliability foundations (0–2 weeks; pure code, no new deps)

Goal: harden what exists; no new features.

1. **GPU-residency health check** — read-only `/api/ps` `size_vram == size`
   warning at FRIDAY `--self-check` and JARVIS startup/`/model`; do not auto-switch
   models. (Addresses the observed boot-race CPU-only mode.)
2. **Port EvidenceLedger to `guard.py`** — extract FRIDAY's tested
   `EvidenceLedger`/`read_status`/`note_tool_evidence` as shared pure classes;
   wire JARVIS `read_file`/`ask_file` through `note_tool_evidence` with a per-turn
   ledger before summary/plan steps.
3. **Stall detector** — per-turn step counter; "no new file/symbol/path touched for
   N steps → nudge or stop" in both turn loops; gate on existing `turn_chars`/
   `eval_tokens` budgets.
4. **Headless CI mode for JARVIS** — `run_turn(user_text, messages)` without
   `input()`, exit code 0/1, `--read-only` (UPGRADE_PLAN.md Phase 0 `[x]`; verify
   it is truly implemented).
5. **Gate:** full suite green (`pytest -q tests`), `ruff check .` clean, evidence
   tests still pass, no new dependencies.

### Stage 2 — Context and session quality (2–4 weeks; measured)

Goal: longer, recoverable autonomous runs.

1. **JARVIS session persistence** — append messages + minimal state to
   `.jarvis/sessions/<ts>.jsonl`; `/sessions`, `/resume [id]`, `--continue`;
   version header; never auto-load a newer version (UPGRADE_PLAN.md Phase 3).
2. **Context compaction upgrade** — `/compact [focus]` + auto-compaction at ~85%
   ctx: structured digest (goal, constraints, decisions, files touched, failed
   attempts, next steps, open questions), last 2 turns verbatim, elision fallback
   (UPGRADE_PLAN.md Phase 2).
3. **Plan/Act state flag** — `/plan`/`/act`; Plan removes edit tools and
   `run_command` (UPGRADE_PLAN.md D7).
4. **Measure** — record pass/fail, tool calls, prompt/eval tokens, wall seconds
   per scorecard fixture (`jarvis/scorecard/last_run.json`); require
   "eval pass rate >= baseline" before advancing.
5. **Gate:** 30-turn session stays under 80% ctx and completes; no repeated
   identical calls; eval pass rate >= baseline.

### Stage 3 — Ecosystem and flexibility (4–8 weeks; measured, optional)

Goal: extensibility only where it pays.

1. **MCP stdio client** — JSON-RPC `initialize`/`tools/list`/`tools/call`,
   timeouts, `config.json` allowlist, `/mcp` status; advertise names only, lazy
   schema (UPGRADE_PLAN.md Phase 4, D6).
2. **Provider layer** — Ollama native + OpenAI-compatible `/v1` (LM Studio,
   llama.cpp server, OpenRouter); keep `num_gpu`/`num_ctx` Ollama-specific.
3. **Read-only git tools** — `git_diff`/`git_log`/`git_show` (no commit).
4. **Skills** — `.jarvis/skills/*.md` frontmatter; `/skill <name>`; optional
   trigger keywords (UPGRADE_PLAN.md Phase 3).
5. **Gate:** one real MCP server end to end; a second provider runs the eval
   suite without code changes; measurable win or revert (Phase 5 doctrine).

**Stage gating rule:** do not start Stage N+1 until Stage N's gate is green and
the numbers are recorded. No stage introduces a framework, config language, or
package tree.

---

## Appendix: verified defects vs hypotheses vs recommendations

### Verified defects (directly observed in source)

| # | Defect | Location | Severity |
|---|---|---|---|
| D1 | Model-selection has no GPU-residency health check; silent CPU-only mode possible after boot before driver readiness. | `friday/FRIDAY.py:84-88`, `jarvis/JARVIS.py:66-75`; observed via `/api/ps` `size_vram=0` | Medium |
| D2 | JARVIS has no evidence ledger for `read_file`/`ask_file`; can summarize unread/partial files. | `jarvis/JARVIS.py` (no `EvidenceLedger`/`note_tool_evidence`); FRIDAY has it at FRIDAY.py:1249/1453/1604 | Medium |
| D3 | No stall detector / no-progress stop in either turn loop. | `friday/FRIDAY.py` `TurnPolicy` (4922), `jarvis/JARVIS.py` loop; UPGRADE_PLAN.md Phase 2 todo | Low–Medium |
| D4 | JARVIS session resume not implemented (chats persist; sessions don't). | `jarvis/JARVIS.py` vs UPGRADE_PLAN.md Phase 3 | Low |

### Hypotheses (strongly supported, not yet verified end-to-end)

| # | Hypothesis | Basis |
|---|---|---|
| H1 | Extracting pure context-budgeting helpers (`est`, `fit_history`, `trim_tool_output`) into `guard.py` removes duplication without breaking the monkeypatch contract, provided no extracted name is patched by tests. | `tests/conftest.py` patch list; `MODULARIZATION.md` leaf rule |
| H2 | A read-only `/api/ps` GPU check prevents the observed silent ~5× slowdown without changing any model or setting. | Observed CPU-only boot race and post-restart CUDA discovery |

### Recommendations (opinion, not yet validated)

- Route FRIDAY long single-document sessions to `qwen35-4b-text` at 32K–49K
  instead of raising the 9B above 22K.
- Add per-request `num_ctx` read-back (`effective_ctx`) to JARVIS if it relies
  on the auto-fit ladder alone.
- Keep MCP and provider work deferred until Stage 3, measured against the
  scorecard baseline.

---

## Sources

- Project source: `friday/FRIDAY.py`, `friday/friday_ui.py`, `guard.py`,
  `jarvis/JARVIS.py`, `friday/docs.py`, `AGENTS.md`, `UPGRADE_PLAN.md`,
  `MODULARIZATION.md`, `tests/` (read only).
- Published evidence cited in `jarvis/UPGRADE_PLAN.md` §3 "Research sources":
  Aider repo map (`aider/repomap.py`), OpenAI Codex sandbox/apply_patch, Claude
  Code features, Cline plan/act + checkpoints, OpenHands summarizing condenser,
  SWE-agent ACI (arXiv:2405.15793), mini-SWE-agent, REALM 2026 (aclanthology
  2026.realm-1.7), "The Constraint Tax" (arXiv:2605.26128), Ollama/llama.cpp
  prompt caching discussion.
- Hardware/model measurements: `nvidia-smi`, Ollama `/api/tags`/`/api/ps`/
  `/api/show`, `llama.cpp` server log (`load_tensors`, `offloaded ... layers to
  GPU`), single short inference per model (no long benchmarks).