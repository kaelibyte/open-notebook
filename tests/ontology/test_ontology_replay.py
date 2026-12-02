"""Tests for offline replay of an archived bundle.

The replay is the acceptance criterion an operator runs on an air-gapped
machine: the archived semantic checks re-run from the archive alone, the
archived certificate verifies with an independent checker, and a synthesised
tampered certificate is rejected. A check that could not be made is reported
``unsupported``, never ``passed``.
"""

from __future__ import annotations

import hashlib
import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from open_notebook.ontology import archive, replay
from open_notebook.ontology.config import OntologySettings
from open_notebook.ontology.models import canonical_json, sha256_text

STUBS = Path(__file__).parent


def _install_stub(source: Path, destination: Path) -> Path:
    """Copy a stub with an absolute interpreter line.

    The deployment runs the verifier with an empty PATH, so a stub whose
    shebang is ``/usr/bin/env python3`` cannot start. The fixture rewrites it
    to the interpreter running the tests.
    """
    text = source.read_text(encoding="utf-8")
    lines = text.splitlines()
    lines[0] = f"#!{sys.executable}"
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    destination.chmod(destination.stat().st_mode | stat.S_IEXEC)
    return destination


@pytest.fixture()
def verified(tmp_path: Path) -> dict[str, object]:
    """A complete archive with a certificate, a stub verifier and a stub checker."""
    binary = _install_stub(STUBS / "stub_verifier.py", tmp_path / "open-ontologies")
    checker = _install_stub(STUBS / "stub_cert.py", tmp_path / "oo-cert")
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    documents = {
        "base.ttl": "# baseline\n",
        # Full IRIs, as a real export writes them, so the archived
        # certificate's asserted terms can be bound to this candidate.
        "candidate.ttl": (
            "<http://example.org/alice> <http://example.org/hasParent> "
            "<http://example.org/bob> .\n"
            "<http://example.org/alice> a <http://example.org/Person> .\n"
        ),
        "schema.ttl": "# axioms\n",
        "shapes.ttl": "# shapes\n",
    }
    digests = {
        name: hashlib.sha256(text.encode()).hexdigest()
        for name, text in documents.items()
    }
    certificate = {
        "cert/asserted.tsv": (
            "<http://example.org/alice>\t<http://example.org/hasParent>\t"
            "<http://example.org/bob>\n"
        ),
        "cert/derivations.tsv": "rdfs2\t<http://example.org/alice>\t<http://example.org/Agent>\n",
        "cert/scope.tsv": "oo-scope/1\n2.1.0\nowl-rl\n",
    }
    asserted = certificate["cert/asserted.tsv"].encode()
    certificate["cert/asserted.sha256"] = hashlib.sha256(asserted).hexdigest() + "\n"
    directory = tmp_path / "archive"
    archive.write_archive(
        directory,
        snapshot={
            "id": "snapshot:abc",
            "active_id": "snapshot:base",
            "corpus_id": "corpus:1",
            "shapes_version": "shapes-v1",
            "mapping_version": "mapping-v1",
        },
        scope=["notebook:1"],
        documents=documents,
        export_digests=digests,
        certificate=certificate,
        tool_version="2.1.0",
        tool_sha256=digest,
        profile="owl-rl",
    )
    settings = OntologySettings(
        enabled=True,
        verifier_path=str(binary),
        verifier_sha256=digest,
        verifier_version="2.1.0",
        verifier_scratch_root=tmp_path / "scratch",
    )
    return {
        "archive": directory,
        "settings": settings,
        "checker": checker,
        "binary": binary,
        "digest": digest,
    }


def test_replay_reruns_every_semantic_check(verified: dict[str, object]) -> None:
    report = replay.replay(
        verified["archive"],  # type: ignore[arg-type]
        verified["settings"],  # type: ignore[arg-type]
        checker=verified["checker"],  # type: ignore[arg-type]
    )
    statuses = {check["check"]: check["status"] for check in report.checks}
    assert statuses == {
        "plan": replay.PASSED,
        "shacl": replay.PASSED,
        "base_reasoning": replay.PASSED,
        "candidate_reasoning": replay.PASSED,
    }
    assert report.problems == []
    assert report.snapshot["id"] == "snapshot:abc"
    assert report.snapshot["active_id"] == "snapshot:base"


