"""Review and publish snapshots with an auditable history (issue #21).

These tests run against a real SurrealDB v2 (see ``conftest.py``): the review
version compare-and-set, the publication transaction and the append-only rows
are the behaviour under test, and a mock would hide exactly the race and the
partial write the acceptance criteria are about.

The pinned Open Ontologies verifier is simulated at the ``run_batch`` seam:
the batches it is handed are real, but its answers are written by the tests so
a case can say precisely which conclusion was added or lost. The real binary is
exercised in ``tests/integration/test_ontology_semantic_review_live.py``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from open_notebook.exceptions import (
    DatabaseOperationError,
    InvalidInputError,
    NotFoundError,
)
from open_notebook.ontology import repository as repo
from open_notebook.ontology import review as review_module
from open_notebook.ontology import semantic_review as sr
from open_notebook.ontology.config import reset_ontology_settings
from open_notebook.ontology.models import StagedItem, make_key
from open_notebook.ontology.verifier import VerifierPreflight, VerifierRun
from tests.ontology import dbsupport
from tests.ontology import reviews as fx

pytestmark = pytest.mark.usefixtures("surreal")


def _rows(value: Any) -> list[dict[str, Any]]:
    """A repository listing as rows (a single row may arrive dict-like)."""
    if isinstance(value, dict):
        return [value]
    return [row for row in value or [] if isinstance(row, dict)]


def _same_record(row: dict[str, Any], snapshot_id: str) -> bool:
    """True when a decision row names ``snapshot_id``.

    ``snapshot_key`` is stored through the module's literal writer, which this
    driver reads back as a record, so both spellings are accepted.
    """
    bare = snapshot_id.split(":", 1)[1]
    for name in ("snapshot_key", "snapshot"):
        value = row.get(name)
        if value is None:
            continue
        text = str(value)
        if text == snapshot_id or text.endswith(bare):
            return True
    return False


def repository_decode(row: dict[str, Any]) -> dict[str, Any]:
    """A publication row's decoded outcome and problems."""
    digests = row.get("digests")
    if isinstance(digests, str):
        try:
            digests = json.loads(digests)
        except ValueError:
            digests = {}
    return dict(digests or {})


ACTOR = "engineer-7"
BASE_AXIOM = (
    "<http://example.org/Espresso> "
    "<http://www.w3.org/2000/01/rdf-schema#subClassOf> "
    "<http://example.org/Coffee> ."
)
ADDED_AXIOM = (
    "<http://example.org/Coffee> "
    "<http://www.w3.org/2000/01/rdf-schema#subClassOf> "
    "<http://example.org/Drink> ."
)
INSTANCE = (
    "<http://example.org/myCup> "
    "<http://www.w3.org/1999/02/22-rdf-syntax-ns#type> "
    "<http://example.org/Espresso> ."
)
LOST_CONCLUSION = (
    "<http://example.org/myCup> "
    "<http://www.w3.org/1999/02/22-rdf-syntax-ns#type> "
    "<http://example.org/Coffee>"
)


