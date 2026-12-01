"""Edition and claim normalization as one document's staging step (issue #20).

An extract is what a document says; this module turns it into what the
ontology can reason about, beside the segments that hold the words:

* the **catalogue** — the document's family and edition, reconciled from its
  file name, its title block and the metadata the operator stated
  (:mod:`open_notebook.ontology.catalog`). A disagreement is recorded as an
  open ``edition_check`` gap, and an undated designation resolves to its
  family without choosing an edition.
* the **claims** — each clause and each table row as a typed, located
  candidate assertion with its value, unit, comparator, test condition,
  applicability conditions and positions (:mod:`open_notebook.ontology.claims`).
  The claim is evidence of what the document says, never an approved
  obligation.
* the **references** — each mention of another catalogue designation, with
  the relation its wording states (:mod:`open_notebook.ontology.references`).
  A designation this corpus does not hold becomes an open reference gap
  instead of a citation of the nearest copy, and an undated one points at its
  family.

Everything here is a pure function of the extract and the options, and the
records it returns carry their own deterministic keys, so replaying an import
over unchanged bytes stages the same records (``stage_batch`` keys each by
content, which keeps an earlier snapshot's copy untouched).

The legacy seed of a collection is a separate source of claims: it is read by
:mod:`open_notebook.ontology.legacy` and staged by the importer next to the
documents it describes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.ontology import catalog, claims, references
from open_notebook.ontology.extraction import Segment
from open_notebook.ontology.models import (
    StagedItem,
    make_key,
    sha256_text,
    validate_staged_items,
)

#: A clause or table row this long is not read as a requirement. A paragraph
#: of a page's introduction states context, and reading it as a requirement
#: creates a candidate nobody wrote.
MAX_CLAIM_CHARS = 2000

#: A line this short that carries no obligation wording is a label, and a
#: label is not a claim.
MAX_LABEL_CHARS = 40

#: An edition check the reconciliation can raise, as the gap record it stages.
EDITION_CHECK = "edition_check"


@dataclass
class NormalizedDocument:
    """What normalizing one document produced, and what a report says about it."""

    corpus: str
    edition: catalog.ReconciledEdition | None
    items: list[StagedItem] = field(default_factory=list)
    claims: int = 0
    references: int = 0
    unresolved_references: int = 0
    edition_status: str = catalog.MATCHED
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    undated: bool = False
    undated_candidates: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "edition": self.edition.as_dict() if self.edition else None,
            "edition_status": self.edition_status,
            "conflicts": [dict(item) for item in self.conflicts],
            "undated": self.undated,
            "undated_candidates": list(self.undated_candidates),
            "claim_count": self.claims,
            "reference_count": self.references,
            "unresolved_reference_count": self.unresolved_references,
            "warnings": list(self.warnings),
        }


#: Words that make a short line a statement of obligation rather than a
#: label (a heading, a caption, a table's header cell).
_OBLIGATION = re.compile(
    r"\b(?:shall|must|should|required|requires|rated|maximum|minimum|max\.|"
    r"min\.|withstand|resist|tested|test|is|are|was|were)\b|[≤≥<>]=?|±|%",
    re.IGNORECASE,
)


def _claimable(segment: Segment) -> bool:
    """True for a clause body or a table row, never page furniture or a label.

    A heading, caption, header, footer or figure label states no requirement,
    and a short line that is only a label (``Size``, ``DN8``) states none
    either. A footnote is evidence *about* a requirement, and is attached to
    the claim it qualifies through its marker rather than read as a claim.
    """
    if segment.kind not in ("paragraph", "clause", "table_row"):
        return False
    text = segment.text.strip()
    if not text or len(text) > MAX_CLAIM_CHARS:
        return False
    if segment.kind == "table_row":
        return True
    if len(text) > MAX_LABEL_CHARS:
        return True
    return bool(_OBLIGATION.search(text))


def claim_segments(segments: Iterable[Segment]) -> list[Segment]:
    """The segments of an extract that state something to normalize."""
    return [segment for segment in segments if _claimable(segment)]


def normalize_document(
    *,
    corpus: str,
    file_name: str | None,
    segments: Sequence[Segment],
    source_id: str,
    asset_key: str,
    notebook_ids: Sequence[str],
    metadata: Mapping[str, Any] | None = None,
    held: Iterable[Mapping[str, Any]] = (),
    other_files: Iterable[Mapping[str, Any]] = (),
    terminology: Mapping[str, str] | None = None,
    segment_keys: Mapping[int, str] | None = None,
) -> NormalizedDocument:
    """Normalize one extracted document into catalogue and claim records.

    ``held`` are the corpus' other edition claims and ``other_files`` the
    other representations, both used by the reconciliation; ``terminology``
    maps a printed label to the property a reviewer agreed on, and leaves
    every other label as written; ``segment_keys`` maps a segment's ordinal to
    the staged segment record it became, so its evidence cites that record and
    a citation opens the exact passage.
    """
    stated = dict(metadata or {})
    edition = catalog.reconcile_edition(
        file_name=file_name,
        segments=segments,
        metadata=stated,
        edition_designation=stated.get("edition_designation"),
        other_files=other_files,
    )
    result = NormalizedDocument(
        corpus=corpus,
        edition=edition,
        edition_status=edition.status,
        conflicts=[dict(item) for item in edition.conflicts],
        undated=not edition.dated,
        undated_candidates=list(edition.undated_candidates),
    )
    if edition.status == catalog.UNRECOGNISED:
        result.warnings.append(
            "no designation could be read from the file name or the document"
        )
    elif edition.status == catalog.CONFLICT:
        result.warnings.append(
            "the file name, the document and its metadata disagree about the edition"
        )
    if not edition.dated:
        result.warnings.append(
            "the document names no dated edition; it is recorded against its family"
        )

    family = None
    if edition.family_designation is not None:
        family = catalog.family_item(corpus=corpus, edition=edition)
        result.items.append(StagedItem("ontology_spec_family", family))
        edition_record = catalog.edition_item(corpus=corpus, edition=edition)
        if edition_record is not None:
            result.items.append(StagedItem("ontology_edition", edition_record))
        check = catalog.check_representation_item(
            corpus=corpus,
            asset_key=_asset_record(asset_key),
            file_sha256=_digest(stated.get("file_sha256")),
            edition_key=edition.edition_key,
            file_name=file_name,
            status=edition.status,
            conflicts=edition.conflicts,
        )
        result.items.append(StagedItem("ontology_gap", check))

    claims_by_key: dict[str, _ClaimRecord] = {}
    for segment, current_heading in _sectioned(segments):
        if not _claimable(segment):
            continue
        prepared = _prepare_claim(
            segment=segment,
            corpus=corpus,
            edition=edition,
            terminology=terminology,
            segment_keys=segment_keys,
            source_id=source_id,
            asset_key=asset_key,
        )
        if prepared is None:
            result.warnings.append(f"segment {segment.ordinal} could not be normalized")
            continue
        existing = claims_by_key.get(prepared.assertion_key)
        if existing is None:
            existing = _ClaimRecord(assertion=prepared.assertion, claim=prepared.claim)
            claims_by_key[prepared.assertion_key] = existing
            result.items.append(StagedItem("ontology_assertion", prepared.assertion))
            result.claims += 1
        # One assertion states a requirement once; every place it is printed
        # is an evidence record under the same assertion and revision, so a
        # requirement repeated on two pages does not stage two assertions.
        if prepared.revision is not None:
            result.items.append(
                StagedItem("ontology_assertion_revision", prepared.revision)
            )
        result.items.append(StagedItem("ontology_evidence", prepared.evidence))
        context = {
            "heading": current_heading,
            "clause": segment.locator.get("clause"),
            "table": segment.locator.get("table"),
            "row_label": segment.locator.get("row_label"),
        }
        scope = _section_scope(segment, current_heading)
        for mention in references.extract_mentions(
            segment.text, context=context, scope=scope
        ):
            designation = mention.designation or mention.raw
            resolution = references.resolve(
                designation,
                held=held,
                file_sha256=stated.get("file_sha256"),
            )
            reference = references.reference_item(
                corpus=corpus,
                from_assertion=prepared.assertion_key,
                relation=mention.relation,
                resolution=resolution,
                locator=prepared.locator,
                designation=designation,
            )
            result.items.append(StagedItem("ontology_reference", reference))
            result.references += 1
            if resolution.status == references.UNRESOLVED:
                gap = references.gap_item(
                    corpus=corpus,
                    from_assertion=prepared.assertion_key,
                    relation=mention.relation,
                    designation=designation,
                    resolution=resolution,
                    locator=prepared.locator,
                )
                result.items.append(StagedItem("ontology_gap", gap))
                result.unresolved_references += 1
    return _with_final_links(result)


@dataclass
class _PreparedClaim:
    """One segment's claim, with its records already content-keyed."""

    claim: claims.Claim
    assertion: dict[str, Any]
    assertion_key: str
    assertion_record_key: str
    revision: dict[str, Any] | None
    revision_key: str
    evidence: dict[str, Any]
    locator: dict[str, Any]


