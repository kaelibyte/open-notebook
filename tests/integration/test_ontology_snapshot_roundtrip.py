"""Round-trip an exported snapshot through Open Ontologies v2.1.0.

The export of a published snapshot is handed to the pinned verifier exactly
as an operator would hand it over: ``load`` parses it, ``validate`` checks it
and ``stats`` reads it back. That proves the exported Turtle is a real
ontology document rather than text only this project can read.

The test needs a database and the pinned binary:

    OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH=/path/to/open-ontologies
    SURREAL_URL=ws://127.0.0.1:8000/rpc

Without them it skips; ``OPEN_NOTEBOOK_ONTOLOGY_REQUIRE_V210=1`` turns a
missing requirement into a failure for the dedicated workflow.
"""

import hashlib
import json
import os
import secrets
from pathlib import Path

import pytest

from open_notebook.ontology import export
from open_notebook.ontology.config import OntologySettings
from open_notebook.ontology.models import sha256_text
from open_notebook.ontology.repository import (
    MAPPING_VERSION,
    SHAPES_VERSION,
    create_corpus,
    publish_snapshot,
    read_snapshot_items,
    stage_batch,
)
from open_notebook.ontology.verifier import (
    VerifierCommand,
    VerifierProvenance,
    run_batch,
)
from tests.ontology import dbsupport
from tests.ontology.fixtures import build_corpus_items

pytestmark = [pytest.mark.integration]

ROOT = Path(__file__).parents[2]
LOCK = json.loads((ROOT / "deploy/ontology/verifier.lock").read_text())


def _required() -> bool:
    return os.getenv("OPEN_NOTEBOOK_ONTOLOGY_REQUIRE_V210") == "1"


def _missing(message: str) -> None:
    if _required():
        pytest.fail(message)
    pytest.skip(message)


def _platform_key() -> str:
    import platform
    import sys

    machine = platform.machine().lower()
    if sys.platform == "linux" and machine in {"x86_64", "amd64"}:
        return "linux-x86_64"
    if sys.platform == "darwin" and machine in {"arm64", "aarch64"}:
        return "darwin-aarch64"
    if sys.platform == "darwin" and machine == "x86_64":
        return "darwin-x86_64"
    if sys.platform == "win32" and machine in {"x86_64", "amd64"}:
        return "windows-x86_64"
    _missing(f"No pinned Open Ontologies asset for {sys.platform}/{machine}")
    raise AssertionError("unreachable: _missing always skips or fails")


def _settings(tmp_path: Path) -> OntologySettings:
    supplied = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH")
    if not supplied:
        _missing("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH is required")
    asset = LOCK["assets"][_platform_key()]
    binary = Path(str(supplied)).resolve()
    if not binary.is_file():
        _missing(f"Pinned verifier is unavailable: {binary}")
    actual = hashlib.sha256(binary.read_bytes()).hexdigest()
    if actual != asset["sha256"]:
        pytest.fail(f"Verifier digest mismatch: {actual}")
    return OntologySettings(
        enabled=True,
        verifier_path=str(binary),
        verifier_sha256=asset["sha256"],
        verifier_version="2.1.0",
        verifier_scratch_root=tmp_path / "scratch",
    )


def test_exported_snapshot_round_trips_through_v210(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    dbsupport.migrate()
    seed = dbsupport.seed_notebooks_and_sources()
    # A unique corpus: a fixed key would inherit the pointer of an earlier
    # run in the same database.
    corpus = f"ontology_corpus:roundtrip{secrets.token_hex(4)}"
    dbsupport.run(create_corpus("Round trip", corpus_key=corpus))

    items = build_corpus_items(corpus, source=seed["source_a"])
    staged = dbsupport.run(
        stage_batch(
            corpus,
            [seed["notebook_a"]],
            items,
            expected_item_count=len(items),
        )
    )
    published = dbsupport.run(
        publish_snapshot(
            corpus,
            staged["snapshot_id"],
            notebook_ids=[seed["notebook_a"]],
            expected_item_count=len(items),
            expected_binding_generation=0,
        )
    )
    records = dbsupport.run(
        read_snapshot_items(published.snapshot_id, [seed["notebook_a"]])
    )
    result = export.build_export(
        corpus_id=corpus,
        snapshot_id=published.snapshot_id,
        scope=[seed["notebook_a"]],
        mapping_version=MAPPING_VERSION,
        shapes_version=SHAPES_VERSION,
        candidate=records,
    )

    # The manifest is what a reviewer checks before trusting the documents.
    manifest = json.loads(result.manifest)
    for name, payload in result.files().items():
        if name == "manifest.json":
            continue
        assert manifest["digests"][name] == sha256_text(payload.decode("utf-8"))

    provenance = VerifierProvenance(
        input_snapshot_ids=(published.snapshot_id,),
        input_export_digests=result.digests,
        shapes_version=SHAPES_VERSION,
        mapping_version=MAPPING_VERSION,
    )
    run = run_batch(
        [
            VerifierCommand("load", ("candidate.ttl",)),
            VerifierCommand("validate", ("candidate.ttl",)),
            VerifierCommand("stats", ()),
        ],
        settings,
        input_files={
            "candidate.ttl": result.candidate.encode("utf-8"),
            "base.ttl": result.base.encode("utf-8"),
            "shapes.ttl": result.shapes.encode("utf-8"),
            "manifest.json": result.manifest.encode("utf-8"),
        },
        provenance=provenance,
    )
    try:
        assert run.exit_code == 0, run.stderr
        assert run.tool_version.startswith("2.1.0")
        assert run.provenance.as_manifest()["input_snapshot_ids"] == [
            published.snapshot_id
        ]
        assert run.records
    finally:
        run.close()
