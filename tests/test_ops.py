"""Small operational guarantees: bounded logs, and a clear second launch."""

import socket

import FRIDAY as F
import friday_ui as ui
import JARVIS as J

LIMIT = 2_000_000


def test_friday_log_rotates_at_two_megabytes(friday, tmp_path, monkeypatch):
    log = tmp_path / "friday.log"
    monkeypatch.setattr(F, "LOG_FILE", log)
    log.write_bytes(b"x" * (LIMIT + 1))

    F.log("after rotation")

    assert log.stat().st_size < 200
    assert (tmp_path / "friday.log.1").exists()


def test_only_three_old_logs_are_kept(friday, tmp_path, monkeypatch):
    log = tmp_path / "f.log"
    monkeypatch.setattr(F, "LOG_FILE", log)

    for _ in range(4):
        log.write_bytes(b"y" * (LIMIT + 1))
        F.log("x")

    assert sorted(p.name for p in tmp_path.glob("f.log*")) == [
        "f.log", "f.log.1", "f.log.2", "f.log.3"]


def test_jarvis_log_rotates_too(jarvis, tmp_path, monkeypatch):
    log = tmp_path / "jarvis.log"
    monkeypatch.setattr(J, "LOG_FILE", log)
    log.write_bytes(b"z" * (LIMIT + 1))

    J.log("after rotation")

    assert log.stat().st_size < 200
    assert (tmp_path / "jarvis.log.1").exists()


def test_a_second_copy_reports_the_running_one(monkeypatch):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(ui, "PORT", port)
    first = ui.bind_ui()
    assert first is not None
    try:
        # Two listeners on one port must not both answer (Windows SO_REUSEADDR
        # would allow it with the stdlib default).
        assert ui.bind_ui() is None
    finally:
        first.server_close()

    again = ui.bind_ui()
    assert again is not None
    again.server_close()


def test_startup_report_says_when_ollama_is_off(friday, monkeypatch, capsys):
    monkeypatch.setattr(F, "list_models", lambda: [])

    ui.startup_report()

    out = capsys.readouterr().out
    assert "[ollama] not reachable" in out


def test_startup_report_names_an_uninstalled_model(friday, monkeypatch, capsys):
    monkeypatch.setattr(F, "list_models", lambda: [{"name": "other:7b"}])
    monkeypatch.setitem(F.state, "model", "qwen3.5-9b-text")

    ui.startup_report()

    out = capsys.readouterr().out
    assert "not installed" in out
    assert "ollama pull qwen3.5-9b-text" in out
