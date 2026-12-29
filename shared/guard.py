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
import ntpath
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


_RISKY_PROGRAMS = {
    "del", "erase", "rd", "rmdir", "remove-item", "ri",
    "rm", "format", "shutdown",
}
_ROOT_TARGETS = {"/", "/*", "\\", "\\*"}
_MAX_WRAPPER_DEPTH = 8
_REDIRECTION_TOKENS = frozenset({">", ">>", "<"})

_TEXT_ONLY_PROGRAMS = frozenset({"echo", "pwd", "whoami", "date", "hostname"})
_PATH_ARG_PROGRAMS = frozenset({
    "dir", "ls", "cat", "type", "more", "head", "tail", "less",
    "get-content", "get-childitem",
})
_SEARCH_PROGRAMS = frozenset({"rg", "grep", "findstr"})

_RG_TEXT_OPTIONS = frozenset({
    "-A", "-B", "-C", "-m", "-M", "-j", "-g", "-t", "-T", "-r", "-E",
    "--after-context", "--before-context", "--context", "--max-count",
    "--max-depth", "--max-filesize", "--max-columns", "--threads",
    "--glob", "--iglob", "--type", "--type-not", "--type-add",
    "--replace", "--sort", "--sortr", "--color", "--colors", "--encoding",
    "--engine", "--path-separator", "--context-separator",
    "--field-context-separator", "--field-match-separator",
    "--pre", "--pre-glob",
})
_RG_TEXT_SHORT_PREFIXES = ("-A", "-B", "-C", "-m", "-M", "-j", "-g",
                           "-t", "-T", "-r", "-E")
_GREP_TEXT_OPTIONS = frozenset({
    "-A", "-B", "-C", "-m", "-d", "-D",
    "--after-context", "--before-context", "--context", "--max-count",
    "--include", "--exclude", "--exclude-dir", "--label", "--binary-files",
    "--color", "--colour", "--devices", "--directories",
})
_GREP_TEXT_SHORT_PREFIXES = ("-A", "-B", "-C", "-m", "-d", "-D")
_GIT_TEXT_OPTIONS = frozenset({
    "--grep", "-G", "-S", "--author", "--committer", "--format", "--pretty",
    "--since", "--until", "--after", "--before",
})
_GIT_PATH_OPTIONS = frozenset({
    "-C", "--git-dir", "--work-tree", "--output",
})
_GIT_PATH_EQUALS = ("--git-dir=", "--work-tree=", "--output=")
_GIT_TEXT_EQUALS = ("--grep=", "--author=", "--committer=", "--format=",
                    "--pretty=")
_RG_SHORT_FLAGS = frozenset("0abchHilLnNopPqsSuvVwxzP")
_RG_LONG_FLAGS = frozenset({
    "--hidden", "--no-ignore", "--no-ignore-vcs", "--follow", "--files",
    "--json", "--vimgrep", "--count", "--count-matches",
    "--files-with-matches", "--files-without-match", "--fixed-strings",
    "--ignore-case", "--smart-case", "--case-sensitive", "--multiline",
    "--multiline-dotall", "--line-number", "--no-line-number",
    "--with-filename", "--no-filename", "--word-regexp", "--line-regexp",
    "--quiet", "--passthru", "--invert-match", "--text", "--binary",
    "--null", "--unrestricted", "--pcre2", "--no-messages", "--stats",
    "--version", "--help",
})
_GREP_SHORT_FLAGS = frozenset("rnilLcvwxsFhHqaIbouzTZy")
_GREP_LONG_FLAGS = frozenset({
    "--recursive", "--line-number", "--ignore-case", "--fixed-strings",
    "--extended-regexp", "--word-regexp", "--line-regexp", "--invert-match",
    "--count", "--files-with-matches", "--files-without-match", "--quiet",
    "--no-messages", "--text", "--with-filename", "--no-filename",
    "--perl-regexp", "--basic-regexp", "--extended-regexp",
    "--version", "--help",
})
_DIR_SWITCHES = frozenset({
    "/a", "/b", "/d", "/l", "/n", "/o", "/p", "/q", "/r", "/s", "/t",
    "/w", "/x", "/4", "/-c",
})
_ENV_PERCENT = re.compile(r"%([A-Za-z_]\w*)%")
_ENV_POWERSHELL = re.compile(r"\$env:([A-Za-z_]\w*)", re.I)
_UNRESOLVED_ENV = re.compile(r"%[A-Za-z_]\w*%|\$env:[A-Za-z_]\w*", re.I)
_WIN_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
_EMBEDDED_WIN_PATH = re.compile(r"[A-Za-z]:[\\/][^\s\"'`;,|&<>()]*")
_EMBEDDED_TILDE_PATH = re.compile(r"(?<![\w.])~[\\/][^\s\"'`;,|&<>()]*")
_EMBEDDED_POSIX_PROTECTED = re.compile(
    r"(?<![\w.])/(?:etc|proc|sys|boot|dev)(?:/[^\s\"'`;,|&<>()]*)?"
)
_WRAPPER_PROGRAMS = frozenset({"cmd", "powershell", "pwsh", "sh", "bash", "zsh"})


