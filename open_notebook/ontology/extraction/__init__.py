"""Local, page-aware extraction for ontology imports (issue #19).

Everything here runs on this machine: PDF text and layout come from
``pdfplumber``; OCR uses Apple's Vision framework or a local ``tesseract``
binary; DOCX structure comes from the built-in ``python-docx`` reader and
legacy DOC/RTF goes through an operator-approved local converter (default
LibreOffice). No parser, OCR service or converter endpoint is ever contacted.

The output of every extractor is an :class:`ExtractionResult`: an ordered list
of :class:`Segment` records that keep the original-language text and the
locators an engineer needs to find it again (page, printed page label, clause,
table row and column labels, footnotes, figure references and optional
bounding boxes), plus the extraction's digest and version so a later import can
reuse it without re-parsing.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

#: Bumped whenever a change to this package would produce different segments
#: for the same bytes. An extraction records it, so a stored extract from an
#: older version is re-run instead of reused.
EXTRACTION_VERSION = "racn-extract-1"

#: Segment kinds, in the order a reader meets them.
SEGMENT_KINDS: tuple[str, ...] = (
    "heading",
    "clause",
    "paragraph",
    "table",
    "table_row",
    "footnote",
    "figure",
    "caption",
    "header",
    "footer",
)


class ExtractionFailed(Exception):
    """A document could not be extracted; the message is actionable."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


#: pdfplumber writes a glyph it has no Unicode mapping for as ``(cid:N)``.
_UNMAPPED_GLYPH = re.compile(r"\(cid:[0-9]+\)")


def normalise_space(text: str) -> str:
    """Collapse runs of whitespace without touching the text itself."""
    return " ".join(text.split())


def clean_text(text: str) -> str:
    """Extracted text with glyphs the font gave no Unicode mapping for removed.

    A skipped glyph is a real loss, but keeping ``(cid:12)`` in the stored
    Source text would be worse: it is not the document's text and would end up
    in every quote, embedding and search hit taken from that passage.
    """
    without = _UNMAPPED_GLYPH.sub("", text)
    without = re.sub(r"[ \t]{2,}", " ", without)
    return " ".join(without.split())


@dataclass(frozen=True)
class Segment:
    """One addressable piece of a document, with its locator.

    ``locator`` holds the stable fields that describe where the text came from:
    ``page`` (1-based physical page), ``printed_label`` (the page label as
    printed, when it could be read), ``clause`` (the printed clause number, or
    the inherited number for a wrapped paragraph), ``table`` / ``row`` /
    ``column`` (table labels), ``figure`` and ``bbox``
    (``[x0, top, x1, bottom]`` in page points, with the origin at the top left).
    """

    ordinal: int
    kind: str
    text: str
    locator: dict[str, Any] = field(default_factory=dict)
    derived_from: str | None = None
    notes: tuple[str, ...] = ()

    def as_record(self) -> dict[str, Any]:
        return {
            "ordinal": self.ordinal,
            "kind": self.kind,
            "text": self.text,
            "locator": dict(self.locator),
            "derived_from": self.derived_from,
            "notes": list(self.notes),
        }


@dataclass
class ExtractionResult:
    """A whole document extract plus what produced it."""

    parser: str
    parser_version: str
    media_type: str
    segments: list[Segment]
    metadata: dict[str, Any] = field(default_factory=dict)
    #: Non-fatal problems worth reporting to the operator (a page that OCR could
    #: not read, a converter warning). Never a reason to call the extract bad.
    warnings: list[str] = field(default_factory=list)
    #: Component versions that took part in the extraction (pdfplumber, OCR
    #: engine, converter), so a stored extract states its own provenance.
    provenance: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n\n".join(segment.text for segment in self.segments if segment.text)

    @property
    def page_count(self) -> int:
        value = self.metadata.get("pages")
        return int(value) if isinstance(value, int) else 0

    def digest(self) -> str:
        """The digest of the extract itself, independent of when it ran.

        It covers the version, parser identity and every segment, so a reused
        extract can be checked against the stored digest before it is trusted.
        """
        return sha256_text(
            "\n".join(
                [
                    EXTRACTION_VERSION,
                    self.parser,
                    self.parser_version,
                    self.media_type,
                    *(
                        f"{seg.ordinal}|{seg.kind}|{seg.text}|"
                        f"{sorted(seg.locator.items())!r}"
                        for seg in self.segments
                    ),
                ]
            )
        )

    def manifest(self) -> dict[str, Any]:
        """The stored item an import reports for this extract."""
        return {
            "parser": self.parser,
            "parser_version": self.parser_version,
            "media_type": self.media_type,
            "extraction_version": EXTRACTION_VERSION,
            "extract_sha256": self.digest(),
            "segment_count": len(self.segments),
            "page_count": self.page_count,
            "provenance": dict(self.provenance),
            "warnings": list(self.warnings),
        }


def renumber(segments: Iterable[Segment]) -> list[Segment]:
    """Give the segments consecutive ordinals, starting at 1."""
    ordered = sorted(segments, key=lambda segment: segment.ordinal)
    return [
        Segment(
            ordinal=index,
            kind=segment.kind,
            text=segment.text,
            locator=segment.locator,
            derived_from=segment.derived_from,
            notes=segment.notes,
        )
        for index, segment in enumerate(ordered, start=1)
    ]


def count_segments(result: "ExtractionResult") -> dict[str, int]:
    counts: dict[str, int] = {}
    for segment in result.segments:
        counts[segment.kind] = counts.get(segment.kind, 0) + 1
    return counts
