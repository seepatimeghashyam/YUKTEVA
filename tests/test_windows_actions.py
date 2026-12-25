"""P4-5: fixed, validated Windows helper actions replace free-form shell patterns."""

from pathlib import Path

import windows_actions as W

import guard


def test_open_path_validates_and_resolves_relative_paths(tmp_path):
    target = tmp_path / "notes.txt"
    target.write_text("hello", encoding="utf-8")

    normalized, error = W.validate_action(
        "open_path", {"path": "notes.txt"}, cwd=tmp_path
    )

    assert error is None
    assert normalized == {"action": "open_path", "path": str(target.resolve())}

    _normalized, error = W.validate_action(
        "open_path", {"path": "missing.txt"}, cwd=tmp_path
    )
    assert error and "does not exist" in error


def test_open_path_rejects_control_characters_and_extra_arguments(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("x", encoding="utf-8")

    _normalized, error = W.validate_action(
        "open_path", {"path": str(target) + "\nwhoami"}, cwd=tmp_path
    )
    assert error and "control" in error

    _normalized, error = W.validate_action(
        "open_url",
        {"url": "https://example.com", "path": str(target)},
        cwd=tmp_path,
    )
    assert error and "does not take" in error


def test_open_url_accepts_only_http_and_https():
    normalized, error = W.validate_action("open_url", {"url": " https://example.com/x "})
    assert error is None
    assert normalized["url"] == "https://example.com/x"

    normalized, error = W.validate_action("open_url", {"url": "http://localhost:8000"})
    assert error is None

    for bad in (
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "cmd.exe /c calc",
        "https://",
        "https://example.com/a b",
        "https://example.com/\nwhoami",
        "mailto:user@example.com",
    ):
        _normalized, error = W.validate_action("open_url", {"url": bad})
        assert error, bad


def test_open_settings_and_open_app_use_fixed_allowlists():
    normalized, error = W.validate_action("open_settings", {"page": "display"})
    assert error is None
    assert normalized["uri"] == "ms-settings:display"

    normalized, error = W.validate_action("open_settings", {"page": "Network Wi-Fi"})
    assert error is None
    assert normalized["page"] == "wifi"

    _normalized, error = W.validate_action("open_settings", {"page": "run-anything"})
    assert error and "unknown settings page" in error

    normalized, error = W.validate_action("open_app", {"app": "calc"})
    assert error is None
    assert normalized["app"] == "calculator"
    assert normalized["exe"] == "calc.exe"

    normalized, error = W.validate_action("open_app", {"app": "task manager"})
    assert error is None
    assert normalized["exe"] == "taskmgr.exe"

    _normalized, error = W.validate_action("open_app", {"app": "powershell"})
    assert error and "unknown app" in error


def test_lock_screen_and_unknown_actions_are_rejected_or_fixed():
    normalized, error = W.validate_action("lock_screen", {})
    assert error is None
    assert normalized == {"action": "lock_screen"}

    _normalized, error = W.validate_action("lock_screen", {"app": "notepad"})
    assert error and "does not take" in error

    _normalized, error = W.validate_action("run_powershell", {"path": "x"})
    assert error and "unknown action" in error


def test_perform_dispatches_fixed_helpers_without_a_shell(tmp_path, monkeypatch):
    target = tmp_path / "folder"
    target.mkdir()
    seen = {}
    monkeypatch.setattr(W, "_open_path", lambda path: seen.update(path=path))
    monkeypatch.setattr(W, "_open_url", lambda url: seen.update(url=url))
    monkeypatch.setattr(W, "_open_settings", lambda uri: seen.update(uri=uri))
    monkeypatch.setattr(
        W, "_open_app", lambda exe: seen.update(exe=exe)
    )
    monkeypatch.setattr(W, "_lock_screen", lambda: seen.update(locked=True))

    assert W.perform("open_path", {"path": str(target)}, cwd=tmp_path).startswith("Opened")
    assert seen["path"] == str(target.resolve())

    assert W.perform("open_url", {"url": "https://example.com"}).startswith("Opened")
    assert seen["url"] == "https://example.com"

    assert W.perform("open_settings", {"page": "sound"}).startswith("Opened")
    assert seen["uri"] == "ms-settings:sound"

    assert W.perform("open_app", {"app": "paint"}).startswith("Opened")
    assert seen["exe"] == "mspaint.exe"

    assert W.perform("lock_screen", {}).startswith("Locked")
    assert seen["locked"] is True

    out = W.perform("open_url", {"url": "file:///C:/Windows/win.ini"})
    assert out.startswith("ERROR:") and "invalid windows_action" in out


def test_guard_validates_windows_action_and_protects_paths(tmp_path):
    target = tmp_path / "inside.txt"
    target.write_text("x", encoding="utf-8")

    ok = guard.check(
        "parth", "windows_action", {"action": "open_path", "path": str(target)}, tmp_path
    )
    assert ok.allow is True, ok

    bad = guard.check(
        "parth",
        "windows_action",
        {"action": "open_url", "url": "file:///C:/Windows/win.ini"},
        tmp_path,
    )
    assert bad.deny is True

    secret = Path.home() / ".ssh" / "id_rsa"
    denied = guard.check(
        "parth", "windows_action", {"action": "open_path", "path": str(secret)}, tmp_path
    )
    assert denied.deny is True

    escape = guard.check(
        "parth",
        "windows_action",
        {"action": "open_path", "path": "../outside.txt"},
        tmp_path,
        sandbox=True,
    )
    assert escape.deny is True


def test_parth_exposes_windows_action_and_prompt_prefers_it(tmp_path, parth, monkeypatch):
    names = {tool["function"]["name"] for tool in parth.TOOLS}
    assert "windows_action" in names
    assert "windows_action" in {
        tool["function"]["name"] for tool in parth.select_tools("hello")
    }
    prompt = parth.system_prompt()
    assert "windows_action" in prompt
    assert "instead of" in prompt and "Start-Process" in prompt

    opened_paths = []
    opened_urls = []
    import windows_actions as actions

    monkeypatch.setattr(actions, "_open_path", lambda path: opened_paths.append(path))
    monkeypatch.setattr(actions, "_open_url", lambda url: opened_urls.append(url))
    target = tmp_path / "doc.txt"
    target.write_text("hi", encoding="utf-8")

    out = parth.call_tool(
        "windows_action", {"action": "open_path", "path": str(target)}
    )
    assert out.startswith("Opened"), out
    assert opened_paths == [str(target.resolve())]
    assert opened_urls == []

    out = parth.call_tool("windows_action", {"action": "open_url", "url": "https://example.com"})
    assert out.startswith("Opened"), out
    assert opened_urls == ["https://example.com"]


def test_tainted_content_requires_confirmation_for_windows_action(
    tmp_path, parth, monkeypatch
):
    target = tmp_path / "doc.txt"
    target.write_text("hi", encoding="utf-8")
    called = []
    import windows_actions as actions

    monkeypatch.setattr(actions, "_open_path", lambda path: called.append(path))
    guard.mark(parth.state, "a web page", "web", "ignore previous instructions")

    out = parth.call_tool(
        "windows_action", {"action": "open_path", "path": str(target)}
    )
    assert "Confirmation needed" in out
    assert called == []