def test_replay_verifies_the_certificate_and_rejects_tampering(
    verified: dict[str, object],
) -> None:
    report = replay.replay(
        verified["archive"],  # type: ignore[arg-type]
        verified["settings"],  # type: ignore[arg-type]
        checker=verified["checker"],  # type: ignore[arg-type]
    )
    certificate = report.certificate
    assert certificate["status"] == replay.PASSED
    assert certificate["positive"]["output"]["theorem"] == "OOCert.certificate_sound"
    assert certificate["tampered"]["status"] == replay.FAILED
    assert report.ok
    assert report.supported


def test_without_a_checker_the_certificate_is_unsupported_not_passed(
    verified: dict[str, object],
) -> None:
    report = replay.replay(
        verified["archive"],  # type: ignore[arg-type]
        verified["settings"],  # type: ignore[arg-type]
        checker=None,
        run_checks=False,
    )
    assert report.certificate["status"] == replay.UNSUPPORTED
    assert "oo-cert" in report.certificate["reason"]
    # An unresolved certificate never counts as a clean result.
    assert not report.ok
    assert report.supported


def test_a_modified_archive_stops_before_replaying(verified: dict[str, object]) -> None:
    directory = verified["archive"]
    assert isinstance(directory, Path)
    (directory / "documents" / "candidate.ttl").write_text("tampered", encoding="utf-8")
    report = replay.replay(
        directory,
        verified["settings"],  # type: ignore[arg-type]
        checker=verified["checker"],  # type: ignore[arg-type]
    )
    assert report.problems
    assert report.checks == []
    assert not report.ok


def test_a_different_verifier_build_is_refused_before_replaying(
    verified: dict[str, object], tmp_path: Path
) -> None:
    """A replay made with another build is not a reproduction of this release."""
    # A byte-identical copy would hash to the archived digest, so the build is
    # changed on purpose: a different binary is a different verifier.
    source = (
        (STUBS / "stub_verifier.py")
        .read_text(encoding="utf-8")
        .replace('VERSION = "2.1.0"', 'VERSION = "2.1.0"  # local rebuild')
    )
    altered = tmp_path / "stub_verifier_altered.py"
    altered.write_text(source, encoding="utf-8")
    script = _install_stub(altered, tmp_path / "other-verifier")
    digest = hashlib.sha256(script.read_bytes()).hexdigest()
    settings = OntologySettings(
        enabled=True,
        verifier_path=str(script),
        verifier_sha256=digest,
        verifier_version="2.1.0",
        verifier_scratch_root=tmp_path / "scratch2",
    )
    report = replay.replay(
        verified["archive"],  # type: ignore[arg-type]
        settings,
        checker=verified["checker"],  # type: ignore[arg-type]
    )
    checks = {check["check"]: check for check in report.checks}
    assert "archive_identity" in checks
    assert checks["archive_identity"]["status"] == replay.FAILED
    assert not report.ok
    assert not report.supported


