"""References between engineering statements (issue #20).

A reference is one statement's mention of another document or catalogue
record. Four things a reviewer needs are kept apart:

* **normative** — the statement depends on the target (``per ISO 1402``,
  ``according to SAE J20``): the target governs what the statement requires.
* **informative** — the target is mentioned for context (``see ISO 1402 for
  background``): it explains, and never governs.
* **supersession** — one document replaces another (``supersedes ISO 1402``,
  ``ISO 1402:2013 was replaced by 1402:2019``).
* **unresolved** — the statement points at something this corpus does not
  hold, and says so, instead of pointing at the nearest copy.

:func:`classify_reference` reads a mention from its wording and the context it
sits in (a table with a ``Normative references`` header, a ``2 Normative
references`` clause); :func:`record_reference` turns one mention into its
staged record; :func:`resolve` resolves a reference against the editions a
corpus holds and records the unresolved ones as gaps; and
:func:`usage_summary` lists which statements cite a designation so a reader
knows what an undated mention was used for.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology import catalog
from open_notebook.ontology.models import make_key, sha256_text, validate_record_id

#: The state of a designation that says neither release nor draft. Kept local
#: so this module and :mod:`open_notebook.ontology.catalog` stay independent.
UNKNOWN_STATE = "unknown"

#: Reference relations, as the schema's ``ontology_reference.relation``.
NORMATIVE = "normative"
INFORMATIVE = "informative"
SUPERSEDES = "supersedes"
#: The relation of a mention whose wording says nothing about dependence.
UNCLASSIFIED = "unclassified"

RELATIONS: tuple[str, ...] = (NORMATIVE, INFORMATIVE, SUPERSEDES, UNCLASSIFIED)

#: Reference resolutions, as the schema's ``ontology_reference.resolution``.
RESOLVED = "resolved"
UNRESOLVED = "unresolved"
#: An undated mention that this corpus holds editions of but that names none:
#: the reference points at the family and at no edition.
FAMILY_ONLY = "family_only"

RESOLUTIONS: tuple[str, ...] = (RESOLVED, UNRESOLVED, FAMILY_ONLY)

#: Why a reference is unresolved. Each is a gap an operator can act on.
REASON_NOT_HELD = "edition_not_held"
REASON_NO_EDITION = "no_dated_edition"
REASON_UNREADABLE = "designation_unreadable"
REASON_CONFLICTING = "conflicting_designation"

#: Wording that makes a mention normative. Checked in this order: a mention
#: that also says "see … for guidance" is informative.
_NORMATIVE_PHRASES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:in accordance with|according to|compl(?:y|ies|iant)? with)\b", re.I
    ),
    re.compile(r"\b(?:in conformance with|conforming to)\b", re.I),
    re.compile(
        r"\b(?:per|as per|as prescribed (?:in|by)|as required (?:in|by))\b", re.I
    ),
    re.compile(
        r"\b(?:shall (?:meet|satisfy|follow|conform to|be tested (?:to|per|in accordance with)))\b",
        re.I,
    ),
    re.compile(r"\b(?:the requirements of|shall be performed (?:to|per))\b", re.I),
    re.compile(r"\b(?:required by|governed by|mandated by)\b", re.I),
)

_INFORMATIVE_PHRASES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:see|refer to|ref\.|cf\.|compare(?:d)? with)\b", re.I),
    re.compile(
        r"\b(?:for (?:guidance|reference|background|information)(?: only)?)\b", re.I
    ),
    re.compile(
        r"\b(?:informative(?:ly)?|example|e\.g\.|eg\.|such as|for example)\b", re.I
    ),
    re.compile(r"\b(?:was|have been|has been)\s+replaced\s+by\b", re.I),
)

_SUPERSESSION_PHRASES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:supersedes|replaces|replaced)\b", re.I),
    re.compile(r"\bin lieu of\b", re.I),
)

#: Heading words that make every mention beneath them a normative reference.
_NORMATIVE_SCOPE = re.compile(
    r"\b(?:normative references?|referenced (?:standards|documents)|"
    r"applicable documents|required (?:standards|specifications))\b",
    re.I,
)
_INFORMATIVE_SCOPE = re.compile(
    r"\b(?:informative references?|bibliography|related (?:standards|documents)|"
    r"references? (?:for|of) information)\b",
    re.I,
)
#: A standards list in a table column, e.g. ``Normative references``.
_TABLE_SCOPE = re.compile(r"^(?:normative|informative)\b", re.I)


def classify_reference(
    text: str,
    *,
    context: Mapping[str, Any] | None = None,
    scope: str | None = None,
) -> str:
    """The relation one mention states: normative, informative or supersession.

    ``text`` is the sentence the mention sits in (or the mention alone).
    ``context`` may name ``heading``/``clause_title``/``table`` for a segment
    that decides the relation for every mention beneath it; ``scope`` is
    ``"normative"`` or ``"informative"`` when the caller already knows it from
    a section the mention belongs to.

    A supersession phrase wins, then a normative phrase, then an informative
    phrase; the section's own scope decides when the wording does not. When
    nothing decides, the relation is ``unclassified`` and the caller must not
    treat the mention as governing.
    """
    sentence = " ".join(str(text or "").split())
    if sentence and any(item.search(sentence) for item in _SUPERSESSION_PHRASES):
        return SUPERSEDES
    if sentence and any(item.search(sentence) for item in _NORMATIVE_PHRASES):
        if not any(item.search(sentence) for item in _INFORMATIVE_PHRASES):
            return NORMATIVE
    if sentence and _INFORMATIVE_SCOPE.search(sentence):
        return INFORMATIVE
    section = scope or _context_scope(context)
    if section == NORMATIVE:
        return NORMATIVE
    if section == INFORMATIVE:
        return INFORMATIVE
    if sentence and any(item.search(sentence) for item in _INFORMATIVE_PHRASES):
        return INFORMATIVE
    return UNCLASSIFIED


def _context_scope(context: Mapping[str, Any] | None) -> str | None:
    if not context:
        return None
    for key in ("heading", "clause_title", "title"):
        value = context.get(key)
        if value and _NORMATIVE_SCOPE.search(str(value)):
            return NORMATIVE
        if value and _INFORMATIVE_SCOPE.search(str(value)):
            return INFORMATIVE
    table = context.get("table") or context.get("row_label")
    if table and _NORMATIVE_SCOPE.search(str(table)):
        return NORMATIVE
    if table and _INFORMATIVE_SCOPE.search(str(table)):
        return INFORMATIVE
    return None


@dataclass(frozen=True)
class ReferenceMention:
    """One mention of another document inside a statement."""

    raw: str
    relation: str
    designation: str | None = None
    family_designation: str | None = None
    date: str | None = None
    state: str = UNKNOWN_STATE
    document_kind: str | None = None
    locator: dict[str, Any] = field(default_factory=dict)
    scope: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "relation": self.relation,
            "designation": self.designation,
            "family_designation": self.family_designation,
            "date": self.date,
            "state": self.state,
            "document_kind": self.document_kind,
            "locator": dict(self.locator),
            "scope": self.scope,
        }


def extract_mentions(
    text: str,
    *,
    context: Mapping[str, Any] | None = None,
    scope: str | None = None,
    default_relation: str | None = None,
) -> list[ReferenceMention]:
    """Read the catalogued designations one statement mentions.

    Only designations whose issuer is known are read; a capitalised product
    name is not a standard. The relation of each mention comes from the
    sentence it appears in, falling back to the section's scope and then to
    ``default_relation``.
    """
    source = str(text or "")
    mentions: list[ReferenceMention] = []
    for match in catalog.INLINE_DESIGNATION.finditer(source):
        # The pattern may stop at a name the full parser would add a small
        # suffix to (``J20R3``); the parser is the authority on the match,
        # so a mention is only taken when it reads as a designation whole.
        designation = catalog.parse_designation(" ".join(match.group(0).split()))
        if designation is None:
            continue
        sentence = _sentence_of(source, match.start(), match.end())
        relation = classify_reference(sentence, context=context, scope=scope)
        if relation == UNCLASSIFIED and default_relation in RELATIONS:
            relation = str(default_relation)
        mentions.append(
            ReferenceMention(
                raw=match.group(0),
                relation=relation,
                designation=designation.edition_designation,
                family_designation=designation.family_designation,
                date=designation.date,
                state=designation.state,
                document_kind=designation.document_kind,
                scope=scope,
            )
        )
    return _without_duplicates(mentions)


def _sentence_of(text: str, start: int, end: int) -> str:
    left = max(
        text.rfind(". ", 0, start),
        text.rfind("; ", 0, start),
        text.rfind("\n", 0, start),
    )
    right_candidates = [
        index
        for index in (text.find(". ", end), text.find("; ", end), text.find("\n", end))
        if index != -1
    ]
    right = min(right_candidates) if right_candidates else len(text)
    return text[left + 1 : right + 1].strip()


def _without_duplicates(
    mentions: Sequence[ReferenceMention],
) -> list[ReferenceMention]:
    seen: set[tuple[str, str]] = set()
    unique: list[ReferenceMention] = []
    for mention in mentions:
        key = (mention.relation, mention.designation or mention.raw)
        if key in seen:
            continue
        seen.add(key)
        unique.append(mention)
    return unique


@dataclass(frozen=True)
class Resolution:
    """What a corpus holds for one designation."""

    status: str
    target_table: str | None
    target_key: str | None
    reason: str | None = None
    family_key: str | None = None
    edition_key: str | None = None
    representations: tuple[str, ...] = ()
    message: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "target_table": self.target_table,
            "target_key": self.target_key,
            "target_iri": record_iri(self.target_table, self.target_key)
            if self.target_table and self.target_key
            else None,
            "reason": self.reason,
            "family_key": self.family_key,
            "edition_key": self.edition_key,
            "representations": list(self.representations),
            "message": self.message,
        }


def record_iri(table: str | None, key: str | None) -> str | None:
    """The persistent IRI of one catalogue record, under ``urn:racn:``."""
    if not table or not key:
        return None
    identifier = str(key).partition(":")[2] or str(key)
    return f"urn:racn:{table}/{identifier}"


def resolve(
    designation: str,
    *,
    held: Iterable[Mapping[str, Any]] = (),
    file_sha256: str | None = None,
) -> Resolution:
    """Resolve one designation against the editions a corpus holds.

    ``held`` are the corpus' edition claims: ``{"edition_designation",
    "date", "state", "file_sha256"}`` for the files it holds. A dated
    designation resolves only to its own edition; a date the corpus does not
    hold is an explicit unresolved gap and never the family, the latest copy
    or the copy whose file name looks closest. An undated designation resolves
    to its family and records the held editions as candidates, without
    binding one. ``file_sha256`` is the digest of the bytes a statement was
    read from, so a claim about its own file is not treated as a citation.
    """
    parsed = catalog.parse_designation(designation)
    if parsed is None:
        return Resolution(
            status=UNRESOLVED,
            target_table=None,
            target_key=None,
            reason=REASON_UNREADABLE,
            message=f"{designation!r} is not a designation this ontology reads",
        )
    family_key = str(make_key("ontology_spec_family", parsed.family_designation))
    editions = [_held(item) for item in held if item.get("edition_designation")]
    if not parsed.dated:
        candidates = sorted(
            {
                str(item["edition_designation"])
                for item in editions
                if str(item["edition_designation"]).startswith(
                    f"{parsed.family_designation}:"
                )
            }
        )
        return Resolution(
            status=FAMILY_ONLY if candidates else UNRESOLVED,
            target_table="ontology_spec_family",
            target_key=family_key,
            reason=None if candidates else REASON_NO_EDITION,
            family_key=family_key,
            message=(
                f"{parsed.family_designation} is undated; held editions: "
                + ", ".join(candidates)
                if candidates
                else f"{parsed.family_designation} names no edition and no edition of "
                "it is held"
            ),
        )
    matching = [
        item
        for item in editions
        if item["edition_designation"] == parsed.edition_designation
        and item["state"] == parsed.state
    ]
    if not matching:
        return Resolution(
            status=UNRESOLVED,
            target_table=None,
            target_key=None,
            reason=REASON_NOT_HELD,
            family_key=family_key,
            message=(
                f"{parsed.edition_designation} is not held in this corpus; "
                "a held newer edition does not stand in for it"
            ),
        )
    target = matching[0]
    representations = sorted(
        {str(item["file_sha256"]) for item in matching if item.get("file_sha256")}
    )
    if file_sha256:
        representations = [item for item in representations if item != file_sha256]
    return Resolution(
        status=RESOLVED,
        target_table="ontology_edition",
        target_key=str(
            target.get("edition_key")
            or make_key("ontology_edition", parsed.edition_designation)
        ),
        family_key=family_key,
        edition_key=str(target.get("edition_key") or ""),
        representations=tuple(representations),
    )


def _held(item: Mapping[str, Any]) -> dict[str, Any]:
    parsed = catalog.parse_designation(str(item.get("edition_designation") or ""))
    state = item.get("state")
    if state not in catalog.ISSUE_STATES:
        state = parsed.state if parsed is not None else catalog.UNKNOWN_STATE
    return {
        "edition_designation": (
            parsed.edition_designation
            if parsed is not None
            else str(item.get("edition_designation"))
        ),
        "state": state,
        "edition_key": item.get("edition_key"),
        "file_sha256": item.get("file_sha256"),
    }


# --------------------------------------------------------------------------
# Staged records


def reference_key(
    *, corpus: str, from_assertion: str, target: str, relation: str, locator: Any
) -> str:
    """A reference's identity: its source, its target and where it is stated."""
    return str(
        make_key(
            "ontology_reference", corpus, from_assertion, target, relation, locator
        )
    )


