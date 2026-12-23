"""FTS5 document brain: indexing, incremental reindex, citations, untrusted retrieval."""

import os
import subprocess
import time

import pytest

import docs


def _extractor(path):
    return [(1, path.read_text(encoding="utf-8"))], ""


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _link_dir(link, target):
    """A directory link this account is allowed to make, or False."""
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
        return bool(link.exists())
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        # A junction needs no privilege where a symlink does.
        proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                              capture_output=True)
        return proc.returncode == 0 and bool(link.exists())
    return False


def test_reindex_and_search_returns_citable_hits(tmp_path):
    _write(tmp_path, "limits.txt",
           "A limit describes the value a function approaches.")
    _write(tmp_path, "graphs.txt",
           "A derivative measures the slope of a tangent line.")
    conn = docs.connect(tmp_path / "docs.db")

    result = docs.reindex(conn, tmp_path, _extractor, exts={".txt"})
    hits = docs.search(conn, "value a function approaches")

    assert len(result["indexed"]) == 2
    assert hits and hits[0]["path"].endswith("limits.txt")
    assert "value a function approaches" in hits[0]["text"]
    assert hits[0]["page"] == 1


def test_incremental_reindex_skips_unchanged_files(tmp_path):
    _write(tmp_path, "notes.txt",
           "The mitochondria is the powerhouse of the cell.")
    conn = docs.connect(tmp_path / "docs.db")

    first = docs.reindex(conn, tmp_path, _extractor, exts={".txt"})
    second = docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    assert len(first["indexed"]) == 1
    assert second["indexed"] == []
    assert len(second["skipped"]) == 1


def test_reindex_reindexes_a_changed_file(tmp_path):
    path = _write(tmp_path, "notes.txt", "old text")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    path.write_text("completely new content about photosynthesis", encoding="utf-8")
    result = docs.reindex(conn, tmp_path, _extractor, exts={".txt"})
    hits = docs.search(conn, "photosynthesis")

    assert result["indexed"]
    assert hits


def test_search_returns_nothing_for_an_empty_index(tmp_path):
    conn = docs.connect(tmp_path / "docs.db")

    stats = docs.stats(conn)

    assert docs.search(conn, "anything") == []
    assert stats["files"] == 0 and stats["chunks"] == 0


def test_a_deleted_document_is_no_longer_citable(tmp_path):
    path = _write(tmp_path, "limits.txt",
                  "A limit describes the value a function approaches.")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})
    assert docs.search(conn, "value a function approaches")

    path.unlink()
    result = docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    assert str(path) in result["removed"]
    assert docs.search(conn, "value a function approaches") == []
    assert docs.stats(conn)["files"] == 0


def test_a_moved_document_is_cited_at_its_new_path(tmp_path):
    old = _write(tmp_path, "old.txt", "photosynthesis converts light into sugar")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})
    new = tmp_path / "moved.txt"
    old.rename(new)

    result = docs.reindex(conn, tmp_path, _extractor, exts={".txt"})
    hits = docs.search(conn, "photosynthesis")

    assert str(old) in result["removed"]
    assert hits and hits[0]["path"] == str(new)


def test_an_edited_document_loses_its_old_text(tmp_path):
    path = _write(tmp_path, "notes.txt", "the old secret is bluebird")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    path.write_text("now it talks about volcanoes", encoding="utf-8")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    assert docs.search(conn, "bluebird") == []
    assert docs.search(conn, "volcanoes")


def test_a_link_out_of_the_folder_is_not_indexed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    _write(outside, "secret.txt", "the outside secret is bluebird")
    notes = tmp_path / "notes"
    notes.mkdir()
    _write(notes, "limits.txt", "A limit describes the value a function approaches.")
    if not _link_dir(notes / "link", outside):
        pytest.skip("this account cannot create directory links")
    conn = docs.connect(tmp_path / "docs.db")

    result = docs.reindex(conn, notes, _extractor, exts={".txt"})
    hits = docs.search(conn, "bluebird")

    # The link's file belongs to the folder it points at, not to this index:
    # text read_file could refuse must not become searchable by another route.
    assert result["indexed"] == [str(notes / "limits.txt")]
    assert hits == []
    assert docs.search(conn, "value a function approaches")


