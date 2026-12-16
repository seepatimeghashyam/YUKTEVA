---
title: JARVIS agent upgrade plan
status: planned
created: 2026-12-10
updated: 2026-12-10
owner: user
repo: C:\Users\seepa\Desktop\twIn Agents
target: jarvis/JARVIS.py (single file, stdlib first)
hardware: RTX 4050 Laptop 6 GB VRAM, qwen2.5-coder:7b, 32768 ctx, q8_0 KV, forced 29 layers
read_me_first: true
---

# JARVIS agent upgrade plan

## How to use this file

This is the durable record of the research and the agreed plan. Read this
first when resuming work. Update the **Progress** and **Decision log** sections
as work lands; do not rewrite history, append.

Rules that still apply (from `AGENTS.md`):

- Stdlib first. Optional features must degrade cleanly when the package is missing.
- Keep the stable prompt prefix byte-identical; per-turn state goes at the end.
- Preserve newline style and encoding on edits; reject binary files.
- Web/external content is untrusted and can never trigger `run_command` or an edit.
- Match the surrounding style. No frameworks, no config language, no package tree.
- Never commit `.jarvis/`, `.jarvis_backups/`, `*.log`, `config.json`, model weights.

## Current state (verify before starting)

Two things are true at the moment this plan was written:

1. **The VRAM/context work is done and measured.** 32K at 100% GPU, ~38 tok/s,
   5/5 needle depths. Do not reopen it unless new measurements say otherwise.
2. **There are uncommitted edits already in the working tree** from before the
   research pause:
   - `jarvis/JARVIS.py`: `CTX_STEP`/`CTX_FLOOR`, `ctx_ladder()`, `_probe_ctx()`,
     step-down `ensure_gpu_plan()`, `SUB_CTX` removed, `_rg_search()` with rg-first
     `search_code()`, `type_check()` + `typecheck` tool + `/types`.
   - `tests/test_jarvis_gpu.py`: ladder and step-down tests.
   - `tests/test_jarvis_upgrades.py`: new search/typecheck tests.
   - `README.md`: `/types`, tool list, fallback paragraph.
   - `AGENTS.md`: root project instructions (untracked).

   **Phase 0 starts by running the suite and committing this**, because the
   plan below builds on top of it.

Known gap that is not a bug: `project_map()` walks files in `os.walk` order and
truncates at a char budget, so on a large repo the map shows the alphabetically
first files, not the relevant ones. This is the core of Phase 1.

## Goal

Make JARVIS a top-tier *local* coding agent for a 6 GB GPU and a 7B model:
maximize useful work per token, not tokens per second.

## Non-goals

- OS-level sandbox (Seatbelt/Landlock/MXC). Windows cost is high, coding quality
  gain is ~zero. Use a command policy + workspace boundary instead.
- Vector RAG / embeddings. The ranked repo map covers the same need without VRAM.
- Speculative decoding. A draft model does not fit next to a 7B at 32K on 6 GB.
- Browser automation, screenshots, vision for JARVIS.
- Plugin marketplace, multi-user server, cloud sync.
- Context beyond 32768 (native max; RoPE extrapolation degrades quality).

## Research sources

Read these before disputing a decision; they are the evidence base.

- Aider repo map implementation (`aider/repomap.py`): tree-sitter tags -> file
  graph -> personalized PageRank -> binary-searched token budget. Default ~1K
  map tokens, expands when no files are in chat. Symbol multipliers: mentioned
  ident x10, snake/kebab/camel len>=8 x10, leading underscore x0.1, >5 definers
  x0.1; references counted as sqrt(count); chat files x50.
  https://github.com/Aider-AI/aider/blob/main/aider/repomap.py
- OpenAI Codex `apply_patch` V4A grammar and `assess_patch_safety()`; AGENTS.md
  discovery/merge; sandbox vs approval policy; `codex exec`.
  https://learn.chatgpt.com/docs/non-interactive-mode
  https://github.com/openai/codex/blob/main/docs/sandbox.md
- Claude Code features overview: CLAUDE.md, skills (progressive disclosure),
  subagents (isolated context, summary back), hooks (deterministic), checkpoints
  + `/rewind`, `/compact [focus]`, plan mode, permissions.
  https://code.claude.com/docs/en/features-overview
  https://code.claude.com/docs/en/context-window
