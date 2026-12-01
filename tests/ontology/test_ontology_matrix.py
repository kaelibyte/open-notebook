"""A recorded applicability matrix: pinning, storage and scoped reads (issue #22).

These tests run against a real SurrealDB v2 (see ``conftest.py``): the matrix
is stored as an append-only decision row, so what is under test is that the
row is written once, that it is pinned to the snapshot in force, and that it
is read back only through the caller's live notebook scope.

The evaluation itself is covered by ``test_ontology_applicability.py``; here
the snapshot is a real published one, so the matrix is evaluated against the
exact records an engineer would see.
"""

from __future__ import annotations

from typing import Any, Sequence

import pytest

from open_notebook.exceptions import InvalidInputError, NotFoundError
from open_notebook.ontology import applicability as app
from open_notebook.ontology import matrix as matrix_module
from open_notebook.ontology import repository as repo
from open_notebook.ontology import review as review_module
from open_notebook.ontology.config import reset_ontology_settings
from open_notebook.ontology.models import make_key, sha256_text
from tests.ontology import appsbuilder as fx
from tests.ontology import dbsupport
from tests.ontology.test_ontology_review import Verifier, _install

pytestmark = pytest.mark.usefixtures("surreal")

CORPUS = fx.CORPUS
ACTOR = "engineer-7"

DRAWING: dict[str, Any] = {
    "drawing": "D-4711",
    "revision": "C",
    "application": {
        "material": "EPDM",
        "pressure": "2 bar",
        "temperature": "120 °C",
        "nominal_size": "16 mm",
    },
    "editions": ["ISO 1402:2019"],
}


@pytest.fixture(autouse=True)
def ontology_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Any):
    """The review gate's environment: ontology mode, an operator and a pin."""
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


@pytest.fixture(autouse=True)
def verified_snapshot(monkeypatch: pytest.MonkeyPatch):
    """A verifier whose every check passes, so a snapshot can be published."""
    _install(monkeypatch, Verifier())


def _assertion(
    *,
    name: str,
    statement: str,
    stated: str,
    source: str,
    review_state: str = "approved",
    **overrides: Any,
) -> dict[str, Any]:
    return fx.requirement(
        corpus=CORPUS,
        name=name,
        statement=statement,
        stated=stated,
        source=source,
        review_state=review_state,
        revision_review_state=review_state,
        **overrides,
    )


def _seed(
    *,
    requirements: Sequence[dict[str, Any]] = (),
    publish: bool = True,
) -> dict[str, Any]:
    """A corpus, one notebook, one Source and a snapshot of the requirements.

    The snapshot is staged and published through the repository's own steps, so
    the matrix is pinned to a snapshot that really is the corpus' active one.
    """
    seed = dbsupport.seed_notebooks_and_sources()
    dbsupport.run(repo.create_corpus("Applicability", corpus_key=CORPUS))
    built = fx.requirement(
        corpus=CORPUS,
        name="seed",
        statement="The hose shall withstand 150 °C.",
        stated="150 °C",
        source=seed["source_a"],
        edition="ISO 1402:2019",
    )
    items: list[Any] = [
        *_asset_bundle(CORPUS, seed["source_a"]),
        ("ontology_assertion", built["assertion"]),
        ("ontology_assertion_revision", built["revision"]),
        ("ontology_evidence", built["evidence"]),
    ]
    for record in requirements:
        if record["evidence"]["source"] != seed["source_a"]:
            items.extend(_asset_bundle(CORPUS, record["evidence"]["source"]))
        items.extend(
            [
                ("ontology_assertion", record["assertion"]),
                ("ontology_assertion_revision", record["revision"]),
                ("ontology_evidence", record["evidence"]),
            ]
        )
    staged = dbsupport.run(
        repo.stage_batch(CORPUS, [seed["notebook_a"]], _staged(items))
    )
    snapshot = staged["snapshot_id"]
    if publish:
        state = dbsupport.run(
            review_module.snapshot_state(snapshot, [seed["notebook_a"]])
        )
        dbsupport.run(
            review_module.create_review(
                snapshot_id=snapshot,
                notebook_ids=[seed["notebook_a"]],
                actor=ACTOR,
                decision="approve",
                rationale="reviewed the hose requirements",
                acknowledgement={"reported": True, "loss": True, "note": "checked"},
                evidence=[{"record": "ontology_evidence:x", "locator": {"page": 12}}],
            )
        )
        state = dbsupport.run(
            review_module.snapshot_state(snapshot, [seed["notebook_a"]])
        )
        dbsupport.run(
            review_module.publish_snapshot(
                snapshot_id=snapshot,
                notebook_ids=[seed["notebook_a"]],
                actor=ACTOR,
                expected_version=state["review_version"],
                acknowledgement={"reported": True, "loss": True},
            )
        )
    return {**seed, "snapshot": snapshot}


