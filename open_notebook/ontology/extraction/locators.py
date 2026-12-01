"""Stable locator fields derived from extracted text.

The helpers here implement the small, deterministic conventions every
extractor shares: caption labels, footnote collection, figure and table
references, bounding boxes and the page label a printed page carries. Clause
numbering lives in :mod:`open_notebook.ontology.extraction.clauses`, because it
needs to know whether a document is numbered at all.
"""

from __future__ import annotations

import re
from typing import Iterable

#: A table/figure label that starts a line, e.g. ``Table 3``, ``Figure 4``,
#: ``表 2``, ``图 3``. Chinese labels are accepted because the corpus is
#: bilingual, and the label is kept verbatim.
_CAPTION = re.compile(
    r"^(?P<label>(?:table|figure|fig\.|tab\.|图表|表|图)\s*"
    r"(?:[0-9]+[A-Za-z]?(?:[.\-][0-9]+)*|[IVXLC]+)(?:[.:\u2014\-])?)",
    re.IGNORECASE,
)

#: A superscript footnote marker rendered inline, ``... swelling.^2`` or with
#: the Unicode superscript digits some PDFs carry.
_FOOTNOTE_MARKER = re.compile(r"(?:(?<=\S)\^([0-9]{1,3})(?=\s|$))")

#: A reference to a figure or table inside a sentence.
_FIGURE_REFERENCE = re.compile(
    r"\b(?:see\s+|per\s+|in\s+)?(?P<label>figure|fig\.?|table|tab\.?)\s*"
    r"(?P<number>[0-9]+[A-Za-z]?(?:[.\-][0-9]+)*|[IVXLC]+)",
    re.IGNORECASE,
)

#: A printed page label: arabic, roman, or a dotted section form. Matched only
#: against text sitting in the page's header or footer band.
_PAGE_LABEL = re.compile(
    r"(?:(?:page|p\.|pg\.|seite|página|页)\s*)?"
    r"(?P<label>[0-9]{1,4}|[ivxlcIVXLC]{1,7}|[0-9]{1,3}(?:\.[0-9]{1,3}){1,3})"
    r"(?:\s*(?:/|of|von|de)\s*[0-9]{1,4})?",
    re.IGNORECASE,
)

#: A running header repeats on consecutive pages; only then is it recognised.
_RUNNING_HEADER_MAX_LENGTH = 120


def caption_label(line: str) -> str | None:
    """The ``Table 3`` / ``Figure 4`` / ``表 2`` label a line starts with."""
    match = _CAPTION.match(line.strip())
    if not match:
        return None
    return " ".join(match.group("label").split())


def figure_references(text: str) -> list[str]:
    """Figure and table references mentioned in ``text``, normalised."""
    seen: list[str] = []
    for match in _FIGURE_REFERENCE.finditer(text):
        word = match.group("label").lower().replace(".", "")
        word = {"fig": "figure", "tab": "table"}.get(word, word)
        value = f"{word} {match.group('number').upper()}"
        if value not in seen:
            seen.append(value)
    return seen


def footnote_markers(text: str) -> list[str]:
    """Footnote markers found inline in ``text``."""
    return [match.group(1) for match in _FOOTNOTE_MARKER.finditer(text)]


def page_label_from_band(
    candidates: Iterable[str],
) -> tuple[str | None, str | None]:
    """The printed page label in a header/footer band.

    Returns ``(label, other_header_text)``: the first candidate line that is a
    page label, and the first that is a running header repeating across pages
    (decided by the caller, which passes only the repeating ones). A band with
    neither returns ``(None, None)``.
    """
    label: str | None = None
    other: str | None = None
    for line in candidates:
        stripped = " ".join(line.split())
        if not stripped:
            continue
        if label is None:
            match = _PAGE_LABEL.fullmatch(stripped)
            if match:
                label = match.group("label")
                continue
        if other is None and len(stripped) <= _RUNNING_HEADER_MAX_LENGTH:
            other = stripped
    return label, other


def repeating_lines(pages: list[list[str]], band: int = 2) -> set[str]:
    """Lines that appear in the header or footer band of more than one page.

    A line present on a single page is page content (a first-page title, a
    footnote), never a running header.
    """
    counts: dict[str, int] = {}
    for lines in pages:
        for line in set(" ".join(raw.split()) for raw in lines[:band] + lines[-band:]):
            if line:
                counts[line] = counts.get(line, 0) + 1
    return {line for line, count in counts.items() if count > 1}


def clamp_bbox(
    bbox: Iterable[float], page_width: float, page_height: float
) -> list[float]:
    """Clamp a ``[x0, top, x1, bottom]`` box to the page and round it."""
    x0, top, x1, bottom = (float(value) for value in bbox)
    x0 = min(max(x0, 0.0), page_width)
    x1 = min(max(x1, 0.0), page_width)
    top = min(max(top, 0.0), page_height)
    bottom = min(max(bottom, 0.0), page_height)
    if x1 < x0:
        x0, x1 = x1, x0
    if bottom < top:
        top, bottom = bottom, top
    return [round(x0, 1), round(top, 1), round(x1, 1), round(bottom, 1)]


def union_bbox(boxes: Iterable[Iterable[float]]) -> list[float] | None:
    collected = [list(box) for box in boxes]
    if not collected:
        return None
    return [
        min(box[0] for box in collected),
        min(box[1] for box in collected),
        max(box[2] for box in collected),
        max(box[3] for box in collected),
    ]