def _split_shell_segments(text):
    """Split on unquoted shell separators, including a single ``&``."""
    text = str(text or "")
    buf = []
    quote = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"') and text.find(ch, i + 1) != -1:
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "&":
            nxt = text[i + 1] if i + 1 < len(text) else ""
            prev = text[i - 1] if i > 0 else ""
            if nxt == "&":
                yield "".join(buf)
                buf = []
                i += 2
                continue
            if prev == ">" or nxt == ">":
                buf.append(ch)
                i += 1
                continue
            yield "".join(buf)
            buf = []
            i += 1
            continue
        if ch == "|":
            yield "".join(buf)
            buf = []
            if i + 1 < len(text) and text[i + 1] == "|":
                i += 2
            else:
                i += 1
            continue
        if ch in ";\n\r":
            yield "".join(buf)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    yield "".join(buf)


def _tokenize_command(chunk):
    """Split one simple command into argv tokens, honouring quotes."""
    tokens = []
    buf = []
    quote = None
    i = 0

    def flush():
        if buf:
            tokens.append("".join(buf))
            buf.clear()

    while i < len(chunk):
        ch = chunk[i]
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"') and chunk.find(ch, i + 1) != -1:
            quote = ch
            i += 1
            continue
        if ch.isspace():
            flush()
            i += 1
            continue
        if ch in "<>":
            flush()
            if i + 1 < len(chunk) and chunk[i + 1] == ch:
                tokens.append(ch * 2)
                i += 2
            else:
                tokens.append(ch)
                i += 1
            continue
        buf.append(ch)
        i += 1
    flush()
    return tokens


def _segments(text):
    """Split a shell line into argv token lists for each simple command."""
    for chunk in _split_shell_segments(text):
        tokens = _tokenize_command(chunk)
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

    if program in _WRAPPER_PROGRAMS:
        inner = _wrapped_inner(tokens, program)
        if inner:
            if depth >= _MAX_WRAPPER_DEPTH:
                # Too deeply nested to inspect safely; fail closed.
                return "deny"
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
    """The first path operand in a command line that resolves outside ``root``.

    S5: a sandboxed command may not name an escape hatch - a ``..`` traversal,
    an absolute path, a symlink hop or a UNC share outside the linked folder.
    Uses the same tokenizer and path-operand rules as the protected-path guard
    so wrapped commands and expanded environment variables are checked too.
    """
    text = str(command or "").strip()
    if not text:
        return None
    paths, ambiguous = _command_paths(text, root=root)
    if ambiguous:
        return "unclassified path operand"
    for raw in paths:
        if raw is None:
            continue
        token = str(raw).strip()
        if not token:
            continue
        expanded = _expand_command_token(token)
        if _path_operand_is_ambiguous(expanded):
            return token
        try:
            target = resolve(root, expanded)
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


def _env_lookup(name):
    value = os.environ.get(name)
    if value is not None:
        return value
    lowered = name.lower()
    for key, value in os.environ.items():
        if key.lower() == lowered:
            return value
    return None


def _expand_command_token(token):
    """Expand env vars and ~ in one path operand without losing unknowns."""
    text = os.path.expanduser(str(token))

    def replace_percent(match):
        value = _env_lookup(match.group(1))
        return value if value is not None else match.group(0)

    def replace_powershell(match):
        value = _env_lookup(match.group(1))
        return value if value is not None else match.group(0)

    text = _ENV_PERCENT.sub(replace_percent, text)
    text = _ENV_POWERSHELL.sub(replace_powershell, text)
    text = os.path.expandvars(text)
    return text


def _windows_style_path(text):
    return bool(_WIN_DRIVE_PATH.match(text) or text.startswith("\\\\")
                or text.startswith("//"))


