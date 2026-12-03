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
    NotFoundError,
    OpenNotebookError,
)
from open_notebook.ontology import applicability as applicability_module
from open_notebook.ontology import graph as graph_module
from open_notebook.ontology import importer
from open_notebook.ontology import manifest as manifest_module
from open_notebook.ontology import matrix as matrix_module
from open_notebook.ontology import repository as repository_module
from open_notebook.ontology import retrieval as retrieval_module
from open_notebook.ontology import review as review_module
from open_notebook.ontology import viewer as viewer_module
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


@router.get("/ontology/corpora")
async def list_ontology_corpora(limit: int = 100, offset: int = 0) -> dict:
    """One page of the corpora this deployment holds, so a reader can pick one.

    Listing is a read of corpus keys and labels, not of any evidence: it needs
    no notebook scope, and a corpus whose snapshot is not published still
    appears (its own state says why it cannot be read yet).
    """
    return await repository_module.list_corpora(limit=limit, offset=offset)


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


@router.post("/ontology/reviews", status_code=201)
async def create_ontology_review(
    body: dict[str, Any],
    _ready: PublicationReadyDep,
    identity: OperatorDep,
) -> JSONResponse:
    """Review a staged snapshot and record the operator's decision.

    The request names the snapshot, the notebooks its scope must still cover,
    the decision (``approve`` by default, or ``reject``), the rationale and the
    operator's supporting evidence. A deviation or precedence decision needs
    evidence. The actor is always the server-configured operator.
    """
    for forbidden in ("actor", "operator_id", "operator"):
        if forbidden in body:
            raise HTTPException(
                status_code=400,
                detail=f"'{forbidden}' is server-configured and may not be set by a request",
            )
    decision = body.get("decision", "approve")
    if decision not in ("approve", "reject"):
        raise HTTPException(
            status_code=400, detail="'decision' must be 'approve' or 'reject'"
        )
    evidence = _evidence(body)
    requires_evidence = body.get("requires_supporting_evidence") is True or (
        isinstance(body.get("acknowledgement"), dict)
        and body["acknowledgement"].get("reported") is True
    )
    if requires_evidence and not _supported(evidence):
        raise HTTPException(
            status_code=400,
            detail=(
                "this review records a departure or precedence decision and needs "
                "supporting evidence: at least one evidence entry with a locator"
            ),
        )
    try:
        result = await review_module.create_review(
            snapshot_id=_require_text(body, "snapshot_id"),
            notebook_ids=_require_notebooks(body),
            actor=identity.id,
            decision=decision,
            rationale=_optional_text(body, "rationale"),
            evidence=evidence,
            acknowledgement=body.get("acknowledgement"),
            expected_version=body.get("expected_version"),
        )
    except review_module.PublishRejected as refusal:
        return JSONResponse(
            status_code=409,
            content={"detail": str(refusal), "problems": refusal.problems},
        )
    except repository_module.PublishConflict as conflict:
        return JSONResponse(
            status_code=409,
            content={"detail": str(conflict), "kind": conflict.kind},
        )
    return JSONResponse(status_code=201, content=result)


@router.post("/ontology/snapshots/{snapshot_id}/publish", status_code=201)
async def publish_ontology_snapshot(
    snapshot_id: str,
    body: dict[str, Any],
    _ready: PublicationReadyDep,
    identity: OperatorDep,
) -> JSONResponse:
    """Publish an approved snapshot through the compare-and-set step.

    The publication re-runs the semantic review over the current inputs and
    refuses the publish when the binding moved since the approval, when a
    required check is missing, or when the active pointer is not what the
    caller expects. A refused publish leaves the previous snapshot active.
    """
    for forbidden in ("actor", "operator_id", "operator"):
        if forbidden in body:
            raise HTTPException(
                status_code=400,
                detail=f"'{forbidden}' is server-configured and may not be set by a request",
            )
    try:
        result = await review_module.publish_snapshot(
            snapshot_id=snapshot_id,
            notebook_ids=_require_notebooks(body),
            actor=identity.id,
            expected_version=_require_int(body, "expected_version"),
            expected_binding_generation=_optional_int(
                body, "expected_binding_generation"
            ),
            expected_previous_snapshot=body.get(
                "expected_previous_snapshot", "__current__"
            ),
            acknowledgement=body.get("acknowledgement"),
            rationale=_optional_text(body, "rationale"),
        )
    except review_module.PublishRejected as refusal:
        return JSONResponse(
            status_code=409,
            content={"detail": str(refusal), "problems": refusal.problems},
        )
    except repository_module.PublishConflict as conflict:
        return JSONResponse(
            status_code=409,
            content={"detail": str(conflict), "kind": conflict.kind},
        )
    return JSONResponse(status_code=201, content=result)


