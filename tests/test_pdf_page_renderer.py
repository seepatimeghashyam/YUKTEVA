"""PDF pages with no text or embedded images: clear messages and a renderer hook (N15)."""

import sys

PNG = b"\x89PNG\r\n\x1a\n" + b"rendered-page"


def _missing_page(page=1, text=""):
    return {"page": page, "text": text, "images": []}


def test_pdf_renderer_hook_renders_missing_pages(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    pages = [_missing_page(1), _missing_page(2)]
    calls = []

    def renderer(path, page_no):
        calls.append((path, page_no))
        return PNG

    monkeypatch.setattr(parth, "PDF_PAGE_RENDERER", renderer)

    parth._render_missing_pdf_pages(pdf, pages)

    assert [len(p["images"]) for p in pages] == [1, 1]
    assert pages[0]["images"] == [PNG]
    assert [(path, n) for path, n in calls] == [(pdf, 1), (pdf, 2)]
    assert all("render_error" not in p for p in pages)


def test_set_pdf_page_renderer_registers_and_clears_hook(parth):
    previous = parth.PDF_PAGE_RENDERER

    def renderer(_path, _page_no):
        return PNG

    try:
        parth.set_pdf_page_renderer(renderer)
        assert parth.PDF_PAGE_RENDERER is renderer
        parth.set_pdf_page_renderer(None)
        assert parth.PDF_PAGE_RENDERER is None
        try:
            parth.set_pdf_page_renderer("not callable")
        except TypeError:
            pass
        else:
            raise AssertionError("non-callable renderer must be rejected")
    finally:
        parth.PDF_PAGE_RENDERER = previous


def test_pdf_renderer_hook_errors_are_reported_per_page(
    parth, tmp_path, monkeypatch
):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")

    cases = [
        (lambda _p, _n: b"", "no image"),
        (lambda _p, _n: (_ for _ in ()).throw(RuntimeError("bad driver")), "bad driver"),
        (lambda _p, _n: b"not an image at all", "unsupported image"),
        (
            lambda _p, _n: b"\x89PNG\r\n\x1a\n" + b"x" * (parth.OCR_MAX_IMAGE_BYTES + 1),
            "limit",
        ),
    ]
    for renderer, expected in cases:
        pages = [_missing_page(1)]
        monkeypatch.setattr(parth, "PDF_PAGE_RENDERER", renderer)

        parth._render_missing_pdf_pages(pdf, pages)

        assert pages[0]["images"] == []
        assert expected.lower() in pages[0]["render_error"].lower()
        assert "page 1" in pages[0]["render_error"]


def test_unrenderable_page_message_is_actionable_without_pymupdf(
    parth, tmp_path, monkeypatch
):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    monkeypatch.setitem(sys.modules, "fitz", None)
    monkeypatch.setattr(parth, "PDF_PAGE_RENDERER", None)
    pages = [_missing_page(1)]

    parth._render_missing_pdf_pages(pdf, pages)

    error = pages[0]["render_error"]
    assert "no extractable text" in error.lower()
    assert "image" in error.lower()
    assert "set_pdf_page_renderer" in error
    assert "pip install pymupdf" not in error.lower()

    monkeypatch.setattr(parth, "_pdf_ocr_pages", lambda _p: (pages, ""))
    out = parth.ocr_pdf(str(pdf))
    assert out.startswith("ERROR: OCR failed; nothing was written")
    assert "page 1" in out
    assert "set_pdf_page_renderer" in out
    assert "pip install pymupdf" not in out.lower()


def test_ocr_pdf_uses_a_registered_renderer_hook(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    calls = []

    def renderer(path, page_no):
        calls.append((path, page_no))
        return PNG

    monkeypatch.setattr(parth, "PDF_PAGE_RENDERER", renderer)
    # Render through the hook the same way _pdf_ocr_pages does.
    pages = [_missing_page(1)]
    parth._render_missing_pdf_pages(pdf, pages)
    monkeypatch.setattr(parth, "_pdf_ocr_pages", lambda _p: (pages, ""))
    monkeypatch.setattr(
        parth,
        "_transcribe_page_images",
        lambda images, page_no, total: (
            "hook page text" if images == [PNG] else "",
            "vision (qwen3.5:4b)",
            "",
        ),
    )

    out = parth.ocr_pdf(str(pdf))

    assert "hook page text" in out
    assert calls == [(pdf, 1)]
