# Review remediation plan and findings register

Source review baseline: `aeb90f1`.
Scope: the ChatGPT review of YUKTEVA, validated against the working tree.
This file is the working checklist. Update the status column as each finding lands.

## Rules

- One review finding per commit, in the order below.
- Write the failing regression test first, then make the smallest targeted edit.
- After each fix run `python -m pytest -q tests` and `python -m ruff check .`.
- For PARTH changes, check both `PARTH/PARTH.py` and `_parth_loop` in
  `runtime/agents_backend.py`.
- Do not edit `PARTH/PARTH.py` from two agents at once.
- Keep the frozen v1 runtime wire protocol unless an explicitly approved change
  says otherwise.
- Preserve existing UI, Study and OCR behaviour. OCR uses only the active vision
  model, and no two Ollama models may run at once.
- Do not commit runtime state: `.jarvis/`, `.jarvis_backups/`, `*.log`,
  `config.json`, or `PARTH/models/`.
- No Linux/WSL setup work unless requested; the user currently runs Windows.

## Locked decisions

- **N1/N2:** add `python-docx` and `python-pptx` to `requirements.txt` and to the
  PyInstaller runtime spec. Keep graceful fallback when they are unavailable and
  cover packaging/licence behaviour in tests.
- **N15:** do not add PyMuPDF or pypdfium2. Keep pypdf, improve detection and
  user-facing messaging for unrenderable pages, and add a pluggable renderer
  hook for a future approved backend.
- **S3:** use a strict command allowlist. Only known read-only/safe commands
  auto-run; unknown, mutating, obfuscated or interpreter-eval commands require
  approval; catastrophic commands stay denied. Confirm-off auto mode will show
  more approval prompts.
- **E2:** keep the frozen v1 protocol. Stream tool-enabled assistant content
  live and keep pre-tool narration visible when a round also contains a tool
  call; strip only raw tool-call markup, and do not duplicate the final answer.
  Tests that expected pre-tool narration to be dropped will be updated.

## Status

Already implemented in the working tree before this checklist:

- `B6` — PARTH `run_command` cancels the child process tree through
  `NALA/process_runner.py` and returns explicit statuses.
- `B7` — `delete_conversation` blocks new turns, waits for an active worker and
  keeps the conversation when the worker does not stop.
- Journal low-priority items — atomic `operation_journal.compact()` and
  `turn_journal` replacement identity detection.
- `T1`/`T2` initial fixture fixes — Windows test path casing and outside-project
  symlink fixture.
- Desktop test timeout — Vitest timeout and lazy-chunk timeout headroom.

Open execution order:

## Phase 0 — remaining trust/test prerequisite (complete)

- **T3 — root permission test.** Make the journal permission test reliable when
  tests run with elevated/root permissions: mock/simulate denial or skip only for
  an explicit effective-root reason; keep the real assertion for normal users.
- **T2 follow-up — Windows escape guard.** Add a regression test that a symlink
  inside the workspace pointing outside is treated as external/protected on
  Windows, skipping only if the OS cannot create symlinks.

## Phase 1 — safety and data loss (complete)

- **S1 — text tool-call extraction.** Do not execute tool-call-shaped text from
  prose, fenced code, JSON examples or code samples; require unambiguous
  standalone syntax or native tool calls. Test PARTH and `_parth_loop`.
- **S2 — untrusted/taint persistence.** Persist provenance/taint and pending
  untrusted sources per conversation across turns and runtime restarts; clear
  only after explicit approval/review. Stop blindly resetting them at turn start.
- **N11 — StudyStore corrupt file.** Quarantine malformed study JSON instead of
  silently discarding it; keep the original file, expose a warning in runtime
  health/UI, and still load normally.
- **N12 — ConversationStore OSError/corruption.** Distinguish transient
  `OSError` from malformed JSON. Retry safe reads, do not rename or overwrite a
  store on permission/IO failure, quarantine only true corruption, keep the old
  durable file intact on failed saves, and surface a persistence warning in
  health/UI.