@router.post("/ontology/applicability")
async def evaluate_ontology_applicability(body: dict[str, Any]) -> dict:
    """Evaluate which reviewed requirements govern a part, and record the matrix.

    The request names the corpus, the notebooks that scope the evidence, the
    application profile and optionally the snapshot to pin. Every read goes
    through the notebook scope, so the matrix sees only the records the caller's
    notebooks reach. The matrix is recorded as an append-only row and returned
    with its outcomes, reasons, acceptance criteria, evidence and exact
    locators: a candidate assertion never produces a governing row, a verified
    false condition excludes, and a requirement whose outcome waits for a
    known contingency is conditional on that trigger.
    """
    corpus = _require_text(body, "corpus")
    notebook_ids = _require_notebooks(body)
    profile_body = body.get("profile")
    if not isinstance(profile_body, dict):
        raise HTTPException(status_code=400, detail="'profile' must be an object")
    if "operator_id" in profile_body or "operator" in profile_body:
        raise HTTPException(
            status_code=400,
            detail="'operator_id' is server-configured and may not be set by a request",
        )
    # A malformed profile raises the domain's InvalidInputError, which the
    # app's registered handler answers as a 400.
    profile = applicability_module.parse_profile(profile_body)
    compare = _compare_pairs(body)
    snapshot_id = _optional_text(body, "snapshot_id")
    vocabulary = _vocabulary(body)
    equivalents = _equivalents(body)
    resolution = body.get("resolution")
    if resolution is not None and not isinstance(resolution, dict):
        raise HTTPException(status_code=400, detail="'resolution' must be an object")
    session = body.get("session")
    if session is not None and not isinstance(session, dict):
        raise HTTPException(status_code=400, detail="'session' must be an object")
    return await matrix_module.evaluate_and_record(
        corpus_id=corpus,
        notebook_ids=notebook_ids,
        profile=profile,
        snapshot_id=snapshot_id,
        session=session,
        compare=compare,
        vocabulary=vocabulary,
        subject_equivalents=equivalents,
        resolution=resolution,
    )


@router.get("/ontology/applicability/{matrix_id}")
async def get_ontology_applicability(
    matrix_id: str, corpus: str, notebook_ids: str
) -> dict:
    """One recorded applicability matrix, under a live notebook scope."""
    return await matrix_module.get_matrix(
        corpus, _scope_list(notebook_ids, required=True), matrix_id
    )


@router.get("/ontology/applicability")
async def list_ontology_applicability(
    corpus: str, notebook_ids: str, snapshot_id: str | None = None, limit: int = 20
) -> dict:
    """The recorded applicability matrices of a corpus, newest first."""
    return await matrix_module.list_matrices(
        corpus,
        _scope_list(notebook_ids, required=True),
        snapshot_id=snapshot_id,
        limit=limit,
    )


@router.get("/ontology/snapshots/{snapshot_id}")
async def get_ontology_snapshot(
    snapshot_id: str, notebook_ids: str | None = None
) -> dict:
    """One snapshot's review and publication state under a live notebook scope."""
    return await review_module.snapshot_state(snapshot_id, _scope_list(notebook_ids))


@router.get("/ontology/snapshots/{snapshot_id}/validation")
async def validate_ontology_snapshot(
    snapshot_id: str, notebook_ids: str | None = None
) -> dict:
    """Whether the snapshot can be reviewed at all, and why not when it cannot."""
    return await review_module.validate_snapshot(snapshot_id, _scope_list(notebook_ids))