- Cline: Plan/Act modes with history carryover; checkpoints in a shadow git repo
  with 3 restore options; granular auto-approve; `.clinerules`; `/smol`.
  https://docs.cline.bot/core-workflows/plan-and-act
  https://docs.cline.bot/features/auto-approve
- OpenHands SDK condenser: `LLMSummarizingCondenser` keeps first N + last M
  events, summarizes the middle; skills with keyword/path triggers.
  https://docs.openhands.dev/sdk/guides/context-condenser
  https://docs.openhands.dev/overview/skills
- SWE-agent ACI paper: 100-line file window optimal (30 lines and full file both
  worse); linter integrated into edit, invalid edits discarded; search capped at
  50 results with "be more specific" guidance; old observations collapsed.
  https://arxiv.org/abs/2405.15793
- mini-SWE-agent: ~100-line agent, bash only, >74% SWE-bench verified; linear
  history; simplicity beats scaffold complexity on SWE-bench Pro (44.0% vs 41.3%).
  https://github.com/SWE-agent/mini-swe-agent
- REALM 2026 "Measuring the Serving Stack...": native tool calling alone was weak
  for several Qwen sizes; adding an explicit text tool hint while keeping the
  native channel roughly doubled protocol fidelity; constrained decoding removes
  parse failures but can cause non-termination (600-900 turn loops).
  https://aclanthology.org/2026.realm-1.7.pdf
- "The Constraint Tax" 2026: hard schemas raise validity 61.5% -> 100% but lower
  answer accuracy 19.7% -> 11.0%; "reason free, constrain late".
  https://arxiv.org/abs/2605.26128
- Ollama/llama.cpp prompt caching: prefix-only reuse, `keep_alive` keeps the
  cache alive, a changing early token invalidates everything after it,
  `--cache-reuse` is not exposed by Ollama.
  https://github.com/ggml-org/llama.cpp/discussions/13606

## Decisions (ADR-style, append-only)

- **D1. Extend JARVIS; do not migrate to Aider/Cline/OpenHands.** The verification
  loop and CPU-first design are already better suited to a 7B than generic scaffolds.
- **D2. Keep the single-file architecture.** Phases add ~150-300 lines each; split
  only if a file passes ~5K lines or a section becomes unreadable.
- **D3. Line-range multi-edit, not V4A patches.** A 7B copies line ranges from
  `read_file` more reliably than patch context. `edit_many` is atomic and
  validates every hunk before writing.
- **D4. Rank the map with personalized PageRank, in pure Python.** No networkx
  dependency. Cache the index by mtime in `.jarvis/index.json`.
- **D5. Compaction is summarization with an elision fallback.** Keep the last two
  turns verbatim; summarize the middle with a fixed template. Never let a failed
  summary block a turn.
- **D6. MCP is deferred and schema-lazy.** Advertise names only; fetch a schema on
  first use; cap the allowlist. A 7B with 20 extra schemas gets worse, not better.
- **D7. Plan/Act is a state flag, not a second agent.** Same history, edit and
  command tools removed in Plan.
- **D8. Prompt cache: keep the trailing volatile block small.** It is re-prefilled
  every turn by design (history extends after it). Measure with
  `prompt_eval_count`; trim the block rather than moving it into history.
- **D9. No new dependency without a measured win.** `rg` and `pyright`/`mypy` are
  optional executables, not imports; both must degrade cleanly.
- **D10. Every phase ends with the eval suite and the full pytest run green.**
  A feature that cannot show a number does not ship.

## Feature matrix (snapshot at plan time)

| Capability | Reference | JARVIS today | Verdict |
|---|---|---|---|
| Repo localization | Aider PageRank map | flat walk-order map, 3.5K chars | BUILD (P1) |
| Multi-hunk / multi-file edit | Codex apply_patch, Claude MultiEdit | one hunk per call | BUILD (P1), line-range form |
| Symbol definition/references | Claude LSP | AST outline only | BUILD (P1) from index, defer LSP |
| Search | all | `rg --json` + Python fallback | KEEP, cap 40-50 hits |
| Verification loop | SWE-agent lint guardrail | syntax + ruff + pytest + lessons | KEEP, strongest feature |
| Plan/todo | TodoWrite, Cline modes | `plan_set` / `plan_done` | EXTEND with Plan/Act (P2) |
| Context compression | OpenHands condenser, `/compact` | elide old output, drop oldest turns | UPGRADE (P2) |
| Subagent isolation | Claude `Agent` | `ask_file` | EXTEND to `ask_project` (P2) |
| Extensibility | skills, MCP, hooks | project instructions only | BUILD skills (P3), MCP (P4) |
| Checkpoints | Cline 3-way, Claude rewind | per-file undo | EXTEND `/rewind` (P3) |
| Headless / CI | `codex exec`, `claude -p` | none | BUILD (P0, also enables evals) |
| Session resume | all | none | BUILD (P3) |
| Permissions | Codex sandbox+approval, Cline auto-approve | confirm + taint | PARTIAL: command policy (P3) |
| Provider flexibility | all | Ollama only | BUILD (P4) |

