"""Real Open Ontologies v2.1.0 tests.

Assets are supplied locally instead of downloaded during the test. Set
OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH and OPEN_NOTEBOOK_ONTOLOGY_TEST_OO_CERT.
OPEN_NOTEBOOK_ONTOLOGY_TEST_SHASUMS optionally points at the official SHASUMS.txt.
Set OPEN_NOTEBOOK_ONTOLOGY_REQUIRE_V210=1 in the dedicated workflow to turn every
missing asset or checksum file into a failure rather than a skip.
"""

import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

from open_notebook.ontology.config import OntologySettings
from open_notebook.ontology.verifier import (
    VerifierProvenance,
    preflight_verifier,
    retain_artifacts,
    run_batch,
)

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]
LOCK = json.loads((ROOT / "deploy/ontology/verifier.lock").read_text())
BASE = """@prefix ex: <http://example.org/> .
ex:alice a ex:Person ; ex:hasParent ex:bob .
ex:agentProbe a ex:Agent .
"""
CANDIDATE = """@prefix ex: <http://example.org/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:alice a ex:Person ; ex:hasParent ex:bob .
ex:agentProbe a ex:Agent .
ex:hasParent rdfs:domain ex:Agent .
"""
SHAPES = """@prefix ex: <http://example.org/> .
@prefix sh: <http://www.w3.org/ns/shacl#> .
ex:PersonShape a sh:NodeShape ;
    sh:targetClass ex:Person ;
    sh:property [ sh:path ex:hasParent ; sh:minCount 1 ] .
"""
INVALID = """@prefix ex: <http://example.org/> .
ex:mallory a ex:Person .
"""
CERTIFICATE_FILES = [
    "cert/asserted.tsv",
    "cert/asserted.sha256",
    "cert/derivations.tsv",
    "cert/scope.tsv",
]


def _required() -> bool:
    return os.getenv("OPEN_NOTEBOOK_ONTOLOGY_REQUIRE_V210") == "1"


def _missing(message: str) -> None:
    if _required():
        pytest.fail(message)
    pytest.skip(message)


def _host_platform() -> str:
    machine = platform.machine().lower()
    if sys_platform() == "linux" and machine in {"x86_64", "amd64"}:
        return "linux-x86_64"
    if sys_platform() == "darwin" and machine in {"arm64", "aarch64"}:
        return "darwin-aarch64"
    if sys_platform() == "darwin" and machine == "x86_64":
        return "darwin-x86_64"
    if sys_platform() == "win32" and machine in {"x86_64", "amd64"}:
        return "windows-x86_64"
    pytest.fail(f"No pinned Open Ontologies asset for {sys_platform()}/{machine}")


def sys_platform() -> str:
    import sys

    return sys.platform


def _verify_asset(path: Path, asset: dict) -> None:
    if not path.is_file():
        _missing(f"Pinned asset is unavailable: {path}")
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != asset["sha256"]:
        pytest.fail(f"Asset digest mismatch for {asset['name']}: {actual}")


def _verifier(tmp_path: Path) -> tuple[Path, OntologySettings]:
    supplied = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH")
    if not supplied:
        _missing("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH is required for the v2.1.0 test")
    asset = LOCK["assets"][_host_platform()]
    binary = Path(str(supplied)).resolve()
    _verify_asset(binary, asset)
    configured_digest = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SHA256")
    if configured_digest and configured_digest.lower() != asset["sha256"]:
        pytest.fail("Configured verifier digest does not match the v2.1.0 lock")
    return binary, OntologySettings(
        enabled=True,
        verifier_path=str(binary),
        verifier_sha256=asset["sha256"],
        verifier_version="2.1.0",
        verifier_scratch_root=tmp_path / "scratch",
    )


def _checker() -> Path:
    supplied = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_TEST_OO_CERT")
    if not supplied:
        _missing(
            "OPEN_NOTEBOOK_ONTOLOGY_TEST_OO_CERT is required for certificate verification"
        )
    if _host_platform() != "linux-x86_64":
        _missing("The v2.1.0 release ships oo-cert only for Linux x86-64")
    checker = Path(str(supplied)).resolve()
    _verify_asset(checker, LOCK["certificate_checker"]["linux-x86_64"])
    return checker


def _record(run, command: str) -> dict:
    return next(
        record["result"] for record in run.records if record["command"] == command
    )


