"""The shared turn policy: one implementation where there used to be two.

These pin the rules the console and the browser each implemented separately, so
a third copy cannot grow back unnoticed, and the shared sentences stay exactly
the text the model has been reading and the person has been seeing.
"""

import pytest

import FRIDAY as F

NEEDS_READ = "summarise the notes in that folder"
NEEDS_WEB = "latest gta 6 news"
PLAN_ONLY = "Let me check the files."
NEEDS_HISTORY = "what did we talk about yesterday"
NEUTRAL = "hello there"
SAME = "Same answer."


@pytest.fixture(autouse=True)
def _fresh_caches(friday):
    """The rules consult saved chats and the process-wide topic caches."""
    return friday


# ---------------------------------------------------------------- literals


def test_shared_sentences_are_unchanged():
    # Prompt text, not formatting: a different wording changes model behaviour.
    assert F.APPROVED_NUDGE == (
        "[PROGRESS] The user approved the action you promised last turn. "
        "Call the tool now instead of describing the plan again.")
    assert F.READ_NUDGE == (
        "[PROGRESS] You answered without reading anything. "
        "A filename is not its contents: call read_file on each file "
        "that matters, then base your summary only on the text it "
        "returns. If a file truly cannot be read, say so instead of "
        "guessing what it holds.")
    assert F.PLAN_NUDGE == (
        "[PROGRESS] You described an action but did not call a tool. "
        "Do it now, or answer with what you already have. Do not repeat the plan.")
    assert F.REPEAT_STOP_REPLY == (
        "I keep landing on the same answer, so I'll stop rather than "
        "repeat it. Ask me something narrower, or tell me what to change.")
    assert F.DUPLICATE_CALL == (
        "You already ran that exact call. Use the result above and try something different.")


def test_console_progress_lines_are_unchanged():
    assert F._RETRY_HINTS == {
        "read": "reading the files...", "web": "searching properly...",
        "plan": "doing it...", "repeat": "fresh answer..."}


# ---------------------------------------------------------------- start()


def test_approved_nudge_needs_a_promise_and_an_approval():
    assert F.TurnPolicy("yes, do it", "I'll scan those 3 folders now.").start() \
        .nudges == [F.APPROVED_NUDGE]
    # Two turns that must not nudge: no promise, and no approval.
    assert F.TurnPolicy("yes, do it", "The answer is 42.").start().nudges == []
    assert F.TurnPolicy(NEUTRAL, "I'll scan those 3 folders now.").start().nudges == []


# ---------------------------------------------------------------- retry()


def test_read_rule_nudges_once_then_the_refusal_settles_it():
    policy = F.TurnPolicy(NEEDS_READ, "").start()

    assert policy.retry("The notes are about overflow.") == "read"
    assert policy.nudges == [F.READ_NUDGE]

    assert policy.retry("still guessing") == ""       # one nudge only
    assert policy.settle("still guessing") == (F.NO_READ_REPLY, ["no_read"])


def test_web_rule_skips_a_turn_that_already_has_web_context():
    policy = F.TurnPolicy(NEEDS_WEB, "An older answer.",
                          web_ctx="[WEB NOW] something").start()

    assert policy.retry("from memory") == ""
    assert policy.settle("from memory") == ("from memory", [])


def test_web_rule_nudges_when_nothing_was_searched():
    policy = F.TurnPolicy(NEEDS_WEB, "from memory").start()

    assert policy.retry("from memory") == "web"
    assert policy.nudges == [F.WEB_NUDGE]


def test_plan_rule_uses_the_files_nudge_when_documents_are_loaded():
    without = F.TurnPolicy(PLAN_ONLY, "")
    assert without.retry(PLAN_ONLY) == "plan"
    assert without.nudges == [F.PLAN_NUDGE]

    with_files = F.TurnPolicy(PLAN_ONLY, "", file_ctx="[FILES NOW] text")
    assert with_files.retry(PLAN_ONLY) == "plan"
    assert with_files.nudges == [F.FILES_NUDGE]


