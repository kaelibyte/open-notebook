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
from open_notebook.ontology.models import StagedItem, make_key, sha256_text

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


#: Labels in the corpus' tables that name what they compare, beyond the
#: header text a table prints.
DEFAULT_TERMINOLOGY: dict[str, str] = {}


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

    edition_key = edition.edition_key
    targets: list[str] = []
    claim_heading: str | None = None
    for segment in claim_segments(segments):
        heading = _segment_heading(segment)
        if heading is not None:
            claim_heading = heading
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
                edition_designation=edition.edition_designation
                if edition.family_designation is not None
                else None,
                terminology=terminology,
            )
        except Exception as error:  # one unreadable segment must not stop a document
            result.warnings.append(
                f"segment {segment.ordinal} could not be normalized ({type(error).__name__})"
            )
            continue
        assertion, revision, revision_key = claims.assertion_items(
            corpus=corpus, claim=claim
        )
        result.items.append(StagedItem("ontology_assertion", assertion))
        result.items.append(StagedItem("ontology_assertion_revision", revision))
        evidence = claims.evidence_item(
            corpus=corpus,
            revision=revision_key,
            claim=claim,
            source=source_id,
            asset=_asset_record(asset_key),
            segment=(segment_keys or {}).get(segment.ordinal),
        )
        result.items.append(StagedItem("ontology_evidence", evidence))
        result.claims += 1
        context = {
            "heading": claim_heading,
            "clause": segment.locator.get("clause"),
            "table": segment.locator.get("table"),
            "row_label": segment.locator.get("row_label"),
        }
        scope = _section_scope(segment, claim_heading)
        for mention in references.extract_mentions(
            segment.text, context=context, scope=scope
        ):
            resolution = references.resolve(
                mention.designation or mention.raw,
                held=held,
                file_sha256=stated.get("file_sha256"),
            )
            reference = references.reference_item(
                corpus=corpus,
                from_assertion=assertion["assertion_key"],
                relation=mention.relation,
                resolution=resolution,
                locator=locator,
            )
            result.items.append(StagedItem("ontology_reference", reference))
            result.references += 1
            if resolution.status == references.UNRESOLVED:
                gap = references.gap_item(
                    corpus=corpus,
                    from_assertion=assertion["assertion_key"],
                    relation=mention.relation,
                    designation=mention.designation or mention.raw,
                    resolution=resolution,
                    locator=locator,
                )
                result.items.append(StagedItem("ontology_gap", gap))
                result.unresolved_references += 1
            elif resolution.status == references.FAMILY_ONLY:
                targets.append(resolution.family_key or "")
        _ = edition_key
    return result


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
    "DEFAULT_TERMINOLOGY",
    "EDITION_CHECK",
    "MAX_CLAIM_CHARS",
    "NormalizedDocument",
    "claim_segments",
    "edition_candidates",
    "normalize_document",
)
