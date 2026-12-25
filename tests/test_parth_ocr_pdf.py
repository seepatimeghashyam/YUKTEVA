"""Scanned/image-only PDFs are transcribed locally instead of asking for screenshots."""

import sys
from pathlib import Path
from types import SimpleNamespace

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-page"


def test_ocr_pdf_is_registered_with_optional_output(parth):
    tool = next(t for t in parth.TOOLS if t["function"]["name"] == "ocr_pdf")
    params = tool["function"]["parameters"]
    assert "output" in params["properties"]
    assert params["required"] == ["path"]
    assert "scanned" in tool["function"]["description"].lower()
    assert "ocr_pdf" in parth.system_prompt()


def test_read_file_scanned_pdf_points_to_ocr_pdf(parth, tmp_path, monkeypatch):
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(parth, "_extract_pages", lambda _p: ([(1, ""), (2, "")], ""))

    out = parth.read_file(scan)

    assert out.startswith("ERROR: no extractable text")
    assert "ocr_pdf" in out and str(scan.resolve()) in out
    assert parth.read_status(out) == ("failed", 0, "no extractable text")


def test_ocr_pdf_transcribes_all_pages_and_writes_full_output(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "unit 5.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "unit5.txt"
    pages = [
        {"page": 1, "text": "", "images": [PNG]},
        {"page": 2, "text": "", "images": [PNG]},
        {"page": 3, "text": "extractable text", "images": []},
    ]
    calls = []

    def fake_pages(_path):
        return pages, ""

    def fake_transcribe(images, page_no, total):
        calls.append((len(images), page_no, total))
        return f"page {page_no} text", "vision (qwen3.5:4b)", ""

    monkeypatch.setattr(parth, "_pdf_ocr_pages", fake_pages)
    monkeypatch.setattr(parth, "_transcribe_page_images", fake_transcribe)

    result = parth.call_tool("ocr_pdf", {"path": str(pdf), "output": str(output)})

    assert result.startswith("Converted unit 5.pdf")
    assert "3 pages" in result and "Wrote " in result
    assert calls == [(1, 1, 3), (1, 2, 3)]
    text = output.read_text(encoding="utf-8")
    assert "[p1]\npage 1 text" in text
    assert "[p2]\npage 2 text" in text
    assert "[p3]\nextractable text" in text

    ledger = parth.EvidenceLedger()
    labelled = parth.label_result("ocr_pdf", {"path": str(pdf)}, result)
    parth.note_tool_evidence("ocr_pdf", {"path": str(pdf)}, labelled, ledger)
    assert ledger.has_full() is True
    snap = ledger.snapshot()
    assert snap["full"][0]["method"] == "ocr_pdf"
    assert snap["full"][0]["chars"] > 0


def test_ocr_pdf_does_not_overwrite_output_when_a_page_fails(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "out.txt"
    output.write_text("keep the old file", encoding="utf-8")
    pages = [
        {"page": 1, "text": "", "images": [PNG]},
        {"page": 2, "text": "", "images": [PNG]},
    ]

    monkeypatch.setattr(parth, "_pdf_ocr_pages", lambda _p: (pages, ""))

    def fake_transcribe(images, page_no, total):
        if page_no == 2:
            return "", "", "qwen3.5:4b: model failed"
        return "page one", "vision (qwen3.5:4b)", ""

    monkeypatch.setattr(parth, "_transcribe_page_images", fake_transcribe)

    result = parth.call_tool("ocr_pdf", {"path": str(pdf), "output": str(output)})

    assert result.startswith("ERROR: OCR failed; nothing was written")
    assert "page 2" in result
    assert output.read_text(encoding="utf-8") == "keep the old file"


def test_ocr_pdf_returns_text_without_output(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": "", "images": [PNG]}], ""),
    )
    monkeypatch.setattr(
        parth, "_transcribe_page_images",
        lambda images, page_no, total: ("hello from the scan", "vision (qwen3.5:4b)", ""),
    )

    out = parth.call_tool("ocr_pdf", {"path": str(pdf)})

    assert out == "[p1]\nhello from the scan"
    assert parth.read_status(out) == ("full", len("[p1]\nhello from the scan"), "")


def test_text_only_model_is_refused_without_loading_another_model(
    parth, tmp_path, monkeypatch
):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "out.txt"
    monkeypatch.setitem(parth.state, "model", "qwen3.5-9b-text")
    monkeypatch.setattr(parth, "model_capabilities",
                        lambda: frozenset({"completion", "tools"}))
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": "", "images": [PNG]}], ""),
    )
    calls = []

    class FakeClient:
        def chat(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                message=SimpleNamespace(content="should not run"),
                done_reason="stop",
            )

    monkeypatch.setattr(parth, "client", FakeClient())

    out = parth.ocr_pdf(str(pdf), str(output))

    assert out.startswith("ERROR: OCR failed; nothing was written")
    assert "qwen3.5:4b" in out and "cannot see images" in out
    assert calls == []
    assert not output.exists()


def test_vision_model_uses_its_own_capabilities(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setitem(parth.state, "model", "qwen3.5:4b")
    monkeypatch.setattr(parth, "model_capabilities",
                        lambda: frozenset({"completion", "vision", "thinking"}))
    monkeypatch.setattr(parth, "list_models", lambda: [])
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": "", "images": [PNG]}], ""),
    )
    calls = []

    class FakeClient:
        def chat(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                message=SimpleNamespace(content="own vision text"),
                done_reason="stop",
            )

    monkeypatch.setattr(parth, "client", FakeClient())

    out = parth.ocr_pdf(str(pdf))

    assert out == "[p1]\nown vision text"
    assert calls[0]["model"] == "qwen3.5:4b"
    assert calls[0]["think"] is False


def test_vision_transcription_continues_when_reply_hits_length(parth, monkeypatch):
    monkeypatch.setattr(parth, "model_capabilities",
                        lambda: frozenset({"completion", "vision"}))
    monkeypatch.setitem(parth.state, "model", "qwen3.5:4b")
    replies = [
        SimpleNamespace(message=SimpleNamespace(content="first half "),
                        done_reason="length"),
        SimpleNamespace(message=SimpleNamespace(content="second half"),
                        done_reason="stop"),
    ]
    calls = []

    class FakeClient:
        def chat(self, **kwargs):
            calls.append(kwargs)
            return replies[len(calls) - 1]

    monkeypatch.setattr(parth, "client", FakeClient())

    text, method, err = parth._transcribe_page_images([PNG], 1, 1)

    assert err == "" and method == "vision (qwen3.5:4b)"
    assert text == "first half second half"
    assert len(calls) == 2
    assert "Continue transcribing" in calls[1]["messages"][-1]["content"]


def test_guard_protects_ocr_output_paths(parth, tmp_path):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    protected = Path.home() / ".ssh" / "id_rsa"

    denied = parth.guard.check(
        "parth", "ocr_pdf", {"path": str(pdf), "output": str(protected)}, tmp_path
    )
    allowed = parth.guard.check(
        "parth", "ocr_pdf", {"path": str(pdf), "output": str(tmp_path / "out.txt")},
        tmp_path,
    )

    assert denied.deny is True
    assert allowed.allow is True


def test_vision_transcription_retries_transient_failure(parth, monkeypatch):
    monkeypatch.setattr(parth, "model_capabilities",
                        lambda: frozenset({"completion", "vision"}))
    monkeypatch.setitem(parth.state, "model", "qwen3.5:4b")
    calls = []

    class FakeClient:
        def chat(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise RuntimeError("connection reset")
            return SimpleNamespace(
                message=SimpleNamespace(content="recovered page"),
                done_reason="stop",
            )

    monkeypatch.setattr(parth, "client", FakeClient())

    text, method, err = parth._transcribe_page_images([PNG], 1, 1)

    assert err == ""
    assert text == "recovered page"
    assert method == "vision (qwen3.5:4b)"
    assert len(calls) == 2


def test_vision_transcription_empty_reply_is_a_failure(parth, monkeypatch):
    monkeypatch.setattr(parth, "model_capabilities",
                        lambda: frozenset({"completion", "vision"}))
    monkeypatch.setitem(parth.state, "model", "qwen3.5:4b")
    calls = []

    class FakeClient:
        def chat(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                message=SimpleNamespace(content="   "),
                done_reason="stop",
            )

    monkeypatch.setattr(parth, "client", FakeClient())

    text, method, err = parth._transcribe_page_images([PNG], 1, 1)

    assert text == "" and method == ""
    assert "empty response" in err
    assert len(calls) == parth.OCR_MAX_RETRIES + 1


def test_vision_transcription_marks_truncation_at_continuation_limit(
    parth, monkeypatch
):
    monkeypatch.setattr(parth, "model_capabilities",
                        lambda: frozenset({"completion", "vision"}))
    monkeypatch.setattr(parth, "OCR_MAX_CONTINUATIONS", 1)
    monkeypatch.setitem(parth.state, "model", "qwen3.5:4b")
    calls = []

    class FakeClient:
        def chat(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                message=SimpleNamespace(content="still writing "),
                done_reason="length",
            )

    monkeypatch.setattr(parth, "client", FakeClient())

    text, method, err = parth._transcribe_page_images([PNG], 1, 1)

    assert err == "" and method == "vision (qwen3.5:4b)"
    assert len(calls) == 2
    assert text.startswith("still writing still writing")
    assert "OCR truncated" in text


def test_vision_transcription_continues_likely_cut_off_stop(parth, monkeypatch):
    monkeypatch.setattr(parth, "model_capabilities",
                        lambda: frozenset({"completion", "vision"}))
    monkeypatch.setitem(parth.state, "model", "qwen3.5:4b")
    replies = [
        SimpleNamespace(
            message=SimpleNamespace(content="row one, row two and"),
            done_reason="stop",
        ),
        SimpleNamespace(
            message=SimpleNamespace(content=" row three."),
            done_reason="stop",
        ),
    ]
    calls = []

    class FakeClient:
        def chat(self, **kwargs):
            calls.append(kwargs)
            return replies[len(calls) - 1]

    monkeypatch.setattr(parth, "client", FakeClient())

    text, method, err = parth._transcribe_page_images([PNG], 1, 1)

    assert err == ""
    assert len(calls) == 2
    assert "Continue transcribing" in calls[1]["messages"][-1]["content"]
    assert text == "row one, row two and row three."
    assert "OCR truncated" not in text


def test_ocr_pdf_partial_output_marks_failed_pages(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "partial.txt"
    pages = [
        {"page": 1, "text": "", "images": [PNG]},
        {"page": 2, "text": "", "images": [PNG]},
        {"page": 3, "text": "page three text", "images": []},
    ]
    monkeypatch.setattr(parth, "_pdf_ocr_pages", lambda _p: (pages, ""))

    def fake_transcribe(images, page_no, total):
        if page_no == 2:
            return "", "", "qwen3.5:4b: model failed"
        return f"page {page_no} text", "vision (qwen3.5:4b)", ""

    monkeypatch.setattr(parth, "_transcribe_page_images", fake_transcribe)

    out = parth.call_tool(
        "ocr_pdf", {"path": str(pdf), "output": str(output), "partial": "true"}
    )

    assert out.startswith("Converted scan.pdf")
    assert "failed page" in out.lower()
    text = output.read_text(encoding="utf-8")
    assert "[p1]\npage 1 text" in text
    assert "[page 2: OCR failed]" in text
    assert "model failed" in text
    assert "[p3]\npage three text" in text
    status, chars, why = parth.read_status(text)
    assert status == "snippet"
    assert chars == len(text.rstrip("\n"))
    assert why == "OCR output has failed or truncated pages"


def test_ocr_pdf_partial_all_failed_still_writes_nothing(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "partial.txt"
    output.write_text("keep old", encoding="utf-8")
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": "", "images": [PNG]}], ""),
    )
    monkeypatch.setattr(
        parth, "_transcribe_page_images",
        lambda images, page_no, total: ("", "", "qwen3.5:4b: model failed"),
    )

    out = parth.call_tool(
        "ocr_pdf", {"path": str(pdf), "output": str(output), "partial": True}
    )

    assert out.startswith("ERROR: OCR failed; nothing was written")
    assert output.read_text(encoding="utf-8") == "keep old"


def test_ocr_pdf_reports_progress_and_cancels_between_pages(
    parth, tmp_path, monkeypatch
):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "out.txt"
    pages = [
        {"page": 1, "text": "", "images": [PNG]},
        {"page": 2, "text": "", "images": [PNG]},
        {"page": 3, "text": "", "images": [PNG]},
    ]
    statuses = []
    transcribe_calls = []
    monkeypatch.setitem(parth.state, "on_status", statuses.append)
    monkeypatch.setattr(parth, "_pdf_ocr_pages", lambda _p: (pages, ""))

    def fake_transcribe(images, page_no, total):
        transcribe_calls.append(page_no)
        return f"page {page_no}", "vision (qwen3.5:4b)", ""

    monkeypatch.setattr(parth, "_transcribe_page_images", fake_transcribe)

    class Cancelled(Exception):
        pass

    def cancel_after_first_page():
        if len(transcribe_calls) >= 1:
            raise Cancelled("cancelled by user")

    monkeypatch.setitem(parth.state, "cancel_check", cancel_after_first_page)
    result = parth.ocr_pdf(str(pdf), str(output))

    assert result == "ERROR: OCR cancelled; nothing was written."
    assert transcribe_calls == [1]
    assert any("page 1/3" in text for text in statuses)
    assert not output.exists()


def test_ocr_pdf_renders_missing_page_messages_with_actionable_detail(
    parth, tmp_path, monkeypatch
):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    pages = [{"page": 1, "text": "", "images": []}]
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    monkeypatch.setitem(sys.modules, "fitz", None)
    parth._render_missing_pdf_pages(pdf, pages)

    assert "no extractable text" in pages[0]["render_error"].lower()
    assert "set_pdf_page_renderer" in pages[0]["render_error"]

    monkeypatch.setattr(parth, "_pdf_ocr_pages", lambda _p: (pages, ""))
    out = parth.ocr_pdf(str(pdf))

    assert out.startswith("ERROR: OCR failed; nothing was written")
    assert "set_pdf_page_renderer" in out
    assert "page 1" in out


def test_ocr_pdf_reports_extraction_and_render_error_details(
    parth, tmp_path, monkeypatch
):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    pages = [{
        "page": 1, "text": "", "images": [],
        "image_error": "embedded image decode failed",
        "render_error": "PyMuPDF could not render page 1: bad xref",
    }]
    monkeypatch.setattr(parth, "_pdf_ocr_pages", lambda _p: (pages, ""))

    out = parth.ocr_pdf(str(pdf))

    assert "embedded image decode failed" in out
    assert "PyMuPDF could not render page 1: bad xref" in out


def test_ocr_pdf_empty_page_text_is_a_failure(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "out.txt"
    output.write_text("keep old", encoding="utf-8")
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": "", "images": [PNG]}], ""),
    )
    monkeypatch.setattr(
        parth, "_transcribe_page_images",
        lambda images, page_no, total: ("", "vision (qwen3.5:4b)", ""),
    )

    out = parth.call_tool("ocr_pdf", {"path": str(pdf), "output": str(output)})

    assert out.startswith("ERROR: OCR failed; nothing was written")
    assert "no text recognized" in out
    assert output.read_text(encoding="utf-8") == "keep old"


def test_ocr_pdf_auto_indexes_written_output(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "scan.txt"
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": "", "images": [PNG]}], ""),
    )
    monkeypatch.setattr(
        parth, "_transcribe_page_images",
        lambda images, page_no, total: (
            "zirconium calibration notes", "vision (qwen3.5:4b)", ""
        ),
    )

    out = parth.ocr_pdf(str(pdf), str(output))

    assert out.startswith("Converted scan.pdf")
    assert "Indexed for search_docs" in out
    found = parth.docs_lookup("zirconium")
    assert "zirconium calibration notes" in found
    assert str(output.resolve()) in found


# --------------------------------------------------------------------------- #
# N13: a watermark/stamp/noise-only text layer is a scanned page, not content.
# --------------------------------------------------------------------------- #

REAL_TEXT = ("The titration endpoint is reached when the indicator changes "
             "colour and the pH stops moving.")


def test_read_file_treats_a_watermark_only_pdf_as_scanned(
        parth, tmp_path, monkeypatch):
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(
        parth, "_extract_pages",
        lambda _p: ([(1, "DRAFT"), (2, "CONFIDENTIAL")], ""))

    out = parth.read_file(pdf)

    assert out.startswith("ERROR: no extractable text")
    assert "ocr_pdf" in out


def test_read_file_still_reads_a_text_only_pdf(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(parth, "_extract_pages", lambda _p: ([(1, REAL_TEXT)], ""))

    out = parth.read_file(pdf)

    assert not out.startswith("ERROR:")
    assert "titration endpoint" in out


def test_read_file_keeps_real_pages_of_a_mixed_pdf(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(
        parth, "_extract_pages",
        lambda _p: ([(1, "DRAFT"), (2, REAL_TEXT)], ""))

    out = parth.read_file(pdf)

    assert not out.startswith("ERROR:")
    assert "titration endpoint" in out


def test_a_watermark_only_pdf_is_not_indexed_as_text(
        parth, tmp_path, monkeypatch):
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(
        parth, "_extract_pages",
        lambda _p: ([(1, "DRAFT"), (2, "No. 2026-01-15/4471")], ""))

    pages, err = parth._docs_extractor(pdf)

    assert pages is None
    assert "ocr_pdf" in err


def test_ocr_pdf_ocrs_a_watermark_only_page_instead_of_trusting_it(
        parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "scan.txt"
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": "DRAFT", "images": [PNG]}], ""),
    )
    calls = []

    def fake_transcribe(images, page_no, total):
        calls.append(page_no)
        return REAL_TEXT, "vision (qwen3.5:4b)", ""

    monkeypatch.setattr(parth, "_transcribe_page_images", fake_transcribe)

    out = parth.ocr_pdf(str(pdf), str(output))

    assert out.startswith("Converted scan.pdf")
    assert calls == [1]
    text = output.read_text(encoding="utf-8")
    assert "titration endpoint" in text
    assert "DRAFT" not in text


def test_ocr_pdf_keeps_a_text_only_page_without_ocr(
        parth, tmp_path, monkeypatch):
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "notes.txt"
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": REAL_TEXT, "images": []}], ""),
    )
    calls = []

    def fake_transcribe(images, page_no, total):
        calls.append(page_no)
        return "", "", ""

    monkeypatch.setattr(parth, "_transcribe_page_images", fake_transcribe)

    out = parth.ocr_pdf(str(pdf), str(output))

    assert out.startswith("Converted notes.pdf")
    assert calls == []
    assert "titration endpoint" in output.read_text(encoding="utf-8")


def test_ocr_pdf_mixed_pages_ocr_only_the_watermark_page(
        parth, tmp_path, monkeypatch):
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "notes.txt"
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": REAL_TEXT, "images": []},
                     {"page": 2, "text": "CONFIDENTIAL", "images": [PNG]}], ""),
    )
    calls = []

    def fake_transcribe(images, page_no, total):
        calls.append(page_no)
        return "second page transcribed by the vision model.", "vision (qwen3.5:4b)", ""

    monkeypatch.setattr(parth, "_transcribe_page_images", fake_transcribe)

    out = parth.ocr_pdf(str(pdf), str(output))

    assert out.startswith("Converted notes.pdf")
    assert calls == [2]
    text = output.read_text(encoding="utf-8")
    assert "titration endpoint" in text
    assert "second page transcribed" in text


def test_a_watermark_page_with_no_image_still_keeps_its_text(
        parth, tmp_path, monkeypatch):
    # Nothing exists to OCR, so the few characters are all there is: failing
    # the whole run would leave the page unreadable.
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    output = tmp_path / "notes.txt"
    monkeypatch.setattr(
        parth, "_pdf_ocr_pages",
        lambda _p: ([{"page": 1, "text": "DRAFT", "images": []}], ""),
    )

    out = parth.ocr_pdf(str(pdf), str(output))

    assert out.startswith("Converted notes.pdf")
    assert "DRAFT" in output.read_text(encoding="utf-8")
