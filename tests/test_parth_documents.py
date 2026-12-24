"""DOCX and PPTX extraction: real structure with the optional deps, clean fallback without."""

import sys

import pytest

# --------------------------------------------------------------------------- #
# N1: python-docx / python-pptx degrade cleanly when absent
# --------------------------------------------------------------------------- #


def test_docx_extraction_degrades_cleanly_without_python_docx(
        parth, tmp_path, monkeypatch):
    path = tmp_path / "notes.docx"
    path.write_bytes(b"PK\x03\x04 fake")
    monkeypatch.setitem(sys.modules, "docx", None)

    pages, err = parth._extract_pages(path)

    assert pages is None
    assert err == "DOCX needs python-docx: pip install python-docx"


def test_pptx_extraction_degrades_cleanly_without_python_pptx(
        parth, tmp_path, monkeypatch):
    path = tmp_path / "deck.pptx"
    path.write_bytes(b"PK\x03\x04 fake")
    monkeypatch.setitem(sys.modules, "pptx", None)

    pages, err = parth._extract_pages(path)

    assert pages is None
    assert err == "PPTX needs python-pptx: pip install python-pptx"


def test_docx_paragraphs_are_extracted_with_python_docx(parth, tmp_path):
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_paragraph("Cells are the basic unit of life.")
    path = tmp_path / "notes.docx"
    doc.save(str(path))

    pages, err = parth._extract_pages(path)

    assert err == ""
    assert len(pages) == 1
    assert "Cells are the basic unit of life." in pages[0][1]


def test_pptx_slide_text_is_extracted_with_python_pptx(parth, tmp_path):
    pptx = pytest.importorskip("pptx")
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(0, 0, 100, 100)
    box.text_frame.text = "Cell division creates two daughter cells."
    path = tmp_path / "deck.pptx"
    prs.save(str(path))

    pages, err = parth._extract_pages(path)

    assert err == ""
    assert len(pages) == 1
    assert "Cell division creates two daughter cells." in pages[0][1]