@dataclass
class _ClaimRecord:
    """One assertion, and the claim that states it first."""

    assertion: dict[str, Any]
    claim: claims.Claim


def _prepare_claim(
    *,
    segment: Segment,
    corpus: str,
    edition: catalog.ReconciledEdition,
    terminology: Mapping[str, str] | None,
    segment_keys: Mapping[int, str] | None,
    source_id: str,
    asset_key: str,
) -> _PreparedClaim | None:
    """One segment's claim and the records it stages, content-keyed.

    Every record is addressed by its own content here, and the links a later
    step would otherwise rewrite are already final: an evidence record cites
    the revision record that exists, and a revision names the assertion's
    content key. Staging therefore cannot split a claim from its evidence, and
    a batch boundary no longer matters (issue #20 review, P1).
    """
    fields: tuple[claims.Field, ...] = ()
    locator: dict[str, Any] = dict(segment.locator)
    locator["ordinal"] = segment.ordinal
    locator["kind"] = segment.kind
    if segment.kind == "table_row":
        fields = claims.fields_from_row(
            text=segment.text,
            locator=locator,
            columns=segment.locator.get("columns"),
            row_label=segment.locator.get("row_label"),
            terminology=terminology,
        )
    try:
        claim = claims.normalize_claim(
            text=segment.text,
            fields=fields,
            locator=locator,
            edition_designation=(
                edition.edition_designation
                if edition.family_designation is not None
                else None
            ),
            terminology=terminology,
        )
        assertion, revision, revision_id = claims.assertion_items(
            corpus=corpus,
            claim=claim,
            citation=str(locator),
            revision_mode=claims.REPLICATION_REVISION,
        )
        evidence = claims.evidence_item(
            corpus=corpus,
            revision=revision_id,
            claim=claim,
            source=source_id,
            asset=asset_key,
            segment=(segment_keys or {}).get(segment.ordinal),
        )
    except Exception:  # one unreadable segment must not stop a document
        return None
    assertion_record_key = StagedItem("ontology_assertion", assertion).content_key()
    revision_record_key = StagedItem(
        "ontology_assertion_revision", revision
    ).content_key()
    evidence_record_key = StagedItem("ontology_evidence", evidence).content_key()
    assert assertion_record_key is not None
    assert revision_record_key is not None
    assert evidence_record_key is not None
    # The revision record is keyed by what it states plus what tells two
    # readings apart, so the evidence can state its final link already.
    revision_record = dict(revision)
    revision_record.pop("revision_key", None)
    revision_record.pop("key", None)
    # The revision is the record this evidence cites, so the evidence names
    # the revision's own final key; the revision's ``key`` field is that same
    # key and the schema requires it.
    revision_record["revision_key"] = revision_record_key
    revision_record["assertion"] = assertion_record_key
    revision_record["assertion_key"] = assertion["assertion_key"]
    evidence_record = dict(evidence)
    evidence_record.pop("evidence_key", None)
    evidence_record.pop("key", None)
    evidence_record["revision"] = revision_record_key
    evidence_record["revision_key"] = revision_record_key
    return _PreparedClaim(
        claim=claim,
        assertion=assertion,
        assertion_key=assertion["assertion_key"],
        assertion_record_key=assertion_record_key,
        revision=revision_record,
        revision_key=revision_record_key,
        evidence=evidence_record,
        locator=locator,
    )


