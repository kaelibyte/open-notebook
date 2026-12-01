"""The background ontology importer (#19).

One import turns a manifest inside the configured read-only import root into
managed Source records with page-aware extracts, staged ontology records and a
report an operator can read:

* :func:`run_import` walks the manifest, extracts each matched file locally,
  writes the Source, and stages that document's asset, binding, extraction and
  segment records into the snapshot in their own transaction, right after the
  file is verified.
* Re-running the same manifest over unchanged bytes reuses everything: the
  same Source, the same asset version, the same extraction and the same
  segments, so identities and counts stay stable. Changed bytes produce a new
  asset version instead of overwriting the old one.
* Publication candidates never advance on bad input. A truncated extract is
  rejected before anything is staged; a file that changes or disappears while
  it is being processed stops its item with an explicit reason.

The job record (:class:`ImportJob`) is what ``GET /api/ontology/imports/{id}``
reports and what a dry run answers with before anything is written.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence

from loguru import logger

from open_notebook.database.repository import (
    db_connection,
    ensure_record_id,
)
from open_notebook.exceptions import InvalidInputError, NotFoundError
from open_notebook.ontology import catalog
from open_notebook.ontology import repository as ontology_repository
from open_notebook.ontology.extraction import (
    EXTRACTION_VERSION,
    ExtractionFailed,
    ExtractionResult,
    Segment,
    sha256_bytes,
)
from open_notebook.ontology.extraction.registry import (
    ExtractionOptions,
    extract_file,
    options_from_settings,
)
from open_notebook.ontology.manifest import (
    MATCHED,
    Manifest,
    ManifestEntry,
    collection_counts,
    resolve_manifest_key,
    resolve_root,
    scan_inventory,
)
from open_notebook.ontology.models import StagedItem, canonical_json, make_key
from open_notebook.ontology.normalize import (
    NormalizedDocument,
    normalize_document,
)
from open_notebook.ontology.source_store import (
    stored_extract_matches,
    stored_extract_record,
)

#: Segments one staged batch carries. The remainder of one transaction's bound
#: (500) leaves room for a document's asset, binding and extraction records, so
#: a large document is written as several batches instead of being refused.
MAX_SEGMENTS_PER_BATCH = 400

#: A Source title long enough to read in a list, bounded for the database.
MAX_TITLE_LENGTH = 200

#: Records (segments and normalized claims together) one transaction carries:
#: the repository refuses a batch of more than 500, and the head of a document
#: (its asset, binding and extraction) is part of every batch.
MAX_RECORDS_PER_BATCH = 400

#: Item outcomes an operator sees.
CREATED = "created"
REUSED = "reused"
REEXTRACTED = "reextracted"
FAILED = "failed"
SKIPPED = "skipped"

JOB_STATUSES = ("queued", "running", "succeeded", "partial", "failed", "planned")


class ImportConflict(InvalidInputError):
    """The job cannot start or continue in its current state."""


@dataclass
class SourceRef:
    """The managed Source an asset is bound to."""

    id: str
    sha256: str
    notebook_ids: list[str]


@dataclass
class ImportOptions:
    corpus: str
    notebook_ids: list[str]
    expected_snapshot: str | None = None
    dry_run: bool = False
    body: str | None = None
    extraction: ExtractionOptions = field(default_factory=ExtractionOptions)
    #: Opt in to the edition and claim records issue #20 reads from an
    #: extract. Off by default: the records are a second pass over the
    #: document and belong to the corpora that want them.
    normalize_claims: bool = False
    #: A printed table label mapped to the property a reviewer agreed on.
    terminology: dict[str, str] = field(default_factory=dict)
    #: What the operator states about the documents' editions, by manifest key.
    edition_metadata: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The edition claims and other representations the corpus holds, so a
    #: dated reference resolves only to an edition this corpus actually has.
    held_editions: list[dict[str, Any]] = field(default_factory=list)
    other_files: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ItemReport:
    key: str
    outcome: str
    label: str | None = None
    collection: str | None = None
    reason: str | None = None
    detail: str | None = None
    source_id: str | None = None
    asset_key: str | None = None
    extraction_key: str | None = None
    store_sha256: str | None = None
    extract_sha256: str | None = None
    segment_count: int = 0
    manifest_references: list[str] = field(default_factory=list)
    #: The edition and the claims this document normalized to (issue #20).
    normalization: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "outcome": self.outcome,
            "label": self.label,
            "collection": self.collection,
            "reason": self.reason,
            "detail": self.detail,
            "source_id": self.source_id,
            "asset_key": self.asset_key,
            "extraction_key": self.extraction_key,
            "store_sha256": self.store_sha256,
            "extract_sha256": self.extract_sha256,
            "segment_count": self.segment_count,
            "manifest_references": list(self.manifest_references),
            "normalization": self.normalization,
        }


# --------------------------------------------------------------------------
# Job records


async def _query(statement: str, variables: Mapping[str, Any]) -> Any:
    async with db_connection() as connection:
        return await connection.query(statement, dict(variables))


def new_job_id() -> str:
    """A request-unique identifier for one import attempt."""
    return secrets.token_hex(16)


def _job_table() -> str:
    return "ontology_import_job"


async def ensure_source(
    *,
    source_id: str,
    title: str,
    full_text: str,
    processing_info: dict[str, Any],
) -> str:
    """Create the managed Source for a fixed id, or keep the existing row.

    A replay (or a retried job) must not create a second Source for the same
    asset, so the id is derived from the asset version and the row is created
    only when it does not exist yet.
    """
    if await _source_row(source_id) is not None:
        return source_id
    return await write_source(
        source_id=source_id,
        title=title,
        full_text=full_text,
        processing_info=processing_info,
    )


async def create_job(
    *,
    job_id: str,
    corpus: str,
    operator_id: str,
    manifest_sha256: str | None,
    manifest_key: str | None = None,
    note: str | None = None,
    expected_snapshot: str | None = None,
    dry_run: bool = False,
    notebook_ids: Sequence[str] = (),
    command_id: str | None = None,
) -> dict[str, Any]:
    """Record a queued (or immediately planned) import job."""
    status = "planned" if dry_run else "queued"
    await _query(
        "CREATE type::thing($table, $id) SET key = $key, job_id = $id, "
        "corpus = type::thing('ontology_corpus', $corpus_ident), "
        "corpus_key = $corpus, operator_id = $operator, "
        "manifest_sha256 = $manifest_sha256, manifest_key = $manifest_key, "
        "expected_snapshot = $expected, "
        "notebook_keys = $notebooks, status = $status, dry_run = $dry_run, "
        "command_id = $command_id, note = $note, item_count = 0, "
        "document_count = 0, reference_count = 0, report = $report;",
        {
            "table": _job_table(),
            "id": job_id,
            "key": f"{_job_table()}:{job_id}",
            "corpus_ident": _corpus_ident(corpus),
            "corpus": corpus,
            "operator": operator_id,
            "manifest_sha256": manifest_sha256,
            "manifest_key": manifest_key,
            "expected": expected_snapshot,
            "notebooks": list(notebook_ids),
            "status": status,
            "dry_run": dry_run,
            "command_id": command_id,
            "note": note,
            "report": json.dumps({}),
        },
    )
    job = await get_job(job_id)
    assert job is not None
    return job


def _corpus_ident(corpus: str) -> str:
    table, _, identifier = corpus.partition(":")
    if table and identifier:
        return identifier.strip("\u27e8\u27e9")
    return ontology_repository.parse_corpus_id(corpus).partition(":")[2]


async def update_job(job_id: str, **fields: Any) -> None:
    """Write fields onto a job record; ``report`` is stored as JSON text."""
    assignments: list[str] = []
    variables: dict[str, Any] = {"id": job_id, "table": _job_table()}
    for name, value in fields.items():
        if name in ("id", "job_id", "key"):
            raise InvalidInputError("a job's identity is not editable")
        placeholder = f"$f_{name}"
        if name in ("started_at", "finished_at"):
            # Migration 30 types these as datetime; a string would be rejected.
            assignments.append(f"{name} = <datetime>{placeholder}")
        else:
            assignments.append(f"{name} = {placeholder}")
        variables[f"f_{name}"] = value
    if not assignments:
        return
    assignments.append("updated = time::now()")
    await _query(
        "UPDATE type::thing($table, $id) SET " + ", ".join(assignments) + ";",
        variables,
    )


async def get_job(job_id: str) -> dict[str, Any] | None:
    if not isinstance(job_id, str) or not job_id.strip():
        raise InvalidInputError("job_id must be a non-empty string")
    rows = await _query(
        "SELECT * FROM type::thing($table, $id);",
        {"table": _job_table(), "id": job_id.strip()},
    )
    row = _first_row(rows)
    return public_job(row) if row else None


async def list_jobs(
    corpus: str | None = None, *, limit: int = 50
) -> list[dict[str, Any]]:
    if corpus:
        rows = await _query(
            "SELECT * FROM ontology_import_job WHERE corpus = type::thing($table, $ident) "
            "ORDER BY created DESC LIMIT $limit;",
            {
                "table": "ontology_corpus",
                "ident": _corpus_ident(corpus),
                "limit": limit,
            },
        )
    else:
        rows = await _query(
            "SELECT * FROM ontology_import_job ORDER BY created DESC LIMIT $limit;",
            {"limit": limit},
        )
    return [public_job(row) for row in _rows(rows)]


async def find_job_by_command(command_id: str) -> dict[str, Any] | None:
    rows = await _query(
        "SELECT * FROM ontology_import_job WHERE command_id = $command ORDER BY created DESC;",
        {"command": command_id},
    )
    row = _first_row(rows)
    return public_job(row) if row else None


def _rows(result: Any) -> list[dict[str, Any]]:
    if result is None:
        return []
    values = result if isinstance(result, list) else [result]
    return [row for row in values if isinstance(row, dict)]


def _first_row(result: Any) -> dict[str, Any] | None:
    if isinstance(result, dict):
        return result if result else None
    rows = _rows(result)
    return rows[0] if rows else None


def _parse_report(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        try:
            decoded = json.loads(value)
        except ValueError:
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


def _string(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def public_job(row: Mapping[str, Any]) -> dict[str, Any]:
    """The job as the API reports it: identifiers only, no configured paths."""
    return {
        "job_id": str(row.get("job_id") or row.get("id") or ""),
        "status": row.get("status"),
        "dry_run": bool(row.get("dry_run")),
        "corpus": _string(row.get("corpus")),
        "corpus_key": row.get("corpus_key"),
        "operator_id": row.get("operator_id"),
        "manifest_sha256": row.get("manifest_sha256"),
        "manifest_key": row.get("manifest_key"),
        "expected_snapshot": row.get("expected_snapshot"),
        "notebook_ids": list(row.get("notebook_keys") or []),
        "command_id": row.get("command_id"),
        "note": row.get("note"),
        "item_count": int(row.get("item_count") or 0),
        "document_count": int(row.get("document_count") or 0),
        "reference_count": int(row.get("reference_count") or 0),
        "started_at": _string(row.get("started_at")),
        "finished_at": _string(row.get("finished_at")),
        "created": _string(row.get("created")),
        "updated": _string(row.get("updated")),
        "report": _parse_report(row.get("report")),
    }


# --------------------------------------------------------------------------
# Source and staging records


async def _source_row(source_id: str) -> dict[str, Any] | None:
    rows = await _query(
        "SELECT * FROM type::thing('source', $id);", {"id": _ident(source_id)}
    )
    return _first_row(rows)


def _ident(record_id: str) -> str:
    """``table:key`` to the bare identifier, accepting a ``RecordID`` too."""
    text = record_id if isinstance(record_id, str) else str(record_id)
    return text.partition(":")[2].strip("\u27e8\u27e9").strip("'")


def asset_id_for(corpus: str, sha256: str) -> str:
    """One asset record per corpus and file digest: identity is the bytes."""
    return ontology_repository.make_key("ontology_source_asset", corpus, sha256)


def extraction_id_for(
    corpus: str, source: str, asset: str, parser: str, parser_version: str
) -> str:
    return ontology_repository.make_key(
        "ontology_extraction",
        corpus,
        source,
        asset,
        f"{parser}@{parser_version}",
        EXTRACTION_VERSION,
    )


def segment_id_for(corpus: str, extraction: str, segment: Segment) -> str:
    """A segment's identity is its place in the extraction and its words.

    The ordinal is part of the key because a document may legitimately repeat
    a line (a plain-text file with the same line twice); the text alone would
    give both occurrences one id and lose one of them. It is the extract's own
    sequence number, so an unchanged file still produces the same keys.
    """
    return ontology_repository.make_key(
        "ontology_segment",
        corpus,
        extraction,
        segment.ordinal,
        segment.kind,
        segment.locator,
        sha256_bytes(segment.text.encode("utf-8")),
    )


async def write_source(
    *,
    source_id: str | None,
    title: str,
    full_text: str,
    processing_info: dict[str, Any],
) -> str:
    """Create a managed Source holding an extract, without running a parser.

    ``processing_info`` is bound as JSON text and converted inside the
    statement: a nested object of segments is more than the driver binds
    reliably, and the caller reads it back as an object either way.
    """
    created = await _query(
        "CREATE type::thing('source', $ident) CONTENT { title: $title, "
        "full_text: $full_text, topics: [], asset: {}, "
        "processing_info: $processing_info, command: NONE } RETURN id;",
        {
            "ident": _ident(source_id) if source_id else None,
            "title": title[:MAX_TITLE_LENGTH],
            "full_text": full_text,
            "processing_info": processing_info,
        },
    )
    rows = _rows(created)
    if not rows or not rows[0].get("id"):
        raise InvalidInputError("the managed source could not be created")
    return str(ensure_record_id(rows[0]["id"]))


async def update_source(
    source_id: str,
    *,
    full_text: str,
    processing_info: dict[str, Any],
    title: str | None = None,
) -> None:
    """Replace a Source's stored extract with a fresh one of the same bytes."""
    variables: dict[str, Any] = {
        "table": "source",
        "id": _ident(source_id),
        "full_text": full_text,
        "processing_info": processing_info,
    }
    extra = ""
    if title:
        variables["title"] = title[:MAX_TITLE_LENGTH]
        extra = ", title = $title"
    updated = await _query(
        "UPDATE type::thing($table, $id) SET full_text = $full_text, "
        "processing_info = $processing_info" + extra + " RETURN id;",
        variables,
    )
    if not _rows(updated):
        raise NotFoundError(f"Source {source_id} no longer exists")


