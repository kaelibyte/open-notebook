"""Tests for the staged rollout report.

The rollout has to account for every held file and every manifest entry, keep
unsupported cases visibly unresolved, and show how much manual review is still
outstanding per stage. A report that silently omits a held file, or that folds
an unreviewed assertion into a reviewed total, would let the corpus go live
without anyone noticing what was skipped.
"""

from __future__ import annotations

import json
from pathlib import Path

from open_notebook.ontology import rollout
from open_notebook.ontology.manifest import parse_manifest, scan_inventory


def _assertion(
    *,
    state: str = "approved",
    application: str = "coolant-hose",
    clause: str = "4.2",
    family: str = "SAE J20",
) -> dict:
    return {
        "review_state": state,
        "metadata": {
            "application": application,
            "position": {"clause": clause},
            "family": family,
        },
    }


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "import-root"
    (root / "pilot").mkdir(parents=True)
    (root / "customer").mkdir(parents=True)
    (root / "pilot" / "hose.pdf").write_text("%PDF-1.4 hose")
    (root / "customer" / "spec.pdf").write_text("%PDF-1.4 spec")
    (root / "pilot" / "undeclared.pdf").write_text("%PDF-1.4 undeclared")
    return root


def _manifest(root: Path):
    return parse_manifest(
        {
            "corpus": "coolant",
            "items": [
                {"key": "pilot/hose.pdf", "collection": "pilot"},
                {"key": "customer/spec.pdf", "collection": "customer"},
                {"key": "customer/absent.pdf", "collection": "customer"},
            ],
        }
    )


def _inventory(root: Path) -> object:
    return scan_inventory(root, _manifest(root), verify_hashes=False)


def test_a_stage_only_claims_its_own_collections() -> None:
    scope = rollout.StageScope.for_stage("pilot")
    assert scope.accepts("pilot")
    assert scope.accepts("coolant_hose")
    assert not scope.accepts("customer")
    assert not scope.accepts(None)


def test_an_unknown_stage_is_refused() -> None:
    import pytest

    with pytest.raises(rollout.RolloutError):
        rollout.StageScope.for_stage("everything")


def test_the_stages_are_released_in_order() -> None:
    assert rollout.STAGES == ("pilot", "customer_internal", "international", "supplier")


def test_a_held_file_the_manifest_omits_is_reported(tmp_path: Path) -> None:
    root = _root(tmp_path)
    report = rollout.rollout_report(
        manifest=_manifest(root),
        assertions_by_stage={},
        root=root,
        inventory=_inventory(root),  # type: ignore[arg-type]
    )
    undeclared = report["corpus_inventory"]["held_not_in_manifest"]
    assert [entry["path"] for entry in undeclared] == ["pilot/undeclared.pdf"]


def test_a_manifest_entry_with_no_held_file_is_an_explicit_gap(tmp_path: Path) -> None:
    root = _root(tmp_path)
    report = rollout.rollout_report(
        manifest=_manifest(root),
        assertions_by_stage={},
        root=root,
        inventory=_inventory(root),  # type: ignore[arg-type]
    )
    missing = report["corpus_inventory"]["manifest_not_held"]
    assert [entry["key"] for entry in missing] == ["customer/absent.pdf"]
    assert missing[0]["outcome"] == "missing"


def test_the_corpus_inventory_counts_every_held_file(tmp_path: Path) -> None:
    root = _root(tmp_path)
    report = rollout.rollout_report(
        manifest=_manifest(root),
        assertions_by_stage={},
        root=root,
        inventory=_inventory(root),  # type: ignore[arg-type]
    )
    corpus = report["corpus_inventory"]
    assert corpus["held_files"] == 3
    assert corpus["manifest_entries"] == 3


def test_review_coverage_splits_reviewed_from_outstanding() -> None:
    coverage = rollout.review_coverage(
        [
            _assertion(state="approved"),
            _assertion(state="unreviewed", clause="4.3"),
            _assertion(state="rejected", family="ISO 6803"),
        ]
    )
    assert coverage["assertions"] == 3
    assert coverage["by_state"] == {"approved": 1, "rejected": 1, "unreviewed": 1}
    assert coverage["remaining_manual_review"] == 1
    assert coverage["by_source_family"]["reviewed"] == 2
    assert coverage["by_source_family"]["groups"]["SAE J20"] == {
        "total": 2,
        "reviewed": 1,
        "unreviewed": 1,
    }


