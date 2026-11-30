"""Synthetic RACN fixtures: one coolant-hose clause with reviewed evidence."""

from __future__ import annotations

import hashlib
from typing import Any

from open_notebook.ontology.models import StagedItem, make_key

CORPUS_LABEL = "Synthetic coolant-hose corpus"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def asset_key(corpus: str, name: str) -> str:
    return make_key("ontology_source_asset", corpus, name)


def binding_key(corpus: str, source: str, asset: str) -> str:
    return make_key("ontology_source_binding", corpus, source, asset)


def corpus_key(label: str) -> str:
    return make_key("ontology_corpus", "synthetic", label)


def build_corpus_items(
    corpus: str,
    *,
    source: str,
    asset_text: str = "Synthetic coolant hose drawing",
    review_state: str = "approved",
    statement: str = "Hose shall withstand 150 degrees",
) -> list[StagedItem]:
    """One asset, binding, extraction, segment, assertion, revision and evidence."""
    asset = asset_key(corpus, "drawing-1")
    binding = binding_key(corpus, source, asset)
    extraction = make_key("ontology_extraction", corpus, source, asset, "parser")
    segment = make_key("ontology_segment", corpus, extraction, 1)
    assertion = make_key("ontology_assertion", corpus, "requirement-4711")
    revision = make_key("ontology_assertion_revision", assertion, 1, digest(statement))
    passage = make_key("ontology_passage", corpus, segment, 1)
    evidence = make_key("ontology_evidence", revision, passage)
    content_sha = digest(statement)

    return [
        StagedItem(
            "ontology_source_asset",
            {
                "corpus": corpus,
                "asset_key": f"ontology_source_asset:{hashlib.sha256((asset).encode()).hexdigest()[:40]}",
                "sha256": digest(asset_text),
                "size_bytes": len(asset_text),
                "media_type": "application/pdf",
                "label": "Coolant hose drawing",
                "file_path": "/synthetic/fixtures/coolant-hose.pdf",
            },
        ),
        StagedItem(
            "ontology_source_binding",
            {
                "corpus": corpus,
                "binding_key": f"ontology_source_binding:{hashlib.sha256((binding).encode()).hexdigest()[:40]}",
                "source": source,
                "asset": f"ontology_source_asset:{hashlib.sha256((asset).encode()).hexdigest()[:40]}",
                "asset_sha256": digest(asset_text),
                "source_sha256": digest(asset_text),
                "locator": {"page": 12, "clause": "4.2"},
                "status": "active",
            },
        ),
        StagedItem(
            "ontology_extraction",
            {
                "corpus": corpus,
                "extraction_key": f"ontology_extraction:{hashlib.sha256((extraction).encode()).hexdigest()[:40]}",
                "source": source,
                "asset": f"ontology_source_asset:{hashlib.sha256((asset).encode()).hexdigest()[:40]}",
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
                "segment_key": f"ontology_segment:{hashlib.sha256((segment).encode()).hexdigest()[:40]}",
                "source": source,
                "asset": f"ontology_source_asset:{hashlib.sha256((asset).encode()).hexdigest()[:40]}",
                "ordinal": 1,
                "text": "Hose shall withstand 150 degrees at 2 bar for 30 minutes.",
                "locator": {"page": 12, "bbox": [10, 20, 100, 40]},
                "text_sha256": digest(
                    "Hose shall withstand 150 degrees at 2 bar for 30 minutes."
                ),
            },
        ),
        StagedItem(
            "ontology_assertion",
            {
                "corpus": corpus,
                "assertion_key": f"ontology_assertion:{hashlib.sha256((assertion).encode()).hexdigest()[:40]}",
                "subject": "urn:racn:component:coolant-hose-4711",
                "predicate": "urn:racn:relates:hasOperatingRequirement",
                "object_literal": statement,
                "knowledge_type": "requirement",
                "assertion_kind": "requirement",
                "review_state": review_state,
                "label": "Operating temperature",
            },
        ),
        StagedItem(
            "ontology_assertion_revision",
            {
                "corpus": corpus,
                "revision_key": f"ontology_assertion_revision:{hashlib.sha256((revision).encode()).hexdigest()[:40]}",
                "assertion": f"ontology_assertion:{hashlib.sha256((assertion).encode()).hexdigest()[:40]}",
                "assertion_key": f"ontology_assertion:{hashlib.sha256((assertion).encode()).hexdigest()[:40]}",
                "revision": 1,
                "content_sha256": content_sha,
                "statement": statement,
                "review_state": review_state,
            },
        ),
        StagedItem(
            "ontology_passage",
            {
                "corpus": corpus,
                "passage_key": f"ontology_passage:{hashlib.sha256((passage).encode()).hexdigest()[:40]}",
                "segment": f"ontology_segment:{hashlib.sha256((segment).encode()).hexdigest()[:40]}",
                "ordinal": 1,
                "text": "Hose shall withstand 150 degrees at 2 bar for 30 minutes.",
                "locator": {"page": 12, "clause": "4.2"},
            },
        ),
        StagedItem(
            "ontology_evidence",
            {
                "corpus": corpus,
                "evidence_key": f"ontology_evidence:{hashlib.sha256((evidence).encode()).hexdigest()[:40]}",
                "revision": f"ontology_assertion_revision:{hashlib.sha256((revision).encode()).hexdigest()[:40]}",
                "revision_key": f"ontology_assertion_revision:{hashlib.sha256((revision).encode()).hexdigest()[:40]}",
                "passage": f"ontology_passage:{hashlib.sha256((passage).encode()).hexdigest()[:40]}",
                "segment": f"ontology_segment:{hashlib.sha256((segment).encode()).hexdigest()[:40]}",
                "source": source,
                "asset": f"ontology_source_asset:{hashlib.sha256((asset).encode()).hexdigest()[:40]}",
                "locator": {"page": 12, "clause": "4.2"},
                "quote_sha256": digest("Hose shall withstand 150 degrees"),
                "role": "supports",
            },
        ),
    ]