def test_a_row_reached_through_a_link_is_dropped(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    _write(outside, "secret.txt", "the outside secret is bluebird")
    notes = tmp_path / "notes"
    notes.mkdir()
    _write(notes, "limits.txt", "A limit describes the value a function approaches.")
    if not _link_dir(notes / "link", outside):
        pytest.skip("this account cannot create directory links")
    conn = docs.connect(tmp_path / "docs.db")
    # A row an older scan left behind: written under the folder, but the link
    # makes it resolve outside, so it is not this folder's file.
    legacy = str(notes / "link" / "secret.txt")
    conn.execute("INSERT INTO chunks(path, page, text) VALUES (?,?,?)",
                 (legacy, 1, "the outside secret is bluebird"))
    conn.execute("INSERT INTO files(path, mtime, size) VALUES (?,?,?)",
                 (legacy, 1.0, 28))
    conn.commit()

    result = docs.reindex(conn, notes, _extractor, exts={".txt"}, force=True)

    assert legacy in result["removed"]
    assert docs.search(conn, "bluebird") == []
    assert docs.search(conn, "value a function approaches")


def test_pruning_one_folder_leaves_another_folders_rows(tmp_path):
    folder_a, folder_b = tmp_path / "a", tmp_path / "b"
    folder_a.mkdir()
    folder_b.mkdir()
    _write(folder_a, "a.txt", "alpha text about limits")
    _write(folder_b, "b.txt", "beta text about graphs")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, folder_a, _extractor, exts={".txt"})
    docs.reindex(conn, folder_b, _extractor, exts={".txt"})

    result = docs.reindex(conn, folder_a, _extractor, exts={".txt"}, force=True)

    # Only this folder's rows are ever in scope; another folder keeps its own.
    assert result["removed"] == []
    assert docs.search(conn, "beta text about graphs")


def test_identical_chunks_are_stored_once(tmp_path):
    _write(tmp_path, "notes.txt", "placeholder")
    conn = docs.connect(tmp_path / "docs.db")

    def repeating(_path):
        return [(1, "alpha beta"), (1, "alpha beta")], ""

    docs.reindex(conn, tmp_path, repeating, exts={".txt"})

    assert docs.stats(conn)["chunks"] == 1


def test_an_extractor_error_drops_the_stale_text(tmp_path):
    path = _write(tmp_path, "notes.txt", "the bluebird secret")
    conn = docs.connect(tmp_path / "docs.db")
    calls = {"n": 0}

    def flaky(p):
        calls["n"] += 1
        if calls["n"] == 1:
            return [(1, p.read_text(encoding="utf-8"))], ""
        return [], "cannot read this file"

    docs.reindex(conn, tmp_path, flaky, exts={".txt"})
    assert docs.search(conn, "bluebird")

    result = docs.reindex(conn, tmp_path, flaky, exts={".txt"}, force=True)

    assert result["errors"] and result["errors"][0][0] == str(path)
    assert docs.search(conn, "bluebird") == []


def test_a_large_unchanged_folder_is_not_walked_every_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "FAST_SCAN_LIMIT", 1)
    folder = tmp_path / "notes"
    folder.mkdir()
    for i in range(3):
        _write(folder, f"n{i}.txt", f"text number {i}")
    conn = docs.connect(tmp_path / "index" / "docs.db")
    docs.reindex(conn, folder, _extractor, exts={".txt"})

    walks = []
    real_iter = docs._iter_files

    def counting(*args, **kwargs):
        walks.append(1)
        return real_iter(*args, **kwargs)

    monkeypatch.setattr(docs, "_iter_files", counting)
    second = docs.reindex(conn, folder, _extractor, exts={".txt"})

    assert second["scanned"] is False
    assert walks == []

    time.sleep(0.05)
    _write(folder, "n3.txt", "a new file")
    third = docs.reindex(conn, folder, _extractor, exts={".txt"})

    assert third["scanned"] is True
    assert str(folder / "n3.txt") in third["indexed"]


def test_an_edited_file_in_a_large_folder_is_reindexed(tmp_path, monkeypatch):
    """The fast path must not serve an edit it never noticed.

    The folder's own mtime only changes when a file is added or removed; an
    edit in place leaves it untouched, so a large folder used to keep serving
    the old chunks for a file that changed on disk. The per-file skip below
    uses a 1 s mtime tolerance, so the edit has to be older than that to be
    eligible for re-extraction at all.
    """
    monkeypatch.setattr(docs, "FAST_SCAN_LIMIT", 1)
    folder = tmp_path / "notes"
    folder.mkdir()
    target = _write(folder, "n0.txt", "the original wording")
    _write(folder, "n1.txt", "filler text")
    conn = docs.connect(tmp_path / "index" / "docs.db")
    docs.reindex(conn, folder, _extractor, exts={".txt"})

    time.sleep(1.05)
    target.write_text("entirely new wording here", encoding="utf-8")
    result = docs.reindex(conn, folder, _extractor, exts={".txt"})

    assert result["scanned"] is True
    assert docs.search(conn, "entirely"), "the new text must be searchable"
    assert docs.search(conn, "original") == [], "the old text must be gone"


def test_stats_report_when_the_index_last_ran(tmp_path):
    _write(tmp_path, "notes.txt", "some text")
    conn = docs.connect(tmp_path / "docs.db")

    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    assert docs.stats(conn)["last_index"] > 0


def test_format_context_includes_source_and_page():
    rows = [{"path": "C:/notes.txt", "page": 3,
             "text": "relevant bit", "score": 1.0}]

    out = docs.format_context(rows)

    assert "[source: C:/notes.txt p3]" in out
    assert "relevant bit" in out


def test_parth_docs_lookup_reports_an_empty_index(parth):
    assert "No documents are indexed" in parth.docs_lookup("limits")


def test_parth_docs_lookup_cites_after_indexing(parth, tmp_path):
    notes = tmp_path / "limits.txt"
    notes.write_text("A limit describes the value a function approaches.",
                     encoding="utf-8")

    assert "Indexed 1 file" in parth.docs_indexing(str(notes))
    out = parth.docs_lookup("value a function approaches")

    assert "limits.txt" in out
    assert "value a function approaches" in out