def _candidate_certificate(
    tmp_path: Path,
    settings: OntologySettings,
    provenance: VerifierProvenance | None = None,
):
    run = run_batch(
        [
            {"command": "load", "args": ["candidate.ttl"]},
            {
                "command": "reason",
                "args": ["--profile", "owl-rl", "--certificate", "cert"],
            },
            {"command": "save", "args": ["candidate-closure.ttl"]},
        ],
        settings,
        input_files={"candidate.ttl": CANDIDATE},
        provenance=provenance,
    )
    assert run.exit_code == 0
    destination = tmp_path / "retained-candidate"
    manifest = retain_artifacts(
        run,
        destination,
        ["candidate-closure.ttl", *CERTIFICATE_FILES],
    )
    return run, destination, manifest


def test_official_shasums_match_lock():
    supplied = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_TEST_SHASUMS")
    if not supplied:
        _missing(
            "OPEN_NOTEBOOK_ONTOLOGY_TEST_SHASUMS is required for SHASUMS verification"
        )
    path = Path(str(supplied))
    if not path.is_file():
        _missing(f"Official SHASUMS.txt is unavailable: {path}")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == LOCK["shasums"]["sha256"]
    official = {}
    for line in path.read_text().splitlines():
        digest, name = line.split(None, 1)
        official[name] = digest
    for asset in LOCK["assets"].values():
        assert official[asset["name"]] == asset["sha256"]
    checker = LOCK["certificate_checker"]["linux-x86_64"]
    assert official[checker["name"]] == checker["sha256"]


