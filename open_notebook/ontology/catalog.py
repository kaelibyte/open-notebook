"""Specification families, editions and their reconciliation (issue #20).

Three things that look alike are kept apart here:

* the **family** — the issuer and designation read as a whole series
  (``ISO 1402``, ``SAE J20``, ``CVS 58``). A type suffix belongs to the family
  (``SAE J20R3`` is its own series), and so does a document kind
  (``ISO 1402/AMD 1`` is a different document from ``ISO 1402``).
* the **edition** — one issue of a family, named by its date
  (``ISO 1402:2019``). Its revision, date, release or draft state and
  language are fields of the edition, not parts of its name.
* the **representation** — one byte-identical file that carries an edition.
  A file name is evidence about an edition, never the edition itself.

:func:`parse_designation` reads a printed designation,
:func:`parse_file_name` reads a collection file name, and
:func:`reconcile_edition` compares them with the document's own title block
and any explicit metadata. A disagreement is not smoothed over: every
disagreeing field is reported in ``conflicts`` with the value each source
gave. An undated designation resolves to its family and lists the dated
editions it might be, without choosing one. A revision or date is read only
when a source prints it; nothing is inferred from a file's position in a
sequence, and text the parser does not understand resolves to nothing.

:func:`family_item`, :func:`edition_item` and :func:`check_representation_item`
build the staged records a reconciliation produces, with deterministic keys, so
replaying an import over unchanged bytes upserts the same records.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology.models import make_key, validate_record_id

# --------------------------------------------------------------------------
# Vocabulary

#: A document's own statement of whether it is a published issue or a draft.
RELEASE = "release"
DRAFT = "draft"
UNKNOWN_STATE = "unknown"
ISSUE_STATES: tuple[str, ...] = (RELEASE, DRAFT, UNKNOWN_STATE)

#: Outcomes of reconciling a representation with its designation.
MATCHED = "matched"
CONFLICT = "conflict"
UNRECOGNISED = "unrecognised"

#: Why a field disagrees between the sources that state it.
NAME_VS_DOCUMENT = "name_vs_document"
NAME_VS_METADATA = "name_vs_metadata"
DOCUMENT_VS_METADATA = "document_vs_metadata"
METADATA_CONFLICT = "metadata_conflict"

#: Standards bodies read from the corpus. The list is closed on purpose: an
#: issuer comes from a known prefix, never from a capitalised word.
ISSUERS: dict[str, str] = {
    "ISO": "ISO",
    "ISO/IEC": "ISO/IEC",
    "ISO/TS": "ISO/TS",
    "ISO/TR": "ISO/TR",
    "ISO/PAS": "ISO/PAS",
    "IEC": "IEC",
    "SAE": "SAE",
    "ASTM": "ASTM",
    "DIN": "DIN",
    "EN": "EN",
    "JIS": "JIS",
    "JASO": "JASO",
    "GB": "GB",
    "GB/T": "GB/T",
    "API": "API",
    "BS": "BS",
    "ANSI": "ANSI",
    "ASME": "ASME",
    "CSAE": "CSAE",
    "CSA": "CSA",
    "UNECE": "UNECE",
    "AIAG": "AIAG",
    "VDA": "VDA",
    "CVS": "CVS",
    "GMW": "GMW",
    "GM": "GM",
    "MS": "MS",
    "RTS": "RTS",
    "KS": "KS",
}

#: Prefixes a standard itself prints in capitals (``CVS 58``, ``RTS-004``), so
#: they are matched case-sensitively. Other issuers may be written in any case.
_CASE_SENSITIVE = frozenset({"CVS", "RTS", "GMW", "GM", "MS", "JASO", "KS", "GB"})

#: Document kinds that name a document of their own within a family.
DOCUMENT_KINDS: dict[str, str] = {
    "AMD": "AMD",
    "AMENDMENT": "AMD",
    "COR": "COR",
    "CORRIGENDUM": "COR",
    "TECHNICAL_CORRIGENDUM": "COR",
}

#: Draft issue markers: ``ISO 1402: DIS 2019`` is a draft of that issue.
DRAFT_MARKERS = frozenset({"DIS", "WD", "CD", "FDIS", "NP", "PWI", "CDV", "DCOR"})

_YEAR = r"(?:17|18|19|20)[0-9]{2}"

_STATEMENT_KIND = r"(?:AMD|AMENDMENT|COR|CORRIGENDUM|TECHNICAL[ _]CORRIGENDUM)"

#: A designation as one token. A space only appears inside an issuer prefix
#: (``ISO/IEC``), between ``SAE`` and its number, or inside a document kind.
_DESIGNATION = re.compile(
    r"^(?P<prefix>[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z0-9]+)*)"
    r"\s+(?P<number>(?:[0-9]+|[A-Z]+[0-9]+)(?:[A-Z][A-Za-z0-9]*)?(?:-[0-9]+)*)"
    # The issue of the document itself: ``:2019``, ``:2019-10``, ``: DIS 2019``.
    r"(?:(?::\s*|\s+)(?P<head>"
    r"(?:DIS|WD|CD|FDIS)\s*:?\s*" + _YEAR + r"|" + _YEAR + r"(?:-[0-9]{2})?"
    r"))?"
    # An amendment or corrigendum of it: ``/AMD 1:2002``.
    r"(?:/\s*(?P<kind>" + _STATEMENT_KIND + r")\s*(?P<kind_number>[0-9]+)?"
    r"(?P<kind_head>\s*:?\s*(?:DIS|WD|CD|FDIS|" + _YEAR + r"(?:-[0-9]{2})?))?)?"
    r"\s*$"
)

#: A designation mentioned in running text, inside a sentence or a table cell
#: (``per ISO 1402``, ``tested to SAE J20R3``). Anchored on a known issuer and
#: read on its own by :func:`parse_designation`, so a title word never matches.
INLINE_DESIGNATION = re.compile(
    r"\b(?P<prefix>ISO(?:/[A-Z0-9]+)?|IEC|SAE|ASTM|DIN|EN|JIS|GB(?:/T)?|API|BS|"
    r"ANSI|ASME|CSAE|CSA|UNECE|AIAG|VDA|CVS|GMW|RTS|JASO|KS)"
    r"[\s\-]+(?P<number>(?:[0-9]+|[A-Z]+[0-9]+)(?:[A-Z][A-Za-z0-9]*)?(?:-[0-9]+)*)"
    r"(?P<rest>[ \t]*(?:"
    r"/\s*(?:AMD|AMENDMENT|COR|CORRIGENDUM)\s*[0-9]+(?:\s*:\s*" + _YEAR + r")?"
    r"|:\s*(?:DIS\s*:?\s*|WD\s*:?\s*|CD\s*:?\s*|FDIS\s*:?\s*)?"
    + _YEAR
    + r"(?:-[0-9]{2})?"
    r"|(?<=[ \t])(?:DIS|WD|CD|FDIS)[ \t]+" + _YEAR + r"))?",
)

_REVISION_STAMP = re.compile(
    r"\b(?:rev(?:ision)?|ed(?:ition)?)\.?\s*[:.]?\s*"
    r"(?P<revision>[0-9]{1,3}|[A-Z](?![A-Za-z]))",
    re.IGNORECASE,
)

_NAME_REVISION = re.compile(
    r"\b(?:rev(?:ision)?|ed(?:ition)?)\.?\s*(?P<revision>[0-9]{1,3}|[A-Z](?![A-Za-z]))\b",
    re.IGNORECASE,
)
_NAME_SHORT_REVISION = re.compile(r"\bR(?P<revision>[0-9]{1,3})\b(?!\s*[A-Za-z])")
_NAME_DATE = re.compile(
    r"(?<![0-9\-A-Za-z])(?P<year>" + _YEAR + r")(?:[-_. ]?(?P<month>0[1-9]|1[0-2]))?"
    r"(?![0-9])"
)
_NAME_LANGUAGE = re.compile(r"\((?P<label>EN|E|ZH|CN|中)\)", re.IGNORECASE)
_NAME_DRAFT = re.compile(r"\b(?P<label>DIS|WD|CD|FDIS|DRAFT)\b", re.IGNORECASE)


def _normalise_space(text: Any) -> str:
    return " ".join(str(text or "").split())


def _issuer(prefix: str) -> str | None:
    cleaned = _normalise_space(prefix).replace("-", " ")
    for candidate in sorted(ISSUERS, key=len, reverse=True):
        if candidate in _CASE_SENSITIVE:
            if cleaned.upper() == candidate.upper():
                return ISSUERS[candidate]
        elif cleaned.upper() == candidate.upper():
            return ISSUERS[candidate]
    return None


def _read_date(text: str) -> tuple[str | None, str | None]:
    """``(date, granularity)`` from ``2019`` or ``2019-10``, else nothing."""
    match = re.fullmatch(
        r"\s*(?P<year>" + _YEAR + r")(?:[-/](?P<month>0[1-9]|1[0-2]))?\s*",
        str(text or ""),
    )
    if not match:
        return None, None
    if match.group("month"):
        return f"{match.group('year')}-{match.group('month')}", "month"
    return match.group("year"), "year"


def _read_issue(
    head: str | None,
) -> tuple[str | None, str | None, str, str | None, str | None]:
    """An issue marker after the number.

    Returns ``(date, granularity, state, kind, revision)`` where ``kind`` and
    ``revision`` describe a document kind (``AMD 1``) when the marker names
    one. An unknown marker is a conflict the caller reports, never a date.
    """
    if not head:
        return None, None, UNKNOWN_STATE, None, None
    marker = _normalise_space(head).lstrip(":")
    upper = marker.upper()
    date, granularity = _read_date(marker)
    if date:
        return date, granularity, UNKNOWN_STATE, None, None
    if upper in DRAFT_MARKERS:
        return None, None, DRAFT, None, None
    draft = re.fullmatch(
        r"(?P<marker>[A-Za-z]+)\s*:?\s*(?P<year>" + _YEAR + r")", marker
    )
    if draft and draft.group("marker").upper() in DRAFT_MARKERS:
        date, granularity = _read_date(draft.group("year"))
        return date, granularity, DRAFT, None, None
    kind = DOCUMENT_KINDS.get(upper)
    if kind:
        return None, None, UNKNOWN_STATE, kind, "1"
    return None, None, UNKNOWN_STATE, "UNREAD:", marker


def _split_suffix(number: str) -> tuple[str, str | None]:
    """``J20R3`` gives ``("J20", "R3")``; the suffix names a different family."""
    match = re.fullmatch(r"(?P<base>[0-9]+)(?P<suffix>[A-Za-z][A-Za-z0-9]*)", number)
    if match:
        return match.group("base"), match.group("suffix")
    match = re.fullmatch(r"(?P<letters>[A-Z]+)(?P<base>[0-9]+)", number)
    if match:
        return match.group("letters") + match.group("base"), None
    return number, None


@dataclass(frozen=True)
class Designation:
    """A designation as one source prints it, read without guessing.

    ``edition_designation`` is the dated designation (``ISO 1402:2019``) or
    the family designation when the text states no issue.
    ``family_designation`` never carries a date, so a family stays the same
    series across its editions. ``raw`` is the text exactly as read.
    """

    raw: str
    issuer: str
    family_designation: str
    edition_designation: str
    number: str
    suffix: str | None = None
    date: str | None = None
    date_granularity: str | None = None
    state: str = UNKNOWN_STATE
    language: str | None = None
    document_kind: str | None = None
    document_revision: str | None = None
    revision: str | None = None
    conflict: bool = False
    notes: tuple[str, ...] = ()

    @property
    def dated(self) -> bool:
        return self.date is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "issuer": self.issuer,
            "family_designation": self.family_designation,
            "edition_designation": self.edition_designation,
            "number": self.number,
            "suffix": self.suffix,
            "date": self.date,
            "date_granularity": self.date_granularity,
            "state": self.state,
            "language": self.language,
            "document_kind": self.document_kind,
            "document_revision": self.document_revision,
            "revision": self.revision,
            "dated": self.dated,
            "conflict": self.conflict,
            "notes": list(self.notes),
        }


def parse_designation(text: str) -> Designation | None:
    """Read one printed designation, or ``None`` when it is not one.

    The input is a designation alone: a title with words around it is not
    parsed here, and ``None`` is the honest answer for text this parser
    cannot read (an unknown issuer, an issue marker it does not recognise).
    A revision is read from a date or a document-kind statement; a revision
    word on its own (``ISO 1402 Rev 3``) says nothing about which dated
    edition it is, so it is ignored rather than used as one.
    """
    raw = _normalise_space(text)
    if not raw:
        return None
    match = _DESIGNATION.match(raw)
    if not match:
        return None
    prefix = re.sub(r"\s+-\s+", " ", match.group("prefix").replace("_", " "))
    issuer = _issuer(prefix)
    if issuer is None:
        return None
    number, suffix = _split_suffix(
        match.group("number").replace("_", "").replace("-", "-")
    )
    if suffix is not None and not re.fullmatch(r"[A-Za-z]+", suffix):
        return None
    if not re.fullmatch(r"[A-Za-z0-9]+(?:-[0-9]+)*", match.group("number")):
        return None
    notes: list[str] = []
    conflict = False
    date, granularity, state, _, _ = _read_issue(match.group("head"))
    kind_raw = match.group("kind")
    kind: str | None = None
    kind_number: str | None = None
    kind_date: str | None = None
    if kind_raw:
        upper = _normalise_space(kind_raw).upper().replace(" ", "_")
        if upper not in DOCUMENT_KINDS:
            return None
        kind = DOCUMENT_KINDS[upper]
        kind_number = match.group("kind_number") or "1"
        if match.group("kind_head"):
            kind_date, _, kind_state, _, _ = _read_issue(match.group("kind_head"))
            if kind_date is None:
                conflict = True
                notes.append("unread_document_kind_marker")
            if kind_state == DRAFT:
                state = DRAFT
    if match.group("head") and date is None and state != DRAFT:
        conflict = True
        notes.append("unread_issue_marker")
    if kind is not None:
        label = f"{kind} {kind_number}"
        family = f"{issuer} {number}{suffix or ''}/{label}"
        # An amendment has its own issue date, and a release states it as
        # ``/AMD 1:2002``; the amendment's date is the edition it names.
        edition = (
            f"{issuer} {number}{suffix or ''}"
            + f"/{label}"
            + (f":{kind_date}" if kind_date else "")
        )
        if date is None and kind_date:
            date = kind_date
        if date is None and match.group("head"):
            date, granularity = _read_date(match.group("head").lstrip(": "))
        revision = label
    else:
        family = f"{issuer} {number}{suffix or ''}"
        edition = family + (f":{date}" if date else "")
        revision = None
    return Designation(
        raw=raw,
        issuer=issuer,
        family_designation=family,
        edition_designation=edition,
        number=number,
        suffix=suffix,
        date=date,
        date_granularity=granularity,
        state=state,
        document_kind=kind,
        document_revision=kind_number,
        revision=revision,
        conflict=conflict,
        notes=tuple(notes),
    )


# --------------------------------------------------------------------------
# Reading a document and a file name


@dataclass(frozen=True)
class DocumentStatement:
    """What a document's own first page says about its identity."""

    designation: str | None = None
    revision: str | None = None
    date: str | None = None
    state: str = UNKNOWN_STATE
    language: str | None = None
    locator: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "designation": self.designation,
            "revision": self.revision,
            "date": self.date,
            "state": self.state,
            "language": self.language,
            "locator": dict(self.locator),
            "title": self.title,
            "notes": list(self.notes),
        }


#: Segments of a document's first page that belong to its title block.
_TITLE_BLOCK_SEGMENTS = 8


def read_document(segments: Iterable[Any]) -> DocumentStatement:
    """Read the identity printed on a document's first page.

    The first segments of page one are read as the title block; segments from
    other pages, or beyond the first few, are not the document's own
    statement about itself. Every field comes from text actually present, and
    the locator of the segment it came from is kept so a reviewer can open it.
    """
    ordered = sorted(
        segments, key=lambda segment: int(getattr(segment, "ordinal", 0) or 0)
    )
    title_parts: list[str] = []
    scanned: list[tuple[str, dict[str, Any]]] = []
    for segment in ordered:
        segment_locator_in = dict(getattr(segment, "locator", None) or {})
        page = segment_locator_in.get("page")
        if page not in (None, 1):
            continue
        if len(scanned) >= _TITLE_BLOCK_SEGMENTS:
            break
        text = str(getattr(segment, "text", "") or "")
        if not text.strip():
            continue
        if not title_parts:
            title_parts.append(_normalise_space(text))
        elif len(title_parts) < 3 and not _title_designation(text):
            title_parts.append(_normalise_space(text))
        scanned.append((text, segment_locator_in))
    joined = " ".join(text for text, _ in scanned)
    designation: str | None = None
    date: str | None = None
    state = UNKNOWN_STATE
    locator: dict[str, Any] = {}
    notes: list[str] = []
    for text, segment_locator in scanned:
        candidate = _designation_in(text)
        if candidate is not None:
            designation = candidate.edition_designation
            date = candidate.date
            state = candidate.state
            locator = segment_locator
            break
    if designation is None:
        for text, segment_locator in scanned:
            words = {word.strip(",.;:").upper() for word in text.split()}
            if words & DRAFT_MARKERS:
                state = DRAFT
                locator = segment_locator
                notes.append("draft_marker_in_title")
                break
    revision_match = _REVISION_STAMP.search(joined)
    revision = revision_match.group("revision") if revision_match else None
    language: str | None = None
    language_match = _NAME_LANGUAGE.search(joined)
    if language_match:
        language = _language_label(language_match.group("label"))
    elif re.search(r"\(\s*[EFG]\s*\)\s*$", joined, re.MULTILINE):
        language = "en"
    if date is None:
        for text, segment_locator in scanned:
            match = re.search(
                r"\b(?:issued?|dated|published)\s*:?\s*(?P<date>"
                + _YEAR
                + r"(?:-[0-9]{2})?)",
                text,
                re.IGNORECASE,
            )
            if match:
                date, _ = _read_date(match.group("date"))
                locator = segment_locator
                notes.append("date_from_issue_line")
                break
    title = " ".join(_normalise_space(part) for part in title_parts[:3]).strip()
    return DocumentStatement(
        designation=designation,
        revision=revision,
        date=date,
        state=state,
        language=language,
        locator=locator,
        title=title[:200] or None,
        notes=tuple(notes),
    )


def _title_designation(text: str) -> Designation | None:
    """A designation read from a title block, with its ampersands normalised.

    Titles print "Rubber & plastics hoses", and the ampersand's leftover
    letters must not reach the parser: only the designation's own first
    words are read, before the title begins.
    """
    match = re.match(
        r"^(?P<prefix>[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z0-9]+)*)\s+"
        r"(?P<number>(?:[0-9]+|[A-Z]+[0-9]+)(?:[A-Z][A-Za-z0-9]*)?(?:-[0-9]+)*)"
        r"(?::\s*(?P<issue>[A-Za-z0-9\-]+))?"
        r"(?P<rest>.*)$",
        _normalise_space(text),
    )
    if not match:
        return None
    head = (
        " ".join(part for part in (match.group("prefix"),) if part)
        + " "
        + match.group("number")
    )
    if match.group("issue"):
        head += ":" + match.group("issue")
    return parse_designation(head)


def _language_label(label: str) -> str | None:
    upper = label.upper()
    if upper in ("EN", "E"):
        return "en"
    if upper in ("ZH", "CN", "中"):
        return "zh"
    return None


def _designation_in(text: str) -> Designation | None:
    """The designation a title-block line prints, when it prints one.

    The line may hold the title too (``ISO 1402:2019 Rubber and plastics
    hoses``). The designation is read from the start of the line and is
    authoritative there: a designation quoted later in the same line is what
    the document refers to, not what it is.
    """
    normalised = _normalise_space(text)
    words = normalised.split()
    for end in range(2, min(len(words), 5) + 1):
        candidate = _title_designation(" ".join(words[:end]))
        if candidate is not None:
            return candidate
    return None


@dataclass(frozen=True)
class FileNameReading:
    """What a collection file name states, and nothing more."""

    name: str
    designation: Designation | None
    designation_text: str | None = None
    revision: str | None = None
    date: str | None = None
    state: str = UNKNOWN_STATE
    language: str | None = None
    title: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "designation": self.designation.as_dict() if self.designation else None,
            "designation_text": self.designation_text,
            "revision": self.revision,
            "date": self.date,
            "state": self.state,
            "language": self.language,
            "title": self.title,
        }


def _candidate_designation_words(words: Sequence[str]) -> tuple[int, int, str] | None:
    """The words of a file name that spell a designation.

    Returns ``(start, end, text)``. A designation starts at a word that is a
    known issuer (``ISO``, ``SAE``, or the ``CVS`` of ``CVS-58``) and runs to
    the end of that word or the next one: ``ISO 1402 - Rubber hoses`` reads
    ``ISO 1402``, ``SAE J20R3_2020`` reads ``SAE J20R3`` and
    ``CVS-58 Rev 3`` reads ``CVS-58``. A word that does not parse as a
    number (``Specification``) ends the designation, which is what keeps a
    title word from being read as one.
    """
    for start, word in enumerate(words):
        bare = word.strip("-_,;:")
        match = re.match(r"^(?P<prefix>[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z0-9]+)*)", bare)
        if not match or _issuer(match.group("prefix")) is None:
            continue
        for end in range(start + 1, min(start + 2, len(words)) + 1):
            text = " ".join(words[start:end])
            if _designation_of(text) is not None:
                return start, end, text
    return None


def _designation_of(text: str) -> Designation | None:
    """The designation a file-name phrase spells, hyphen included."""
    designation = parse_designation(text)
    if designation is not None:
        return designation
    match = re.fullmatch(
        r"(?P<prefix>[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z0-9]+)*)-(?P<rest>[0-9A-Za-z][A-Za-z0-9\-:.]*)",
        text,
    )
    if not match or _issuer(match.group("prefix")) is None:
        return None
    return parse_designation(match.group("prefix") + " " + match.group("rest"))


def _logical_words(word: str) -> list[str]:
    """A file name token as a readable piece: ``J20R3_2020`` is two words.

    Only a compiled designation keeps its pieces joined (``J20R3``,
    ``15534-2``); everywhere else an underscore separates words, the way a
    person reads a file name.
    """
    return [part for part in word.split("_") if part]


def _tokens(text: str) -> str:
    """A file name's words with underscores and hyphens read as spaces."""
    return re.sub(r"[_\-]+", " ", str(text))


def parse_file_name(name: str) -> FileNameReading:
    """Read a collection file name: its designation and stated fields.

    Recognised forms include ``CES 25025 Rev 001.pdf``, ``ISO 1402 -
    Rubber hoses, 2019.pdf``, ``SAE J20R3_2020.pdf``, ``CVS-58 Rev 3_2019.pdf``
    and ``ISO 1402 2019 (EN).pdf``. The words before the designation are the
    title, and a revision, date, draft marker or language label found there is
    reported as what the name states.
    """
    cleaned = _normalise_space(name)
    basename = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", cleaned)
    stem = basename.replace("_", " ")
    words = [word for word in stem.strip().split() if word]
    found = _candidate_designation_words(words)
    designation: Designation | None = None
    designation_text: str | None = None
    title_words = list(words)
    if found is not None:
        start, end, designation_text = found
        designation = _designation_of(designation_text)
        title_words = [*words[:start], *words[end:]]
    title = _normalise_space(" ".join(title_words)).strip(" -,;:") or None
    scanned = title_words
    revision_match = _NAME_REVISION.search(_tokens(basename))
    revision = revision_match.group("revision") if revision_match else None
    if revision is None:
        short = _NAME_SHORT_REVISION.search(stem)
        revision = short.group("revision") if short else None
    date: str | None = None
    for word in scanned + _tokens(basename).split():
        for match in _NAME_DATE.finditer(word.replace(",", " ")):
            year = int(match.group("year"))
            if not 1900 <= year <= 2100:
                continue
            date = (
                f"{match.group('year')}-{match.group('month')}"
                if match.group("month")
                else match.group("year")
            )
            break
        if date:
            break
    if date is None and designation is not None and designation.date:
        # A ``:2019`` inside the designation is the edition's date, which the
        # reading keeps as the designation's own; the date field mirrors it.
        date = designation.date
    state = UNKNOWN_STATE
    draft = _NAME_DRAFT.search(_tokens(basename))
    if draft:
        state = DRAFT
    elif designation is not None and designation.state == DRAFT:
        state = DRAFT
    language: str | None = None
    language_match = _NAME_LANGUAGE.search(basename)
    if language_match:
        language = _language_label(language_match.group("label"))
    return FileNameReading(
        name=cleaned,
        designation=designation,
        designation_text=designation_text,
        revision=revision,
        date=date,
        state=state,
        language=language,
        title=title,
    )


# --------------------------------------------------------------------------
# Reconciliation


def _stated(values: Sequence[tuple[str, Any]]) -> list[tuple[str, str]]:
    return [
        (source, str(value))
        for source, value in values
        if value not in (None, "", UNKNOWN_STATE)
    ]


def _field_set(name: str, values: Sequence[tuple[str, Any]]) -> dict[str, Any] | None:
    """One field's disagreement, or ``None`` when the sources agree."""
    stated = _stated(values)
    if len({value for _, value in stated}) <= 1:
        return None
    sources = {source for source, _ in stated}
    if sources == {"name", "document"}:
        reason = NAME_VS_DOCUMENT
    elif sources == {"name", "metadata"}:
        reason = NAME_VS_METADATA
    elif sources == {"document", "metadata"}:
        reason = DOCUMENT_VS_METADATA
    else:
        reason = METADATA_CONFLICT
    return {
        "field": name,
        "reason": reason,
        "values": {source: value for source, value in stated},
    }


def _first(values: Sequence[tuple[str, Any]], order: Sequence[str]) -> Any:
    by_source = dict(values)
    for source in order:
        value = by_source.get(source)
        if value not in (None, ""):
            return value
    return None


@dataclass(frozen=True)
class ReconciledEdition:
    """One representation's identity, reconciled and reviewable."""

    status: str
    family_designation: str | None
    edition_designation: str | None
    issuer: str | None = None
    number: str | None = None
    date: str | None = None
    date_granularity: str | None = None
    state: str = UNKNOWN_STATE
    language: str | None = None
    revision: str | None = None
    document_kind: str | None = None
    document_revision: str | None = None
    conflicts: tuple[dict[str, Any], ...] = ()
    undated_candidates: tuple[str, ...] = ()
    reading: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    locator: dict[str, Any] = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    @property
    def dated(self) -> bool:
        return self.date is not None

    @property
    def family_key(self) -> str | None:
        if self.family_designation is None:
            return None
        return str(make_key("ontology_spec_family", self.family_designation))

    @property
    def edition_key(self) -> str | None:
        """A dated edition's key; an undated family has no edition row."""
        if self.edition_designation is None or not self.dated:
            return None
        return str(
            make_key(
                "ontology_edition",
                self.family_designation,
                self.edition_designation,
                self.state,
                self.language or "undetermined",
            )
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "family_designation": self.family_designation,
            "edition_designation": self.edition_designation,
            "issuer": self.issuer,
            "number": self.number,
            "date": self.date,
            "date_granularity": self.date_granularity,
            "state": self.state,
            "language": self.language,
            "revision": self.revision,
            "document_kind": self.document_kind,
            "document_revision": self.document_revision,
            "dated": self.dated,
            "conflicts": [dict(item) for item in self.conflicts],
            "undated_candidates": list(self.undated_candidates),
            "title": self.title,
            "locator": dict(self.locator),
            "notes": list(self.notes),
        }


_METADATA_KEYS = ("revision", "date", "state", "language", "title")


def reconcile_edition(
    *,
    file_name: str | None = None,
    segments: Iterable[Any] | None = None,
    metadata: Mapping[str, Any] | None = None,
    edition_designation: str | None = None,
    other_files: Iterable[Mapping[str, Any]] = (),
) -> ReconciledEdition:
    """Reconcile one representation's name, its document and its metadata.

    ``segments`` is the extracted document (anything with ``ordinal``,
    ``text`` and ``locator``); ``metadata`` is what a caller knows explicitly
    (``revision``, ``date``, ``state``, ``language``, ``title``);
    ``edition_designation`` is a designation the caller already read, for a
    document that prints none. ``other_files`` are the corpus' other
    representations as ``{"file_name", "edition_designation"}``, used to name
    (never choose) the editions an undated designation might be.

    The result is ``unrecognised`` when no source states a designation this
    module can read, ``conflict`` when any field disagrees between the sources
    that state it, and ``matched`` otherwise. An undated result resolves to
    the family: its ``edition_designation`` is the family designation and
    ``undated_candidates`` lists the dated editions seen elsewhere.
    """
    stated = {key: metadata.get(key) for key in _METADATA_KEYS} if metadata else {}
    for key in ("date",):
        if stated.get(key) is not None:
            _check_date_value(stated[key])
    if stated.get("state") not in (None, "", *ISSUE_STATES):
        raise InvalidInputError(
            f"edition metadata state is unknown: {stated.get('state')!r}"
        )
    name_reading = parse_file_name(file_name) if file_name else None
    document = read_document(segments) if segments is not None else None
    explicit = parse_designation(edition_designation) if edition_designation else None
    if edition_designation and explicit is None:
        raise InvalidInputError("edition_designation is not a designation this reads")

    name_designation = name_reading.designation if name_reading else None
    document_designation = (
        parse_designation(document.designation)
        if document is not None and document.designation
        else None
    )
    primary = name_designation or document_designation or explicit
    if primary is None:
        return ReconciledEdition(
            status=UNRECOGNISED,
            family_designation=None,
            edition_designation=None,
            state=UNKNOWN_STATE,
            reading={
                "file_name": name_reading.as_dict() if name_reading else None,
                "document": document.as_dict() if document else None,
                "metadata": dict(stated),
                "edition_designation": edition_designation,
            },
            title=stated.get("title")
            or (name_reading.title if name_reading else None)
            or (document.title if document else None),
            locator=dict(document.locator) if document else {},
        )

    conflicts: list[dict[str, Any]] = []
    designation_values: list[tuple[str, Any]] = [
        ("name", name_designation.edition_designation if name_designation else None),
        (
            "document",
            document_designation.edition_designation if document_designation else None,
        ),
        ("metadata", explicit.edition_designation if explicit else None),
    ]
    # A differing issue is a disagreement about the date, not about which
    # document this is: "ISO 1402:2019" and "ISO 1402:2009" are the same
    # requirement series, one issue apart. The date is compared on its own.
    designation_dates = {
        _date_of_designation(value) for _, value in _stated(designation_values)
    }
    if len(designation_dates) > 1:
        conflicts.append(
            {
                "field": "date",
                "reason": NAME_VS_DOCUMENT,
                "values": dict(_stated(designation_values)),
            }
        )
    families = {
        _family_of_designation(value) for _, value in _stated(designation_values)
    }
    if len(families) > 1:
        conflicts.append(
            {
                "field": "designation",
                "reason": NAME_VS_DOCUMENT,
                "values": dict(_stated(designation_values)),
            }
        )
    for source, designation in (
        ("document", document_designation),
        ("metadata", explicit),
    ):
        if designation is None:
            continue
        named_by_name = name_designation.state if name_designation else UNKNOWN_STATE
        if (
            designation.state in (RELEASE, DRAFT)
            and named_by_name in (RELEASE, DRAFT)
            and designation.state != named_by_name
        ):
            conflicts.append(
                {
                    "field": "state",
                    "reason": NAME_VS_DOCUMENT,
                    "values": {
                        "name": "release" if named_by_name == RELEASE else "draft",
                        source: designation.state,
                    },
                }
            )

    revision_values: list[tuple[str, Any]] = [
        ("name", name_reading.revision if name_reading else None),
        ("document", document.revision if document else None),
        ("metadata", stated.get("revision")),
    ]
    date_values: list[tuple[str, Any]] = [
        ("name", name_reading.date if name_reading else None),
        ("document", document.date if document else None),
        ("metadata", stated.get("date")),
    ]
    state_values: list[tuple[str, Any]] = [
        ("name", name_reading.state if name_reading else None),
        ("document", document.state if document else None),
        ("metadata", stated.get("state")),
    ]
    language_values: list[tuple[str, Any]] = [
        ("name", name_reading.language if name_reading else None),
        ("document", document.language if document else None),
        ("metadata", stated.get("language")),
    ]
    if document is None or document_designation is None:
        # A revision stamp or a title on a document that does not name itself
        # is not a statement about the edition it was read from.
        revision_values = [
            (source, None if source == "document" else value)
            for source, value in revision_values
        ]
        date_values = [
            (source, None if source == "document" else value)
            for source, value in date_values
        ]
    for name, values in (
        ("revision", revision_values),
        ("date", date_values),
        ("state", state_values),
        ("language", language_values),
    ):
        finding = _field_set(name, values)
        if finding is not None and not any(
            item["field"] == finding["field"] for item in conflicts
        ):
            conflicts.append(finding)

    order = ("name", "document", "metadata")
    date = _first(date_values, order)
    granularity = _granularity_of(date, name_reading, document_designation, stated)
    state = _first(state_values, order) or UNKNOWN_STATE
    language = _as_language(_first(language_values, order)) or (
        primary.language if primary else None
    )
    revision = _first(revision_values, order)
    if revision is None and primary is not None:
        revision = primary.revision

    if date is None:
        edition_designation_value = primary.family_designation
    elif not any(
        value.endswith(f":{date}") for _, value in _stated(designation_values)
    ):
        edition_designation_value = f"{primary.family_designation}:{date}"
    else:
        edition_designation_value = next(
            value
            for _, value in _stated(designation_values)
            if value.endswith(f":{date}")
        )

    candidates: tuple[str, ...] = ()
    if date is None:
        candidates = _undated_candidates(
            other_files, primary.family_designation, name_reading
        )
    title = (
        stated.get("title")
        or (name_reading.title if name_reading else None)
        or (document.title if document else None)
    )
    notes: list[str] = []
    for stated_designation in (name_designation, document_designation, explicit):
        if stated_designation is not None:
            notes.extend(stated_designation.notes)
    if document is not None:
        notes.extend(document.notes)
    return ReconciledEdition(
        status=CONFLICT if conflicts else MATCHED,
        family_designation=primary.family_designation,
        edition_designation=edition_designation_value,
        issuer=primary.issuer,
        number=primary.number,
        date=date,
        date_granularity=granularity,
        state=state,
        language=language,
        revision=revision,
        document_kind=primary.document_kind,
        document_revision=primary.document_revision,
        conflicts=tuple(conflicts),
        undated_candidates=candidates,
        reading={
            "file_name": name_reading.as_dict() if name_reading else None,
            "document": document.as_dict() if document else None,
            "metadata": dict(stated),
            "edition_designation": edition_designation,
        },
        title=title,
        locator=dict(document.locator) if document else {},
        notes=tuple(dict.fromkeys(notes)),
    )


def _date_of_designation(value: str) -> str | None:
    parsed = parse_designation(value)
    return parsed.date if parsed is not None else None


def _family_of_designation(value: str) -> str:
    parsed = parse_designation(value)
    if parsed is not None:
        return parsed.family_designation
    return re.sub(r":.*$", "", value)


def _as_language(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    if len(text) <= 3 and re.fullmatch(r"[A-Za-z]{2,3}", text):
        return text.lower()
    return text


def _check_date_value(value: Any) -> None:
    if not isinstance(value, str):
        raise InvalidInputError("edition metadata date must be a string")
    if _read_date(value)[0] is None:
        raise InvalidInputError("edition metadata date must be YYYY or YYYY-MM")


def _granularity_of(
    date: Any,
    name: FileNameReading | None,
    designation: Designation | None,
    stated: Mapping[str, Any],
) -> str | None:
    if not date:
        return None
    text = str(date)
    if re.fullmatch(_YEAR + r"-[0-9]{2}", text):
        return "month"
    if stated.get("date") == text and re.fullmatch(_YEAR + r"-[0-9]{2}", text):
        return "month"
    if (
        name is not None
        and name.date == text
        and re.fullmatch(_YEAR + r"-[0-9]{2}", text)
    ):
        return "month"
    if designation is not None and designation.date == text:
        return designation.date_granularity or "year"
    return "year"


def _undated_candidates(
    other_files: Iterable[Mapping[str, Any]],
    family_designation: str,
    name_reading: FileNameReading | None,
) -> tuple[str, ...]:
    """The dated editions of this family seen in the corpus, undated itself."""
    found: set[str] = set()
    if name_reading is not None and name_reading.designation is not None:
        seen = name_reading.designation.edition_designation
        if seen != family_designation:
            found.add(seen)
    for other in other_files:
        value = other.get("edition_designation") or other.get("designation")
        if not value:
            reading = parse_file_name(str(other.get("file_name") or ""))
            value = (
                reading.designation.edition_designation if reading.designation else None
            )
            # A file name that states a date beside a designation names that
            # dated edition, even when the designation itself is undated.
            if value and reading.date and parse_designation(value) is not None:
                value = f"{value}:{reading.date}"
        if not value:
            continue
        parsed = parse_designation(str(value))
        if parsed is not None and parsed.date:
            value = parsed.edition_designation
        if str(value) == family_designation:
            continue
        if str(value).startswith((f"{family_designation}:", f"{family_designation}/")):
            found.add(str(value))
    return tuple(sorted(found))


# --------------------------------------------------------------------------
# Staged records


def family_item(
    *,
    corpus: str,
    edition: ReconciledEdition,
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The family record a reconciled designation stages."""
    if edition.family_designation is None:
        raise InvalidInputError("a family record needs a read designation")
    key = make_key("ontology_spec_family", edition.family_designation)
    return {
        "corpus": corpus,
        "family_key": key,
        "label": (labels or {}).get(edition.family_designation)
        or edition.family_designation,
        "metadata": {
            "issuer": edition.issuer,
            "designation": edition.family_designation,
            "document_kind": edition.document_kind,
        },
    }


def edition_item(
    *,
    corpus: str,
    edition: ReconciledEdition,
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """The edition record a reconciled designation stages.

    A dated designation stages its edition with its date, state and language.
    An undated one stages no edition: its dated candidates are not editions
    this corpus holds, and inventing one would bind the reference to a copy
    nobody read. ``None`` says so.
    """
    if edition.family_designation is None:
        raise InvalidInputError("an edition record needs a read designation")
    if not edition.dated or edition.edition_designation is None:
        return None
    key = edition.edition_key
    if key is None:  # pragma: no cover - dated results always carry a key
        return None
    return {
        "corpus": corpus,
        "edition_key": key,
        "label": (labels or {}).get(edition.edition_designation)
        or edition.edition_designation,
        "publication_date": edition.date,
        "metadata": {
            "family": edition.family_designation,
            "designation": edition.edition_designation,
            "issuer": edition.issuer,
            "revision": edition.revision,
            "date": edition.date,
            "date_granularity": edition.date_granularity,
            "state": edition.state,
            "language": edition.language,
            "document_kind": edition.document_kind,
            "document_revision": edition.document_revision,
            "conflicts": [dict(item) for item in edition.conflicts],
            "status": edition.status,
        },
    }


def shared_iri(table: str, key: str) -> str:
    """The persistent IRI of a catalogue record, under ``urn:racn:``."""
    identifier = str(key).partition(":")[2] or str(key)
    return f"urn:racn:{table}/{identifier}"


def family_iri(key: str) -> str:
    return shared_iri("ontology_spec_family", key)


def edition_iri(key: str) -> str:
    return shared_iri("ontology_edition", key)


def designation_iri(designation: str) -> str:
    """A urn:racn IRI for a designation that has no catalogue record."""
    slug = re.sub(r"[^a-z0-9]+", "-", designation.lower()).strip("-")
    return f"urn:racn:designation:{slug}"


def family_iri_for(designation: str) -> str:
    return family_iri(str(make_key("ontology_spec_family", designation)))


def edition_iri_for(designation: str) -> str:
    return edition_iri(
        str(make_key("ontology_edition", _family_of(designation), designation))
    )


def _family_of(designation: str) -> str:
    family = re.sub(r":.*$", "", designation)
    return family


def check_representation_item(
    *,
    corpus: str,
    asset_key: str,
    file_sha256: str,
    edition_key: str | None,
    file_name: str | None,
    status: str,
    conflicts: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The review record one reconciliation leaves for an operator.

    A conflict or an unrecognised file is an open ``edition_check`` gap that
    names the representation, its digest, the edition it was read as and every
    disagreeing field; the edition record itself is not rewritten, so the
    disagreement stays visible until a reviewer settles it. A matched
    representation records a resolved check.
    """
    validate_record_id(asset_key, label="representation asset_key")
    if not isinstance(file_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", file_sha256
    ):
        raise InvalidInputError(
            "representation sha256 must be a lowercase SHA-256 hex digest"
        )
    if status not in (MATCHED, CONFLICT, UNRECOGNISED):
        raise InvalidInputError(f"unknown representation status: {status!r}")
    key = make_key("ontology_gap", corpus, "edition_check", asset_key, file_sha256)
    findings = [dict(item) for item in conflicts]
    return {
        "corpus": corpus,
        "gap_key": key,
        "kind": "edition_check",
        "statement": (
            f"Edition of {file_name or asset_key} needs review: "
            + "; ".join(
                f"{item['field']} ("
                + ", ".join(
                    f"{source} {value}" for source, value in item["values"].items()
                )
                + ")"
                for item in findings
            )
            if findings
            else f"Edition of {file_name or asset_key}: {status}"
        ),
        "status": "resolved" if status == MATCHED else "open",
        "metadata": {
            "asset": asset_key,
            "file_sha256": file_sha256,
            "file_name": file_name,
            "edition": edition_key,
            "status": status,
            "conflicts": findings,
        },
    }


__all__ = (
    "CONFLICT",
    "DRAFT",
    "DOCUMENT_KINDS",
    "DRAFT_MARKERS",
    "Designation",
    "DocumentStatement",
    "FileNameReading",
    "ISSUE_STATES",
    "ISSUERS",
    "MATCHED",
    "RELEASE",
    "ReconciledEdition",
    "UNKNOWN_STATE",
    "UNRECOGNISED",
    "check_representation_item",
    "designation_iri",
    "edition_iri",
    "edition_iri_for",
    "edition_item",
    "family_iri",
    "family_iri_for",
    "family_item",
    "parse_designation",
    "parse_file_name",
    "read_document",
    "reconcile_edition",
)
