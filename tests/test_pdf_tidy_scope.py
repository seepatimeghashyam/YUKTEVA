"""N9: PDF tidying is scoped to PDFs and leaves code-like text untouched."""

CODE = (
    "def add(a, b):\n"
    "    total = a + b\n"
    "    return total\n"
    "\n"
    "\n"
    "if __name__ == \"__main__\":\n"
    "    print(add(1, 2))\n"
)


def test_tidy_pdf_text_leaves_code_like_text_unchanged(parth):
    assert parth.tidy_pdf_text(CODE) == CODE


def test_tidy_pdf_text_preserves_a_braced_code_listing(parth):
    code = (
        "function sum(a, b) {\n"
        "  return a + b;\n"
        "}\n"
        "\n"
        "console.log(sum(2, 3));\n"
    )

    assert parth.tidy_pdf_text(code) == code


def test_tidy_pdf_text_still_joins_normal_pdf_slide_tokens(parth):
    raw = "A\n0\n0\n1\n1\nB\n0\n1\n0\n1\n"

    out = parth.tidy_pdf_text(raw)

    assert "A 0 0 1 1 B 0 1 0 1" in " ".join(out.split())


def test_pdf_read_keeps_code_indentation_and_blank_lines(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "code.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(parth, "_extract_pages", lambda _p: ([(1, CODE)], ""))

    out = parth.read_file(str(pdf))

    assert "    total = a + b" in out
    assert "\n\n\nif __name__" in out
    assert "    print(add(1, 2))" in out


def test_pdf_read_still_tidies_prose(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "slides.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    raw = ("Parallel\nadders\ncompute\nthe\naddition\nof\ntwo\n"
           "binary\nnumbers\ncorrectly\n")

    monkeypatch.setattr(parth, "_extract_pages", lambda _p: ([(1, raw)], ""))

    out = parth.read_file(str(pdf))

    assert "Parallel adders compute the addition of two binary numbers correctly" in out


def test_docx_extraction_is_not_tidied(parth, tmp_path, monkeypatch):
    doc = tmp_path / "notes.docx"
    doc.write_bytes(b"PK\x03\x04 fake")
    pages = [(1, "Short line\nAnother short line")]
    monkeypatch.setattr(parth, "_extract_pages", lambda _p: (pages, ""))

    out = parth.read_file(str(doc))

    assert "Short line\nAnother short line" in out


def test_pptx_extraction_is_not_tidied(parth, tmp_path, monkeypatch):
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(b"PK\x03\x04 fake")
    pages = [(1, "Alpha\nBeta")]
    monkeypatch.setattr(parth, "_extract_pages", lambda _p: (pages, ""))

    out = parth.read_file(str(deck))

    assert "Alpha\nBeta" in out
