"""Per-page OCR cache: resume after failure/cancellation, invalidate on change (N14)."""

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-page"


def _pdf_with_pages(parth, tmp_path, monkeypatch, count=3):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    pages = [
        {"page": n, "text": "", "images": [PNG]} for n in range(1, count + 1)
    ]
    monkeypatch.setattr(parth, "_pdf_ocr_pages", lambda _p: (pages, ""))
    return pdf


def test_ocr_pdf_resumes_cached_pages_after_a_page_failure(
    parth, tmp_path, monkeypatch
):
    pdf = _pdf_with_pages(parth, tmp_path, monkeypatch)
    calls = []
    fail = {"page2": True}

    def transcribe(_images, page_no, _total):
        calls.append(page_no)
        if page_no == 2 and fail["page2"]:
            return "", "", "qwen3.5:4b: model failed"
        return f"page {page_no} text", "vision (qwen3.5:4b)", ""

    monkeypatch.setattr(parth, "_transcribe_page_images", transcribe)

    first = parth.ocr_pdf(str(pdf))
    assert first.startswith("ERROR: OCR failed; nothing was written")
    assert calls == [1, 2, 3]

    calls.clear()
    fail["page2"] = False
    second = parth.ocr_pdf(str(pdf))

    # Pages 1 and 3 succeeded earlier, so only the failed page runs again.
    assert calls == [2]
    assert second == (
        "[p1]\npage 1 text\n\n[p2]\npage 2 text\n\n[p3]\npage 3 text"
    )


def test_ocr_pdf_resumes_cached_pages_after_cancellation(
    parth, tmp_path, monkeypatch
):
    pdf = _pdf_with_pages(parth, tmp_path, monkeypatch, count=3)
    calls = []

    def transcribe(_images, page_no, _total):
        calls.append(page_no)
        return f"page {page_no} text", "vision (qwen3.5:4b)", ""

    monkeypatch.setattr(parth, "_transcribe_page_images", transcribe)

    class Cancelled(Exception):
        pass

    monkeypatch.setitem(
        parth.state,
        "cancel_check",
        lambda: (_ for _ in ()).throw(Cancelled("cancelled by user"))
        if calls
        else None,
    )
    first = parth.ocr_pdf(str(pdf))
    assert first == "ERROR: OCR cancelled; nothing was written."
    assert calls == [1]

    calls.clear()
    monkeypatch.setitem(parth.state, "cancel_check", None)
    second = parth.ocr_pdf(str(pdf))

    assert calls == [2, 3]
    assert "[p1]\npage 1 text" in second
    assert "[p3]\npage 3 text" in second


def test_ocr_pdf_cache_invalidates_when_the_file_changes(
    parth, tmp_path, monkeypatch
):
    pdf = _pdf_with_pages(parth, tmp_path, monkeypatch, count=1)
    calls = []
    generation = {"n": 0}

    def transcribe(_images, page_no, _total):
        calls.append(page_no)
        generation["n"] += 1
        return (
            f"transcription {generation['n']}",
            "vision (qwen3.5:4b)",
            "",
        )

    monkeypatch.setattr(parth, "_transcribe_page_images", transcribe)

    first = parth.ocr_pdf(str(pdf))
    assert calls == [1]
    assert "transcription 1" in first

    pdf.write_bytes(b"%PDF-1.4 changed contents")
    second = parth.ocr_pdf(str(pdf))

    assert calls == [1, 1]
    assert "transcription 2" in second


def test_ocr_pdf_cache_invalidates_when_model_or_settings_change(
    parth, tmp_path, monkeypatch
):
    pdf = _pdf_with_pages(parth, tmp_path, monkeypatch, count=1)
    monkeypatch.setitem(parth.state, "model", "vision-a")
    calls = []

    def transcribe(_images, page_no, _total):
        calls.append((parth.state.get("model"), page_no))
        return (
            f"{parth.state.get('model')} settings {parth.OCR_MAX_TOKENS}",
            f"vision ({parth.state.get('model')})",
            "",
        )

    monkeypatch.setattr(parth, "_transcribe_page_images", transcribe)

    first = parth.ocr_pdf(str(pdf))
    assert calls == [("vision-a", 1)]
    assert "vision-a" in first

    # Same file and settings, different active vision model: no stale reuse.
    monkeypatch.setitem(parth.state, "model", "vision-b")
    second = parth.ocr_pdf(str(pdf))
    assert calls == [("vision-a", 1), ("vision-b", 1)]
    assert "vision-b" in second

    # Same model, different OCR settings: no stale reuse either.
    monkeypatch.setattr(parth, "OCR_MAX_TOKENS", 512)
    third = parth.ocr_pdf(str(pdf))
    assert calls[-1] == ("vision-b", 1)
    assert len(calls) == 3
    assert "settings 512" in third


def test_ocr_pdf_writes_the_cache_once_per_run(parth, tmp_path, monkeypatch):
    pdf = _pdf_with_pages(parth, tmp_path, monkeypatch, count=4)
    monkeypatch.setattr(
        parth,
        "_transcribe_page_images",
        lambda _images, page_no, _total: (
            f"page {page_no} text",
            "vision (qwen3.5:4b)",
            "",
        ),
    )
    writes = []
    real_write = parth._ocr_cache_write
    monkeypatch.setattr(
        parth,
        "_ocr_cache_write",
        lambda cache: writes.append(len(cache["files"])) or real_write(cache),
    )

    result = parth.ocr_pdf(str(pdf))

    assert "[p4]\npage 4 text" in result
    assert len(writes) == 1

    # Cached second run needs no cache writes at all.
    writes.clear()
    second = parth.ocr_pdf(str(pdf))
    assert second == result
    assert writes == []


def test_ocr_pdf_cache_ignores_a_corrupt_cache_file(parth, tmp_path, monkeypatch):
    pdf = _pdf_with_pages(parth, tmp_path, monkeypatch, count=1)
    cache_path = parth._ocr_cache_path()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text("{not valid json", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        parth,
        "_transcribe_page_images",
        lambda _images, page_no, _total: (
            calls.append(page_no) or "recovered text",
            "vision (qwen3.5:4b)",
            "",
        ),
    )

    first = parth.ocr_pdf(str(pdf))
    second = parth.ocr_pdf(str(pdf))

    assert "recovered text" in first
    assert "recovered text" in second
    assert calls == [1]