def test_coverage_is_reported_per_dimension() -> None:
    coverage = rollout.review_coverage([_assertion()])
    for dimension in ("by_application", "by_clause", "by_source_family"):
        assert coverage[dimension]["total"] == 1
    assert coverage["by_application"]["groups"]["coolant-hose"]["total"] == 1
    assert coverage["by_clause"]["groups"]["4.2"]["total"] == 1


def test_an_unreviewed_assertion_blocks_release(tmp_path: Path) -> None:
    root = _root(tmp_path)
    report = rollout.rollout_report(
        manifest=_manifest(root),
        assertions_by_stage={"pilot": [_assertion(state="unreviewed")]},
        root=root,
        inventory=_inventory(root),  # type: ignore[arg-type]
    )
    pilot = next(stage for stage in report["stages"] if stage["stage"] == "pilot")
    assert pilot["release_ready"] is False
    assert pilot["coverage"]["remaining_manual_review"] == 1
    assert report["next_stage"] == "pilot"


def test_an_unresolved_case_blocks_release(tmp_path: Path) -> None:
    root = _root(tmp_path)
    report = rollout.rollout_report(
        manifest=_manifest(root),
        assertions_by_stage={"pilot": [_assertion()]},
        unresolved_by_stage={
            "pilot": [{"key": "assertion:1", "reason": "unit ambiguity"}]
        },
        root=root,
        inventory=_inventory(root),  # type: ignore[arg-type]
    )
    pilot = next(stage for stage in report["stages"] if stage["stage"] == "pilot")
    assert pilot["release_ready"] is False
    assert pilot["unresolved_count"] == 1
    assert pilot["unresolved"][0]["reason"] == "unit ambiguity"


def test_a_fully_reviewed_stage_is_ready(tmp_path: Path) -> None:
    root = tmp_path / "clean"
    root.mkdir()
    (root / "pilot").mkdir()
    (root / "pilot" / "hose.pdf").write_text("%PDF-1.4 hose")
    manifest = parse_manifest(
        {
            "corpus": "coolant",
            "items": [{"key": "pilot/hose.pdf", "collection": "pilot"}],
        }
    )
    report = rollout.rollout_report(
        manifest=manifest,
        assertions_by_stage={"pilot": [_assertion()]},
        root=root,
        inventory=scan_inventory(root, manifest, verify_hashes=False),
    )
    pilot = next(stage for stage in report["stages"] if stage["stage"] == "pilot")
    assert pilot["release_ready"] is True
    # The next stage is the first that is not yet released; an empty stage is
    # not ready, because nothing of it has been rolled out.
    assert report["next_stage"] == "customer_internal"


def test_the_markdown_report_shows_the_gap(tmp_path: Path) -> None:
    root = _root(tmp_path)
    report = rollout.rollout_report(
        manifest=_manifest(root),
        assertions_by_stage={"pilot": [_assertion(state="unreviewed")]},
        root=root,
        inventory=_inventory(root),  # type: ignore[arg-type]
    )
    text = rollout.render_markdown(report)
    assert "Held but not in the manifest: 1" in text
    assert "Next stage to release: pilot" in text
    assert "| pilot |" in text


def test_rollout_inputs_are_a_plain_local_document(tmp_path: Path) -> None:
    path = tmp_path / "inputs.json"
    path.write_text(json.dumps({"assertions": {"pilot": []}, "unresolved": {}}))
    data = rollout.load_rollout_inputs(path)
    assert data["assertions"] == {"pilot": []}


def test_bad_rollout_inputs_are_reported(tmp_path: Path) -> None:
    import pytest

    path = tmp_path / "inputs.json"
    path.write_text("not json")
    with pytest.raises(rollout.RolloutError):
        rollout.load_rollout_inputs(path)


def test_an_unsupported_entry_blocks_release(tmp_path: Path) -> None:
    """A held file the pipeline cannot read is not a "complete" stage.

    Readiness used to ignore unsupported entries, so a stage containing one
    could be released without anyone recording it.
    """
    root = tmp_path / "unsupported"
    (root / "pilot").mkdir(parents=True)
    (root / "pilot" / "good.pdf").write_text("%PDF-1.4 good")
    (root / "pilot" / "notes.xyz").write_text("an unsupported format")
    manifest = parse_manifest(
        {
            "corpus": "coolant",
            "items": [
                {"key": "pilot/good.pdf", "collection": "pilot"},
                {"key": "pilot/notes.xyz", "collection": "pilot"},
            ],
        }
    )
    inventory = scan_inventory(root, manifest, verify_hashes=False)
    report = rollout.rollout_report(
        manifest=manifest,
        assertions_by_stage={"pilot": [_assertion()]},
        root=root,
        inventory=inventory,
    )
    pilot = next(stage for stage in report["stages"] if stage["stage"] == "pilot")
    assert pilot["inventory"]["counts"]["unsupported"] >= 1
    assert pilot["inventory"]["complete"] is False
    assert pilot["release_ready"] is False
    assert report["next_stage"] == "pilot"


