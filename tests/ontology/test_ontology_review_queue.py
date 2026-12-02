"""The stale-review check against a real staged snapshot (issue #24).

A review is decided against the review version the reviewer read, with an
optimistic compare-and-set. The operator queue asks the API whether it may
review *before* it shows the review controls, and that question has two
answers: the version it read is still current, or it already moved because
somebody else decided first. The second answer is a ``409``, and it must not
write anything — a reviewer who is turned away has not reviewed anything.

These tests run against a real SurrealDB v2 (see ``conftest.py``), because what
is under test is the snapshot's own version counter moving under a reviewer.
"""

from __future__ import annotations

from typing import Any

import pytest

from open_notebook.ontology import repository as repo
from open_notebook.ontology import review as review_module
from open_notebook.ontology.config import reset_ontology_settings
from tests.ontology import dbsupport
from tests.ontology import reviews as fx

pytestmark = pytest.mark.usefixtures("surreal")

ACTOR = "engineer-7"


@pytest.fixture(autouse=True)
def ontology_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Any):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_ID", ACTOR)
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN", "token")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION", "2.1.0")
    monkeypatch.setenv(
        "OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SCRATCH_ROOT", str(tmp_path / "runs")
    )
    reset_ontology_settings()
    yield
    reset_ontology_settings()


def _seed() -> dict[str, str]:
    """A staged snapshot of one notebook with the default claims."""
    seed = dbsupport.seed_notebooks_and_sources()
    dbsupport.run(repo.create_corpus("Review queue", corpus_key=fx.CORPUS))
    built = fx.build_snapshot(
        fx.CORPUS,
        source=seed["source_a"],
    )
    items = list(built.items)
    staged = dbsupport.run(
        repo.stage_batch(
            fx.CORPUS,
            [seed["notebook_a"]],
            items,
            expected_item_count=len(items),
        )
    )
    return {**seed, "snapshot": staged["snapshot_id"]}


def _preflight(seed: dict[str, str], expected_version: int | None) -> dict[str, Any]:
    return dbsupport.run(
        review_module.review_preflight(
            seed["snapshot"],
            [seed["notebook_a"]],
            expected_version=expected_version,
        )
    )


def _records(table: str) -> int:
    rows = dbsupport.query(f"SELECT count() AS count FROM {table} GROUP ALL;")
    if not rows:
        return 0
    return int(rows[0]["count"]) if isinstance(rows, list) else int(rows["count"])


def test_the_check_names_the_version_the_queue_is_about():
    seed = _seed()

    state = _preflight(seed, None)

    assert state["expected_review_version"] == 0
    assert state["review_version"] == 0
    assert state["snapshot_id"] == seed["snapshot"]
    assert state["status"] == "staged"
    # The gates a reviewer must clear are named, not implied.
    assert "policy_verifier_version" not in state["gates"]
    assert isinstance(state["gates"], list)


def test_a_version_the_queue_did_not_name_is_answered_as_current():
    seed = _seed()
    state = _preflight(seed, None)

    # The first call is a plain state read, so a queue can start from it.
    fresh = _preflight(seed, state["expected_review_version"])

    assert fresh["expected_review_version"] == state["expected_review_version"]


def test_a_version_that_moved_is_a_stale_review_and_writes_nothing():
    seed = _seed()
    reviews_before = _records("ontology_snapshot_review")
    bundles_before = _records("ontology_verification_bundle")

    with pytest.raises(repo.PublishConflict) as raised:
        _preflight(seed, expected_version=5)

    assert raised.value.kind == "review_stale"
    assert raised.value.snapshot_id == seed["snapshot"]
    assert _records("ontology_snapshot_review") == reviews_before
    assert _records("ontology_verification_bundle") == bundles_before


def test_a_moved_version_is_stale_right_after_another_decision():
    seed = _seed()
    read = _preflight(seed, expected_version=0)
    # Somebody else records a decision at the version this reviewer read.
    dbsupport.query(
        "UPDATE type::thing($table, $ident) SET review_version = 1;",
        {
            "table": seed["snapshot"].split(":", 1)[0],
            "ident": seed["snapshot"].split(":", 1)[1],
        },
    )

    with pytest.raises(repo.PublishConflict) as raised:
        _preflight(seed, expected_version=read["expected_review_version"])

    assert raised.value.kind == "review_stale"
    assert "review version 1" in str(raised.value)


def test_the_check_reports_that_a_snapshot_is_not_staged():
    seed = _seed()
    dbsupport.run(
        review_module.review_preflight(seed["snapshot"], [seed["notebook_a"]])
    )
    dbsupport.query(
        "UPDATE type::thing($table, $ident) SET status = 'failed';",
        {
            "table": seed["snapshot"].split(":", 1)[0],
            "ident": seed["snapshot"].split(":", 1)[1],
        },
    )

    state = _preflight(seed, None)

    assert state["can_review"] is False
    assert "snapshot_not_staged" in state["gates"]