def reference_item(
    *,
    corpus: str,
    from_assertion: str,
    relation: str,
    resolution: Resolution,
    locator: Mapping[str, Any] | None = None,
    target_iri: str | None = None,
) -> dict[str, Any]:
    """The ``ontology_reference`` record one mention stages.

    ``to_assertion`` is set only for a mention that points at another
    assertion; a catalogue designation points at a record through
    ``target_iri``, which is recorded for a resolved or family-only reference
    and left out for an unresolved one.
    """
    validate_record_id(from_assertion, label="reference from_assertion")
    if relation not in RELATIONS:
        raise InvalidInputError(f"unknown reference relation: {relation!r}")
    if resolution.status not in RESOLUTIONS:
        raise InvalidInputError(f"unknown reference resolution: {resolution.status!r}")
    locator = dict(locator or {})
    iri = target_iri or record_iri(resolution.target_table, resolution.target_key)
    if resolution.status == UNRESOLVED:
        iri = None
    elif resolution.target_table == "ontology_spec_family":
        # An undated mention points at the family; the editions it might be
        # are metadata, never the target.
        iri = record_iri("ontology_spec_family", resolution.family_key)
    key = reference_key(
        corpus=corpus,
        from_assertion=from_assertion,
        target=iri or resolution.reason or "unresolved",
        relation=relation,
        locator=locator,
    )
    record: dict[str, Any] = {
        "corpus": corpus,
        "reference_key": key,
        "from_assertion": from_assertion,
        "relation": relation,
        "resolution": resolution.status,
        "locator": locator,
    }
    if iri:
        record["target_iri"] = iri
    return record


