"""Clause-number recognition for engineering text.

A bare number is a clause only in a document that is actually numbered, so the
caller decides once whether a page or document uses clause labels and this
module applies that decision. Decimals in running text ("120.5 mm", "0.8 MPa")
are rejected unless the same label was seen as a heading somewhere in the
document, which is how a standard's sub-clause number gets recognised.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: ``4``, ``4.2``, ``4.2.1.1``, ``A.3``, ``B.2.1``. A single integer is accepted
#: only when it is followed by whitespace, so a stray digit is not a clause.
_LEADING = re.compile(
    r"^(?P<label>(?:(?P<int>[0-9]{1,3})|(?P<annex>[A-Z]))"
    r"(?:\.(?:[0-9]{1,3}|[A-Z])){0,6})(?P<dot>\.?)(?=[ \t\u00a0]|$)"
)

#: A heading that carries a clause label: ``4.2.1 Calculation`` or, in a
#: standard that writes it that way, ``1. Scope``. The trimmed label decides
#: whether a later paragraph keeps its number, so trailing zero sections
#: ("2.0") are dropped exactly as a reader drops them.
_HEADING = re.compile(
    r"^(?P<label>(?:[0-9]{1,3}|[A-Z])(?:\.[0-9]{1,3}){0,5})\.?\s+[^a-z\s]"
)

#: The deepest level a clause may descend to. A standard runs 4, 4.2, 4.2.1,
#: 4.2.1.1 and back to 4.3; a fifth level below a section is a measurement.
_DEEPEST_DEPTH = 4


def labelled_heading_in_range(label: str) -> bool:
    """True when ``label`` is plausibly a clause number, not a measurement."""
    first = label.split(".")[0]
    if first.isalpha():
        return True
    return 0 < int(first) <= ClauseStyle.MAX_SECTION


def trim_label(label: str) -> str:
    """``1.0`` reads as ``1`` and ``4.2.0`` as ``4.2``; anything else is kept."""
    parts = label.split(".")
    while len(parts) > 1 and parts[-1] == "0":
        parts.pop()
    return ".".join(parts)


@dataclass(frozen=True)
class ClauseMatch:
    label: str
    rest: str


@dataclass
class ClauseStyle:
    """What a document's clause numbering looks like."""

    numbered: bool = False
    #: Clause labels seen as headings elsewhere in the document. A label in this
    #: set is a clause wherever it appears, which is what makes a sub-clause
    #: number such as ``4.2.1.1`` safe to recognise in front of running text.
    headings: set[str] = field(default_factory=set)

    #: A printed number only opens a clause inside this range. A standard's
    #: sections stay small; "110" at the start of a line is a test result.
    MAX_SECTION = 99

    def learn(self, line: str) -> None:
        """Record a heading line, and whether it carries a clause number."""
        match = _HEADING.match(line.strip())
        if not match:
            return
        label = trim_label(match.group("label"))
        if labelled_heading_in_range(label):
            self.numbered = True
            self.headings.add(label)

    def continues(self, label: str, current: str | None) -> bool:
        """False for a measurement that merely looks like a clause number.

        ``120.5 mm`` matches the shape of ``4.2.1``; what tells them apart is
        where the number falls in the document's numbering. A clause follows
        the current one at the same or a shallower depth, or deepens it by one
        level. ``0.8`` inside ``4.3.2`` does neither.
        """
        if not current:
            return True
        if label in self.headings:
            return True
        current_depth = clause_depth(current)
        depth = clause_depth(label)
        if depth <= current_depth:
            # Numbering narrows as it goes (4.3.2 -> 4.4) but never returns to
            # a shallower bare decimal ("0.3" under "4.3"): a lead of zero is
            # a measurement, not a sub-clause.
            return label.split(".")[0] == current.split(".")[0]
        # One level deeper than the current clause is a sub-clause of it,
        # provided it stays inside the depth a clause numbering reaches.
        if depth - current_depth != 1:
            return False
        return depth <= _DEEPEST_DEPTH


def _is_annex(label: str) -> bool:
    return label[:1].isalpha()


def match_clause(line: str, style: ClauseStyle) -> ClauseMatch | None:
    """Split the printed clause label off ``line`` when ``style`` allows it."""
    text = line.lstrip()
    match = _LEADING.match(text)
    if not match:
        return None
    label = trim_label(match.group("label"))
    if not re.fullmatch(r"[0-9A-Z][0-9A-Z.]*", label):
        return None
    rest = text[match.end() :].lstrip(" \t\u00a0")
    dotted = "." in label
    if not dotted and not _is_annex(label):
        # A lone integer opens a clause ("5  The assembly shall ...") only in a
        # numbered document, and only with text after it; otherwise it is a
        # list marker or a stray number.
        if style.numbered and rest:
            return ClauseMatch(label=label, rest=rest)
        return None
    if dotted and not rest:
        # "4.2" alone on a line is a heading only when the document numbers
        # its clauses; otherwise it is a measurement that wrapped.
        return ClauseMatch(label=label, rest="") if style.numbered else None
    if dotted and rest and label not in style.headings:
        if not (
            style.numbered and len(label.split(".")) >= 2 and not label[:1].isalpha()
        ):
            return None
        # Decimal guard: a number followed by a unit is a measurement, unless
        # the same label is a heading elsewhere in the document.
        first = _first_word(rest)
        if first and _looks_like_unit(first):
            return None
    return ClauseMatch(label=label, rest=rest)


def _first_word(text: str) -> str:
    parts = text.split(None, 1)
    return parts[0] if parts else ""


_UNIT_WORDS = frozenset(
    {
        "mm",
        "cm",
        "m",
        "km",
        "in",
        "inch",
        "µm",
        "um",
        "kg",
        "g",
        "mg",
        "n",
        "kn",
        "nm",
        "pa",
        "kpa",
        "mpa",
        "bar",
        "psi",
        "k",
        "°c",
        "c",
        "°f",
        "f",
        "h",
        "hr",
        "hrs",
        "s",
        "min",
        "ms",
        "l",
        "ml",
        "l/min",
        "lpm",
        "a",
        "v",
        "w",
        "kw",
        "hz",
        "%",
        "vol%",
        "wt%",
    }
)


def _looks_like_unit(word: str) -> bool:
    return word.lower().strip(".,;:()") in _UNIT_WORDS


def clause_depth(label: str) -> int:
    return len(label.split("."))
