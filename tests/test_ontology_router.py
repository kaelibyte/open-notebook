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
            json={"snapshot_id": "snapshot:1", "notebook_ids": ["notebook:1"]},
        )
        publish = client.post(
            "/api/ontology/snapshots/snapshot%3A1/publish",
            headers={
                "Authorization": f"Bearer {APP_PASSWORD}",
                "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
            },
            json={"notebook_ids": ["notebook:1"], "expected_version": 0},
        )

    assert review.status_code == 503
    assert publish.status_code == 503
    assert "verifier_digest" in review.json()["detail"]


def test_review_records_the_configured_operator_and_rejects_an_injected_one(
    monkeypatch,
):
    client, _ = _build_app(monkeypatch)
    headers = {
        "Authorization": f"Bearer {APP_PASSWORD}",
        "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
    }
    recorded: dict = {}

    async def fake_review(**kwargs):
        recorded.update(kwargs)
        return {"snapshot": {"snapshot_id": kwargs["snapshot_id"]}}

    with (
        patch(
            "api.routers.ontology.evaluate_readiness",
            new=AsyncMock(return_value=_ready()),
        ),
        patch("api.routers.ontology.review_module.create_review", new=fake_review),
    ):
        injected = client.post(
            "/api/ontology/reviews",
            headers=headers,
            json={
                "snapshot_id": "ontology_snapshot:1",
                "notebook_ids": ["notebook:1"],
                "actor": "someone-else",
            },
        )
        accepted = client.post(
            "/api/ontology/reviews",
            headers=headers,
            json={
                "snapshot_id": "ontology_snapshot:1",
                "notebook_ids": ["notebook:1"],
                "rationale": "reviewed",
                "evidence": [{"record": "ontology_evidence:1"}],
            },
        )

    assert injected.status_code == 400
    assert "actor" in injected.json()["detail"]
    assert accepted.status_code == 201
    # The actor is the configured operator, never the request body.
    assert recorded["actor"] == "engineer-7"
    assert recorded["decision"] == "approve"
    assert OPERATOR_TOKEN not in accepted.text


def test_a_deviation_decision_needs_supporting_evidence(monkeypatch):
    client, _ = _build_app(monkeypatch)
    headers = {
        "Authorization": f"Bearer {APP_PASSWORD}",
        "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
    }
    with (
        patch(
            "api.routers.ontology.evaluate_readiness",
            new=AsyncMock(return_value=_ready()),
        ),
        patch(
            "api.routers.ontology.review_module.create_review",
            new=AsyncMock(return_value={}),
        ),
    ):
        unsupported = client.post(
            "/api/ontology/reviews",
            headers=headers,
            json={
                "snapshot_id": "ontology_snapshot:1",
                "notebook_ids": ["notebook:1"],
                "requires_supporting_evidence": True,
                "evidence": [{"note": "we decided so"}],
            },
        )

    assert unsupported.status_code == 400
    assert "supporting evidence" in unsupported.json()["detail"]


def test_publish_passes_the_compare_and_set_inputs(monkeypatch):
    client, _ = _build_app(monkeypatch)
    recorded: dict = {}

    async def fake_publish(**kwargs):
        recorded.update(kwargs)
        return {"publication": {"outcome": "published"}}

    with (
        patch(
            "api.routers.ontology.evaluate_readiness",
            new=AsyncMock(return_value=_ready()),
        ),
        patch("api.routers.ontology.review_module.publish_snapshot", new=fake_publish),
    ):
        response = client.post(
            "/api/ontology/snapshots/ontology_snapshot%3A1/publish",
            headers={
                "Authorization": f"Bearer {APP_PASSWORD}",
                "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
            },
            json={
                "notebook_ids": ["notebook:1"],
                "expected_version": 2,
                "expected_binding_generation": 5,
                "expected_previous_snapshot": "ontology_snapshot:0",
                "acknowledgement": {"reported": True, "loss": True},
            },
        )

    assert response.status_code == 201
    assert recorded["actor"] == "engineer-7"
    assert recorded["expected_version"] == 2
    assert recorded["expected_binding_generation"] == 5
    assert recorded["expected_previous_snapshot"] == "ontology_snapshot:0"


