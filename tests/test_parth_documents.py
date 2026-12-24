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


# --------------------------------------------------------------------------- #
# N2: DOCX/PPTX structure - tables, headers/footers and grouped shapes
# --------------------------------------------------------------------------- #


def test_docx_tables_are_extracted_in_reading_order(parth, tmp_path):
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_paragraph("Introduction paragraph.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Organ"
    table.cell(0, 1).text = "Function"
    table.cell(1, 0).text = "Heart"
    table.cell(1, 1).text = "Pumps blood"
    doc.add_paragraph("Closing paragraph.")
    path = tmp_path / "notes.docx"
    doc.save(str(path))

    pages, err = parth._extract_pages(path)

    assert err == ""
    text = pages[0][1]
    assert "Heart" in text and "Pumps blood" in text
    assert (text.index("Introduction paragraph.") < text.index("Heart")
            < text.index("Closing paragraph."))


def test_docx_headers_and_footers_surround_the_body(parth, tmp_path):
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    section = doc.sections[0]
    section.header.paragraphs[0].text = "Biology 101 - Course Notes"
    section.footer.paragraphs[0].text = "Footer: semester 2"
    doc.add_paragraph("Body paragraph text.")
    path = tmp_path / "notes.docx"
    doc.save(str(path))

    pages, err = parth._extract_pages(path)

    assert err == ""
    text = pages[0][1]
    assert "Biology 101 - Course Notes" in text
    assert "Footer: semester 2" in text
    assert (text.index("Biology 101 - Course Notes")
            < text.index("Body paragraph text.")
            < text.index("Footer: semester 2"))


def test_docx_nested_table_cells_are_not_dropped(parth, tmp_path):
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    outer = doc.add_table(rows=1, cols=2)
    outer.cell(0, 0).text = "Outer left"
    nested = outer.cell(0, 1).add_table(rows=1, cols=2)
    nested.cell(0, 0).text = "Inner A"
    nested.cell(0, 1).text = "Inner B"
    path = tmp_path / "nested.docx"
    doc.save(str(path))

    pages, err = parth._extract_pages(path)

    assert err == ""
    text = pages[0][1]
    assert "Outer left" in text
    assert "Inner A" in text and "Inner B" in text


def test_pptx_table_cells_are_extracted(parth, tmp_path):
    pptx = pytest.importorskip("pptx")
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    frame = slide.shapes.add_table(2, 2, 0, 0, 400, 200)
    table = frame.table
    table.cell(0, 0).text = "Stage"
    table.cell(0, 1).text = "Product"
    table.cell(1, 0).text = "Glycolysis"
    table.cell(1, 1).text = "Pyruvate"
    path = tmp_path / "deck.pptx"
    prs.save(str(path))

    pages, err = parth._extract_pages(path)

    assert err == ""
    text = pages[0][1]
    assert "Stage" in text and "Product" in text
    assert "Glycolysis" in text and "Pyruvate" in text


def test_pptx_grouped_shapes_are_extracted_recursively(parth, tmp_path):
    pptx = pytest.importorskip("pptx")
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    group = slide.shapes.add_group_shape()
    first = group.shapes.add_textbox(0, 0, 100, 50)
    first.text_frame.text = "Grouped caption"
    nested = group.shapes.add_group_shape()
    inner = nested.shapes.add_textbox(0, 0, 100, 50)
    inner.text_frame.text = "Nested caption"
    path = tmp_path / "deck.pptx"
    prs.save(str(path))

    pages, err = parth._extract_pages(path)

    assert err == ""
    text = pages[0][1]
    assert "Grouped caption" in text
    assert "Nested caption" in text


def test_pptx_shapes_are_read_top_to_bottom_then_left_to_right(parth, tmp_path):
    pptx = pytest.importorskip("pptx")
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bottom = slide.shapes.add_textbox(0, 400, 200, 50)
    bottom.text_frame.text = "Bottom line"
    right = slide.shapes.add_textbox(400, 100, 200, 50)
    right.text_frame.text = "Top right"
    left = slide.shapes.add_textbox(0, 100, 200, 50)
    left.text_frame.text = "Top left"
    path = tmp_path / "deck.pptx"
    prs.save(str(path))

    pages, err = parth._extract_pages(path)

    assert err == ""
    text = pages[0][1]
    assert text.index("Top left") < text.index("Top right") < text.index("Bottom line")
