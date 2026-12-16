"""The evidence ledger: a summary must come from files actually read in full.

The bug this closes: FRIDAY pre-read a folder's openings (or failed to read at
all) and then reported the files as read, and a model that called read_file on
one file could describe the others from their names. The ledger keeps the access
status and the retrieval method per file, per turn, so the app pre-reading a file
is never the same thing as the model calling read_file on it.

The ledger is owned by the turn, not by this module: two turns cannot share,
inherit or reset each other's evidence.
"""

import pytest

import friday_ui as ui

NEEDS_READ = "summarise the notes in that folder"


def _write(folder, name, text):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _clean_cache(friday):
    friday.forget_file_topic()
    yield friday
    friday.forget_file_topic()


def _opening_context(friday, *paths):
    """A stand-in for auto_file_context that records a folder-opening pre-read."""
    def fake(_query, _on_status=None, ledger=None):
        for path in paths:
            if ledger is not None:
                ledger.note(path, "opening", "app", 600)
        return "[FILES NOW - opening only]"
    return fake


# ---------------------------------------------------------------- access status


def test_folder_openings_are_not_full_reads(friday, tmp_path):
    notes = tmp_path / "notes"
    _write(notes, "ADLDCO_Unit4_Notes.txt", "Unit 4 : Structure of Computers")
    _write(notes, "ADLDCO_Unit5_Memory.txt", "Unit 5 : Memory System")
    ledger = friday.EvidenceLedger()

    out = friday.auto_file_context(
        f"{notes} summarise every file in this folder", ledger=ledger)

    assert out.startswith("[FILES NOW")
    snapshot = ledger.snapshot()
    assert snapshot["full"] == []
    assert {item["status"] for item in snapshot["partial"]} == {"opening"}
    policy = friday.TurnPolicy("summarise every file in this folder", "", ledger=ledger)
    assert policy.read_happened is False


def test_reading_one_file_does_not_count_as_reading_another(friday, tmp_path):
    one = _write(tmp_path, "unit 4.txt", "Unit 4 : Structure of Computers")
    two = _write(tmp_path, "unit 5.txt", "Unit 5 : Memory System")
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence("read_file", {"path": str(one)}, friday.read_file(one), ledger)
    ledger.note_unread(two, "requested but not opened")

    snapshot = ledger.snapshot()
    assert [item["path"] for item in snapshot["full"]] == [str(one.resolve())]
    assert snapshot["full"][0]["status"] == "tool_read_full"
    assert snapshot["full"][0]["method"] == "read_file"
    assert str(two.resolve()) in snapshot["unread"]


def test_a_failed_read_is_not_evidence(friday, tmp_path, monkeypatch):
    ledger = friday.EvidenceLedger()
    missing = tmp_path / "missing.txt"
    out = friday.call_tool("read_file", {"path": str(missing)})
    friday.note_tool_evidence("read_file", {"path": str(missing)}, out, ledger)

    assert ledger.has_full() is False
    assert str(missing.resolve()) in ledger.snapshot()["failed"]

    binary = tmp_path / "scan.txt"
    binary.write_bytes(b"abc\x00def")
    out = friday.call_tool("read_file", {"path": str(binary)})
    friday.note_tool_evidence("read_file", {"path": str(binary)}, out, ledger)
    assert "binary" in ledger.snapshot()["failed"][str(binary.resolve())]

    monkeypatch.setattr(friday, "MAX_FILE_BYTES", 10)
    big = _write(tmp_path, "big.txt", "x" * 100)
    out = friday.call_tool("read_file", {"path": str(big)})
    friday.note_tool_evidence("read_file", {"path": str(big)}, out, ledger)
    assert "limit" in ledger.snapshot()["failed"][str(big.resolve())]
    assert ledger.has_full() is False


def test_a_truncated_read_is_partial_not_full(friday, tmp_path, monkeypatch):
    monkeypatch.setattr(friday, "MAX_TOOL_CHARS", 100)
    big = _write(tmp_path, "big.txt", "x" * 500)
    ledger = friday.EvidenceLedger()

    out = friday.call_tool("read_file", {"path": str(big)})
    friday.note_tool_evidence("read_file", {"path": str(big)}, out, ledger)

    snapshot = ledger.snapshot()
    assert snapshot["full"] == []
    assert snapshot["partial"][0]["status"] == "snippet"


def test_a_failed_app_preload_is_reported_as_failed(friday, tmp_path):
    binary = tmp_path / "scan.txt"
    binary.write_bytes(b"abc\x00def")
    ledger = friday.EvidenceLedger()

    friday._file_block([binary], ledger=ledger)

    snapshot = ledger.snapshot()
    assert snapshot["full"] == []
    assert snapshot["partial"] == []
    assert str(binary.resolve()) in snapshot["failed"]


# ------------------------------------------------- a result that is not text


