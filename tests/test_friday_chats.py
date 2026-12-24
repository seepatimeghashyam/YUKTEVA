"""FRIDAY chat store: create, resume, title, rename, delete, and order by recency."""

import time


def test_new_chat_is_saved_and_listed(parth):
    chat = parth.new_chat()

    rows = parth.list_saved_chats()

    assert [r["id"] for r in rows] == [chat["id"]]
    assert rows[0]["title"] == "New chat"


def test_messages_survive_save_and_load(parth):
    chat = parth.new_chat()
    chat["messages"] = [
        {"role": "user", "content": "explain eigenvectors"},
        {"role": "assistant", "content": "A vector that keeps its direction."},
    ]
    chat["title"] = parth.auto_title(chat["messages"])
    parth.save_chat(chat)

    loaded = parth.load_chat(chat["id"])

    assert [m["role"] for m in loaded["messages"]] == ["user", "assistant"]
    assert loaded["title"] == "explain eigenvectors"


def test_auto_title_truncates(parth):
    title = parth.auto_title([{"role": "user", "content": "a" * 120}])

    assert len(title) == 51  # 48 + "..."


def test_rename_chat(parth):
    chat = parth.new_chat()

    out = parth.rename_chat(chat["id"], "  Linear   algebra  ")

    assert out["title"] == "Linear algebra"
    assert parth.load_chat(chat["id"])["title"] == "Linear algebra"


def test_delete_chat(parth):
    chat = parth.new_chat()

    assert parth.delete_chat(chat["id"]) is True
    assert parth.load_chat(chat["id"]) is None
    assert parth.list_saved_chats() == []


def test_chats_are_listed_newest_first(parth):
    old = parth.new_chat("older")
    time.sleep(0.01)
    new = parth.new_chat("newer")

    assert [r["id"] for r in parth.list_saved_chats()] == [new["id"], old["id"]]


def test_search_chats_finds_resumed_conversation(parth):
    chat = parth.new_chat("Linear algebra")
    chat["messages"] = [
        {"role": "user", "content": "how do eigenvalues work"},
        {"role": "assistant", "content": "They scale an eigenvector."},
    ]
    parth.save_chat(chat)

    out = parth.search_chats("eigenvalues")

    assert "eigenvalues" in out


# ------------------------------------------- recall cache follows the chats


def test_saving_a_chat_invalidates_the_recall_cache(parth):
    query = "what did we talk about eigenvalues yesterday"
    assert parth.auto_chat_context(query) == parth.NO_HISTORY_NOTE

    chat = parth.new_chat("Algebra")
    chat["messages"] = [{"role": "user", "content": "explain eigenvalues please"}]
    parth.save_chat(chat)

    out = parth.auto_chat_context(query)
    assert "[CHATS NOW" in out
    assert "Algebra" in out


def test_deleting_a_chat_invalidates_the_recall_cache(parth):
    query = "what did we talk about eigenvalues yesterday"
    chat = parth.new_chat("Algebra")
    chat["messages"] = [{"role": "user", "content": "explain eigenvalues please"}]
    parth.save_chat(chat)
    assert "Algebra" in parth.auto_chat_context(query)

    assert parth.delete_chat(chat["id"]) is True

    assert parth.auto_chat_context(query) == parth.NO_HISTORY_NOTE


def test_externally_added_chat_is_seen_without_a_stale_cache(parth):
    import json

    query = "what did we talk about eigenvalues yesterday"
    assert parth.auto_chat_context(query) == parth.NO_HISTORY_NOTE

    parth.CHATS_DIR.mkdir(parents=True, exist_ok=True)
    (parth.CHATS_DIR / "c1.json").write_text(
        json.dumps({"id": "c1", "title": "Algebra", "messages": [
            {"role": "user", "content": "eigenvalues explained"}]}),
        encoding="utf-8")

    out = parth.auto_chat_context(query)
    assert "[CHATS NOW" in out
    assert "Algebra" in out


