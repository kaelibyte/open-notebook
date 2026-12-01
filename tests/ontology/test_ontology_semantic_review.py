"""Review a revision with evidence before either can govern a decision (#21).

The review binds approvals to the exact snapshot bytes and to the operator
accounts that walked the reviewed path, and the tests here cover its pure half:
the batch each review runs, how a tool report becomes a verdict, how the two
closures are compared, and what an approval is tied to.
"""

from __future__ import annotations

import pytest

from open_notebook.ontology import semantic_review as sr
from open_notebook.ontology.export import build_export
from open_notebook.ontology.models import sha256_text

EXPERIMENT_DOMAIN = "<http://example.org/hasParent> <http://www.w3.org/2000/01/rdf-schema#domain> <http://example.org/Person> ."
INSTANCE = "<http://example.org/myCup> <http://example.org/hasParent> <http://example.org/Bob> ."
TYPE_AXIOM = "<http://example.org/Espresso> <http://www.w3.org/2000/01/rdf-schema#subClassOf> <http://example.org/Coffee> ."
TYPE_CLAIM = "<http://example.org/myCup> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> <http://example.org/Espresso> ."
TYPE_CONCLUSION = "<http://example.org/myCup> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> <http://example.org/Coffee> ."


def _inputs() -> sr.ReviewInputs:
    candidate = build_export(
        corpus_id="ontology_corpus:t",
        snapshot_id="ontology_snapshot:candidate",
        scope=["notebook:a"],
        mapping_version="racn-mapping-1",
        shapes_version="racn-shapes-1",
        candidate={
            "ontology_assertion": [
                {
                    "key": "ontology_assertion:a",
                    "subject": "urn:racn:C",
                    "predicate": "urn:racn:p",
                    "object_literal": "150",
                    "review_state": "approved",
                }
            ]
        },
        include_base=False,
    )
    return sr.ReviewInputs(
        candidate_snapshot="ontology_snapshot:candidate",
        active_snapshot="ontology_snapshot:active",
        candidate_export=candidate,
        active_export=candidate,
        scope=("notebook:a",),
        scope_sha256=sha256_text('["notebook:a"]'),
        active_record_digest="b" * 64,
        candidate_record_digest="c" * 64,
    )


# --------------------------------------------------------------------------
# Closures


def test_a_removed_conclusion_is_detected_even_when_nothing_is_added() -> None:
    active = sr.parse_closure(f"{INSTANCE}\n{TYPE_AXIOM}\n{TYPE_CONCLUSION}\n")
    candidate = sr.parse_closure(f"{INSTANCE}\n{TYPE_AXIOM}\n")
    comparison = sr.compare_closures(active, candidate)
    assert comparison["comparable"] is True
    assert comparison["state"] == "removed_only"
    assert comparison["removed"] == [TYPE_CONCLUSION.rstrip(" .")]
    assert comparison["added_count"] == 0


def test_an_added_domain_axiom_adds_a_conclusion_about_an_unchanged_instance() -> None:
    base = sr.parse_closure(f"{INSTANCE}\n")
    with_domain = sr.parse_closure(
        f"{INSTANCE}\n{EXPERIMENT_DOMAIN}\n"
        "<http://example.org/myCup> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> "
        "<http://example.org/Person> .\n"
    )
    comparison = sr.compare_closures(base, with_domain)
    assert comparison["state"] == "added_only"
    # The axiom itself is part of what the candidate adds, and so is the
    # conclusion it draws about an instance record that did not change.
    assert comparison["added"] == [
        EXPERIMENT_DOMAIN.rstrip(" ."),
        "<http://example.org/myCup> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> "
        "<http://example.org/Person>",
    ]


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n", "not_ntriples"),
        ("_:b1 <urn:p> <urn:o> .\n", "blank_nodes_or_collections"),
        ("<urn:s> <urn:p> <urn:o>\n", "unparseable_statement"),
        ("<urn:s> <urn:p> .\n", "unparseable_statement"),
    ],
)
def test_a_closure_it_cannot_read_is_undecidable_not_empty(
    content: str, reason: str
) -> None:
    parsed = sr.parse_closure(content)
    assert parsed.undecidable == reason
    comparison = sr.compare_closures(parsed, sr.parse_closure(INSTANCE))
    assert comparison["comparable"] is False
    assert comparison["reason"] == reason


def test_an_unknown_vocabulary_is_not_compared_as_identical() -> None:
    unknown = sr.parse_closure("<urn:x:s> <urn:x:p> <urn:x:o> .\n")
    comparison = sr.compare_closures(unknown, unknown)
    assert comparison["comparable"] is False
    assert comparison["reason"] == "unknown_vocabulary"