def test_a_refused_review_is_a_conflict_with_its_problems(monkeypatch):
    client, _ = _build_app(monkeypatch)
    headers = {
        "Authorization": f"Bearer {APP_PASSWORD}",
        "X-Open-Notebook-Operator-Token": OPERATOR_TOKEN,
    }

    async def refused(**_kwargs):
        from open_notebook.ontology.review import PublishRejected

        raise PublishRejected(
            "the snapshot cannot be approved", problems=["shacl_not_conformant"]
        )

    with (
        patch(
            "api.routers.ontology.evaluate_readiness",
            new=AsyncMock(return_value=_ready()),
        ),
        patch("api.routers.ontology.review_module.create_review", new=refused),
    ):
        response = client.post(
            "/api/ontology/reviews",
            headers=headers,
            json={"snapshot_id": "ontology_snapshot:1", "notebook_ids": ["notebook:1"]},
        )

    assert response.status_code == 409
    assert response.json()["problems"] == ["shacl_not_conformant"]


def test_gap_and_review_queues_page_under_an_explicit_scope(monkeypatch):
    client, _ = _build_app(monkeypatch)
    headers = {"Authorization": f"Bearer {APP_PASSWORD}"}
    page = {
        "corpus_id": "ontology_corpus:c",
        "limit": 2,
        "offset": 4,
        "total": 9,
        "has_more": True,
        "next_offset": 6,
        "gaps": [],
    }
    with patch(
        "api.routers.ontology.review_module.list_gaps",
        new=AsyncMock(return_value=page),
    ) as gaps:
        response = client.get(
            "/api/ontology/gaps",
            headers=headers,
            params={
                "corpus": "ontology_corpus:c",
                "notebook_ids": "notebook:a,notebook:b",
                "status": "open",
                "limit": 2,
                "offset": 4,
            },
        )
    assert response.status_code == 200
    assert response.json()["next_offset"] == 6
    call = gaps.await_args
    assert call is not None
    assert call.kwargs["status"] == "open"
    assert call.args[1] == ["notebook:a", "notebook:b"]

    # A queue needs an explicit notebook scope; without one FastAPI rejects the
    # request before the handler runs.
    missing_scope = client.get(
        "/api/ontology/gaps", headers=headers, params={"corpus": "ontology_corpus:c"}
    )
    assert missing_scope.status_code == 422


APPLICABILITY_BODY = {
    "corpus": "ontology_corpus:1",
    "notebook_ids": ["notebook:1"],
    "snapshot_id": "ontology_snapshot:7",
    "profile": {
        "drawing": "D-4711",
        "revision": "C",
        "application": {
            "material": "EPDM",
            "pressure": "2 bar",
            "temperature": "120 °C",
            "nominal_size": "16 mm",
        },
        "editions": ["ISO 1402:2019"],
    },
    "session": {"reviewed_by": "engineer-7", "note": "coolant hose"},
    "compare": [["ontology_assertion:1", "ontology_assertion:2"]],
}


def test_applicability_evaluates_the_stated_profile_and_records_it(monkeypatch):
    client, _ = _build_app(monkeypatch)
    recorded: dict = {}

    async def fake_evaluate(**kwargs):
        recorded.update(kwargs)
        return {"matrix_id": "ontology_matrix:1", "matrix": {}}

    with patch(
        "api.routers.ontology.matrix_module.evaluate_and_record",
        new=fake_evaluate,
    ):
        response = client.post(
            "/api/ontology/applicability",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
            json=APPLICABILITY_BODY,
        )

    assert response.status_code == 200, response.text
    assert recorded["corpus_id"] == "ontology_corpus:1"
    assert recorded["notebook_ids"] == ["notebook:1"]
    assert recorded["snapshot_id"] == "ontology_snapshot:7"
    assert recorded["profile"].drawing == "D-4711"
    assert recorded["profile"].requested_editions == ("ISO 1402:2019",)
    assert recorded["session"] == {"reviewed_by": "engineer-7", "note": "coolant hose"}
    assert recorded["compare"] == [["ontology_assertion:1", "ontology_assertion:2"]]
    assert recorded["vocabulary"] is None