def test_a_stage_without_review_inputs_is_not_ready(tmp_path: Path) -> None:
    """Zero supplied assertions is unknown review state, not a finished review.

    Reading "nothing reported" as "nothing outstanding" would release a stage
    nobody had reviewed at all.
    """
    root = tmp_path / "noinputs"
    (root / "pilot").mkdir(parents=True)
    (root / "pilot" / "hose.pdf").write_text("%PDF-1.4 hose")
    manifest = parse_manifest(
        {
            "corpus": "coolant",
            "items": [{"key": "pilot/hose.pdf", "collection": "pilot"}],
        }
    )
    report = rollout.rollout_report(
        manifest=manifest,
        assertions_by_stage={},
        root=root,
        inventory=scan_inventory(root, manifest, verify_hashes=False),
    )
    pilot = next(stage for stage in report["stages"] if stage["stage"] == "pilot")
    assert pilot["inventory"]["complete"] is True
    assert pilot["review_supplied"] is False
    assert pilot["release_ready"] is False
    assert "no_review_inputs" in pilot["blocking"]
    assert report["next_stage"] == "pilot"


def test_a_blocked_stage_names_each_reason(tmp_path: Path) -> None:
    root = _root(tmp_path)
    report = rollout.rollout_report(
        manifest=_manifest(root),
        assertions_by_stage={"pilot": [_assertion(state="unreviewed")]},
        unresolved_by_stage={"pilot": [{"key": "a", "reason": "r"}]},
        root=root,
        inventory=_inventory(root),  # type: ignore[arg-type]
    )
    pilot = next(stage for stage in report["stages"] if stage["stage"] == "pilot")
    # The fixture's missing entry belongs to the customer stage, so the pilot
    # is blocked by its outstanding review and unresolved case only.
    assert "outstanding_review" in pilot["blocking"]
    assert "unresolved_cases" in pilot["blocking"]
    customer = next(
        stage for stage in report["stages"] if stage["stage"] == "customer_internal"
    )
    assert "missing_entries" in customer["blocking"]


def test_an_undeclared_held_file_blocks_the_stage(tmp_path: Path) -> None:
    """A file in the stage's collection that the manifest omits is a gap there.

    The corpus-level list is not what readiness reads, so the stage has to see
    the omission itself.
    """
    root = _root(tmp_path)
    report = rollout.rollout_report(
        manifest=_manifest(root),
        assertions_by_stage={"pilot": [_assertion()]},
        root=root,
        inventory=_inventory(root),  # type: ignore[arg-type]
    )
    pilot = next(stage for stage in report["stages"] if stage["stage"] == "pilot")
    assert [entry["path"] for entry in pilot["inventory"]["held_not_in_manifest"]] == [
        "pilot/undeclared.pdf"
    ]
    assert pilot["release_ready"] is False
    assert "undeclared_held_files" in pilot["blocking"]


def test_a_file_that_changed_since_the_manifest_blocks_the_stage(
    tmp_path: Path,
) -> None:
    """A release must not be reported ready from stale, unverified bytes.

    The rollout used to scan with ``verify_hashes=False``, so a file edited
    after it was reviewed still read as matched and its stage could be
    released.
    """
    import hashlib

    root = tmp_path / "changed"
    (root / "pilot").mkdir(parents=True)
    spec = root / "pilot" / "hose.pdf"
    spec.write_text("%PDF-1.4 the reviewed bytes")
    digest = hashlib.sha256(spec.read_bytes()).hexdigest()
    manifest = parse_manifest(
        {
            "corpus": "coolant",
            "items": [
                {"key": "pilot/hose.pdf", "collection": "pilot", "sha256": digest}
            ],
        }
    )
    # The rollout's own scan must verify: no inventory is injected here.
    spec.write_text("%PDF-1.4 different bytes")
    report = rollout.rollout_report(
        manifest=manifest,
        assertions_by_stage={"pilot": [_assertion()]},
        root=root,
    )
    pilot = next(stage for stage in report["stages"] if stage["stage"] == "pilot")
    assert pilot["inventory"]["counts"]["unresolved"] == 1
    assert pilot["inventory"]["unresolved"][0]["reason"] == "digest_mismatch"
    assert pilot["release_ready"] is False
