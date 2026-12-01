import asyncio
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from loguru import logger

from api.command_service import CommandService
from open_notebook.exceptions import (
    ConfigurationError,
    InvalidInputError,
    OpenNotebookError,
)
from open_notebook.ontology import importer
from open_notebook.ontology import manifest as manifest_module
from open_notebook.ontology.auth import OperatorIdentity, require_operator
from open_notebook.ontology.config import get_ontology_settings
from open_notebook.ontology.readiness import evaluate_readiness
from open_notebook.utils.encryption import get_secret_from_env

router = APIRouter()

OperatorDep = Annotated[OperatorIdentity, Depends(require_operator)]

ONTOLOGY_COMMAND_APP = "open_notebook"
IMPORT_COMMAND_NAME = "ontology_import"


async def require_import_ready() -> None:
    readiness = await evaluate_readiness()
    if not readiness.import_ready:
        raise HTTPException(
            status_code=503,
            detail="Ontology import is not ready: "
            + ", ".join(readiness.import_issues),
        )


async def require_publication_ready() -> None:
    readiness = await evaluate_readiness()
    if not readiness.publication_ready:
        raise HTTPException(
            status_code=503,
            detail="Ontology publication is not ready: "
            + ", ".join(readiness.publication_issues),
        )


ImportReadyDep = Annotated[None, Depends(require_import_ready)]
PublicationReadyDep = Annotated[None, Depends(require_publication_ready)]


async def require_operator_registered() -> None:
    """An import records its operator, so the operator must be configured."""
    readiness = await evaluate_readiness()
    if not (
        readiness.checks.get("operator_identity")
        and readiness.checks.get("operator_credential")
    ):
        raise HTTPException(
            status_code=503,
            detail="Ontology operator identity is not configured: "
            + ", ".join(
                check
                for check in ("operator_identity", "operator_credential")
                if not readiness.checks.get(check)
            ),
        )


OperatorReadyDep = Annotated[None, Depends(require_operator_registered)]


@router.get("/ontology/readiness")
async def ontology_readiness() -> dict:
    readiness = await evaluate_readiness()
    return readiness.as_response()


@router.get("/ontology/operator")
async def ontology_operator(identity: OperatorDep) -> dict:
    from open_notebook.ontology.verifier import get_verifier_status

    status = get_verifier_status()
    return {
        "operator_id": identity.id,
        "verifier": {
            "version": status.version,
            "sha256": status.sha256,
            "preflight_ok": status.preflight_ok,
        },
    }


@router.post("/ontology/imports", status_code=202)
async def create_ontology_import(
    body: dict[str, Any],
    _ready: ImportReadyDep,
    _operator_registered: OperatorReadyDep,
    identity: OperatorDep,
) -> JSONResponse:
    """Queue an ontology import, or answer a dry run without writing anything.

    The request names a manifest key inside the configured read-only import
    root, the corpus it feeds, the notebooks its Sources join, the snapshot it
    expects to extend and whether it is a dry run. The operator is always the
    server-configured identity; a body that tries to set one is rejected.
    """
    for forbidden in ("operator_id", "operator", "root", "import_root", "path"):
        if forbidden in body:
            raise HTTPException(
                status_code=400,
                detail=f"'{forbidden}' is server-configured and may not be set by a request",
            )
    settings = get_ontology_settings()
    if settings.import_root is None:
        # A configuration-domain failure, answered as 422 by the app's typed
        # handler. It is raised before a body is walked for a manifest key
        # that could never be resolved.
        raise ConfigurationError("Ontology import root is not configured (import_root)")
    manifest_key = manifest_module.manifest_file_key(body.get("manifest_key"))
    manifest_path = manifest_module.resolve_manifest_key(
        settings.import_root, manifest_key
    )
    manifest, manifest_sha = await _load(manifest_module.load_manifest, manifest_path)
    # The manifest names its corpus and collections; a request selects the
    # corpus it feeds and the notebooks its Sources join.
    options = importer.options_from_settings_for_import(
        _require_text(body, "corpus"),
        _require_notebooks(body),
        settings=settings,
        expected_snapshot=_optional_text(body, "expected_snapshot"),
        dry_run=bool(body.get("dry_run", False)),
        body=_optional_text(body, "body"),
    )
    # An unknown corpus, an empty notebook scope or a malformed expected
    # snapshot raises a typed error the app's handler maps to its status.
    job = await importer.start_import(
        manifest=manifest,
        manifest_key=manifest_key,
        manifest_sha256=manifest_sha,
        options=options,
        operator_id=identity.id,
    )
    if options.dry_run:
        finished = await importer.run_import(
            job_id=job["job_id"],
            root=settings.import_root,
            manifest=manifest,
            manifest_sha256=manifest_sha,
            options=options,
            operator_id=identity.id,
        )
        return JSONResponse(status_code=200, content=finished)
    command_id = await _submit(job["job_id"])
    await importer.update_job(job["job_id"], command_id=command_id)
    queued = await importer.get_job(job["job_id"])
    return JSONResponse(status_code=202, content=queued or job)