async def link_source(source_id: str, notebook_ids: Sequence[str]) -> None:
    """Add the managed Source to each notebook it belongs to (idempotent)."""
    if not notebook_ids:
        return
    linked = await _query(
        "SELECT VALUE out FROM reference WHERE in = type::thing('source', $id);",
        {"id": _ident(source_id)},
    )
    existing = {
        str(item) for item in (linked if isinstance(linked, list) else [linked or []])
    }
    for notebook_id in notebook_ids:
        if notebook_id in existing:
            continue
        # RELATE with fixed record ids is an upsert: the edge id is derived
        # from its ends, so replaying an import cannot add a second link.
        await _query(
            "LET $source = type::thing('source', $source_ident); "
            "LET $notebook = type::thing('notebook', $notebook_ident); "
            "RELATE $source->reference->$notebook;",
            {
                "source_ident": _ident(source_id),
                "notebook_ident": _ident(notebook_id),
            },
        )


def _asset_key_text(corpus: str, sha256: str) -> str:
    return str(make_key("ontology_source_asset", corpus, sha256))


def _binding_key_text(corpus: str, source: str, asset: str) -> str:
    return str(make_key("ontology_source_binding", corpus, source, asset))


def asset_items(
    *,
    corpus: str,
    source_id: str,
    content_sha256: str,
    media_type: str,
    size_bytes: int,
    label: str | None,
    notebook_ids: Sequence[str],
    entry_key: str,
) -> list[StagedItem]:
    """The asset version and its binding to the managed Source."""
    asset = asset_id_for(corpus, content_sha256)
    binding = _binding_key_text(corpus, source_id, asset)
    return [
        StagedItem(
            "ontology_source_asset",
            {
                "corpus": corpus,
                "asset_key": _asset_key_text(corpus, content_sha256),
                "sha256": content_sha256,
                "size_bytes": size_bytes,
                "media_type": media_type,
                "label": label,
                "metadata": {"manifest_key": entry_key, "import": "ontology-import"},
            },
            key=asset,
        ),
        StagedItem(
            "ontology_source_binding",
            {
                "corpus": corpus,
                "binding_key": binding,
                "source": source_id,
                "asset": asset,
                "asset_sha256": content_sha256,
                "source_sha256": content_sha256,
                "locator": {"manifest_key": entry_key},
                "status": "active",
                "source_scope": list(notebook_ids),
            },
            key=binding,
        ),
    ]


