"""The tracing layer: it must be quiet by default, safe when it fails, and
must never become a second transcript of the conversation.
"""

import json
import threading

import FRIDAY as F

# ---------------------------------------------------------------- dbg()


def test_dbg_writes_one_structured_record(friday, monkeypatch):
    monkeypatch.setitem(F._DEBUG, "on", True)
    monkeypatch.setitem(F.state, "turn", 4)

    F.dbg("tool", tool="read_file", ms=12, chars=340)

    lines = F.debug_file().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["event"] == "tool"
    assert record["turn"] == 4
    assert record["tool"] == "read_file"
    assert record["ms"] == 12 and record["chars"] == 340
    assert record["at"]                      # a timestamp, not a bare counter


def test_dbg_is_silent_until_tracing_is_switched_on(friday, monkeypatch):
    monkeypatch.setitem(F._DEBUG, "on", False)

    F.dbg("tool", tool="read_file")

    assert not F.debug_file().exists()


def test_dbg_survives_an_unwritable_trace_file(friday, monkeypatch, tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setitem(F._DEBUG, "on", True)
    monkeypatch.setattr(F, "DATA_DIR", blocker)      # debug_file() now has a file as parent

    F.dbg("tool", tool="read_file")                  # must not raise


def test_dbg_survives_values_it_cannot_serialise(friday, monkeypatch):
    monkeypatch.setitem(F._DEBUG, "on", True)
    cyclic = {}
    cyclic["self"] = cyclic

    F.dbg("probe", plain=object(), cycle=cyclic)     # must not raise


def test_dbg_is_safe_from_several_threads(friday, monkeypatch):
    """The UI serves turns and voice work on different threads."""
    monkeypatch.setitem(F._DEBUG, "on", True)

    def worker(index):
        for n in range(10):
            F.dbg("probe", worker=index, n=n)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    lines = F.debug_file().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 80
    assert all(json.loads(line)["event"] == "probe" for line in lines)


# ---------------------------------------------------------------- debug_tail()


def test_debug_tail_reports_nothing_before_the_first_trace(friday):
    assert "(no trace yet" in F.debug_tail()


def test_debug_tail_returns_the_newest_lines(friday, monkeypatch):
    monkeypatch.setitem(F._DEBUG, "on", True)
    for event in ("one", "two", "three", "four", "five"):
        F.dbg(event)

    tail = F.debug_tail(2)

    assert tail.count("\n") == 1
    assert json.loads(tail.splitlines()[-1])["event"] == "five"


def test_debug_tail_tolerates_a_bad_count(friday, monkeypatch):
    monkeypatch.setitem(F._DEBUG, "on", True)
    for event in ("one", "two", "three"):
        F.dbg(event)

    assert len(F.debug_tail("not a number").splitlines()) == 3
    assert len(F.debug_tail(None).splitlines()) == 3
    assert len(F.debug_tail(0).splitlines()) == 1       # never slice to nothing
    assert len(F.debug_tail(-3).splitlines()) == 1


def test_debug_tail_tolerates_lines_it_did_not_write(friday):
    path = F.debug_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json\n{broken\n", encoding="utf-8")

    assert F.debug_tail(5) == "not json\n{broken"


# ---------------------------------------------------------------- state_snapshot()


def test_state_snapshot_exposes_counters_not_content(friday, monkeypatch):
    monkeypatch.setitem(F.state, "summary", "SECRET-SUMMARY")
    monkeypatch.setitem(F.state, "untrusted",
                        [{"source": "example.com", "text": "SECRET-WEB"}])
    monkeypatch.setitem(F.state, "study",
                        {"slug": "dsa", "chunks": [{"text": "SECRET-DOC"}]})
    monkeypatch.setitem(F.state, "model", "test-model")
    monkeypatch.setitem(F.state, "ctx", 4096)

    snapshot = F.state_snapshot()

    assert "SECRET" not in repr(snapshot)
    assert "messages" not in snapshot and "summary" not in snapshot
    assert snapshot["study"] == "dsa"                 # the topic, not the lesson text
    assert snapshot["untrusted_sources"] == 1         # a count, not the sources
    assert snapshot["model"] == "test-model"
    assert snapshot["ctx"] == 4096


# ---------------------------------------------------------------- on / off


def test_debugging_can_be_switched_on_and_off(friday, monkeypatch):
    monkeypatch.setitem(F._DEBUG, "on", False)

    assert F.debugging() is False
    assert F.set_debug(True) is True
    assert F.debugging() is True
    F.dbg("probe")
    assert F.debug_file().exists()

    assert F.set_debug(False) is False
    assert F.debugging() is False
    before = F.debug_file().read_text(encoding="utf-8")
    F.dbg("probe")
    assert F.debug_file().read_text(encoding="utf-8") == before
