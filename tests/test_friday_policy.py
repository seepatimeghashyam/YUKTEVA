"""The shared turn policy: one implementation where there used to be two.

These pin the rules the console and the browser each implemented separately, so
a third copy cannot grow back unnoticed, and the shared sentences stay exactly
the text the model has been reading and the person has been seeing.
"""

import pytest

import PARTH as P

NEEDS_READ = "summarise the notes in that folder"
NEEDS_WEB = "latest gta 6 news"
PLAN_ONLY = "Let me check the files."
NEEDS_HISTORY = "what did we talk about yesterday"
NEUTRAL = "hello there"
SAME = "Same answer."


@pytest.fixture(autouse=True)
def _fresh_caches(parth):
    """The rules consult saved chats and the process-wide topic caches."""
    return parth


# ---------------------------------------------------------------- literals


def test_shared_sentences_are_unchanged():
    # Prompt text, not formatting: a different wording changes model behaviour.
    assert P.APPROVED_NUDGE == (
        "[PROGRESS] The user approved the action you promised last turn. "
        "Call the tool now instead of describing the plan again.")
    assert P.READ_NUDGE == (
        "[PROGRESS] You answered without reading anything. "
        "A filename is not its contents: call read_file on each file "
        "that matters, then base your summary only on the text it "
        "returns. If a file truly cannot be read, say so instead of "
        "guessing what it holds.")
    assert P.PLAN_NUDGE == (
        "[PROGRESS] You described an action but did not call a tool. "
        "Do it now, or answer with what you already have. Do not repeat the plan.")
    assert P.REPEAT_STOP_REPLY == (
        "I keep landing on the same answer, so I'll stop rather than "
        "repeat it. Ask me something narrower, or tell me what to change.")
    assert P.DUPLICATE_CALL == (
        "You already ran that exact call. Use the result above and try something different.")


def test_console_progress_lines_are_unchanged():
    assert P._RETRY_HINTS == {
        "read": "reading the files...", "web": "searching properly...",
        "plan": "doing it...", "repeat": "fresh answer..."}


# ---------------------------------------------------------------- start()


def test_approved_nudge_needs_a_promise_and_an_approval():
    assert P.TurnPolicy("yes, do it", "I'll scan those 3 folders now.").start() \
        .nudges == [P.APPROVED_NUDGE]
    # Two turns that must not nudge: no promise, and no approval.
    assert P.TurnPolicy("yes, do it", "The answer is 42.").start().nudges == []
    assert P.TurnPolicy(NEUTRAL, "I'll scan those 3 folders now.").start().nudges == []


# ---------------------------------------------------------------- retry()


def test_read_rule_nudges_once_then_the_refusal_settles_it():
    policy = P.TurnPolicy(NEEDS_READ, "").start()

    assert policy.retry("The notes are about overflow.") == "read"
    assert policy.nudges == [P.READ_NUDGE]

    assert policy.retry("still guessing") == ""       # one nudge only
    assert policy.settle("still guessing") == (P.NO_READ_REPLY, ["no_read"])


def test_web_rule_skips_a_turn_that_already_has_web_context():
    policy = P.TurnPolicy(NEEDS_WEB, "An older answer.",
                          web_ctx="[WEB NOW] something").start()

    assert policy.retry("from memory") == ""
    assert policy.settle("from memory") == ("from memory", [])


def test_web_rule_nudges_when_nothing_was_searched():
    policy = P.TurnPolicy(NEEDS_WEB, "from memory").start()

    assert policy.retry("from memory") == "web"
    assert policy.nudges == [P.WEB_NUDGE]


def test_plan_rule_uses_the_files_nudge_when_documents_are_loaded():
    without = P.TurnPolicy(PLAN_ONLY, "")
    assert without.retry(PLAN_ONLY) == "plan"
    assert without.nudges == [P.PLAN_NUDGE]

    with_files = P.TurnPolicy(PLAN_ONLY, "", file_ctx="[FILES NOW] text")
    assert with_files.retry(PLAN_ONLY) == "plan"
    assert with_files.nudges == [P.FILES_NUDGE]


def test_repeat_rule_withholds_the_previous_reply_for_one_retry():
    policy = P.TurnPolicy(NEUTRAL, SAME).start()

    assert policy.retry(SAME) == "repeat"
    assert policy.drop_repeat is True
    assert policy.nudges == [P.REPEAT_NUDGE]

    policy.drop_repeat = False                 # the loop consumes the flag
    assert policy.retry(SAME) == ""
    assert policy.settle(SAME) == (P.REPEAT_STOP_REPLY, ["repeat_stop"])


def test_asking_for_a_repeat_is_never_treated_as_repeating():
    policy = P.TurnPolicy("say that again", SAME).start()

    assert policy.retry(SAME) == ""
    assert policy.settle(SAME) == (SAME, [])


def test_the_rules_are_tried_in_their_original_order():
    both = "summarise the latest notes in that folder"
    policy = P.TurnPolicy(both, "").start()

    assert policy.retry("The notes are about overflow.") == "read"
    assert policy.retry("The notes are about overflow.") == "web"
    assert policy.nudges == [P.READ_NUDGE, P.WEB_NUDGE]


# ---------------------------------------------------------------- settle()


def test_a_no_read_refusal_outranks_the_repeat_notice():
    # Both fire, the later one wins, and the browser still reports the first.
    policy = P.TurnPolicy(NEEDS_READ, SAME).start()

    text, replaced = policy.settle(SAME)

    assert text == P.NO_READ_REPLY
    assert replaced == ["repeat_stop", "no_read"]


def test_a_missing_history_reply_outranks_the_repeat_notice():
    policy = P.TurnPolicy(NEEDS_HISTORY, SAME).start()

    assert policy.settle(SAME) == (P.NO_HISTORY_REPLY,
                                   ["repeat_stop", "no_history"])


# ---------------------------------------------------------------- tools off


def test_tools_off_suppresses_tool_nudges_but_keeps_the_repeat_guard():
    policy = P.TurnPolicy(NEEDS_READ, SAME, tools_on=False).start()

    assert policy.retry(SAME) == "repeat"       # not "read"
    assert policy.nudges == [P.REPEAT_NUDGE]
    assert policy.settle(SAME) == (P.REPEAT_STOP_REPLY, ["repeat_stop"])


def test_tools_off_does_not_claim_a_file_was_left_unread():
    policy = P.TurnPolicy(NEEDS_READ, "", tools_on=False).start()

    assert policy.settle("The notes are about overflow.") == \
        ("The notes are about overflow.", [])


# ---------------------------------------------------------------- tool_ran()


def test_tool_ran_records_history_and_file_evidence_comes_from_the_ledger(parth):
    # A file read is judged by its result in the turn's ledger, never by the shape
    # of the call: asking to read a file is not reading it.
    ledger = parth.EvidenceLedger()
    policy = parth.TurnPolicy(NEEDS_READ, "", ledger=ledger)
    policy.tool_ran("read_file", {"path": "notes.txt"})
    assert policy.read_happened is False

    ledger.note("notes.txt", "tool_read_full", "read_file", 120)
    assert policy.read_happened is True
    assert policy.retry("now it is read") == ""

    history = parth.TurnPolicy(NEEDS_HISTORY, "")
    history.tool_ran("search_chats", {"query": "yesterday"})
    assert history.history_checked is True
    assert history.settle("I found it") == ("I found it", [])


def test_file_context_alone_is_not_read_evidence(parth):
    policy = parth.TurnPolicy(NEEDS_READ, "", file_ctx="[FILES NOW] text")

    assert policy.read_happened is False
    assert policy.retry("The notes are about overflow.") == "read"
    assert policy.settle("The notes are about overflow.") == \
        (parth.NO_READ_REPLY, ["no_read"])


# ---------------------------------------------------------------- B3: explicit target

# These read as contents requests, but name no concrete file, folder or
# attachment. They are not pushed to read_file and never replaced by the
# "give me the full path" refusal: the model may answer from general knowledge
# or from text already in the conversation.
GENERIC_CONTENTS_REQUESTS = (
    "summarize the document",
    "summarise a document",
    "summarise the pdf",
    "analyse the notes",
    "give me the contents of each document",
    "what is inside the document",
)


def test_generic_contents_requests_are_not_refused():
    answer = "A document is a written record of information."
    for text in GENERIC_CONTENTS_REQUESTS:
        assert P.asked_for_contents(text), text
        policy = P.TurnPolicy(text, "")
        assert policy.settle(answer) == (answer, []), text


def test_generic_contents_requests_are_not_pushed_to_read():
    for text in GENERIC_CONTENTS_REQUESTS:
        policy = P.TurnPolicy(text, "")
        assert policy.retry("An answer from general knowledge.") == "", text


def test_an_explicit_name_path_or_deictic_target_still_refuses():
    for text in ("read notes.txt",
                 r"summarise C:\notes\unit 4.pdf",
                 "summarise appendix b.docx",
                 "summarise every file in this folder",
                 "summarise the notes in that folder",
                 "open this pdf and summarise it"):
        policy = P.TurnPolicy(text, "")
        assert policy.retry("It covers memory.") == "read", text
        assert policy.settle("It covers memory.") == (P.NO_READ_REPLY, ["no_read"]), text


def test_an_attachment_on_the_current_turn_is_an_explicit_target():
    messages = [{"role": "user", "content": "summarise the document",
                 "image": "20260101-abc-page.png", "image_name": "page.png"}]
    policy = P.TurnPolicy("summarise the document", "", messages=messages)

    assert policy.settle("It covers memory.") == (P.NO_READ_REPLY, ["no_read"])


def test_an_earlier_turn_attachment_does_not_make_this_turn_explicit():
    messages = [
        {"role": "user", "content": "summarise the document",
         "image": "old.png", "image_name": "old.png"},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "summarise the document"},
    ]
    policy = P.TurnPolicy("summarise the document", "", messages=messages)

    answer = "A document is a written record."
    assert policy.settle(answer) == (answer, [])


def test_a_runtime_attachments_list_is_an_explicit_target():
    messages = [{"role": "user", "content": "summarise the document",
                 "attachments": [{"id": "img-1", "kind": "image", "name": "a.png"}]}]
    policy = P.TurnPolicy("summarise the document", "", messages=messages)

    assert policy.settle("It covers memory.") == (P.NO_READ_REPLY, ["no_read"])
