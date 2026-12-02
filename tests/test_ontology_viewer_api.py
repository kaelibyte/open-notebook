"""The evidence view and review preflight routes (issue #24).

These tests exercise the API surface without a database. The preflight is a
read-only question about a snapshot's review version, so its two answers — a
state the queue may act on and a ``409`` stale review it must reload — are
what is asserted here. The evidence view route builds the asset and derivative
URLs the browser opens, and re-applies the caller's scope through
:func:`retrieval.resolve_evidence`, which the real-SurrealDB suite covers.

The routes are registered only when ontology mode is on and an app password is
set, the same gate every ontology route has (#17), so the enabled fixture is
what makes them reachable at all.
"""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import PasswordAuthMiddleware
from api.routers.ontology import include_ontology_router
from open_notebook.ontology import repository as repository_module
from open_notebook.ontology.readiness import OntologyReadiness

SNAPSHOT = "ontology_snapshot:staged-1"
NOTEBOOKS = ["notebook:a"]


@pytest.fixture
def client():
    """The ontology router on a fresh app, registered by its own gate.

    The tests that need the routes absent register with the feature off and
    the ones that need them register with it on, so registration is exercised
    as it is in production rather than assumed.
    """
    app = FastAPI()
    app.add_middleware(
        PasswordAuthMiddleware,
        excluded_paths=["/health", "/docs", "/openapi.json"],
    )
    include_ontology_router(app)
    return TestClient(app)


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


@pytest.fixture
def enabled(monkeypatch):
    from open_notebook.ontology.config import reset_ontology_settings

    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    monkeypatch.setenv("OPEN_NOTEBOOK_PASSWORD", "app-password-for-tests")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_ID", "engineer-7")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN", "operator-token")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION", "2.1.0")
    reset_ontology_settings()
    app = FastAPI()
    app.add_middleware(
        PasswordAuthMiddleware,
        excluded_paths=["/health", "/docs", "/openapi.json"],
    )
    include_ontology_router(app)
    # The publication-ready gate is a deployment property, checked by its own
    # tests; here it is satisfied so the route's own behaviour is what runs.
    with patch(
        "api.routers.ontology.evaluate_readiness",
        new=AsyncMock(return_value=_ready()),
    ):
        yield TestClient(app)
    monkeypatch.delenv("OPEN_NOTEBOOK_PASSWORD", raising=False)
    reset_ontology_settings()


def _headers() -> dict[str, str]:
    return {
        "Authorization": "Bearer app-password-for-tests",
        "X-Open-Notebook-Operator-Token": "operator-token",
    }


def _ready() -> OntologyReadiness:
    checks = {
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
    }
    return OntologyReadiness(
        enabled=True,
        import_ready=True,
        ask_ready=True,
        publication_ready=True,
        checks=checks,
    )


def _state(version: int = 3) -> dict:
    return {
        "snapshot_id": SNAPSHOT,
        "corpus_id": "ontology_corpus:c",
        "status": "staged",
        "review_state": "pending",
        "review_version": version,
        "current_review_id": None,
        "published_review_id": None,
        "export_digests": {},
        "staged_item_count": 12,
        "published_at": None,
    }


def test_the_routes_are_absent_when_the_feature_is_off(client):
    response = client.post(
        "/api/ontology/reviews/preflight",
        json={"snapshot_id": SNAPSHOT, "notebook_ids": NOTEBOOKS},
    )

    assert response.status_code == 404


def test_evidence_view_route_is_absent_when_the_feature_is_off(client):
    response = client.get(
        "/api/ontology/evidence/ontology_evidence:abc/view?corpus=c&notebook_ids=n"
    )

    assert response.status_code == 404


