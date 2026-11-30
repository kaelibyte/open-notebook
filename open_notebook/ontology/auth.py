import secrets
from dataclasses import dataclass

from fastapi import Request

from open_notebook.ontology.config import OntologySettings, get_ontology_settings


@dataclass(frozen=True)
class OperatorIdentity:
    id: str


def authenticate_operator(settings: OntologySettings, headers) -> OperatorIdentity:
    """Authenticate an operator mutation from the server-configured credential.

    The actor is always the configured operator ID. A client-supplied ID is
    never read, so audit records cannot name an arbitrary caller.
    """
    from fastapi import HTTPException

    expected = settings.operator_token
    presented = headers.get("X-Open-Notebook-Operator-Token")
    if (
        not expected
        or not expected.strip()
        or not settings.operator_id
        or not presented
        or not secrets.compare_digest(
            presented.encode("utf-8"), expected.encode("utf-8")
        )
    ):
        raise HTTPException(
            status_code=403,
            detail="A valid ontology operator credential is required",
        )
    return OperatorIdentity(id=settings.operator_id)


def require_operator(request: Request) -> OperatorIdentity:
    identity = authenticate_operator(get_ontology_settings(), request.headers)
    request.state.operator = identity
    return identity
