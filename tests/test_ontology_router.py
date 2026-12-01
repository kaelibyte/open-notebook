import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import PasswordAuthMiddleware
from api.routers.ontology import include_ontology_router
from open_notebook.exceptions import ConfigurationError, InvalidInputError
from open_notebook.ontology.config import reset_ontology_settings
from open_notebook.ontology.readiness import OntologyReadiness

APP_PASSWORD = "app-password-for-tests"
OPERATOR_TOKEN = "operator-token-for-tests"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch):
    for name in list(__import__("os").environ):
        if (
            name.startswith("OPEN_NOTEBOOK_ONTOLOGY_")
            or name == "OPEN_NOTEBOOK_PASSWORD"
        ):
            monkeypatch.delenv(name, raising=False)
    reset_ontology_settings()
    yield
    reset_ontology_settings()


async def _invalid_input(_request, error):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=400, content={"detail": str(error)})


def _build_app(monkeypatch: pytest.MonkeyPatch, *, enabled=True, password=APP_PASSWORD):
    if enabled:
        monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
        monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_ID", "engineer-7")
        monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN", OPERATOR_TOKEN)
    if password is not None:
        monkeypatch.setenv("OPEN_NOTEBOOK_PASSWORD", password)
    reset_ontology_settings()

    app = FastAPI()
    app.add_middleware(
        PasswordAuthMiddleware,
        excluded_paths=["/health", "/docs", "/openapi.json"],
    )
    registered = include_ontology_router(app)
    return TestClient(app), registered


def _ready(**overrides) -> OntologyReadiness:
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
    checks.update(overrides)
    return OntologyReadiness(
        enabled=True,
        import_ready=True,
        ask_ready=True,
        publication_ready=True,
        checks=checks,
    )


def test_router_is_not_registered_when_disabled(monkeypatch):
    client, registered = _build_app(monkeypatch, enabled=False)

    assert registered is False
    response = client.get(
        "/api/ontology/readiness",
        headers={"Authorization": f"Bearer {APP_PASSWORD}"},
    )
    assert response.status_code == 404


def test_router_is_not_registered_without_app_password(monkeypatch):
    client, registered = _build_app(monkeypatch, password=None)

    assert registered is False
    assert client.get("/api/ontology/readiness").status_code == 404


def test_enabled_router_requires_bearer_authentication(monkeypatch):
    client, registered = _build_app(monkeypatch)

    assert registered is True
    assert client.get("/api/ontology/readiness").status_code == 401
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/ontology/readiness" in paths