- **N4 — backup filename collisions.** Use collision-proof unique backup names
  with exclusive creation in both PARTH and NALA; rapid writes must preserve
  both backups.
- **S3 — strict command allowlist.** Allowlist safe read-only commands for
  automatic execution; route unknown/mutating/obfuscated/path-qualified/encoded
  and interpreter-eval commands to approval; keep catastrophic denial. Add
  bypass tests for `cmd.exe /c`, PowerShell encoded commands, `python -c`,
  `node -e`, shell chaining and pipelines.
- **S4 — all command output untrusted.** Mark/wrap output from every command
  tool as untrusted data, not only `_command_reads_content` matches, in PARTH,
  NALA and runtime paths. An injection printed by a benign-looking command must
  gate a later dangerous call.
- **S5 — Study folder enforcement.** Enforce the subject folder as a resolved
  path sandbox in backend/guard code: reject or require approval for traversal,
  symlink, UNC/outside absolute paths and writes outside the linked folder.
  Keep study cwd and regular non-study tools unchanged.
- **S6 — remote images and CSP.** Block remote `http(s)` markdown images by
  default with a safe placeholder and tighten Tauri CSP `img-src` to
  local/asset/data/blob sources. Preserve local and attachment images.

## Phase 2 — correctness (complete)

- **N5 — duplicate calls after state mutation.** Clear duplicate-call tracking
  after a successful state-mutating tool so a legitimate repeat after a
  write/edit/command is allowed; keep identical no-change reads deduped.
- **B1 — memory keyword overlap.** Filter stopwords/common tokens, normalise and
  require meaningful IDF/overlap before memory recall. Generic questions must
  not recall unrelated memories; specific keywords still match. Cover PARTH and
  runtime recall.
- **B2 — history missing.** Consider visible conversation history, persisted
  summaries and saved chat search before returning `NO_HISTORY_REPLY`; refuse
  only when history is genuinely absent. Test PARTH and `_parth_loop`.
- **N7 — exclude current chat/query.** Exclude the current conversation id and
  current user query from chat/document search and key caches by conversation.
- **B3 — explicit path/name before contents refusal.** Apply the “must read”
  refusal only when the user supplied an explicit path/name or unambiguous
  attachment; generic “summarize the document” requests are not refused.
- **N13 — watermark/scanned OCR heuristic.** Treat watermark/stamp/noise-only
  extracted text as scanned and OCR the page instead of trusting a few
  characters. Test synthetic watermark-only, text-only and mixed pages.
- **N1 — DOCX/PPTX dependencies.** Add `python-docx` and `python-pptx` to
  requirements and the PyInstaller spec with hidden imports/metadata and
  packaging tests; keep clean fallback when absent.
- **N2 — DOCX/PPTX structure.** Extract tables, headers/footers and grouped
  shapes recursively in reading order; do not drop nested content.
- **N3 — file ranges.** Support consistent offset/limit line ranges and PDF
  page / PPTX slide ranges across both agents and document tools, with boundary,
  past-end, invalid-range and full-default tests.
- **N9 — PDF tidy scope.** Tidy only PDF extraction and skip code-like content
  so source indentation, blank lines and syntax are preserved.
- **N8 — path-filtered note search.** Add optional path/folder filtering to docs
  search and apply it when a request names a path; test inclusion inside the
  path and exclusion of same-keyword notes elsewhere.
- **B4 — web-search false positives and evals.** Tighten `needs_web` so study,
  physics and CS textbook questions stay local unless current facts, explicit
  search, URLs or time-sensitive data are needed. Add should-search and
  should-not-search eval cases and run the scorecard.
- **B5 — single approval prompt.** Ensure one logical tool call produces at most
  one approval card across guard, tool-level `ask_ok` and runtime approval
  bridging in PARTH, NALA and desktop paths.
- **N6 — format-preserving overwrite inspection.** Before overwriting an
  existing file, inspect/decode through the format-preserving reader, reject
  binary files, preserve encoding/newlines, and add stale-file protection
  (`expect_sha` in PARTH as NALA has).

