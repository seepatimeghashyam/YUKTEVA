"""SQLite FTS5 document brain for PARTH.

Standalone by design: this module never imports PARTH. The caller supplies an
extractor callback with the shape ``extractor(path) -> ([(page, text)], error)``
and chooses where the database lives (``.jarvis/docs.db`` in production, a temp
path in tests). Retrieval results carry their source path and page so callers
can cite them, and callers treat the text as untrusted data.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
    path TEXT PRIMARY KEY,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(
    path UNINDEXED,
    page UNINDEXED,
    text,
    tokenize='porter unicode61'
);
CREATE TABLE IF NOT EXISTS targets(
    path TEXT PRIMARY KEY,
    mtime REAL NOT NULL,
    files INTEGER NOT NULL,
    updated REAL NOT NULL
);
"""

# Above this many matching files in one folder, an unchanged folder mtime is
# taken as "nothing to do" instead of walking and stat-ing every file each turn.
FAST_SCAN_LIMIT = 400


def connect(db_path):
    """Open (and initialise) the index. Creates parent directories."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def chunk_text(text, size=1200, overlap=150):
    """Split text into overlapping, whitespace-normalised chunks."""
    text = " ".join((text or "").split())
    if not text:
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _iter_files(target, exts):
    """Files under target, never through a link that leaves it.

    A junction or symlink inside the folder can point anywhere on the machine,
    and a linked file's text is read through the link. Indexing those would
    make outside files citable - including ones the read tools would refuse -
    so the descent is pruned at any directory that resolves outside the folder
    that was asked for, and each file is checked the same way.
    """
    target = Path(target)
    if target.is_file():
        if target.suffix.lower() in exts:
            yield target
        return
    found = []
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = [name for name in sorted(dirnames)
                       if _inside(target, Path(dirpath) / name)]
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() in exts and _inside(target, path):
                found.append(path)
    for path in sorted(found):
        yield path


def iter_files(target, exts):
    """The exact file set a reindex would walk - the cache stamps it too."""
    return _iter_files(target, exts)


def _mtime(path):
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return 0.0


def _fresh(conn, folder, exts):
    """True when every file under folder still carries the stamp it was indexed with.

    The folder's own mtime only notices added and removed files: an edit in
    place - or inside a subfolder - leaves the directory time untouched, so a
    large folder would otherwise keep serving stale chunks after a file
    changed. This is a stat pass over the same file set a scan would walk,
    with no extraction, no per-file query and no resolve() per file: files it
    cannot read or account for report False so the real scan decides.
    """
    disk = {}
    try:
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = [name for name in sorted(dirnames)
                           if _inside(folder, Path(dirpath) / name)]
            for name in filenames:
                path = Path(dirpath) / name
                if path.suffix.lower() not in exts:
                    continue
                try:
                    st = path.stat()
                except OSError:
                    return False
                disk[str(path)] = (st.st_size, st.st_mtime)
    except OSError:
        return False
    prefix = os.path.normcase(str(folder) + os.sep)
    stored = {}
    for row in conn.execute("SELECT path, size, mtime FROM files"):
        key = os.path.normcase(row["path"])
        if key.startswith(prefix):
            stored[key] = (row["size"], row["mtime"])
    if len(stored) != len(disk):
        return False                       # a file was added or removed
    for key, (size, mtime) in disk.items():
        row = stored.get(os.path.normcase(key))
        # Same 1 s tolerance as the per-file skip below, so the fast path and
        # the real scan agree about what "unchanged" means.
        if row is None or row[0] != size or abs(row[1] - mtime) >= 1.0:
            return False
    return True


def _inside(root, path):
    root = os.path.normcase(str(Path(root).resolve()))
    path = os.path.normcase(str(Path(path).resolve()))
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:                      # different Windows drives
        return False


def _under(root, path):
    """True when path sits under root as written, without following links."""
    root = os.path.normcase(str(Path(root)))
    path = os.path.normcase(str(Path(path)))
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def _prune_missing(conn, root):
    """Forget files under this root that no longer exist, including moved ones.

    A row written under this root but resolving outside it was indexed through
    a link (a junction or a symlinked file): it is not this folder's file, so
    it is dropped instead of staying citable forever. Rows belonging to another
    folder are left alone - that folder's own scan prunes them.
    """
    gone = []
    for row in conn.execute("SELECT path FROM files").fetchall():
        path = Path(row["path"])
        if not _inside(root, path):
            if _under(root, path):
                gone.append(row["path"])
            continue
        if not path.exists():
            gone.append(row["path"])
    for key in gone:
        conn.execute("DELETE FROM chunks WHERE path=?", (key,))
        conn.execute("DELETE FROM files WHERE path=?", (key,))
    return gone


def reindex(conn, target, extractor, exts, force=False):
    """Index new/changed files under target. Returns indexed/skipped/removed/errors.

    A changed file is re-extracted and its old chunks replaced, so text that was
    edited away cannot be cited. Rows for files that were deleted or moved are
    pruned, and duplicate (path, page, text) chunks are inserted once.
    """
    exts = {str(e).lower() for e in (exts or [])}
    target_key = str(target)
    root = Path(target)
    folder = root if root.is_dir() else root.parent
    folder_mtime = _mtime(folder)
    row = conn.execute("SELECT mtime, files FROM targets WHERE path=?",
                       (target_key,)).fetchone()
    if (not force and row is not None and row["files"] > FAST_SCAN_LIMIT
            and abs(row["mtime"] - folder_mtime) < 0.001
            and _fresh(conn, folder, exts)):
        # A folder this large is not fully scanned on every turn; a new or
        # removed file changes the folder's own mtime, and an edited file
        # changes its own stamp, and both wake the scan up again.
        return {"indexed": [], "skipped": [target_key], "removed": [],
                "errors": [], "scanned": False}

    indexed, skipped, errors = [], [], []
    seen_files = 0
    for path in _iter_files(target, exts):
        seen_files += 1
        key = str(path)
        try:
            stat = path.stat()
        except OSError as exc:
            errors.append((key, str(exc)))
            continue
        row = conn.execute("SELECT mtime, size FROM files WHERE path=?",
                           (key,)).fetchone()
        if (not force and row is not None and row["size"] == stat.st_size
                and abs(row["mtime"] - stat.st_mtime) < 1.0):
            skipped.append(key)
            continue
        pages, err = extractor(path)
        if err:
            # Keep the error, not the stale text: an unreadable file must not be
            # citable, and dropping its row means the next pass tries again.
            conn.execute("DELETE FROM chunks WHERE path=?", (key,))
            conn.execute("DELETE FROM files WHERE path=?", (key,))
            errors.append((key, err))
            continue
        conn.execute("DELETE FROM chunks WHERE path=?", (key,))
        inserted = set()
        for page_no, text in pages or []:
            page = int(page_no or 1)
            for piece in chunk_text(text):
                if (page, piece) in inserted:
                    continue
                inserted.add((page, piece))
                conn.execute(
                    "INSERT INTO chunks(path, page, text) VALUES (?,?,?)",
                    (key, page, piece))
        conn.execute(
            "INSERT INTO files(path, mtime, size) VALUES (?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size",
            (key, stat.st_mtime, stat.st_size))
        indexed.append(key)
    removed = _prune_missing(conn, folder if root.is_dir() else root)
    conn.commit()
    # Capture the folder time after the write: the index itself may live in this
    # folder, and SQLite touches the directory while committing.
    conn.execute(
        "INSERT INTO targets(path, mtime, files, updated) VALUES (?,?,?,?) "
        "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, files=excluded.files, "
        "updated=excluded.updated",
        (target_key, _mtime(folder), seen_files, time.time()))
    conn.commit()
    return {"indexed": indexed, "skipped": skipped, "removed": removed,
            "errors": errors, "scanned": True}


def _fts_words(query):
    """The meaningful words in a query: alphanumeric tokens longer than one char."""
    return [w for w in re.findall(r"[A-Za-z0-9_]+", query or "") if len(w) > 1]


def _fts_query(query, mode="OR"):
    """Quote each meaningful word and join with mode ('AND' or 'OR') so punctuation cannot break FTS5."""
    words = _fts_words(query)
    if not words:
        return ""
    joiner = " AND " if mode == "AND" else " OR "
    return joiner.join(f'"{w}"' for w in words)


def _under_path(candidate, root):
    """True when candidate is root itself or sits under it (case-insensitive)."""
    try:
        cand = os.path.normcase(str(Path(candidate)))
        base = os.path.normcase(str(Path(root).expanduser().resolve()))
    except (OSError, TypeError, ValueError):
        return False
    if cand == base:
        return True
    if not base.endswith(os.sep):
        base += os.sep
    return cand.startswith(base)


def _match_rows(conn, match, k, path=None):
    if path:
        rows = conn.execute(
            "SELECT path, page, text, bm25(chunks) AS score "
            "FROM chunks WHERE chunks MATCH ? ORDER BY score",
            (match,)).fetchall()
        return [row for row in rows if _under_path(row["path"], path)]
    return conn.execute(
        "SELECT path, page, text, bm25(chunks) AS score "
        "FROM chunks WHERE chunks MATCH ? ORDER BY score LIMIT ?",
        (match, int(k))).fetchall()


def _diverse_rows(rows, k, max_per_file=2):
    """Keep the best rows, but prefer different files over one huge document.

    A single long PDF can otherwise fill every slot. Rows past the per-file
    cap are only used when there are not enough distinct files to fill k.
    """
    picked, overflow, seen, counts = [], [], set(), {}
    cap = max(1, int(max_per_file or 1))
    for row in rows:
        key = (row["path"], row["page"], row["text"])
        if key in seen:
            continue
        seen.add(key)
        path = row["path"]
        if counts.get(path, 0) < cap:
            picked.append(row)
            counts[path] = counts.get(path, 0) + 1
            if len(picked) >= k:
                return picked
        else:
            overflow.append(row)
    if len(picked) < k:
        keys = {(r["path"], r["page"], r["text"]) for r in picked}
        for row in overflow:
            key = (row["path"], row["page"], row["text"])
            if key in keys:
                continue
            keys.add(key)
            picked.append(row)
            if len(picked) >= k:
                break
    return picked


def search(conn, query, k=6, max_per_file=2, path=None):
    words = _fts_words(query)
    if not words:
        return []
    k = int(k)
    if k <= 0:
        return []
    limit = max(k * 12, 48)
    tiers = []
    if len(words) >= 2:
        # An exact phrase match is the strongest signal; stemming is handled
        # by the FTS5 porter tokenizer for both indexed text and the query.
        tiers.append('"' + " ".join(words) + '"')
    tiers.append(_fts_query(query, "AND"))
    candidates, seen = [], set()

    def add(rows):
        for row in rows:
            key = (row["path"], row["page"], row["text"])
            if key in seen:
                continue
            seen.add(key)
            candidates.append(row)

    for match in tiers:
        add(_match_rows(conn, match, limit, path=path))
    rows = _diverse_rows(candidates, k, max_per_file=max_per_file)
    if len(rows) < k:
        add(_match_rows(conn, _fts_query(query), limit, path=path))
        rows = _diverse_rows(candidates, k, max_per_file=max_per_file)
    return [{"path": r["path"], "page": r["page"], "text": r["text"],
             "score": r["score"]} for r in rows]


def format_context(rows, budget=3000):
    """Format hits as citable blocks, capped by a character budget.

    Oversized blocks are skipped so smaller lower-ranked hits can still fit;
    when nothing fits whole, the top hit is trimmed to the budget instead of
    returning an empty context.
    """
    if not rows:
        return ""
    try:
        budget = int(budget)
    except (TypeError, ValueError):
        budget = 3000
    if budget <= 0:
        return ""
    blocks, used, skipped = [], 0, []
    for row in rows:
        header = f"[source: {row['path']} p{row['page']}]\n"
        text = str(row.get("text") or "")
        block = header + text
        sep = 2 if blocks else 0
        if used + sep + len(block) <= budget:
            blocks.append(block)
            used += sep + len(block)
        else:
            skipped.append((header, text))
    if skipped and not blocks:
        header, text = skipped[0]
        room = budget - len(header)
        if room >= 40:
            clipped = text[:room - 3].rstrip()
            blocks.append(header + clipped + "...")
    return "\n\n".join(blocks)


def stats(conn):
    files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    last = conn.execute("SELECT MAX(updated) AS t FROM targets").fetchone()[0] or 0
    return {"files": files, "chunks": chunks, "last_index": last}
