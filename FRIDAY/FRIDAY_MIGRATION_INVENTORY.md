# FRIDAY migration inventory

Date: 2026-12-16
Scope: read-only inventory for a proposed move of FRIDAY from `friday/` to
`twIn Agents/FRIDAY/`, with shared infrastructure in `twIn Agents/shared/`.

> **Status: inventory only. No migration has been performed.**
> No source, test, configuration, or model file was modified. No file was moved
> or deleted. No repository mutation of any kind was run (only read-only
> inspection: file reads, ripgrep, `git status`/`git diff`/`git log`/`git grep`
> over history, plus the documented test and lint commands). No model was
> downloaded, deleted, or reconfigured. The only created file is this report.

Comparison basis: working tree vs `HEAD = d4e68b7` (`main` == `origin/main`,
no unpushed commits), i.e. the uncommitted work in progress is the "latest
implementation" compared against the original repository state.

---

## 0. Executive summary

- FRIDAY is a single-file agent (`friday/FRIDAY.py`, now **5,382 lines**, LF,
  no BOM) plus a stdlib HTTP/SSE front end (`friday_ui.py` + `chat.html`), two
  leaf helpers (`docs.py`, `stt.py`, `tts_speak.py`), voice/persona assets, and
  an `evals/` package. It imports exactly two things from outside its folder:
  `guard` (repo root) and `docs` (sibling).
- **Substantial FRIDAY work is uncommitted**: 5 source/test files modified and
  5 FRIDAY test/plan files untracked, covering modularization phases 0–4
  (debug layer, `TurnPolicy`, console split, `EvidenceLedger` + per-turn
  evidence isolation, document-selection fixes). This work exists **only in the
  working tree** and must be preserved before any relocation.
- The test baseline reproduces: **877 passed, 2 skipped** (~19–31 s);
  `ruff check .` **clean** (local ruff 0.17.6 vs pinned 0.17.7 — see §8).
- The C1–C18 reliability register is **not in this repository or its git
  history**; see §9 for the owner-directed handling. C7, C8, C12 are marked
  unresolved; C13–C18 are reported implemented by implementation reports but
  their acceptance criteria cannot be reconstructed from repository evidence.
- The single hard path break after relocation is `FRIDAY.py`'s
  `_ROOT = parents[1]; import guard` (and the mirrored logic in
  `tests/conftest.py`): it keeps working only while `guard.py` stays at the
  repo root. Moving `guard.py` to `shared/` requires a coordinated edit (§4).

---

## 1. Authoritative FRIDAY source files

### 1.1 Tracked source (the files to preserve verbatim)

| File | Size | Status | Role |
|---|---:|---|---|
| `friday/FRIDAY.py` | 214,609 B / 5,382 lines | **modified, uncommitted** | The agent: config, tools, prompt, evidence ledger, turn policy, console transport |
| `friday/friday_ui.py` | 48,872 B | **modified, uncommitted** | Browser transport: stdlib HTTP/SSE server, `/api/*`, `run_turn()` |
| `friday/chat.html` | 81,455 B | clean | The chat + voice UI served by `friday_ui.py` (`HERE / "chat.html"`) |
| `friday/docs.py` | 9,555 B | **modified, uncommitted** | SQLite FTS5 document index; leaf module, never imports `FRIDAY` |
| `friday/stt.py` | 6,572 B | clean | Local Whisper STT (`models/stt` sibling, `FRIDAY_STT_MODEL`) |
| `friday/tts_speak.py` | 7,770 B | clean | TTS: OS voice or Piper (`VOICE_DIR = <dir>/models/tts`, `FRIDAY_TTS_MODEL`) |
| `friday/start_friday_ui.bat` | 1,045 B | clean | Windows launcher; self-locating (`cd /d "%~dp0"`), runs `friday_ui.py` |
| `friday/persona.md` | 2,011 B | clean | Default persona (`PERSONA_FILE`) |
| `friday/personas/*.md` | 5 files | clean | Vibe presets: `peer`, `warm`, `copilot`, `dry`, `mentor` |
| `friday/evals/` | 24 tracked files | clean | `run_evals.py`, `live_smoke.py`, `ctx_bench.py`, `__init__.py`, gold sets (`cases.jsonl`, `docs_cases.jsonl`, `security_cases.jsonl`), `sample_docs/` (10), 7 historical `ctx_bench_*.json` result snapshots |
| `friday/MODULARIZATION.md` | 37,608 B | **untracked** | The modularization plan of record + progress log (phases 0–4). Not committed — must be committed or explicitly carried over |

### 1.2 Uncommitted changes (working tree vs `HEAD = d4e68b7`)

Diffstat: **11 files changed, 1,921 insertions(+), 396 deletions(-)** across
the repo, of which the FRIDAY-owned portion is:

