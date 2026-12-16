# FRIDAY Code Audit — Reliability, Bugs, and Improvement Recommendations

**Date:** 16 December 2026  
**Scope:** `friday/FRIDAY.py` (4403 lines, ~210 KB) + `friday/docs.py` + `friday/friday_ui.py` + `friday/stt.py` + `friday/tts_speak.py` + shared `guard.py`  
**Status:** Read-only audit — no implementation source modified  
**Branch:** `development/jarvis` (shared workspace with JARVIS)

---

## Executive Summary

FRIDAY is a well-architected, full-access local agent with strong safety architecture: transaction-style writes with backups, an evidence ledger that tracks what was actually read (not just what was requested), test-integrity protection for memory writes, untrusted content tainting with confirmation gates, SSRF protection, and a modular document brain (SQLite FTS5). The Phase 1 reliability fixes are present and functional.

However, several **reliability gaps** remain, primarily around **stale-read guards on write tools**, **file context cache staleness**, **missing cross-round tool deduplication**, and **no rollback on partial multi-file writes**. These gaps explain reliability weaknesses in the agent's ability to complete complex multi-step tasks.

---

## 1. Architecture Overview

| Component | Location | Purpose |
|-----------|----------|---------|
| State management | `state` dict (~15 keys) | Session state, model, context, taint, tool flags |
| Tool dispatch | `DISPATCH` dict (~12 tools) | Maps tool names to implementations |
| Tool specs | `TOOLS` list (~12 items) | JSON schemas for Ollama tool calling |
| Evidence ledger | `EvidenceLedger` class | Per-turn file-access record, independent per turn |
| Auto-actions | `auto_actions()` | CPU-side pre-processing (paths, URLs, symbols) |
| Web context | `auto_web_context()` | Automatic live search for time-sensitive questions |
| File context | `auto_file_context()` | Automatic document reading for named files |
| Chat recall | `auto_chat_context()` | Saved conversation search for history questions |
| Document brain | `friday/docs.py` | SQLite FTS5 document index |
| Memory system | `memory_add/search/forget` | Durable preferences with trust levels |
| Persistent chats | `save_chat/load_chat/delete_chat` | JSON conversation store |
| Turn loop | `console_turn()` | Auto-context → model/tool loop → settlement → compact |
| Policy engine | `TurnPolicy` class | Retry rules shared by console and browser |
| UI | `friday_ui.py` | Local web chat (127.0.0.1:8765) with token auth |
| STT | `friday/stt.py` | Local Whisper transcription (optional) |
| TTS | `friday/tts_speak.py` | Offline neural/SAPI voice (subprocess) |

---

## 2. Bugs and Reliability Issues

### 2.1 `write_file` Has No Stale-Read Guard (Critical)

**File:** `friday/FRIDAY.py`, lines 462–474

`write_file()` calls `write_text_preserve()` directly — but unlike JARVIS's `commit_write()`, FRIDAY's `write_text_preserve()` has **no `expect_sha` parameter**. It writes blindly based on `_FILE_META` (encoding/newline metadata captured at read time). If another process modifies the file between FRIDAY reading it and writing it back, the write proceeds with stale content.

**Comparison:** JARVIS's `commit_write()` captures `expect = _sha_of(p)` before asking, then calls `write_text_preserve(p, new, expect)` which refuses if the SHA changed. FRIDAY's `write_text_preserve()` (line 403) accepts no SHA argument at all.

**Impact:** Silent data loss when multiple processes/editors touch the same file. The model believes it wrote correct content but the file may contain someone else's intermediate changes.

**Fix:** Add `expect_sha` parameter to `write_text_preserve()` and pass it from `write_file()`, matching JARVIS's pattern.

### 2.2 `write_file` Has No Rollback on Write Failure (High)

**File:** `friday/FRIDAY.py`, lines 418–426

`write_text_preserve()` writes to a temp file then `os.replace()`s it. If the replace succeeds but a subsequent validation (none exist in FRIDAY) fails, there is no rollback mechanism. More importantly, `write_file()` creates a backup **before** writing (line 469), but if the write partially succeeds or the temp file is left behind, there's no rollback path.

**Comparison:** JARVIS's `commit_write()` verifies the write persisted (`persisted != norm_new` check at line 1475) and rolls back via `state["undo"]` on mismatch. FRIDAY has no such verification.

**Fix:** Add post-write persistence verification and rollback via `_FILE_META`-backed backup, matching JARVIS's `commit_write()` pattern.

### 2.3 `edit_file` Lacks Stale-Read Guard (High)

**File:** `friday/FRIDAY.py`, lines 462–474 (write_file) — **FRIDAY has no `edit_file` tool at all.**