## Optimization doctrine

1. Token economy beats tok/s. At ~38 tok/s, removing 3K prompt tokens is worth
   more than any kernel tweak. Measure `prompt_eval_count`.
2. Every tool call must be composite: `edit_many` > N edits; ranked map > 5
   `outline` calls; `ask_file` > reading a whole file.
3. Deterministic CPU work first: ranking, symbols, search, diff, lint, tests.
4. Cap everything: 90-120 line reads, 40-50 search hits, 3.5K chars/tool result,
   14 steps, 3 retries, 8 errors/turn.
5. Stable prefix, small volatile tail (`D8`).
6. One linear history; only elide old observations.
7. Fail loud, stop early: add a stall detector and a per-turn token budget.
8. Measure with task fixtures, not microbenchmarks.

## Phases

Checkboxes are the source of truth for progress. `[ ]` todo, `[~]` in progress,
`[x]` done.

### Phase 0 - Stabilize and instrument (0.5-1 day)

- [x] Run `python -m pytest -q tests` and `python -m ruff check jarvis tests`;
      fix failures in the uncommitted work.
- [x] Commit the context ladder + `rg` search + `typecheck` checkpoint.
- [x] Refactor `main()` so one turn is callable without `input()`:
      `run_turn(user_text, messages) -> final_text`; keep the interactive loop
      as a thin wrapper.
- [x] CLI flags: `-p/--print <task>`, `--json`, `--max-steps N`, `--read-only`,
      `--root <path>`, `--model`, `--ctx`. Non-interactive exit code 0/1.
- [x] `jarvis/scorecard/` with 6 fixtures under `jarvis/scorecard/fixtures/`
      (named scorecard, not evals: `jarvis/evals/__init__.py` shadowed
      `friday/evals` on `sys.path` and broke test collection):
      locate symbol, fix failing test, implement stub, rename across files,
      refactor one function, explain module. Run in temp copies.
- [x] Record metrics per fixture: pass/fail, tool calls, prompt tokens, eval
      tokens, wall seconds. Write `jarvis/scorecard/last_run.json`.
- [x] `/tokens` shows real vs estimated prompt tokens, ctx %, prefill/decode
      split when available. (Already present; kept.)
- [ ] Fill the baseline table below.

**Gate:** suite green, baseline committed, `-p` works end to end.

### Phase 1 - Localization + fewer round trips (1.5-2 days, highest impact)

- [x] `repo_index()`: AST defs/refs for `.py` (ast.Name/Attribute loads,
      builtins excluded), regex declarations for other languages. Cache in
      `.jarvis/index.json` keyed by `(path, mtime_ns, size)`; cap files.
- [x] `project_map(query=None, path=".", budget=None)`: personalized PageRank
      over the file graph, seeds = identifiers/paths in the user message +
      recently edited files. Emit signatures/lines, not just names.
      Default budget 1800 with a query, 3500 without. Cold build ~12 ms on the
      scorecard project, warm ~28 ms.
- [x] `find_definition(name)` and `find_references(name)` on the same index,
      exposed as one `symbol(name, mode=definition|references)` tool.
- [x] `edit_many(edits=[{path,start,end,new,old?}])`: validate all hunks against
      in-memory text first (range, optional `old` anchor, overlap), apply
      bottom-up per file, syntax-check every result, snapshot once, one combined
      diff. All-or-nothing.
- [x] `replace_all(path, old, new)`: flat rename primitive for a 7B; accepts a
      glob (`**/*.py`) and only touches files that contain `old`. Reads dotted
      names (`Item.price`) as the bare name when the dotted form is absent.
- [x] Refuse destructive edits: an edit that would erase most of a file
      (>=12 non-empty lines, <40% kept or <35% of lines shared) is rejected with
      a pointer to `write_file`. Caught a real file-wipe during scoring.
