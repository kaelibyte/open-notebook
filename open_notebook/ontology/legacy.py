"""The legacy ontology seed as a private, reviewable import mapping (issue #20).

Before the native ontology, the RACN collection was described by a seed
document: a JSON object listing documents, the claims those documents make
and the references between them, under their old identifiers. The seed is
data, not truth. Some of it was read off a spreadsheet, some of it inherited
from an earlier migration, and none of it carries the locator a reviewer
needs. Importing it must therefore do three things at once:

* **preserve identity** — every legacy id maps to a stable native id, and the
  mapping is deterministic, so replaying the same seed produces the same ids
  and a reader can follow a legacy claim to its native one and back;
* **ingest claims and references as candidates** — a legacy claim becomes an
  unreviewed assertion and a legacy reference an unclassified or stated
  reference, never a governing row;
* **report what could not be preserved** — a claim with no confirmed source,
  a reference to a document this corpus does not hold, and every draft that
  needs review, so an operator knows what the migration left behind.

The mapping is *private*: :func:`map_seed` returns data and never writes the
database. The importer calls it for an import that names a seed file inside
the read-only import root, stages its output with the rest of the snapshot,
and reports the mapping in the job report so its result is reviewable
alongside the claims it produced.

The seed format is read defensively — a missing or mistyped field becomes an
unresolved fragment with a reason, never a crash — because the seed is legacy
input whose exact shape varies between collections.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology import catalog, claims, references
from open_notebook.ontology.models import ASSERTION_KINDS, make_key, sha256_text

#: The version of the legacy format this module reads.
LEGACY_VERSION = "racn-legacy-seed-1"

#: Legacy identity prefixes, kept so a mapping is readable without lookup.
SCOPE_ASSERTION = "legacy_assertion"
SCOPE_REFERENCE = "legacy_reference"
SCOPE_DOCUMENT = "legacy_document"


@dataclass(frozen=True)
class LegacyMappingEntry:
    """One legacy id and the native id it now has."""

    legacy_id: str
    native_id: str
    kind: str
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "legacy_id": self.legacy_id,
            "native_id": self.native_id,
            "kind": self.kind,
            "note": self.note,
        }


@dataclass(frozen=True)
class LegacyDraft:
    """A legacy claim imported as a candidate that a reviewer must settle."""

    legacy_id: str
    native_id: str
    reason: str
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "legacy_id": self.legacy_id,
            "native_id": self.native_id,
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class LegacyUnresolved:
    """A legacy fragment that could not become a native record."""

    legacy_id: str | None
    kind: str
    reason: str
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "legacy_id": self.legacy_id,
            "kind": self.kind,
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class LegacyMapping:
    """Everything a legacy seed produces, before anything is written."""

    entries: tuple[LegacyMappingEntry, ...] = ()
    drafts: tuple[LegacyDraft, ...] = ()
    unresolved: tuple[LegacyUnresolved, ...] = ()
    #: Native records to stage: assertions, revisions, references and gaps.
    items: tuple[dict[str, Any], ...] = ()
    #: A digest of the whole mapping, so a replay can be compared.
    mapping_sha256: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "mapping_sha256": self.mapping_sha256,
            "preserved": [entry.as_dict() for entry in self.entries],
            "drafts": [draft.as_dict() for draft in self.drafts],
            "unresolved": [item.as_dict() for item in self.unresolved],
            "counts": {
                "preserved": len(self.entries),
                "drafts": len(self.drafts),
                "unresolved": len(self.unresolved),
                "items": len(self.items),
            },
        }


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _identity(scope: str, corpus: str, legacy_id: str) -> str:
    """The stable native id for one legacy id, in the table it maps to."""
    table = {
        SCOPE_ASSERTION: "ontology_assertion",
        SCOPE_REFERENCE: "ontology_reference",
        SCOPE_DOCUMENT: "ontology_spec_family",
    }[scope]
    return str(make_key(table, scope, corpus, legacy_id))


def _document_identity(
    scope: str, corpus: str, legacy_id: str, designation: str | None
) -> str:
    if scope == SCOPE_DOCUMENT and designation:
        parsed = catalog.parse_designation(designation)
        if parsed is not None:
            table = "ontology_edition" if parsed.dated else "ontology_spec_family"
            if table == "ontology_edition":
                return str(
                    make_key(
                        "ontology_edition",
                        parsed.family_designation,
                        parsed.edition_designation,
                        parsed.state,
                        "undetermined",
                    )
                )
            return str(make_key("ontology_spec_family", parsed.family_designation))
    return _identity(scope, corpus, legacy_id)


def _claim_text(entry: Mapping[str, Any]) -> str | None:
    for key in ("text", "statement", "requirement", "claim", "label"):
        value = _text(entry.get(key))
        if value:
            return value
    return None


def _seed_entries(seed: Any, *keys: str) -> list[Mapping[str, Any]]:
    if not isinstance(seed, Mapping):
        return []
    for key in keys:
        value = seed.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, Mapping)]
        if isinstance(value, Mapping):
            return [
                {"id": name, **dict(item)}
                if isinstance(item, Mapping)
                else {"id": name}
                for name, item in value.items()
            ]
    return []


def map_seed(
    seed: Any,
    *,
    corpus: str,
    held: Iterable[Mapping[str, Any]] = (),
    terminology: Mapping[str, str] | None = None,
    source_ids: Mapping[str, str] | None = None,
) -> LegacyMapping:
    """Map a legacy seed document onto native, reviewable records.

    ``corpus`` is the native corpus id. ``held`` are the editions the corpus
    holds, as :func:`references.resolve` takes them, so a legacy reference to
    a document nobody holds becomes an explicit gap. ``source_ids`` maps a
    legacy document id to the managed Source the import wrote for it, when
    the seed and the import describe the same file.
    """
    if not isinstance(seed, Mapping):
        raise InvalidInputError("a legacy seed must be a JSON object")
    version = seed.get("version")
    if version not in (None, LEGACY_VERSION):
        raise InvalidInputError(
            f"unsupported legacy seed version {version!r}; this build reads "
            f"{LEGACY_VERSION}"
        )
    entries: list[LegacyMappingEntry] = []
    drafts: list[LegacyDraft] = []
    unresolved: list[LegacyUnresolved] = []
    items: list[dict[str, Any]] = []
    sources = dict(source_ids or {})
    seed_documents = _seed_entries(seed, "documents", "specifications")
    for index, document in enumerate(seed_documents):
        legacy_id = _text(document.get("id")) or f"document-{index + 1}"
        designation = _text(
            document.get("designation")
            or document.get("standard")
            or document.get("name")
        )
        native = _document_identity(SCOPE_DOCUMENT, corpus, legacy_id, designation)
        note = None
        if designation is None:
            note = "no designation in the seed"
            unresolved.append(
                LegacyUnresolved(
                    legacy_id=legacy_id,
                    kind=SCOPE_DOCUMENT,
                    reason="no_designation",
                    detail="the seed names no designation for this document",
                )
            )
        else:
            parsed = catalog.parse_designation(designation)
            if parsed is None:
                note = "designation not read by this ontology"
                unresolved.append(
                    LegacyUnresolved(
                        legacy_id=legacy_id,
                        kind=SCOPE_DOCUMENT,
                        reason="designation_unreadable",
                        detail=designation,
                    )
                )
        entries.append(
            LegacyMappingEntry(
                legacy_id=legacy_id,
                native_id=native,
                kind=SCOPE_DOCUMENT,
                note=note,
            )
        )
    document_native = {
        entry.legacy_id: entry.native_id
        for entry in entries
        if entry.kind == SCOPE_DOCUMENT
    }

    # The native id of every legacy claim this mapping preserved, so a
    # reference from a claim points at the assertion that was staged.
    claim_native: dict[str, str] = {}
    seed_claims = _seed_entries(seed, "claims", "assertions", "requirements")
    for index, claim in enumerate(seed_claims):
        legacy_id = _text(claim.get("id")) or f"claim-{index + 1}"
        text = _claim_text(claim)
        if text is None:
            unresolved.append(
                LegacyUnresolved(
                    legacy_id=legacy_id,
                    kind=SCOPE_ASSERTION,
                    reason="no_statement",
                    detail="the seed claim states no text",
                )
            )
            continue
        document_id = _text(claim.get("document") or claim.get("document_id"))
        designation = _text(
            claim.get("edition")
            or claim.get("designation")
            or claim.get("specification")
        )
        if designation is None and document_id:
            designation = _text(
                next(
                    (
                        item.get("designation")
                        for item in seed_documents
                        if _text(item.get("id")) == document_id
                    ),
                    None,
                )
            )
        kind_value = _text(claim.get("kind") or claim.get("assertion_kind"))
        if kind_value not in ASSERTION_KINDS:
            kind_value = None
        read_designation = (
            catalog.parse_designation(designation) if designation else None
        )
        try:
            normalized = claims.normalize_claim(
                text=text,
                locator=_as_mapping(claim.get("locator")),
                kind=kind_value,
                edition_designation=(
                    read_designation.edition_designation
                    if read_designation is not None and read_designation.dated
                    else None
                ),
                terminology=terminology,
            )
        except InvalidInputError as error:
            unresolved.append(
                LegacyUnresolved(
                    legacy_id=legacy_id,
                    kind=SCOPE_ASSERTION,
                    reason="normalization_failed",
                    detail=str(error),
                )
            )
            continue
        assertion, revision, revision_id = claims.assertion_items(
            corpus=corpus, claim=normalized
        )
        native = assertion["assertion_key"]
        claim_native[legacy_id] = native
        entries.append(
            LegacyMappingEntry(
                legacy_id=legacy_id,
                native_id=native,
                kind=SCOPE_ASSERTION,
                note="imported as a candidate assertion",
            )
        )
        drafts.append(
            LegacyDraft(
                legacy_id=legacy_id,
                native_id=native,
                reason="legacy_candidate",
                detail="imported unreviewed; its locator and evidence need confirming",
            )
        )
        if not claim.get("locator"):
            drafts.append(
                LegacyDraft(
                    legacy_id=legacy_id,
                    native_id=native,
                    reason="no_locator",
                    detail="the seed claim carries no page, clause or cell",
                )
            )
        items.append(assertion)
        items.append(revision)
        source = sources.get(document_id or "")
        if source:
            items.append(
                claims.evidence_item(
                    corpus=corpus,
                    revision=revision_id,
                    claim=normalized,
                    source=source,
                )
            )
        else:
            unresolved.append(
                LegacyUnresolved(
                    legacy_id=legacy_id,
                    kind=SCOPE_ASSERTION,
                    reason="no_source",
                    detail=(
                        "no managed Source is bound to this seed document, so the "
                        "claim has no evidence locator a reviewer can open"
                    ),
                )
            )

    seed_references = _seed_entries(seed, "references", "citations")
    for index, reference in enumerate(seed_references):
        legacy_id = _text(reference.get("id")) or f"reference-{index + 1}"
        source_id = _text(reference.get("from") or reference.get("assertion"))
        target = _text(
            reference.get("to")
            or reference.get("target")
            or reference.get("document_id")
            or reference.get("designation")
        )
        if source_id is None or target is None:
            unresolved.append(
                LegacyUnresolved(
                    legacy_id=legacy_id,
                    kind=SCOPE_REFERENCE,
                    reason="incomplete_reference",
                    detail="the seed reference states no source or no target",
                )
            )
            continue
        from_assertion = claim_native.get(source_id) or document_native.get(source_id)
        if from_assertion is None:
            # A source the seed never mapped cannot be pointed at: inventing
            # an id would leave a reference to a record nothing staged.
            unresolved.append(
                LegacyUnresolved(
                    legacy_id=legacy_id,
                    kind=SCOPE_REFERENCE,
                    reason="unknown_source",
                    detail=(
                        f"{source_id} is not a claim or document this mapping preserved"
                    ),
                )
            )
            continue
        relation_value = _text(reference.get("relation") or reference.get("type"))
        relation = (
            relation_value
            if relation_value in references.RELATIONS
            else references.UNCLASSIFIED
        )
        resolution = references.resolve(target, held=held)
        item = references.reference_item(
            corpus=corpus,
            from_assertion=from_assertion,
            relation=relation,
            resolution=resolution,
            locator=_as_mapping(reference.get("locator")),
        )
        native = item["reference_key"]
        entries.append(
            LegacyMappingEntry(
                legacy_id=legacy_id,
                native_id=native,
                kind=SCOPE_REFERENCE,
                note=f"{relation} / {resolution.status}",
            )
        )
        items.append(item)
        if resolution.status == references.UNRESOLVED:
            gap = references.gap_item(
                corpus=corpus,
                from_assertion=from_assertion,
                relation=relation,
                designation=target,
                resolution=resolution,
                locator=_as_mapping(reference.get("locator")),
            )
            items.append(gap)
            unresolved.append(
                LegacyUnresolved(
                    legacy_id=legacy_id,
                    kind=SCOPE_REFERENCE,
                    reason=resolution.reason or "unresolved",
                    detail=f"{target}: {resolution.message}",
                )
            )
            drafts.append(
                LegacyDraft(
                    legacy_id=legacy_id,
                    native_id=native,
                    reason="unresolved_reference",
                    detail=f"{target} is not usable: {resolution.reason}",
                )
            )

    digest = sha256_text(
        "\n".join(
            [
                LEGACY_VERSION,
                *(
                    entry.native_id
                    for entry in sorted(
                        entries, key=lambda item: (item.kind, item.legacy_id)
                    )
                ),
                *(f"{draft.legacy_id}:{draft.reason}" for draft in drafts),
                *(f"{item.legacy_id}:{item.kind}:{item.reason}" for item in unresolved),
            ]
        )
    )
    return LegacyMapping(
        entries=tuple(entries),
        drafts=tuple(drafts),
        unresolved=tuple(unresolved),
        items=tuple(items),
        mapping_sha256=digest,
    )


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def looks_like_seed(data: Any) -> bool:
    """True for a seed document (as opposed to a manifest or an arbitrary file)."""
    if not isinstance(data, Mapping):
        return False
    if "manifest" in data and "items" in data:
        return False
    if data.get("version") == LEGACY_VERSION:
        return True
    return any(key in data for key in ("claims", "assertions", "references"))


def legacy_ids(seed: Any) -> list[str]:
    """Every legacy id the seed names, for a reference-coverage check."""
    found: list[str] = []
    for key in ("documents", "specifications", "claims", "assertions", "references"):
        for entry in _seed_entries(seed, key):
            legacy_id = _text(entry.get("id"))
            if legacy_id and not re.fullmatch(r"[0-9]+", legacy_id):
                found.append(legacy_id)
    return found


__all__ = (
    "LEGACY_VERSION",
    "LegacyDraft",
    "LegacyMapping",
    "LegacyMappingEntry",
    "LegacyUnresolved",
    "SCOPE_ASSERTION",
    "SCOPE_DOCUMENT",
    "SCOPE_REFERENCE",
    "legacy_ids",
    "looks_like_seed",
    "map_seed",
)