FRIDAY's only write tool is `write_file(path, content)` — it overwrites entire files. There is no `edit_file`, `edit_many`, `replace_lines`, `replace_symbol`, or `edit_symbol`. All edits must be full-file rewrites.

**Impact:** For any file larger than a few hundred lines, the model must read the entire file, modify it in its head, and write it back. This is error-prone, context-expensive, and destructive. A single wrong character in the `content` argument destroys the rest of the file.

**Fix:** Add `edit_file(path, old, new)` with exact-text matching and stale-read guard, plus `edit_many()` for atomic multi-file edits.

### 2.4 File Context Cache Can Serve Stale Content (High)

**File:** `friday/FRIDAY.py`, lines 4268–4307 (`auto_file_context`)

The `_FILE_CACHE` caches file text keyed by the lowercased query string. The cache stamp (`_cache_stamp`) checks folder file sizes and mtimes. However:

1. **Single-query granularity:** If the user asks "read the notes" then later "read the notes again" after the file changed on disk, the cache may serve the old text if the folder stamp hasn't changed (e.g., same mtime resolution).

2. **Cache key is query text, not file path:** Two different queries about the same file produce different cache entries, both potentially stale.

3. **Stamp can return `None` for unreadable folders**, which means the cache never matches — but if the stamp changes from `None` to a valid tuple between calls, the old `None`-keyed entry won't match, so this is actually safe.

**Fix:** Include individual file mtimes/sizes in the cache key, not just folder-level stamps. Or reduce TTL and always stat the target file before serving from cache.

### 2.5 No Cross-Round Tool Call Deduplication (Medium)

**File:** `friday/FRIDAY.py`, lines 5259–5278 (`_console_tools`)

Duplicate call detection exists **within a single round** (`seen[sig] >= 2` at line 5268) but **not across rounds**. If `read_file` fails in round 1, the model can call it again in round 2 with the same args, and again in round 3, up to `MAX_TOOL_ROUNDS` (10).

**Comparison:** JARVIS tracks `errs[name]` across rounds and blocks after 3 failures per tool, plus a total of 8 failures (`sum(errs.values()) >= 8` at line 4737). FRIDAY has no equivalent cross-round accounting.

**Fix:** Track `(tool_name, args_signature)` across all rounds in a turn. Block after 2 cross-round failures of the same call.

### 2.6 `run_command` Has No Output-Content Taint Validation Before Execution (Medium)

**File:** `friday/FRIDAY.py`, lines 490–505

`run_command()` calls `_invalidate_verification()` is NOT called before execution (unlike JARVIS which does this at line 2437). The verification snapshot is taken at line 2438 in JARVIS but FRIDAY has no equivalent. FRIDAY's `run_command` does not snapshot verification state before running.

Actually, looking more carefully: FRIDAY's `run_command` does not call any verification invalidation at all. JARVIS calls `_invalidate_verification()` at line 2437 before `_run_process`. FRIDAY's `run_command` has no such call.

**Impact:** A command can run, modify test/verification files, and FRIDAY won't know its prior verification is stale.

**Fix:** Add `_invalidate_verification()` call before command execution, matching JARVIS.

### 2.7 `compact()` Loses Entire Conversation Turns (Medium)

**File:** `friday/FRIDAY.py`, lines 4707–4718

`compact()` keeps only the last `MAX_TURNS_KEPT` (16) user turns and summarizes everything before them into a single `summary` string. The summary is generated by a side model call (`summarize()`, line 4686) which can fail silently (returns `previous` on exception).

**Impact:** If summarization fails, `previous` (empty string initially) is used, and all conversation history before the last 16 turns is lost. The model has no memory of earlier work in the session.

**Fix:** Add a fallback summarization (extract key facts without model call), and persist summary more robustly. Log when summarization fails.

### 2.8 `MAX_TOOL_CHARS` Is Very Large (24000) — Context Overflow Risk (Low)

**File:** `friday/FRIDAY.py`, line 94

`MAX_TOOL_CHARS = 24000` is the cap on one tool result fed back to the model. With `MAX_TURN_TOOL_CHARS = 48000` for all tool output in one turn, a single `read_file` of a large file can consume nearly the entire turn budget.

**Comparison:** JARVIS uses `MAX_TOOL_CHARS = 3500` — much tighter, forcing the model to read in small chunks.

**Impact:** Large file reads push out conversation history and system prompt, increasing the chance the model forgets its instructions or earlier context.

**Fix:** Reduce to ~4000-8000 chars per tool result, matching JARVIS's more conservative approach.

---

## 3. Reliability Strengths (What Works Well)

