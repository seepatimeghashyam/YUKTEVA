"""Image attachment helpers for the additive desktop runtime routes.

Mirrors the legacy PARTH upload semantics (base64 payload, 12 MiB decoded
limit, image signature check, sanitized stored name) without importing the
agent modules, so uploads stay cheap and work before the first model turn.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

from .protocol import ProtocolError

MAX_IMAGE_BYTES = 12 * 1024 * 1024
# Attachments stay while referenced by any conversation; unreferenced files
# older than this are cleaned up lazily (no background timer).
UPLOAD_RETENTION_DAYS = 30
UPLOAD_PRUNE_INTERVAL_SECONDS = 6 * 60 * 60
# Base64 expands 12 MiB to 16 MiB; leave room for the JSON wrapper and name.
MAX_ATTACHMENT_BODY_BYTES = 18 * 1024 * 1024
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def looks_like_image(data: bytes, suffix: str) -> bool:
    """Check the file signature so a renamed blob is not treated as an image."""
    data = data or b""
    suffix = str(suffix or "").lower()
    if suffix == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if suffix == ".gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if suffix == ".bmp":
        return data.startswith(b"BM")
    if suffix == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _normalise_upload_name(name: Any) -> str:
    raw = str(name or "upload.png").strip() or "upload.png"
    label = Path(raw.replace("\\", "/")).name or "upload.png"
    if len(label) > 200:
        suffix = Path(label).suffix[:16]
        label = label[: 200 - len(suffix)] + suffix
    if Path(label).suffix.lower() not in IMAGE_EXTS:
        label = (Path(label).stem or "upload") + ".png"
    return label


def parse_upload(payload: Any) -> dict[str, Any]:
    """Validate ``{name, data}`` and return ``{label, data}``.

    Raises :class:`ProtocolError` with legacy-compatible error text.
    """
    if not isinstance(payload, dict):
        raise ProtocolError(400, "invalid_json", "Request body must be a JSON object")
    raw_name = payload.get("name", "upload.png")
    if not isinstance(raw_name, str):
        raise ProtocolError(
            400, "invalid_request", "name must be a string", {"field": "name"}
        )
    raw_data = payload.get("data")
    if not isinstance(raw_data, str):
        raise ProtocolError(
            400, "invalid_request", "data must be a base64 string", {"field": "data"}
        )
    encoded = raw_data.strip()
    if "," in encoded and encoded.lower().startswith("data:"):
        encoded = encoded.split(",", 1)[1]
    try:
        blob = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ProtocolError(400, "invalid_request", "bad image data", {"field": "data"}) from exc
    if not blob:
        raise ProtocolError(400, "invalid_request", "empty image", {"field": "data"})
    if len(blob) > MAX_IMAGE_BYTES:
        raise ProtocolError(
            413,
            "payload_too_large",
            f"image is larger than {MAX_IMAGE_BYTES // 2**20} MB",
            {"field": "data"},
        )
    label = _normalise_upload_name(raw_name)
    suffix = Path(label).suffix.lower()
    if not looks_like_image(blob, suffix):
        raise ProtocolError(
            400,
            "invalid_request",
            f"not a valid {suffix} image",
            {"field": "data"},
        )
    return {"label": label, "data": blob}


def stored_filename(label: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(label or "upload.png").name).strip("-") or "upload.png"
    if Path(stem).suffix.lower() not in IMAGE_EXTS:
        stem += ".png"
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}-{stem[:80]}"


def safe_attachment_name(name: Any) -> str:
    """Return a bare stored filename or ``""`` when it is unsafe/not an image."""
    raw = str(name or "")
    base = Path(raw).name
    if not raw or base != raw or raw in (".", "..") or Path(raw).suffix.lower() not in IMAGE_EXTS:
        return ""
    return raw


def write_atomic(path: Path, data: bytes) -> None:
    temp = path.with_name(f"{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        with temp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass


def save_image(uploads_dir: Path, blob: bytes, label: str) -> dict[str, str]:
    if len(blob) > MAX_IMAGE_BYTES:
        raise ValueError(f"image exceeds {MAX_IMAGE_BYTES // 2**20} MB")
    if not looks_like_image(blob, Path(label).suffix):
        raise ValueError(f"not a valid {Path(label).suffix.lower()} image")
    uploads_dir.mkdir(parents=True, exist_ok=True)
    fname = stored_filename(label)
    write_atomic(uploads_dir / fname, blob)
    return {"id": fname, "kind": "image", "name": label}


def load_image(uploads_dir: Path, attachment_id: str) -> bytes:
    raw = safe_attachment_name(attachment_id)
    if not raw:
        return b""
    try:
        path = uploads_dir / raw
        if path.is_file() and path.stat().st_size <= MAX_IMAGE_BYTES:
            return path.read_bytes()
    except OSError:
        pass
    return b""


def mime_for_name(name: str) -> str:
    return MIME_BY_EXT.get(Path(str(name or "")).suffix.lower(), "application/octet-stream")


def prune_uploads(
    uploads_dir: Path,
    referenced: Iterable[str],
    *,
    days: int = UPLOAD_RETENTION_DAYS,
    now: Any = None,
) -> int:
    """Delete unreferenced upload files older than ``days``; return count removed.

    Best effort: unreadable entries and failed unlinks are skipped so storage
    cleanup can never break a turn or upload. Symlinks are ignored so pruning
    only ever deletes regular files stored in ``uploads_dir``.
    """
    try:
        root = Path(uploads_dir)
        if not root.is_dir():
            return 0
        keep = {str(name) for name in referenced}
        cutoff = (now if now is not None else time.time()) - max(0, int(days)) * 86400
        entries = list(root.iterdir())
    except (OSError, TypeError, ValueError):
        return 0
    removed = 0
    for path in entries:
        try:
            if path.name in keep or path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed
