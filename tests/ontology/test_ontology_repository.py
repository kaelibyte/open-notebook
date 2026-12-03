"""RACN ontology repository, schema and publish transactions (issue #18).

These tests run against a real SurrealDB v2 (see ``conftest.py``): the schema,
the transaction semantics and the record links are the behaviour under test,
and a mock would not exercise them.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from open_notebook.exceptions import InvalidInputError, NotFoundError
from open_notebook.ontology import repository as repo
from open_notebook.ontology.models import StagedItem, make_key
from tests.ontology import dbsupport
from tests.ontology.fixtures import build_corpus_items, digest

pytestmark = pytest.mark.usefixtures("surreal")

CORPUS = "ontology_corpus:syntheticcoolanthose"


def _count(table: str, where: str | None = None) -> int:
    """Count rows without ORDER BY, which would collapse the result."""
    clause = f" WHERE {where}" if where else ""
    rows = dbsupport.query(f"SELECT count() AS count FROM {table}{clause} GROUP ALL;")
    if not rows:
        return 0
    return int(rows[0]["count"]) if isinstance(rows, list) else int(rows["count"])


def _seed() -> dict[str, str]:
    seed = dbsupport.seed_notebooks_and_sources()
    dbsupport.run(repo.create_corpus("Coolant hose", corpus_key=CORPUS))
    return seed


def _stage(
    seed: dict[str, str],
    *,
    statement: str = "Hose shall withstand 150 degrees",
    review_state: str = "approved",
    snapshot_id: str | None = None,
    parent: str | None = None,
) -> dict[str, Any]:
    items = build_corpus_items(
        CORPUS,
        source=seed["source_a"],
        statement=statement,
        review_state=review_state,
    )
    return dbsupport.run(
        repo.stage_batch(
            CORPUS,
            [seed["notebook_a"]],
            items,
            expected_item_count=len(items),
            snapshot_id=snapshot_id,
            parent_snapshot=parent,
        )
    )


def _publish(seed: dict[str, str], snapshot_id: str, **kwargs: Any):
    options: dict[str, Any] = {
        "notebook_ids": [seed["notebook_a"]],
        "expected_item_count": 8,
        "expected_binding_generation": 0,
    }
    options.update(kwargs)
    return dbsupport.run(repo.publish_snapshot(CORPUS, snapshot_id, **options))


# --------------------------------------------------------------------------
# Schema and scope


def test_batch_is_staged_privately_and_replayed_idempotently() -> None:
    seed = _seed()
    first = _stage(seed)
    assert first["created"] is True
    assert first["status"] == "staged"
    assert first["staged_item_count"] == 8

    snapshot = dbsupport.run(repo.get_snapshot(first["snapshot_id"]))
    assert snapshot["status"] == "staged"
    assert dbsupport.run(repo.get_active_snapshot_id(CORPUS)) is None

    replay = _stage(seed, snapshot_id=first["snapshot_id"])
    assert replay["snapshot_id"] == first["snapshot_id"]
    assert replay["staged_item_count"] == 8
    assert replay["batch_count"] == 2

    assert _count("ontology_snapshot_item") == 8
    assert _count("ontology_assertion") == 1


def test_resolve_scope_requires_an_explicit_live_scope() -> None:
    seed = _seed()
    _stage(seed)

    with pytest.raises(InvalidInputError):
        dbsupport.run(repo.resolve_scope(CORPUS, []))
    with pytest.raises(InvalidInputError):
        dbsupport.run(repo.resolve_scope(CORPUS, None))
    with pytest.raises(InvalidInputError):
        dbsupport.run(repo.resolve_scope(CORPUS, ["not-a-notebook"]))
    with pytest.raises(NotFoundError):
        dbsupport.run(repo.resolve_scope(CORPUS, ["notebook:doesnotexist"]))
    with pytest.raises(NotFoundError):
        dbsupport.run(
            repo.resolve_scope("ontology_corpus:doesnotexist", [seed["notebook_a"]])
        )

    scope = dbsupport.run(repo.resolve_scope(CORPUS, [seed["notebook_a"]]))
    assert scope.sources == [seed["source_a"]]
    assert len(scope.assets) == 1
    assert scope.bindings[0]["notebooks"] == [seed["notebook_a"]]

    other = dbsupport.run(repo.resolve_scope(CORPUS, [seed["notebook_b"]]))
    assert other.sources == []


def test_reads_apply_live_membership_before_traversal() -> None:
    seed = _seed()
    _stage(seed)

    assert len(dbsupport.run(repo.list_assertions(CORPUS, [seed["notebook_a"]]))) == 1
    assert dbsupport.run(repo.list_assertions(CORPUS, [seed["notebook_b"]])) == []

    dbsupport.add_source_to_notebook(seed["source_a"], seed["notebook_b"])
    shared = dbsupport.run(repo.resolve_scope(CORPUS, [seed["notebook_b"]]))
    assert shared.sources == [seed["source_a"]]
    assert len(dbsupport.run(repo.list_assertions(CORPUS, [seed["notebook_b"]]))) == 1

    dbsupport.unlink_source(seed["source_a"], seed["notebook_b"])
    assert dbsupport.run(repo.resolve_scope(CORPUS, [seed["notebook_b"]])).sources == []


# --------------------------------------------------------------------------
# Publication


def test_publish_switches_the_active_snapshot_atomically() -> None:
    seed = _seed()
    staged = _stage(seed)
    result = _publish(seed, staged["snapshot_id"])

    assert result.previous_snapshot_id is None
    assert dbsupport.run(repo.get_active_snapshot_id(CORPUS)) == staged["snapshot_id"]
    snapshot = dbsupport.run(repo.get_snapshot(staged["snapshot_id"]))
    assert snapshot["status"] == "published"

    # A second publish of the same snapshot fails the compare-and-set and
    # leaves the first publication untouched.
    with pytest.raises(repo.PublishConflict) as conflict:
        _publish(seed, staged["snapshot_id"], expected_binding_generation=1)
    assert conflict.value.kind == "generation"
    assert dbsupport.run(repo.get_active_snapshot_id(CORPUS)) == staged["snapshot_id"]


def test_failed_validation_retains_the_previous_active_snapshot() -> None:
    seed = _seed()
    first = _stage(seed)
    _publish(seed, first["snapshot_id"])

    second = _stage(
        seed, statement="Hose shall withstand 175 degrees", parent=first["snapshot_id"]
    )
    with pytest.raises(repo.PublishConflict) as conflict:
        _publish(seed, second["snapshot_id"], expected_item_count=9)
    assert conflict.value.kind == "item_count"
    assert dbsupport.run(repo.get_active_snapshot_id(CORPUS)) == first["snapshot_id"]
    assert dbsupport.run(repo.get_snapshot(second["snapshot_id"]))["status"] == "failed"

    # A failed snapshot cannot be extended or published afterwards.
    with pytest.raises(repo.PublishConflict):
        _stage(seed, snapshot_id=second["snapshot_id"])


def test_concurrent_publishers_produce_one_winner() -> None:
    seed = _seed()
    first = _stage(seed)
    second = _stage(
        seed, statement="Hose shall withstand 175 degrees", parent=first["snapshot_id"]
    )
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def attempt(snapshot_id: str) -> None:
        barrier.wait()
        try:
            # Both callers believe the corpus is still unpublished.
            _publish(seed, snapshot_id, expected_previous_snapshot=None)
        except repo.PublishConflict:
            outcomes.append("conflict")
        else:
            outcomes.append("published")

    threads = [
        threading.Thread(target=attempt, args=(first["snapshot_id"],)),
        threading.Thread(target=attempt, args=(second["snapshot_id"],)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)

    assert sorted(outcomes) == ["conflict", "published"]
    active = dbsupport.run(repo.get_active_snapshot_id(CORPUS))
    assert active in {first["snapshot_id"], second["snapshot_id"]}
    assert _count("ontology_snapshot", "status = 'published'") == 1


# --------------------------------------------------------------------------
# Source deletion and racing jobs


def test_source_deletion_invalidates_bindings_and_blocks_recreation() -> None:
    seed = _seed()
    _stage(seed)
    dbsupport.delete_source(seed["source_a"])

    scope = dbsupport.run(repo.resolve_scope(CORPUS, [seed["notebook_a"]]))
    assert scope.sources == []
    assert dbsupport.run(repo.list_assertions(CORPUS, [seed["notebook_a"]])) == []
    assert dbsupport.run(repo.list_evidence(CORPUS, [seed["notebook_a"]])) == []
    stale = dbsupport.run(repo.stale_evidence(CORPUS, [seed["notebook_a"]]))
    assert len(stale) == 1

    # A worker that finished after the deletion cannot recreate the binding:
    # the deleted source no longer resolves, so the whole batch is rejected.
    with pytest.raises(Exception):
        dbsupport.run(
            repo.stage_batch(
                CORPUS,
                [seed["notebook_a"]],
                build_corpus_items(CORPUS, source=seed["source_a"]),
            )
        )
    assert _count("ontology_source_binding", "status = 'active'") == 0


def test_retained_binding_after_notebook_unlink_keeps_live_access_only() -> None:
    seed = _seed()
    assets = dbsupport.run(
        repo.stage_batch(
            CORPUS,
            [seed["notebook_a"]],
            build_corpus_items(CORPUS, source=seed["source_a"]),
        )
    )
    assert assets["staged_item_count"] == 8

    # Unlink from the selected notebook while the source stays in another.
    dbsupport.add_source_to_notebook(seed["source_a"], seed["notebook_b"])
    dbsupport.unlink_source(seed["source_a"], seed["notebook_a"])

    assert dbsupport.run(repo.list_assertions(CORPUS, [seed["notebook_a"]])) == []
    assert len(dbsupport.run(repo.list_assertions(CORPUS, [seed["notebook_b"]]))) == 1


def test_binding_generation_advances_on_deletion() -> None:
    seed = _seed()
    _stage(seed)
    assert dbsupport.run(repo.get_binding_generation(CORPUS)) == 0
    dbsupport.delete_source(seed["source_a"])
    assert dbsupport.run(repo.get_binding_generation(CORPUS)) == 1


# --------------------------------------------------------------------------
# Validation


def test_staging_rejects_items_outside_the_corpus_and_malformed_keys() -> None:
    seed = _seed()
    items = build_corpus_items(CORPUS, source=seed["source_a"])
    with pytest.raises(NotFoundError):
        dbsupport.run(
            repo.stage_batch("ontology_corpus:other", [seed["notebook_a"]], items)
        )
    with pytest.raises(InvalidInputError):
        dbsupport.run(
            repo.stage_batch(
                CORPUS,
                [seed["notebook_a"]],
                [
                    StagedItem(
                        "ontology_assertion",
                        {
                            "corpus": CORPUS,
                            "assertion_key": "not a record id",
                            "subject": "urn:x",
                            "predicate": "urn:y",
                            "object_literal": "z",
                            "knowledge_type": "requirement",
                        },
                    )
                ],
            )
        )


def test_deterministic_keys_are_stable_for_replay() -> None:
    key = make_key("ontology_assertion", "ontology_corpus:c1", "requirement-1")
    assert key == make_key("ontology_assertion", "ontology_corpus:c1", "requirement-1")
    assert key.startswith("ontology_assertion:")
    assert "-" not in key
    assert digest("x") == digest("x")


# --------------------------------------------------------------------------
# Record immutability, scope and batch counting


def test_changed_record_lands_in_a_new_snapshot_copy() -> None:
    """A later snapshot must not rewrite the records an earlier one published."""
    seed = _seed()
    first = _stage(seed)
    _publish(seed, first["snapshot_id"])
    before = dbsupport.run(
        repo.read_snapshot_items(first["snapshot_id"], [seed["notebook_a"]])
    )

    second = _stage(
        seed, statement="Hose shall withstand 175 degrees", parent=first["snapshot_id"]
    )
    after = dbsupport.run(
        repo.read_snapshot_items(first["snapshot_id"], [seed["notebook_a"]])
    )
    candidate = dbsupport.run(
        repo.read_snapshot_items(second["snapshot_id"], [seed["notebook_a"]])
    )

    # The published snapshot reads back exactly what it read back before.
    assert before == after
    assert second["snapshot_id"] != first["snapshot_id"]
    statements = {
        row.get("key"): row.get("object_literal")
        for row in candidate["ontology_assertion"]
    }
    assert "Hose shall withstand 175 degrees" in statements.values()


def test_scope_excludes_another_corpus_with_the_same_notebook() -> None:
    seed = _seed()
    _stage(seed)
    other = "ontology_corpus:othercorpus"
    dbsupport.run(repo.create_corpus("Other", corpus_key=other))
    other_items = build_corpus_items(
        other, source=seed["source_a"], statement="Other corpus requirement"
    )
    dbsupport.run(
        repo.stage_batch(
            other,
            [seed["notebook_a"]],
            other_items,
            expected_item_count=len(other_items),
        )
    )

    ours = dbsupport.run(repo.list_assertions(CORPUS, [seed["notebook_a"]]))
    theirs = dbsupport.run(repo.list_assertions(other, [seed["notebook_a"]]))
    assert len(ours) == 1
    assert len(theirs) == 1
    assert {row["key"] for row in ours}.isdisjoint({row["key"] for row in theirs})


def test_evidence_membership_follows_its_source_links() -> None:
    """Evidence has no source column; it must still resolve to its source."""
    seed = _seed()
    _stage(seed)
    dbsupport.add_source_to_notebook(seed["source_a"], seed["notebook_b"])

    assert len(dbsupport.run(repo.list_evidence(CORPUS, [seed["notebook_a"]]))) == 1
    dbsupport.unlink_source(seed["source_a"], seed["notebook_a"])
    assert dbsupport.run(repo.list_evidence(CORPUS, [seed["notebook_a"]])) == []


def test_staged_counter_sums_every_batch() -> None:
    seed = _seed()
    first = _stage(seed)
    # A different statement keeps the assertion and revision distinct from
    # the first batch; the asset and binding are shared by design.
    second_items = build_corpus_items(
        CORPUS, source=seed["source_a"], statement="Hose shall withstand 175 degrees"
    )
    second = dbsupport.run(
        repo.stage_batch(
            CORPUS,
            [seed["notebook_a"]],
            second_items,
            snapshot_id=first["snapshot_id"],
            batch_index=2,
        )
    )
    # Every distinct record of both batches is counted, not only the last one:
    # the asset and the binding are shared, so three records are new.
    total = _count("ontology_snapshot_item")
    assert total > len(second_items)
    assert second["staged_item_count"] == total


def test_publish_is_rejected_after_a_binding_invalidation() -> None:
    """The generation is re-checked inside the publishing transaction."""
    seed = _seed()
    staged = _stage(seed)
    dbsupport.add_source_to_notebook(seed["source_a"], seed["notebook_b"])
    dbsupport.run(repo.bump_binding_generation(CORPUS))

    with pytest.raises(repo.PublishConflict) as conflict:
        _publish(seed, staged["snapshot_id"], expected_binding_generation=0)
    assert conflict.value.kind == "generation"
    assert dbsupport.run(repo.get_active_snapshot_id(CORPUS)) is None


def test_the_snapshot_listing_counts_every_item() -> None:
    """A publish compares the listing's count with the staged one."""
    seed = _seed()
    staged = _stage(seed)
    counts = dbsupport.run(repo.snapshot_item_counts(staged["snapshot_id"]))
    listed = dbsupport.query(
        "SELECT count() AS count FROM ontology_snapshot_item WHERE snapshot = "
        f"type::thing('ontology_snapshot', '{staged['snapshot_id'].split(':', 1)[1]}') "
        "GROUP ALL;"
    )
    expected = (
        int(listed[0]["count"]) if isinstance(listed, list) else int(listed["count"])
    )
    # Reading each item back whole must find them all: an empty listing would
    # make every publish look like it lost its items.
    assert sum(counts.values()) == expected > 0