- [x] Wire new tools into `DISPATCH`, tool schema, `EDIT_TOOLS`, `_EDIT_NAMES`,
      auto-actions, and the system prompt.
- [x] Tests: ranking order on a synthetic repo; cache invalidation; `edit_many`
      atomicity (one bad hunk leaves the tree unchanged); anchor mismatch;
      CRLF preservation; `replace_all` glob/dotted/destructive cases.

**Gate:** localization fixture solved in <=2 tool calls; cross-file rename in one
edit call; warm map build < 400 ms; eval tokens/turns not worse than baseline.

### Phase 2 - Context and loop quality (1 day)

- [ ] `/compact [focus]` + auto-compaction at ~85% of ctx: structured digest
      (goal, constraints, decisions, files touched + why, failed attempts, next
      steps, open questions), last 2 turns verbatim, elision fallback.
- [ ] Plan/Act state: `/plan`, `/act`; Plan removes `EDIT_TOOLS` and
      `run_command`; system prompt says propose and call `plan_set`.
- [ ] Tool-call hint block in the system prompt: prefer the native call; if
      written as text, one JSON object per line
      `{"name": ..., "arguments": {...}}`. Keep the "answer without a call"
      escape hatch (no forced calls; see REALM/constraint-tax findings).
- [ ] Run independent read-only calls from one model message concurrently
      (thread pool): `read_file`, `read_symbol`, `outline`, `search_code`,
      `find_files`, `project_map`. Edits and commands stay sequential.
- [ ] `ask_project(question, paths=None)`: `ask_file` generalized to a set of
      files with a total character budget.
- [ ] Stall detector: no new file/symbol progress for 3 steps -> nudge or stop.
- [ ] Tests: compaction keeps tail and stays under budget; plan mode hides edit
      tools; parallel reads preserve result order.

**Gate:** 30-turn session stays under 80% ctx and still completes; no repeated
identical calls; eval pass rate >= baseline.

### Phase 3 - Daily-driver features (1 day)

- [ ] Sessions: append messages + minimal state to
      `.jarvis/sessions/<ts>.jsonl` after each turn; `/sessions`, `/resume [id]`,
      `--continue`. Version field in the header for forward compatibility.
- [ ] `/rewind [n]`: restore files from `state["undo"]` backups and truncate
      conversation to the matching checkpoint; report what changed.
- [ ] Command policy in `config.json`: `deny` / `allow` regex lists, `--yolo`,
      edits restricted to the workspace unless explicitly allowed.
- [ ] Skills: `.jarvis/skills/*.md` with `name`/`description` frontmatter; names
      listed in the prompt; `/skill <name>` loads full text; optional trigger
      keywords auto-inject once.
- [ ] Tests: session round-trip; rewind restores bytes; deny rule blocks a
      command; skill trigger injects once.

**Gate:** kill mid-task, resume, continue without repeating work; rewind restores
a byte-identical tree.

### Phase 4 - Ecosystem and flexibility (2 days)

- [ ] MCP stdio client: JSON-RPC `initialize`, `tools/list`, `tools/call`,
      timeouts, allowlist in `config.json`, `/mcp` status. Advertise names only;
      fetch schema on first use (`D6`).
- [ ] Provider layer: Ollama native + OpenAI-compatible `/v1` (LM Studio,
      llama.cpp server, OpenRouter). Streaming SSE and tool calls via
      `urllib`. Keep `num_gpu`/`num_ctx` Ollama-specific.
- [ ] Read-only git tools: `git_diff`, `git_log`, `git_show` (no commit).
- [ ] Tests: fake MCP server over pipes; fake OpenAI-compatible SSE stream.

**Gate:** one real MCP server works end to end; a second provider runs the eval
suite without code changes.

### Phase 5 - Tuning, only with numbers (0.5 day)

- [ ] Sweep `num_batch`, thread count, `keep_alive` on the eval suite.
- [ ] Trim the volatile block; confirm cache reuse via `prompt_eval_count`.
- [ ] No speculative decoding, no context beyond 32768.

**Gate:** measurable win or revert.

## Baseline metrics (fill in Phase 0)

| Fixture | Pass | Tool calls | Prompt tok | Eval tok | Wall s |
|---|---|---|---|---|---|
| locate_symbol | | | | | |
| fix_failing_test | | | | | |
| add_function | | | | | |
| rename_two_files | | | | | |
| refactor_function | | | | | |
| explain_module | | | | | |

