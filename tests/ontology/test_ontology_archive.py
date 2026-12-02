"""Tests for the verification archive: write, verify, and tamper detection.

An archive is what makes a release replayable later, so the properties under
test are immutability (a second write never overwrites a release), integrity
(every member re-hashes), and refusal (a document that disagrees with the
digests the review was approved under never gets archived).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from open_notebook.ontology import archive

DOCUMENTS = {
    "base.ttl": "# baseline\n",
    "candidate.ttl": "@prefix ex: <http://example.org/> .\nex:a a ex:B .\n",
    "schema.ttl": "# axioms\n",
    "shapes.ttl": "# shapes\n",
}


def _digests(documents: dict[str, str]) -> dict[str, str]:
    return {
        name: hashlib.sha256(text.encode("utf-8")).hexdigest()
        for name, text in documents.items()
    }


def _snapshot(**overrides: object) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "id": "snapshot:abc",
        "active_id": "snapshot:base",
        "corpus_id": "corpus:1",
        "scope_sha256": "a" * 64,
        "shapes_version": "shapes-v1",
        "mapping_version": "mapping-v1",
    }
    snapshot.update(overrides)
    return snapshot


def _write(tmp_path: Path, **overrides: object) -> tuple[Path, dict[str, Any]]:
    arguments: dict[str, object] = {
        "snapshot": _snapshot(),
        "scope": ["notebook:1", "notebook:2"],
        "documents": DOCUMENTS,
        "export_digests": _digests(DOCUMENTS),
        "tool_version": "2.1.0",
        "tool_sha256": "f" * 64,
        "profile": "owl-rl",
        "checker": {
            "name": "oo-cert-x86_64-unknown-linux-gnu",
            "sha256": "e" * 64,
            "platform": "linux-x86_64",
        },
    }
    arguments.update(overrides)
    directory = tmp_path / "archive"
    manifest = archive.write_archive(directory, **arguments)  # type: ignore[arg-type]
    return directory, manifest


def test_archive_round_trips_every_document(tmp_path: Path) -> None:
    directory, manifest = _write(tmp_path)
    assert manifest["format"] == archive.ARCHIVE_FORMAT
    contents = archive.verify_archive(directory)
    assert contents.problems == []
    assert contents.snapshot_id == "snapshot:abc"
    assert contents.active_snapshot_id == "snapshot:base"
    assert contents.file("candidate.ttl") == DOCUMENTS["candidate.ttl"].encode()
    for name in archive.EXPORT_MEMBERS:
        assert (
            hashlib.sha256(contents.file(name)).hexdigest() == _digests(DOCUMENTS)[name]
        )


def test_archive_records_scope_and_versions(tmp_path: Path) -> None:
    directory, _ = _write(tmp_path)
    contents = archive.verify_archive(directory)
    snapshot = contents.manifest["snapshot"]
    assert snapshot["scope"] == ["notebook:1", "notebook:2"]
    assert snapshot["shapes_version"] == "shapes-v1"
    assert snapshot["mapping_version"] == "mapping-v1"
    assert contents.manifest["tool"]["verifier"] == {
        "version": "2.1.0",
        "sha256": "f" * 64,
    }
    assert contents.manifest["tool"]["profile"] == "owl-rl"
    assert contents.manifest["tool"]["checker"]["platform"] == "linux-x86_64"


def test_a_modified_document_is_detected(tmp_path: Path) -> None:
    directory, _ = _write(tmp_path)
    (directory / "documents" / "candidate.ttl").write_text(
        "ex:tampered", encoding="utf-8"
    )
    contents = archive.verify_archive(directory)
    assert not contents.ok
    assert any("candidate.ttl" in problem for problem in contents.problems)


def test_a_removed_document_is_detected(tmp_path: Path) -> None:
    directory, _ = _write(tmp_path)
    (directory / "documents" / "shapes.ttl").unlink()
    contents = archive.verify_archive(directory)
    assert not contents.ok
    assert any("shapes.ttl" in problem for problem in contents.problems)


def test_a_modified_manifest_is_detected(tmp_path: Path) -> None:
    directory, _ = _write(tmp_path)
    path = directory / archive.MANIFEST_NAME
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["snapshot"]["scope"] = ["notebook:99"]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(archive.ArchiveError, match="modified"):
        archive.read_manifest(directory)


def test_an_archive_is_never_overwritten(tmp_path: Path) -> None:
    directory, _ = _write(tmp_path)
    with pytest.raises(archive.ArchiveError):
        _write(tmp_path)


def test_a_document_that_disagrees_with_its_digest_is_refused(tmp_path: Path) -> None:
    digests = _digests(DOCUMENTS)
    digests["candidate.ttl"] = "0" * 64
    with pytest.raises(archive.ArchiveError, match="does not match its digest"):
        _write(tmp_path, export_digests=digests)


def test_a_missing_export_document_is_refused(tmp_path: Path) -> None:
    documents = dict(DOCUMENTS)
    documents.pop("base.ttl")
    with pytest.raises(archive.ArchiveError, match="base.ttl"):
        _write(tmp_path, documents=documents)


def test_the_same_inputs_produce_the_same_archive_identity(tmp_path: Path) -> None:
    first, one = _write(tmp_path / "one")
    second, two = _write(tmp_path / "two")
    assert one["archive_sha256"] == two["archive_sha256"]
    assert first != second


def test_a_certificate_is_recorded_as_members(tmp_path: Path) -> None:
    directory, manifest = _write(
        tmp_path,
        certificate={
            "cert/asserted.tsv": "<a>\t<p>\t<b>\n",
            "cert/derivations.tsv": "rdfs2\t<a>\t<b>\n",
        },
    )
    assert manifest["certificate"]["status"] == "emitted"
    assert sorted(manifest["certificate"]["members"]) == [
        "cert/asserted.tsv",
        "cert/derivations.tsv",
    ]
    assert archive.verify_archive(directory).problems == []


def test_an_unexpected_certificate_member_is_refused(tmp_path: Path) -> None:
    with pytest.raises(archive.ArchiveError, match="unexpected certificate member"):
        _write(tmp_path, certificate={"cert/secret.key": "nope"})


def test_a_path_that_escapes_the_archive_is_refused(tmp_path: Path) -> None:
    with pytest.raises(archive.ArchiveError):
        _write(tmp_path, certificate={"../escape.tsv": "x"})


def test_compare_bundles_names_each_difference(tmp_path: Path) -> None:
    directory, manifest = _write(tmp_path)
    released = json.loads(json.dumps(manifest))
    assert archive.compare_bundles(manifest, released) == []
    released["snapshot"]["scope"] = ["notebook:9"]
    released["export_digests"]["candidate.ttl"] = "0" * 64
    released["tool"]["verifier"]["sha256"] = "1" * 64
    differences = archive.compare_bundles(manifest, released)
    assert any("snapshot.scope" in item for item in differences)
    assert any("export_digests.candidate.ttl" in item for item in differences)
    assert any("tool" in item for item in differences)