def test_a_name_keyed_field_is_stored_as_text() -> None:
    """``snapshot_key`` is text in the schema, not a record link."""
    seed = _seed()
    staged = _stage(seed)
    rows = dbsupport.query(
        "SELECT snapshot_key FROM ontology_snapshot WHERE key = "
        f"'{staged['snapshot_id']}';"
    )
    row = rows[0] if isinstance(rows, list) else rows
    assert row["snapshot_key"] == staged["snapshot_id"]


def test_a_publication_points_at_its_review_as_a_record() -> None:
    """A decision row's links are written as the records they name."""
    decision = repo._decision_record(
        "ontology_snapshot_publication",
        {
            "corpus": CORPUS,
            "review": "ontology_snapshot_review:abc",
            "snapshot": "ontology_snapshot:s1",
            "snapshot_key": "ontology_snapshot:s1",
            "previous_snapshot": "ontology_snapshot:s0",
            "binding": {"format": "racn-publication-row/1"},
        },
        structured=True,
    )
    statement = repo._write_statement(
        "ontology_snapshot_publication",
        {**decision, "key": "ontology_snapshot_publication:k"},
        0,
    )
    assert 'review: type::thing("ontology_snapshot_review", "abc")' in statement
    assert 'previous_snapshot: type::thing("ontology_snapshot", "s0")' in statement
    # The name-keyed copy stays the text it is.
    assert 'snapshot_key: "ontology_snapshot:s1"' in statement


