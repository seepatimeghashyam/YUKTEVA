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
