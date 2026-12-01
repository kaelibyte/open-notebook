"""Synthetic review fixtures: a snapshot with governed claims and their evidence.

The review tests need assertions whose revisions and evidence are real records,
because what an approval binds to is exactly those revisions and digests. The
fixtures below build the same synthetic coolant-hose claim as
``fixtures.build_corpus_items`` but with an explicit assertion/revision identity,
so a second snapshot can change one claim and keep the other.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from open_notebook.ontology.models import StagedItem, make_key, sha256_text

CORPUS = "ontology_corpus:reviewtestcorpus"


#: One requirement as a synthetic snapshot holds it.
@dataclass(frozen=True)
class Claim:
    name: str
    text: str
    subject: str = "urn:racn:component:coolant-hose-4711"
    predicate: str = "urn:racn:relates:hasOperatingRequirement"
    review_state: str = "unreviewed"
    knowledge_type: str = "requirement"


#: A class hierarchy stated as an ontology axiom (the TBox).
DOMAIN_AXIOM = Claim(
    name="axiom-hasOperatingRequirement-domain",
    text="hasOperatingRequirement domain CoolantHose",
    subject="urn:racn:predicate/hasOperatingRequirement",
    predicate="http://www.w3.org/2000/01/rdf-schema#domain",
    review_state="approved",
    knowledge_type="concept",
)

DEFAULT_CLAIMS: tuple[Claim, ...] = (
    Claim(name="temp", text="Hose shall withstand 150 degrees"),
    Claim(name="pressure", text="Hose shall withstand 2 bar"),
)


def assertion_key(corpus: str, claim: Claim) -> str:
    """A claim's stable identity: its subject and its text."""
    return make_key(
        "ontology_assertion", corpus, claim.subject, claim.predicate, claim.text
    )


def revision_key(
    corpus: str, assertion: str, claim: Claim, object_text: str | None = None
) -> str:
    """A revision's identity: the claim's content, including its wording.

    The identity covers the value the claim states, so a changed limit moves
    the revision key while the assertion key (the requirement itself) stays.
    """
    return make_key(
        "ontology_assertion_revision",
        corpus,
        assertion,
        sha256_text(object_text or claim.text),
    )


def revision_hashes(
    corpus: str, claim: Claim, *, object_text: str | None = None
) -> set[str]:
    """Every revision key the records of one claim may carry.

    An import stages a claim's records under content-addressed keys, and a
    claim submitted under two representations of the same drawing (another
    source, another asset version) is recorded once per representation, so a
    claim's identity is a set rather than one key.
    """
    text = object_text or claim.text
    return {
        make_key(
            "ontology_assertion_revision",
            corpus,
            assertion_key(corpus, claim),
            sha256_text(text),
        ),
        make_key(
            "ontology_assertion_revision",
            corpus,
            assertion_key(corpus, claim),
            sha256_text(text),
            sha256_text("drawing-2"),
        ),
    }


@dataclass
class SnapshotItems:
    """The staged items of one synthetic snapshot, with their identities."""

    items: list[StagedItem] = field(default_factory=list)
    assertions: dict[str, str] = field(default_factory=dict)
    revisions: dict[str, str] = field(default_factory=dict)

    def keys(self) -> list[str]:
        return [item.key or "" for item in self.items if item.key]


