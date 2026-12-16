"""Reading and writing files must not change their newline style or encoding."""


def test_lf_file_stays_lf(parth, tmp_path):
    p = tmp_path / "lf.txt"
    p.write_bytes(b"one\ntwo\n")
    assert parth.read_file(str(p)) == "one\ntwo\n"

    parth.write_file(str(p), "one\ntwo\nthree\n")

    assert p.read_bytes() == b"one\ntwo\nthree\n"


def test_crlf_file_stays_crlf(parth, tmp_path):
    p = tmp_path / "crlf.txt"
    p.write_bytes(b"one\r\ntwo\r\n")
    assert parth.read_file(str(p)) == "one\ntwo\n"

    parth.write_file(str(p), "one\ntwo\nthree\n")

    assert p.read_bytes() == b"one\r\ntwo\r\nthree\r\n"


def test_cp1252_file_round_trips(parth, tmp_path):
    p = tmp_path / "ansi.txt"
    p.write_bytes("café".encode("cp1252"))
    assert "café" in parth.read_file(str(p))

    parth.write_file(str(p), "café déjà vu\n")

    assert p.read_bytes() == "café déjà vu\n".encode("cp1252")


def test_utf8_bom_is_kept(parth, tmp_path):
    p = tmp_path / "bom.txt"
    p.write_bytes(b"\xef\xbb\xbfhello\n")
    assert parth.read_file(str(p)) == "hello\n"

    parth.write_file(str(p), "hello\nworld\n")

    data = p.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    assert data.endswith(b"world\n")


def test_binary_file_is_a_clear_error(parth, tmp_path):
    p = tmp_path / "blob.bin"
    p.write_bytes(b"MZ\x00\x01\x02binary")

    out = parth.read_file(str(p))

    assert out.startswith("ERROR") and "binary" in out


def test_new_file_defaults_to_utf8_lf(parth, tmp_path):
    p = tmp_path / "new.txt"

    parth.write_file(str(p), "café\n")

    assert p.read_bytes() == "café\n".encode("utf-8")


def test_unrepresentable_text_falls_back_to_utf8(parth, tmp_path):
    p = tmp_path / "ansi2.txt"
    p.write_bytes("plain".encode("cp1252"))
    parth.read_file(str(p))

    parth.write_file(str(p), "emoji 🙂\n")

    assert p.read_bytes().decode("utf-8") == "emoji 🙂\n"