def test_repeat_rule_withholds_the_previous_reply_for_one_retry():
    policy = F.TurnPolicy(NEUTRAL, SAME).start()

    assert policy.retry(SAME) == "repeat"
    assert policy.drop_repeat is True
    assert policy.nudges == [F.REPEAT_NUDGE]

    policy.drop_repeat = False                 # the loop consumes the flag
    assert policy.retry(SAME) == ""
    assert policy.settle(SAME) == (F.REPEAT_STOP_REPLY, ["repeat_stop"])


def test_asking_for_a_repeat_is_never_treated_as_repeating():
    policy = F.TurnPolicy("say that again", SAME).start()

    assert policy.retry(SAME) == ""
    assert policy.settle(SAME) == (SAME, [])


def test_the_rules_are_tried_in_their_original_order():
    both = "summarise the latest notes in that folder"
    policy = F.TurnPolicy(both, "").start()

    assert policy.retry("The notes are about overflow.") == "read"
    assert policy.retry("The notes are about overflow.") == "web"
    assert policy.nudges == [F.READ_NUDGE, F.WEB_NUDGE]


# ---------------------------------------------------------------- settle()


def test_a_no_read_refusal_outranks_the_repeat_notice():
    # Both fire, the later one wins, and the browser still reports the first.
    policy = F.TurnPolicy(NEEDS_READ, SAME).start()

    text, replaced = policy.settle(SAME)

    assert text == F.NO_READ_REPLY
    assert replaced == ["repeat_stop", "no_read"]


def test_a_missing_history_reply_outranks_the_repeat_notice():
    policy = F.TurnPolicy(NEEDS_HISTORY, SAME).start()

    assert policy.settle(SAME) == (F.NO_HISTORY_REPLY,
                                   ["repeat_stop", "no_history"])


# ---------------------------------------------------------------- tools off


def test_tools_off_suppresses_tool_nudges_but_keeps_the_repeat_guard():
    policy = F.TurnPolicy(NEEDS_READ, SAME, tools_on=False).start()

    assert policy.retry(SAME) == "repeat"       # not "read"
    assert policy.nudges == [F.REPEAT_NUDGE]
    assert policy.settle(SAME) == (F.REPEAT_STOP_REPLY, ["repeat_stop"])


def test_tools_off_does_not_claim_a_file_was_left_unread():
    policy = F.TurnPolicy(NEEDS_READ, "", tools_on=False).start()

    assert policy.settle("The notes are about overflow.") == \
        ("The notes are about overflow.", [])


# ---------------------------------------------------------------- tool_ran()


def test_tool_ran_records_history_and_file_evidence_comes_from_the_ledger(friday):
    # A file read is judged by its result in the turn's ledger, never by the shape
    # of the call: asking to read a file is not reading it.
    ledger = friday.EvidenceLedger()
    policy = friday.TurnPolicy(NEEDS_READ, "", ledger=ledger)
    policy.tool_ran("read_file", {"path": "notes.txt"})
    assert policy.read_happened is False

    ledger.note("notes.txt", "tool_read_full", "read_file", 120)
    assert policy.read_happened is True
    assert policy.retry("now it is read") == ""

    history = friday.TurnPolicy(NEEDS_HISTORY, "")
    history.tool_ran("search_chats", {"query": "yesterday"})
    assert history.history_checked is True
    assert history.settle("I found it") == ("I found it", [])


def test_file_context_alone_is_not_read_evidence(friday):
    policy = friday.TurnPolicy(NEEDS_READ, "", file_ctx="[FILES NOW] text")

    assert policy.read_happened is False
    assert policy.retry("The notes are about overflow.") == "read"
    assert policy.settle("The notes are about overflow.") == \
        (friday.NO_READ_REPLY, ["no_read"])