def _canonical_path(raw, root=None):
    """Resolve one path operand to a slash-normalised lower-case key."""
    text = _expand_command_token(raw).strip()
    if not text:
        return None
    text = text.strip("\"'")
    if not text:
        return None
    if os.name != "nt" and _windows_style_path(text):
        normalised = ntpath.normpath(text.replace("/", "\\"))
        return normalised.replace("\\", "/").lower()
    path = Path(text)
    if not path.is_absolute():
        base = Path(root) if root is not None else Path.cwd()
        path = base / path
    try:
        path = path.resolve()
    except (OSError, ValueError):
        try:
            path = Path(os.path.abspath(str(path)))
        except (OSError, ValueError):
            return None
    return str(path).replace("\\", "/").lower()


def _protected_keys():
    keys = []
    for directory in _protected_dirs():
        raw = str(directory)
        if os.name != "nt" and _windows_style_path(raw):
            key = ntpath.normpath(raw.replace("/", "\\"))
            key = key.replace("\\", "/").lower()
        else:
            try:
                key = str(Path(raw).resolve()).replace("\\", "/").lower()
            except (OSError, ValueError):
                key = raw.replace("\\", "/").lower()
        keys.append(key.rstrip("/") if len(key) > 3 else key)
    return keys


def _path_key_is_protected(key, protected_keys=None):
    if not key:
        return False
    keys = protected_keys if protected_keys is not None else _protected_keys()
    if any(key == base or key.startswith(base + "/") for base in keys):
        return True
    parts = [part for part in key.split("/") if part]
    if "system32" in parts:
        return True
    return bool(parts) and parts[-1] in _SECRET_NAMES


def _path_operand_is_ambiguous(raw):
    text = str(raw)
    if _UNRESOLVED_ENV.search(text):
        return True
    if any(ch in text for ch in "*?["):
        return True
    if ("$" in text or "`" in text) and not text.startswith("$env:"):
        return True
    return False


def _looks_like_path_operand(token):
    text = str(token)
    if not text:
        return False
    if _WIN_DRIVE_PATH.match(text) or text.startswith("\\\\"):
        return True
    if text.startswith("/") or text.startswith("~") or text.startswith("."):
        return True
    if "\\" in text or "/" in text:
        return True
    return bool(_ENV_PERCENT.search(text) or _ENV_POWERSHELL.search(text))


def _redirection_paths(tokens):
    paths = []
    ambiguous = False
    index = 0
    while index < len(tokens):
        if tokens[index] in _REDIRECTION_TOKENS:
            target = index + 1
            while target < len(tokens) and tokens[target] in _REDIRECTION_TOKENS:
                target += 1
            if target >= len(tokens):
                ambiguous = True
            else:
                value = tokens[target]
                if not value.startswith("&") and value.lower() not in (
                        "nul", "/dev/null"):
                    paths.append(value)
                index = target
        index += 1
    return paths, ambiguous