def test_a_decision_payload_is_kept_in_the_shape_its_schema_declares() -> None:
    """A review keeps its nested payloads as objects; a finding stays text."""
    record = repo._decision_record(
        "ontology_snapshot_review",
        {
            "binding": {"format": "racn-review-binding/1"},
            "evidence": '{"format": "racn-review-row/1"}',
            "findings": [{"kind": "semantic_review_unavailable"}],
        },
        structured=True,
    )
    assert record["binding"] == {"format": "racn-review-binding/1"}
    assert record["evidence"] == {"format": "racn-review-row/1"}
    assert isinstance(record["findings"], str)


def test_a_verifier_load_may_name_more_than_one_document() -> None:
    """The semantic review loads a snapshot's data with its own schema."""
    from open_notebook.ontology import verifier

    normalized = verifier._normalize_commands(
        [{"command": "load", "args": ["candidate.ttl", "schema.ttl"]}]
    )
    assert normalized[0]["args"] == ["candidate.ttl", "schema.ttl"]
    with pytest.raises(Exception):
        verifier._normalize_commands([{"command": "load", "args": []}])


def test_corpora_are_listed_by_the_key_a_reader_types() -> None:
    """The picker is built from the deployment's own corpus keys."""
    _seed()
    dbsupport.run(repo.create_corpus(None, corpus_key="ontology_corpus:second"))

    listed = dbsupport.run(repo.list_corpora())
    corpora = listed["corpora"]

    keys = [item["corpus_id"] for item in corpora]
    assert CORPUS in keys
    assert "ontology_corpus:second" in keys
    labelled = next(item for item in corpora if item["corpus_id"] == CORPUS)
    assert labelled["label"] == "Coolant hose"
    unlabelled = next(
        item for item in corpora if item["corpus_id"] == "ontology_corpus:second"
    )
    assert unlabelled["label"] is None


def test_the_corpus_list_takes_a_page() -> None:
    _seed()

    with pytest.raises(InvalidInputError):
        dbsupport.run(repo.list_corpora(limit=0))
    with pytest.raises(InvalidInputError):
        dbsupport.run(repo.list_corpora(offset=-1))


def test_every_corpus_is_reachable_through_the_pages() -> None:
    """A deployment with more corpora than one page still offers all of them."""
    _seed()
    for index in range(4):
        dbsupport.run(
            repo.create_corpus(None, corpus_key=f"ontology_corpus:page{index}")
        )

    seen: list[str] = []
    offset = 0
    while True:
        page = dbsupport.run(repo.list_corpora(limit=2, offset=offset))
        seen.extend(item["corpus_id"] for item in page["corpora"])
        if not page["has_more"]:
            assert page["next_offset"] is None
            break
        offset = page["next_offset"]

    assert len(seen) == len(set(seen))
    assert "ontology_corpus:page0" in seen
    assert "ontology_corpus:page3" in seen
    assert CORPUS in seen