def gap_item(
    *,
    corpus: str,
    from_assertion: str,
    relation: str,
    designation: str,
    resolution: Resolution,
    locator: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``ontology_gap`` record an unresolved reference stages."""
    if resolution.status != UNRESOLVED:
        raise InvalidInputError("only an unresolved reference stages a gap")
    validate_record_id(from_assertion, label="gap assertion")
    locator = dict(locator or {})
    key = make_key(
        "ontology_gap",
        corpus,
        "reference",
        from_assertion,
        designation,
        relation,
        locator,
    )
    return {
        "corpus": corpus,
        "gap_key": key,
        "kind": "reference",
        "statement": (
            f"{designation} is referenced {relation} and is not usable: "
            f"{resolution.reason or 'unresolved'}"
        ),
        "assertion": from_assertion,
        "status": "open",
        "metadata": {
            "designation": designation,
            "relation": relation,
            "reason": resolution.reason or "unresolved",
            "message": resolution.message,
            "family": resolution.family_key,
            "locator": locator,
        },
    }


def usage_summary(
    references: Iterable[Mapping[str, Any]],
    *,
    designations: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """How each designation is cited, so an undated mention is reviewable.

    ``designations`` maps a reference key to the designation text it mentions.
    The summary groups the statements by designation and relation and states
    whether the corpus holds an edition of it, which is what a reviewer needs
    to decide what an undated reference was used for.
    """
    names = dict(designations or {})
    grouped: dict[str, dict[str, Any]] = {}
    for reference in references:
        key = str(reference.get("reference_key") or reference.get("key") or "")
        designation = names.get(key) or str(reference.get("target_iri") or "")
        entry = grouped.setdefault(
            designation,
            {
                "designation": designation,
                "relations": {},
                "assertions": [],
                "resolutions": set(),
            },
        )
        relation = str(reference.get("relation") or UNCLASSIFIED)
        entry["relations"][relation] = entry["relations"].get(relation, 0) + 1
        assertion = str(reference.get("from_assertion") or "")
        if assertion and assertion not in entry["assertions"]:
            entry["assertions"].append(assertion)
        entry["resolutions"].add(str(reference.get("resolution") or ""))
    summary: list[dict[str, Any]] = []
    for designation in sorted(grouped):
        entry = grouped[designation]
        summary.append(
            {
                "designation": designation,
                "relations": dict(sorted(entry["relations"].items())),
                "resolutions": sorted(item for item in entry["resolutions"] if item),
                "assertions": sorted(entry["assertions"]),
            }
        )
    return summary


def mention_digest(mention: ReferenceMention) -> str:
    """A stable digest of a mention, so a replay matches the same one."""
    return sha256_text(
        "\n".join(
            [
                mention.relation,
                mention.designation or "",
                str(mention.locator),
            ]
        )
    )


__all__ = (
    "FAMILY_ONLY",
    "INFORMATIVE",
    "NORMATIVE",
    "REASON_CONFLICTING",
    "REASON_NOT_HELD",
    "REASON_NO_EDITION",
    "REASON_UNREADABLE",
    "RELATIONS",
    "RESOLUTIONS",
    "RESOLVED",
    "SUPERSEDES",
    "UNCLASSIFIED",
    "UNRESOLVED",
    "ReferenceMention",
    "Resolution",
    "classify_reference",
    "extract_mentions",
    "gap_item",
    "mention_digest",
    "record_iri",
    "reference_item",
    "reference_key",
    "resolve",
    "usage_summary",
)