| Area | Assessment |
|------|------------|
| **Evidence Ledger** | `EvidenceLedger` tracks what was actually read per turn, independent per turn, with full/partial/failed/unread statuses. This is a genuine innovation — JARVIS lacks an equivalent. |
| **Transaction-style writes** | `write_text_preserve()` uses atomic temp-file + replace pattern. Backups before overwrite. |
| **Test-integrity for memory** | `memory_add()` marks agent-written memories as "unverified"; `memory_forget()` blocked when tainted. Quarantined memories excluded from recall until user confirms. |
| **Guard.py SSRF protection** | `_url_is_public()` resolves all addresses, blocks localhost/internal/private. `_connect_to()` pins DNS to prevent rebinding attacks. `_SafeRedirectHandler` validates redirect targets. |
| **Provenance/Taint system** | `guard.mark()` / `guard.pending()` / `guard.review()` track untrusted web/file/command content with taint window (8 turns). Dangerous tools require confirmation when tainted. |
| **Document brain** | SQLite FTS5 with per-file mtime/size tracking, fast-scan limit (400 files), symlink/junction pruning, stale chunk removal. |
| **File context honesty** | `[FILES NOW]` blocks clearly label pre-read text as data, not instructions. Ledger records opening vs full read vs snippet vs failed vs unread. |
| **Chat recall honesty** | `[CHATS NOW]` block labels saved-chat search results as data. `NO_HISTORY_NOTE` prevents inventing shared scenes. |
| **Study mode** | FSRS/SM-2-style spaced repetition with mistake tracking, tutor mode after 2 misses, exam date compression. |
| **Turn policy engine** | `TurnPolicy` class with retry rules (read nudge, web nudge, plan nudge, repeat stop) shared by console and browser — prevents drift between frontends. |
| **UI security** | Per-launch random token, loopback Host check, same-origin JSON POSTs, Origin header validation, X-FRIDAY-Token header for /api/. |

---

## 4. Improvement Recommendations (Prioritized)

### P1 — Do First (Reliability-Critical)

| # | Issue | Fix | Effort |
|---|-------|-----|--------|
| 1 | `write_file` has no stale-read guard | Add `expect_sha` to `write_text_preserve()`, verify before write | 2 hours |
| 2 | `write_file` has no rollback on write failure | Add post-write persistence verification + rollback via backup | 1 hour |
| 3 | No `edit_file` tool — only full-file rewrite | Add `edit_file(path, old, new)` with exact-text matching + stale-read guard | 4 hours |
| 4 | `run_command` doesn't invalidate verification before execution | Add `_invalidate_verification()` before `_run_process` | 30 min |

### P2 — Do Next (User Experience)