def _search_command_paths(program, args):
    """Classify path operands for rg, grep and findstr (patterns are text)."""
    paths = []
    ambiguous = False

    if program == "findstr":
        positional = []
        pattern_given = False
        for token in args:
            low = token.lower()
            if low.startswith("/c:"):
                pattern_given = True
                continue
            if low.startswith(("/f:", "/g:")):
                paths.append(token[3:])
                continue
            if token.startswith("/"):
                continue
            positional.append(token)
        if not pattern_given and positional:
            positional = positional[1:]
        paths.extend(positional)
        return paths, ambiguous

    if program == "rg":
        text_opts = frozenset(opt.lower() for opt in _RG_TEXT_OPTIONS)
        short_prefixes = tuple(opt.lower() for opt in _RG_TEXT_SHORT_PREFIXES)
        flags = _RG_SHORT_FLAGS
        long_flags = _RG_LONG_FLAGS
        path_opts = ("-f", "--file")
    else:
        text_opts = frozenset(opt.lower() for opt in _GREP_TEXT_OPTIONS)
        short_prefixes = tuple(opt.lower() for opt in _GREP_TEXT_SHORT_PREFIXES)
        flags = _GREP_SHORT_FLAGS
        long_flags = _GREP_LONG_FLAGS
        path_opts = ("-f", "--file")

    positional = []
    pattern_given = False
    after_dd = False
    index = 0
    while index < len(args):
        token = args[index]
        low = token.lower()
        if after_dd:
            positional.append(token)
            index += 1
            continue
        if token == "--":
            after_dd = True
            index += 1
            continue
        if low in ("-e", "--regexp"):
            pattern_given = True
            index += 2
            continue
        if low in path_opts:
            if index + 1 < len(args):
                paths.append(args[index + 1])
                index += 2
            else:
                ambiguous = True
                index += 1
            pattern_given = True
            continue
        if low.startswith(("--regexp=", "--file=")):
            pattern_given = True
            if low.startswith("--file="):
                paths.append(token.split("=", 1)[1])
            index += 1
            continue
        if low == "--pre" or low.startswith("--pre="):
            # rg --pre runs an external program; not a plain read-only form.
            ambiguous = True
            index += 1
            continue
        if token.startswith("--"):
            if "=" in token:
                index += 1
                continue
            if low in text_opts:
                index += 2
                continue
            if low not in long_flags:
                ambiguous = True
            index += 1
            continue
        if token.startswith("-") and len(token) > 1:
            if low in text_opts:
                index += 2
                continue
            if any(low.startswith(prefix) and len(low) > len(prefix)
                   for prefix in short_prefixes):
                if low.startswith("-e"):
                    pattern_given = True
                elif low.startswith("-f"):
                    paths.append(token[2:])
                    pattern_given = True
                index += 1
                continue
            body = token[1:]
            if len(body) > 1 and body[0] in ("e", "f"):
                pattern_given = True
                if body[0] == "f":
                    paths.append(body[1:])
                index += 1
                continue
            if all(char in flags for char in body):
                index += 1
                continue
            ambiguous = True
            index += 1
            continue
        positional.append(token)
        index += 1

    if not pattern_given and positional:
        positional = positional[1:]
    paths.extend(positional)
    return paths, ambiguous


def _git_command_paths(args):
    paths = []
    ambiguous = False
    index = 0
    sub_index = None
    while index < len(args):
        token = args[index]
        low = token.lower()
        if token == "--":
            index += 1
            break
        if not token.startswith("-"):
            sub_index = index
            break
        if low in ("-c", "--config-env"):
            index += 2
            continue
        if low in ("-C", "--git-dir", "--work-tree"):
            if index + 1 < len(args):
                paths.append(args[index + 1])
                index += 2
            else:
                ambiguous = True
                index += 1
            continue
        if low.startswith(("--git-dir=", "--work-tree=")):
            paths.append(token.split("=", 1)[1])
        index += 1

    if sub_index is None:
        return paths, ambiguous

    rest = args[sub_index + 1:]
    text_opts = frozenset(opt.lower() for opt in _GIT_TEXT_OPTIONS) | {
        "-m", "--message", "-n", "--max-count",
    }
    path_opts = frozenset(opt.lower() for opt in _GIT_PATH_OPTIONS) | {
        "-F", "--file",
    }
    text_equals = tuple(opt.lower() for opt in _GIT_TEXT_EQUALS) + (
        "--message=", "--max-count=", "--since=", "--until=",
        "--after=", "--before=",
    )
    after_dd = False
    while index < len(rest):
        token = rest[index]
        low = token.lower()
        if after_dd:
            paths.append(token)
            index += 1
            continue
        if token == "--":
            after_dd = True
            index += 1
            continue
        if low in path_opts:
            if index + 1 < len(rest):
                paths.append(rest[index + 1])
                index += 2
            else:
                ambiguous = True
                index += 1
            continue
        if low.startswith(("--git-dir=", "--work-tree=", "--output=")):
            paths.append(token.split("=", 1)[1])
            index += 1
            continue
        if low in text_opts:
            index += 2
            continue
        if low.startswith(text_equals):
            index += 1
            continue
        if token.startswith("-"):
            index += 1
            continue
        paths.append(token)
        index += 1
    return paths, ambiguous