def extraction_items(
    *,
    corpus: str,
    source_id: str,
    result: ExtractionResult,
    content_sha256: str,
    notebook_ids: Sequence[str],
    entry_key: str,
) -> list[StagedItem]:
    """The extraction and its segments, with every locator preserved."""
    asset = asset_id_for(corpus, content_sha256)
    binding = _binding_key_text(corpus, source_id, asset)
    extraction = extraction_id_for(
        corpus, source_id, asset, result.parser, result.parser_version
    )
    items: list[StagedItem] = [
        StagedItem(
            "ontology_extraction",
            {
                "corpus": corpus,
                "extraction_key": extraction,
                "source": source_id,
                "asset": asset,
                "binding": binding,
                "status": "complete",
                "parser": result.parser,
                "parser_version": result.parser_version,
                "segment_count": len(result.segments),
                "metadata": {
                    **result.manifest(),
                    "entry_key": entry_key,
                    "source_scope": list(notebook_ids),
                },
            },
            key=extraction,
        )
    ]
    for segment in result.segments:
        items.append(
            StagedItem(
                "ontology_segment",
                {
                    "corpus": corpus,
                    "segment_key": segment_id_for(corpus, extraction, segment),
                    "source": source_id,
                    "asset": asset,
                    "ordinal": segment.ordinal,
                    "text": segment.text,
                    "locator": segment.locator,
                    "derived_from": segment.derived_from,
                    "metadata": {
                        "kind": segment.kind,
                        "notes": list(segment.notes),
                        "extraction": extraction,
                    },
                    "text_sha256": sha256_bytes(segment.text.encode("utf-8")),
                },
                key=segment_id_for(corpus, extraction, segment),
            )
        )
    return items