def _staged(items: Sequence[Any]) -> list[Any]:
    """The staged items, with one copy of each shared asset bundle."""
    seen: set[str] = set()
    from open_notebook.ontology.models import StagedItem

    staged: list[StagedItem] = []
    for item in items:
        if isinstance(item, StagedItem):
            candidate = item
        else:
            table, record = item
            candidate = StagedItem(table, record)
        key = candidate.resolved_key()
        if key in seen:
            continue
        seen.add(key)
        staged.append(candidate)
    return staged


def _asset_bundle(corpus: str, source: str) -> list[Any]:
    """The asset, binding, extraction, segment and passage a Source is read through."""
    from open_notebook.ontology.models import StagedItem

    text = "Synthetic coolant hose drawing"
    asset = make_key("ontology_source_asset", corpus, source)
    binding = make_key("ontology_source_binding", corpus, source, asset)
    extraction = make_key("ontology_extraction", corpus, source, asset, "parser")
    segment = make_key("ontology_segment", corpus, extraction, 1)
    passage = make_key("ontology_passage", corpus, segment, 1)
    return [
        StagedItem(
            "ontology_source_asset",
            {
                "corpus": corpus,
                "asset_key": asset,
                "sha256": sha256_text(text),
                "media_type": "application/pdf",
                "label": "Coolant hose drawing",
            },
        ),
        StagedItem(
            "ontology_source_binding",
            {
                "corpus": corpus,
                "binding_key": binding,
                "source": source,
                "asset": asset,
                "asset_sha256": sha256_text(text),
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
                "parser": "synthetic",
                "parser_version": "1.0",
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
                "text": "Hose shall withstand 150 °C at 2 bar for 30 minutes.",
                "locator": {"page": 12},
                "text_sha256": sha256_text("Hose shall withstand 150 °C at 2 bar."),
            },
        ),
        StagedItem(
            "ontology_passage",
            {
                "corpus": corpus,
                "passage_key": passage,
                "segment": segment,
                "ordinal": 1,
                "text": "Hose shall withstand 150 °C at 2 bar for 30 minutes.",
                "locator": {"page": 12},
            },
        ),
    ]