def test_real_v210_four_shapes_closures_and_handoff(tmp_path: Path):
    _, settings = _verifier(tmp_path)
    preflight = preflight_verifier(settings)
    assert preflight.version == "2.1.0"

    plan = run_batch(
        [
            {"command": "load", "args": ["base.ttl"]},
            {"command": "plan", "args": ["candidate.ttl"]},
        ],
        settings,
        input_files={"base.ttl": BASE, "candidate.ttl": CANDIDATE},
    )
    assert plan.exit_code == 0
    plan_result = _record(plan, "plan")
    assert plan_result["risk_score"] in {"low", "medium", "high"}
    conservativity = plan_result["conservativity"]
    assert conservativity["ran"] is True
    assert (
        conservativity["conservativity_verdict"] == "not_conservative_under_rule_table"
    )
    assert any(
        row.get("rule") == "rdfs2"
        for row in conservativity["new_consequences_over_old_signature"]
    )
    plan.close()

    flag_first = run_batch(
        [
            {"command": "load", "args": ["base.ttl"]},
            {"command": "save", "args": ["--format", "ntriples", "flag-first.nt"]},
            {"command": "plan", "args": ["--no-conservativity", "candidate.ttl"]},
            {
                "command": "convert",
                "args": ["--to", "ntriples", "--output", "converted.nt", "base.ttl"],
            },
        ],
        settings,
        input_files={"base.ttl": BASE, "candidate.ttl": CANDIDATE},
    )
    assert flag_first.exit_code == 0
    assert _record(flag_first, "save")["path"] == "flag-first.nt"
    assert (flag_first.scratch_path / "flag-first.nt").is_file()
    assert (flag_first.scratch_path / "converted.nt").is_file()
    assert not (flag_first.scratch_path / "--format").exists()
    assert _record(flag_first, "plan")["conservativity"]["ran"] is False
    flag_first.close()

    verified_flag_first = run_batch(
        [
            {"command": "load", "args": ["candidate.ttl"]},
            {"command": "shacl", "args": ["--verified", "shapes.ttl"]},
        ],
        settings,
        input_files={"candidate.ttl": CANDIDATE, "shapes.ttl": SHAPES},
    )
    verified_result = _record(verified_flag_first, "shacl")
    if verified_flag_first.exit_code == 0:
        assert verified_result["conforms"] is True
    else:
        assert verified_result["verified"] is False
        assert "oo-shacl" in verified_result["error"]
    verified_flag_first.close()

    passing = run_batch(
        [
            {"command": "load", "args": ["candidate.ttl"]},
            {"command": "shacl", "args": ["shapes.ttl"]},
        ],
        settings,
        input_files={"candidate.ttl": CANDIDATE, "shapes.ttl": SHAPES},
    )
    assert passing.exit_code == 0
    assert _record(passing, "shacl")["conforms"] is True
    passing.close()

    failing = run_batch(
        [
            {"command": "load", "args": ["candidate.ttl"]},
            {"command": "load", "args": ["invalid.ttl"]},
            {"command": "shacl", "args": ["shapes.ttl"]},
        ],
        settings,
        input_files={
            "candidate.ttl": CANDIDATE,
            "invalid.ttl": INVALID,
            "shapes.ttl": SHAPES,
        },
    )
    assert failing.exit_code == 0
    assert _record(failing, "shacl")["conforms"] is False
    assert _record(failing, "shacl")["violation_count"] == 1
    failing.close()

    base = run_batch(
        [
            {"command": "load", "args": ["base.ttl"]},
            {"command": "reason", "args": ["--profile", "owl-rl"]},
            {"command": "save", "args": ["base-closure.ttl"]},
        ],
        settings,
        input_files={"base.ttl": BASE},
    )
    assert base.exit_code == 0
    assert _record(base, "reason")["fixpoint_reached"] is True
    base_manifest = retain_artifacts(
        base, tmp_path / "retained-base", ["base-closure.ttl"]
    )
    assert base_manifest["profile"] == "owl-rl"
    base.close()

    provenance = VerifierProvenance(
        input_snapshot_ids=("snapshot:base", "snapshot:candidate"),
        input_export_digests={
            "base": hashlib.sha256(BASE.encode()).hexdigest(),
            "candidate": hashlib.sha256(CANDIDATE.encode()).hexdigest(),
        },
        shapes_version="shapes-v1",
        mapping_version="mapping-v1",
    )
    candidate, retained, manifest = _candidate_certificate(
        tmp_path, settings, provenance
    )
    reason = _record(candidate, "reason")
    assert reason["fixpoint_reached"] is True
    assert reason["inferred_count"] >= 1
    assert reason["certificate"]["format"] == "oo-cert/1"
    assert manifest["tool_version"] == "2.1.0"
    assert manifest["tool_sha256"] == LOCK["assets"][_host_platform()]["sha256"]
    assert manifest["profile"] == "owl-rl"
    assert manifest["provenance"] == {
        "input_snapshot_ids": ["snapshot:base", "snapshot:candidate"],
        "input_export_digests": {
            "base": hashlib.sha256(BASE.encode()).hexdigest(),
            "candidate": hashlib.sha256(CANDIDATE.encode()).hexdigest(),
        },
        "shapes_version": "shapes-v1",
        "mapping_version": "mapping-v1",
    }
    assert str(candidate.scratch_path) not in json.dumps(manifest)
    asserted = retained / "cert/asserted.tsv"
    assert (
        hashlib.sha256(asserted.read_bytes()).hexdigest()
        == (retained / "cert/asserted.sha256").read_text().strip()
    )
    assert "rdfs2" in (retained / "cert/derivations.tsv").read_text()
    assert "oo-scope/1" in (retained / "cert/scope.tsv").read_text()
    base_closure = (tmp_path / "retained-base/base-closure.ttl").read_text()
    candidate_closure = (retained / "candidate-closure.ttl").read_text()
    new_inference = "<http://example.org/alice> a <http://example.org/Agent>"
    assert new_inference in candidate_closure
    assert new_inference not in base_closure
    candidate.close()


def test_real_v210_oo_cert_accepts_and_rejects_tampering(tmp_path: Path):
    checker = _checker()
    _, settings = _verifier(tmp_path)
    run, retained, _ = _candidate_certificate(tmp_path, settings)

    valid = subprocess.run(
        [
            str(checker),
            str(retained / "cert/asserted.tsv"),
            str(retained / "cert/derivations.tsv"),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={},
    )
    assert valid.returncode == 0, valid.stderr
    verdict = json.loads(valid.stdout)
    assert verdict["ok"] is True
    assert verdict["theorem"] == "OOCert.certificate_sound"

    tampered = tmp_path / "tampered-cert"
    shutil.copytree(retained / "cert", tampered)
    derivations = tampered / "derivations.tsv"
    derivations.write_text(
        derivations.read_text().replace(
            "<http://example.org/Agent>", "<http://example.org/Enemy>", 1
        )
    )
    forged = subprocess.run(
        [
            str(checker),
            str(tampered / "asserted.tsv"),
            str(tampered / "derivations.tsv"),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={},
    )
    assert forged.returncode == 1
    assert json.loads(forged.stdout)["ok"] is False
    run.close()