# --------------------------------------------------------------------------
# Integrity


class IntegrityError(ImportConflict):
    """The file changed while it was being read; nothing may be staged."""


def _measure(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


async def _normalized(
    *,
    options: ImportOptions,
    entry: ManifestEntry,
    result: ExtractionResult,
    source_id: str,
    asset_key: str,
    content_sha256: str,
) -> NormalizedDocument:
    """Normalize one document's extract into catalogue and claim records.

    The editions the corpus already holds are read from what earlier items of
    this import staged, so an undated document resolves to the family its
    siblings defined, and a dated one is checked against every representation
    the manifest lists. A normalization failure is a warning on the item, not
    a failed import: the document's text and locators are already complete
    without it.
    """
    metadata = dict(options.edition_metadata.get(entry.key) or {})
    metadata.setdefault("file_sha256", content_sha256)
    if entry.label and "title" not in metadata:
        metadata["title"] = entry.label
    try:
        return normalize_document(
            corpus=options.corpus,
            file_name=entry.relative_path or entry.key,
            segments=result.segments,
            source_id=source_id,
            asset_key=asset_key,
            notebook_ids=list(options.notebook_ids),
            metadata=metadata,
            held=list(options.held_editions or ()),
            other_files=list(options.other_files or ()),
            terminology=options.terminology,
            segment_keys=_segment_keys(
                corpus=options.corpus,
                source_id=source_id,
                asset_key=asset_key,
                result=result,
            ),
        )
    except Exception as error:  # a document stays importable without its claims
        logger.opt(exception=True).warning(
            f"Claim normalization failed for {entry.key}: {error}"
        )
        return NormalizedDocument(
            corpus=options.corpus,
            edition=catalog.reconcile_edition(file_name=entry.key),
            warnings=[
                "claim normalization failed; the document's text and locators "
                "were imported without its catalogue and claim records"
            ],
        )


def _segment_keys(
    *,
    corpus: str,
    source_id: str,
    asset_key: str,
    result: ExtractionResult,
) -> dict[int, str]:
    """The staged segment record each extracted segment becomes, by ordinal.

    The evidence a claim stages cites the segment record of the passage the
    value was read from, so opening a citation lands on that passage. The keys
    are the ones :func:`extraction_items` staged for the same extract.
    """
    extraction = extraction_id_for(
        corpus, source_id, asset_key, result.parser, result.parser_version
    )
    return {
        segment.ordinal: segment_id_for(corpus, extraction, segment)
        for segment in result.segments
    }


async def _verified_bytes(path: Path, expected: str | None) -> tuple[str, int]:
    """Re-read the file and require it to be the same bytes as before."""
    try:
        digest, size = await asyncio.to_thread(_measure, path)
    except FileNotFoundError as error:
        raise IntegrityError(
            "the file was removed while it was being processed"
        ) from error
    except OSError as error:
        raise IntegrityError(
            f"the file could not be re-read ({error.strerror})"
        ) from error
    if expected is not None and digest != expected:
        raise IntegrityError(
            "the file changed before it could be recorded; re-run the import so "
            "the new bytes become a new asset version"
        )
    return digest, size


# --------------------------------------------------------------------------
# Extraction driver


ExtractFn = Callable[..., Awaitable[ExtractionResult]]


@dataclass
class _EntryResult:
    """What one manifest entry produced: its report and its staged records."""

    report: ItemReport
    items: list[StagedItem] = field(default_factory=list)
    reused: bool = True
    batches: int = 0


async def _process_entry(
    *,
    root: Path,
    entry: ManifestEntry,
    options: ImportOptions,
    extract: ExtractFn,
    existing: SourceRef | None,
    expected: Mapping[str, Any],
    content_label: str | None,
    batch_index: int,
    staged_extraction: str = "missing",
    stage: bool = True,
) -> _EntryResult:
    """Extract one entry, create or reuse its Source, and stage its records.

    Staging happens here, immediately after the file is re-verified, so a file
    that changed or disappeared while it was being read never reaches a
    snapshot: no binding points at bytes that no longer exist.
    """
    path = resolve_manifest_key(root, entry.key)
    report = ItemReport(
        key=entry.key,
        outcome=FAILED,
        label=content_label,
        collection=entry.collection,
        manifest_references=[entry.key],
    )
    try:
        digest, size = await _verified_bytes(path, entry.sha256)
    except IntegrityError as error:
        report.reason = "integrity"
        report.detail = str(error)
        return _EntryResult(report=report)
    except ExtractionFailed as error:
        report.reason = error.reason
        report.detail = error.detail
        return _EntryResult(report=report)
    report.store_sha256 = digest

    created_here = False
    if existing is None:
        # An earlier attempt may have committed a Source and then failed
        # before staging its binding; the Source's provenance names this
        # manifest key, so it is reused instead of writing a second one.
        existing = await _recover_unbound_source(options.corpus, digest, entry.key)
    matched_existing = existing is not None and existing.sha256 == digest
    result: ExtractionResult | None = None
    if matched_existing and staged_extraction in ("missing", "partial"):
        # An earlier attempt wrote the Source but did not finish staging. The
        # stored extract is still this importer's, so it is re-staged instead
        # of being read again. A complete extraction is never deleted: a
        # replay stages its records over the existing ones, and a snapshot
        # that has since been published must keep every row it published.
        assert existing is not None
        stored = await _source_row(existing.id)
        if stored and stored_extract_matches(
            stored.get("processing_info"),
            asset_sha256=digest,
            full_text=stored.get("full_text"),
        ):
            result = _result_from_stored(
                stored,
                {"entry_key": entry.key, "extract_sha256": ""},
                entry.key,
            )
            report.outcome = REEXTRACTED
            report.source_id = existing.id
    if (
        result is None
        and matched_existing
        and expected.get("extract_sha256")
        and expected.get("extraction_version") == EXTRACTION_VERSION
    ):
        assert existing is not None  # matched_existing
        stored = await _source_row(existing.id)
        if stored and stored_extract_matches(
            stored.get("processing_info"),
            asset_sha256=digest,
            full_text=stored.get("full_text"),
        ):
            # Same bytes and the same extractor: the stored extract is reused
            # rather than parsed again. Its records are still staged, and they
            # are the same records as last time.
            result = _result_from_stored(stored, expected, entry.key)
            report.outcome = REUSED
            report.source_id = existing.id
    if result is None:
        try:
            result = await extract(path, options=options.extraction)
            await _verified_bytes(path, digest)
        except IntegrityError as error:
            report.reason = "integrity"
            report.detail = str(error)
            return _EntryResult(report=report)
        except ExtractionFailed as error:
            report.reason = error.reason
            report.detail = error.detail
            return _EntryResult(report=report)
        except Exception as error:  # one bad document must not stop the import
            logger.opt(exception=True).warning(
                f"Extraction crashed for {entry.key}: {error}"
            )
            report.reason = "extraction_failed"
            report.detail = (
                f"the extractor failed unexpectedly ({type(error).__name__})"
            )
            return _EntryResult(report=report)
        if not result.segments or not result.text.strip():
            report.reason = "empty_extract"
            report.detail = (
                "the extractor produced no text; a truncated extract is never "
                "recorded as ready"
            )
            return _EntryResult(report=report)

    report.extract_sha256 = result.digest()
    report.segment_count = len(result.segments)
    processing_info = stored_extract_record(
        extract_sha256=result.digest(),
        parser=result.parser,
        parser_version=result.parser_version,
        media_type=result.media_type,
        asset_sha256=digest,
        segment_count=len(result.segments),
        entry_key=entry.key,
        stored_text=result.text,
        segments=[
            {
                "ordinal": segment.ordinal,
                "kind": segment.kind,
                "text": segment.text,
                "locator": segment.locator,
                "derived_from": segment.derived_from,
                "notes": list(segment.notes),
            }
            for segment in result.segments
        ],
    )
    if not stage:
        # Readiness verification only (dry run): the document parsed, so the
        # item is reported as importable, but no Source is created, updated or
        # linked to a notebook and nothing is staged. What landed earlier in
        # this attempt is undone: the recovery above may have re-linked a
        # Source an interrupted run left behind.
        if report.outcome == CREATED:
            await _remove_unbound_source(
                options.corpus, source_id_for(options.corpus, digest), entry.key
            )
        await _unlink_source_quietly(report.source_id, options.notebook_ids)
        report.source_id = None
        report.outcome = CREATED
        return _EntryResult(report=report)

    if matched_existing and existing is not None:
        report.source_id = existing.id
        if report.outcome != REUSED:
            await update_source(
                existing.id,
                full_text=result.text,
                processing_info=processing_info,
                title=content_label,
            )
            report.outcome = REEXTRACTED
    else:
        # A Source is created once per asset version, under a derived id, so a
        # replay cannot create a second Source for the same bytes.
        report.source_id = await ensure_source(
            source_id=source_id_for(options.corpus, digest),
            title=entry.label or path.stem,
            full_text=result.text,
            processing_info=processing_info,
        )
        created_here = True
        report.outcome = CREATED
    await link_source(report.source_id, options.notebook_ids)
    items = asset_items(
        corpus=options.corpus,
        source_id=report.source_id,
        content_sha256=digest,
        media_type=result.media_type,
        size_bytes=size,
        label=content_label,
        notebook_ids=options.notebook_ids,
        entry_key=entry.key,
    ) + extraction_items(
        corpus=options.corpus,
        source_id=report.source_id,
        result=result,
        content_sha256=digest,
        notebook_ids=options.notebook_ids,
        entry_key=entry.key,
    )
    report.asset_key = items[0].resolved_key()
    report.extraction_key = items[2].resolved_key()
    normalized: NormalizedDocument | None = None
    if options.normalize_claims:
        normalized = await _normalized(
            options=options,
            entry=entry,
            result=result,
            source_id=report.source_id,
            asset_key=report.asset_key,
            content_sha256=digest,
        )
        report.normalization = normalized.as_dict()
    batches = _split_batches(items, normalized.items if normalized else ())
    try:
        for offset, batch in enumerate(batches):
            completed = offset == len(batches) - 1
            batch = _with_extraction_status(
                batch, "complete" if completed else "staging"
            )
            await ontology_repository.stage_batch(
                options.corpus,
                list(options.notebook_ids),
                batch,
                batch_index=batch_index + offset,
                kind="staged",
                parent_snapshot=options.expected_snapshot,
            )
    except ontology_repository.PublishConflict as error:
        report.outcome = FAILED
        report.reason = "snapshot_conflict"
        report.detail = str(error)
        if created_here:
            await _remove_unbound_source(options.corpus, report.source_id, entry.key)
        return _EntryResult(report=report)
    except InvalidInputError as error:
        # A batch the schema or the source check rejected: the item fails
        # whole, and the caller moves on to the next document.
        report.outcome = FAILED
        report.reason = "staging_rejected"
        report.detail = str(error)
        if created_here:
            await _remove_unbound_source(options.corpus, report.source_id, entry.key)
        return _EntryResult(report=report)
    return _EntryResult(report=report, items=items, batches=len(batches))


def _with_extraction_status(
    batch: Sequence[StagedItem], status: str
) -> list[StagedItem]:
    """A batch whose extraction record carries ``status``.

    A document larger than one transaction writes its extraction before its
    last segments. Until that final batch commits the extraction is
    ``staging``, so an interrupted import never leaves a record that claims to
    be complete over a partial segment set.
    """
    result: list[StagedItem] = []
    for item in batch:
        if item.table == "ontology_extraction":
            record = dict(item.record)
            record["status"] = status
            result.append(StagedItem(item.table, record, key=item.key))
        else:
            result.append(item)
    return result


def _split_batches(
    items: Sequence[StagedItem], normalized: Sequence[StagedItem] = ()
) -> list[list[StagedItem]]:
    """Split one document's records into transactions the repository accepts.

    The asset, binding and extraction records lead, so the first batch always
    creates them, and each batch may carry at most ``MAX_SEGMENTS_PER_BATCH``
    segments, counting the catalogue and claim records it also carries. Every
    batch is applied in order under the snapshot's staged guard, so a failure
    mid-way leaves the snapshot alone until the item is retried and its
    records are replayed by key.

    A document whose extraction is marked complete leads with it in every
    batch. A staged write is ``MERGE`` keyed by content, so a different status
    would address a different row; repeating the complete record in each
    batch keeps one extraction row and lets the last batch settle its final
    state.
    """
    head = list(items[:3])
    segments = list(items[3:])
    # The catalogue and claim records follow the extraction they describe and
    # travel with the head, in as many batches as the bound needs; a document
    # whose claims are many is still written in transactions the repository
    # accepts, and a replay writes each record once. Every record already
    # names the final key of what it links to, so a batch boundary never
    # leaves a link pointing at a record no batch wrote.
    budget = MAX_RECORDS_PER_BATCH - len(head)
    ledger: list[list[StagedItem]] = []
    stacked: list[StagedItem] = []
    for record in normalized:
        if len(stacked) >= budget:
            ledger.append(list(stacked))
            stacked = []
        stacked.append(record)
    if stacked or not segments:
        ledger.append(list(stacked))
    batches: list[list[StagedItem]] = []
    total = len(head) + sum(len(chunk) for chunk in ledger) + len(segments)
    if total <= MAX_SEGMENTS_PER_BATCH:
        # Everything fits in the batch the repository accepts: one transaction.
        return [head + [record for chunk in ledger for record in chunk] + segments]
    for chunk in ledger:
        batches.append(head + chunk)
    for offset in range(0, len(segments), MAX_SEGMENTS_PER_BATCH):
        chunk = segments[offset : offset + MAX_SEGMENTS_PER_BATCH]
        batches.append(head + list(chunk))
    return batches


def _as_object(value: Any) -> dict[str, Any]:
    """A stored object, whether the database returns it as an object or text."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        try:
            decoded = json.loads(value)
        except ValueError:
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


def _result_from_stored(
    stored: Mapping[str, Any], expected: Mapping[str, Any], entry_key: str
) -> ExtractionResult:
    """A stored extract as the result it came from, for record staging."""
    info = _as_object(stored.get("processing_info"))
    segments: list[Segment] = []
    for row in info.get("segments") or []:
        if not isinstance(row, dict):
            continue
        segments.append(
            Segment(
                ordinal=int(row.get("ordinal") or 0),
                kind=str(row.get("kind") or "paragraph"),
                text=str(row.get("text") or ""),
                locator=dict(row.get("locator") or {}),
                derived_from=row.get("derived_from"),
                notes=tuple(row.get("notes") or ()),
            )
        )
    return ExtractionResult(
        parser=str(info.get("parser") or "stored"),
        parser_version=str(info.get("parser_version") or "0"),
        media_type=str(info.get("media_type") or "text/plain"),
        segments=segments,
        metadata={"entry_key": entry_key, "reused": True},
        provenance=dict(info.get("provenance") or {}),
        warnings=list(info.get("warnings") or []),
    )


async def _bound_source(
    corpus: str, notebook_ids: Sequence[str], entry_key: str
) -> SourceRef | None:
    """The Source a corpus binding records for this manifest key, if any."""
    return await _existing_source(corpus, notebook_ids, entry_key)


def source_id_for(corpus: str, content_sha256: str) -> str:
    """The managed Source one asset version of one corpus is stored under."""
    digest = hashlib.sha256(f"{corpus}\n{content_sha256}".encode("utf-8")).hexdigest()[
        :40
    ]
    return f"source:ontology_{digest}"


async def _recover_unbound_source(
    corpus: str, content_sha256: str, entry_key: str
) -> SourceRef | None:
    """A Source an earlier attempt committed but could not bind.

    The Source id is derived from the corpus and the bytes, and its
    provenance names the manifest key, so it is found again without a binding.
    Reusing it keeps one Source per asset version and lets the retry stage the
    binding that is missing, instead of leaving a Source linked to a notebook
    with nothing behind it. A Source whose records already belong to another
    corpus is left alone.
    """
    row = await _source_row(source_id_for(corpus, content_sha256))
    if row is None:
        return None
    info = _as_object(row.get("processing_info"))
    if info.get("manifest_key") != entry_key:
        return None
    if info.get("parser_input_sha256") != content_sha256:
        return None
    return SourceRef(
        id=source_id_for(corpus, content_sha256),
        sha256=content_sha256,
        notebook_ids=[],
    )


async def _unlink_source_quietly(
    source_id: str | None, notebook_ids: Sequence[str]
) -> None:
    """Remove this importer's notebook links for a Source, when they exist."""
    if not source_id:
        return
    for notebook_id in notebook_ids:
        try:
            await _query(
                "DELETE reference WHERE in = type::thing('source', $source) "
                "AND out = type::thing('notebook', $notebook);",
                {"source": _ident(source_id), "notebook": _ident(notebook_id)},
            )
        except Exception as error:  # a dry run never fails on cleanup
            logger.debug(f"Could not unlink the source of a dry run: {error}")


async def _remove_unbound_source(corpus: str, source_id: str, entry_key: str) -> None:
    """Remove a Source this attempt created when its records did not land.

    A Source is written before its records are staged, because staging needs
    its id. When staging fails the Source must not stay linked to a notebook
    with no ontology binding: it is removed again, with the same derived id and
    provenance check a recovery uses, so only the row this attempt created is
    touched. A linked Source the database refuses to delete is reported and
    kept, which the next import reconciles.
    """
    row = await _source_row(source_id)
    if row is None:
        return
    info = _as_object(row.get("processing_info"))
    if info.get("manifest_key") != entry_key:
        return
    bound = await _query(
        "SELECT id FROM ontology_source_binding "
        "WHERE source = type::thing('source', $id) AND status = 'active';",
        {"id": _ident(source_id)},
    )
    if _rows(bound):
        return
    del corpus
    try:
        await _query("DELETE type::thing('source', $id);", {"id": _ident(source_id)})
    except Exception as error:  # never mask the staging failure
        logger.warning(
            f"Could not remove the source left by a failed import of {entry_key}: {error}"
        )


async def _staged_extraction(corpus: str, extraction_id: str) -> str:
    """``complete``, ``partial`` or ``missing`` for an extraction's records."""
    del corpus
    if not extraction_id:
        return "missing"
    extraction = _first_row(
        await _query(
            "SELECT segment_count, source, status FROM type::thing($table, $ident);",
            {"table": "ontology_extraction", "ident": _ident(extraction_id)},
        )
    )
    if extraction is None:
        return "missing"
    if extraction.get("status") not in (None, "complete"):
        # The record states it is still being written: the last batch of a
        # large document never committed, whatever rows did land.
        return "partial"
    expected = int(extraction.get("segment_count") or 0)
    counted = await _query(
        "SELECT VALUE id FROM ontology_segment WHERE source = type::thing('source', $ident);",
        {"ident": _ident(str(extraction.get("source") or ""))},
    )
    values = counted if isinstance(counted, list) else [counted]
    found = len([value for value in values if value])
    if found <= 0:
        return "missing"
    return "complete" if found >= expected else "partial"


async def _existing_source(
    corpus: str, notebook_ids: Sequence[str], entry_key: str
) -> SourceRef | None:
    """The Source this manifest key was imported as before, from its bindings."""
    rows = await _query(
        "SELECT source, asset, asset_sha256, locator FROM ontology_source_binding "
        "WHERE corpus = type::thing('ontology_corpus', $ident) AND status = 'active';",
        {"ident": _corpus_ident(corpus)},
    )
    for row in _rows(rows):
        locator = row.get("locator") or {}
        if isinstance(locator, dict) and locator.get("manifest_key") != entry_key:
            continue
        source_id = str(row.get("source") or "")
        digest = str(row.get("asset_sha256") or "")
        if source_id and digest:
            return SourceRef(
                id=source_id, sha256=digest, notebook_ids=list(notebook_ids)
            )
    return None


async def _existing_extraction(source_id: str) -> dict[str, str | None]:
    rows = await _query(
        "SELECT extraction_key, metadata FROM ontology_extraction "
        "WHERE source = type::thing('source', $id);",
        {"id": _ident(source_id)},
    )
    for row in _rows(rows):
        metadata = row.get("metadata") or {}
        if isinstance(metadata, dict) and metadata.get("entry_key"):
            return {
                "extraction_key": str(row.get("extraction_key") or ""),
                "extract_sha256": metadata.get("extract_sha256"),
                "extraction_version": metadata.get("extraction_version"),
                "segment_count": metadata.get("segment_count"),
            }
    return {}


# --------------------------------------------------------------------------
# The run


def _now() -> datetime:
    """A timezone-aware timestamp, which the driver binds as a datetime."""
    return datetime.now(timezone.utc)


def _report_counts(items: Sequence[ItemReport]) -> dict[str, int]:
    counts = {CREATED: 0, REUSED: 0, REEXTRACTED: 0, FAILED: 0, SKIPPED: 0}
    for item in items:
        counts[item.outcome] = counts.get(item.outcome, 0) + 1
    return counts


async def run_import(
    *,
    job_id: str,
    root: Path | None,
    manifest: Manifest,
    manifest_sha256: str | None,
    options: ImportOptions,
    operator_id: str,
    extract: ExtractFn = extract_file,
) -> dict[str, Any]:
    """Run one import (or dry run) and finish its job record."""
    started = time.monotonic()
    await update_job(
        job_id, status="running", started_at=_now(), operator_id=operator_id
    )
    try:
        return await _run(
            job_id=job_id,
            root=root,
            manifest=manifest,
            manifest_sha256=manifest_sha256,
            options=options,
            extract=extract,
            started=started,
        )
    except (InvalidInputError, NotFoundError):
        raise
    except Exception as error:
        logger.opt(exception=True).error(f"Ontology import {job_id} failed: {error}")
        await update_job(
            job_id,
            status="failed",
            finished_at=_now(),
            report=json.dumps(
                {
                    "error": type(error).__name__,
                    "detail": "the import stopped unexpectedly; nothing partial was published",
                }
            ),
        )
        raise


async def _verify_importable(
    *,
    root: Path,
    manifest: Manifest,
    inventory: Any,
    options: ImportOptions,
    extract: ExtractFn,
) -> dict[str, Any]:
    """Read every matched item so a dry run reports what an import would find.

    A dry run stages nothing and publishes nothing, but it still parses each
    file: the failures that matter (a scanned page nobody can read, a document
    without a text layer, a converter that is not installed) happen inside the
    extractor, and an inventory that only inspects signatures would report them
    as matched. The managed Source is written so a later import over the same
    bytes is not charged twice for OCR, and no ontology record is staged.
    """
    items: list[ItemReport] = []
    for item in inventory.items:
        if item.outcome != MATCHED:
            items.append(
                ItemReport(
                    key=item.key,
                    outcome=SKIPPED,
                    label=item.label,
                    collection=item.collection,
                    reason=item.reason,
                    detail=item.detail,
                )
            )
            continue
        entry = next(entry for entry in manifest.items if entry.key == item.key)
        existing = await _bound_source(options.corpus, options.notebook_ids, entry.key)
        expected = await _existing_extraction(existing.id) if existing else {}
        staged = (
            await _staged_extraction(
                options.corpus, str(expected.get("extraction_key") or "")
            )
            if expected
            else "missing"
        )
        outcome = await _process_entry(
            root=root,
            entry=entry,
            options=options,
            extract=extract,
            existing=existing,
            expected=expected,
            content_label=options.body or item.label,
            batch_index=1,
            staged_extraction=staged,
            stage=False,
        )
        items.append(outcome.report)
    return {
        "items": [item.as_dict() for item in items],
        "counts": _report_counts(items),
        "errors": [
            f"{item.key}: {item.reason}" for item in items if item.outcome == FAILED
        ],
    }


async def _run(
    *,
    job_id: str,
    root: Path | None,
    manifest: Manifest,
    manifest_sha256: str | None,
    options: ImportOptions,
    extract: ExtractFn,
    started: float,
) -> dict[str, Any]:
    resolved_root = resolve_root(root)
    inventory = await asyncio.to_thread(
        scan_inventory, resolved_root, manifest, options=options.extraction
    )
    references = collection_counts(manifest.items)
    report: dict[str, Any] = {
        "inventory": inventory.as_dict(),
        "items": [],
        "counts": {},
        "document_count": len(inventory.importable),
        "reference_count": sum(references.values()),
        "references": references,
        "batches": [],
        "errors": [],
        "formats": inventory.formats,
        "duration_seconds": 0.0,
    }
    if options.dry_run:
        report.update(
            await _verify_importable(
                root=resolved_root,
                manifest=manifest,
                inventory=inventory,
                options=options,
                extract=extract,
            )
        )
        counts = report["counts"]
        importable = len(inventory.importable)
        ready = counts[CREATED] + counts[REUSED] + counts[REEXTRACTED]
        status = "succeeded" if ready == importable else "partial"
        if importable and ready == 0:
            status = "failed"
        report["duration_seconds"] = round(time.monotonic() - started, 3)
        await update_job(
            job_id,
            status=status,
            finished_at=_now(),
            item_count=len(inventory.items),
            document_count=ready,
            reference_count=report["reference_count"],
            report=json.dumps(report),
        )
        return (await get_job(job_id)) or {}

    if not inventory.importable:
        report["counts"] = _report_counts([])
        report["errors"] = [
            "no manifest entry could be imported; see the inventory outcomes"
        ]
        report["duration_seconds"] = round(time.monotonic() - started, 3)
        await update_job(
            job_id,
            status="failed",
            finished_at=_now(),
            item_count=len(inventory.items),
            document_count=0,
            reference_count=report["reference_count"],
            report=json.dumps(report),
        )
        return (await get_job(job_id)) or {}

    await ontology_repository.get_corpus(options.corpus)
    if options.expected_snapshot is not None:
        ontology_repository.parse_snapshot_id(options.expected_snapshot)

    items_report: list[ItemReport] = []
    staged_segments = 0
    batch_index = 1

    for item in inventory.items:
        if item.outcome != MATCHED:
            items_report.append(
                ItemReport(
                    key=item.key,
                    outcome=SKIPPED,
                    label=item.label,
                    collection=item.collection,
                    reason=item.reason,
                    detail=item.detail,
                )
            )
            continue
        entry = next(entry for entry in manifest.items if entry.key == item.key)
        content_label = options.body or item.label
        existing = await _bound_source(options.corpus, options.notebook_ids, entry.key)
        expected = await _existing_extraction(existing.id) if existing else {}
        staged = (
            await _staged_extraction(
                options.corpus, str(expected.get("extraction_key") or "")
            )
            if expected
            else "missing"
        )
        # Each staged batch is one transaction, so it needs a batch index of
        # its own: an item that stages nothing must not consume one.
        outcome = await _process_entry(
            root=resolved_root,
            entry=entry,
            options=options,
            extract=extract,
            existing=existing,
            expected=expected,
            content_label=content_label,
            batch_index=batch_index,
            staged_extraction=staged,
        )
        if outcome.batches:
            report["batches"].append(
                {
                    "index": batch_index,
                    "key": entry.key,
                    "items": len(outcome.items),
                    "transactions": outcome.batches,
                }
            )
            batch_index += outcome.batches
            staged_segments += len(outcome.items) - 2
        items_report.append(outcome.report)

    counts = _report_counts(items_report)
    succeeded = counts[CREATED] + counts[REUSED] + counts[REEXTRACTED]
    status = "succeeded" if succeeded == len(inventory.importable) else "partial"
    if succeeded == 0:
        status = "failed"
    report["items"] = [item.as_dict() for item in items_report]
    report["counts"] = counts
    report["segments"] = staged_segments
    report["duration_seconds"] = round(time.monotonic() - started, 3)
    if status == "partial":
        report["errors"] = [
            f"{item.key}: {item.reason}"
            for item in items_report
            if item.outcome == FAILED
        ]
    await update_job(
        job_id,
        status=status,
        finished_at=_now(),
        item_count=len(inventory.items),
        document_count=succeeded,
        reference_count=report["reference_count"],
        report=json.dumps(report),
    )
    return (await get_job(job_id)) or {}


# --------------------------------------------------------------------------
# Entry point used by the API and the worker


async def start_import(
    *,
    manifest: Manifest,
    manifest_key: str,
    manifest_sha256: str | None,
    options: ImportOptions,
    operator_id: str,
    job_id: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Create the job record for an import about to be queued or planned."""
    await ontology_repository.get_corpus(options.corpus)
    ontology_repository.parse_scope(list(options.notebook_ids))
    if options.expected_snapshot is not None:
        ontology_repository.parse_snapshot_id(options.expected_snapshot)
    return await create_job(
        job_id=job_id or new_job_id(),
        corpus=options.corpus,
        operator_id=operator_id,
        manifest_sha256=manifest_sha256,
        manifest_key=manifest_key,
        note=note,
        expected_snapshot=options.expected_snapshot,
        dry_run=options.dry_run,
        notebook_ids=options.notebook_ids,
    )


def options_from_settings_for_import(
    corpus: str,
    notebook_ids: Sequence[str],
    *,
    settings: Any,
    expected_snapshot: str | None = None,
    dry_run: bool = False,
    body: str | None = None,
) -> ImportOptions:
    return ImportOptions(
        corpus=corpus,
        notebook_ids=list(notebook_ids),
        expected_snapshot=expected_snapshot,
        dry_run=dry_run,
        body=body,
        extraction=options_from_settings(settings),
    )


def canonical_manifest_digest(manifest: Manifest) -> str:
    return ontology_repository.make_key(
        "ontology_import_manifest", canonical_json(manifest)
    )
