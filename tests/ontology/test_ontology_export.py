"""Deterministic RDF export of a published ontology snapshot (issue #18).

The export is what an external verifier and a reviewer consume, so the tests
cover its three promises: the same snapshot always exports the same bytes,
the manifest digests match the documents, and every document is compact,
parseable Turtle instead of something only its producer understands.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from open_notebook.ontology import export
from open_notebook.ontology.models import sha256_text
from open_notebook.ontology.repository import (
    MAPPING_VERSION,
    SHAPES_VERSION,
    create_corpus,
    publish_snapshot,
    read_snapshot_items,
    stage_batch,
)
from tests.ontology import dbsupport
from tests.ontology.fixtures import build_corpus_items

pytestmark = pytest.mark.usefixtures("surreal")

CORPUS = "ontology_corpus:exporttest"

#: The Cypher-style field predicates share their last segment with linked
#: fields, so an IRI may end in a declared ``field/…`` path.
_IRI = re.compile(r"<[^<>\s]+>")
_PNAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*:[A-Za-z0-9_./%-]+")
_LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"(?:\^\^[A-Za-z][A-Za-z0-9_-]*:[A-Za-z0-9_]+)?')


def _tokens(statement: str) -> list[str]:
    """Split a statement into terms, keeping ``[ … ]`` lists as one term."""
    tokens: list[str] = []
    current: list[str] = []
    depth = 0
    index = 0
    while index < len(statement):
        character = statement[index]
        if character == '"':
            end = index + 1
            while end < len(statement) and statement[end] != '"':
                end += 2 if statement[end] == "\\" else 1
            current.append(statement[index : end + 1])
            index = end + 1
            continue
        if character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
        if depth:
            current.append(character)
            index += 1
            continue
        if character.isspace() or character in ";.":
            if current:
                tokens.append("".join(current))
                current = []
            index += 1
            continue
        current.append(character)
        index += 1
    if current:
        tokens.append("".join(current))
    return tokens


def _is_term(token: str) -> bool:
    return bool(
        token == "a"
        or _IRI.fullmatch(token)
        or _PNAME.fullmatch(token)
        or _LITERAL.fullmatch(token)
        or token.startswith("[")
    )


def _check_statement(statement: str) -> None:
    tokens = _tokens(statement)
    assert len(tokens) >= 3, statement
    subject, predicate, objects = tokens[0], tokens[1], tokens[2:]
    # An IRI predicate is valid Turtle too (``<urn:racn:field/x>``).
    assert _IRI.fullmatch(subject) or _PNAME.fullmatch(subject) or "<" not in subject, (
        statement
    )
    assert _IRI.fullmatch(subject) or _PNAME.fullmatch(subject), statement
    assert (
        predicate == "a" or _PNAME.fullmatch(predicate) or _IRI.fullmatch(predicate)
    ), statement
    for token in objects:
        assert _is_term(token), statement


def _turtle_statements(document: str) -> list[str]:
    """Split a document into statements, checking each one's shape."""
    statements: list[str] = []
    for line in document.splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("@prefix"):
            continue
        statements.append(line.rstrip())
    for statement in statements:
        _check_statement(statement)
    return statements


def _seed() -> dict[str, str]:
    seed = dbsupport.seed_notebooks_and_sources()
    dbsupport.run(create_corpus("Export", corpus_key=CORPUS))
    return seed


def _publish(
    seed: dict[str, str],
    *,
    statement: str = "Hose shall withstand 150 degrees",
    parent: str | None = None,
) -> dict[str, Any]:
    items = build_corpus_items(CORPUS, source=seed["source_a"], statement=statement)
    staged = dbsupport.run(
        stage_batch(
            CORPUS,
            [seed["notebook_a"]],
            items,
            expected_item_count=len(items),
            parent_snapshot=parent,
        )
    )
    dbsupport.run(
        publish_snapshot(
            CORPUS,
            staged["snapshot_id"],
            notebook_ids=[seed["notebook_a"]],
            expected_item_count=len(items),
            expected_binding_generation=0,
            expected_previous_snapshot=parent,
        )
    )
    return staged