def test_chat_index_reuses_unchanged_files_and_sees_edits(parth, monkeypatch):
    import json

    chat = parth.new_chat("Algebra")
    chat["messages"] = [{"role": "user", "content": "explain eigenvalues please"}]
    parth.save_chat(chat)
    calls = []
    real = parth._entries_from_chat_data

    def spy(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(parth, "_entries_from_chat_data", spy)
    assert "eigenvalues" in parth.search_chats("eigenvalues")
    assert "eigenvalues" in parth.search_chats("eigenvalues")
    assert len(calls) == 1

    path = parth.CHATS_DIR / f"{chat['id']}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["messages"].append({"role": "user", "content": "greenfinch passage"})
    path.write_text(json.dumps(data), encoding="utf-8")

    assert "greenfinch" in parth.search_chats("greenfinch")
    assert len(calls) == 2


def test_search_chats_includes_title_and_timestamp(parth):
    chat = parth.new_chat("Algebra")
    chat["messages"] = [{"role": "user", "content": "explain eigenvalues please"}]
    parth.save_chat(chat)

    out = parth.search_chats("eigenvalues")

    stamp = parth._chat_when_label(chat["updated"])
    assert stamp
    assert f"[Algebra | {stamp}]" in out


# --------------------------------------------------------------------------- #
# N7: the current conversation and the current question are not evidence.
# --------------------------------------------------------------------------- #

def _eigen_chat(parth, title="Algebra"):
    chat = parth.new_chat(title)
    chat["messages"] = [
        {"role": "user", "content": "explain eigenvalues please"},
        {"role": "assistant", "content": "They scale an eigenvector."},
    ]
    parth.save_chat(chat)
    return chat


def test_search_chats_excludes_the_current_conversation(parth):
    chat = _eigen_chat(parth)

    out = parth.search_chats("eigenvalues", exclude_chat=chat["id"])

    assert "No past conversation" in out
    # The same search without the exclusion still finds it.
    assert "eigenvalues" in parth.search_chats("eigenvalues")


def test_a_message_that_is_the_current_question_is_not_a_hit(parth):
    # The question echoed back by another chat carries no history.
    chat = parth.new_chat("Scratch")
    chat["messages"] = [{"role": "user",
                         "content": "what did we talk about eigenvalues yesterday"}]
    parth.save_chat(chat)

    out = parth.auto_chat_context("what did we talk about eigenvalues yesterday")

    assert out == parth.NO_HISTORY_NOTE


def test_auto_chat_context_never_returns_the_current_chat(parth, monkeypatch):
    chat = _eigen_chat(parth)
    monkeypatch.setitem(parth.state, "conversation_id", chat["id"])

    out = parth.auto_chat_context("what did we talk about eigenvalues yesterday")

    assert out == parth.NO_HISTORY_NOTE


def test_the_recall_cache_is_keyed_by_conversation(parth, monkeypatch):
    query = "what did we talk about eigenvalues yesterday"
    chat = _eigen_chat(parth)

    # Inside the matching chat itself: its own messages are excluded, so the
    # answer is "no record of this".
    monkeypatch.setitem(parth.state, "conversation_id", chat["id"])
    assert parth.auto_chat_context(query) == parth.NO_HISTORY_NOTE

    # The same question from another conversation must not inherit that
    # cached refusal - here the saved chat is evidence.
    monkeypatch.setitem(parth.state, "conversation_id", "another-chat")
    out = parth.auto_chat_context(query)
    assert "[CHATS NOW" in out and "Algebra" in out


def test_the_document_context_cache_is_keyed_by_conversation(
        parth, monkeypatch):
    # Document context replays read evidence into the caller's ledger, so one
    # conversation's reads must not authorise another's claim.
    monkeypatch.setitem(parth.state, "conversation_id", "chat-a")
    seen = []
    real = parth._read_for_turn

    def spy(text, *args, **kwargs):
        seen.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(parth, "_read_for_turn", spy)
    parth.auto_file_context("read notes.txt")
    parth.auto_file_context("read notes.txt")
    assert len(seen) == 1                     # same conversation: one read

    monkeypatch.setitem(parth.state, "conversation_id", "chat-b")
    parth.auto_file_context("read notes.txt")
    assert len(seen) == 2                     # other conversation: reads again
