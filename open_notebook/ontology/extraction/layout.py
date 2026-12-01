"""Text layout: words to lines, lines to blocks, and repeated page furniture.

The PDF and OCR extractors both end up with positioned text boxes, so the
grouping lives here once. A block is a run of lines that belong to the same
paragraph: the next line starts close enough below the previous one and does
not look like the start of a new numbered clause.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from open_notebook.ontology.extraction.clauses import ClauseStyle, match_clause
from open_notebook.ontology.extraction.locators import clamp_bbox

#: Words whose tops differ by less than this fraction of the line height sit on
#: the same line. A PDF sets a raised superscript slightly higher than its line.
LINE_TOLERANCE_RATIO = 0.5

#: A paragraph continues when the next baseline is no further below the
#: previous one than this multiple of the line height.
PARAGRAPH_GAP_RATIO = 1.7

#: A single-spaced column may be packed so tightly that a wrapped line sits
#: closer to the next paragraph's first line than the gap ratio above allows.
#: The indent then decides: this fraction of the widest line on the page.
INDENT_RATIO = 0.03

#: Lines this close to the top or bottom edge are page furniture candidates.
BAND_RATIO = 0.08

#: A footnote sits in the bottom of the page: this fraction of its height.
FOOTNOTE_BAND_RATIO = 0.8


@dataclass(frozen=True)
class Word:
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    size: float = 0.0
    font: str = ""
    confidence: float = 1.0


@dataclass(frozen=True)
class Line:
    words: tuple[Word, ...]
    page_width: float
    page_height: float

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words if word.text)

    @property
    def top(self) -> float:
        return min(word.top for word in self.words)

    @property
    def bottom(self) -> float:
        return max(word.bottom for word in self.words)

    @property
    def height(self) -> float:
        return max(self.bottom - self.top, 0.1)

    @property
    def size(self) -> float:
        sizes = [word.size for word in self.words if word.size]
        return max(sizes) if sizes else 0.0

    @property
    def confidence(self) -> float:
        return min(word.confidence for word in self.words)

    @property
    def bbox(self) -> list[float]:
        return clamp_bbox(
            [
                min(word.x0 for word in self.words),
                self.top,
                max(word.x1 for word in self.words),
                self.bottom,
            ],
            self.page_width,
            self.page_height,
        )

    def without(self, words: Iterable[Word]) -> "Line":
        removed = id_set(words)
        kept = tuple(word for word in self.words if id(word) not in removed)
        return Line(
            words=kept, page_width=self.page_width, page_height=self.page_height
        )

    def in_band(self) -> bool:
        margin = self.page_height * BAND_RATIO
        return self.top <= margin or self.bottom >= self.page_height - margin

    def in_footer(self) -> bool:
        return self.bottom >= self.page_height * (1 - BAND_RATIO)

    def in_header(self) -> bool:
        return self.top <= self.page_height * BAND_RATIO


def id_set(words: Iterable[Word]) -> set[int]:
    return {id(word) for word in words}


@dataclass(frozen=True)
class Block:
    lines: tuple[Line, ...]
    page: int
    page_label: str | None = None

    @property
    def text(self) -> str:
        return " ".join(" ".join(line.text.split()) for line in self.lines)

    @property
    def top(self) -> float:
        return self.lines[0].top

    @property
    def size(self) -> float:
        return max(line.size for line in self.lines)

    @property
    def bbox(self) -> list[float]:
        return clamp_bbox(
            [
                min(line.bbox[0] for line in self.lines),
                min(line.bbox[1] for line in self.lines),
                max(line.bbox[2] for line in self.lines),
                max(line.bbox[3] for line in self.lines),
            ],
            self.lines[0].page_width,
            self.lines[0].page_height,
        )


def group_lines(
    words: Sequence[Word], page_width: float, page_height: float
) -> list[Line]:
    """Group positioned words into lines, top to bottom, left to right."""
    rows: list[list[Word]] = []
    tops: list[float] = []
    for word in sorted(words, key=lambda item: (round(item.top, 1), item.x0)):
        tolerance = max(word.bottom - word.top, 1.0) * LINE_TOLERANCE_RATIO
        for index in range(len(rows) - 1, -1, -1):
            if abs(tops[index] - word.top) <= tolerance:
                rows[index].append(word)
                break
        else:
            rows.append([word])
            tops.append(word.top)
    lines = [
        Line(
            words=tuple(sorted(row, key=lambda item: item.x0)),
            page_width=page_width,
            page_height=page_height,
        )
        for row in rows
    ]
    return sorted(lines, key=lambda line: line.top)


def group_blocks(
    lines: Sequence[Line],
    page: int,
    page_label: str | None,
    style: ClauseStyle | None = None,
) -> list[Block]:
    """Group lines of one page into paragraphs."""
    blocks: list[list[Line]] = []
    previous: Line | None = None
    widest = max((line.bbox[2] - line.bbox[0] for line in lines), default=0.0)
    indent = widest * INDENT_RATIO
    for line in lines:
        if not line.text.strip():
            previous = None
            continue
        gone = previous
        starts_new = gone is None
        if gone is not None and style is not None and style.numbered:
            # A document that numbers its clauses separates them by layout,
            # whatever type size it sets the printed number in. A paragraph
            # that wraps reads as a number at the end of the previous line
            # followed by a bare decimal ("0.8 mm"), which a real sub-clause
            # is not: a break only follows a line that ends in punctuation.
            clause = match_clause(line.text, style)
            wrapped_decimal = (
                clause is not None
                and not match_clause(line.text, ClauseStyle(numbered=False))
                and "." in clause.label
                and not gone.text.rstrip().endswith(
                    (".", ":", ";", "!", "?", "。", "：")
                )
            )
            starts_new = (
                clause is not None and bool(clause.rest) and not wrapped_decimal
            )
        if gone is not None and not starts_new:
            gap = line.top - gone.bottom
            # A clause in a numbered standard sets its heading in body type,
            # so the separated heading line is the only paragraph break there.
            starts_new = gap > gone.height * (
                1.15 if style is not None and style.numbered else PARAGRAPH_GAP_RATIO
            )
            if not starts_new and indent > 0:
                # The previous line stopped short of the column edge and this
                # one starts to the right of it: the paragraph ended there.
                short = gone.bbox[2] < widest - indent
                indented = line.bbox[0] >= gone.bbox[0] + indent
                starts_new = short and indented
        if not starts_new and style is not None and style.numbered:
            # In a numbered standard every printed number opens a clause, even
            # when the layout runs them together without a blank line.
            clause = match_clause(line.text, style)
            starts_new = clause is not None and bool(clause.rest)
        if starts_new:
            blocks.append([line])
        else:
            blocks[-1].append(line)
        previous = line
    return [
        Block(lines=tuple(block), page=page, page_label=page_label)
        for block in blocks
        if block
    ]


FurnitureKey = tuple[str, ...]


def line_tokens(line: Line) -> list[str]:
    """A line as comparable tokens.

    A run of digits becomes one wildcard: a standard's header carries an issue
    date that changes between pages while the row itself does not, so "172021"
    and "292021" must compare equal. Consecutive digit runs collapse into one.
    """
    tokens: list[str] = []
    for word in line.words:
        if word.text[:1].isdigit():
            if tokens and tokens[-1] == "\u2026":
                continue
            tokens.append("\u2026")
        else:
            tokens.append(word.text)
    return tokens


def furniture_key(line: Line) -> FurnitureKey:
    """The key a page's furniture is matched by: band, then words."""
    if line.in_header():
        return ("H", *line_tokens(line))
    if line.in_footer():
        return ("F", *line_tokens(line))
    return ("B", " ".join(line.text.split()))