@pytest.mark.parametrize("result, why", [
    ("Tool error: denied - protected system or credential path: "
     "C:\\Users\\me\\.ssh\\id_rsa", "did not run"),
    ("Tool error: [WinError 5] Access is denied: 'C:\\notes\\notes.txt'",
     "did not run"),
    ("Confirmation needed: The action was not run.", "confirmed"),
    ("Cancelled by user.", "cancelled"),
    ("Unknown tool: read_file", "unknown tool"),
])
def test_a_harness_message_is_never_a_full_read(friday, tmp_path, result, why):
    # The model saw an explanation, not the file: a denial or a broken call
    # must never become evidence that the file was read.
    path = _write(tmp_path, "notes.txt", "the real body")
    labelled = friday.label_result("read_file", {"path": str(path)}, result)
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence("read_file", {"path": str(path)}, labelled, ledger)

    status, _chars, reason = friday.read_status(labelled)
    assert status == "failed"
    assert why in reason
    assert ledger.has_full() is False
    assert ledger.snapshot()["full"] == []
    assert str(path.resolve()) in ledger.snapshot()["failed"]


def test_the_turn_budget_replacement_is_never_a_full_read(friday, tmp_path):
    # trim_tool_output swaps the whole result - label and all - for a sentence
    # when the turn's tool budget is gone, so there is no file text to judge.
    path = _write(tmp_path, "notes.txt", "the real body")
    result, _spent = friday.trim_tool_output(
        "x" * 500, friday.MAX_TURN_TOOL_CHARS - 100)
    assert "Tool budget for this turn is used up" in result
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence("read_file", {"path": str(path)}, result, ledger)

    assert friday.read_status(result)[0] == "failed"
    assert ledger.has_full() is False
    assert str(path.resolve()) in ledger.snapshot()["failed"]


def test_a_denied_read_never_authorises_a_summary(friday, tmp_path):
    path = _write(tmp_path, "notes.txt", "the real body")
    denied = friday.label_result(
        "read_file", {"path": str(path)},
        "Tool error: denied - protected system or credential path: " + str(path))
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence("read_file", {"path": str(path)}, denied, ledger)

    policy = friday.TurnPolicy("read notes.txt", "", ledger=ledger).start()
    assert policy.read_happened is False
    assert policy.settle("The key starts with -----BEGIN") == \
        (friday.NO_READ_REPLY, ["no_read"])


def test_a_pdf_with_no_extractable_text_is_not_a_full_read(friday, tmp_path,
                                                           monkeypatch):
    # A scanned deck yields "[p1] [p2] ..." and nothing else: page markers are
    # a table of contents, not the document.
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(friday, "_extract_pages", lambda _p: ([(1, ""), (2, "")], ""))
    ledger = friday.EvidenceLedger()

    out = friday.call_tool("read_file", {"path": str(scan)})
    friday.note_tool_evidence("read_file", {"path": str(scan)}, out, ledger)

    status, _chars, reason = friday.read_status(out)
    assert status == "failed"
    assert reason == "no extractable text"
    assert ledger.has_full() is False
    assert str(scan.resolve()) in ledger.snapshot()["failed"]

    preload = friday.EvidenceLedger()
    friday._file_block([scan], ledger=preload)
    assert preload.snapshot()["full"] == []
    assert str(scan.resolve()) in preload.snapshot()["failed"]

    policy = friday.TurnPolicy("summarise scan.pdf", "", ledger=ledger).start()
    assert policy.settle("It is blank.") == (friday.NO_READ_REPLY, ["no_read"])


# ---------------------------------------------------------------- selection


def test_all_three_explicitly_named_files_are_selected(friday, tmp_path):
    notes = tmp_path / "notes"
    named = ["notes.txt", "solutions.txt", "appendix b.txt"]
    for name in named:
        _write(notes, name, f"real text for {name}")

    chosen, _others = friday._pick_documents(
        notes, "read notes.txt, solutions.txt and appendix b.txt")

    # Generic stems and the old two-file cap must not drop an explicit name.
    assert [p.name for p in chosen] == named


def test_explicitly_named_files_are_all_read_in_full(friday, tmp_path):
    notes = tmp_path / "notes"
    paths = [_write(notes, name, f"real text for {name}") for name in
             ("notes.txt", "solutions.txt", "appendix b.txt")]
    ledger = friday.EvidenceLedger()

    friday._file_block(paths, ledger=ledger)

    snapshot = ledger.snapshot()
    assert len(snapshot["full"]) == 3
    assert {item["status"] for item in snapshot["full"]} == {"app_preloaded_full"}


def test_a_short_name_does_not_match_inside_a_longer_one(friday, tmp_path):
    notes = tmp_path / "notes"
    _write(notes, "a.txt", "short name")
    _write(notes, "data.txt", "longer name")

    chosen, _others = friday._pick_documents(notes, "read data.txt")

    assert [p.name for p in chosen] == ["data.txt"]


# ---------------------------------------------------------------- cache


