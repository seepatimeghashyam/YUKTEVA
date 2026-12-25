"""N10: old history images become metadata placeholders, only recent bytes sent."""

from runtime.agents_backend import ConversationStore

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def test_agent_history_keeps_only_latest_image_metadata(tmp_path):
    store = ConversationStore(tmp_path / "conversations.json")
    conv = store.create_conversation("parth", "Images")
    for index, name in enumerate(("one.png", "two.jpg", "three.png"), start=1):
        store.append_user_message(
            conv["id"],
            f"u-{index}",
            f"photo {index}",
            attachments=[{"id": name, "kind": "image", "name": name}],
        )
        store.finish_assistant_done(conv["id"], f"a-{index}", f"ok {index}")

    history = store.agent_history(conv["id"])
    users = [m for m in history if m["role"] == "user"]

    assert "image" not in users[0] and "image_name" not in users[0]
    assert "one.png" in users[0]["content"]
    assert "image" not in users[1] and "image_name" not in users[1]
    assert "two.jpg" in users[1]["content"]
    assert users[2]["image"] == "three.png"
    assert users[2]["image_name"] == "three.png"
    assert users[2]["content"] == "photo 3"


def test_expand_images_only_resends_most_recent_image(parth):
    first = parth.save_attachment(PNG, "one.png")
    second = parth.save_attachment(PNG, "two.png")
    messages = [
        {"role": "user", "content": "first", "image": first, "image_name": "one.png"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "second", "image": second, "image_name": "two.png"},
    ]

    out = parth.expand_images(messages)

    assert "images" not in out[0]
    assert "image" not in out[0] and "image_name" not in out[0]
    assert "one.png" in out[0]["content"]
    assert out[2]["images"] == [PNG]
    assert "image" not in out[2] and "image_name" not in out[2]