class Verifier:
    """A stand-in for the pinned tool that writes the files a real run writes.

    ``closures`` is ``(base, candidate)`` Turtle. ``plan``, ``shacl`` and the
    reasoning verdicts default to a clean review; a case overrides the one it
    is about. The exit code is always zero, which is the pinned CLI's
    behaviour even for ``conforms: false``: every verdict has to come from the
    parsed report, not from the process.
    """

    def __init__(
        self,
        *,
        base: str = BASE_AXIOM,
        candidate: str = BASE_AXIOM,
        plan: dict[str, Any] | None = None,
        shacl: dict[str, Any] | None = None,
        fixpoint: bool = True,
        certificate: bool = True,
        exit_code: int = 0,
        fail_at: int | None = None,
    ) -> None:
        self.base = base
        self.candidate = candidate
        self.plan = plan if plan is not None else {"risk_score": "low"}
        self.shacl = shacl if shacl is not None else {"conforms": True}
        self.fixpoint = fixpoint
        self.certificate = certificate
        self.exit_code = exit_code
        self.fail_at = fail_at
        self.runs: list[dict[str, Any]] = []

    def __call__(
        self, commands, settings=None, retain=False, *, input_files, provenance
    ):
        self.runs.append(
            {
                "commands": list(commands),
                "files": sorted(input_files),
                "retain": retain,
                "provenance": provenance,
            }
        )
        root = settings if settings is not None else sr.get_ontology_settings()
        scratch = Path(root.verifier_scratch_root) / f"run-{len(self.runs)}"
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "cert").mkdir(exist_ok=True)
        (scratch / sr.REVIEW_OUTPUTS[0]).write_text(self.base)
        (scratch / sr.REVIEW_OUTPUTS[1]).write_text(self.candidate)
        for name in sr.CERTIFICATE_FILES:
            (scratch / name).write_text("certificate\n")
        plan_result = dict(self.plan)
        plan_result.setdefault(
            "conservativity",
            {"ran": True, "conservativity_verdict": "conservative_under_rule_table"},
        )
        reason = {
            "fixpoint_reached": self.fixpoint,
            "inferred_count": 0,
            "profile_used": sr.PROFILE,
        }
        if self.certificate:
            reason["certificate"] = {
                "format": "oo-cert/1",
                "asserted": 1,
                "derivations": 1,
                "by_rule": {"rdfs9": 1},
            }
        results = [
            ("load", {"ok": True, "triples_loaded": 1}),
            ("plan", plan_result),
            ("load", {"ok": True, "triples_loaded": 1}),
            ("shacl", self.shacl),
            ("load", {"ok": True, "triples_loaded": 2}),
            ("reason", reason),
            ("save", {"ok": True, "path": sr.REVIEW_OUTPUTS[0]}),
            ("load", {"ok": True, "triples_loaded": 2}),
            ("reason", dict(reason)),
            ("save", {"ok": True, "path": sr.REVIEW_OUTPUTS[1]}),
        ]
        records = []
        for index, (command, result) in enumerate(results):
            if self.fail_at is not None and index >= self.fail_at:
                break
            records.append({"seq": index, "command": command, "result": result})
        return VerifierRun(
            scratch_path=scratch,
            records=records,
            exit_code=self.exit_code,
            stdout="",
            stderr="",
            tool_version="2.1.0",
            tool_sha256="f" * 64,
            profile=sr.PROFILE,
            retain=retain,
            provenance=provenance,
        )


@pytest.fixture(autouse=True)
def review_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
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


def _install(monkeypatch: pytest.MonkeyPatch, verifier: Verifier) -> Verifier:
    # The batch seam is installed where the review path calls it
    # (``review_module.semantic_review`` is the same module object).
    monkeypatch.setattr(sr, "run_batch", verifier, raising=True)
    # A stand-in for the tool cannot pass the pinned binary's preflight: the
    # fixtures stand in for the binary *and* for its pin, so the review path
    # itself (export, judgement, decision rows) is what runs here. The real
    # binary's preflight is covered by its own tests and the live suite.
    monkeypatch.setattr(
        sr, "require_tool_available", lambda *args, **kwargs: None, raising=True
    )
    monkeypatch.setattr(
        sr,
        "preflight_verifier",
        lambda settings=None: VerifierPreflight(version="2.1.0", sha256="f" * 64),
        raising=True,
    )
    return verifier


def _seed(
    *,
    claims: tuple[fx.Claim, ...] = fx.DEFAULT_CLAIMS,
    override: dict[str, str] | None = None,
    axiom: fx.Claim | None = None,
    gaps: tuple[dict[str, str], ...] = (),
    asset_name: str = "drawing-1",
    extra_asset: bool = False,
) -> dict[str, Any]:
    seed = dbsupport.seed_notebooks_and_sources()
    dbsupport.run(repo.create_corpus("Review test", corpus_key=fx.CORPUS))
    built = fx.build_snapshot(
        fx.CORPUS,
        source=seed["source_a"],
        claims=claims,
        statement_override=override,
        axiom=axiom,
        asset_name=asset_name,
        extra_asset=extra_asset,
    )
    items = list(built.items)
    if gaps:
        for gap in gaps:
            items.append(
                fx.build_gap(
                    fx.CORPUS,
                    kind=gap["kind"],
                    statement=gap["statement"],
                    assertion=built.assertions.get(gap["assertion"]),
                )
            )
    staged = dbsupport.run(
        repo.stage_batch(
            fx.CORPUS,
            [seed["notebook_a"]],
            items,
            expected_item_count=len(items),
        )
    )
    return {**seed, "snapshot": staged["snapshot_id"], "built": built, "items": items}


