import hashlib
import json
from pathlib import Path

import pytest

from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.verifier import VerifierRun, retain_artifacts

CERTIFICATE_NAMES = [
    "base-closure.ttl",
    "candidate-closure.ttl",
    "cert/asserted.tsv",
    "cert/derivations.tsv",
    "cert/asserted.sha256",
    "cert/scope.tsv",
]


def make_run(tmp_path: Path) -> VerifierRun:
    scratch = tmp_path / "scratch/run-test"
    scratch.mkdir(parents=True, mode=0o700)
    (scratch / "cert").mkdir()
    contents = {
        "base-closure.ttl": b"base\n",
        "candidate-closure.ttl": b"candidate\n",
        "cert/asserted.tsv": b"<s>\t<p>\t<o>\n",
        "cert/derivations.tsv": b"rdfs2\t<s>\t<p>\t<o>\n",
        "cert/asserted.sha256": b"digest\n",
        "cert/scope.tsv": b"oo-scope/1\ngraph\t*\n",
    }
    for name, content in contents.items():
        (scratch / name).write_bytes(content)
    return VerifierRun(
        scratch_path=scratch,
        records=[],
        exit_code=0,
        stdout="",
        stderr="",
        tool_version="2.1.0",
        tool_sha256="a" * 64,
        profile="owl-rl",
    )


def test_handoff_copies_hashes_and_keeps_scratch_until_close(tmp_path: Path):
    run = make_run(tmp_path)
    destination = tmp_path / "durable/evidence"

    manifest = retain_artifacts(run, destination, CERTIFICATE_NAMES)

    assert run.scratch_path.is_dir()
    assert manifest["tool_version"] == "2.1.0"
    assert manifest["tool_sha256"] == "a" * 64
    assert manifest["profile"] == "owl-rl"
    assert [item["name"] for item in manifest["artifacts"]] == CERTIFICATE_NAMES
    for item in manifest["artifacts"]:
        copied = destination / item["name"]
        content = copied.read_bytes()
        assert content == (run.scratch_path / item["name"]).read_bytes()
        assert item["size"] == len(content)
        assert item["sha256"] == hashlib.sha256(content).hexdigest()
    assert str(run.scratch_path) not in json.dumps(manifest)
    assert str(tmp_path) not in json.dumps(manifest)

    run.close()
    assert not run.scratch_path.exists()
    assert (destination / "cert/derivations.tsv").is_file()


def test_missing_artifact_fails_without_closing_run(tmp_path: Path):
    run = make_run(tmp_path)

    with pytest.raises(ConfigurationError, match="missing"):
        retain_artifacts(run, tmp_path / "out", ["missing.ttl"])

    assert run.scratch_path.is_dir()
    run.close()


@pytest.mark.parametrize(
    "name", ["/absolute.ttl", "../escape", "https://example.org/x", "C:\\x"]
)
def test_handoff_rejects_escaping_artifact_names(tmp_path: Path, name: str):
    run = make_run(tmp_path)

    with pytest.raises(ConfigurationError):
        retain_artifacts(run, tmp_path / "out", [name])
    run.close()


def test_handoff_rejects_symlink_file_and_parent(tmp_path: Path):
    run = make_run(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("not an artifact")
    (run.scratch_path / "cert/link.tsv").symlink_to(outside / "secret")

    with pytest.raises(ConfigurationError):
        retain_artifacts(run, tmp_path / "out", ["cert/link.tsv"])

    (run.scratch_path / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ConfigurationError):
        retain_artifacts(run, tmp_path / "out", ["linked/secret"])
    assert run.scratch_path.is_dir()
    run.close()


def test_handoff_rejects_destination_inside_scratch(tmp_path: Path):
    run = make_run(tmp_path)

    with pytest.raises(ConfigurationError, match="destination"):
        retain_artifacts(run, run.scratch_path / "artifacts", CERTIFICATE_NAMES)
    run.close()


def test_handoff_does_not_clobber_existing_evidence(tmp_path: Path):
    run = make_run(tmp_path)
    destination = tmp_path / "out"
    destination.mkdir()
    (destination / "base-closure.ttl").write_text("original evidence")

    with pytest.raises(ConfigurationError):
        retain_artifacts(run, destination, CERTIFICATE_NAMES)

    assert (destination / "base-closure.ttl").read_text() == "original evidence"
    assert run.scratch_path.is_dir()
    run.close()


def test_handoff_rejects_duplicate_names_and_closed_run(tmp_path: Path):
    run = make_run(tmp_path)

    with pytest.raises(ConfigurationError, match="Duplicate"):
        retain_artifacts(
            run,
            tmp_path / "out",
            ["cert//asserted.tsv", "cert/asserted.tsv"],
        )

    run.close()
    with pytest.raises(ConfigurationError, match="closed"):
        retain_artifacts(run, tmp_path / "out", CERTIFICATE_NAMES)