def test_cache_reuse_does_not_upgrade_evidence(friday, tmp_path):
    notes = tmp_path / "notes"
    _write(notes, "ADLDCO_Unit4_Notes.txt", "Unit 4 : Structure of Computers")
    query = f"{notes} summarise every file in this folder"
    first_ledger, second_ledger = friday.EvidenceLedger(), friday.EvidenceLedger()

    first = friday.auto_file_context(query, ledger=first_ledger)
    second = friday.auto_file_context(query, ledger=second_ledger)

    assert second == first
    snapshot = second_ledger.snapshot()
    assert snapshot["full"] == []
    assert snapshot["partial"]
    assert all(item["status"] == "opening" for item in snapshot["partial"])
    assert all(item["method"] == "cache" for item in snapshot["partial"])
    # The first turn's own record is not rewritten by the second turn's replay.
    assert all(item["method"] == "app" for item in first_ledger.snapshot()["partial"])


def test_a_cached_folder_index_keeps_the_files_it_did_not_show(friday, tmp_path,
                                                              monkeypatch):
    notes = tmp_path / "notes"
    for i in range(30):
        _write(notes, f"unit {i}.txt", f"Unit {i} body")
    query = f"{notes} summarise every file in this folder"
    monkeypatch.setattr(friday, "FILE_CONTEXT_CHARS", 400)

    first_ledger, second_ledger = friday.EvidenceLedger(), friday.EvidenceLedger()
    friday.auto_file_context(query, ledger=first_ledger)
    friday.auto_file_context(query, ledger=second_ledger)

    assert second_ledger.snapshot()["unread"]
    assert second_ledger.snapshot()["unread"] == first_ledger.snapshot()["unread"]


# ---------------------------------------------------------------- context line


def test_the_evidence_line_is_deterministic(friday, tmp_path):
    one = _write(tmp_path, "b.txt", "beta")
    two = _write(tmp_path, "a.txt", "alpha")
    first_ledger, second_ledger = friday.EvidenceLedger(), friday.EvidenceLedger()
    first_ledger.note(one, "app_preloaded_full", "app", 4)
    first_ledger.note(two, "snippet", "search_docs", 5)

    first = first_ledger.line()
    second_ledger.note(two, "snippet", "search_docs", 5)
    second_ledger.note(one, "app_preloaded_full", "app", 4)

    assert second_ledger.line() == first
    assert first.index("a.txt") < first.index("b.txt")


def test_no_document_access_adds_no_evidence_line(friday, monkeypatch):
    monkeypatch.setattr(friday, "memory_context", lambda q="": "")
    monkeypatch.setattr(friday, "auto_web_context", lambda q="": "")
    monkeypatch.setattr(friday, "auto_file_context",
                        lambda q, on_status=None, ledger=None: "")
    monkeypatch.setattr(friday, "auto_chat_context", lambda q="": "")
    monkeypatch.setattr(friday, "body_status", lambda: "CPU 1%")
    monkeypatch.setattr(friday, "_ram_warning", lambda: "")

    text = friday.context_message([{"role": "user", "content": "hi"}])["content"]
    empty = friday.EvidenceLedger()
    with_empty = friday.context_message([{"role": "user", "content": "hi"}],
                                        ledger=empty)["content"]

    assert "[EVIDENCE]" not in text
    assert "[EVIDENCE]" not in with_empty


def test_context_message_carries_the_evidence_line(friday, tmp_path, monkeypatch):
    path = _write(tmp_path, "notes.txt", "the actual notes")
    ledger = friday.EvidenceLedger()
    ledger.note(path, "app_preloaded_full", "app", 16)
    monkeypatch.setattr(friday, "memory_context", lambda q="": "")
    monkeypatch.setattr(friday, "auto_web_context", lambda q="": "")
    monkeypatch.setattr(friday, "auto_file_context",
                        lambda q, on_status=None, ledger=None: "")
    monkeypatch.setattr(friday, "auto_chat_context", lambda q="": "")
    monkeypatch.setattr(friday, "body_status", lambda: "CPU 1%")
    monkeypatch.setattr(friday, "_ram_warning", lambda: "")

    text = friday.context_message(
        [{"role": "user", "content": "read notes.txt"}], ledger=ledger)["content"]

    assert "[EVIDENCE]" in text
    assert "app_preloaded_full" in text
    assert str(path.resolve()) in text


def test_app_preload_is_never_labelled_read_file(friday, tmp_path):
    path = _write(tmp_path, "notes.txt", "the actual notes")
    ledger = friday.EvidenceLedger()

    friday._file_block([path], ledger=ledger)

    header = ledger.line().split("Rules:")[0]
    assert "app_preloaded_full via app" in header
    assert "read_file" not in header


# ---------------------------------------------------------------- the failures


def test_the_original_folder_survey_failure_is_prevented(friday, tmp_path):
    notes = tmp_path / "notes"
    _write(notes, "ADLDCO_Unit4_Notes.txt", "Unit 4 : Structure of Computers")
    _write(notes, "ADLDCO_Unit5_Memory.txt", "Unit 5 : Memory System")
    ledger = friday.EvidenceLedger()
    friday.auto_file_context(f"{notes} summarise every file in this folder", ledger=ledger)

    policy = friday.TurnPolicy(
        "summarise every file in this folder", "", ledger=ledger).start()

    # Openings are real text, so the answer is kept - but it must say what is missing.
    assert policy.retry("Unit 4 is about structure, Unit 5 is about memory.") == "read"
    text, replaced = policy.settle("Unit 4 is about structure, Unit 5 is about memory.")
    assert replaced == ["partial"]
    assert friday.PARTIAL_NOTE in text