@router.get("/ontology/reviews")
async def list_ontology_reviews(
    corpus: str,
    notebook_ids: str,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    """The review and decision history of one corpus, one stable page at a time.

    Entries come from the append-only decision rows, so they reproduce what was
    decided, by whom and against which binding rather than the snapshot's
    current state. Only review and publication events are listed here; the gap
    placements have their own queue.
    """
    history = await review_module.snapshot_history(
        corpus, _scope_list(notebook_ids, required=True), limit=limit, offset=offset
    )
    reviews = [event for event in history["events"] if event["kind"] == "review"]
    publications = [
        event for event in history["events"] if event["kind"] == "publication"
    ]
    return {
        "corpus_id": history["corpus_id"],
        "active_snapshot": history["active_snapshot"],
        "limit": history["limit"],
        "offset": history["offset"],
        "total": history["total"],
        "has_more": history["has_more"],
        "next_offset": history["next_offset"],
        "reviews": reviews,
        "publications": publications,
    }


@router.get("/ontology/snapshots/{snapshot_id}/history")
async def get_ontology_snapshot_history(
    snapshot_id: str, notebook_ids: str | None = None, limit: int = 50, offset: int = 0
) -> dict:
    state = await review_module.snapshot_state(snapshot_id, _scope_list(notebook_ids))
    return await review_module.snapshot_history(
        state["corpus_id"], _scope_list(notebook_ids), limit=limit, offset=offset
    )


@router.get("/ontology/gaps")
async def list_ontology_gaps(
    corpus: str,
    notebook_ids: str,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    """The unresolved-inputs queue, one stable page at a time."""
    return await review_module.list_gaps(
        corpus,
        _scope_list(notebook_ids, required=True),
        status=status,
        limit=limit,
        offset=offset,
    )


@router.get("/ontology/history")
async def get_ontology_history(
    corpus: str,
    notebook_ids: str,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    """The review, publication and supersession history of a corpus."""
    return await review_module.snapshot_history(
        corpus,
        _scope_list(notebook_ids, required=True),
        limit=limit,
        offset=offset,
    )


@router.get("/ontology/evidence/{revision_id}/access")
async def get_ontology_evidence_access(
    revision_id: str, corpus: str, snapshot: str, notebook_ids: str
) -> dict:
    """Whether a published revision's evidence is still reachable."""
    return await review_module.published_evidence_access(
        corpus, snapshot, revision_id, _scope_list(notebook_ids, required=True)
    )


@router.get("/ontology/graph")
async def get_ontology_graph(
    corpus: str,
    notebook_ids: str | None = None,
    snapshot_id: str | None = None,
    mode: str = "all",
    focus: str | None = None,
    depth: int = 1,
    limit: int = graph_module.GRAPH_MAX_NODES,
    query: str | None = None,
) -> dict:
    """One scope's asserted graph, with the provenance of every node and edge.

    Every read is scoped by the corpus and the caller's notebooks and pinned
    to the active published snapshot, exactly as every other ontology read is:
    a notebook the caller does not reach contributes nothing, an unscopeable
    corpus is refused rather than drawn empty, and no node or edge carries
    source text, only locators and digests.
    """
    notebooks = _scope_list(notebook_ids, required=True)
    try:
        return await graph_module.graph(
            corpus,
            notebooks,
            snapshot_id=snapshot_id,
            mode=mode,
            focus=focus,
            depth=depth,
            limit=limit,
            query=query,
        )
    except OpenNotebookError:
        raise
    except Exception as error:
        logger.error(f"Ontology graph read failed: {error}")
        raise HTTPException(
            status_code=500, detail="The ontology graph could not be read"
        ) from error


@router.post("/ontology/graph/applicability")
async def get_ontology_graph_applicability(body: dict[str, Any]) -> dict:
    """One recorded matrix's rows keyed by assertion, for the graph's overlay.

    The matrix is read, never re-evaluated, so the graph paints what was
    decided and when. A matrix whose snapshot is no longer active is flagged
    ``stale`` instead of being quietly dropped.
    """
    return await graph_module.applicability_view(
        _require_text(body, "corpus"),
        _require_notebooks(body),
        _require_text(body, "matrix_id"),
    )


@router.get("/ontology/graph/lineage")
async def get_ontology_graph_lineage(
    corpus: str,
    notebook_ids: str | None = None,
    snapshot_id: str | None = None,
) -> dict:
    """A snapshot's publication chain, with a diff per consecutive snapshot."""
    return await graph_module.lineage(
        corpus, _scope_list(notebook_ids, required=True), snapshot_id
    )


def _compare_pairs(body: dict[str, Any]) -> list[list[str]]:
    value = body.get("compare")
    if value is None:
        return []
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail="'compare' must be a list")
    pairs: list[list[str]] = []
    for entry in value:
        if (
            not isinstance(entry, list)
            or len(entry) != 2
            or not all(isinstance(item, str) and item.strip() for item in entry)
        ):
            raise HTTPException(
                status_code=400,
                detail="every 'compare' entry must name exactly two records",
            )
        pairs.append([entry[0].strip(), entry[1].strip()])
    return pairs


def _vocabulary(body: dict[str, Any]) -> dict[str, dict[str, str]] | None:
    value = body.get("vocabulary")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="'vocabulary' must be an object")
    vocabulary: dict[str, dict[str, str]] = {}
    for name, entry in value.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            raise HTTPException(
                status_code=400,
                detail="every 'vocabulary' entry must be an object of reviewed terms",
            )
        vocabulary[name] = {
            str(key): str(item) for key, item in entry.items() if item is not None
        }
    return vocabulary


def _equivalents(body: dict[str, Any]) -> list[list[str]] | None:
    value = body.get("subject_equivalents")
    if value is None:
        return None
    if not isinstance(value, list):
        raise HTTPException(
            status_code=400, detail="'subject_equivalents' must be a list"
        )
    groups: list[list[str]] = []
    for entry in value:
        if not isinstance(entry, list) or not all(
            isinstance(item, str) for item in entry
        ):
            raise HTTPException(
                status_code=400,
                detail="every 'subject_equivalents' entry must list subject ids",
            )
        groups.append(list(entry))
    return groups


def _scope_list(raw: str | None, *, required: bool = False) -> list[str]:
    items = [item.strip() for item in (raw or "").split(",") if item.strip()]
    if required and not items:
        raise HTTPException(
            status_code=400, detail="'notebook_ids' must name at least one notebook"
        )
    return items


def _evidence(body: dict[str, Any]) -> list[dict[str, Any]]:
    value = body.get("evidence")
    if value is None:
        return []
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail="'evidence' must be a list")
    for item in value:
        if not isinstance(item, dict):
            raise HTTPException(
                status_code=400, detail="every evidence entry must be an object"
            )
    return value


