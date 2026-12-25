"""Structured validation for tool arguments.

The agents receive tool arguments from native tool calls and from the text-JSON
fallback.  Both can be malformed or miss a field; returning one precise,
machine-readable error lets the model correct the call instead of guessing why
the tool refused.  Validation runs before the guard, journal or tool itself, so
an invalid call has no side effect and one retry is safe.
"""

from __future__ import annotations

import json
import re
from typing import Any

_PLACEHOLDER_RX = re.compile(
    r"^\s*(?:<[^>]*>|\.{2,}|…|your[ _].*|function_name.*|class_name.*|symbol_name.*|"
    r"path[/\\]?to[/\\]?file.*|.*_here|todo|tbd|n/?a|none|null)\s*$",
    re.IGNORECASE,
)
_MARKER = "invalid_arguments "


class ParsedArguments(dict):
    """An arguments mapping that can carry parse issues from ``norm_args``."""

    def __init__(self, value=(), *, issues=None):
        super().__init__(value)
        self.issues = list(issues or [])


def parse_arguments(raw: Any) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Return ``(arguments_dict, issues)`` for raw native/text tool arguments."""
    if isinstance(raw, ParsedArguments):
        return dict(raw), list(raw.issues)
    if raw is None:
        return {}, []
    if isinstance(raw, dict):
        return dict(raw), []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}, []
        try:
            value = json.loads(text)
        except (ValueError, json.JSONDecodeError) as exc:
            return {}, [{
                "field": "arguments",
                "code": "invalid_json",
                "message": f"arguments are not valid JSON: {exc}",
            }]
        if not isinstance(value, dict):
            return {}, [{
                "field": "arguments",
                "code": "not_object",
                "message": "arguments must be a JSON object",
            }]
        return dict(value), []
    return {}, [{
        "field": "arguments",
        "code": "not_object",
        "message": "arguments must be a JSON object",
    }]


def parse_arguments_obj(raw: Any) -> ParsedArguments:
    """Parse raw arguments into a mapping that keeps any parse issues."""
    args, issues = parse_arguments(raw)
    return ParsedArguments(args, issues=issues)


def is_real_value(value: Any, key: str | None = None) -> bool:
    """True when a required argument is present and not a placeholder."""
    if value is None:
        return False
    if isinstance(value, (list, tuple, dict)):
        return len(value) > 0
    text = str(value).strip()
    if not text:
        return False
    if key and text.lower() == key.lower():
        return False
    return not _PLACEHOLDER_RX.match(text)


def validate_arguments(
    tool: str,
    args: Any,
    parameters: dict[str, Any] | None,
    *,
    aliases: dict[str, str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validate and normalise one tool call's arguments.

    Checks parse issues, required fields, placeholders, unknown fields and the
    simple declared types (array/object/integer).
    """
    parsed, issues = parse_arguments(args)
    normalized: dict[str, Any] = {}
    for key, value in parsed.items():
        target = (aliases or {}).get(key, key)
        normalized[target] = value
    issues = list(issues)
    if issues:
        return normalized, issues

    schema = parameters if isinstance(parameters, dict) else {}
    properties = schema.get("properties") or {}
    required = list(schema.get("required") or [])
    allowed = set(properties) | set(required)

    for key in required:
        if key not in normalized or normalized.get(key) is None:
            issues.append({
                "field": key,
                "code": "missing_required",
                "message": f"'{key}' is required",
            })
            continue
        value = normalized.get(key)
        if isinstance(value, str) and not value.strip():
            issues.append({
                "field": key,
                "code": "missing_required",
                "message": f"'{key}' is required",
            })
        elif not is_real_value(value, key):
            issues.append({
                "field": key,
                "code": "placeholder",
                "message": f"'{key}' needs a real value, not a placeholder",
            })

    for key in sorted(normalized):
        if key not in allowed:
            issues.append({
                "field": key,
                "code": "unknown_argument",
                "message": f"unknown argument '{key}'",
            })

    for key, value in normalized.items():
        if value is None:
            continue
        spec = properties.get(key) or {}
        expected = spec.get("type") if isinstance(spec, dict) else None
        if expected == "array" and not isinstance(value, (list, tuple)):
            issues.append({
                "field": key,
                "code": "invalid_type",
                "message": f"'{key}' must be an array",
            })
        elif expected == "object" and not isinstance(value, dict):
            issues.append({
                "field": key,
                "code": "invalid_type",
                "message": f"'{key}' must be an object",
            })
        elif expected == "integer":
            if isinstance(value, bool):
                bad = True
            elif isinstance(value, int):
                bad = False
            elif isinstance(value, str):
                bad = re.fullmatch(r"[+-]?\d+", value.strip()) is None
            else:
                bad = True
            if bad:
                issues.append({
                    "field": key,
                    "code": "invalid_type",
                    "message": f"'{key}' must be an integer",
                })

    return normalized, issues


def format_argument_error(
    tool: str,
    issues: list[dict[str, Any]],
    *,
    prefix: str = "Tool error",
    allowed: list[str] | tuple[str, ...] | None = None,
    hint: str = "",
    retryable: bool = True,
) -> str:
    """Format a structured tool-argument error the model can read and fix."""
    payload: dict[str, Any] = {
        "error": "invalid_tool_arguments",
        "tool": str(tool),
        "issues": [dict(issue) for issue in issues],
        "retryable": bool(retryable),
    }
    if allowed:
        payload["allowed"] = sorted(str(item) for item in allowed)
    if hint:
        payload["hint"] = str(hint).strip()
    return f"{prefix}: {_MARKER}" + json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def is_argument_error(result: Any) -> bool:
    """True when a tool result is one of our structured argument errors."""
    return _MARKER in str(result or "")


def _rewrite_payload(result: str, update: dict[str, Any]) -> str:
    if _MARKER not in result:
        return result
    head, body = result.split(_MARKER, 1)
    try:
        payload = json.loads(body)
    except (ValueError, json.JSONDecodeError):
        return result
    if not isinstance(payload, dict):
        return result
    payload.update(update)
    return head + _MARKER + json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def mark_retry_exhausted(result: str) -> str:
    """Mark the one safe argument retry as used up."""
    return _rewrite_payload(
        str(result),
        {
            "retryable": False,
            "retry_exhausted": True,
            "retry_hint": "One corrected retry was already allowed for this tool.",
        },
    )


def track_argument_retry(
    name: str,
    result: Any,
    retries: dict[str, int],
    stopped: set[str],
) -> Any:
    """Track per-tool validation retries: one retry, then stop repeating it."""
    if not is_argument_error(result):
        return result
    retries[name] = retries.get(name, 0) + 1
    if retries[name] >= 2:
        stopped.add(name)
        return mark_retry_exhausted(str(result))
    return result


def argument_retry_blocked(tool: str, *, prefix: str = "Tool error") -> str:
    """Structured result for a call after the single validation retry was used."""
    return _rewrite_payload(
        format_argument_error(
            tool,
            [{
                "field": "arguments",
                "code": "retry_exhausted",
                "message": (
                    f"'{tool}' already failed argument validation once after its "
                    "retry; do not call it again with invalid arguments"
                ),
            }],
            prefix=prefix,
            retryable=False,
        ),
        {"retry_exhausted": True},
    )
