"""The graph routes' API surface (issue #40).

The projection itself runs against a real snapshot in the real-database
suite; here what is asserted is the HTTP surface: the routes are registered by
the same gate every ontology route has, a typed refusal reaches its status
rather than a generic ``500``, a malformed parameter is a ``400``, and the
body each route reads is the one the client sends.
"""

from typing import cast
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import ExceptionHandler

from api.auth import PasswordAuthMiddleware
from api.main import (
    invalid_input_error_handler,
    not_found_error_handler,
    open_notebook_error_handler,
)
from api.routers.ontology import include_ontology_router
from open_notebook.exceptions import (
    InvalidInputError,
    NotFoundError,
    OpenNotebookError,
)
from open_notebook.ontology import graph as graph_module
from open_notebook.ontology.readiness import OntologyReadiness

CORPUS = "ontology_corpus:c"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    import os

    from open_notebook.ontology.config import reset_ontology_settings

    for name in list(os.environ):
        if name.startswith("OPEN_NOTEBOOK_ONTOLOGY_"):
            monkeypatch.delenv(name, raising=False)
    reset_ontology_settings()
    yield
    reset_ontology_settings()


def _app() -> FastAPI:
    """The ontology routes on an app that maps typed errors as production does.

    The status a refusal gets is the app's own handler registry's, so the
    handlers are registered here instead of being assumed.
    """
    app = FastAPI()
    app.add_middleware(
        PasswordAuthMiddleware,
        excluded_paths=["/health", "/docs", "/openapi.json"],
    )
    # The production handlers are typed for their own error, which requests
    # one error class each: Starlette's registry asks for a handler of any
    # exception, so the registration is narrowed here rather than the handler.
    app.add_exception_handler(
        NotFoundError, cast(ExceptionHandler, not_found_error_handler)
    )
    app.add_exception_handler(
        InvalidInputError, cast(ExceptionHandler, invalid_input_error_handler)
    )
    app.add_exception_handler(
        OpenNotebookError, cast(ExceptionHandler, open_notebook_error_handler)
    )
    include_ontology_router(app)
    return app


def _ready() -> OntologyReadiness:
    return OntologyReadiness(
        enabled=True,
        import_ready=True,
        ask_ready=True,
        publication_ready=True,
        checks={
            "app_password": True,
            "operator_identity": True,
            "operator_credential": True,
            "config_valid": True,
            "parser_selection_local": True,
            "parser_runtime": True,
            "ask_models_local": True,
            "ask_embedding_local": True,
            "verifier_configured": True,
            "verifier_digest": True,
            "verifier_preflight": True,
        },
    )


@pytest.fixture
def client(monkeypatch):
    from open_notebook.ontology.config import reset_ontology_settings

    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    monkeypatch.setenv("OPEN_NOTEBOOK_PASSWORD", "app-password-for-tests")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_ID", "engineer-7")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN", "operator-token")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION", "2.1.0")
    reset_ontology_settings()
    app = _app()
    with patch(
        "api.routers.ontology.evaluate_readiness", new=AsyncMock(return_value=_ready())
    ):
        yield TestClient(app)
    monkeypatch.delenv("OPEN_NOTEBOOK_PASSWORD", raising=False)
    reset_ontology_settings()


def _headers() -> dict[str, str]:
    return {
        "Authorization": "Bearer app-password-for-tests",
        "X-Open-Notebook-Operator-Token": "operator-token",
    }


def _projection(**overrides):
    document = {
        "format": graph_module.GRAPH_FORMAT,
        "corpus_id": CORPUS,
        "snapshot_id": "ontology_snapshot:s1",
        "nodes": [],
        "edges": [],
    }
    document.update(overrides)
    return document


def test_the_graph_routes_are_absent_when_the_feature_is_off():
    from open_notebook.ontology.config import reset_ontology_settings

    reset_ontology_settings()
    client = TestClient(_app())

    # No route is registered, so FastAPI's own not-found answer is what a
    # caller gets, as for every other ontology route while the flag is off.
    assert client.get("/api/ontology/graph").status_code == 404
    assert client.get("/api/ontology/graph/lineage").status_code == 404
    assert client.post("/api/ontology/graph/applicability", json={}).status_code == 404


def test_the_graph_is_read_under_the_scope_the_request_names(client):
    with patch.object(
        graph_module, "graph", new=AsyncMock(return_value=_projection())
    ) as read:
        response = client.get(
            "/api/ontology/graph",
            params={
                "corpus": CORPUS,
                "notebook_ids": "notebook:a,notebook:b",
                "snapshot_id": "ontology_snapshot:s1",
                "mode": "schema",
                "focus": "urn:racn:class:hose",
                "depth": 2,
                "limit": 50,
                "query": "hose",
            },
            headers=_headers(),
        )

    assert response.status_code == 200
    assert response.json()["format"] == graph_module.GRAPH_FORMAT
    read.assert_awaited_once_with(
        CORPUS,
        ["notebook:a", "notebook:b"],
        snapshot_id="ontology_snapshot:s1",
        mode="schema",
        focus="urn:racn:class:hose",
        depth=2,
        limit=50,
        query="hose",
    )


def test_a_typed_refusal_reaches_its_status(client):
    cases = (
        (
            InvalidInputError("none of the selected notebooks reaches a live binding"),
            400,
        ),
        (NotFoundError("ontology corpus not found"), 404),
    )
    for error, status in cases:
        with patch.object(graph_module, "graph", new=AsyncMock(side_effect=error)):
            response = client.get(
                "/api/ontology/graph",
                params={"corpus": CORPUS, "notebook_ids": "notebook:a"},
                headers=_headers(),
            )
        assert response.status_code == status, error


def test_a_request_with_no_notebook_is_refused(client):
    response = client.get(
        "/api/ontology/graph",
        params={"corpus": CORPUS},
        headers=_headers(),
    )

    assert response.status_code == 400


def test_the_applicability_overlay_reads_the_matrix_the_body_names(client):
    with patch.object(
        graph_module,
        "applicability_view",
        new=AsyncMock(return_value={"matrix_id": "m1", "rows": {}}),
    ) as read:
        response = client.post(
            "/api/ontology/graph/applicability",
            json={
                "corpus": CORPUS,
                "notebook_ids": ["notebook:a"],
                "matrix_id": "m1",
            },
            headers=_headers(),
        )

    assert response.status_code == 200
    assert response.json() == {"matrix_id": "m1", "rows": {}}
    read.assert_awaited_once_with(CORPUS, ["notebook:a"], "m1")


def test_the_applicability_overlay_needs_a_matrix(client):
    response = client.post(
        "/api/ontology/graph/applicability",
        json={"corpus": CORPUS, "notebook_ids": ["notebook:a"]},
        headers=_headers(),
    )

    assert response.status_code == 400


def test_the_lineage_is_read_under_the_scope_the_request_names(client):
    with patch.object(
        graph_module,
        "lineage",
        new=AsyncMock(return_value={"chain": [], "diffs": []}),
    ) as read:
        response = client.get(
            "/api/ontology/graph/lineage",
            params={"corpus": CORPUS, "notebook_ids": "notebook:a"},
            headers=_headers(),
        )

    assert response.status_code == 200
    read.assert_awaited_once_with(CORPUS, ["notebook:a"], None)