def test_typed_and_language_literals_are_kept_whole() -> None:
    parsed = sr.parse_closure(
        '<urn:s> <urn:p> "150"^^<http://www.w3.org/2001/XMLSchema#integer> .\n'
        '<urn:s> <urn:p> "a b"@en .\n'
        '<urn:s> <urn:p> "esc \\" quote" .\n'
    )
    assert parsed.undecidable is None
    assert len(parsed.triples) == 3
    assert parsed.triples.__contains__(
        (
            "<urn:s>",
            "<urn:p>",
            '"150"^^<http://www.w3.org/2001/XMLSchema#integer>',
        )
    )


# --------------------------------------------------------------------------
# Batches


def test_every_review_batch_loads_only_its_own_controlled_files() -> None:
    commands = sr.review_commands()
    paths = {
        argument
        for command in commands
        for argument in command.args
        if argument.endswith(".ttl")
    }
    assert paths == {
        "base.ttl",
        "candidate.ttl",
        "shapes.ttl",
        "schema.ttl",
        "active-schema.ttl",
        "base-closure.ttl",
        "candidate-closure.ttl",
    }
    # Each reasoning run loads its own snapshot's axioms, never the other
    # snapshot's: a changed TBox has to show up as a changed conclusion.
    loads = [
        command.args
        for command in commands
        if command.command == "load" and len(command.args) > 1
    ]
    assert loads == [("base.ttl", "active-schema.ttl"), ("candidate.ttl", "schema.ttl")]
    assert sr.REQUIRED_CHECKS == (
        "plan",
        "shacl",
        "base_reasoning",
        "candidate_reasoning",
        "closure_comparison",
    )
    # Each store is loaded before it reasons, and every reason run pins the
    # same profile: a comparison of two closures from two profiles would mean
    # nothing.
    profiles = [
        command.args[command.args.index("--profile") + 1]
        for command in commands
        if command.command == "reason"
    ]
    assert profiles == [sr.PROFILE, sr.PROFILE]


# --------------------------------------------------------------------------
# A stored review document


def test_a_review_binds_its_snapshot_ids_digests_versions_tool_and_profile() -> None:
    inputs = _inputs()
    binding = sr.review_binding(
        inputs, tool_version="2.1.0", tool_sha256="d" * 64, profile=sr.PROFILE
    )
    assert binding["active_snapshot"] == "ontology_snapshot:active"
    assert binding["candidate_snapshot"] == "ontology_snapshot:candidate"
    assert binding["candidate_documents"] == inputs.candidate_export.digests | {
        "schema.ttl": inputs.candidate_export.digests["schema.ttl"]
    }
    assert binding["shapes_version"] == "racn-shapes-1"
    assert binding["mapping_version"] == "racn-mapping-1"
    assert binding["tool_sha256"] == "d" * 64
    assert binding["profile"] == sr.PROFILE


def test_a_changed_export_digest_or_tool_changes_the_binding_identity() -> None:
    inputs = _inputs()
    approved = sr.review_binding(
        inputs, tool_version="2.1.0", tool_sha256="d" * 64, profile=sr.PROFILE
    )
    same = sr.review_binding(
        inputs, tool_version="2.1.0", tool_sha256="d" * 64, profile=sr.PROFILE
    )
    assert sr.binding_mismatches(approved, same) == []

    other_tool = sr.review_binding(
        inputs, tool_version="2.1.1", tool_sha256="e" * 64, profile=sr.PROFILE
    )
    assert "tool_sha256" in sr.binding_mismatches(approved, other_tool)

    changed_snapshot = sr.ReviewInputs(
        candidate_snapshot="ontology_snapshot:candidate",
        active_snapshot="ontology_snapshot:other-active",
        candidate_export=inputs.candidate_export,
        active_export=inputs.active_export,
        scope=inputs.scope,
        scope_sha256=inputs.scope_sha256,
        active_record_digest=inputs.active_record_digest,
        candidate_record_digest=inputs.candidate_record_digest,
    )
    moved = sr.review_binding(
        changed_snapshot, tool_version="2.1.0", tool_sha256="d" * 64, profile=sr.PROFILE
    )
    assert "active_snapshot" in sr.binding_mismatches(approved, moved)


def test_an_unavailable_verifier_never_produces_an_approvable_review() -> None:
    inputs = _inputs()
    review = sr.unavailable_review(inputs, "the pinned verifier is missing")
    assert review.gate_problems()
    assert review.required_checks_passed is False
    assert review.conforms is False
    assert review.document["requires_acknowledgement"] is True