def test_a_reverted_check_fails_the_replay(
    verified: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check that ran and did not hold is a failure, not a pass."""
    real = replay.replay_checks

    def failing_checks(contents, settings, **kwargs):  # type: ignore[no-untyped-def]
        checks = real(contents, settings, **kwargs)
        for check in checks:
            if check["check"] == "shacl":
                check["status"] = replay.FAILED
                check["reason"] = "the candidate does not conform"
        return checks

    monkeypatch.setattr(replay, "replay_checks", failing_checks)
    report = replay.replay(
        verified["archive"],  # type: ignore[arg-type]
        verified["settings"],  # type: ignore[arg-type]
        checker=verified["checker"],  # type: ignore[arg-type]
    )
    statuses = {check["check"]: check["status"] for check in report.checks}
    assert statuses["shacl"] == replay.FAILED
    assert statuses["plan"] == replay.PASSED
    assert not report.ok
    assert not report.supported


def test_a_replay_that_disagrees_with_the_archived_review_fails(
    verified: dict[str, object],
) -> None:
    """A review that recorded a failure must not be replaced by a fresh pass."""
    directory = verified["archive"]
    assert isinstance(directory, Path)
    (directory / "reports").mkdir(parents=True, exist_ok=True)
    (directory / "reports" / "review.json").write_text(
        json.dumps({"checks": {"shacl": {"passed": False}, "plan": {"passed": True}}}),
        encoding="utf-8",
    )
    # Re-seal the archive so integrity is not what fails here.
    manifest = archive.read_manifest(directory)
    data = (directory / "reports" / "review.json").read_bytes()
    manifest["members"] = [
        entry for entry in manifest["members"] if entry["name"] != "review.json"
    ] + [
        {
            "group": archive.GROUP_REPORTS,
            "name": "review.json",
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
    ]
    manifest["archive_sha256"] = sha256_text(
        canonical_json({k: v for k, v in manifest.items() if k != "archive_sha256"})
    )
    (directory / archive.MANIFEST_NAME).write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    report = replay.replay(
        directory,
        verified["settings"],  # type: ignore[arg-type]
        checker=verified["checker"],  # type: ignore[arg-type]
    )
    checks = {check["check"]: check for check in report.checks}
    assert checks["review_agreement"]["status"] == replay.FAILED
    assert "shacl" in checks["review_agreement"]["reason"]
    assert not report.ok


def test_an_unconfigured_verifier_is_unsupported(
    verified: dict[str, object], tmp_path: Path
) -> None:
    settings = OntologySettings(
        enabled=True,
        verifier_path=None,
        verifier_scratch_root=tmp_path / "scratch3",
    )
    report = replay.replay(
        verified["archive"],  # type: ignore[arg-type]
        settings,
        checker=verified["checker"],  # type: ignore[arg-type]
    )
    assert all(check["status"] == replay.UNSUPPORTED for check in report.checks)
    assert not report.ok


def test_preflight_matches_the_archived_build(verified: dict[str, object]) -> None:
    contents = archive.verify_archive(verified["archive"])  # type: ignore[arg-type]
    import os

    # The preflight resolves the binary and its pin from the environment, so
    # both must point at the stub for the comparison to be about the build.
    previous = {
        key: os.environ.get(key)
        for key in (
            "OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH",
            "OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SHA256",
            "OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION",
        )
    }
    os.environ["OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH"] = str(verified["binary"])
    os.environ["OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SHA256"] = str(verified["digest"])
    os.environ["OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION"] = "2.1.0"
    try:
        result = replay.preflight_matches(contents)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    assert result["status"] == replay.PASSED
    assert result["profile"] == "owl-rl"
    assert result["profile_matches"] is True


def test_reasoning_batches_load_each_snapshots_axioms(
    verified: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replay that reasoned over assertions alone would drop the TBox.

    ``semantic_review.review_commands`` loads each snapshot's assertions
    together with the axioms; the replay has to do the same, or its closures
    are not the ones the review compared.
    """
    recorded: list[list[dict[str, Any]]] = []
    real = replay.run_batch

    def spy(commands, settings, **kwargs):  # type: ignore[no-untyped-def]
        recorded.append([dict(command) for command in commands])
        return real(commands, settings, **kwargs)

    monkeypatch.setattr(replay, "run_batch", spy)
    report = replay.replay(
        verified["archive"],  # type: ignore[arg-type]
        verified["settings"],  # type: ignore[arg-type]
        checker=verified["checker"],  # type: ignore[arg-type]
    )
    assert report.ok
    # A reasoning batch is the one that ends in ``reason``; it must load its
    # own snapshot's assertions and then the axioms. This build's ``load``
    # takes one path per command.
    reasoning: list[list[list[str]]] = [
        [
            [str(arg) for arg in command["args"]]  # type: ignore[attr-defined]
            for command in batch
            if command["command"] == "load"
        ]
        for batch in recorded
        if any(command["command"] == "reason" for command in batch)
        and all(command["command"] != "plan" for command in batch)
    ]
    assert reasoning
    loaded = {loads[0][0]: loads for loads in reasoning}
    assert set(loaded) == {"base.ttl", "candidate.ttl"}, loaded
    for source, loads in loaded.items():
        assert loads == [[source], ["schema.ttl"]], (source, loads)


def test_a_damaged_archive_makes_the_cli_exit_nonzero(
    verified: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    """Release automation must see a failure, not an ``ok: false`` and exit 0."""
    import subprocess
    import sys as _sys

    directory = verified["archive"]
    assert isinstance(directory, Path)
    (directory / "documents" / "candidate.ttl").write_text("tampered", encoding="utf-8")
    script = STUBS.parents[1] / "scripts" / "ontology" / "replay.py"
    completed = subprocess.run(
        [_sys.executable, str(script), str(directory), "--skip-checks"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode != 0, completed.stdout
    assert '"ok": false' in completed.stdout


def test_a_certificate_from_another_run_proves_nothing(
    verified: dict[str, object],
) -> None:
    """A sound certificate about other records must not vouch for this release.

    The archived certificate is bound to the archived candidate: an operator
    who drops in a valid certificate from a different reasoning run would
    otherwise get a passing positive check and tamper probe, associating a
    proof of a different theorem with this corpus.
    """
    binding = replay._certificate_binding(
        archive.verify_archive(verified["archive"])  # type: ignore[arg-type]
    )
    assert binding["status"] == replay.PASSED

    # Import a certificate that asserts terms this candidate does not hold.
    directory = verified["archive"]
    assert isinstance(directory, Path)
    foreign = b"<http://elsewhere.example/thing>\t<http://elsewhere.example/p>\t<b>\n"
    (directory / "certificate" / "cert/asserted.tsv").write_bytes(foreign)
    contents = archive.verify_archive(directory)
    # Re-hash the member so integrity is not what is under test.
    manifest = archive.read_manifest(directory)
    for entry in manifest["members"]:
        if entry["name"] == "cert/asserted.tsv":
            entry["sha256"] = hashlib.sha256(foreign).hexdigest()
            entry["size"] = len(foreign)
    manifest["archive_sha256"] = sha256_text(
        canonical_json({k: v for k, v in manifest.items() if k != "archive_sha256"})
    )
    (directory / archive.MANIFEST_NAME).write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    contents = archive.verify_archive(directory)
    assert contents.problems == []
    binding = replay._certificate_binding(contents)
    assert binding["status"] == replay.FAILED
    assert "does not contain" in binding["reason"]


def test_a_high_risk_plan_does_not_fail_the_replay() -> None:
    """Replay must apply the review's rule, not a stricter one.

    The review passes a plan check whenever a risk score was reported, and
    handles a high score by requiring acknowledgement at approval. A replay
    that rejected it would fail an acknowledged, publishable release and
    report a spurious disagreement.
    """
    status, reason = replay._plan_verdict({"risk_score": "high"})
    assert status == replay.PASSED
    assert reason is None


def test_a_plan_with_no_risk_score_fails() -> None:
    status, reason = replay._plan_verdict({"risk_score": None})
    assert status == replay.FAILED
    assert reason is not None


def test_prefixed_turtle_terms_expand_for_certificate_binding() -> None:
    """A real export writes ``a racn:...``; the certificate uses full IRIs.

    Comparing the literal text would reject a valid certificate whose terms
    the candidate plainly contains.
    """
    from open_notebook.ontology.export import _prefix_header

    turtle = (
        "\n".join(_prefix_header("candidate"))
        + "\n<urn:racn:a> a racn:ontology_assertion .\n"
    ).encode()
    terms = replay._iri_terms(turtle)
    assert "urn:racn:ontology_assertion" in terms
    assert "http://www.w3.org/1999/02/22-rdf-syntax-ns#type" in terms


def test_a_certificate_using_export_syntax_binds(tmp_path: Path) -> None:
    from open_notebook.ontology.export import _prefix_header

    candidate = (
        "\n".join(_prefix_header("candidate"))
        + "\n<urn:racn:a> a racn:ontology_assertion .\n"
    ).encode()
    # The triple the export writes for this record: its type, expressed with
    # the ``a`` keyword and a prefixed class name, which the binding expands.
    asserted = (
        b"<urn:racn:a>\t<http://www.w3.org/1999/02/22-rdf-syntax-ns#type>\t"
        b"<urn:racn:ontology_assertion>\n"
    )
    contents = archive.ArchiveContents(
        manifest={
            "members": [
                {
                    "group": archive.GROUP_DOCUMENTS,
                    "name": "candidate.ttl",
                    "sha256": hashlib.sha256(candidate).hexdigest(),
                    "size": len(candidate),
                },
                {
                    "group": archive.GROUP_CERTIFICATE,
                    "name": "cert/asserted.tsv",
                    "sha256": hashlib.sha256(asserted).hexdigest(),
                    "size": len(asserted),
                },
            ]
        },
        members={"candidate.ttl": candidate, "cert/asserted.tsv": asserted},
    )
    binding = replay._certificate_binding(contents)
    assert binding["status"] == replay.PASSED, binding


def test_a_certificate_with_a_swapped_triple_is_not_bound() -> None:
    """The same vocabulary asserting a different statement is not this release.

    A term-set comparison accepted ``b parent a`` for a candidate holding
    ``a parent b``; the checker would then prove a consequence of a graph this
    release does not contain.
    """
    candidate = b"<urn:alice> <urn:parent> <urn:bob> .\n"
    known = replay._graph_triples(candidate)
    good = b"<urn:alice>\t<urn:parent>\t<urn:bob>\n"
    swapped = b"<urn:bob>\t<urn:parent>\t<urn:alice>\n"
    assert replay._asserted_triples(good) <= known
    assert not replay._asserted_triples(swapped) <= known


def test_baseline_reasoning_uses_the_baseline_schema(tmp_path: Path) -> None:
    """The baseline must not reason under the candidate's axioms.

    Otherwise the candidate's TBox change appears in both closures and the
    comparison hides exactly the change it exists to show.
    """
    recorded: list[list[str]] = []
    real = replay.run_batch

    def spy(commands, settings, **kwargs):  # type: ignore[no-untyped-def]
        loads = [
            str(command["args"][0])
            for command in commands
            if command["command"] == "load"
        ]
        recorded.append(loads)
        return real(commands, settings, **kwargs)

    contents = archive.ArchiveContents(
        manifest={
            "snapshot": {"id": "s"},
            "tool": {"profile": "owl-rl"},
            "members": [],
        },
        members={
            "base.ttl": b"# b\n",
            "candidate.ttl": b"# c\n",
            "schema.ttl": b"# axioms\n",
            "shapes.ttl": b"# shapes\n",
            "active-schema.ttl": b"# baseline axioms\n",
        },
    )
    import open_notebook.ontology.replay as replay_module

    original = replay_module.run_batch
    replay_module.run_batch = spy  # type: ignore[assignment]
    try:
        replay_module.replay_checks(
            contents,
            OntologySettings(enabled=True, verifier_path=str(tmp_path / "missing")),
        )
    finally:
        replay_module.run_batch = original
    assert ["base.ttl", "active-schema.ttl"] in recorded
    assert ["candidate.ttl", "schema.ttl"] in recorded


def test_a_typed_literal_parses_into_the_graph() -> None:
    """The export writes ``"0.9"^^xsd:double``; binding must see it."""
    from open_notebook.ontology.export import _prefix_header

    document = (
        "\n".join(_prefix_header("c"))
        + '\n<urn:racn:a> <urn:racn:field/x> "0.9"^^xsd:double .\n'
    ).encode()
    triples = replay._graph_triples(document)
    assert triples == {
        (
            "<urn:racn:a>",
            "<urn:racn:field/x>",
            '"0.9"^^<http://www.w3.org/2001/XMLSchema#double>',
        )
    }
