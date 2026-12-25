"""Fixed, validated helper actions for common Windows operations.

Instead of asking the model to write free-form PowerShell patterns such as
``Start-Process`` or ``explorer.exe ...``, the agent exposes a small fixed set of
actions with strict argument validation. The module never builds a shell command:
paths and URLs go through the OS default handler or ``webbrowser``, settings
URIs come from a fixed table, and app names come from a fixed allowlist.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

ACTION_NAMES = (
    "open_path",
    "open_url",
    "open_settings",
    "open_app",
    "lock_screen",
)

SETTINGS_PAGES = {
    "display": "ms-settings:display",
    "sound": "ms-settings:sound",
    "bluetooth": "ms-settings:bluetooth",
    "network": "ms-settings:network",
    "wifi": "ms-settings:network-wifi",
    "notifications": "ms-settings:notifications",
    "power": "ms-settings:powersleep",
    "storage": "ms-settings:storagesense",
    "about": "ms-settings:about",
    "apps": "ms-settings:appsfeatures",
    "privacy": "ms-settings:privacy",
    "taskbar": "ms-settings:taskbar",
    "update": "ms-settings:windowsupdate",
}

_SETTINGS_ALIASES = {
    "network_wifi": "wifi",
    "network_wi_fi": "wifi",
    "wifi": "wifi",
    "power_&_sleep": "power",
    "power_sleep": "power",
    "powersleep": "power",
    "battery": "power",
    "storage_sense": "storage",
    "task_bar": "taskbar",
    "windows_update": "update",
    "update_security": "update",
    "notifications_and_actions": "notifications",
    "apps_features": "apps",
    "default_apps": "apps",
}

APPS = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "task_manager": "taskmgr.exe",
}

_APP_ALIASES = {
    "calc": "calculator",
    "mspaint": "paint",
    "file_explorer": "explorer",
    "taskmgr": "task_manager",
}

_ARG_FIELDS = ("path", "url", "page", "app")
_ACTION_FIELDS = {
    "open_path": {"path"},
    "open_url": {"url"},
    "open_settings": {"page"},
    "open_app": {"app"},
    "lock_screen": set(),
}
_REQUIRED_FIELDS = {
    "open_path": "path",
    "open_url": "url",
    "open_settings": "page",
    "open_app": "app",
}
_CONTROL_RX = re.compile(r"[\x00-\x1f\x7f]")


def _normalize_key(value):
    return re.sub(r"[\s\-]+", "_", str(value or "").strip().lower())


def validate_action(action, args=None, cwd=None, require_exists=True):
    """Return ``(normalized, error)`` for one fixed helper action."""
    name = _normalize_key(action)
    if name not in _ACTION_FIELDS:
        allowed = ", ".join(ACTION_NAMES)
        return {}, f"unknown action {action!r}; allowed: {allowed}"

    if args is None:
        args = {}
    if not isinstance(args, dict):
        return {}, "arguments must be an object"

    fields = {}
    for key, value in args.items():
        if key == "action" or value is None or value == "":
            continue
        if key not in _ARG_FIELDS:
            return {}, f"unknown argument {key!r}"
        fields[key] = value
    for key in fields:
        if key not in _ACTION_FIELDS[name]:
            return {}, f"{name} does not take {key!r}"

    required = _REQUIRED_FIELDS.get(name)
    if required:
        value = fields.get(required)
        if value is None:
            return {}, f"'{required}' is required for {name}"
        if not isinstance(value, str):
            return {}, f"'{required}' must be a string"
        if not value.strip():
            return {}, f"'{required}' is required for {name}"
        if _CONTROL_RX.search(value):
            return {}, f"'{required}' contains control characters"

    if name == "open_path":
        raw = os.path.expandvars(os.path.expanduser(fields["path"].strip()))
        candidate = Path(raw)
        if not candidate.is_absolute():
            base = Path(cwd) if cwd is not None else Path.cwd()
            candidate = base / candidate
        resolved = candidate.resolve()
        if require_exists and not resolved.exists():
            return {}, f"path does not exist: {resolved}"
        return {"action": "open_path", "path": str(resolved)}, None

    if name == "open_url":
        url = fields["url"].strip()
        if len(url) > 2048:
            return {}, "URL is too long"
        if re.search(r"\s", url) or "\\" in url:
            return {}, "URL contains whitespace or backslashes"
        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https"):
            return {}, "URL scheme must be http or https"
        if not parsed.netloc:
            return {}, "URL is missing a host"
        return {"action": "open_url", "url": url}, None

    if name == "open_settings":
        page = _normalize_key(fields["page"])
        page = _SETTINGS_ALIASES.get(page, page)
        if page not in SETTINGS_PAGES:
            allowed = ", ".join(SETTINGS_PAGES)
            return {}, f"unknown settings page {fields['page']!r}; allowed: {allowed}"
        return {
            "action": "open_settings",
            "page": page,
            "uri": SETTINGS_PAGES[page],
        }, None

    if name == "open_app":
        app = _normalize_key(fields["app"])
        app = _APP_ALIASES.get(app, app)
        if app not in APPS:
            allowed = ", ".join(APPS)
            return {}, f"unknown app {fields['app']!r}; allowed: {allowed}"
        return {
            "action": "open_app",
            "app": app,
            "exe": APPS[app],
        }, None

    return {"action": "lock_screen"}, None


def _open_path(path):
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(path)
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen(
        [opener, path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _open_url(url):
    if not webbrowser.open(url, new=2):
        raise RuntimeError("no browser accepted the URL")


def _open_settings(uri):
    if sys.platform != "win32" or not hasattr(os, "startfile"):
        raise RuntimeError("Windows Settings is only available on Windows")
    os.startfile(uri)


def _open_app(exe):
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(exe)
        return
    subprocess.Popen(
        [exe],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _lock_screen():
    if sys.platform != "win32":
        raise RuntimeError("locking the workstation is only available on Windows")
    import ctypes

    if not ctypes.windll.user32.LockWorkStation():
        raise OSError("LockWorkStation failed")


def perform(action, args=None, cwd=None):
    """Validate and run one fixed helper action. Returns a short result string."""
    normalized, error = validate_action(action, args, cwd=cwd)
    if error:
        return f"ERROR: invalid windows_action: {error}"
    name = normalized["action"]
    try:
        if name == "open_path":
            _open_path(normalized["path"])
            return f"Opened {normalized['path']}"
        if name == "open_url":
            _open_url(normalized["url"])
            return f"Opened {normalized['url']} in the default browser"
        if name == "open_settings":
            _open_settings(normalized["uri"])
            return f"Opened Windows Settings: {normalized['page']}"
        if name == "open_app":
            _open_app(normalized["exe"])
            return f"Opened {normalized['app']}"
        if name == "lock_screen":
            _lock_screen()
            return "Locked the workstation"
    except Exception as exc:
        return f"ERROR: could not {name.replace('_', ' ')}: {exc}"
    return "ERROR: invalid windows_action: unsupported action"