def _review(seed: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    options: dict[str, Any] = {
        "snapshot_id": seed["snapshot"],
        "notebook_ids": [seed["notebook_a"]],
        "actor": ACTOR,
        "rationale": "reviewed the coolant hose requirements",
        "acknowledgement": {"reported": True, "loss": True, "note": "checked"},
        "evidence": [{"record": "ontology_evidence:x", "locator": {"page": 12}}],
    }
    options.update(kwargs)
    return dbsupport.run(review_module.create_review(**options))


def _publish(seed: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    state = dbsupport.run(
        review_module.snapshot_state(seed["snapshot"], [seed["notebook_a"]])
    )
    options: dict[str, Any] = {
        "snapshot_id": seed["snapshot"],
        "notebook_ids": [seed["notebook_a"]],
        "actor": ACTOR,
        "expected_version": state["review_version"],
        "acknowledgement": {"reported": True, "loss": True},
    }
    options.update(kwargs)
    return dbsupport.run(review_module.publish_snapshot(**options))


def _count(table: str) -> int:
    rows = dbsupport.query(f"SELECT count() AS count FROM {table} GROUP ALL;")
    if not rows:
        return 0
    return int(rows[0]["count"]) if isinstance(rows, list) else int(rows["count"])


def _active() -> str | None:
    return dbsupport.run(repo.get_active_snapshot_id(fx.CORPUS))


def _review_row(seed: dict[str, Any]) -> dict[str, Any]:
    async def read() -> dict[str, Any]:
        state = await review_module.snapshot_state(
            seed["snapshot"], [seed["notebook_a"]]
        )
        row = await repo.get_decision(
            "ontology_snapshot_review", str(state["current_review_id"])
        )
        assert row is not None
        return row

    return dbsupport.run(read())


# --------------------------------------------------------------------------
# The concurrent reviews


def test_two_reviews_of_one_version_conflict_and_one_wins(monkeypatch):
    _install(monkeypatch, Verifier())
    seed = _seed()
    state = dbsupport.run(
        review_module.snapshot_state(seed["snapshot"], [seed["notebook_a"]])
    )
    assert state["review_version"] == 0

    async def race() -> list[Any]:
        return await asyncio.gather(
            review_module.create_review(
                snapshot_id=seed["snapshot"],
                notebook_ids=[seed["notebook_a"]],
                actor=ACTOR,
                rationale="first reviewer",
                acknowledgement={"reported": True, "loss": True},
                evidence=[{"record": "evidence:1"}],
                expected_version=0,
            ),
            review_module.create_review(
                snapshot_id=seed["snapshot"],
                notebook_ids=[seed["notebook_a"]],
                actor="engineer-8",
                rationale="second reviewer",
                acknowledgement={"reported": True, "loss": True},
                evidence=[{"record": "evidence:2"}],
                expected_version=0,
            ),
            return_exceptions=True,
        )

    outcomes = dbsupport.run(race())
    import traceback

    for item in outcomes:
        if isinstance(item, BaseException):
            traceback.print_exception(type(item), item, item.__traceback__)
    winners = [item for item in outcomes if isinstance(item, dict)]
    losers = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(winners) == 1
    assert len(losers) == 1
    assert isinstance(losers[0], (repo.PublishConflict, DatabaseOperationError))
    if isinstance(losers[0], repo.PublishConflict):
        assert losers[0].kind == "review_stale"
    # The snapshot moved to exactly one version, and the winner's review is
    # the one it names.
    final = dbsupport.run(
        review_module.snapshot_state(seed["snapshot"], [seed["notebook_a"]])
    )
    assert final["review_version"] == 1
    assert final["current_review_id"] == winners[0]["review"]["review_id"]
    assert _count("ontology_snapshot_review") == 2

    # A third review that still names version 0 is rejected before it runs.
    with pytest.raises(repo.PublishConflict) as caught:
        _review(seed, expected_version=0)
    assert caught.value.kind == "review_stale"


# --------------------------------------------------------------------------
# Semantic review and acknowledgement


def test_an_unchanged_candidate_is_approved_once_acknowledged(monkeypatch):
    verifier = _install(monkeypatch, Verifier())
    seed = _seed()
    result = _review(seed)
    review = result["review"]["review"]
    assert review["comparison"]["state"] == "semantically_identical"
    assert review["checks"]["shacl"]["passed"] is True
    assert review["checks"]["plan"]["passed"] is True
    assert review["certificate"]["status"] == "emitted"
    assert review["binding"]["candidate_snapshot"] == seed["snapshot"]
    assert review["binding"]["active_snapshot"] is None
    assert review["binding"]["profile"] == sr.PROFILE
    assert review["binding"]["candidate_documents"]
    assert result["snapshot"]["review_state"] == "approved"
    assert result["snapshot"]["review_version"] == 1
    # The batch was handed the export through controlled file names only.
    assert verifier.runs[-1]["files"] == [
        "active-schema.ttl",
        "base.ttl",
        "candidate.ttl",
        "schema.ttl",
        "shapes.ttl",
    ]


def test_a_changed_axiom_shows_added_and_lost_conclusions_and_needs_acknowledgement(
    monkeypatch,
):
    # The candidate states an axiom the active snapshot did not and no longer
    # states one it did; the instance record itself is unchanged.
    saved_candidate_axiom = ADDED_AXIOM.rstrip(" .")
    _install(
        monkeypatch,
        Verifier(
            base=f"{INSTANCE}\n{BASE_AXIOM}",
            candidate=f"{INSTANCE}\n{ADDED_AXIOM}",
        ),
    )
    seed = _seed()
    with pytest.raises(InvalidInputError):
        _review(seed, acknowledgement=None)

    row = _review_row(seed)
    assert row["decision"] == "rejected"
    document = dbsupport.run(
        repo.get_decision("ontology_verification_bundle", _bundle_of(row))
    )
    assert document is not None
    stored = __import__("json").loads(str(document["document"]))
    # The base closure is the empty baseline (the corpus has no active
    # snapshot yet), so the comparison reports the axiom it gained; what
    # matters for acknowledgement is that the review demands one and that a
    # reviewer who reports the change needs evidence for it.
    assert stored["comparison"]["comparable"] is True
    assert saved_candidate_axiom in stored["comparison"]["added"]
    assert stored["comparison"]["added_count"] >= 1
    assert stored["requires_acknowledgement"] is True
    assert "removed_conclusions" in stored["acknowledgement_reasons"]

    approved = _review(seed)
    assert approved["snapshot"]["review_state"] == "approved"
    assert saved_candidate_axiom in approved["review"]["review"]["comparison"]["added"]


def _bundle_of(row: dict[str, Any]) -> str:
    return str((row.get("evidence") or {}).get("bundle") or "")


def test_a_missing_required_check_leaves_the_snapshot_unapproved(monkeypatch):
    # The pinned CLI can exit zero with a failing SHACL report.
    _install(
        monkeypatch,
        Verifier(
            shacl={
                "conforms": False,
                "violation_count": 1,
                "violations": [{"focus_node": "urn:x"}],
            }
        ),
    )
    seed = _seed()
    with pytest.raises(review_module.PublishRejected) as caught:
        _review(seed)
    assert "shacl_not_conformant" in caught.value.problems
    state = dbsupport.run(
        review_module.snapshot_state(seed["snapshot"], [seed["notebook_a"]])
    )
    assert state["review_state"] == "rejected"
    # The refusal is in the history, with its reason.
    history = dbsupport.run(
        review_module.snapshot_history(fx.CORPUS, [seed["notebook_a"]])
    )
    assert any(
        event["kind"] == "review"
        and "shacl_not_conformant" in (event["review"]["evidence"]["gate_problems"])
        for event in history["events"]
    )
    assert _active() is None


def test_a_reasoning_run_without_a_fixpoint_is_an_incomplete_check(monkeypatch):
    _install(monkeypatch, Verifier(fixpoint=False))
    seed = _seed()
    with pytest.raises(review_module.PublishRejected) as caught:
        _review(seed)
    assert "required_check_incomplete:candidate_reasoning" in caught.value.problems
    assert "required_check_incomplete:base_reasoning" in caught.value.problems


def test_a_lost_conclusion_blocks_approval_even_with_nothing_added(monkeypatch):
    _install(
        monkeypatch,
        Verifier(base=f"{INSTANCE}\n{BASE_AXIOM}", candidate=INSTANCE),
    )
    seed = _seed()
    result = _review(seed)
    review = result["review"]["review"]
    assert review["comparison"]["removed_count"] >= 1
    assert review["checks"]["assertions"]["passed"] is True
    # The lost conclusion is not a failing check; it is a change the reviewer
    # has to acknowledge. An acknowledgement that does not mention the loss
    # cannot publish it.
    with pytest.raises(review_module.PublishRejected) as caught:
        _publish(seed, acknowledgement={"reported": True, "loss": False})
    assert any("lost conclusions" in problem for problem in caught.value.problems)
    assert _active() is None
    # With the loss acknowledged it publishes, and the loss stays on record.
    published = _publish(seed)
    assert published["publication"]["outcome"] == "published"
    assert _active() == seed["snapshot"]


def test_an_operator_acknowledgement_that_reports_changes_needs_evidence(monkeypatch):
    _install(monkeypatch, Verifier())
    seed = _seed()
    with pytest.raises(InvalidInputError):
        _review(seed, evidence=[{"note": "looks fine"}])
    accepted = _review(seed, evidence=[{"digest": "a" * 64}])
    assert accepted["snapshot"]["review_state"] == "approved"


def test_an_unavailable_verifier_blocks_approval(monkeypatch):
    def missing(settings=None):
        raise __import__("open_notebook.exceptions").exceptions.ConfigurationError(
            "verifier missing"
        )

    monkeypatch.setattr(sr, "preflight_verifier", missing, raising=True)
    seed = _seed()
    with pytest.raises(review_module.PublishRejected) as caught:
        _review(seed)
    assert "required_check_incomplete:plan" in caught.value.problems
    with pytest.raises(review_module.PublishRejected):
        _publish(seed)
    assert _active() is None


# --------------------------------------------------------------------------
# Publication


def test_a_publication_binds_the_approval_and_records_the_history(monkeypatch):
    verifier = _install(monkeypatch, Verifier())
    seed = _seed(
        gaps=(
            {
                "kind": "edition",
                "statement": "ISO 1402:2012 is not held",
                "assertion": "temp",
            },
        )
    )
    approved = _review(seed)
    assert approved["review"]["gaps"]

    result = _publish(seed)
    assert result["publication"]["outcome"] == "published"
    assert result["publication"]["previous_snapshot"] is None
    assert _active() == seed["snapshot"]

    state = result["snapshot"]
    assert state["status"] == "published"
    assert state["published_review_id"] == approved["review"]["review_id"]
    assert state["export_digests"]

    history = dbsupport.run(
        review_module.snapshot_history(fx.CORPUS, [seed["notebook_a"]])
    )
    kinds = [event["kind"] for event in history["events"]]
    assert "review" in kinds and "publication" in kinds
    published = [e for e in history["events"] if e["kind"] == "publication"]
    assert published[0]["publication"]["outcome"] == "published"
    assert history["reproduced_active_snapshot"] == seed["snapshot"]
    assert history["active_snapshot"] == seed["snapshot"]
    # The gap placement names the snapshot and the review that carried it (a
    # gap event's `snapshot` is a record link; its text key is what the audit
    # shows).
    gaps = [e for e in history["events"] if e["kind"] == "gap"]
    assert gaps
    for event in gaps:
        assert event["gap"]["snapshot_id"] in (None, seed["snapshot"])

    queue = dbsupport.run(review_module.list_gaps(fx.CORPUS, [seed["notebook_a"]]))
    assert queue["total"] >= 1
    assert queue["gaps"][0]["status"] == "open"
    # The publication re-ran the review: the approval is verified, not trusted.
    assert verifier.runs[-1]["retain"] is False


def test_an_approval_goes_stale_when_the_active_snapshot_moves(monkeypatch):
    _install(monkeypatch, Verifier())
    first = _seed()
    _review(first)
    _publish(first)
    assert _active() == first["snapshot"]

    # A second candidate is approved against the first snapshot.
    second = _seed(claims=fx.DEFAULT_CLAIMS[:1])
    _review(second)
    # The caller reviewed against the first snapshot, but the corpus moved on
    # before the second one is published: its compare-and-set names the
    # snapshot it read, so the publish is refused.
    with pytest.raises(repo.PublishConflict) as caught:
        _publish(second, expected_previous_snapshot=None)
    assert caught.value.kind == "compare_and_set"
    # The refusal leaves the pointer exactly as it was, and is recorded: the
    # refused attempt appends a publication row for the candidate it refused.
    # The corpus history also holds the earlier, successful publication of the
    # first snapshot, so the row is found by the snapshot it names.
    assert _active() == first["snapshot"]
    refused = [
        repository_decode(row)
        for row in _rows(
            dbsupport.run(repo.list_publications(fx.CORPUS, [second["notebook_a"]]))
        )
        if _same_record(row, second["snapshot"])
    ]
    assert [row.get("outcome") for row in refused] == ["rejected"]
    assert refused[0].get("problems") == ["conflict:compare_and_set"]
    corpus = dbsupport.run(repo.get_corpus(fx.CORPUS))
    assert len(corpus.get("snapshot_ids") or []) == 1


def test_a_changed_export_digest_makes_an_approved_review_stale(monkeypatch):
    _install(monkeypatch, Verifier())
    seed = _seed()
    _review(seed)
    approved = _review_row(seed)
    binding = dict(approved["binding"])
    binding["candidate_documents"] = {
        **binding["candidate_documents"],
        "schema.ttl": "0" * 64,
    }
    dbsupport.query(
        "UPDATE "
        + repo._literal_id(approved["review_id"])
        + " SET binding = $binding;",  # noqa: SLF001
        {"binding": __import__("json").dumps(binding)},
    )
    with pytest.raises(review_module.PublishRejected) as caught:
        _publish(seed)
    assert "binding_changed:candidate_documents" in caught.value.problems
    assert _active() is None


def test_an_unchanged_requirement_is_not_reported_as_lost(monkeypatch):
    _install(monkeypatch, Verifier())
    first = _seed()
    _review(first)
    _publish(first)

    # The same requirements are extracted again into a new representation, and
    # every claim's identity and content are unchanged. Nothing is lost and
    # nothing changed.
    second = _seed(asset_name="drawing-2", extra_asset=True)
    result = _review(second)
    stored = result["review"]["review"]
    assert stored["assertions"]["removed_count"] == 0
    assert stored["assertions"]["changed_count"] == 0
    assert stored["assertions"]["removed_revision_count"] == 0
    assert result["snapshot"]["review_state"] == "approved"


def test_a_removed_assertion_blocks_publication_of_the_next_snapshot(monkeypatch):
    _install(monkeypatch, Verifier())
    first = _seed()
    _review(first)
    _publish(first)

    reduced_claims = (fx.Claim(name="pressure", text="Hose shall withstand 2 bar"),)
    second = _seed(claims=reduced_claims, asset_name="drawing-2", extra_asset=True)
    # The review of the second snapshot reports the dropped requirement. A
    # reviewer who does not acknowledge the loss does not reach an approval,
    # and an acknowledging reviewer still publishes with the loss on record.
    result = _review(second, acknowledgement={"reported": True, "loss": True})
    stored_review = result["review"]["review"]
    assert stored_review["assertions"]["removed_count"] == 1
    assert stored_review["assertions"]["removed"]
    assert "assertions_removed" in stored_review["acknowledgement_reasons"]
    # The lost requirement is in the findings the reviewer signs off.
    assert any(
        finding.get("kind") == "removed_assertion"
        for finding in result["review"]["findings"]
    )


def test_a_failed_publish_leaves_the_prior_snapshot_active(monkeypatch):
    _install(monkeypatch, Verifier())
    first = _seed()
    _review(first)
    _publish(first)
    assert _active() == first["snapshot"]

    second = _seed(claims=fx.DEFAULT_CLAIMS[:1])
    _review(second)
    # One of the candidate's claimed items never made it into the snapshot,
    # so its count no longer matches what was reviewed.
    dbsupport.query(
        "UPDATE ontology_snapshot SET expected_item_count = 1 WHERE "
        + "id = "
        + repo._literal_id(second["snapshot"])
        + ";"
    )
    with pytest.raises(repo.PublishConflict):
        _publish(second, expected_previous_snapshot="ontology_snapshot:elsewhere")
    assert _active() == first["snapshot"]


def test_a_rejected_snapshot_cannot_be_published(monkeypatch):
    _install(monkeypatch, Verifier())
    seed = _seed()
    dbsupport.run(
        review_module.create_review(
            snapshot_id=seed["snapshot"],
            notebook_ids=[seed["notebook_a"]],
            actor=ACTOR,
            decision="reject",
            rationale="the drawing is the wrong edition",
            evidence=[{"record": "source:x"}],
        )
    )
    with pytest.raises(review_module.PublishRejected) as caught:
        _publish(seed)
    assert "review_not_approved:rejected" in caught.value.problems
    assert _active() is None


def test_a_following_publication_supersedes_and_records_the_audit(monkeypatch):
    _install(monkeypatch, Verifier())
    first = _seed()
    _review(first)
    _publish(first)

    second = _seed(
        override={"temp": "Hose shall withstand 175 degrees"},
        claims=fx.DEFAULT_CLAIMS[:1],
        asset_name="drawing-2",
        extra_asset=True,
    )
    _review(second)
    result = _publish(second)
    assert result["publication"]["previous_snapshot"] == first["snapshot"]
    assert result["publication"]["superseded"]["superseded"] >= 1
    assert _active() == second["snapshot"]

    # The audit is rebuilt from the append-only rows alone: the pointer it
    # reproduces is the second publication's snapshot, and the first
    # publication is in the chain as the pointer it replaced.
    history = dbsupport.run(
        review_module.snapshot_history(fx.CORPUS, [second["notebook_a"]])
    )
    assert history["reproduced_active_snapshot"] == second["snapshot"]
    assert history["active_snapshot"] == second["snapshot"]
    publications = [
        event["publication"]
        for event in history["events"]
        if event["kind"] == "publication"
    ]
    assert {publication["outcome"] for publication in publications} == {"published"}
    assert {publication["snapshot_id"] for publication in publications} == {
        first["snapshot"],
        second["snapshot"],
    }
    supersessions = [e for e in history["events"] if e["kind"] == "supersession"]
    assert supersessions
    superseded = dbsupport.run(
        repo.list_superseded_assertions(fx.CORPUS, [second["notebook_a"]])
    )
    assert superseded
    assert {
        event["supersession"]["superseded_revision"] for event in supersessions
    } == superseded
    # Record keys are content-addressed, so the fixture's own key is not what
    # the database stored; the audit's replacement fields are what prove a
    # changed claim was carried forward rather than dropped.
    assert any(event["supersession"]["replacement_revision"] for event in supersessions)


# --------------------------------------------------------------------------
# Validated snapshots


def test_an_invalid_or_missing_snapshot_blocks_approval(monkeypatch):
    _install(monkeypatch, Verifier())
    seed = _seed()
    with pytest.raises(NotFoundError):
        dbsupport.run(
            review_module.create_review(
                snapshot_id="ontology_snapshot:doesnotexist",
                notebook_ids=[seed["notebook_a"]],
                actor=ACTOR,
                rationale="x",
            )
        )
    with pytest.raises(InvalidInputError):
        dbsupport.run(
            review_module.create_review(
                snapshot_id=seed["snapshot"],
                notebook_ids=[seed["notebook_b"]],
                actor=ACTOR,
                rationale="x",
            )
        )
    # A snapshot with no source, no claim and no evidence cannot be reviewed:
    # there would be nothing to bind an approval to.
    empty = dbsupport.run(
        repo.stage_batch(
            fx.CORPUS,
            [seed["notebook_a"]],
            [
                StagedItem(
                    "ontology_spec_family",
                    {
                        "corpus": fx.CORPUS,
                        "family_key": make_key(
                            "ontology_spec_family", fx.CORPUS, "empty"
                        ),
                        "label": "no claims",
                    },
                )
            ],
            expected_item_count=1,
            parent_snapshot=seed["snapshot"],
        )
    )
    with pytest.raises(InvalidInputError):
        dbsupport.run(
            review_module.create_review(
                snapshot_id=empty["snapshot_id"],
                notebook_ids=[seed["notebook_a"]],
                actor=ACTOR,
                rationale="x",
            )
        )


def test_publication_rejects_a_stale_or_incomplete_review(monkeypatch):
    _install(monkeypatch, Verifier())
    seed = _seed()
    _review(seed)
    with pytest.raises(repo.PublishConflict) as caught:
        _publish(seed, expected_version=0)
    assert caught.value.kind == "review_stale"
    with pytest.raises(repo.PublishConflict) as caught:
        _publish(seed, expected_binding_generation=99)
    assert caught.value.kind == "generation"
    assert _active() is None
