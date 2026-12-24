"""N3: line, PDF page and PPTX slide ranges work the same in PARTH and NALA."""

import pytest

TEXT = "\n".join(f"line {i}" for i in range(1, 11)) + "\n"

PDF_PAGES = [
    (1, "Chapter one introduction."),
    (2, "Chapter two photosynthesis."),
    (3, "Chapter three respiration."),
    (4, "Chapter four genetics."),
    (5, "Chapter five ecology."),
]


def _fake_pdf_pages(_path):
    return list(PDF_PAGES), ""


def _fake_pptx_pages(_path):
    slides = [(i, f"Slide number {i} body.") for i in range(1, 6)]
    return slides, ""


def test_line_range_defaults_to_the_whole_file(parth, nala, tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text(TEXT, encoding="utf-8", newline="\n")

    assert parth.read_file(str(p)) == TEXT
    out = nala.read_file(str(p))
    assert "line 1" in out and "line 10" in out
    assert "1-10" in out


def test_line_ranges_agree_between_agents(parth, nala, tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text(TEXT, encoding="utf-8", newline="\n")

    p_out = parth.read_file(str(p), offset=3, limit=2)
    n_out = nala.read_file(str(p), offset=3, limit=2)

    for out in (p_out, n_out):
        assert "line 3" in out and "line 4" in out
        assert "line 2" not in out and "line 5" not in out


def test_line_range_boundaries_include_first_and_last_line(parth, nala, tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text(TEXT, encoding="utf-8", newline="\n")

    for out in (parth.read_file(str(p), offset=1, limit=1),
                nala.read_file(str(p), offset=1, limit=1)):
        assert "line 1" in out and "line 2" not in out
    for out in (parth.read_file(str(p), offset=10, limit=5),
                nala.read_file(str(p), offset=10, limit=5)):
        assert "line 10" in out and "line 9" not in out


def test_line_range_past_end_is_a_clear_error(parth, nala, tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text(TEXT, encoding="utf-8", newline="\n")

    for out in (parth.read_file(str(p), offset=11),
                nala.read_file(str(p), offset=11)):
        assert out.startswith("ERROR:")
        assert "only 10 lines" in out


@pytest.mark.parametrize("kwargs", [
    {"offset": 0}, {"offset": -1}, {"limit": 0}, {"limit": -3},
    {"offset": "abc"}, {"limit": "many"},
])
def test_invalid_line_ranges_are_rejected_by_both_agents(
        parth, nala, tmp_path, kwargs):
    p = tmp_path / "notes.txt"
    p.write_text(TEXT, encoding="utf-8", newline="\n")

    for out in (parth.read_file(str(p), **kwargs),
                nala.read_file(str(p), **kwargs)):
        assert out.startswith("ERROR:")
        assert "invalid range" in out.lower()


def test_nala_legacy_start_end_still_works(nala, tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text(TEXT, encoding="utf-8", newline="\n")

    out = nala.read_file(str(p), 3, 4)

    assert "line 3" in out and "line 4" in out
    assert "line 2" not in out and "line 5" not in out


def test_pdf_page_range_selects_only_the_requested_pages(
        parth, nala, tmp_path, monkeypatch):
    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(parth, "_extract_pages", _fake_pdf_pages)
    monkeypatch.setattr(nala, "_extract_document_pages", _fake_pdf_pages)

    p_out = parth.read_file(str(pdf), pages="2-3")
    n_out = nala.read_file(str(pdf), pages="2-3")

    for out in (p_out, n_out):
        assert "Chapter two" in out and "Chapter three" in out
        assert "Chapter one" not in out and "Chapter four" not in out
    assert parth.read_status(p_out)[0] == "snippet"


def test_pdf_single_page_boundary_and_past_end(parth, nala, tmp_path, monkeypatch):
    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(parth, "_extract_pages", _fake_pdf_pages)
    monkeypatch.setattr(nala, "_extract_document_pages", _fake_pdf_pages)

    for out in (parth.read_file(str(pdf), pages="1"),
                nala.read_file(str(pdf), pages="1")):
        assert "Chapter one" in out and "Chapter two" not in out
    # An end past the last page clamps to the last page.
    for out in (parth.read_file(str(pdf), pages="4-99"),
                nala.read_file(str(pdf), pages="4-99")):
        assert "Chapter four" in out and "Chapter five" in out
    for out in (parth.read_file(str(pdf), pages="6"),
                nala.read_file(str(pdf), pages="6")):
        assert out.startswith("ERROR:")
        assert "out of range" in out


@pytest.mark.parametrize("spec", ["0", "-1", "abc", "4-2", "1-2-3", "2,,3"])
def test_invalid_page_ranges_are_rejected_by_both_agents(
        parth, nala, tmp_path, monkeypatch, spec):
    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(parth, "_extract_pages", _fake_pdf_pages)
    monkeypatch.setattr(nala, "_extract_document_pages", _fake_pdf_pages)

    for out in (parth.read_file(str(pdf), pages=spec),
                nala.read_file(str(pdf), pages=spec)):
        assert out.startswith("ERROR:")
        assert "page range" in out.lower()


def test_pptx_slide_range_selects_only_the_requested_slides(
        parth, nala, tmp_path, monkeypatch):
    deck = tmp_path / "deck.pptx"
    deck.write_bytes(b"PK\x03\x04 fake")
    monkeypatch.setattr(parth, "_extract_pages", _fake_pptx_pages)
    monkeypatch.setattr(nala, "_extract_document_pages", _fake_pptx_pages)

    p_out = parth.read_file(str(deck), pages="2-4")
    n_out = nala.read_file(str(deck), pages="2-4")

    for out in (p_out, n_out):
        assert "Slide number 2" in out and "Slide number 4" in out
        assert "Slide number 1" not in out and "Slide number 5" not in out
        assert "out of range" not in out.lower()
        assert "slides 2-4 of 5" in out.lower()
    for out in (parth.read_file(str(deck), pages="9"),
                nala.read_file(str(deck), pages="9")):
        assert out.startswith("ERROR:")
        assert "out of range" in out


def test_pages_argument_is_rejected_for_plain_text_files(parth, nala, tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text(TEXT, encoding="utf-8", newline="\n")

    for out in (parth.read_file(str(p), pages="1"),
                nala.read_file(str(p), pages="1")):
        assert out.startswith("ERROR:")
        assert "pages" in out.lower()


def test_tool_schemas_and_dispatch_accept_ranges(parth, nala, tmp_path, monkeypatch):
    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(parth, "_extract_pages", _fake_pdf_pages)
    monkeypatch.setattr(nala, "_extract_document_pages", _fake_pdf_pages)
    p = tmp_path / "notes.txt"
    p.write_text(TEXT, encoding="utf-8", newline="\n")

    for module in (parth, nala):
        specs = getattr(module, "TOOLS", None) or module._ALL_SPECS
        tool = next(t for t in specs if t["function"]["name"] == "read_file")
        props = tool["function"]["parameters"]["properties"]
        for name in ("offset", "limit", "pages"):
            assert name in props, f"{module.__name__} schema missing {name}"

    p_out = parth.call_tool("read_file", {"path": str(p), "offset": "2", "limit": "2"})
    n_out = nala.call_tool("read_file", {"path": str(p), "offset": "2", "limit": "2"})
    for out in (p_out, n_out):
        assert "line 2" in out and "line 3" in out
        assert "line 1" not in out and "line 4" not in out

    p_pdf = parth.call_tool("read_file", {"path": str(pdf), "pages": "2"})
    n_pdf = nala.call_tool("read_file", {"path": str(pdf), "pages": "2"})
    for out in (p_pdf, n_pdf):
        assert "Chapter two" in out and "Chapter one" not in out


def test_page_range_full_default_is_unchanged(parth, nala, tmp_path, monkeypatch):
    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(parth, "_extract_pages", _fake_pdf_pages)
    monkeypatch.setattr(nala, "_extract_document_pages", _fake_pdf_pages)

    p_out = parth.read_file(str(pdf))
    n_out = nala.read_file(str(pdf))

    for out in (p_out, n_out):
        for page in PDF_PAGES:
            assert page[1].split()[1] in out
    assert parth.read_status(p_out)[0] == "full"
