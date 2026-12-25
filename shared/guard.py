"""One permission check for both agents, standard library only.

The agents are deliberately single files, so this shared rulebook lives in one
small module at the repo root instead of a package tree. A tool call is turned
into a ``Decision`` before dispatch:

    allow   the tool may run
    ask     the tool may run after the person confirms (the agent decides how)
    deny    the tool must not run at all

The rules are intentionally narrow. Reads stay quiet, because both agents are
asked to open the user's own documents. Credential stores and operating-system
directories are denied outright, and the audit trail records a digest of the
arguments, never the file contents or the command text.

The same module also carries provenance: untrusted text (a web page, a document,
a command whose output read a file) leaves a record with its source and turn, so
a confirmation still happens when the injection arrives one message earlier.
"""

import hashlib
import json
import os
import re
from collections import namedtuple
from pathlib import Path

READ = "read"
LOW = "low"
MODIFY = "modify"
HIGH = "high"

Decision = namedtuple("Decision", "allow ask deny reason risk")

_RISK = {
    # PARTH
    "list_files": READ, "read_file": READ, "ocr_pdf": READ, "search_docs": READ,
    "memory_search": READ, "search_chats": READ, "system_info": READ,
    "web_search": READ, "read_webpage": READ,
    "save_memory": LOW, "memory_forget": LOW, "windows_action": LOW,
    "write_file": MODIFY, "run_command": HIGH,
    # JARVIS
    "ask_file": READ, "find_files": READ, "outline": READ, "symbol": READ,
    "read_symbol": READ, "search_code": READ, "project_map": READ,
    "note": LOW, "plan_set": LOW, "plan_done": LOW, "run_tests": LOW,
    "typecheck": LOW,
    "edit_file": MODIFY, "edit_many": MODIFY, "edit_symbol": MODIFY,
    "insert_after": MODIFY, "replace_all": MODIFY, "replace_lines": MODIFY,
    "replace_symbol": MODIFY,
}

# Only these tools name a path; `target` is a memory id, not a file.
_PATH_TOOLS = {
    "list_files", "read_file", "ocr_pdf", "write_file", "windows_action", "ask_file",
    "find_files", "outline", "read_symbol", "search_code", "project_map", "typecheck",
    "edit_file", "edit_symbol", "insert_after", "replace_all",
    "replace_lines", "replace_symbol",
}

_SECRET_NAMES = {
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    ".netrc", ".git-credentials", "credentials.json", "token.json",
}


_COMMAND_SEPARATORS = re.compile(r"&&|\|\||[;\n\r|]")
_RISKY_PROGRAMS = {
    "del", "erase", "rd", "rmdir", "remove-item", "ri",
    "rm", "format", "shutdown",
}
_ROOT_TARGETS = {"/", "/*", "\\", "\\*"}


def _segments(text):
    """Split a shell line into argv token lists for each simple command."""
    for chunk in _COMMAND_SEPARATORS.split(str(text or "")):
        tokens = [tok.strip("\"'") for tok in chunk.split()]
        tokens = [tok for tok in tokens if tok]
        while tokens and tokens[0] in ("&", "."):
            tokens.pop(0)
        if tokens:
            yield tokens


def _program_name(token):
    name = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".com"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


def _rm_is_catastrophic(args):
    flags = [arg.lower() for arg in args if arg.startswith("-")]
    recursive = any(flag in ("-r", "--recursive") or
                    (not flag.startswith("--") and "r" in flag[1:]) for flag in flags)
    force = any(flag in ("-f", "--force") or
                (not flag.startswith("--") and "f" in flag[1:]) for flag in flags)
    if not recursive or not force:
        return False
    targets = [arg.strip("\"'") for arg in args if not arg.startswith("-")]
    return any(target in _ROOT_TARGETS for target in targets)


