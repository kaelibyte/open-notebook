from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException

from open_notebook.ontology.auth import OperatorIdentity, require_operator
from open_notebook.ontology.config import get_ontology_settings
from open_notebook.ontology.readiness import evaluate_readiness
from open_notebook.utils.encryption import get_secret_from_env

router = APIRouter()

OperatorDep = Annotated[OperatorIdentity, Depends(require_operator)]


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


@router.post("/ontology/imports", status_code=501)
async def create_ontology_import(_ready: ImportReadyDep, identity: OperatorDep) -> dict:
    # The authenticated operator is resolved here so #19 cannot accept a
    # client-supplied actor or bypass the boundary when it fills in the body.
    return {
        "operator_id": identity.id,
        "detail": "Ontology import is not implemented until step 3 (#19)",
    }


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


def include_ontology_router(app: FastAPI) -> bool:
    """Register the ontology API only when both activation preconditions hold."""
    settings = get_ontology_settings()
    if not settings.enabled:
        return False
    if not get_secret_from_env("OPEN_NOTEBOOK_PASSWORD"):
        return False
    app.include_router(router, prefix="/api", tags=["ontology"])
    return True