def _supported(evidence: list[dict[str, Any]]) -> bool:
    """True when some evidence entry points at a record, URL or digest."""
    for entry in evidence:
        if any(entry.get(name) for name in ("record", "record_id", "url", "digest")):
            return True
        locator = entry.get("locator")
        if isinstance(locator, dict) and locator:
            return True
    return False


def _require_int(body: dict[str, Any], name: str) -> int:
    value = body.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"'{name}' must be an integer")
    return value


def _optional_int(body: dict[str, Any], name: str) -> int | None:
    value = body.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"'{name}' must be an integer")
    return value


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


def _evidence_scope(
    corpus: str, notebook_ids: str | None, snapshot_id: str | None
) -> retrieval_module.RetrievalScope:
    """The scope a file or citation endpoint reads: corpus, notebooks, snapshot."""
    return retrieval_module.RetrievalScope(
        corpus=corpus,
        notebook_ids=_scope_list(notebook_ids, required=True),
        snapshot_id=snapshot_id,
    )


@router.get("/ontology/evidence/{evidence_id}")
async def get_ontology_evidence(
    evidence_id: str,
    corpus: str,
    notebook_ids: str | None = None,
    snapshot_id: str | None = None,
) -> dict:
    """One registered evidence record, with its citation and live binding.

    The evidence is read from the corpus' pinned published snapshot under the
    caller's notebooks, so an id outside that scope is a ``404`` exactly as an
    id that names nothing, and a source deleted or replaced since the answer
    was given is reported instead of returned.
    """
    try:
        return await retrieval_module.resolve_evidence(
            _evidence_scope(corpus, notebook_ids, snapshot_id), evidence_id
        )
    except OpenNotebookError:
        raise
    except Exception as error:
        logger.error(f"Ontology evidence {evidence_id} could not be read: {error}")
        raise HTTPException(
            status_code=500, detail="The evidence could not be read"
        ) from error


@router.post("/ontology/reviews/preflight")
async def preflight_ontology_review(
    body: dict[str, Any],
    _ready: PublicationReadyDep,
    identity: OperatorDep,
) -> JSONResponse:
    """Whether an operator may review this snapshot now, or it already moved.

    The queue reads this before it shows the review controls, so a reviewer
    whose version moved is turned away before they acknowledge anything. It
    writes nothing. A version that moved answers ``409`` with ``kind:
    "review_stale"``, the same answer a review that lost the compare-and-set
    gets.
    """
    for forbidden in ("actor", "operator_id", "operator"):
        if forbidden in body:
            raise HTTPException(
                status_code=400,
                detail=f"'{forbidden}' is server-configured and may not be set by a request",
            )
    try:
        state = await review_module.review_preflight(
            _require_text(body, "snapshot_id"),
            _require_notebooks(body),
            expected_version=_optional_int(body, "expected_version"),
        )
    except repository_module.PublishConflict as conflict:
        return JSONResponse(
            status_code=409,
            content={"detail": str(conflict), "kind": conflict.kind},
        )
    return JSONResponse(status_code=200, content=state)