def _wrapped_inner(tokens, program):
    """Return the script passed to ``cmd /c``, ``powershell -Command`` etc."""
    if program in {"cmd", "powershell", "pwsh", "sh", "bash", "zsh"}:
        markers = {
            "cmd": {"/c", "/k"},
            "powershell": {"-command", "-c"},
            "pwsh": {"-command", "-c"},
            "sh": {"-c"},
            "bash": {"-c"},
            "zsh": {"-c"},
        }[program]
        for index, token in enumerate(tokens[1:], start=1):
            if token.lower() in markers:
                inner = " ".join(tokens[index + 1:])
                return inner or None
    return None


def _segment_risk(tokens, depth=0):
    program = _program_name(tokens[0])
    args = tokens[1:]

    if depth < 4:
        inner = _wrapped_inner(tokens, program)
        if inner:
            return _command_risk(inner, _depth=depth + 1)

    if program == "diskpart":
        return "deny"
    if program == "rm" and _rm_is_catastrophic(args):
        return "deny"
    if program == "format":
        for arg in args:
            if arg.lower().startswith("c:"):
                return "deny"
    if program == "shutdown" and "/s" in {arg.lower() for arg in args}:
        return "deny"
    if program in _RISKY_PROGRAMS:
        return "risky"
    return None


def _command_risk(command, _depth=0):
    """Classify a shell command: ``"deny"``, ``"risky"`` or ``None``.

    ``deny`` marks catastrophic commands that must never run
    (``rm -rf /``, ``diskpart``, ``format c:``, ``shutdown /s``).
    ``risky`` marks commands that delete or modify files in the
    workspace (``del``, ``erase``, ``rmdir``, ``Remove-Item``, ``rm``
    without the catastrophic force-root pattern, ``format`` without
    ``c:``, ``shutdown`` without ``/s``). Each simple command in a
    shell line is inspected, including ``cmd /c`` and
    ``powershell -Command`` wrappers. Everything else is ``None``, so
    incidental mentions such as ``.format(`` or ``--format=`` are
    not flagged.
    """
    text = str(command or "").strip()
    if not text:
        return None
    result = None
    for tokens in _segments(text):
        risk = _segment_risk(tokens, depth=_depth)
        if risk == "deny":
            return "deny"
        if risk == "risky":
            result = "risky"
    return result


# S3: automatic execution is limited to a strict read-only allowlist. Anything
# else -- an unknown program, a wrapper, a chain, an interpreter, an encoded or
# path-qualified executable -- is routed to the person for approval.
_READONLY_PROGRAMS = frozenset({
    "dir", "ls", "cat", "type", "more", "head", "tail", "less",
    "echo", "pwd", "whoami", "date", "hostname", "findstr", "grep", "rg",
    "get-content", "get-date", "get-childitem",
})
_GIT_READONLY_SUBCOMMANDS = frozenset({
    "status", "log", "diff", "show", "blame", "shortlog", "rev-parse",
})
# Characters in an argument that make a "read-only" line execute more than the
# named program: output redirection, single-`&` chaining and shell expansion.
_MUTATING_MARKS = (">", "&", "$(", "`", "${")


def _segment_is_read_only(tokens):
    """True when one simple command is a known read-only invocation."""
    program = tokens[0].lower()
    if program == "git":
        # Only listing/diffing subcommands; `git push`, `git remote add`, ...
        known = len(tokens) > 1 and tokens[1].lower() in _GIT_READONLY_SUBCOMMANDS
    elif program in _READONLY_PROGRAMS:
        known = True
    else:
        known = False
    if not known:
        return False
    return not any(mark in tok for tok in tokens[1:] for mark in _MUTATING_MARKS)


def _read_only_command(command):
    """True only for a narrow set of known read-only commands (S3)."""
    text = str(command or "").strip()
    segments = list(_segments(text))
    if not segments:
        return False
    return all(_segment_is_read_only(tokens) for tokens in segments)


def _looks_like_path(token):
    return (".." in token or "/" in token or "\\" in token
            or token.startswith("~"))


def _command_names_outside(command, root):
    """The first path token in a command line that resolves outside ``root``.

    S5: a sandboxed command may not name an escape hatch - a ``..`` traversal,
    an absolute path, a symlink hop or a UNC share outside the linked folder.
    """
    text = str(command or "").strip()
    if not text:
        return None
    for tokens in _segments(text):
        for token in tokens:
            if not _looks_like_path(token):
                continue
            try:
                target = resolve(root, token)
            except (OSError, ValueError):
                return token
            if not _inside(root, target):
                return token
    return None