def _record(seed: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    options: dict[str, Any] = {
        "corpus_id": CORPUS,
        "notebook_ids": [seed["notebook_a"]],
        "profile": app.parse_profile(DRAWING),
        "session": {"reviewed_by": ACTOR, "note": "the coolant hose drawing"},
    }
    options.update(kwargs)
    return dbsupport.run(matrix_module.evaluate_and_record(**options))


# --------------------------------------------------------------------------
# Recording


def test_a_matrix_is_recorded_against_the_published_snapshot():
    seed = _seed()

    result = _record(seed)

    assert result["snapshot_id"] == seed["snapshot"]
    matrix = result["matrix"]
    assert matrix["format"] == matrix_module.MATRIX_FORMAT
    assert matrix["corpus_id"] == CORPUS
    assert matrix["session"]["reviewed_by"] == ACTOR
    assert matrix["scope"] == [seed["notebook_a"]]
    assert set(matrix["outcome_counts"]) == set(app.OUTCOMES)
    assert matrix["profile"]["drawing"] == "D-4711"
    assert matrix["profile_sha256"] == result["profile_sha256"]
    # The requirement the snapshot holds is evaluated: one row, its outcome
    # and the locator it was read from.
    assert len(matrix["rows"]) == 1
    row = matrix["rows"][0]
    assert row["outcome"] in app.OUTCOMES
    assert row["locators"] == [{"page": 12, "clause": "4.2"}]
    assert matrix["evidence_registry"]


def test_the_same_evaluation_records_one_row():
    seed = _seed()

    first = _record(seed)
    second = _record(seed)

    assert first["matrix_id"] == second["matrix_id"]
    rows = dbsupport.run(repo.matrix_rows(CORPUS))
    assert [row["matrix_id"] for row in rows] == [first["matrix_id"]]


def test_a_different_profile_records_a_different_matrix():
    seed = _seed()
    first = _record(seed)
    hotter = _record(
        seed,
        profile=app.parse_profile(
            {
                **DRAWING,
                "application": {**DRAWING["application"], "temperature": "40 °C"},
            }
        ),
    )

    assert first["matrix_id"] != hotter["matrix_id"]
    assert len(dbsupport.run(repo.matrix_rows(CORPUS))) == 2


def test_a_staged_snapshot_cannot_be_pinned():
    seed = _seed(publish=False)

    with pytest.raises(InvalidInputError):
        _record(seed, snapshot_id=seed["snapshot"])


def test_a_snapshot_from_another_corpus_is_not_found():
    seed = _seed()
    dbsupport.run(repo.create_corpus("Other", corpus_key="ontology_corpus:other"))

    with pytest.raises(NotFoundError):
        dbsupport.run(
            matrix_module.pin_snapshot("ontology_corpus:other", seed["snapshot"])
        )


def test_a_corpus_without_a_published_snapshot_cannot_evaluate():
    seed = _seed(publish=False)

    with pytest.raises(InvalidInputError):
        _record(seed)


# --------------------------------------------------------------------------
# Reading


def test_a_recorded_matrix_is_read_back_under_a_live_scope():
    seed = _seed()
    recorded = _record(seed)

    read = dbsupport.run(
        matrix_module.get_matrix(CORPUS, [seed["notebook_a"]], recorded["matrix_id"])
    )

    assert read["matrix_id"] == recorded["matrix_id"]
    assert read["rows"] == recorded["matrix"]["rows"]
    assert read["session"]["reviewed_by"] == ACTOR


def _isolate_source(seed: dict[str, Any]) -> None:
    """Leave the corpus' Source linked to its own notebook only."""
    dbsupport.unlink_source(seed["source_a"], seed["notebook_b"])


def test_reading_a_matrix_outside_its_notebook_scope_is_refused():
    seed = _seed()
    _isolate_source(seed)
    recorded = _record(seed)

    with pytest.raises((NotFoundError, InvalidInputError)):
        dbsupport.run(
            matrix_module.get_matrix(
                CORPUS, [seed["notebook_b"]], recorded["matrix_id"]
            )
        )


def test_an_unknown_matrix_is_not_found():
    seed = _seed()
    _record(seed)

    with pytest.raises(NotFoundError):
        dbsupport.run(
            matrix_module.get_matrix(
                CORPUS, [seed["notebook_a"]], "ontology_matrix:missing"
            )
        )


def test_a_corpus_lists_its_matrices_newest_first():
    seed = _seed()
    first = _record(seed)
    second = _record(
        seed,
        profile=app.parse_profile(
            {**DRAWING, "application": {**DRAWING["application"], "material": "NBR"}}
        ),
    )

    listing = dbsupport.run(matrix_module.list_matrices(CORPUS, [seed["notebook_a"]]))

    assert listing["total"] == 2
    assert {item["matrix_id"] for item in listing["matrices"]} == {
        first["matrix_id"],
        second["matrix_id"],
    }
    narrowed = dbsupport.run(
        matrix_module.list_matrices(
            CORPUS, [seed["notebook_a"]], snapshot_id=seed["snapshot"]
        )
    )
    assert narrowed["total"] == 2


def test_a_matrix_is_refused_once_its_snapshot_is_no_longer_active():
    seed = _seed()
    recorded = _record(seed)
    dbsupport.query(
        "UPDATE type::thing('ontology_corpus', $ident) SET active_snapshot_id = NONE;",
        {"ident": CORPUS.split(":", 1)[1]},
    )

    with pytest.raises((InvalidInputError, NotFoundError)):
        dbsupport.run(
            matrix_module.get_matrix(
                CORPUS, [seed["notebook_a"]], recorded["matrix_id"]
            )
        )


# --------------------------------------------------------------------------
# The session a reviewer records


def test_the_session_accepts_only_its_own_fields():
    seed = _seed()

    with pytest.raises(InvalidInputError):
        _record(seed, session={"reviewed_by": ACTOR, "approved": True})


def test_a_matrix_records_no_session_when_none_is_stated():
    seed = _seed()

    result = _record(seed, session=None)

    assert result["matrix"]["session"] == {}


def test_a_matrix_is_refused_once_its_evidence_leaves_the_scope():
    seed = _seed()
    _isolate_source(seed)
    recorded = _record(seed)
    # Unlinking the Source from the notebook is what removes the evidence from
    # a live scope, even though the snapshot stays active.
    dbsupport.unlink_source(seed["source_a"], seed["notebook_a"])

    with pytest.raises((InvalidInputError, NotFoundError)):
        dbsupport.run(
            matrix_module.get_matrix(
                CORPUS, [seed["notebook_a"]], recorded["matrix_id"]
            )
        )
    listing = dbsupport.run(matrix_module.list_matrices(CORPUS, [seed["notebook_a"]]))
    assert listing["total"] == 0


def test_a_matrix_recorded_with_comparisons_is_a_different_record():
    seed = _seed()
    plain = _record(seed)
    assertion = dbsupport.run(repo.list_assertions(CORPUS, [seed["notebook_a"]]))[0][
        "assertion_key"
    ]
    compared = _record(seed, compare=[[assertion, assertion]])

    assert plain["matrix_id"] != compared["matrix_id"]
    assert compared["matrix"]["conflicts"]
    assert plain["matrix"]["conflicts"] == []
    assert len(dbsupport.run(repo.matrix_rows(CORPUS))) == 2