def repeating_lines(
    pages: Sequence[Sequence[Line]], *, minimum: int = 2
) -> set[FurnitureKey]:
    """Page furniture: margin lines that appear on at least ``minimum`` pages.

    Only the top and bottom bands are considered. A line on a single page is
    content (a first-page title, a footnote, a table caption), and a line
    repeated inside the page body is content too: a requirement quoted in two
    sections must stay addressable in both, so body text never becomes
    furniture however often it repeats.
    """
    counts: dict[FurnitureKey, int] = {}
    for lines in pages:
        for key in {
            furniture_key(line)
            for line in lines
            if line.text.strip() and line.in_band()
        }:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, count in counts.items() if count >= minimum}


def _clean(text: str) -> str:
    return " ".join(text.split())


def heading_style(blocks: Sequence[Block]) -> float:
    """The body text size: the size that carries the most text."""
    weights: dict[float, int] = {}
    for block in blocks:
        size = round(block.size, 1)
        weights[size] = weights.get(size, 0) + len(block.text)
    if not weights:
        return 0.0
    return max(weights.items(), key=lambda item: item[1])[0]


def usual_block_size(blocks: Sequence[Block]) -> float:
    """The most common block size: what a one-size text layer reports."""
    counts: dict[float, int] = {}
    for block in blocks:
        size = round(block.size, 1)
        counts[size] = counts.get(size, 0) + 1
    if not counts:
        return 0.0
    return max(counts.items(), key=lambda item: item[1])[0]


def is_heading(
    block: Block, body_size: float, style: ClauseStyle, usual_size: float | None = None
) -> bool:
    """A title, or a numbered line on its own, opens a section.

    A title is a short line set larger than the body text. A document whose
    whole text layer reports one nominal size (Type3 fonts and some scanners
    do) is judged by layout only: a short unpunctuated line separate from the
    paragraphs around it. A numbered heading is recognised by its number.
    """
    text = block.text.strip()
    if not text:
        return False
    heading = match_clause(text, style)
    if heading is not None and not heading.rest:
        return True
    if len(text) > 90 or len(block.lines) > 2:
        return False
    if body_size > 0 and block.size >= body_size * 1.15:
        return True
    if usual_size is None:
        return False
    if abs(block.size - usual_size) <= usual_size * 0.05 and not text.endswith(
        (".", ":", ";", ",", "。", "：")
    ):
        return len(text.split()) <= 12 and not text[0].islower()
    return False