def _protected_dirs():
    home = Path.home()
    win = os.environ.get("SystemRoot") or "C:/Windows"
    candidates = [
        home / ".ssh", home / ".aws", home / ".azure", home / ".gnupg",
        home / ".kube", home / ".docker",
        home / ".config" / "gcloud",
        home / "AppData" / "Roaming" / "Microsoft" / "Credentials",
        home / "AppData" / "Local" / "Microsoft" / "Credentials",
        Path("/etc"), Path("/proc"), Path("/sys"), Path("/boot"), Path("/dev"),
        Path(win) / "System32",
        Path(os.environ.get("ProgramFiles") or "C:/Program Files"),
        Path(os.environ.get("ProgramFiles(x86)") or "C:/Program Files (x86)"),
    ]
    return [p for p in candidates if str(p) not in ("", ".")]


def _norm(p):
    return os.path.normcase(str(p))


def _inside(root, path):
    root = _norm(Path(root).resolve())
    path = _norm(Path(path).resolve())
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:                      # different Windows drives
        return False


def _is_protected(path):
    s = _norm(Path(path).resolve())
    for d in _protected_dirs():
        ds = _norm(d)
        if s == ds or s.startswith(ds + os.sep):
            return True
    return Path(path).name.lower() in _SECRET_NAMES


def resolve(root, path):
    """Expand ~ and env vars, make relative paths relative to the workspace."""
    p = Path(os.path.expandvars(os.path.expanduser(str(path))))
    if not p.is_absolute():
        p = Path(root) / p
    return p.resolve()


def _paths(tool, args):
    out = []
    if tool in _PATH_TOOLS and isinstance(args.get("path"), str):
        raw = args["path"].strip()
        # A glob is a pattern, not a place to write; it cannot escape by itself.
        if raw and not any(c in raw for c in "*?["):
            out.append(raw)
    if tool == "ocr_pdf" and isinstance(args.get("output"), str):
        raw = args["output"].strip()
        if raw and not any(c in raw for c in "*?["):
            out.append(raw)
    if tool == "edit_many":
        for edit in args.get("edits") or []:
            if isinstance(edit, dict) and isinstance(edit.get("path"), str):
                out.append(edit["path"])
    return out


def _command_touches_protected(command):
    text = str(command or "")
    # Expand environment variables and home shortcuts so obfuscated references
    # such as %SystemRoot%, $env:USERPROFILE, or ~ are recognised as protected
    # paths instead of slipping past substring checks.
    text = os.path.expandvars(os.path.expanduser(text))
    text = re.sub(r'\$env:([A-Za-z_]\w*)',
                  lambda m: os.environ.get(m.group(1), ""), text, flags=re.I)
    # The command is text, so compare slash styles: a Windows path pasted into
    # a Linux run (or a test on Linux) must still be recognised as protected.
    lowered = text.lower().replace("\\", "/")
    for d in _protected_dirs():
        ds = str(d).lower().replace("\\", "/").rstrip("/")
        if len(ds) > 3 and ds in lowered:
            return True
    return False


