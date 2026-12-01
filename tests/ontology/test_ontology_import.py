"""Import a local file collection with page-aware extraction (issue #19).

Every test here runs against a real SurrealDB v2 (see ``conftest.py``): the
identities the acceptance criteria turn on are record keys and links, and a
mock would not show whether a replay overwrites or duplicates them. Parsing is
real too: the fixtures are the synthetic documents in ``documents.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from open_notebook.exceptions import InvalidInputError, NotFoundError
from open_notebook.ontology import importer
from open_notebook.ontology import manifest as manifest_module
from open_notebook.ontology import repository as repo
from open_notebook.ontology.extraction import ExtractionFailed
from open_notebook.ontology.models import StagedItem
from tests.ontology import dbsupport
from tests.ontology.documents import office_docx, standard_pdf

pytestmark = pytest.mark.usefixtures("surreal")

CORPUS = "ontology_corpus:importtestscorpus"


def _count(table: str, where: str | None = None) -> int:
    clause = f" WHERE {where}" if where else ""
    rows = dbsupport.query(f"SELECT count() AS count FROM {table}{clause} GROUP ALL;")
    if not rows:
        return 0
    return int(rows[0]["count"]) if isinstance(rows, list) else int(rows["count"])


def _seed() -> dict[str, str]:
    seed = dbsupport.seed_notebooks_and_sources()
    dbsupport.run(repo.create_corpus("Import test", corpus_key=CORPUS))
    return seed


def _manifest(items: list[dict[str, Any]], **extra: Any) -> manifest_module.Manifest:
    return manifest_module.parse_manifest({"corpus": CORPUS, "items": items, **extra})


def _options(seed: dict[str, str], **overrides: Any) -> importer.ImportOptions:
    values: dict[str, Any] = {
        "corpus": CORPUS,
        "notebook_ids": [seed["notebook_a"]],
        "extraction": importer.options_from_settings(_Settings()),
    }
    values.update(overrides)
    return importer.ImportOptions(**values)


class _Settings:
    """The extraction settings one import runs with (no converter, no OCR)."""

    office_converter = None
    office_converter_args: tuple[str, ...] = ()
    office_converter_timeout_seconds = 120
    ocr_engine = "none"
    ocr_languages = None
    ocr_min_chars_per_page = 32
    ocr_dpi = 200


def _run(
    root: Path,
    manifest: manifest_module.Manifest,
    options: importer.ImportOptions,
    *,
    extract: Any = None,
) -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        job = await importer.start_import(
            manifest=manifest,
            manifest_key="manifest.json",
            manifest_sha256="0" * 64,
            options=options,
            operator_id="engineer-test",
        )
        kwargs: dict[str, Any] = {}
        if extract is not None:
            kwargs["extract"] = extract
        return await importer.run_import(
            job_id=job["job_id"],
            root=root,
            manifest=manifest,
            manifest_sha256="0" * 64,
            options=options,
            operator_id="engineer-test",
            **kwargs,
        )

    return dbsupport.run(go())


def _items_by_key(job: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["key"]: item for item in job["report"]["items"]}


def _counts(job: dict[str, Any]) -> dict[str, int]:
    return dict(job["report"]["counts"])


# --------------------------------------------------------------------------
# Repeatability


def test_repeating_an_import_keeps_identities_and_counts(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    office_docx(tmp_path / "annex.docx")
    manifest = _manifest(
        [
            {"key": "spec.pdf", "collection": "customer"},
            {"key": "annex.docx", "collection": "internal"},
        ]
    )
    first = _run(tmp_path, manifest, _options(seed))
    assert first["status"] == "succeeded", first["report"]
    assert first["document_count"] == 2
    assert first["reference_count"] == 2
    assert _counts(first) == {
        "created": 2,
        "failed": 0,
        "reextracted": 0,
        "reused": 0,
        "skipped": 0,
    }
    first_items = _items_by_key(first)
    snapshots = {k: v["extraction_key"] for k, v in first_items.items()}
    sources = {k: v["source_id"] for k, v in first_items.items()}
    assets = _count("ontology_source_asset")
    segments = _count("ontology_segment")
    sources_before = _count("source")

    second = _run(tmp_path, manifest, _options(seed))
    assert second["status"] == "succeeded"
    assert _counts(second) == {
        "created": 0,
        "failed": 0,
        "reextracted": 0,
        "reused": 2,
        "skipped": 0,
    }
    assert second["document_count"] == 2
    second_items = _items_by_key(second)
    for key, item in second_items.items():
        assert item["source_id"] == sources[key]
        assert item["extraction_key"] == snapshots[key]
        assert item["extract_sha256"] == first_items[key]["extract_sha256"]
        assert item["segment_count"] == first_items[key]["segment_count"]
    # A replay adds no Source and no second copy of an asset or a segment.
    assert _count("source") == sources_before
    assert _count("ontology_source_asset") == assets
    assert _count("ontology_segment") == segments


def test_changed_bytes_become_a_new_asset_version(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    manifest = _manifest([{"key": "spec.pdf"}])
    first = _run(tmp_path, manifest, _options(seed))
    first_item = _items_by_key(first)["spec.pdf"]
    assets_before = _count("ontology_source_asset")
    # Change one clause's number: the bytes, the digest and the extract change.
    page = standard_pdf(tmp_path / "spec.pdf")
    page.write_bytes(page.read_bytes().replace(b"4.3.2", b"4.3.3"))
    second = _run(tmp_path, manifest, _options(seed))
    second_item = _items_by_key(second)["spec.pdf"]
    assert _counts(second)["created"] == 1
    assert second_item["store_sha256"] != first_item["store_sha256"]
    assert second_item["asset_key"] != first_item["asset_key"]
    assert second_item["extraction_key"] != first_item["extraction_key"]
    assert _count("ontology_source_asset") == assets_before + 1
    # The earlier asset version and the Source bound to it are untouched.
    assert (
        _count("ontology_source_asset", f"asset_key = '{first_item['asset_key']}'") == 1
    )
    assert (
        _count(
            "source",
            f"id = type::thing('source', '{first_item['source_id'].split(':')[1]}')",
        )
        == 1
    )


def _many_segment_extract(segments: int):
    """An extractor that returns ``segments`` paragraphs, for the batch cap."""
    from open_notebook.ontology.extraction import ExtractionResult, Segment

    async def extract(path, *, options):
        del path, options
        return ExtractionResult(
            parser="synthetic",
            parser_version="1",
            media_type="text/plain",
            segments=[
                Segment(
                    ordinal=index,
                    kind="paragraph",
                    text=f"Line {index} of a large file.",
                )
                for index in range(1, segments + 1)
            ],
        )

    return extract


def test_a_document_larger_than_one_transaction_imports_whole(surreal, tmp_path):
    """A 401-segment document is staged in several batches, not refused.

    The repository stages at most 500 records per transaction, so a document
    that produces more than that is written as several guarded batches under
    one extraction. The item must be ``created``, every segment must land, and
    the Source must have a binding, which is what an earlier attempt left out.
    """
    seed = _seed()
    (tmp_path / "large.txt").write_text("42 large file\n", encoding="utf-8")
    job = _run(
        tmp_path,
        _manifest([{"key": "large.txt"}]),
        _options(seed),
        extract=_many_segment_extract(401),
    )
    item = _items_by_key(job)["large.txt"]
    assert item["outcome"] == "created", item
    assert item["segment_count"] == 401
    assert job["status"] == "succeeded"
    assert _count("ontology_segment") == 401
    assert _count("ontology_extraction", "status = 'complete'") == 1
    assert _count("ontology_source_binding") == 1
    assert job["report"]["batches"][0]["transactions"] == 2

    # A replay of the same bytes reuses the extraction and stages nothing new.
    again = _run(
        tmp_path,
        _manifest([{"key": "large.txt"}]),
        _options(seed),
        extract=_many_segment_extract(401),
    )
    assert _counts(again)["reused"] == 1
    assert _count("ontology_segment") == 401


def test_an_interrupted_large_document_is_never_marked_complete(surreal, tmp_path):
    """A later batch that fails leaves the extraction visibly incomplete."""
    from open_notebook.ontology import repository as ontology_repo

    seed = _seed()
    (tmp_path / "split.txt").write_text("Split document\n", encoding="utf-8")
    manifest = _manifest([{"key": "split.txt"}])
    original = ontology_repo.stage_batch.calls if False else None  # noqa: F841
    real_stage = ontology_repo.stage_batch
    calls = {"count": 0}

    async def fail_second(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise ontology_repo.PublishConflict(
                "snapshot is no longer staged", kind="snapshot_not_staged"
            )
        return await real_stage(*args, **kwargs)

    importer.ontology_repository.stage_batch = fail_second  # type: ignore[assignment]
    try:
        job = _run(
            tmp_path,
            manifest,
            _options(seed),
            extract=_many_segment_extract(401),
        )
    finally:
        importer.ontology_repository.stage_batch = real_stage  # type: ignore[assignment]
    item = _items_by_key(job)["split.txt"]
    assert item["outcome"] == "failed"
    # The first batch did not claim completion: the extraction says staging.
    rows = dbsupport.query("SELECT status, segment_count FROM ontology_extraction;")
    assert rows and rows[0]["status"] == "staging"
    partial = dbsupport.run(
        importer._staged_extraction(
            CORPUS,
            dbsupport.query("SELECT extraction_key FROM ontology_extraction;")[0][
                "extraction_key"
            ],
        )
    )
    assert partial == "partial"


def test_a_failed_document_leaves_no_source_behind(surreal, tmp_path):
    """An item that cannot be staged must not stay linked to its notebook."""
    from open_notebook.ontology.extraction import ExtractionFailed
    from open_notebook.ontology.models import StagedItem

    seed = _seed()
    (tmp_path / "doomed.txt").write_text("Doomed document\n", encoding="utf-8")
    manifest = _manifest([{"key": "doomed.txt"}])
    original = importer._split_batches

    def reject(items, normalized=()):
        batches = original(items, normalized)
        # A record the schema refuses, as a malformed extraction would be.
        batches[0].append(StagedItem("ontology_gap", {"corpus": CORPUS}))
        return batches

    importer._split_batches = reject  # type: ignore[assignment]
    try:
        job = _run(tmp_path, manifest, _options(seed))
    finally:
        importer._split_batches = original  # type: ignore[assignment]
    item = _items_by_key(job)["doomed.txt"]
    assert item["outcome"] == "failed"
    assert item["reason"] == "staging_rejected"
    # No Source is left linked to the notebook, and the notebook is unchanged.
    assert _count("source") == 2
    linked = dbsupport.query(
        "SELECT count() AS count FROM reference WHERE out = type::thing('notebook', $id) "
        "GROUP ALL;",
        {"id": seed["notebook_a"].split(":")[1]},
    )
    assert int((linked or [{"count": 0}])[0]["count"]) == 1
    del ExtractionFailed


def test_a_retry_reuses_a_source_left_by_an_interrupted_attempt(surreal, tmp_path):
    """A Source written before a crash is reused, not duplicated, on retry."""
    seed = _seed()
    (tmp_path / "resume.txt").write_text("Resumed document\n", encoding="utf-8")
    manifest = _manifest([{"key": "resume.txt"}])

    # Simulate the committed-but-unbound Source an interrupted attempt leaves:
    # a first import whose Source survives while its records do not.
    first = _run(tmp_path, manifest, _options(seed), extract=_many_segment_extract(3))
    item = _items_by_key(first)["resume.txt"]
    dbsupport.query(
        "DELETE ontology_source_binding; DELETE ontology_extraction; "
        "DELETE ontology_segment; DELETE ontology_source_asset;"
    )
    assert _count("source") == 3
    again = _run(tmp_path, manifest, _options(seed), extract=_many_segment_extract(3))
    recovered = _items_by_key(again)["resume.txt"]
    assert recovered["outcome"] == "reextracted"
    assert recovered["source_id"] == item["source_id"]
    assert _count("source") == 3
    assert _count("ontology_source_binding") == 1
    assert _count("ontology_extraction", "status = 'complete'") == 1


def test_a_repeated_line_stays_two_distinct_segments(surreal, tmp_path):
    seed = _seed()
    # A plain-text file may legitimately repeat a line; both occurrences must
    # keep their own segment instead of one id covering both.
    (tmp_path / "notes.txt").write_text(
        "Alarm set point 2 bar\nAlarm set point 2 bar\n", encoding="utf-8"
    )
    job = _run(tmp_path, _manifest([{"key": "notes.txt"}]), _options(seed))
    item = _items_by_key(job)["notes.txt"]
    assert item["outcome"] == "created"
    assert item["segment_count"] == 2
    assert _count("ontology_segment") == 2


def test_a_scope_and_corpus_mismatch_is_rejected_before_any_write(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    manifest = _manifest([{"key": "spec.pdf"}])
    with pytest.raises(InvalidInputError):
        _run(tmp_path, manifest, _options(seed, notebook_ids=[]))
    assert _count("ontology_extraction") == 0
    assert _count("ontology_import_job") == 0


# --------------------------------------------------------------------------
# Dry run


def test_dry_run_reports_every_inventory_outcome_and_writes_nothing(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    (tmp_path / "notes.xlsx").write_bytes(b"PK\x03\x04" + b"\x00" * 32)
    manifest = _manifest(
        [
            {"key": "spec.pdf", "collection": "customer"},
            {"key": "missing.pdf", "collection": "customer"},
            {"key": "notes.xlsx", "collection": "supplier"},
        ]
    )
    job = _run(tmp_path, manifest, _options(seed, dry_run=True))
    assert job["dry_run"] is True
    assert job["status"] == "succeeded"
    inventory = job["report"]["inventory"]
    assert inventory["counts"] == {
        "matched": 1,
        "missing": 1,
        "unsupported": 1,
        "unresolved": 0,
    }
    assert inventory["items"][1]["reason"] == "not_found"
    assert inventory["items"][2]["reason"] == "unsupported_office_format"
    # Document counts and manifest-reference counts are reported separately.
    assert job["document_count"] == 1
    assert job["reference_count"] == 3
    assert job["report"]["references"] == {"customer": 2, "supplier": 1}
    # The readable file is parsed, so it is reported as importable, but a dry
    # run creates no Source, links nothing and stages nothing.
    assert job["report"]["counts"]["created"] == 1
    assert _count("source") == 2  # the seed's two only
    assert _count("ontology_extraction") == 0
    assert _count("ontology_source_binding") == 0
    assert _count("ontology_snapshot") == 0
    linked = dbsupport.query(
        "SELECT count() AS count FROM reference WHERE out = type::thing('notebook', $id) "
        "GROUP ALL;",
        {"id": seed["notebook_a"].split(":")[1]},
    )
    assert int((linked or [{"count": 0}])[0]["count"]) == 1


def test_manifest_keys_cannot_leave_the_import_root(surreal, tmp_path):
    with pytest.raises(InvalidInputError):
        manifest_module.check_key("../outside.pdf")
    with pytest.raises(InvalidInputError):
        manifest_module.check_key("/etc/passwd")
    outside = tmp_path.parent / f"{tmp_path.name}-outside.pdf"
    outside.write_bytes(b"%PDF-1.4\n")
    link = tmp_path / "link.pdf"
    os.symlink(outside, link)
    seed = _seed()
    manifest = _manifest([{"key": "link.pdf"}])
    job = _run(tmp_path, manifest, _options(seed, dry_run=True))
    item = job["report"]["inventory"]["items"][0]
    assert item["outcome"] == "unresolved"
    assert item["reason"] == "key_outside_root"


# --------------------------------------------------------------------------
# Integrity


def test_a_truncated_extract_never_reaches_a_snapshot(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    manifest = _manifest([{"key": "spec.pdf"}])

    async def truncated(path, *, options):
        raise ExtractionFailed("parser_crashed", "the parser stopped after page 1 of 2")

    job = _run(tmp_path, manifest, _options(seed), extract=truncated)
    assert job["status"] == "failed"
    item = _items_by_key(job)["spec.pdf"]
    assert item["outcome"] == "failed"
    assert item["detail"] == "the parser stopped after page 1 of 2"
    assert _count("ontology_extraction") == 0
    assert _count("ontology_source_binding") == 0
    assert _count("source") == 2  # the seed's sources only


def test_an_empty_extract_is_never_ready(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    manifest = _manifest([{"key": "spec.pdf"}])

    async def empty(path, *, options):
        from open_notebook.ontology.extraction import ExtractionResult

        return ExtractionResult(
            parser="stub",
            parser_version="1",
            media_type="application/pdf",
            segments=[],
        )

    job = _run(tmp_path, manifest, _options(seed), extract=empty)
    item = _items_by_key(job)["spec.pdf"]
    assert item["outcome"] == "failed"
    assert item["reason"] == "empty_extract"
    assert "truncated" in item["detail"]


def test_a_file_changing_mid_processing_cannot_advance_publication(surreal, tmp_path):
    seed = _seed()
    path = standard_pdf(tmp_path / "spec.pdf")
    manifest = _manifest([{"key": "spec.pdf"}])
    original = path.read_bytes()

    async def mutating(path_arg, *, options):
        from open_notebook.ontology.extraction.registry import extract_file

        result = await extract_file(path_arg, options=options)
        # The operator replaced the file while the worker was reading it.
        Path(path_arg).write_bytes(original + b"\n% changed\n")
        return result

    job = _run(tmp_path, manifest, _options(seed), extract=mutating)
    item = _items_by_key(job)["spec.pdf"]
    assert item["outcome"] == "failed"
    assert item["reason"] == "integrity"
    assert "changed" in item["detail"]
    assert _count("ontology_source_binding") == 0
    assert _count("ontology_extraction") == 0


def test_a_file_deleted_mid_processing_cannot_advance_publication(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    manifest = _manifest([{"key": "spec.pdf"}])

    async def deleting(path_arg, *, options):
        from open_notebook.ontology.extraction.registry import extract_file

        result = await extract_file(path_arg, options=options)
        Path(path_arg).unlink()
        return result

    job = _run(tmp_path, manifest, _options(seed), extract=deleting)
    item = _items_by_key(job)["spec.pdf"]
    assert item["reason"] == "integrity"
    assert "removed" in item["detail"]
    assert _count("ontology_source_binding") == 0


def test_a_malformed_document_fails_only_its_own_item(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "good.pdf")
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-1.4\nthis is not a pdf")
    manifest = _manifest([{"key": "bad.pdf"}, {"key": "good.pdf"}])
    job = _run(tmp_path, manifest, _options(seed))
    items = _items_by_key(job)
    assert items["bad.pdf"]["outcome"] == "failed"
    assert items["bad.pdf"]["reason"] == "malformed_document"
    assert items["good.pdf"]["outcome"] == "created"
    assert job["status"] == "partial"
    assert job["document_count"] == 1


# --------------------------------------------------------------------------
# The managed Source


def test_the_source_holds_the_page_aware_text_without_a_second_parse(surreal, tmp_path):
    from open_notebook.ontology.source_store import (
        ONTOLOGY_EXTRACTION_MARKER,
        serve_stored_extract,
    )

    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    job = _run(tmp_path, _manifest([{"key": "spec.pdf"}]), _options(seed))
    item = _items_by_key(job)["spec.pdf"]

    row = dbsupport.query(
        "SELECT * FROM type::thing('source', $ident);",
        {"ident": item["source_id"].split(":")[1]},
    )[0]
    assert "4.2.1.1" in row["full_text"]
    assert "软管" not in row["full_text"]  # this fixture is English only
    info = row["processing_info"]
    assert info["extractor"] == ONTOLOGY_EXTRACTION_MARKER
    assert info["segment_count"] == item["segment_count"]
    source = SimpleNamespace(
        id=item["source_id"],
        full_text=row["full_text"],
        processing_info=info,
    )
    stored = dbsupport.run(
        serve_stored_extract(source, asset_sha256=item["store_sha256"])
    )
    assert stored is not None
    assert stored.content == row["full_text"]
    # A file whose bytes no longer match has no valid stored extract.
    assert dbsupport.run(serve_stored_extract(source, asset_sha256="0" * 64)) is None
    # The managed Source is linked to the requested notebook.
    assert (
        _count(
            "reference",
            f"out = type::thing('notebook', '{seed['notebook_a'].split(':')[1]}') AND in = type::thing('source', '{item['source_id'].split(':')[1]}')",
        )
        == 1
    )


def test_segments_keep_their_locators_and_are_staged_in_a_snapshot(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    job = _run(tmp_path, _manifest([{"key": "spec.pdf"}]), _options(seed))
    item = _items_by_key(job)["spec.pdf"]
    rows = dbsupport.query(
        "SELECT text, locator, ordinal FROM ontology_segment "
        "WHERE extraction_key IS NOT NONE;"
    )
    extraction_key = item["extraction_key"]
    identifier = extraction_key.split(":")[1]
    rows = dbsupport.query(
        f"SELECT text, locator FROM ontology_segment WHERE source = "
        f"type::thing('source', '{item['source_id'].split(':')[1]}');"
    )
    clauses = {
        (row["locator"] or {}).get("clause") for row in rows if row.get("locator")
    }
    assert "4.2.1.1" in clauses
    pages = {(row["locator"] or {}).get("page") for row in rows}
    assert pages == {1, 2}
    table_rows = [row for row in rows if (row["locator"] or {}).get("table")]
    assert table_rows
    assert table_rows[0]["locator"]["columns"] == ["Size", "Torque (Nm)"]
    # The staged extraction is addressed by the same key the report names.
    assert (
        _count(
            "ontology_extraction",
            f"extraction_key = '{extraction_key}' AND status = 'complete'",
        )
        == 1
    )
    del identifier


# --------------------------------------------------------------------------
# The job record the API answers with


def test_the_job_record_reports_counts_and_no_paths(surreal, tmp_path):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    job = _run(tmp_path, _manifest([{"key": "spec.pdf"}]), _options(seed))
    stored = dbsupport.run(importer.get_job(job["job_id"]))
    assert stored is not None
    assert stored["status"] == "succeeded"
    assert stored["operator_id"] == "engineer-test"
    assert stored["document_count"] == 1
    assert stored["reference_count"] == 1
    encoded = json.dumps(stored)
    assert str(tmp_path) not in encoded
    assert "/" not in stored["manifest_key"]
    listed = dbsupport.run(importer.list_jobs(CORPUS))
    assert [entry["job_id"] for entry in listed] == [job["job_id"]]


def test_an_unknown_job_is_not_found_and_an_unknown_corpus_is_rejected(
    surreal, tmp_path
):
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    assert dbsupport.run(importer.get_job("does-not-exist")) is None
    with pytest.raises(NotFoundError):
        _run(
            tmp_path,
            _manifest([{"key": "spec.pdf"}]),
            _options(seed, corpus="ontology_corpus:missingcorpus"),
        )


def test_staging_a_batch_without_a_source_scope_is_rejected(surreal):
    seed = _seed()
    with pytest.raises(InvalidInputError):
        dbsupport.run(
            repo.stage_batch(
                CORPUS,
                [seed["notebook_a"]],
                [
                    StagedItem(
                        "ontology_source_asset",
                        {
                            "corpus": CORPUS,
                            "asset_key": "asset",
                            "sha256": "0" * 64,
                        },
                    )
                ],
                expected_item_count=1,
            )
        )


def test_two_jobs_land_in_one_snapshot_without_duplicating_a_source(surreal, tmp_path):
    """Sequential jobs, as separate workers would run them, share a snapshot.

    The two jobs stage into the same snapshot key (same corpus, scope and
    parents), so the second extends it and finds the first job's binding: one
    Source per document, one extraction, no second copy.
    """
    seed = _seed()
    standard_pdf(tmp_path / "spec.pdf")
    manifest = _manifest([{"key": "spec.pdf"}])

    def one(index: int) -> dict[str, Any]:
        async def go() -> dict[str, Any]:
            job = await importer.start_import(
                manifest=manifest,
                manifest_key="manifest.json",
                manifest_sha256=f"{index}" * 64,
                options=_options(seed),
                operator_id="engineer-test",
            )
            return await importer.run_import(
                job_id=job["job_id"],
                root=tmp_path,
                manifest=manifest,
                manifest_sha256=None,
                options=_options(seed),
                operator_id="engineer-test",
            )

        return dbsupport.run(go())

    first = one(0)
    second = one(1)
    assert first["status"] == "succeeded"
    assert second["status"] == "succeeded"
    assert _counts(second)["reused"] == 1
    assert _count("source") == 3  # the seed's two and the document's one
    assert _count("ontology_source_binding") == 1
    assert _count("ontology_extraction") == 1
    assert _count("ontology_snapshot", "status = 'staged'") == 1
