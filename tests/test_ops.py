"""Small operational guarantees: bounded logs, and a clear second launch."""

import socket

import NALA as N
import PARTH as P
import parth_ui as ui

LIMIT = 2_000_000


def test_parth_log_rotates_at_two_megabytes(parth, tmp_path, monkeypatch):
    log = tmp_path / "parth.log"
    monkeypatch.setattr(P, "LOG_FILE", log)
    log.write_bytes(b"x" * (LIMIT + 1))

    P.log("after rotation")

    assert log.stat().st_size < 200
    assert (tmp_path / "parth.log.1").exists()


def test_only_three_old_logs_are_kept(parth, tmp_path, monkeypatch):
    log = tmp_path / "f.log"
    monkeypatch.setattr(P, "LOG_FILE", log)

    for _ in range(4):
        log.write_bytes(b"y" * (LIMIT + 1))
        P.log("x")

    assert sorted(p.name for p in tmp_path.glob("f.log*")) == [
        "f.log", "f.log.1", "f.log.2", "f.log.3"]


def test_nala_log_rotates_too(nala, tmp_path, monkeypatch):
    log = tmp_path / "nala.log"
    monkeypatch.setattr(N, "LOG_FILE", log)
    log.write_bytes(b"z" * (LIMIT + 1))

    N.log("after rotation")

    assert log.stat().st_size < 200
    assert (tmp_path / "nala.log.1").exists()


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


def test_startup_report_says_when_ollama_is_off(parth, monkeypatch, capsys):
    monkeypatch.setattr(P, "list_models", lambda: [])

    ui.startup_report()

    out = capsys.readouterr().out
    assert "[ollama] not reachable" in out


def test_startup_report_names_an_uninstalled_model(parth, monkeypatch, capsys):
    monkeypatch.setattr(P, "list_models", lambda: [{"name": "other:7b"}])
    monkeypatch.setitem(P.state, "model", "qwen3.5-9b-text")

    ui.startup_report()

    out = capsys.readouterr().out
    assert "not installed" in out
    assert "ollama pull qwen3.5-9b-text" in out