def test_a_preflight_names_the_current_version(enabled):
    client = enabled
    with patch(
        "open_notebook.ontology.review.review_preflight",
        new=AsyncMock(
            return_value={
                **_state(),
                "expected_review_version": 3,
                "can_review": True,
                "gates": [],
            }
        ),
    ):
        response = client.post(
            "/api/ontology/reviews/preflight",
            json={"snapshot_id": SNAPSHOT, "notebook_ids": NOTEBOOKS},
            headers=_headers(),
        )

    assert response.status_code == 200
    assert response.json()["expected_review_version"] == 3


def test_a_moved_review_version_is_a_409_stale_review(enabled):
    client = enabled
    conflict = repository_module.PublishConflict(
        "the snapshot is at review version 4 while this review read version 3",
        kind="review_stale",
        snapshot_id=SNAPSHOT,
    )
    with patch(
        "open_notebook.ontology.review.review_preflight",
        new=AsyncMock(side_effect=conflict),
    ):
        response = client.post(
            "/api/ontology/reviews/preflight",
            json={
                "snapshot_id": SNAPSHOT,
                "notebook_ids": NOTEBOOKS,
                "expected_version": 3,
            },
            headers=_headers(),
        )

    assert response.status_code == 409
    body = response.json()
    assert body["kind"] == "review_stale"
    assert "while this review read version 3" in body["detail"]


def test_a_preflight_never_accepts_a_client_supplied_operator(enabled):
    client = enabled
    with patch(
        "open_notebook.ontology.review.review_preflight",
        new=AsyncMock(
            return_value={
                **_state(),
                "expected_review_version": 3,
                "can_review": True,
                "gates": [],
            }
        ),
    ) as called:
        response = client.post(
            "/api/ontology/reviews/preflight",
            json={
                "snapshot_id": SNAPSHOT,
                "notebook_ids": NOTEBOOKS,
                "operator_id": "someone",
            },
            headers=_headers(),
        )

    assert response.status_code == 400
    called.assert_not_called()


def test_the_evidence_view_names_the_routes_the_scope_is_carried_on(enabled):
    client = enabled
    resolved = {
        "evidence_id": "ontology_evidence:abc",
        "corpus": "ontology_corpus:c",
        "snapshot_id": "ontology_snapshot:published-1",
        "snapshot_key": "ontology_snapshot:published-1",
        "citation": "[ontology_evidence:abc]",
        "statement": "Hose shall withstand 150 °C.",
        "edition": "ISO 1402:2019",
        "source_id": "source:a",
        "asset_id": "ontology_source_asset:a",
        "asset": {
            "id": "ontology_source_asset:a",
            "sha256": "f" * 64,
            "media_type": "application/pdf",
            "manifest_key": "customer/drawing.pdf",
        },
        "source": {"id": "source:a", "title": "Coolant hose drawing"},
        "locator": {"page": 7, "clause": "4.3"},
        "role": "supports",
        "live": True,
    }
    with (
        patch(
            "open_notebook.ontology.retrieval.resolve_evidence",
            new=AsyncMock(return_value=resolved),
        ),
        patch(
            "open_notebook.ontology.viewer.locate",
            new=AsyncMock(
                side_effect=lambda scope, evidence_id: __import__(
                    "open_notebook.ontology.viewer", fromlist=["Located"]
                ).Located(
                    evidence=resolved,
                    target=__import__(
                        "open_notebook.ontology.viewer", fromlist=["Target"]
                    ).target(resolved["locator"]),
                    path=None,
                    derivative=None,
                    unavailable="no import root is configured",
                    media_type="application/pdf",
                    media_name="customer/drawing.pdf",
                )
            ),
        ),
    ):
        response = client.get(
            "/api/ontology/evidence/ontology_evidence:abc/view",
            params={"corpus": "ontology_corpus:c", "notebook_ids": "notebook:a"},
            headers={"Authorization": "Bearer app-password-for-tests"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["format"] == "racn-evidence-view/1"
    assert body["target"]["kind"] == "clause"
    assert body["render"]["mode"] == "unavailable"
    # The scope the view was read under is the scope the file opens under.
    assert body["asset"]["url"] is None