def test_the_turn_four_false_provenance_claim_is_prevented(friday, tmp_path):
    paths = [_write(tmp_path, name, f"text {name}")
             for name in ("unit 4.txt", "unit 5.txt", "unit 6.txt")]
    ledger = friday.EvidenceLedger()
    for path in paths:
        ledger.note(path, "opening", "app", 600)

    line = ledger.line()
    header = line.split("Rules:")[0]
    assert "opening" in header
    assert "via read_file" not in header

    policy = friday.TurnPolicy(
        "summarise every file in this folder", "", ledger=ledger).start()
    text, replaced = policy.settle(
        "I called read_file on all three files and read each one in full.")

    assert replaced == ["partial"]
    assert friday.PARTIAL_NOTE in text


def test_a_complete_summary_is_allowed_after_every_file_is_read(friday, tmp_path):
    one = _write(tmp_path, "unit 4.txt", "Unit 4 : Structure of Computers")
    two = _write(tmp_path, "unit 5.txt", "Unit 5 : Memory System")
    ledger = friday.EvidenceLedger()
    friday._file_block([one, two], ledger=ledger)

    policy = friday.TurnPolicy(
        "summarise every file in this folder", "", ledger=ledger).start()
    answer = "Unit 4 covers structure of computers; Unit 5 covers the memory system."

    assert policy.read_happened is True
    assert policy.settle(answer) == (answer, [])


# ------------------------------------------------- mixed requested evidence

MIXED_REQUEST = "summarise syllabus.txt, unit1.txt and unit2.txt"


def _mixed(friday, tmp_path):
    """Two requested files read in full, and a third that is still required."""
    notes = tmp_path / "notes"
    syllabus = _write(notes, "syllabus.txt", "course plan")
    unit1 = _write(notes, "unit1.txt", "unit one body")
    unit2 = _write(notes, "unit2.txt", "unit two body")
    ledger = friday.EvidenceLedger()
    friday._file_block([syllabus, unit1], ledger=ledger)
    ledger.request([unit2])
    return ledger, unit2


def test_one_failed_requested_file_is_named_after_two_full_reads(friday, tmp_path):
    ledger, unit2 = _mixed(friday, tmp_path)
    ledger.note_failed(unit2, "binary")
    policy = friday.TurnPolicy(MIXED_REQUEST, "", ledger=ledger).start()
    answer = "The syllabus lists two units; unit 1 covers number systems."

    assert policy.read_happened is True
    text, replaced = policy.settle(answer)

    assert replaced == ["partial"]
    assert answer in text
    assert friday.PARTIAL_NOTE in text
    assert f"{unit2.resolve()} (failed)" in text


def test_one_unread_requested_file_is_named_after_two_full_reads(friday, tmp_path):
    ledger, unit2 = _mixed(friday, tmp_path)
    ledger.note_unread(unit2, "requested but not opened")
    policy = friday.TurnPolicy(MIXED_REQUEST, "", ledger=ledger).start()
    answer = "The syllabus lists two units; unit 1 covers number systems."

    text, replaced = policy.settle(answer)

    assert replaced == ["partial"]
    assert answer in text
    assert f"{unit2.resolve()} (unread)" in text


def test_one_partial_requested_file_is_named_after_two_full_reads(friday, tmp_path):
    ledger, unit2 = _mixed(friday, tmp_path)
    ledger.note(unit2, "snippet", "search_docs")
    policy = friday.TurnPolicy(MIXED_REQUEST, "", ledger=ledger).start()
    answer = "The syllabus lists two units; unit 1 covers number systems."

    text, replaced = policy.settle(answer)

    assert replaced == ["partial"]
    assert answer in text
    assert f"{unit2.resolve()} (snippet)" in text


def test_all_requested_files_full_lets_the_answer_stand(friday, tmp_path):
    notes = tmp_path / "notes"
    paths = [_write(notes, name, f"text of {name}")
             for name in ("syllabus.txt", "unit1.txt", "unit2.txt")]
    ledger = friday.EvidenceLedger()
    friday._file_block(paths, ledger=ledger)
    policy = friday.TurnPolicy(MIXED_REQUEST, "", ledger=ledger).start()
    answer = "All three files agree: two units, starting with number systems."

    assert policy.read_happened is True
    assert policy.settle(answer) == (answer, [])


def test_an_unrelated_unread_file_does_not_make_a_complete_answer_partial(
        friday, tmp_path):
    notes = tmp_path / "notes"
    syllabus = _write(notes, "syllabus.txt", "course plan")
    unit1 = _write(notes, "unit1.txt", "unit one body")
    other = _write(notes, "old-exam.txt", "last year's paper")
    ledger = friday.EvidenceLedger()
    friday._file_block([syllabus, unit1], [str(other)], ledger)

    policy = friday.TurnPolicy(
        "summarise syllabus.txt and unit1.txt", "", ledger=ledger).start()
    answer = "The syllabus lists two units; unit 1 covers number systems."

    assert ledger.has_full() is True
    assert ledger.snapshot()["unread"]
    assert str(other.resolve()) not in ledger.requested
    assert policy.settle(answer) == (answer, [])


def test_others_are_recorded_against_the_folder_not_the_cwd(friday, tmp_path,
                                                            monkeypatch):
    notes = tmp_path / "notes"
    _write(notes, "unit4.txt", "Unit 4 : Structure of Computers")
    _write(notes, "unit4b.txt", "Unit 4 part B : Instruction Set")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setitem(friday.state, "cwd", elsewhere)
    friday.remember_dir(notes)
    ledger = friday.EvidenceLedger()

    friday.auto_file_context("summarise unit4.txt and every other file here",
                             ledger=ledger)

    snapshot = ledger.snapshot()
    # The chooser's leftovers are files of `notes`, whatever the chat's cwd is.
    assert str((notes / "unit4b.txt").resolve()) in snapshot["unread"]
    assert str((elsewhere / "unit4b.txt").resolve()) not in snapshot["unread"]
    assert str((notes / "unit4b.txt").resolve()) in ledger.requested
    assert str((elsewhere / "unit4b.txt").resolve()) not in ledger.requested


def test_an_empty_ledger_never_authorises_a_summary(friday):
    # No verified full read means no summary of contents, even when a file
    # context block was produced: file_ctx is not read evidence.
    empty = friday.TurnPolicy(NEEDS_READ, "", file_ctx="[FILES NOW] openings")

    assert empty.read_happened is False
    assert empty.settle("The notes are about overflow.") == \
        (friday.NO_READ_REPLY, ["no_read"])


# ----------------------------------------------- requirements from tool reads
# The app does not always select the files: when the model reads by tool, the
# file it chose is still required by this task, so a later miss is named.

def _tool_read(friday, ledger, path):
    """Record one completed read_file call the way the transports do."""
    out = friday.call_tool("read_file", {"path": str(path)})
    friday.note_tool_evidence("read_file", {"path": str(path)}, out, ledger)
    return out


def test_a_failed_tool_read_is_named_after_two_full_tool_reads(friday, tmp_path):
    notes = tmp_path / "notes"
    syllabus = _write(notes, "syllabus.txt", "course plan")
    unit1 = _write(notes, "unit1.txt", "unit one body")
    unit2 = notes / "unit2.txt"          # never written: the read cannot succeed
    ledger = friday.EvidenceLedger()
    _tool_read(friday, ledger, syllabus)
    _tool_read(friday, ledger, unit1)
    _tool_read(friday, ledger, unit2)

    assert sorted(ledger.requested) == sorted(
        str(path.resolve()) for path in (syllabus, unit1, unit2))
    policy = friday.TurnPolicy(MIXED_REQUEST, "", ledger=ledger).start()
    answer = "The syllabus lists two units; unit 1 covers number systems."

    assert policy.read_happened is True
    text, replaced = policy.settle(answer)

    assert replaced == ["partial"]
    assert answer in text
    assert friday.PARTIAL_NOTE in text
    assert f"{unit2.resolve()} (failed)" in text
    assert f"{syllabus.resolve()} (" not in text


def test_a_snipped_tool_read_is_named_after_two_full_tool_reads(friday, tmp_path,
                                                                monkeypatch):
    monkeypatch.setattr(friday, "MAX_TOOL_CHARS", 60)
    notes = tmp_path / "notes"
    syllabus = _write(notes, "syllabus.txt", "course plan")
    unit1 = _write(notes, "unit1.txt", "one body " * 40)
    ledger = friday.EvidenceLedger()
    _tool_read(friday, ledger, syllabus)
    _tool_read(friday, ledger, unit1)

    policy = friday.TurnPolicy("summarise syllabus.txt and unit1.txt", "",
                               ledger=ledger).start()
    text, replaced = policy.settle("The syllabus lists two units.")

    assert replaced == ["partial"]
    assert f"{unit1.resolve()} (snippet)" in text


def test_all_tool_reads_full_lets_the_answer_stand(friday, tmp_path):
    notes = tmp_path / "notes"
    paths = [_write(notes, name, f"text of {name}")
             for name in ("syllabus.txt", "unit1.txt", "unit2.txt")]
    ledger = friday.EvidenceLedger()
    for path in paths:
        _tool_read(friday, ledger, path)

    policy = friday.TurnPolicy(MIXED_REQUEST, "", ledger=ledger).start()
    answer = "All three files agree: two units, starting with number systems."

    assert policy.read_happened is True
    assert policy.settle(answer) == (answer, [])


def test_a_failed_content_read_command_is_named_after_a_full_one(friday, tmp_path):
    good = _write(tmp_path, "syllabus.txt", "course plan")
    bad = _write(tmp_path, "unit2.txt", "body the command never returned")
    ok_cmd = f'Get-Content "{good}"'
    bad_cmd = f'Get-Content "{bad}"'
    ledger = friday.EvidenceLedger()
    friday.note_tool_evidence(
        "run_command", {"command": ok_cmd},
        _command_result(friday, ok_cmd, good.read_text(encoding="utf-8")), ledger)
    friday.note_tool_evidence(
        "run_command", {"command": bad_cmd},
        _command_result(friday, bad_cmd, "cannot find the path", code=1), ledger)

    policy = friday.TurnPolicy("summarise syllabus.txt and unit2.txt", "",
                               ledger=ledger).start()
    text, replaced = policy.settle("The syllabus lists two units.")

    assert replaced == ["partial"]
    assert f"{bad.resolve()} (failed)" in text
    assert f"{good.resolve()} (" not in text


