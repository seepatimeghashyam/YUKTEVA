"""The browser can now answer a permission prompt instead of dead-ending."""

import threading
import time

import friday_ui as ui


class _Handler:
    def __init__(self):
        self.events = []
        self.closed = False

    def event(self, obj):
        if self.closed:
            raise OSError("browser went away")
        self.events.append(obj)


def _answer_when_asked(handler, allow, delay=0.02):
    deadline = time.time() + 2.0
    while time.time() < deadline:
        asked = [e for e in handler.events if e.get("type") == "confirm"]
        if asked:
            time.sleep(delay)
            assert ui.resolve_confirmation(asked[0]["id"], allow)
            return
        time.sleep(0.005)
    raise AssertionError("the page was never asked")


def test_allow_resolves_the_waiting_tool_call():
    handler = _Handler()
    thread = threading.Thread(target=_answer_when_asked, args=(handler, True))
    thread.start()

    assert ui.request_confirmation("Run git status?", handler, timeout=2) is True
    thread.join(timeout=2)
    assert handler.events[0]["type"] == "confirm"
    assert handler.events[0]["prompt"] == "Run git status?"


def test_deny_resolves_it_too():
    handler = _Handler()
    thread = threading.Thread(target=_answer_when_asked, args=(handler, False))
    thread.start()

    assert ui.request_confirmation("Run git status?", handler, timeout=2) is False
    thread.join(timeout=2)


def test_a_timeout_is_a_deny():
    handler = _Handler()

    assert ui.request_confirmation("Run git status?", handler, timeout=0.05) is False


def test_a_closed_tab_is_a_deny():
    handler = _Handler()
    handler.closed = True

    assert ui.request_confirmation("Run git status?", handler, timeout=1) is False


def test_an_unknown_or_replayed_id_is_ignored():
    assert ui.resolve_confirmation("deadbeefdeadbeef", True) is False


def test_ask_ok_uses_the_browser_channel(friday, monkeypatch):
    monkeypatch.setitem(friday.state, "confirm", True)
    monkeypatch.setitem(friday.state, "ui", True)
    monkeypatch.setitem(friday.state, "confirm_ui", lambda prompt: True)

    assert friday.ask_ok("write it?") is True

    monkeypatch.setitem(friday.state, "confirm_ui", lambda prompt: False)
    assert friday.ask_ok("write it?") is False


def test_a_broken_browser_callback_is_a_deny(friday, monkeypatch):
    def boom(prompt):
        raise RuntimeError("no page")

    monkeypatch.setitem(friday.state, "confirm", True)
    monkeypatch.setitem(friday.state, "confirm_ui", boom)

    assert friday.ask_ok("write it?") is False


def test_a_tainted_command_can_be_allowed_from_the_ui(friday, monkeypatch):
    monkeypatch.setitem(friday.state, "tainted", True)
    monkeypatch.setitem(friday.state, "ui", True)
    monkeypatch.setitem(friday.state, "confirm_ui", lambda prompt: True)
    monkeypatch.setitem(friday.DISPATCH, "run_command", lambda args: "ran it")

    assert friday.call_tool("run_command", {"command": "echo hi"}) == "ran it"


def test_a_tainted_command_is_cancelled_when_denied(friday, monkeypatch):
    monkeypatch.setitem(friday.state, "tainted", True)
    monkeypatch.setitem(friday.state, "ui", True)
    monkeypatch.setitem(friday.state, "confirm_ui", lambda prompt: False)
    monkeypatch.setitem(friday.DISPATCH, "run_command", lambda args: "ran it")

    out = friday.call_tool("run_command", {"command": "echo hi"})

    assert out.startswith("Confirmation needed")
    assert "ran it" not in out