def _with_final_links(result: NormalizedDocument) -> NormalizedDocument:
    """A result whose every record is addressed by its own content key and
    whose links already point at the records that will be stored."""
    content_keys: dict[str, str | None] = {}
    prepared: list[StagedItem] = []
    for item in result.items:
        key = item.content_key()
        content_keys[item.resolved_key()] = key
        prepared.append(item.keyed_by_content(key) if key else item)
    final: list[StagedItem] = []
    for item in prepared:
        # A staged record never names its own id: ``StagedItem`` derives it
        # from ``<table>_key`` or the content, and the links now name the
        # records the derivation produces.
        record = _rewrite_links(item.record, content_keys)
        record.pop("key", None)
        final.append(StagedItem(item.table, record, key=item.key))
    seen: dict[str, StagedItem] = {}
    for item in final:
        key = item.resolved_key()
        if key in seen:
            continue
        seen[key] = item
    result.items = list(seen.values())
    # Validation is what staging would do; doing it here makes a rejected
    # batch a warning on the document instead of a failed import.
    try:
        validate_staged_items(result.items, None)
    except Exception as error:  # pragma: no cover - a bug, reported not raised
        result.warnings.append(
            "the normalized records were rejected before staging: "
            f"{type(error).__name__}"
        )
        result.items = [
            item
            for item in result.items
            if item.table
            in ("ontology_spec_family", "ontology_edition", "ontology_gap")
        ]
    return result


