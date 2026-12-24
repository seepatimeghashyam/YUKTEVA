"""N3: shared parsing for read_file line, page and slide ranges.

PARTH and NALA both read the same files. These helpers keep offset/limit line
ranges and PDF page / PPTX slide ranges identical in both agents: 1-based
inclusive line numbers, a limit as a count, page specs such as "2", "2-4" or
"1,3-5", an end past the last page clamped to the end, and the same clear
errors for invalid or past-end requests.
"""

import re

_PAGE_SPEC_RX = re.compile(r"^\d+(?:\s*[-,]\s*\d+)*$")


def _whole_number(value, label):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, ""
    if isinstance(value, bool):
        return None, f"invalid range: {label} must be a whole number"
    if isinstance(value, float):
        if not value.is_integer():
            return None, f"invalid range: {label} must be a whole number"
        return int(value), ""
    try:
        return int(str(value).strip()), ""
    except (TypeError, ValueError):
        return None, f"invalid range: {label} must be a whole number"


def parse_line_range(offset, limit, total):
    """Return ((first, last), error) for 1-based inclusive line numbers."""
    first, err = _whole_number(offset, "offset")
    if err:
        return None, err
    count, err = _whole_number(limit, "limit")
    if err:
        return None, err
    first = 1 if first is None else first
    if first < 1:
        return None, "invalid range: offset must be at least 1"
    if count is not None and count < 1:
        return None, "invalid range: limit must be at least 1"
    if first > total:
        return None, f"file has only {total} lines"
    last = total if count is None else min(total, first + count - 1)
    return (first, last), ""


def parse_page_spec(spec, total, noun="page"):
    """Return ([page numbers], error) for a 1-based page/slide spec.

    None or an empty string means no filter (all pages). Numbers past the last
    page are clamped when the range started inside the document, and rejected
    with an out-of-range error when the first requested value is past the end.
    """
    if spec is None:
        return None, ""
    if isinstance(spec, bool):
        return None, f"invalid page range: {spec!r}"
    text = str(spec).strip().replace("\u2013", "-").replace("\u2014", "-")
    if not text:
        return None, ""
    if not _PAGE_SPEC_RX.match(text):
        return None, f"invalid page range: {text!r}"
    wanted = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            return None, f"invalid page range: {text!r}"
        if "-" in part:
            if part.count("-") != 1:
                return None, f"invalid page range: {text!r}"
            a_text, b_text = (piece.strip() for piece in part.split("-", 1))
            a, b = int(a_text), int(b_text)
            if a < 1 or b < 1 or a > b:
                return None, f"invalid page range: {text!r}"
            wanted.extend(range(a, b + 1))
        else:
            number = int(part)
            if number < 1:
                return None, f"invalid page range: {text!r}"
            wanted.append(number)
    wanted = sorted(set(wanted))
    if not wanted:
        return None, f"invalid page range: {text!r}"
    if wanted[0] > total:
        return None, (f"{noun} {wanted[0]} is out of range: "
                      f"document has {total} {noun}{'' if total == 1 else 's'}")
    return [number for number in wanted if number <= total], ""


def format_page_nums(numbers):
    """Compact "2", "2-4", "1,3-5" form for a sorted list of page numbers."""
    if not numbers:
        return ""
    groups, start, prev = [], None, None
    for number in numbers:
        if start is None:
            start = prev = number
        elif number == prev + 1:
            prev = number
        else:
            groups.append((start, prev))
            start = prev = number
    if start is not None:
        groups.append((start, prev))
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in groups)