def test_search_docs_tool_wraps_untrusted_and_taints(parth, tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("secret project codename is bluebird", encoding="utf-8")
    parth.docs_indexing(str(notes))
    parth.state["tainted"] = False

    out = parth.call_tool("search_docs", {"query": "bluebird"})

    assert out.startswith(parth._UNTRUSTED_DOC_OPEN)
    assert out.rstrip().endswith(parth._UNTRUSTED_DOC_CLOSE)
    assert parth.state["tainted"] is True
    assert "bluebird" in out


def test_search_prefers_chunks_matching_every_word(tmp_path):
    _write(tmp_path, "both.txt",
           "photosynthesis converts light into sugar")
    _write(tmp_path, "partial.txt", "photosynthesis " * 30)
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    hits = docs.search(conn, "photosynthesis sugar")

    assert hits and hits[0]["path"].endswith("both.txt")
    paths = [h["path"] for h in hits]
    assert any(p.endswith("partial.txt") for p in paths)
    keys = [(h["path"], h["page"], h["text"]) for h in hits]
    assert len(keys) == len(set(keys))


def test_search_falls_back_to_any_word_when_no_chunk_has_all(tmp_path):
    _write(tmp_path, "algebra.txt", "algebra notes")
    _write(tmp_path, "geometry.txt", "geometry notes")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    hits = docs.search(conn, "algebra geometry", k=6)

    paths = {h["path"] for h in hits}
    assert any(p.endswith("algebra.txt") for p in paths)
    assert any(p.endswith("geometry.txt") for p in paths)
    keys = [(h["path"], h["page"], h["text"]) for h in hits]
    assert len(keys) == len(set(keys))


def test_parth_docs_lookup_uses_6000_char_budget(parth, tmp_path, monkeypatch):
    notes = tmp_path / "notes.txt"
    notes.write_text("the bluebird secret", encoding="utf-8")
    parth.docs_indexing(str(notes))
    seen = []
    real_format = parth.docs.format_context

    def spy(rows, budget=3000):
        seen.append(budget)
        return real_format(rows, budget=budget)

    monkeypatch.setattr(parth.docs, "format_context", spy)
    out = parth.docs_lookup("bluebird")

    assert "bluebird" in out
    assert seen == [6000]


def test_parth_docs_lookup_picks_up_edits_and_deletions(parth, tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("the old bluebird secret", encoding="utf-8")
    parth.docs_indexing(str(notes))
    assert "bluebird" in parth.docs_lookup("bluebird")

    notes.write_text("a completely different greenfinch passage for later",
                     encoding="utf-8")
    out = parth.docs_lookup("greenfinch")
    assert "greenfinch" in out
    assert "No relevant passages" in parth.docs_lookup("bluebird")

    notes.unlink()
    assert "notes.txt" not in parth.docs_lookup("greenfinch")


def test_parth_docs_indexing_reports_image_only_pdf(parth, tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(parth, "_extract_pages",
                        lambda p: ([(1, ""), (2, "   ")], ""))

    out = parth.docs_indexing(str(pdf))

    assert "Indexed 0 file(s)" in out
    assert "no extractable text" in out
    assert "ocr_pdf" in out


def test_search_matches_word_forms_with_stemming(tmp_path):
    _write(tmp_path, "stack.txt",
           "A stack frame holds the return address and local variables.")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    hits = docs.search(conn, "frames")

    assert hits and hits[0]["path"].endswith("stack.txt")


def test_search_spreads_hits_across_files(tmp_path):
    _write(tmp_path, "big.txt", "eigenvalue " * 1500)
    _write(tmp_path, "other.txt", "an eigenvalue scales its eigenvector")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    hits = docs.search(conn, "eigenvalue", k=4)

    paths = [h["path"] for h in hits]
    assert any(path.endswith("other.txt") for path in paths)


def test_format_context_skips_an_oversized_block_for_a_smaller_hit():
    rows = [
        {"path": "big.txt", "page": 1, "text": "x" * 2000, "score": 1.0},
        {"path": "small.txt", "page": 2, "text": "useful", "score": 2.0},
    ]

    out = docs.format_context(rows, budget=140)

    assert len(out) <= 140
    assert "small.txt" in out
    assert "useful" in out


def test_format_context_trims_the_top_hit_when_nothing_fits_whole():
    rows = [{"path": "big.txt", "page": 1, "text": "x" * 2000, "score": 1.0}]

    out = docs.format_context(rows, budget=140)

    assert "[source: big.txt p1]" in out
    assert len(out) <= 140
    assert out.endswith("...")


def test_parth_docs_lookup_budget_shrinks_when_context_is_full(parth, tmp_path,
                                                              monkeypatch):
    notes = tmp_path / "notes.txt"
    notes.write_text("the bluebird secret", encoding="utf-8")
    parth.docs_indexing(str(notes))
    seen = []
    real_format = parth.docs.format_context

    def spy(rows, budget=3000):
        seen.append(budget)
        return real_format(rows, budget=budget)

    monkeypatch.setattr(parth.docs, "format_context", spy)
    monkeypatch.setitem(parth.state, "ctx", 8192)
    monkeypatch.setitem(parth.state, "prompt_tokens", 7600)
    parth.docs_lookup("bluebird")
    monkeypatch.setitem(parth.state, "prompt_tokens", 1000)
    parth.docs_lookup("bluebird")

    assert seen == [2000, 12000]


def test_parth_retrieval_budget_grows_when_context_has_room(parth, tmp_path,
                                                            monkeypatch):
    notes = tmp_path / "notes"
    notes.mkdir(parents=True)
    _write(notes, "unit4.txt",
           "A stack frame holds the return address and local variables.")
    parth.remember_dir(notes)
    seen = []
    real_format = parth.docs.format_context

    def spy(rows, budget=3000):
        seen.append(budget)
        return real_format(rows, budget=budget)

    monkeypatch.setattr(parth.docs, "format_context", spy)
    monkeypatch.setitem(parth.state, "prompt_tokens", 1000)
    out = parth.auto_file_context("what do my notes say about stack frames")

    assert "stack frame" in out.lower()
    assert seen == [12000]