| File | Change | Content of the change (from diff + plan log) |
|---|---|---|
| `friday/FRIDAY.py` | +~1,477 lines, 57 hunks | New: debug layer (`dbg`, `state_snapshot`, `debug_file`, …), `EvidenceLedger` + `read_status` + `note_tool_evidence` + `command_read_target`/`command_status`, ledger threading through `auto_file_context`/`context_message`/`stream_reply`, `TurnPolicy`, 16 `_slash_*` handlers, `_console_attachment`, `_console_tools`, `console_turn` (phases 0–4 of `MODULARIZATION.md`) |
| `friday/friday_ui.py` | ~80 lines | Shared `TurnPolicy` wiring, per-turn ledger ownership in `run_turn`, new `_extend_answer(...)` helper; API/contract unchanged |
| `friday/docs.py` | +42/−4 | New `iter_files()` (the exact file set a reindex walks) and `_under()`; link-pruning inside `reindex`/`_prune_missing` |
| `tests/test_docs.py` | +82 | New docs-index tests |
| `tests/test_friday_auto_files.py` | +115 | New auto file-context tests |
| `tests/test_friday_file_reads.py` | +13 | Additions |
| `tests/test_friday_memory.py` | +45 | Additions |
| `tests/test_friday_progress.py` | +23 | Additions (incl. tools-off repeat-guard transport test) |
| `tests/test_friday_taint.py` | +31 | Additions |

Untracked **new** FRIDAY files (must be carried over as source):

- `tests/test_friday_console.py` (38 tests) — phase-1/3 characterisation of `main()`/`handle_slash()`/`console_turn`
- `tests/test_friday_debug.py` (11 tests) — debug layer
- `tests/test_friday_evidence.py` (102 tests) — EvidenceLedger, empty-file semantics, isolation, `run_command` allowlist
- `tests/test_friday_policy.py` (16 tests) — `TurnPolicy`
- `friday/MODULARIZATION.md` — plan + progress log

Shared file with uncommitted changes that FRIDAY depends on:

- `guard.py` (+6 lines): `_command_touches_protected` now expands
  `%VAR%`/`$env:VAR`/`~` before the protected-path substring check. This is
  shared infrastructure — it is JARVIS-visible too and is listed here only as a
  dependency of FRIDAY's permission behaviour; not FRIDAY's to change.