def test_applicability_rejects_a_scope_that_names_no_notebook(monkeypatch):
    client, _ = _build_app(monkeypatch)

    with patch(
        "api.routers.ontology.matrix_module.evaluate_and_record",
        new=AsyncMock(),
    ) as evaluate:
        response = client.post(
            "/api/ontology/applicability",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
            json={**APPLICABILITY_BODY, "notebook_ids": []},
        )

    assert response.status_code == 400
    evaluate.assert_not_awaited()


def test_applicability_raises_the_typed_error_for_a_malformed_profile(monkeypatch):
    # The router does not convert the domain error: the app's registered
    # InvalidInputError handler answers it, and this bare app has none.
    client, _ = _build_app(monkeypatch)

    with pytest.raises(InvalidInputError):
        client.post(
            "/api/ontology/applicability",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
            json={
                **APPLICABILITY_BODY,
                "profile": {"application": {"material": "EPDM"}},
            },
        )


def test_applicability_rejects_a_comparison_that_names_one_record(monkeypatch):
    client, _ = _build_app(monkeypatch)

    response = client.post(
        "/api/ontology/applicability",
        headers={"Authorization": f"Bearer {APP_PASSWORD}"},
        json={**APPLICABILITY_BODY, "compare": [["ontology_assertion:1"]]},
    )

    assert response.status_code == 400


def test_a_recorded_matrix_is_served_under_its_scope(monkeypatch):
    client, _ = _build_app(monkeypatch)
    recorded: dict = {}

    async def fake_get(corpus, notebooks, matrix_id):
        recorded.update(corpus=corpus, notebooks=notebooks, matrix_id=matrix_id)
        return {"matrix_id": matrix_id, "rows": []}

    with patch(
        "api.routers.ontology.matrix_module.get_matrix",
        new=fake_get,
    ):
        response = client.get(
            "/api/ontology/applicability/ontology_matrix%3A1"
            "?corpus=ontology_corpus:1&notebook_ids=notebook:1",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
        )

    assert response.status_code == 200
    assert recorded == {
        "corpus": "ontology_corpus:1",
        "notebooks": ["notebook:1"],
        "matrix_id": "ontology_matrix:1",
    }


def test_the_matrix_listing_names_its_corpus_and_scope(monkeypatch):
    client, _ = _build_app(monkeypatch)
    recorded: dict = {}

    async def fake_list(corpus, notebooks, **kwargs):
        recorded.update(corpus=corpus, notebooks=notebooks, **kwargs)
        return {"matrices": []}

    with patch(
        "api.routers.ontology.matrix_module.list_matrices",
        new=fake_list,
    ):
        response = client.get(
            "/api/ontology/applicability?corpus=ontology_corpus:1&notebook_ids=notebook:1&limit=5",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
        )

    assert response.status_code == 200
    assert recorded == {
        "corpus": "ontology_corpus:1",
        "notebooks": ["notebook:1"],
        "snapshot_id": None,
        "limit": 5,
    }


def test_corpora_are_listed_for_a_picker(monkeypatch):
    client, _ = _build_app(monkeypatch)
    corpora = {
        "corpora": [
            {
                "corpus_id": "ontology_corpus:coolant-hose",
                "label": "Coolant hose",
                "status": "active",
                "baseline_kind": "derived",
            },
            {
                "corpus_id": "ontology_corpus:unlabelled",
                "label": None,
                "status": "active",
                "baseline_kind": "explicit_empty",
            },
        ],
        "total": 2,
        "has_more": False,
        "next_offset": None,
    }
    with patch(
        "api.routers.ontology.repository_module.list_corpora",
        new=AsyncMock(return_value=corpora),
    ):
        response = client.get(
            "/api/ontology/corpora",
            headers={"Authorization": f"Bearer {APP_PASSWORD}"},
        )

    assert response.status_code == 200
    assert response.json() == corpora