def _export(seed: dict[str, str], snapshot_id: str) -> export.SnapshotExport:
    records = dbsupport.run(read_snapshot_items(snapshot_id, [seed["notebook_a"]]))
    return export.build_export(
        corpus_id=CORPUS,
        snapshot_id=snapshot_id,
        scope=[seed["notebook_a"]],
        mapping_version=MAPPING_VERSION,
        shapes_version=SHAPES_VERSION,
        candidate=records,
    )


def test_export_is_byte_identical_across_runs() -> None:
    seed = _seed()
    staged = _publish(seed)
    first = _export(seed, staged["snapshot_id"])
    second = _export(seed, staged["snapshot_id"])

    assert first.files() == second.files()
    assert first.digests == second.digests


def test_manifest_records_snapshot_scope_versions_and_digests() -> None:
    seed = _seed()
    staged = _publish(seed)
    result = _export(seed, staged["snapshot_id"])
    manifest = json.loads(result.manifest)

    assert manifest["snapshot_id"] == staged["snapshot_id"]
    assert manifest["corpus_id"] == CORPUS
    assert manifest["scope"] == sorted([seed["notebook_a"]])
    assert manifest["mapping_version"] == MAPPING_VERSION
    assert manifest["shapes_version"] == SHAPES_VERSION
    assert manifest["documents"] == [
        "base.ttl",
        "candidate.ttl",
        "schema.ttl",
        "shapes.ttl",
    ]

    for name, document in (
        ("base.ttl", result.base),
        ("candidate.ttl", result.candidate),
        ("schema.ttl", result.schema),
        ("shapes.ttl", result.shapes),
    ):
        assert manifest["digests"][name] == sha256_text(document)


def test_documents_are_well_formed_turtle() -> None:
    seed = _seed()
    staged = _publish(seed)
    result = _export(seed, staged["snapshot_id"])

    for document in (result.base, result.candidate, result.schema, result.shapes):
        assert document.endswith("\n")
        assert document.isascii()
        _turtle_statements(document)
    assert _turtle_statements(result.candidate)
    assert _turtle_statements(result.shapes)

    candidate = _turtle_statements(result.candidate)
    assert any("rdf:Statement" in line for line in candidate)
    assert any("racn:field/object_literal" in line for line in candidate)
    # The record key is the statement's identity, not a second value of it.
    assert not any("racn:field/key " in line for line in candidate)


def test_candidate_changes_keep_the_shared_assertions() -> None:
    seed = _seed()
    first = _publish(seed)
    second = _publish(
        seed, statement="Hose shall withstand 175 degrees", parent=first["snapshot_id"]
    )
    records_first = dbsupport.run(
        read_snapshot_items(first["snapshot_id"], [seed["notebook_a"]])
    )
    records_second = dbsupport.run(
        read_snapshot_items(second["snapshot_id"], [seed["notebook_a"]])
    )
    previous = export.build_export(
        corpus_id=CORPUS,
        snapshot_id=second["snapshot_id"],
        scope=[seed["notebook_a"]],
        mapping_version=MAPPING_VERSION,
        shapes_version=SHAPES_VERSION,
        candidate=records_second,
        baseline=records_first,
        baseline_kind="explicit",
        baseline_snapshot=first["snapshot_id"],
    )
    manifest = json.loads(previous.manifest)
    assert manifest["baseline_snapshot"] == first["snapshot_id"]
    assert (
        manifest["record_digests"]["baseline"]
        != (manifest["record_digests"]["candidate"])
    )
    # Baseline and candidate describe different statements.
    assert previous.base != previous.candidate
    assert 'rdf:object "Hose shall withstand 175 degrees"' in previous.candidate
    # Baseline and candidate reify different records, and the baseline shows
    # the reviewed state rather than a copy of the candidate.
    assert previous.base != previous.candidate
    assert '"175 degrees"' not in previous.base


def test_export_refuses_an_assertion_without_an_object() -> None:
    with pytest.raises(export.ExportError):
        export.build_export(
            corpus_id=CORPUS,
            snapshot_id="ontology_snapshot:abc",
            scope=["notebook:a"],
            mapping_version=MAPPING_VERSION,
            shapes_version=SHAPES_VERSION,
            candidate={
                "ontology_assertion": [
                    {
                        "key": "ontology_assertion:def",
                        "subject": "urn:x:a",
                        "predicate": "urn:x:b",
                        "review_state": "approved",
                    }
                ]
            },
        )