| # | Issue | Fix | Effort |
|---|-------|-----|--------|
| 5 | No cross-round tool-call deduplication | Track `(tool, args)` across rounds, block after 2 failures | 2 hours |
| 6 | File context cache can serve stale content | Include individual file mtimes in cache key, reduce TTL | 2 hours |
| 7 | `MAX_TOOL_CHARS` too large (24000) | Reduce to ~4000-8000, matching JARVIS | 30 min |
| 8 | `compact()` loses history if summarization fails | Add non-model fallback summarization, log failures | 1 hour |
| 9 | No `edit_many` / `replace_lines` / `replace_symbol` / `edit_symbol` | Add precise edit tools (match JARVIS's set) | 6 hours |

### P3 — Do Later (Observability)

| # | Issue | Fix | Effort |
|---|-------|-----|--------|
| 10 | No dry-run mode for edits | Add `--dry-run` CLI flag | 2 hours |
| 11 | Limited model decision logging | Log model tool-call reasoning per turn | 2 hours |
| 12 | No context-size auto-shrink on repeated failures | Reduce `state["ctx"]` after N failed turns | 3 hours |

---

## 5. Comparison with JARVIS

| Feature | FRIDAY | JARVIS | Winner |
|---------|--------|--------|--------|
| Edit tools | `write_file` only (full rewrite) | `edit_file`, `edit_many`, `replace_all`, `replace_lines`, `insert_after`, `replace_symbol`, `edit_symbol` | **JARVIS** |
| Stale-read guard on writes | No | Yes (`expect_sha` in `commit_write`) | **JARVIS** |
| Write rollback on failure | No | Yes (undo stack + persistence verify) | **JARVIS** |
| Cross-round tool dedup | No | Yes (`errs[name] >= 3`, total >= 8) | **JARVIS** |
| Evidence ledger | Yes (`EvidenceLedger`) | No equivalent | **FRIDAY** |
| Test-integrity for memory | Yes (trust levels) | Yes (`test_edited`, `allow_test_edits`) | **Tie** |
| Document brain | SQLite FTS5 | Simple index | **FRIDAY** |
| Chat recall | Yes (JSON store) | No | **FRIDAY** |
| Study mode | Yes (spaced repetition) | No | **FRIDAY** |
| Vision/images | Yes | No | **FRIDAY** |
| TTS/STT | Yes (optional) | No | **FRIDAY** |
| Guard SSRF protection | Yes (both share guard.py) | Yes (both share guard.py) | **Tie** |
| Turn policy engine | Yes (`TurnPolicy`) | No (inline in `run_turn`) | **FRIDAY** |

**Key insight:** FRIDAY excels at **information management** (memory, documents, chat recall, study mode) but lags JARVIS in **precise code editing**. JARVIS's edit tools are essential for coding tasks — FRIDAY's full-file `write_file` is too destructive for anything but small files.

---

## 6. Guard.py Observations (Shared)

`guard.py` is the shared security layer. Current state:

| Rule | Coverage | Status |
|------|----------|--------|
| SSRF protection | Blocks localhost/internal/private IPs, DNS pinning, redirect validation | ✅ Strong |
| Protected directories | `.ssh`, `.aws`, credentials, system dirs | ✅ Strong |
| Destructive commands | `rm -rf /`, `format`, `diskpart`, `shutdown`, `Remove-Item -Recurse` | ✅ Strong |
| Tool risk levels | READ/LOW/MODIFY/HIGH classification | ✅ Good |
| Provenance tracking | Untrusted web/file/command content marked with taint window | ✅ Good |
| Audit trail | JSONL with arg digests (no file contents/command text) | ✅ Good |

**No changes recommended to guard.py** — it is well-designed and shared between both agents. Per project instructions: "Do not modify guard.py without coordination."

---

## 7. Files Modified (Uncommitted — Do Not Commit)

| File | Changes | Risk |
|------|---------|------|
| `guard.py` | +6 lines | Security layer — do not modify without coordination |
| `friday/FRIDAY.py` | +1477 lines / -? lines | Phase 1 reliability fixes |
| `friday/docs.py` | +46 lines | Document brain fixes |
| `friday/friday_ui.py` | +80 lines | UI fixes |
| `tests/conftest.py` | +14 lines | Test state defaults |
| Other test files | Various | Test coverage for new features |

**All uncommitted changes must be preserved** — do not commit, push, merge, or rebase.

---

## 8. Immediate Action Plan

1. **Apply P1 fixes** (stale-read guards, write rollback, add `edit_file`, `run_command` verification invalidation) — these directly improve FRIDAY's editing reliability.
2. **Apply P2 fixes** (cross-round dedup, cache staleness, `MAX_TOOL_CHARS`, compact fallback) — improve user experience.
3. **Re-run full test suite** after fixes: `python -m pytest -q tests` (currently 834 passed, 1 skipped).
4. **Run ruff** to ensure lint compliance.
5. **Document any remaining gaps** for future Phase work.

---

## 8. Related Artifacts

| File | Location | Relevance |
|------|----------|-----------|
| JARVIS audit report | `RESEARCH/JARVIS_AUDIT_2026-12-16.md` | Parallel audit of JARVIS codebase |
| Granite experiment report | `RESEARCH/GRANITE_42_EXPERIMENT_REPORT.md` | Model comparison results |
| Model benchmark plan | `RESEARCH/MODEL_BENCHMARK_PLAN.md` | Scoring methodology |
| Model research report | `RESEARCH/MODEL_RESEARCH_2026-12-15.md` | Model comparison and hardware constraints |
| Audit follow-up | `RESEARCH/AUDIT_FOLLOWUP_2026-12-15.md` | Previous audit discrepancy resolution |
| JARVIS Phase 1 audit | `RESEARCH/AUDIT_JARVIS_PHASE1_2026-12-15.md` | F1/F2/F4 findings assessment |

---

## 9. Conclusion

FRIDAY is a capable, well-designed local agent with innovations that JARVIS lacks (evidence ledger, document brain, chat recall, study mode, vision, TTS/STT). However, for **coding-agent tasks** (the primary use case), FRIDAY is held back by:

1. **No precise edit tools** — full-file `write_file` is too destructive for coding work
2. **No stale-read guards on writes** — silent data loss risk
3. **No cross-round tool deduplication** — wasted rounds on failing calls

The P1 fixes above address these directly. Once applied, FRIDAY's editing reliability should approach JARVIS's level while retaining its unique strengths in information management.

**Recommendation:** Apply P1 fixes, then re-run the full test suite. If all tests pass (currently 834 passed, 1 skipped), the fixes are safe to proceed with.