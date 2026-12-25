"""N6: overwrites inspect the existing file, reject binary, preserve format, check sha."""

import hashlib

import PARTH as P


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def test_parth_overwrite_without_prior_read_keeps_crlf_and_cp1252(parth, tmp_path):
    p = tmp_path / "notes.txt"
    p.write_bytes("café\r\nold\r\n".encode("cp1252"))

    out = parth.write_file(str(p), "café\r\nnew\r\n")

    assert out.startswith("Wrote")
    assert p.read_bytes() == "café\r\nnew\r\n".encode("cp1252")


def test_parth_overwrite_without_prior_read_keeps_utf8_bom(parth, tmp_path):
    p = tmp_path / "bom.txt"
    p.write_bytes(b"\xef\xbb\xbfold\n")

    parth.write_file(str(p), "new\n")

    assert p.read_bytes() == b"\xef\xbb\xbfnew\n"


def test_parth_overwrite_refuses_binary_existing_file(parth, tmp_path):
    p = tmp_path / "blob.bin"
    original = b"MZ\x00\x01\x02binary"
    p.write_bytes(original)
    prompts = []
    parth.state["confirm_ui"] = lambda prompt: prompts.append(prompt) or True

    out = parth.call_tool("write_file", {"path": str(p), "content": "text"})

    assert out.startswith("ERROR:") and "binary" in out
    assert p.read_bytes() == original
    assert prompts == []


def test_parth_write_file_expect_sha_rejects_stale_content(parth, tmp_path):
    p = tmp_path / "stale.txt"
    old = b"old content\n"
    p.write_bytes(old)
    p.write_bytes(b"changed on disk\n")

    out = parth.write_file(str(p), "new\n", expect_sha=_sha(old))

    assert out.startswith("ERROR:") and "changed on disk" in out
    assert p.read_bytes() == b"changed on disk\n"


def test_parth_write_file_expect_sha_accepts_matching_content(parth, tmp_path):
    p = tmp_path / "fresh.txt"
    current = b"current content\r\n"
    p.write_bytes(current)

    out = parth.write_file(str(p), "updated\n", expect_sha=_sha(current))

    assert out.startswith("Wrote")
    assert p.read_bytes() == b"updated\r\n"


def test_parth_write_file_tool_accepts_expect_sha(parth, tmp_path):
    tool = next(t for t in P.TOOLS if t["function"]["name"] == "write_file")
    assert "expect_sha" in tool["function"]["parameters"]["properties"]
    p = tmp_path / "tool.txt"
    current = b"one\n"
    p.write_bytes(current)

    out = parth.call_tool("write_file", {
        "path": str(p), "content": "two\n", "expect_sha": _sha(current)})

    assert out.startswith("Wrote")
    assert p.read_bytes() == b"two\n"


def test_nala_overwrite_refuses_binary_existing_file(nala, monkeypatch, tmp_path):
    nala.state["root"] = tmp_path
    nala.state.update(confirm=False, read_only=False)
    p = tmp_path / "blob.bin"
    original = b"MZ\x00\x01\x02binary"
    p.write_bytes(original)
    monkeypatch.setattr(nala, "ask_ok", lambda *a, **k: True)

    out = nala.write_file(str(p), "text")

    assert out.startswith("ERROR:") and "binary" in out
    assert p.read_bytes() == original