@router.get("/ontology/imports")
async def list_ontology_imports(corpus: str | None = None, limit: int = 50) -> dict:
    """Recent import jobs, newest first; a corpus narrows the list."""
    if not 1 <= limit <= 200:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 200")
    jobs = await importer.list_jobs(corpus, limit=limit)
    return {"jobs": jobs}


@router.get("/ontology/imports/{job_id}")
async def get_ontology_import(job_id: str) -> dict:
    """One import job: its status, counts and per-item report."""
    job = await importer.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Ontology import job not found")
    if job.get("status") in ("queued", "running") and job.get("command_id"):
        job = await _refresh_from_command(job)
    return job


@router.post("/ontology/reviews", status_code=501)
async def create_ontology_review(
    _ready: PublicationReadyDep, identity: OperatorDep
) -> dict:
    return {
        "operator_id": identity.id,
        "detail": "Ontology review is not implemented until step 5 (#21)",
    }


@router.post("/ontology/snapshots/{snapshot_id}/publish", status_code=501)
async def publish_ontology_snapshot(
    snapshot_id: str,
    _ready: PublicationReadyDep,
    identity: OperatorDep,
) -> dict:
    return {
        "operator_id": identity.id,
        "snapshot_id": snapshot_id,
        "detail": "Ontology publication is not implemented until step 5 (#21)",
    }


def _require_text(body: dict[str, Any], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(status_code=400, detail=f"'{name}' is required")
    return value.strip()


def _optional_text(body: dict[str, Any], name: str) -> str | None:
    value = body.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"'{name}' must be a string")
    return value.strip() or None


def _require_notebooks(body: dict[str, Any]) -> list[str]:
    value = body.get("notebook_ids")
    if not isinstance(value, list) or not value:
        raise HTTPException(
            status_code=400, detail="'notebook_ids' must be a non-empty list"
        )
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise HTTPException(
                status_code=400, detail="every notebook id must be a string"
            )
    return [item.strip() for item in value]


async def _load(loader: Any, path: Any) -> Any:
    try:
        return await asyncio.to_thread(loader, path)
    except OpenNotebookError:
        raise
    except Exception as error:
        raise InvalidInputError(f"the manifest could not be read: {error}") from error


async def _submit(job_id: str) -> str:
    try:
        return await CommandService.submit_command_job(
            ONTOLOGY_COMMAND_APP, IMPORT_COMMAND_NAME, {"job_id": job_id}
        )
    except OpenNotebookError:
        raise
    except Exception as error:
        logger.error(f"Ontology import job {job_id} could not be queued: {error}")
        await importer.update_job(
            job_id,
            status="failed",
            report=json.dumps(
                {
                    "error": "queue_failed",
                    "detail": "the job could not be queued",
                }
            ),
        )
        raise HTTPException(
            status_code=503,
            detail="The ontology import could not be queued; is the worker running?",
        ) from error


async def _refresh_from_command(job: dict[str, Any]) -> dict[str, Any]:
    """Ask surreal-commands whether the queued job finished first.

    A worker that dies after taking the job leaves the row ``running``; the
    command's own terminal state is the truth, so the job record follows it.
    """
    command_id = job.get("command_id")
    try:
        status = await CommandService.get_command_status(str(command_id))
    except Exception:
        return job
    state = status.get("status")
    if state == "failed" and job.get("status") in ("queued", "running"):
        message = str(status.get("error_message") or "the import job failed")
        await importer.update_job(
            job["job_id"],
            status="failed",
            report=json.dumps({"error": "command_failed", "detail": message[:200]}),
        )
        return (await importer.get_job(job["job_id"])) or job
    return job


def include_ontology_router(app: FastAPI) -> bool:
    """Register the ontology API only when both activation preconditions hold."""
    settings = get_ontology_settings()
    if not settings.enabled:
        return False
    if not get_secret_from_env("OPEN_NOTEBOOK_PASSWORD"):
        return False
    app.include_router(router, prefix="/api", tags=["ontology"])
    return True
