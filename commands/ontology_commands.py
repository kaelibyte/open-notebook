"""Ontology import commands (issue #19).

The API creates the job record and asks for the extract in a background worker:
parsing a collection is minutes of CPU, and the API must answer while it runs.
The worker trusts only the job id it is given and reads everything else (the
assigned operator, the manifest location digest, the corpus and its notebook
scope) from that record or from server-side configuration.

No ``from __future__ import annotations`` here: with it, the classes below are
typed as strings, and the input LangChain builds from the command signature
cannot resolve ``OntologyImportInput`` once the module finishes importing. The
API then refuses every submission with a Pydantic "not fully defined" error
and the import can never be queued.
"""

import time
from typing import Any, Optional

from loguru import logger
from surreal_commands import CommandInput, CommandOutput, command

from open_notebook.exceptions import (
    ConfigurationError,
    InvalidInputError,
    NotFoundError,
)
from open_notebook.ontology import importer
from open_notebook.ontology import manifest as manifest_module
from open_notebook.ontology.config import get_ontology_settings
from open_notebook.ontology.extraction.registry import options_from_settings


class OntologyImportInput(CommandInput):
    job_id: str


class OntologyImportOutput(CommandOutput):
    success: bool
    job_id: str
    status: str
    document_count: int = 0
    reference_count: int = 0
    error_message: Optional[str] = None


@command(
    "ontology_import",
    app="open_notebook",
    retry={
        # An import is expensive and writes Sources; a transient database
        # conflict is retried, an invalid manifest or a missing corpus is not.
        "max_attempts": 3,
        "wait_strategy": "exponential_jitter",
        "wait_min": 2,
        "wait_max": 60,
        "stop_on": [
            ValueError,
            ConfigurationError,
            InvalidInputError,
            NotFoundError,
        ],
        "retry_log_level": "debug",
    },
)
async def ontology_import_command(
    input_data: OntologyImportInput,
) -> OntologyImportOutput:
    """Run one queued ontology import to completion."""
    started = time.time()
    job = await importer.get_job(input_data.job_id)
    if job is None:
        raise ValueError(f"Ontology import job {input_data.job_id} no longer exists")
    status = str(job.get("status"))
    if status not in ("queued", "partial", "failed"):
        logger.info(f"Ontology import {input_data.job_id} is already {status}")
        return OntologyImportOutput(
            success=status in ("succeeded", "partial"),
            job_id=input_data.job_id,
            status=status,
            execution_time=time.time() - started,
        )

    settings = get_ontology_settings()
    if not settings.enabled:
        raise ConfigurationError(
            "ontology mode is not enabled; an ontology import cannot run"
        )
    corpus = job.get("corpus") or job.get("corpus_key")
    if not corpus:
        raise InvalidInputError("the import job names no corpus")
    notebook_ids = list(job.get("notebook_ids") or [])
    if not notebook_ids:
        raise InvalidInputError("the import job names no notebook scope")

    manifest, manifest_sha = await _load_job_manifest(job)
    job_manifest_sha = job.get("manifest_sha256")
    if job_manifest_sha and manifest_sha and job_manifest_sha != manifest_sha:
        raise InvalidInputError(
            "the manifest changed after this job was queued; submit a new import "
            "so it is recorded against the manifest that actually ran"
        )
    options = importer.ImportOptions(
        corpus=str(corpus),
        notebook_ids=notebook_ids,
        expected_snapshot=job.get("expected_snapshot"),
        dry_run=bool(job.get("dry_run")),
        extraction=options_from_settings(settings),
    )
    result = await importer.run_import(
        job_id=input_data.job_id,
        root=settings.import_root,
        manifest=manifest,
        manifest_sha256=manifest_sha,
        options=options,
        operator_id=str(job.get("operator_id") or settings.operator_id or "unknown"),
    )
    report = result.get("report") or {}
    return OntologyImportOutput(
        success=str(result.get("status")) in ("succeeded", "partial"),
        job_id=input_data.job_id,
        status=str(result.get("status")),
        document_count=int(result.get("document_count") or 0),
        reference_count=int(result.get("reference_count") or 0),
        execution_time=time.time() - started,
        execution_metadata={
            "counts": report.get("counts") or {},
            "batches": len(report.get("batches") or []),
        },
    )


async def _load_job_manifest(
    job: dict[str, Any],
) -> tuple[manifest_module.Manifest, str | None]:
    from pathlib import Path

    settings = get_ontology_settings()
    if settings.import_root is None:
        raise ConfigurationError(
            "the import root is not configured; set "
            "OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT before running an import"
        )
    root = settings.import_root
    key = (job.get("report") or {}).get("manifest_key") or job.get("manifest_key")
    if not key:
        raise InvalidInputError("the import job names no manifest")
    path: Path = manifest_module.resolve_manifest_key(root, str(key))
    manifest, digest = manifest_module.load_manifest(path)
    return manifest, digest