def test_a_search_docs_hit_is_not_a_requirement(friday):
    # A source the search chose is not a file this task asked to read: naming
    # it as missing would make every incidental hit a partial answer.
    ledger = friday.EvidenceLedger()
    friday.note_tool_evidence(
        "search_docs", {"query": "overflow"},
        "[source: C:\\notes\\unit9.txt p2]\nBinary addition wraps around.", ledger)

    snapshot = ledger.snapshot()
    assert snapshot["requested"] == []
    assert [item["status"] for item in snapshot["partial"]] == ["snippet"]
    # Nothing was requested, so the hit is not named as missing material.
    text, replaced = friday.TurnPolicy(NEEDS_READ, "", ledger=ledger).settle(
        "The notes are about overflow.")
    assert replaced == ["partial"]
    assert friday.PARTIAL_NOTE in text
    assert "Not fully read" not in text


def test_a_snippet_ledger_keeps_the_answer_but_names_what_is_missing(friday):
    written = friday.EvidenceLedger()
    written.note("notes.txt", "snippet", "app", 40)
    policy = friday.TurnPolicy(NEEDS_READ, "", file_ctx="[FILES NOW] openings",
                               ledger=written)

    assert policy.read_happened is False
    text, replaced = policy.settle("The notes are about overflow.")

    assert replaced == ["partial"]
    assert friday.PARTIAL_NOTE in text


# ---------------------------------------------------------------- isolation


def test_interleaved_turns_do_not_share_evidence(friday, tmp_path):
    first_note = _write(tmp_path, "first.txt", "first body")
    second_note = _write(tmp_path, "second.txt", "second body")
    first, second = friday.EvidenceLedger(), friday.EvidenceLedger()

    friday._file_block([first_note], ledger=first)
    friday._file_block([second_note], ledger=second)

    assert [item["path"] for item in first.snapshot()["full"]] == \
        [str(first_note.resolve())]
    assert [item["path"] for item in second.snapshot()["full"]] == \
        [str(second_note.resolve())]
    # A second turn reading a different file proves nothing about the first.
    first.reset()
    assert first.snapshot()["full"] == []
    assert second.snapshot()["full"]
    # Resetting one turn never authorises or clears another.
    assert friday.TurnPolicy(NEEDS_READ, "", ledger=first).read_happened is False
    assert friday.TurnPolicy(NEEDS_READ, "", ledger=second).read_happened is True


def test_a_new_turn_does_not_touch_the_callers_ledger(friday, tmp_path):
    note = _write(tmp_path, "notes.txt", "the actual notes")
    mine, theirs = friday.EvidenceLedger(), friday.EvidenceLedger()
    friday._file_block([note], ledger=mine)
    friday._file_block([note], ledger=theirs)

    friday.new_turn()

    assert mine.snapshot()["full"]
    assert theirs.snapshot()["full"]


# ---------------------------------------------------------------- run_command

def _command_result(friday, command, body, code=0):
    return friday.label_result("run_command", {"command": command},
                               f"{body}\n[exit code {code}]")


@pytest.mark.parametrize("command, path", [
    ('Get-Content "C:\\notes\\a.txt"', "C:\\notes\\a.txt"),
    ('gc "C:\\notes\\a.txt"', "C:\\notes\\a.txt"),
    ("cat notes.txt", "notes.txt"),
    ('cat "C:\\Program Files\\my notes.txt"',
     "C:\\Program Files\\my notes.txt"),
    ('gc "/home/me/my notes.txt"', "/home/me/my notes.txt"),
    ('cat "a \\"quoted\\" b.txt"', 'a "quoted" b.txt'),
    ("cat 'my notes.txt'", "my notes.txt"),
    ("cat 'it''s.txt'", "it's.txt"),
])
def test_a_plain_content_read_command_names_its_file(friday, command, path):
    assert friday.command_read_target(command) == path


@pytest.mark.parametrize("command", [
    # shell operators and chaining
    "cat file & another_command",
    "cat file && another_command",
    "cat file; another_command",
    "cat file | more",
    "cat file > copy",
    "cat file < input",
    "cat file\nanother_command",
    "cat file\r\nanother_command",
    # expansions and dynamic arguments
    "cat $(command)",
    "cat `command`",
    "cat $env:USERPROFILE",
    "cat %USERPROFILE%\\notes.txt",
    "cat @args",
    "cat (Get-Content x)",
    "cat {notes.txt}",
    # commas have shell meaning in several argument contexts
    "cat a,b",
    'cat "a,b.txt"',
    'cat "a@b.txt"',
    # flags, globs and extra words
    "cat a.txt b.txt",
    "cat -n notes.txt",
    "Get-Content -Path notes.txt",
    "Get-Content -TotalCount 5 notes.txt",
    "cat *.txt",
    "cat notes?.txt",
    "cat [ab].txt",
    # malformed or reinterpreted quoting
    'cat "notes.txt',
    "cat 'notes.txt",
    'cat "notes.txt"extra',
    'cat notes"x".txt',
    "cat ''",
    # other commands entirely
    "type notes.txt",
    "dir notes",
    "git status",
])
def test_no_other_command_names_a_file(friday, command):
    assert friday.command_read_target(command) == ""


