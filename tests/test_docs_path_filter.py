"""N8: document search can be limited to a path/folder named in the request."""

import docs


def _extractor(path):
    return [(1, path.read_text(encoding="utf-8"))], ""


def _index_nested(parth, tmp_path):
    root = tmp_path / "library"
    unit1 = root / "unit1"
    unit2 = root / "unit2"
    unit1.mkdir(parents=True)
    unit2.mkdir(parents=True)
    (unit1 / "notes.txt").write_text(
        "Photosynthesis converts light into sugar in chloroplasts.", encoding="utf-8")
    (unit2 / "notes.txt").write_text(
        "Photosynthesis is also mentioned in this other unit's notes.", encoding="utf-8")
    assert "Indexed 2 file(s)" in parth.docs_indexing(str(root))
    return unit1, unit2


def test_docs_search_folder_filter_includes_inside_and_excludes_elsewhere(tmp_path):
    unit1 = tmp_path / "unit1"
    unit2 = tmp_path / "unit2"
    unit1.mkdir()
    unit2.mkdir()
    (unit1 / "notes.txt").write_text("photosynthesis light sugar", encoding="utf-8")
    (unit2 / "notes.txt").write_text("photosynthesis other unit", encoding="utf-8")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    hits = docs.search(conn, "photosynthesis", path=str(unit1))

    assert hits and all(str(unit1) in hit["path"] for hit in hits)
    assert not any(str(unit2) in hit["path"] for hit in hits)


def test_docs_search_file_filter_matches_that_file_only(tmp_path):
    left = tmp_path / "left.txt"
    right = tmp_path / "right.txt"
    left.write_text("photosynthesis light sugar", encoding="utf-8")
    right.write_text("photosynthesis light sugar too", encoding="utf-8")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    hits = docs.search(conn, "photosynthesis", path=str(left))

    assert hits
    assert {hit["path"] for hit in hits} == {str(left)}


def test_folder_filter_does_not_match_a_similar_sibling_name(tmp_path):
    notes = tmp_path / "notes"
    notes2 = tmp_path / "notes2"
    notes.mkdir()
    notes2.mkdir()
    (notes / "a.txt").write_text("bluebird in notes", encoding="utf-8")
    (notes2 / "b.txt").write_text("bluebird in notes2", encoding="utf-8")
    conn = docs.connect(tmp_path / "docs.db")
    docs.reindex(conn, tmp_path, _extractor, exts={".txt"})

    hits = docs.search(conn, "bluebird", path=str(notes))

    assert hits and all(str(notes2) not in hit["path"] for hit in hits)
    assert any(str(notes / "a.txt") == hit["path"] for hit in hits)


def test_docs_lookup_and_tool_accept_path_filter(parth, tmp_path):
    unit1, unit2 = _index_nested(parth, tmp_path)

    direct = parth.docs_lookup("photosynthesis", path=str(unit1))
    tool = parth.call_tool("search_docs", {
        "query": "photosynthesis", "path": str(unit1)})

    for out in (direct, tool):
        assert "unit1" in out
        assert "unit2" not in out
    schema = next(t for t in parth.TOOLS if t["function"]["name"] == "search_docs")
    assert "path" in schema["function"]["parameters"]["properties"]


def test_retrieval_block_filters_when_request_names_a_path(parth, tmp_path):
    unit1, unit2 = _index_nested(parth, tmp_path)
    request = f"what do my notes in {unit1} say about photosynthesis"

    out = parth._retrieve_block(None, request)

    assert "unit1" in out
    assert "unit2" not in out


def test_retrieval_block_uses_the_chat_folder_filter(parth, tmp_path):
    unit1, unit2 = _index_nested(parth, tmp_path)

    out = parth._retrieve_block(unit1, "what do my notes say about photosynthesis")

    assert "unit1" in out
    assert "unit2" not in out