def _segment_paths(tokens, root=None, depth=0):
    """Return ``(path_operands, ambiguous)`` for one simple command."""
    if not tokens:
        return [], False
    paths = []
    ambiguous = False

    if len(tokens) == 1 and _looks_like_path_operand(tokens[0]):
        return [tokens[0]], False

    program = _program_name(tokens[0])
    args = tokens[1:]
    if _looks_like_path_operand(tokens[0]):
        paths.append(tokens[0])

    redirects, redirect_amb = _redirection_paths(tokens)
    paths.extend(redirects)
    ambiguous = ambiguous or redirect_amb

    if program in _WRAPPER_PROGRAMS:
        inner = _wrapped_inner(tokens, program)
        if inner:
            if depth >= _MAX_WRAPPER_DEPTH:
                return paths, True
            inner_paths, inner_amb = _command_paths(
                inner, root=root, depth=depth + 1)
            paths.extend(inner_paths)
            ambiguous = ambiguous or inner_amb
        return paths, ambiguous

    if program in _TEXT_ONLY_PROGRAMS:
        return paths, ambiguous

    if program in _PATH_ARG_PROGRAMS:
        for token in args:
            if token.startswith("-"):
                continue
            if program == "dir":
                low = token.lower()
                if low in _DIR_SWITCHES or low.startswith(("/a:", "/o:",
                                                             "/t:")):
                    continue
            paths.append(token)
        return paths, ambiguous

    if program in _SEARCH_PROGRAMS:
        search_paths, search_amb = _search_command_paths(program, args)
        paths.extend(search_paths)
        return paths, ambiguous or search_amb

    if program == "git":
        git_paths, git_amb = _git_command_paths(args)
        paths.extend(git_paths)
        return paths, ambiguous or git_amb

    for token in args:
        expanded = _expand_command_token(token)
        if (not token.startswith("-") and _looks_like_path_operand(expanded)
                and not any(ch in expanded for ch in "()'\"`")):
            paths.append(expanded)
        if token.startswith("-") and "=" in token:
            value = token.split("=", 1)[1]
            if _looks_like_path_operand(value):
                paths.append(value)
        for pattern in (_EMBEDDED_WIN_PATH, _EMBEDDED_TILDE_PATH,
                        _EMBEDDED_POSIX_PROTECTED):
            paths.extend(pattern.findall(expanded))
    return paths, ambiguous


def _command_paths(command, root=None, depth=0):
    paths = []
    ambiguous = False
    for tokens in _segments(command):
        segment_paths, segment_amb = _segment_paths(
            tokens, root=root, depth=depth)
        paths.extend(segment_paths)
        ambiguous = ambiguous or segment_amb
    return paths, ambiguous


def _command_protected_status(command, root=None):
    """Return ``"deny"``, ``"ask"`` or ``None`` for protected path operands.

    Path operands are resolved (env vars, ~, relative paths, junctions and
    8.3 short names) and compared by components instead of matching the whole
    command line as substrings. Pattern and message text is ignored. When a
    read-only operand cannot be resolved safely the caller asks instead of
    auto-allowing it.
    """
    paths, ambiguous = _command_paths(command, root=root)
    keys = _protected_keys()
    for raw in paths:
        if raw is None:
            continue
        text = str(raw).strip()
        if not text:
            continue
        expanded = _expand_command_token(text)
        if _path_operand_is_ambiguous(expanded):
            ambiguous = True
            continue
        key = _canonical_path(expanded, root=root)
        if key is None:
            ambiguous = True
            continue
        if _path_key_is_protected(key, keys):
            return "deny"
    if ambiguous:
        return "ask"
    return None


def _command_touches_protected(command, root=None):
    return _command_protected_status(command, root=root) == "deny"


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


def check(agent, tool, args, root, confirm=False, audit_dir=None, sandbox=False,
          workspace_boundary=False):
    """Decide what may happen before a tool runs, and audit the decision.

    With ``sandbox=True`` (a study turn) the resolved ``root`` is a hard
    boundary: a path or command that escapes it is denied, never prompted.
    With ``workspace_boundary=True`` (an engineering workspace) commands and
    modifying tools may not target paths outside the resolved ``root``; reads
    outside stay allowed because the caller marks their content untrusted.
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
        escape = (
            _command_names_outside(command, root)
            if sandbox or workspace_boundary else None
        )
        protected = _command_protected_status(command, root=root)
        if risk_kind == "deny":
            denied = True
            reason = ("the command is catastrophic "
                      "(rm -rf /, diskpart, format c:, shutdown /s)")
        elif protected == "deny":
            denied = True
            reason = "the command touches a protected system or credential path"
        elif escape:
            denied = True
            if sandbox:
                reason = (f"outside the study folder sandbox: {escape} "
                          "(traversal, absolute or UNC path)")
            else:
                reason = f"command targets outside the workspace: {escape}"
        elif risk_kind == "risky":
            asked = True
            reason = "the command deletes or modifies files"
        elif protected == "ask":
            asked = True
            reason = ("the command's path operands could not be classified "
                      "safely")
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
            if workspace_boundary and risk in (MODIFY, HIGH) and not _inside(root, path):
                denied = True
                reason = f"target is outside the workspace: {path}"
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
