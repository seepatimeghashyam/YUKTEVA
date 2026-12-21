"""Small operational guarantees: bounded logs, and a clear second launch."""

import NALA as N
import PARTH as P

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