def test_a_complete_content_read_command_is_evidence(friday, tmp_path):
    note = _write(tmp_path, "my notes.txt", "line one\nline two")
    command = f'Get-Content "{note}"'
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence(
        "run_command", {"command": command},
        _command_result(friday, command, note.read_text(encoding="utf-8")), ledger)

    snapshot = ledger.snapshot()
    assert [item["path"] for item in snapshot["full"]] == [str(note.resolve())]
    assert snapshot["full"][0]["method"] == "run_command"


@pytest.mark.parametrize("command", [
    "cat file & another_command",
    "cat file && another_command",
    "cat $(command)",
    "cat `command`",
    "cat $env:USERPROFILE",
    "cat file\nanother_command",
    "cat (Get-Content x)",
    "cat file; another_command",
    "cat a,b",
    "cat @args",
    'cat "a,b.txt"',
    'cat "a@b.txt"',
    'cat "notes.txt',
    'cat "notes.txt"extra',
])
def test_a_rejected_command_never_records_full_evidence(friday, command):
    # Even output that looks exactly like a whole file proves nothing when the
    # command itself could have produced it from anywhere.
    body = "the whole file, line one\nthe whole file, line two"
    result = _command_result(friday, command, body)
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence("run_command", {"command": command}, result, ledger)

    assert ledger.active() is False
    assert ledger.has_full() is False


def test_a_trimmed_content_read_command_is_partial(friday, tmp_path):
    note = _write(tmp_path, "notes.txt", "line one\nline two")
    command = f"cat {note}"
    body = "line one\n...[trimmed: 400 chars total, turn budget reached]"
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence(
        "run_command", {"command": command},
        _command_result(friday, command, body), ledger)

    snapshot = ledger.snapshot()
    assert snapshot["full"] == []
    assert snapshot["partial"][0]["status"] == "snippet"


def test_a_failed_content_read_command_is_not_evidence(friday, tmp_path):
    note = tmp_path / "missing.txt"
    command = f"cat {note}"
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence(
        "run_command", {"command": command},
        _command_result(friday, command, f"cat: {note}: No such file", 1), ledger)

    snapshot = ledger.snapshot()
    assert snapshot["full"] == []
    assert snapshot["partial"] == []
    assert "exit code 1" in snapshot["failed"][str(note.resolve())]


def test_an_unreported_exit_code_is_not_evidence(friday, tmp_path):
    note = _write(tmp_path, "notes.txt", "line one")
    command = f"cat {note}"
    ledger = friday.EvidenceLedger()

    friday.note_tool_evidence(
        "run_command", {"command": command},
        friday.label_result("run_command", {"command": command}, "line one"), ledger)

    assert "no exit code reported" in ledger.snapshot()["failed"][str(note.resolve())]


def test_other_commands_are_never_file_evidence(friday):
    ledger = friday.EvidenceLedger()
    result = _command_result(friday, "git status", "nothing to commit")

    friday.note_tool_evidence("run_command", {"command": "git status"}, result, ledger)

    assert ledger.active() is False


# ---------------------------------------------------------------- transports