def digest(args):
    raw = json.dumps(args or {}, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- provenance
# Untrusted text does not become trusted by waiting one turn. Every source that
# enters the conversation leaves a small record (source, kind, turn, digest of
# the text); only a person's approval marks that record reviewed, and only
# records still inside the context window can force a confirmation. The text
# itself is hashed, never stored, so a chat file never becomes a secret store.
TAINT_WINDOW = 8
TAINT_KEEP = 64


def _digest(text):
    return hashlib.sha256(str(text or "").encode("utf-8", "replace")).hexdigest()[:16]


def mark(state, source, kind, text=""):
    """Remember that untrusted content entered the conversation."""
    turn = int(state.get("turn") or 0)
    rid = _digest(f"{kind}|{source}|{text}")
    items = state.setdefault("untrusted", [])
    for old in items:
        if old.get("id") == rid:
            old["turn"] = max(int(old.get("turn") or 0), turn)
            break
    else:
        items.append({"id": rid, "source": str(source)[:160],
                      "kind": str(kind)[:24], "turn": turn, "reviewed": False})
        del items[:-TAINT_KEEP]
    state["tainted"] = bool(pending(state))
    return rid


def pending(state):
    """Unreviewed records still close enough to the live conversation to matter."""
    now = int(state.get("turn") or 0)
    return [r for r in state.get("untrusted") or []
            if not r.get("reviewed") and now - int(r.get("turn") or 0) < TAINT_WINDOW]


def review(state, records=None):
    """Mark the records the person just approved as reviewed, and nothing else."""
    chosen = {r.get("id") for r in (records if records is not None else pending(state))}
    for r in state.get("untrusted") or []:
        if r.get("id") in chosen:
            r["reviewed"] = True
    state["tainted"] = bool(pending(state))
    return state["tainted"]


def describe(records, limit=3):
    """Where the untrusted text came from, for a confirmation prompt."""
    parts = []
    for r in records[:limit]:
        source = str(r.get("source") or "").strip() or "untrusted content"
        kind = str(r.get("kind") or "").strip()
        label = f"{source} ({kind})" if kind and kind != "unknown" else source
        parts.append(f"{label}, turn {int(r.get('turn') or 0) + 1}")
    if not parts:
        return "untrusted content"
    extra = "" if len(records) <= limit else f", and {len(records) - limit} more"
    return "; ".join(parts) + extra


def audit(audit_dir, event):
    """Append one JSON line. Never let a log failure break a tool call."""
    if not audit_dir:
        return
    try:
        folder = Path(audit_dir)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


def check(agent, tool, args, root, confirm=False, audit_dir=None, sandbox=False):
    """Decide what may happen before a tool runs, and audit the decision.

    With ``sandbox=True`` (a study turn) the resolved ``root`` is a hard
    boundary: a path or command that escapes it is denied, never prompted.
    """
    args = args if isinstance(args, dict) else {}
    risk = _RISK.get(tool, LOW)
    reason = ""
    asked = denied = False

    if tool == "windows_action":
        try:
            import windows_actions
        except ImportError:  # pragma: no cover - package import fallback
            from shared import windows_actions
        _normalized, error = windows_actions.validate_action(
            args.get("action"), args, cwd=root, require_exists=False)
        if error:
            denied = True
            reason = f"invalid helper action: {error}"
    if tool == "run_command":
        command = args.get("command")
        risk_kind = _command_risk(command)
        escape = _command_names_outside(command, root) if sandbox else None
        if risk_kind == "deny":
            denied = True
            reason = ("the command is catastrophic "
                      "(rm -rf /, diskpart, format c:, shutdown /s)")
        elif _command_touches_protected(command):
            denied = True
            reason = "the command touches a protected system or credential path"
        elif escape:
            denied = True
            reason = (f"outside the study folder sandbox: {escape} "
                      "(traversal, absolute or UNC path)")
        elif risk_kind == "risky":
            asked = True
            reason = "the command deletes or modifies files"
        elif not _read_only_command(command):
            asked = True
            reason = "only known read-only commands run without approval"
    if not denied and not asked:
        for raw in _paths(tool, args):
            path = resolve(root, raw)
            if _is_protected(path):
                denied = True
                reason = f"protected system or credential path: {path}"
                break
            if sandbox and not _inside(root, path):
                denied = True
                reason = f"outside the study folder sandbox: {path}"
                break
            if risk in (MODIFY, HIGH) and confirm and not _inside(root, path):
                asked = True
                reason = f"target is outside the workspace: {path}"
                break

    if not denied and not asked and risk == HIGH and confirm:
        asked = True
        reason = "commands run with your permission"

    decision = Decision(allow=not (denied or asked), ask=asked, deny=denied,
                        reason=reason, risk=risk)
    audit(audit_dir, {
        "agent": agent, "tool": tool, "risk": risk,
        "args": digest(args),
        "decision": "deny" if denied else ("ask" if asked else "allow"),
        "reason": reason,
    })
    return decision