def test_readiness_response_has_no_secret_or_endpoint_values(monkeypatch):
    client, _ = _build_app(monkeypatch)
    with patch(
        "api.routers.ontology.evaluate_readiness",
        new=AsyncMock(return_value=_ready()),
    ):
        response = client.get(
            "/api/ontology/readiness",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["enabled"] is True
    assert payload["import_ready"] is True
    assert payload["publication_ready"] is True
    assert set(payload["checks"]) == {
        "app_password",
        "operator_identity",
        "operator_credential",
        "config_valid",
        "parser_selection_local",
        "parser_runtime",
        "ask_models_local",
        "ask_embedding_local",
        "verifier_configured",
        "verifier_digest",
        "verifier_preflight",
    }
    assert all(isinstance(value, bool) for value in payload["checks"].values())
    body = response.text
    assert APP_PASSWORD not in body
    assert OPERATOR_TOKEN not in body
    assert "http://" not in body


def test_import_is_503_before_operator_check_when_not_ready(monkeypatch):
    client, _ = _build_app(monkeypatch)
    not_ready = OntologyReadiness(
        enabled=True,
        import_ready=False,
        ask_ready=False,
        publication_ready=False,
        checks=_ready(parser_runtime=False).checks,
        issues=("parser_runtime",),
    )
    with patch(
        "api.routers.ontology.evaluate_readiness", new=AsyncMock(return_value=not_ready)
    ):
        response = client.post(
            "/api/ontology/imports",
            headers={
                "Authorization": f"Bearer {APP_PASSWORD}",
                "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
            },
        )

    assert response.status_code == 503
    assert "parser_runtime" in response.json()["detail"]


def test_registered_operator_credential_is_required(monkeypatch, tmp_path):
    client, _ = _build_app(monkeypatch)
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT", str(tmp_path))
    reset_ontology_settings()
    (tmp_path / "manifest.json").write_text(
        json.dumps({"corpus": "c", "items": [{"key": "a.pdf"}]})
    )
    with patch(
        "api.routers.ontology.evaluate_readiness",
        new=AsyncMock(return_value=_ready()),
    ):
        bearer_only = client.post(
            "/api/ontology/imports",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
        )
        wrong_token = client.post(
            "/api/ontology/imports",
            headers={
                "Authorization": f"Bearer {APP_PASSWORD}",
                "X-Open-Notebook-Operator-Token": "wrong-token",
            },
        )
        valid = client.post(
            "/api/ontology/imports",
            headers={
                "Authorization": f"Bearer {APP_PASSWORD}",
                "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
            },
        )

    assert bearer_only.status_code == 403
    assert wrong_token.status_code == 403
    # A valid operator reaches the body validation, not the authentication.
    assert valid.status_code == 422
    assert OPERATOR_TOKEN not in valid.text


def test_import_requires_a_manifest_key_and_a_configured_root(monkeypatch, tmp_path):
    client, _ = _build_app(monkeypatch)
    headers = {
        "Authorization": f"Bearer {APP_PASSWORD}",
        "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
    }
    # A configuration failure is a typed error: on the real app it is 422, and
    # a bare test app without the handler re-raises it here.
    with patch(
        "api.routers.ontology.evaluate_readiness",
        new=AsyncMock(return_value=_ready()),
    ):
        with pytest.raises(ConfigurationError):
            client.post(
                "/api/ontology/imports",
                headers=headers,
                json={
                    "manifest_key": "manifest.json",
                    "corpus": "c",
                    "notebook_ids": ["n"],
                },
            )

    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT", str(tmp_path))
    reset_ontology_settings()
    # A typed validation error is only answered as JSON by the app's handlers,
    # which this test app does not install.
    app = FastAPI()
    app.add_exception_handler(InvalidInputError, _invalid_input)
    app.add_middleware(
        PasswordAuthMiddleware,
        excluded_paths=["/health", "/docs", "/openapi.json"],
    )
    include_ontology_router(app)
    client = TestClient(app)
    (tmp_path / "manifest.json").write_text(
        json.dumps({"corpus": "c", "items": [{"key": "a.pdf"}]})
    )
    with patch(
        "api.routers.ontology.evaluate_readiness",
        new=AsyncMock(return_value=_ready()),
    ):
        missing = client.post(
            "/api/ontology/imports",
            headers=headers,
            json={"corpus": "c", "notebook_ids": ["notebook:1"]},
        )
        escapes = client.post(
            "/api/ontology/imports",
            headers=headers,
            json={
                "manifest_key": "../manifest.json",
                "corpus": "c",
                "notebook_ids": ["notebook:1"],
            },
        )
        injected_operator = client.post(
            "/api/ontology/imports",
            headers=headers,
            json={
                "manifest_key": "manifest.json",
                "corpus": "c",
                "notebook_ids": ["notebook:1"],
                "operator_id": "someone-else",
            },
        )
        injected_root = client.post(
            "/api/ontology/imports",
            headers=headers,
            json={
                "manifest_key": "manifest.json",
                "corpus": "c",
                "notebook_ids": ["notebook:1"],
                "root": "/",
            },
        )
    for response in (missing, escapes, injected_operator, injected_root):
        assert response.status_code == 400, response.text
    assert "operator_id" in injected_operator.text
    assert "root" in injected_root.text


def test_an_unknown_import_job_is_404(monkeypatch):
    client, _ = _build_app(monkeypatch)
    with patch(
        "api.routers.ontology.importer.get_job", new=AsyncMock(return_value=None)
    ):
        response = client.get(
            "/api/ontology/imports/unknown",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
        )
    assert response.status_code == 404


def test_an_import_job_is_readable_after_it_runs(monkeypatch):
    client, _ = _build_app(monkeypatch)
    job = {
        "job_id": "abc",
        "status": "succeeded",
        "dry_run": False,
        "corpus": "ontology_corpus:c",
        "command_id": None,
        "document_count": 2,
        "reference_count": 5,
        "report": {"counts": {"created": 2}},
    }
    with patch(
        "api.routers.ontology.importer.get_job", new=AsyncMock(return_value=job)
    ):
        response = client.get(
            "/api/ontology/imports/abc",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
        )
    assert response.status_code == 200
    assert response.json()["document_count"] == 2
    assert response.json()["reference_count"] == 5


def test_operator_endpoint_returns_configured_identity_and_safe_pin(monkeypatch):
    client, _ = _build_app(monkeypatch)

    class Status:
        version = "2.1.0"
        sha256 = "a" * 64
        preflight_ok = True

    with patch(
        "open_notebook.ontology.verifier.get_verifier_status", return_value=Status()
    ):
        response = client.get(
            "/api/ontology/operator",
            headers={
                "Authorization": f"Bearer {APP_PASSWORD}",
                "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "operator_id": "engineer-7",
        "verifier": {
            "version": "2.1.0",
            "sha256": "a" * 64,
            "preflight_ok": True,
        },
    }
    assert OPERATOR_TOKEN not in response.text


def test_review_and_publish_use_publication_gate(monkeypatch):
    client, _ = _build_app(monkeypatch)
    no_verifier = OntologyReadiness(
        enabled=True,
        import_ready=True,
        ask_ready=True,
        publication_ready=False,
        checks=_ready(verifier_digest=False).checks,
        issues=("verifier_digest",),
    )
    with patch(
        "api.routers.ontology.evaluate_readiness",
        new=AsyncMock(return_value=no_verifier),
    ):
        review = client.post(
            "/api/ontology/reviews",
            headers={
                "Authorization": f"Bearer {APP_PASSWORD}",
                "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
            },
        )
        publish = client.post(
            "/api/ontology/snapshots/snapshot%3A1/publish",
            headers={
                "Authorization": f"Bearer {APP_PASSWORD}",
                "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
            },
        )

    assert review.status_code == 503
    assert publish.status_code == 503
    assert "verifier_digest" in review.json()["detail"]