def build_snapshot(
    corpus: str,
    *,
    source: str,
    claims: Sequence[Claim] = DEFAULT_CLAIMS,
    axiom: Claim | None = None,
    statement_override: dict[str, str] | None = None,
    approved: bool = True,
    asset_name: str = "drawing-1",
    extra_asset: bool = False,
) -> SnapshotItems:
    """One asset, binding, extraction, segment, claims, revisions and evidence.

    ``statement_override`` changes a claim's object without changing its
    identity, which is what a changed limit looks like: the assertion stays the
    same requirement and the revision moves. ``asset_name`` makes a second
    snapshot a different representation of the same drawing (another source, a
    re-extraction), so a requirement may legitimately appear twice under two
    assets. ``extra_asset`` adds the first asset beside ``asset_name``, which
    makes the snapshot's own record set complete for its scope.
    """
    overrides = statement_override or {}
    asset_text = "Synthetic coolant hose drawing"
    asset_values = {
        "corpus": corpus,
        "asset_key": make_key("ontology_source_asset", corpus, asset_name),
        "sha256": sha256_text(asset_text),
        "size_bytes": len(asset_text),
        "media_type": "application/pdf",
        "label": "Coolant hose drawing",
        "file_path": "/synthetic/fixtures/coolant-hose.pdf",
    }
    asset = asset_values["asset_key"]
    binding = make_key("ontology_source_binding", corpus, source, asset)
    extraction = make_key("ontology_extraction", corpus, source, asset, "parser")
    segment = make_key("ontology_segment", corpus, extraction, 1)
    passage = make_key("ontology_passage", corpus, segment, 1)
    segment_text = "Hose shall withstand 150 degrees at 2 bar for 30 minutes."
    built = SnapshotItems(
        items=[
            StagedItem("ontology_source_asset", asset_values),
            StagedItem(
                "ontology_source_binding",
                {
                    "corpus": corpus,
                    "binding_key": binding,
                    "source": source,
                    "asset": asset,
                    "asset_sha256": sha256_text(asset_text),
                    "source_sha256": sha256_text(asset_text),
                    "locator": {"page": 12, "clause": "4.2"},
                    "status": "active",
                },
            ),
            StagedItem(
                "ontology_extraction",
                {
                    "corpus": corpus,
                    "extraction_key": extraction,
                    "source": source,
                    "asset": asset,
                    "status": "complete",
                    "parser": "synthetic-local-parser",
                    "parser_version": "1.0.0",
                    "segment_count": 1,
                },
            ),
            StagedItem(
                "ontology_segment",
                {
                    "corpus": corpus,
                    "segment_key": segment,
                    "source": source,
                    "asset": asset,
                    "ordinal": 1,
                    "text": segment_text,
                    "locator": {"page": 12, "bbox": [10, 20, 100, 40]},
                    "text_sha256": sha256_text(segment_text),
                },
            ),
            StagedItem(
                "ontology_passage",
                {
                    "corpus": corpus,
                    "passage_key": passage,
                    "segment": segment,
                    "ordinal": 1,
                    "text": segment_text,
                    "locator": {"page": 12, "clause": "4.2"},
                },
            ),
        ]
    )
    for claim in [*claims, *([axiom] if axiom else [])]:
        object_text = overrides.get(claim.name, claim.text)
        assertion = assertion_key(corpus, claim)
        revision = revision_key(corpus, assertion, claim, object_text)
        evidence = make_key(
            "ontology_evidence", corpus, revision, passage, sha256_text(claim.text)
        )
        built.assertions[claim.name] = assertion
        built.revisions[claim.name] = revision
        built.items.append(
            StagedItem(
                "ontology_assertion",
                {
                    "corpus": corpus,
                    "assertion_key": assertion,
                    "subject": claim.subject,
                    "predicate": claim.predicate,
                    "object_literal": object_text,
                    "knowledge_type": claim.knowledge_type,
                    "assertion_kind": (
                        "ontology_axiom" if claim is axiom else "requirement"
                    ),
                    "review_state": "approved" if approved else claim.review_state,
                    "label": claim.text[:200],
                },
            )
        )
        built.items.append(
            StagedItem(
                "ontology_assertion_revision",
                {
                    "corpus": corpus,
                    "revision_key": revision,
                    "assertion": assertion,
                    "assertion_key": assertion,
                    "revision": 1,
                    "content_sha256": sha256_text(claim.text),
                    "statement": object_text,
                    "review_state": "approved" if approved else claim.review_state,
                },
            )
        )
        built.items.append(
            StagedItem(
                "ontology_evidence",
                {
                    "corpus": corpus,
                    "evidence_key": evidence,
                    "revision": revision,
                    "revision_key": revision,
                    "passage": passage,
                    "segment": segment,
                    "source": source,
                    "asset": asset,
                    "locator": {"page": 12, "clause": "4.2"},
                    "quote_sha256": sha256_text(object_text),
                    "role": "supports",
                },
            )
        )
    return built


def build_gap(
    corpus: str, *, kind: str, statement: str, assertion: str | None
) -> StagedItem:
    values: dict[str, Any] = {
        "corpus": corpus,
        "gap_key": make_key("ontology_gap", corpus, kind, statement, assertion or ""),
        "kind": kind,
        "statement": statement,
        "status": "open",
    }
    if assertion:
        values["assertion"] = assertion
    return StagedItem("ontology_gap", values)
