"""The tracing layer: it must be quiet by default, safe when it fails, and
must never become a second transcript of the conversation.
"""

import json
import threading

import PARTH as P

# ---------------------------------------------------------------- dbg()


def test_dbg_writes_one_structured_record(parth, monkeypatch):
    monkeypatch.setitem(P._DEBUG, "on", True)
    monkeypatch.setitem(P.state, "turn", 4)

    P.dbg("tool", tool="read_file", ms=12, chars=340)

    lines = P.debug_file().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["event"] == "tool"
    assert record["turn"] == 4
    assert record["tool"] == "read_file"
    assert record["ms"] == 12 and record["chars"] == 340
    assert record["at"]                      # a timestamp, not a bare counter


def test_dbg_is_silent_until_tracing_is_switched_on(parth, monkeypatch):
    monkeypatch.setitem(P._DEBUG, "on", False)

    P.dbg("tool", tool="read_file")

    assert not P.debug_file().exists()


def test_dbg_survives_an_unwritable_trace_file(parth, monkeypatch, tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setitem(P._DEBUG, "on", True)
    monkeypatch.setattr(P, "DATA_DIR", blocker)      # debug_file() now has a file as parent

    P.dbg("tool", tool="read_file")                  # must not raise


def test_dbg_survives_values_it_cannot_serialise(parth, monkeypatch):
    monkeypatch.setitem(P._DEBUG, "on", True)
    cyclic = {}
    cyclic["self"] = cyclic

    P.dbg("probe", plain=object(), cycle=cyclic)     # must not raise


def test_dbg_is_safe_from_several_threads(parth, monkeypatch):
    """The UI serves turns and voice work on different threads."""
    monkeypatch.setitem(P._DEBUG, "on", True)

    def worker(index):
        for n in range(10):
            P.dbg("probe", worker=index, n=n)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    lines = P.debug_file().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 80
    assert all(json.loads(line)["event"] == "probe" for line in lines)


# ---------------------------------------------------------------- debug_tail()


def test_debug_tail_reports_nothing_before_the_first_trace(parth):
    assert "(no trace yet" in P.debug_tail()


def test_debug_tail_returns_the_newest_lines(parth, monkeypatch):
    monkeypatch.setitem(P._DEBUG, "on", True)
    for event in ("one", "two", "three", "four", "five"):
        P.dbg(event)

    tail = P.debug_tail(2)

    assert tail.count("\n") == 1
    assert json.loads(tail.splitlines()[-1])["event"] == "five"


def test_debug_tail_tolerates_a_bad_count(parth, monkeypatch):
    monkeypatch.setitem(P._DEBUG, "on", True)
    for event in ("one", "two", "three"):
        P.dbg(event)

    assert len(P.debug_tail("not a number").splitlines()) == 3
    assert len(P.debug_tail(None).splitlines()) == 3
    assert len(P.debug_tail(0).splitlines()) == 1       # never slice to nothing
    assert len(P.debug_tail(-3).splitlines()) == 1


def test_debug_tail_tolerates_lines_it_did_not_write(parth):
    path = P.debug_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json\n{broken\n", encoding="utf-8")

    assert P.debug_tail(5) == "not json\n{broken"


# ---------------------------------------------------------------- state_snapshot()


def test_state_snapshot_exposes_counters_not_content(parth, monkeypatch):
    monkeypatch.setitem(P.state, "summary", "SECRET-SUMMARY")
    monkeypatch.setitem(P.state, "untrusted",
                        [{"source": "example.com", "text": "SECRET-WEB"}])
    monkeypatch.setitem(P.state, "study",
                        {"slug": "dsa", "chunks": [{"text": "SECRET-DOC"}]})
    monkeypatch.setitem(P.state, "model", "test-model")
    monkeypatch.setitem(P.state, "ctx", 4096)

    snapshot = P.state_snapshot()

    assert "SECRET" not in repr(snapshot)
    assert "messages" not in snapshot and "summary" not in snapshot
    assert snapshot["study"] == "dsa"                 # the topic, not the lesson text
    assert snapshot["untrusted_sources"] == 1         # a count, not the sources
    assert snapshot["model"] == "test-model"
    assert snapshot["ctx"] == 4096


# ---------------------------------------------------------------- on / off


def test_debugging_can_be_switched_on_and_off(parth, monkeypatch):
    monkeypatch.setitem(P._DEBUG, "on", False)

    assert P.debugging() is False
    assert P.set_debug(True) is True
    assert P.debugging() is True
    P.dbg("probe")
    assert P.debug_file().exists()

    assert P.set_debug(False) is False
    assert P.debugging() is False
    before = P.debug_file().read_text(encoding="utf-8")
    P.dbg("probe")
    assert P.debug_file().read_text(encoding="utf-8") == before