class _Msg:
    def __init__(self, content="", tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []


class _Chunk:
    prompt_eval_count = 12
    eval_count = 4

    def __init__(self, content=""):
        self.message = _Msg(content)


def _scripted(*texts):
    calls = []

    def stream(**_kw):
        calls.append(_kw)
        yield _Chunk(texts[len(calls) - 1])

    stream.calls = calls
    return stream


def test_the_console_path_names_partial_reads(friday, tmp_path, monkeypatch):
    note = _write(tmp_path, "unit 4.txt", "Unit 4 : Structure of Computers")
    calls = []
    monkeypatch.setattr(friday, "auto_file_context", _opening_context(friday, note))
    monkeypatch.setattr(friday, "auto_web_context", lambda *a, **k: "")
    monkeypatch.setattr(friday, "speak", lambda *a, **k: None)

    def fake_stream(_messages, _extra="", _ledger=None):
        calls.append(1)
        return "I read every file in full.", []

    monkeypatch.setattr(friday, "stream_reply", fake_stream)

    history = friday.console_turn([], "summarise every file in this folder")

    assert len(calls) == 2                 # nudged once before the guess was settled
    assert friday.PARTIAL_NOTE in history[-1]["content"]


def test_the_browser_path_names_partial_reads(friday, tmp_path, monkeypatch):
    note = _write(tmp_path, "unit 4.txt", "Unit 4 : Structure of Computers")
    monkeypatch.setattr(ui, "STATE", {"chat_id": None, "messages": [], "summary": ""})
    monkeypatch.setattr(ui, "persist_chat", lambda *a, **k: None)
    monkeypatch.setattr(friday, "can_see_images", lambda: False)
    monkeypatch.setattr(friday, "auto_file_context", _opening_context(friday, note))
    monkeypatch.setattr(friday, "auto_web_context", lambda *a, **k: "")
    monkeypatch.setattr(friday, "context_message",
                        lambda *a, **k: {"role": "system", "content": ""})
    monkeypatch.setattr(friday, "chat_stream",
                        _scripted("I read every file in full.",
                                  "Still only the openings."))

    text, _trace = ui.run_turn("summarise every file in this folder")

    assert friday.PARTIAL_NOTE in text


# ---------------------------------------------- surveys, empties, cut markers
# Phase-2 findings C13-C15: a chosen+survey turn requested only the file the
# chooser named (so settlement claimed completeness while the rest of the
# folder was never asked for), an empty read was judged a failure, and a
# substring cut-check demoted any path containing "truncated".


def test_a_folder_survey_requests_every_file_not_only_the_chosen_one(friday,
                                                                    tmp_path):
    notes = tmp_path / "notes"
    for i in range(6):
        _write(notes, f"unit {i}.txt", f"Unit {i} content words.")
    ledger = friday.EvidenceLedger()

    friday.auto_file_context(
        f"{notes} summarise unit 3 and every file in this folder", ledger=ledger)

    # Every file of the folder is required by the task, not just the named one.
    assert len(ledger.requested) == 6
    gaps = ledger.requested_gaps()
    assert len(gaps) == 5
    assert all(why == "unread" for _path, why in gaps)
    policy = friday.TurnPolicy(
        "summarise unit 3 and every file in this folder", "", ledger=ledger)
    text, replaced = policy.settle("Unit 3 covers alpha.")

    assert replaced == ["partial"]
    assert "Not fully read" in text


def test_an_empty_file_read_is_full_evidence_flagged_empty(friday, tmp_path):
    # Owner policy: a successfully read empty file is full retrieval evidence,
    # never a failed read - but it stays flagged EMPTY and cannot stand in for
    # the contents a substantive question needs.
    empty = _write(tmp_path, "empty.txt", "")
    ledger = friday.EvidenceLedger()
    out = friday.label_result(
        "read_file", {"path": str(empty)}, friday.read_file(empty))

    assert friday.read_status(out)[0] == "empty"
    friday.note_tool_evidence("read_file", {"path": str(empty)}, out, ledger)

    snapshot = ledger.snapshot()
    assert [item["status"] for item in snapshot["full"]] == ["tool_read_empty"]
    assert snapshot["failed"] == {}
    assert ledger.has_full() is True
    # The retrieval request is satisfied - the file really was fetched - while
    # the EMPTY flag and rule tell the model it can never answer from it.
    ledger.request([empty])
    assert ledger.requested_complete() is True
    assert "EMPTY" in ledger.line()
    assert "EMPTY" in friday._EVIDENCE_RULES


def test_an_empty_command_output_is_full_evidence_flagged_empty(friday, tmp_path):
    empty = _write(tmp_path, "empty.txt", "")
    command = f'Get-Content "{empty}"'
    ledger = friday.EvidenceLedger()
    result = _command_result(friday, command, "")

    assert friday.command_status(result)[0] == "empty"
    friday.note_tool_evidence("run_command", {"command": command}, result, ledger)

    snapshot = ledger.snapshot()
    assert [item["status"] for item in snapshot["full"]] == ["tool_read_empty"]
    assert snapshot["failed"] == {}


def test_an_empty_file_preload_is_labelled_empty_in_the_prompt(friday, tmp_path):
    empty = _write(tmp_path, "empty.txt", "")
    ledger = friday.EvidenceLedger()

    out = friday._file_block([empty], ledger=ledger)

    assert "EMPTY" in out
    assert [item["status"] for item in ledger.snapshot()["full"]] == \
        ["app_preloaded_empty"]
    assert ledger.snapshot()["failed"] == {}


def test_a_path_containing_truncated_does_not_demote_a_full_read(friday):
    # The old substring check matched anywhere in the result, so a file called
    # "truncated draft.txt" made a complete read look budget-cut.
    labelled = "[read_file] C:\\notes\\truncated draft.txt\nthe actual body"

    assert friday.read_status(labelled)[0] == "full"


def test_a_path_containing_truncated_does_not_demote_a_full_command(friday):
    labelled = _command_result(
        friday, "Get-Content truncated notes.txt", "the actual body")

    assert friday.command_status(labelled)[0] == "full"


def test_a_real_cut_marker_is_still_a_snippet(friday):
    read = "the opening lines\n...[truncated: 9000 chars total]"
    trimmed = ("the opening lines\n"
               "...[trimmed: 9000 chars total, turn budget reached]")
    command = "dir listing\n...[truncated, 9000 chars total]\n[exit code 0]"

    assert friday.read_status(read)[0] == "snippet"
    assert friday.read_status(trimmed)[0] == "snippet"
    assert friday.command_status(command)[0] == "snippet"