Hardware baseline for reference: qwen2.5-coder:7b, 32768 ctx, 100% GPU,
~38 tok/s decode, ~340 MB free after load (bench), model native max 32768.

## Risk register

- **R1. Ranked map is slow on Windows.** Walk + parse can take seconds on a big
  repo. Mitigate: mtime cache, file cap, skip >1 MB files, measure warm < 400 ms.
- **R2. `edit_many` partial application.** Validate every hunk against the
  in-memory text before any write; snapshot once; apply bottom-up; abort on any
  miss with the failing path/line.
- **R3. Compaction hallucinates on a 7B.** Fixed template + keep last turns
  verbatim + elision fallback; verify the digest contains the current task and
  edited files before accepting.
- **R4. MCP schema bloat.** Names only, lazy schemas, allowlist, hard cap.
- **R5. Plan mode leaks edits.** Remove tools from `select_tools`, not just the
  prompt; test that `call_tool` rejects hidden edit names.
- **R6. Session format churn.** Version header; ignore unknown fields; never
  auto-load a newer version.
- **R7. Feature creep.** One phase at a time; gate before the next; no new
  dependency without a measured number.

## Open questions

- Should `project_map` default to ranked output always, or only when `query` is
  present? (Start ranked always; keep `budget` for explicit full maps.)
- Auto-compaction threshold: 85% or 90%? (Start 85%, tune in Phase 5.)
- Do we need `find_references` if `search_code` is rg-fast? (Build it; it is
  cheap on top of the index and gives symbol-precise results.)
- Windows command policy: regex deny-list vs. an allow-list of executables?
  (Start deny-list + explicit `--yolo`; revisit after real use.)

## Progress log (append only)

- 2026-12-10: plan written after research pass; no code changes in this step.
  Working tree still contains the uncommitted context-ladder/rg/typecheck work.
- 2026-12-10: Phase 0 done. Committed the ladder/rg/typecheck checkpoint; split
  `main()` into `run_turn()` + `cli()` (`-p`, `--json`, `--max-steps`,
  `--read-only`, `--root`, `--model`, `--ctx`); built the six-task scorecard in
  `jarvis/scorecard/` (renamed from `evals/` because `jarvis/evals/__init__.py`
  shadowed `friday/evals` on `sys.path` and broke collection). Baseline grade:
  **D, 45/100** (t1 and t6 pass; t2/t3/t4/t5 fail).
- 2026-12-10: Phase 1 done. Ranked map + index + symbol tool + atomic
  `edit_many` + `replace_all`, plus three safety fixes found by scoring:
  (a) `run_tests` used the bare `pytest` console script, which does not put the
  project root on `sys.path`, so every `import shopkit` failed and the model
  chased a phantom packaging bug; it now runs `python -m pytest`;
  (b) the scorecard fixture planted t2/t3's bugs globally, making t4/t5
  impossible; bugs are now injected per task into a temp copy;
  (c) mid-turn corrections kept the `system` role, which Qwen-style templates
  do not render reliably; they are now `[SYSTEM NOTE]` user turns.
  Also ported FRIDAY's public-address check + redirect guard to `read_webpage`
  (SSRF/local-service protection, `JARVIS_ALLOW_LOCAL_WEB=1` to opt out).
- 2026-12-10: external review (Claude) triaged. Adopted: security port, edit
  anchors, destructive-edit guard, flat rename primitive, "merge tools where it
  costs nothing" (symbol), fixture realism. Rejected: dropping 32K as default
  (explicit requirement, measured 100% GPU), splitting the index into a module
  (single-file rule), removing the text-call parser (it is what makes a 7B emit
  calls at all), and cutting MCP/provider work before it is measured.

## Decision log (append only)

- 2026-12-10: D1-D10 recorded above.
- 2026-12-10: D11. The scorecard is the arbiter. Baseline first, then one phase,
  then re-measure; keep every intermediate number in `last_run.json` history.
- 2026-12-10: D12. `replace_all` exists because a 7B reliably emits flat
  `old`/`new` strings and unreliably emits nested `edit_many` arrays. `edit_many`
  stays for multi-hunk precision; `replace_all` is the rename attractor.
- 2026-12-10: D13. Deterministic guards beat prompt advice: destructive-edit
  refusal, glob/dotted-name resolution, path hints from `search_code`. Each one
  removes a failure mode that a prompt line failed to fix.