@router.get("/ontology/evidence/{evidence_id}/view")
async def get_ontology_evidence_view(
    evidence_id: str,
    corpus: str,
    notebook_ids: str | None = None,
    snapshot_id: str | None = None,
) -> dict:
    """One citation's exact evidence: its locator, its record and what opens it.

    Read under the same scope as the evidence itself. The reply says which page
    (checked against the document's own page count), clause, table cell or
    figure the citation points at, whether the original can be opened, and how
    the browser should show it: a PDF page, an Office document's structural
    position, or a page of a locally generated PDF. A locator field the
    extraction never read is absent, never guessed.
    """
    scope = _evidence_scope(corpus, notebook_ids, snapshot_id)
    return await viewer_module.view(
        scope,
        evidence_id,
        asset_url=_evidence_url(scope, evidence_id, "asset"),
        derivative_url=_evidence_url(scope, evidence_id, "derivative"),
    )


@router.get("/ontology/evidence/{evidence_id}/derivative")
async def get_ontology_evidence_derivative(
    evidence_id: str,
    corpus: str,
    notebook_ids: str | None = None,
    snapshot_id: str | None = None,
):
    """The PDF generated locally from one evidence record's document.

    Only served when it exists beside the original in the read-only import
    root, and only while the evidence itself is readable under the scope. It is
    a local convenience for opening an Office document's pages, never evidence.
    """
    from fastapi.responses import FileResponse

    try:
        path, info = await viewer_module.derivative_for_evidence(
            _evidence_scope(corpus, notebook_ids, snapshot_id), evidence_id
        )
    except NotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    # Inline: this file is what the viewer's frame shows. An attachment
    # disposition would make the browser download it instead of opening the
    # cited page. The reader can still save it from the viewer.
    return FileResponse(
        path=path,
        filename=str(info["filename"]),
        media_type="application/pdf",
        content_disposition_type="inline",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Ontology-Evidence-Sha256": str(info["sha256"]),
        },
    )


def _evidence_url(
    scope: retrieval_module.RetrievalScope, evidence_id: str, kind: str
) -> str:
    """The API route the viewer opens one evidence file from, under its scope.

    The URL names the same corpus, notebooks and snapshot the view was read
    with, so opening the file re-applies exactly the scope the record was read
    under and cannot reach anything the record itself could not.
    """
    from urllib.parse import quote

    query = [("corpus", scope.corpus)]
    if scope.snapshot_id:
        query.append(("snapshot_id", scope.snapshot_id))
    query.append(("notebook_ids", ",".join(scope.notebook_ids)))
    return f"/api/ontology/evidence/{quote(evidence_id, safe='')}/{kind}?" + "&".join(
        f"{name}={quote(value, safe='')}" for name, value in query
    )


@router.get("/ontology/evidence/{evidence_id}/asset")
async def get_ontology_evidence_asset(
    evidence_id: str,
    corpus: str,
    notebook_ids: str | None = None,
    snapshot_id: str | None = None,
):
    """The original file one evidence record was read from, under the same scope.

    The file is served from the operator's read-only import root at the key
    the import recorded, and only while its digest still matches the one the
    evidence was staged against. An imported Source has no uploaded copy, so
    this is the exact page, clause or table the viewer opens.
    """
    from fastapi.responses import FileResponse

    try:
        path, info = await retrieval_module.asset_for_evidence(
            _evidence_scope(corpus, notebook_ids, snapshot_id), evidence_id
        )
    except OpenNotebookError:
        raise
    except Exception as error:
        logger.error(f"Ontology evidence asset {evidence_id} failed: {error}")
        raise HTTPException(
            status_code=500, detail="The original file could not be served"
        ) from error
    return FileResponse(
        path=path,
        filename=str(info["filename"]),
        media_type=str(info["media_type"]),
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Ontology-Evidence-Sha256": str(info["sha256"]),
        },
    )


def include_ontology_router(app: FastAPI) -> bool:
    """Register the ontology API only when both activation preconditions hold."""
    settings = get_ontology_settings()
    if not settings.enabled:
        return False
    if not get_secret_from_env("OPEN_NOTEBOOK_PASSWORD"):
        return False
    app.include_router(router, prefix="/api", tags=["ontology"])
    return True