## Phase 3 — efficiency and quality (complete)

- **E1 — incremental per-conversation summary.** Persist a per-conversation
  summary and extend it incrementally instead of re-summarising all history
  every turn; use the conversation's `num_ctx` policy and survive reload.
- **E2 — streaming with tools.** Stream tool-enabled rounds under v1 semantics,
  strip raw tool-call markup and keep pre-tool narration visible according to the
  decision above. Cover no duplicated final answer, tool cards, cancellation and
  replay.
- **N10 — old images in history.** Do not resend every historical image in
  `agent_history`; keep the current/recent image and replace older images with
  metadata/text placeholders. Test multi-image history and current retention.
- **E3 — model context benchmark/config.** Add a repeatable local benchmark for
  actual loaded context, latency and memory across configured models on the
  target Windows machine; use results to set safe defaults/config and document
  them. Never auto-switch models or run two Ollama models at once.
- **E4 — build auto context once per turn.** Build automatic web/file/chat/memory
  context once per turn (or stable input key) in `_parth_loop` instead of each
  tool round; keep evidence ledger updates live. Test one retrieval per turn.
- **N14 — per-page OCR cache/resume.** Cache OCR per file identity, page,
  settings and active vision model; resume after failure/cancellation and
  invalidate on file change. Keep active-vision-model-only OCR and no concurrent
  models; test partial resume and invalidation.
- **N15 — PDF rendering limitation.** Keep pypdf; improve detection/message for
  pages with no extractable text or images and add a pluggable renderer hook.
  Do not bundle PyMuPDF or pypdfium2.
- **N16 — voice truncation notice.** Detect truncation in
  `plainTextForSpeech` and surface a clear notice/UI cue; cover exact-limit and
  over-limit text while preserving current behaviour below the limit.

## Phase 4 — suggestions backlog

Separate commits after the correctness phases, each with tests/evals:

1. **Validation/retry exact errors** — return structured tool-argument errors
   and retry once where safe. (done)
2. **Done requires verification** — prevent unverified “done” claims for edits
   and commands; mark uncertain outcomes explicitly. (done)
3. **Relevant tools/text** — reduce per-turn prompt/tool text while keeping the
   system prompt byte-identical inside a session; keep changing content at the
   end. (done)
4. **Shorter prompt/code enforcement** — measure with evals and tighten output
   policy without breaking prompt caching. (done)
5. **Fixed Windows helper actions** — validated helper actions for common
   operations instead of free-form shell patterns. (done)
6. **Per-turn telemetry** — timing, token usage, tool rounds and cache hits
   without logging file contents. (done)
7. **20–30 regression tasks** — add reviewed-bug scenarios to the scorecard and
   run `python NALA/scorecard/run_agent_evals.py`. (done)

## Phase 5 — user follow-up requests (added 2026-02-11, queued not started)

Requested directly by the user; implement after the phases above, one commit
each with tests:

- **U1 — keyboard zoom in/out.** Simple text zoom with the keyboard only:
  `Ctrl`+`+` zooms in and `Ctrl`+`-` zooms out (no on-screen option or settings
  entry). Apply a clamped scale to the app, persist it across restarts, and add
  `Ctrl`+`0` to reset. Desktop tests for the shortcut mapping and persistence.
  (done)
- **U2 — collapsible Study sidebar.** The Study section's subject sidebar must
  be collapsible: a toggle in the sidebar header hides/restores it (keeping the
  unit pane full-width when hidden), state persisted across visits, keyboard
  accessible with an aria label. Preserve all existing Study behaviour.
  (done)

## Validation gates

- Failing regression test first; full `python -m pytest -q tests` and
  `python -m ruff check .` after every fix commit.
- Desktop `npm run check`, `npm test` and `npm run build` for UI/CSP changes.
- Packaging tests (`tests/test_packaging.py`) for dependency/spec changes.
- Run the scorecard after B4 and the regression task backlog.
- Full local Windows validation at each phase boundary.