(`jarvis/JARVIS.py`, `tests/test_jarvis_audit_fixes.py`, `jarvis/JARVIS_MIGRATION_INVENTORY.md`,
`research/` are the JARVIS owner's / Nemotron's concurrent work — out of this
report's scope, noted so the final commit strategy covers them.)

### 1.3 Runtime state and local-only files (gitignored — preserve, never commit)

| Path | Notes |
|---|---|
| `friday/.jarvis/` | **User data**: `docs.db` (5.4 MB FTS5 index), `memory.json`, `chats/` (6 saved chats), `study/` (3 study sets incl. 248 KB `notes.json`), `uploads/` (3 images), `audit.jsonl` |
| `friday/.jarvis_backups/chats/` | 6 pre-write backups of edited chats |
| `friday/config.json` | Local personalization (`user_name`, `user_note`) — read at import via `BASE_DIR / "config.json"` |
| `friday/memory.md` | Editable memory seed |
| `friday/models/tts/` | Piper voice `vits-piper-en_US-amy-medium` + espeak data + `lexicon-en-us.txt` (gitignored by `models/`, `*.onnx`) |
| `friday/models/stt/` | (per README) pre-downloaded faster-whisper model, if present |
| `friday/evals/ctx_bench_results.json` | Gitignored bench output |
| `friday/jarvis_log.txt` (+ rotations) | Runtime log (`LOG_FILE`); name is a pre-split leftover, not a bug. Absent in the current tree (rotated away) |

`git status` shows none of these — `.gitignore` covers them by basename
(`memory.md`, `jarvis_log.txt`, `config.json`, `.jarvis/`, `.jarvis_backups/`,
`models/`, `*.onnx`). They must survive the move as filesystem contents.

---

## 2. Complete list of FRIDAY-specific tests

Counts are from `pytest --collect-only -q tests` (total collected: **879** =
877 passed + 2 skipped). "Untracked" = exists only in the working tree.

### 2.1 FRIDAY-dedicated test files (698 tests)

| File | Tests | Untracked | Focus |
|---|---:|---|---|
| `tests/test_friday.py` | 19 | | Core agent behaviour |
| `tests/test_friday_auto_files.py` | 21 | | Automatic local file context |
| `tests/test_friday_chats.py` | 7 | | Saved-chat handling |
| `tests/test_friday_console.py` | 38 | **yes** | `main()`, `handle_slash()`, `console_turn()` characterisation |
| `tests/test_friday_context.py` | 23 | | Context assembly/fitting |
| `tests/test_friday_context_usage.py` | 10 | | Browser context-usage line |
| `tests/test_friday_debug.py` | 11 | **yes** | Debug/trace layer |
| `tests/test_friday_evidence.py` | 102 | **yes** | EvidenceLedger, empty/failed/snippet semantics, per-turn isolation, `run_command` allowlist, requested-gaps settlement |
| `tests/test_friday_file_reads.py` | 12 | | File-read wiring (browser) |
| `tests/test_friday_files.py` | 7 | | File tools |
| `tests/test_friday_history.py` | 7 | | History/compaction (browser) |
| `tests/test_friday_memory.py` | 24 | | Memory system |
| `tests/test_friday_policy.py` | 16 | **yes** | `TurnPolicy` rules, literals, gating |
| `tests/test_friday_progress.py` | 23 | | `run_turn` progress/nudge/settle transport |
| `tests/test_friday_shell.py` | 8 | | Shell/command tools |
| `tests/test_friday_study.py` | 17 | | Study mode |
| `tests/test_friday_study_yield.py` | 8 | | Study yield behaviour |
| `tests/test_friday_taint.py` | 26 | | Taint/provenance through FRIDAY tools |
| `tests/test_friday_tool_labels.py` | 15 | | Tool labelling |
| `tests/test_friday_ui_chats.py` | 19 | | UI chat list operations |
| `tests/test_friday_vision.py` | 32 | | Vision/image handling |
| `tests/test_friday_web.py` | 97 | | Web fetch/SSRF/search (largest suite) |
| `tests/test_ui_confirm.py` | 9 | | Browser confirmation flow |
| `tests/test_ui_pages.py` | 34 | | Served pages/HTML contracts (uses `ROOT / "friday"`) |
| `tests/test_ui_security.py` | 10 | | Token/origin/POST security |
| `tests/test_tts.py` | 18 | | TTS engine |
| `tests/test_stt.py` | 27 | | STT engine |
| `tests/test_voice_playback.py` | 3 | | Voice playback (uses `ROOT / "friday"`) |
| `tests/test_docs.py` | 18 | | `docs.py` index behaviour |
| `tests/test_docs_retrieval.py` | 2 | | Retrieval gold set (uses `friday/evals` paths) |
| `tests/test_evals.py` | 19 | | Eval harness (1 live test skipped without `FRIDAY_LIVE=1`) |
| `tests/test_ctx_bench.py` | 16 | | Context benchmark harness |
| **Total** | **698** | | |

### 2.2 Shared/mixed tests that exercise FRIDAY (43 tests + fixtures)

| File | Tests | FRIDAY relationship |
|---|---:|---|
| `tests/conftest.py` | fixtures | Inserts `ROOT/friday` and `ROOT/jarvis` into `sys.path`; `friday` fixture redirects all data dirs to `tmp_path`, resets 6 process-wide caches, stubs `loaded_context`/`model_capabilities` |
| `tests/test_guard.py` | 12 | guard rules driven through the `friday` fixture |
| `tests/test_lazy_client.py` | 3 | Imports both agents without loading `ollama`; builds subprocess `PYTHONPATH` from **hard-coded `friday/` and `jarvis/`** |
| `tests/test_ops.py` | 6 | Log rotation/ops for FRIDAY, UI and JARVIS |
| `tests/test_provenance.py` | 8 | Taint round-trips through FRIDAY + JARVIS + UI |
| `tests/test_permission_bypass.py` | 5 | `guard.check` spy for both agents' tools |
| `tests/test_transactions.py` | 8 | Atomic writes/undo for both agents |
| `tests/test_ci_parity.py` | 1 | Copies the repo and **renames `friday`/`jarvis`** to simulate case-sensitive Ruff classification |
| **Total** | **43** | |

### 2.3 JARVIS-side tests (for completeness; 138 tests)

`test_jarvis_audit_fixes` (44, untracked), `test_jarvis_repo_map` (22),
`test_jarvis_scorecard` (11), `test_jarvis_gpu` (8), `test_jarvis_upgrades` (7),
`test_jarvis_instructions` (5), `test_discovery` (8), `test_loop` (9),
`test_fileio` (6), `test_git_safety` (5), `test_taint` (5), `test_study` (4),
`test_cross_platform` (4). **138** — matches the sibling
`jarvis/JARVIS_MIGRATION_INVENTORY.md` classification.

### 2.4 Skips (2)

1. `tests/test_evals.py:235` — `set FRIDAY_LIVE=1 to hit Ollama and /api/stt` (FRIDAY; intentional).
2. `tests/test_jarvis_audit_fixes.py:339` — `symlink/junction creation needs admin on Windows` (JARVIS; environmental).

---

## 3. Shared components FRIDAY currently depends on

| Component | Location | How FRIDAY uses it | After relocation |
|---|---|---|---|
| `guard.py` | repo root | `import guard` from `FRIDAY.py` (after `_ROOT` sys.path insert). Call sites: `guard.mark` (9), `guard.pending` (2), `guard.describe` (2), `guard.check` (1, in `call_tool` with `audit_dir=DATA_DIR`), `guard.review` (1). Risk levels, protected paths, credential denial, taint window, audit digests | **Only hard break**: if it moves to `shared/`, `_ROOT` logic must add `shared/` in FRIDAY *and* JARVIS *and* `tests/conftest.py`/`test_lazy_client.py` in the same change |
| `docs.py` | `friday/docs.py` (sibling) | `try: import docs` — FTS5 index (`connect/search/format_context/reindex/stats`, `FAST_SCAN_LIMIT=400`, `targets` table). **FRIDAY-only**: `JARVIS.py` imports only `guard` (line 62) | Moves **into** `FRIDAY/` — it is a FRIDAY leaf, not shared (despite the generic name). Candidate for `shared/` only if JARVIS later adopts it (currently does not) |
| Repo-root conventions | root | `.gitignore` (runtime/model exclusions by basename — case-sensitive names like `memory.md` still match inside `FRIDAY/`), `requirements.txt`/`requirements-dev.txt`, `ruff.toml` (`known-first-party = ["FRIDAY", "JARVIS", "guard", "friday_ui"]`), `.github/workflows/ci.yml` (compile + lint + pytest on Windows+Linux), `AGENTS.md`/`README.md` commands | Stay at root; CI compile paths and docs commands need path updates (§4) |
| Ollama server | `localhost:11434` | `_LazyClient`, `MODEL`/`NUM_CTX` per-request `num_ctx`, `/api/ps` context read-back | Unaffected by file moves |
| Python packages | `requirements.txt` | Core: `ollama>=0.4.7`, `psutil>=5.9`. Optional/degrading: `pyttsx3`, `sherpa-onnx`, `faster-whisper`+`av`, `ddgs`. Dev: `pytest==8.4.2`, `ruff==0.17.7` | Unaffected |

Not shared today (FRIDAY-local by design): `EvidenceLedger`/`read_status`/
`note_tool_evidence`, `TurnPolicy`, context-budgeting helpers. `research/RESEARCH_FINDINGS.md`
recommends eventually porting the evidence ledger and pure budgeting helpers
into `guard.py` (Stage 1/§2.2) — that is a future architecture decision, not
part of this move.

---

## 4. Dependencies and path assumptions that will break after relocation

### 4.1 Hard breaks (must be edited in the same change-set)

1. **`friday/FRIDAY.py:72-75`** — `_ROOT = Path(__file__).resolve().parents[1]`
   then `sys.path.insert` + `import guard`. After a move to `FRIDAY/FRIDAY.py`,
   `parents[1]` is still the repo root, so this **keeps working only if
   `guard.py` remains at the root**. The moment `guard.py` goes to `shared/`,
   this must become e.g. `_ROOT` + `_ROOT / "shared"`. Same pattern exists in
   `jarvis/JARVIS.py:62` — must be coordinated (both agents, same commit).
2. **`tests/conftest.py:7-11`** — `ROOT / "friday"` (and `"jarvis"`) inserted
   into `sys.path`. On Linux CI the directory name becomes `FRIDAY`; the
   literal must change. Case-insensitive Windows hides this locally — do not
   test only on Windows.
3. **`tests/test_ci_parity.py`** — copies the tree and *renames* `friday/` to
   prove Ruff import classification is OS-independent; its source/destination
   names and any `friday` literals must be updated or the test silently stops
   testing the intended condition.
4. **`tests/test_lazy_client.py:20`** — `parts = [str(ROOT / "friday"), str(ROOT / "jarvis")]`
   hard-coded for the subprocess `PYTHONPATH`.
5. **`.github/workflows/ci.yml`** — `python -m py_compile jarvis/JARVIS.py
   friday/FRIDAY.py friday/friday_ui.py friday/tts_speak.py friday/stt.py friday/docs.py`
   and `python -m compileall -q friday/evals`. Broken paths fail CI immediately
   (good), but must be updated in the same change.

### 4.2 Tests with literal `friday/` path assumptions

| Test | Literal | Breaks when |
|---|---|---|
| `tests/test_voice_playback.py:12` | `FRIDAY_DIR = ROOT / "friday"` | directory renamed |
| `tests/test_ui_pages.py:12,216-217` | `FRIDAY_DIR = ROOT / "friday"` (+ asserts `friday_ui.html`/`simple_chat.html` do **not** exist) | directory renamed |
| `tests/test_evals.py:16` | `EVALS = ROOT / "friday" / "evals"` | renamed |
| `tests/test_docs_retrieval.py:9-10` | `SAMPLE = ROOT / "friday" / "evals" / "sample_docs"`, `CASES = … "docs_cases.jsonl"` | renamed |
| `tests/test_lazy_client.py:20` | see above | renamed |
| `tests/test_ci_parity.py:33` | `shutil.copytree(ROOT, tree, ignore=…)` + rename simulation | renamed |

### 4.3 Scripts and data that self-locate correctly (no change needed)

- `friday/start_friday_ui.bat` — `cd /d "%~dp0"` then `%PY% friday_ui.py`: moves cleanly.
- `friday/friday_ui.py` — `HERE = Path(__file__).parent`, `HTML_FILE = HERE / "chat.html"`; sibling imports `FRIDAY`, `tts_speak`, `stt`: all resolve from the new folder.
- `friday/tts_speak.py` — `VOICE_DIR = <file dir>/models/tts`; `friday/stt.py` — `STT_DIR = <file dir>/models/stt`: move the `models/` folder with them.
- `friday/FRIDAY.py` — `BASE_DIR = Path(__file__).resolve().parent` for `memory.md`, `persona.md`, `personas/`, `.jarvis/`, `.jarvis_backups/`, `config.json`, `DOCS_DB`: all travel with the folder (and must travel — they are user data).
- `friday/evals/run_evals.py` / `live_smoke.py` — `parents[1]` (the agent dir) and `parents[2]` (repo root): correct as long as `evals/` stays **one level** under `FRIDAY/`.
- `docs.py` itself — caller-supplied `db_path`; production path is `FRIDAY.DATA_DIR / "docs.db"` (absolute rows inside the DB are re-pruned/reindexed by `_prune_missing` on the next scan, so an index built under the old path self-heals).

### 4.4 Documentation/comment references (cosmetic but should be updated together)

- `AGENTS.md` lines 3, 12, 16–17, 35 (`python friday/friday_ui.py`, layout list, "models under `friday/models/`").
- `README.md` ~20 references (`python friday/FRIDAY.py`, `friday/evals/…`, layout table lines 560–567, model-pull notes).
- `friday/friday_ui.py:4`, `friday/FRIDAY.py:37-38`, `friday/evals/*.py` docstrings (`python friday/…` usage lines).
- `friday/MODULARIZATION.md` — dozens of `friday/…` references (plan text; keep as historical record, do not rewrite).
- `friday/evals/cases.jsonl` — the `read-file-relative` case prompt literally says *"Show me what is inside friday/persona.md."*; after the move this prompt text no longer matches reality (the model may fail to resolve `friday/persona.md`). Treat as test-data that needs an owner decision, not a silent path edit.

### 4.5 Subtle Windows/Linux risks

- **Case-only rename `friday/` → `FRIDAY/`**: on Windows this is a no-op for
  imports (case-insensitive), so a local-only move can *look* green while
  Linux CI fails. Always run the Linux CI leg (or a case-sensitive checkout)
  before declaring the move done.
- **Namespace-package shadowing**: with `twIn Agents/` (containing directory
  `FRIDAY/`) and `twIn Agents/FRIDAY/` (containing `FRIDAY.py`) both on
  `sys.path`, `import FRIDAY` resolves to the *file* because regular modules
  beat namespace portions — but this deserves an explicit smoke test
  (`python -c "import sys; sys.path.insert(0,'FRIDAY'); import FRIDAY"`) after
  the move; it is exactly the class of change `ruff.toml`'s comment already
  warns about.
- **Ruff first-party naming** (`ruff.toml`): `FRIDAY` is already listed, so
  import order should stay stable; verify with `ruff check .` on both OSes.

---

## 5. Files that are obsolete or duplicated

| Item | Evidence | Recommendation (for the owner's decision, not executed) |
|---|---|---|
| `friday/persona.md` ≡ `friday/personas/peer.md` | Byte-identical (both 2,011 B, `Get-Content -Raw` comparison: IDENTICAL) | Not obsolete (default persona vs `peer` vibe preset serve different commands), but duplicated content: keep both, or make one the source of truth later |
| Root `config.json` ≡ `friday/config.json` | Same 70-byte content; **nothing reads the root copy** (FRIDAY reads `BASE_DIR/config.json`, JARVIS reads `jarvis/config.json`, `guard.py` reads none) | Root copy looks orphaned, but it is user data and gitignored — leave untouched (matches the JARVIS inventory's stance) |
| `friday/evals/ctx_bench_*.json` (7 files) | Tracked historical bench snapshots (`*_final`, `*_forced29`, `*_sweep`, …) | Historical measurement records referenced by README's bench narrative — keep as evidence; not runtime |
| `friday/MODULARIZATION.md` | Untracked plan-of-record with the phase 0–4 progress log | Must be committed (or explicitly moved) before migration, or the implementation history is lost |
| `research/RESEARCH_FINDINGS.md` | Untracked Nemotron architecture report | Shared documentation — belongs in the new repo's `docs/` (with the C-register, §9) |
| `friday/jarvis_log.txt` naming | `LOG_FILE = BASE_DIR / "jarvis_log.txt"` inside FRIDAY | Naming leftover from the pre-split workspace (commit `6edc395`). Cosmetic only; renaming changes runtime paths and `.gitignore` matching — do not touch during migration |
| `friday/.jarvis/` naming | FRIDAY's data dir is `.jarvis/` | Same: pre-split naming, load-bearing (tests, guard `audit_dir`, docs DB all assume it). Do not rename during migration |
| Duplicated context-budget helpers | `FRIDAY.est/msg_tokens/_elided_note/fit_history/trim_tool_output` vs `JARVIS.est/msg_tokens/fit_history`; `fit_history` docstring: *"Mirrors JARVIS.fit_history by hand because the two files must stay independent"* | Intentional duplication (single-file doctrine). De-dup into `shared/` only as a later, measured step per `research/RESEARCH_FINDINGS.md` §2.2 |
| Turn policy duplication | Historically duplicated verbatim between `main()` and `run_turn` (finding F2) — **already fixed** by the uncommitted `TurnPolicy` work | Preserve the uncommitted fix; it is the most drift-prone duplication that existed |
| Evidence ledger absent from JARVIS | `EvidenceLedger` exists only in `FRIDAY.py` (research defect D2) | FRIDAY keeps its ledger; porting to `shared/` is Stage-1 future work, not migration scope |

---

## 6. Exact recommended destination paths under `FRIDAY/`

Target layout (assuming the canonical repo is `twIn Agents/`):

```
twIn Agents/
├── FRIDAY/                          # everything currently in friday/
│   ├── FRIDAY.py                    # ← friday/FRIDAY.py            (single-file agent)
│   ├── friday_ui.py                 # ← friday/friday_ui.py         (browser transport)
│   ├── chat.html                    # ← friday/chat.html
│   ├── docs.py                      # ← friday/docs.py              (FRIDAY-local leaf; NOT shared/)
│   ├── stt.py                       # ← friday/stt.py
│   ├── tts_speak.py                 # ← friday/tts_speak.py
│   ├── start_friday_ui.bat          # ← friday/start_friday_ui.bat
│   ├── persona.md                   # ← friday/persona.md
│   ├── personas/                    # ← friday/personas/            (5 presets)
│   ├── evals/                       # ← friday/evals/               (keep one level deep: parents[1]/[2] logic)
│   │   ├── run_evals.py, live_smoke.py, ctx_bench.py, __init__.py
│   │   ├── cases.jsonl, docs_cases.jsonl, security_cases.jsonl
│   │   ├── sample_docs/             (10 files)
│   │   └── ctx_bench_*.json         (7 tracked snapshots; ctx_bench_results.json stays gitignored)
│   ├── MODULARIZATION.md            # ← friday/MODULARIZATION.md    (commit it first)
│   ├── FRIDAY_MIGRATION_INVENTORY.md# ← this report (new)
│   │
│   ├── config.json                  # gitignored user data — move as-is
│   ├── memory.md                    # gitignored runtime — move as-is
│   ├── jarvis_log.txt*              # gitignored runtime (if present) — move as-is
│   ├── .jarvis/                     # gitignored user data (docs.db, memory.json, chats/, study/, uploads/, audit.jsonl) — move as-is
│   ├── .jarvis_backups/             # gitignored backups — move as-is
│   └── models/                      # gitignored weights (tts/, stt/) — move as-is
│
├── shared/                          # only when the architecture change is approved
│   └── guard.py                     # ← guard.py   (requires the coordinated §4.1 edits)
├── docs/                            # restored reliability register + research reports (§9)
│   ├── (C1–C18 register, owner-supplied)
│   └── RESEARCH_FINDINGS.md         # ← research/RESEARCH_FINDINGS.md
│
├── tests/                           # RECOMMENDED: stay at the repo root (unchanged)
│   ├── conftest.py                  # update ROOT/"friday" → ROOT/"FRIDAY" (+ shared/ path if guard moves)
│   ├── (all 53 test files as-is, paths updated per §4)
│   └── …
├── AGENTS.md, README.md, ruff.toml, requirements.txt, requirements-dev.txt,
├── .github/workflows/ci.yml, .gitignore, LICENSE, config.json (root, leave untouched)
└── jarvis/ → JARVIS/                # JARVIS owner's parallel move
```

**Tests — recommendation: keep `tests/` at the repo root.** Rationale: the
suite is one shared harness (`conftest.py` imports *both* agents and provides
both fixtures), 43 tests are mixed FRIDAY/JARVIS, pytest conftest scoping means
a `FRIDAY/tests/` folder would need its own harness or a root conftest anyway,
and the sibling JARVIS inventory keeps the root-suite model. If the owner
nevertheless wants FRIDAY's dedicated tests under `FRIDAY/`, the exact
destination would be `FRIDAY/tests/<same filenames>` with a dedicated conftest
that replicates the path inserts and the `friday` fixture — that is a
follow-up change with its own test gate, not part of the relocation itself.

**Docs note:** `docs.py` stays in `FRIDAY/` (JARVIS does not import it).
`shared/` receives `guard.py` only, until the evidence-ledger/budgeting
extractions are separately approved.

---

## 7. Risks and required migration tests

### 7.1 Risks (ordered)

| # | Risk | Severity | Mitigation |
|---|---|---|---|
| R1 | **Uncommitted work is the latest implementation.** Phases 0–4 + evidence work exist only in the working tree; a careless move/checkout can destroy them | **High** | Owner commits (or explicitly backs up) the working tree *before* any relocation; the 4 untracked FRIDAY test files and `MODULARIZATION.md` must be included |
| R2 | `import guard` breaks when `guard.py` moves to `shared/` (FRIDAY + JARVIS + tests simultaneously) | **High** | Single coordinated change-set; `test_lazy_client` + a direct import smoke test as the gate |
| R3 | Linux CI fails on case-only `friday` → `FRIDAY` renames that Windows hides | **High** | Run the Windows **and** Linux CI legs before declaring done (`test_ci_parity` exists precisely for this) |
| R4 | Monkeypatch contract: 47 module attributes are patched on `F` by the suite; any file split during the move silently disables patches and sends unit tests to the real network/Ollama | **High** | Move files **without splitting or renaming** `FRIDAY.py` internals; `MODULARIZATION.md` §4/§5.4 is the contract |
| R5 | Prompt-prefix byte identity (Ollama prefix cache) disturbed by incidental edits during the move | Medium | `test_system_prompt_is_identical_between_turns` must stay green; no "cleanup" edits in the same commit as the move |
| R6 | Loss of gitignored user data (`.jarvis/` 6 chats + study notes + uploads + `docs.db`, `models/tts` voice, `config.json`, `memory.md`) | **High** | Filesystem move of the whole folder, not a `git mv` of tracked files only; post-move presence check listed in §7.2 |
| R7 | `tests/test_ci_parity.py` rename simulation and hard-coded `friday/` literals in 6 test files (§4.2) | Medium | Update literals in the same change; full suite as gate |
| R8 | `evals/cases.jsonl` prompt text references `friday/persona.md` (§4.4) | Low | Owner decision: update the gold-set prompt or accept a changed expectation; `test_evals` must be re-run |
| R9 | Ruff first-party classification / namespace-package shadowing of `FRIDAY` (§4.5) | Medium | `ruff check .` + `import FRIDAY` smoke test on both OSes |
| R10 | Newline/encoding drift (project mandates LF, no BOM; Windows CRLF autocrlf warnings already appear on `git diff`) | Low | Verify `FRIDAY.py` still LF/no-BOM after any tool touches it; `test_cross_platform`/fileio tests cover content handling |
| R11 | The authoritative C1–C18 reliability register is missing from the repo (§9) | **High (process)** | Restore it into `docs/` before the new baseline is declared complete |

### 7.2 Required migration tests (gate checklist, in order)

1. **Pre-move baseline (already reproduced):** `python -m pytest -q tests` →
   877 passed, 2 skipped; `python -m ruff check .` → clean (§8).
2. **Post-move full suite, both OSes:** same commands on Windows *and* the
   Linux CI leg; both must be green with the updated §4 literals.
3. **Compile gate (updated CI paths):** `python -m py_compile FRIDAY/FRIDAY.py
   FRIDAY/friday_ui.py FRIDAY/tts_speak.py FRIDAY/stt.py FRIDAY/docs.py` and
   `python -m compileall -q FRIDAY/evals`.
4. **Import smoke:** `python -c "import sys; sys.path.insert(0,'FRIDAY');
   import FRIDAY, friday_ui"` from the repo root; plus
   `python -m pytest -q tests/test_lazy_client.py` (subprocess PYTHONPATH).
5. **Evidence gate (highest-value FRIDAY suite):** `python -m pytest -q
   tests/test_friday_evidence.py` (102 cases: empty-file → `failed`/"no text
   returned", snippet/full ranking, per-turn isolation, requested-gaps).
6. **Policy/console gates:** `tests/test_friday_policy.py` (16),
   `tests/test_friday_console.py` (38), `tests/test_friday_progress.py` (23),
   `tests/test_friday_ui_chats.py` (19).
7. **Context gate:** `tests/test_friday_context.py` + `tests/test_friday_context_usage.py`
   + `tests/test_ctx_bench.py` (fit_history newest-tool-output protection,
   `effective_ctx`).
8. **Docs gate:** `tests/test_docs.py` + `tests/test_docs_retrieval.py`
   (FTS5 index, sample-doc paths under `FRIDAY/evals/`).
9. **UI/security gate:** `tests/test_ui_pages.py` (literal `ROOT / "friday"`
   paths), `tests/test_ui_security.py`, `tests/test_ui_confirm.py`,
   `tests/test_friday_web.py` (97 SSRF cases).
10. **Parity gate:** `tests/test_ci_parity.py` (rename simulation) after its
    literals are updated.
11. **Runtime smoke (manual, read-only):** `python FRIDAY/FRIDAY.py
    --self-check` (model, folders, tools, permissions); start
    `FRIDAY/start_friday_ui.bat` → `/api/state`, `/api/models`, one streamed
    turn, one `/docs` stats view.
12. **User-data presence check:** `.jarvis/` (docs.db, memory.json, chats,
    study, uploads, audit.jsonl), `.jarvis_backups/`, `models/tts/`,
    `config.json`, `memory.md` all present under `FRIDAY/` after the move.
13. **C-register restoration (§9)** before the new baseline is declared.

---

## 8. Current test and Ruff baseline (reproduced)

Run on 2026-12-16, from the repo root, working tree as described in §1.2.

| Command | Result |
|---|---|
| `python -m pytest -q tests` | **877 passed, 2 skipped** — 30.88 s (first run), 18.96 s (re-run with `-rs`) |
| Skips | `test_evals.py:235` (needs `FRIDAY_LIVE=1`); `test_jarvis_audit_fixes.py:339` (symlink needs admin on Windows) |
| `python -m ruff check .` | **All checks passed** (exit 0) |
| `python -m ruff --version` | `ruff 0.17.6` locally — `requirements-dev.txt` pins **0.17.7**; CI installs the pin. Lint result is clean on 0.17.6, but note the local/CI version skew (the requirements file itself warns that an unpinned/mismatched Ruff hid Linux-only failures before) |

Historical baselines recorded in `friday/MODULARIZATION.md` (same working
tree, earlier checkpoints): 651 passed → 686 (phase 1) → 714 (phase 2) → 717
(phase 3) → 805 (phase 4) → **877 today** — i.e. tests have been added since
the last logged gate, and the current tree is the most-tested state.

Environment assumptions of the baseline: Python 3.10+ (CI: 3.12), `FRIDAY_NO_TTS=1`
set by `conftest.py`, Ollama reachable for the one skipped-live test only.

---

## 9. C1–C18 reliability register — status (owner-directed handling)

Per the owner's instruction (2026-12-16), recorded exactly as directed:

1. **The original C1–C18 definitions are unavailable in this repository.**
   They were searched for in the working tree (including ignored and hidden
   files) and across **all git history and all branches** (`git grep` over
   `git rev-list --all`): no `C7`, `C8`, `C12`, or `C10`–`C18` register exists
   anywhere in the repository. The register is maintained outside the repo and
   the owner will supply the original definitions separately.
2. **C13–C18:** the latest implementation reports and previous audit summaries
   identify C13–C18 as **implemented** (consistent with the completed phases
   logged in `MODULARIZATION.md` — evidence ledger, per-turn isolation,
   console/browser policy unification, document-selection fixes, debug layer).
   However, **their exact original acceptance criteria cannot be independently
   reconstructed from repository evidence alone**; implementation status rests
   on those summaries, not on verifiable criteria in-repo.
3. **C7, C8, C12: unresolved**, pending restoration of their original
   definitions. They must not be treated as closed.
4. **Related in-repo registers, listed separately and NOT equivalent to the
   C-findings** (documentation only, per instruction — do not be reinterpreted
   as substitutes): `research/RESEARCH_FINDINGS.md` (defects D1–D4,
   hypotheses H1–H2), `friday/MODULARIZATION.md` (coupling findings F1–F6 plus
   phase progress log), `jarvis/UPGRADE_PLAN.md` (risks R1–R7, decisions
   D1–D13).
5. **The C-list must not be claimed fully closed or verified** from identifiers
   and summaries alone.
6. **Migration risk (process, High):** the authoritative reliability register
   must be restored into the new repository's `docs/` **before the new
   baseline is declared complete**. Item R11 in §7.1 and step 13 in §7.2 track
   this.

---

## 10. FRIDAY model configuration (inventory sub-task)

### 10.1 What is configured

| Item | Value | Where |
|---|---|---|
| Primary model | **`qwen3.5-9b-text`** (`qwen3.5-9b-text:latest`, Q4_K_M, 5.29 GB) | `FRIDAY.py:84` `MODEL = "qwen3.5-9b-text"`; seeded into `state["model"]` at line 128 |
| Context | `NUM_CTX = 20480` (measured: 100% GPU, 29.3 tok/s gen, 5/5 needle; 24K collapses prefill — comment at lines 85-88) | `FRIDAY.py:85` |
| Keep-alive | `KEEP_ALIVE = "5m"` | `FRIDAY.py:89` |
| Fallback (documented) | **Qwen 3.5 4B** — two installed candidates, ambiguity noted below | README line 79; `research/RESEARCH_FINDINGS.md` §3.1 |
| Client | `_LazyClient("http://localhost:11434")` — `ollama` imported on first request | `FRIDAY.py:134-151` |

Config files (`config.json` at root and `friday/config.json`) contain **no
model settings** — only `user_name`/`user_note` personalization. Model
selection is code constants + runtime state, not configuration files.

### 10.2 Availability (read-only `GET /api/tags`, no changes made)

| Model | Size | Present |
|---|---:|---|
| `qwen3.5-9b-text:latest` (primary) | 5.29 GB | **Yes** (modified 2026-12-13) |
| `qwen35-4b-text:latest` (candidate fallback A) | 2.47 GB | **Yes** (modified 2026-12-07) |
| `qwen3.5:4b` (candidate fallback B, vision-capable) | 3.10 GB | **Yes** (modified 2026-12-04) |
| `qwen2.5-coder:7b` (JARVIS primary) | 4.36 GB | Yes |
| `ornith-1.5-9b-text:latest` | 5.38 GB | Yes — **newly appeared 2026-12-16**, not referenced anywhere in FRIDAY source; outside this inventory's scope, noted for awareness |

**Both target models are available.** Note the fallback ambiguity: README
(`ollama pull` guidance, line 79) calls **`qwen3.5:4b`** "the lighter
fallback", while `research/RESEARCH_FINDINGS.md` §3.1/§3.2 designates
**`qwen35-4b-text`** as FRIDAY's fallback (32K–49K long-document routing).
Both are installed, so either can be selected; the owner should confirm which
one is canonical for the new architecture.

### 10.3 How fallback selection works: **manual only — there is no automatic fallback**

- **Console:** `/model <name>` → `_slash_model()` sets `state["model"]`
  directly (`FRIDAY.py:5091-5094`); no validation that the model is installed.
- **Browser:** `POST /api/model` → validates the name against
  `F.list_models()` and rejects with `400 "that model is not installed"`
  before setting `state["model"]` and resetting `think_ok`
  (`friday_ui.py:958-968`); `GET /api/models` powers the picker in
  `chat.html` (`modelBtn`, `/api/models`, `/api/model` calls at lines 960-981).
- **Automatic fallback: none.** The only automatic retries in the model path
  are *thinking-mode* retries, not model switches: `chat_once`
  (`FRIDAY.py:4646-4659`), `chat_stream` (4672-4683) and `stream_reply`
  (4857-4861) retry once with `think=False` when the error message mentions
  "think"; otherwise the exception propagates to the transport's error
  reporting. There is no code path that substitutes the 4B (or any model) when
  the 9B fails, times out, or loads CPU-only.
- **Startup behaviour is warn-only:** `friday_ui.startup_report()`
  (`friday_ui.py:1118-1129`) prints `[ollama] not reachable…` or
  `[ollama] model X is not installed: ollama pull X` and continues serving —
  it never switches models.
- **Related read-only machinery (no switching):** `list_models()` (installed
  models for pickers), `model_capabilities()` (per-model capability gating of
  vision claims), `loaded_context()`/`effective_ctx()` (never plan above the
  window Ollama actually allocated), `unload_model()`.
- `research/RESEARCH_FINDINGS.md` §3.2 explicitly lists "no automatic
  fallback when a model loads onto CPU" as a current gap, and recommends
  *against* silent model switching (the agent acts, then reports; never
  silently change the person's tool).

**Conclusion for the target assignment (Primary 9B / Fallback 4B):** the
primary is hard-wired and present; the fallback exists on disk but is reached
**only by a manual `/model` or UI model-picker action** — there is no
automatic failover to detect and preserve during migration, and none should be
introduced as part of the move.

---

## 11. Approval gate

This report is inventory only. Per instruction, **implementation waits for
(a) the owner's approval of this inventory and (b) Nemotron's architecture
plan.** No file was modified, moved, or deleted; no Git operation beyond
read-only inspection was performed; no model or configuration was changed.