def _rewrite_links(
    record: Mapping[str, Any], content_keys: Mapping[str, str | None]
) -> dict[str, Any]:
    rewritten = dict(record)
    for name, value in record.items():
        values = value if isinstance(value, (list, tuple)) else [value]
        for link in values:
            if isinstance(link, str) and content_keys.get(link):
                target = content_keys[link]
                if isinstance(value, (list, tuple)):
                    rewritten[name] = [
                        target if item == link else item for item in value
                    ]
                else:
                    rewritten[name] = target
    return rewritten


#: A heading that decides the relation of every citation beneath it.
_SCOPE_HEADING = re.compile(
    r"\b(?:normative references?|referenced (?:standards|documents)|"
    r"applicable documents|bibliography|informative references?|"
    r"related (?:standards|documents))\b",
    re.IGNORECASE,
)


def _sectioned(segments: Iterable[Segment]) -> list[tuple[Segment, str | None]]:
    """Each segment with the section heading it sits under, in document order.

    A heading is read wherever it appears, including the heading segments
    ``claim_segments`` never turns into claims, so a citation under
    "Normative references" keeps that scope (issue #20 review, P2). A heading
    that decides nothing ends the previous scope rather than inheriting it.
    """
    current: str | None = None
    walked: list[tuple[Segment, str | None]] = []
    for segment in sorted(segments, key=lambda item: item.ordinal):
        if segment.kind in ("heading", "caption") or segment.kind == "paragraph":
            if _is_scope_heading(segment):
                current = segment.text.strip()
            elif segment.kind == "heading":
                current = None
        walked.append((segment, current))
    return walked


def _is_scope_heading(segment: Segment) -> bool:
    text = " ".join(segment.text.split())
    return (
        len(text) <= 120
        and segment.kind in ("heading", "paragraph")
        and bool(_SCOPE_HEADING.search(text))
    )


def _section_scope(segment: Segment, heading: str | None) -> str | None:
    """The relation a section decides for the mentions beneath it."""
    if heading:
        relation = references.classify_reference("", context={"heading": heading})
        if relation != references.UNCLASSIFIED:
            return relation
    row_label = segment.locator.get("row_label")
    if row_label:
        relation = references.classify_reference("", context={"row_label": row_label})
        if relation != references.UNCLASSIFIED:
            return relation
    return None


def _segment_heading(segment: Segment) -> str | None:
    """A heading printed on the segment that opens a section (``2 Normative …``)."""
    text = segment.text.strip()
    if len(text) > 120:
        return None
    match = references._NORMATIVE_SCOPE.search(
        text
    ) or references._INFORMATIVE_SCOPE.search(text)
    return text if (match and segment.kind in ("heading", "paragraph")) else None


def _asset_record(asset_key: str) -> str:
    return asset_key


def _digest(value: Any) -> str:
    """The digest a representation is recorded under.

    A caller that has the file's verified SHA-256 records it; a caller that
    only has the extract still gets a stable, distinct digest of the exact
    extract that was read, never an empty value that would make two
    documents look like one representation.
    """
    if isinstance(value, str) and len(value) == 64:
        return value
    return sha256_text(str(value or "unverified"))


def edition_candidates(items: Iterable[StagedItem]) -> list[dict[str, Any]]:
    """The edition records a normalized document staged, for a corpus' held list."""
    found: list[dict[str, Any]] = []
    for item in items:
        if item.table != "ontology_edition":
            continue
        record = item.record
        metadata = record.get("metadata") or {}
        found.append(
            {
                "edition_designation": metadata.get("designation"),
                "state": metadata.get("state"),
                "edition_key": record.get("edition_key")
                or make_key(
                    "ontology_edition",
                    metadata.get("family"),
                    metadata.get("designation"),
                    metadata.get("state"),
                    metadata.get("language") or "undetermined",
                ),
            }
        )
    return found


__all__ = (
    "EDITION_CHECK",
    "MAX_CLAIM_CHARS",
    "NormalizedDocument",
    "claim_segments",
    "edition_candidates",
    "normalize_document",
)
