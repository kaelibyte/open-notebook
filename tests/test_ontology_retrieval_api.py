"""Ontology retrieval on the Search and Ask routes (issue #23).

These tests exercise the API surface without a database: what the routes do
before any model runs (refuse a missing corpus, an empty notebook scope, a
disabled deployment, a model the policy does not allow), that the graph they
run is the ontology graph, and that both Ask routes report the same evidence
report. Retrieval itself is covered against a real SurrealDB in
``tests/ontology/test_ontology_retrieval.py``.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from open_notebook.exceptions import ConfigurationError, InvalidInputError


@pytest.fixture
def client():
    from api.main import app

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
    # The project's test conftest clears the password to disable auth; the
    # ontology gate still requires one to be configured.
    monkeypatch.setenv("OPEN_NOTEBOOK_PASSWORD", "app-password-for-tests")
    reset_ontology_settings()
    yield "ontology_corpus:tests"
    monkeypatch.delenv("OPEN_NOTEBOOK_PASSWORD", raising=False)
    reset_ontology_settings()


def _model(model_id: str, model_type: str = "language"):
    model = AsyncMock()
    model.id = model_id
    model.type = model_type
    model.name = model_id
    model.provider = "ollama"
    return model


def _ask_body(**extra):
    body = {
        "question": "Which requirement governs the hose?",
        "strategy_model": "model:strategy",
        "answer_model": "model:answer",
        "final_answer_model": "model:final",
        "notebook_ids": ["notebook:one"],
        "retrieval_mode": "ontology",
        "corpus_id": "ontology_corpus:tests",
    }
    body.update(extra)
    return body


def _report() -> dict:
    return {
        "evidence_ids": ["ontology_evidence:aaa"],
        "evidence": [{"evidence_id": "ontology_evidence:aaa"}],
        "rejected_citations": [],
        "snapshot_id": "ontology_snapshot:published",
        "snapshot_key": "ontology_snapshot:published",
        "corpus": "ontology_corpus:tests",
        "scope": {"notebooks": ["notebook:one"], "binding_generation": 3},
        "applicability": [],
        "query_condition": {"editions": [], "clauses": []},
        "target": None,
        "diagnostics": {"counts": {}, "warnings": []},
    }


def _graph(*chunks):
    async def astream(input, config, stream_mode):  # noqa: A002 - LangGraph's
        for chunk in chunks:
            yield chunk

    return astream


def test_ontology_retrieval_requires_the_app_password(client, monkeypatch):
    from open_notebook.ontology.config import reset_ontology_settings

    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    reset_ontology_settings()
    # The flag alone is not the gate: without an app password the ontology
    # router is absent, and retrieval must be refused too.
    with patch("api.routers.search.retrieve_evidence") as retrieve:
        response = client.post(
            "/api/search",
            json={
                "query": "clause 4.2",
                "retrieval_mode": "ontology",
                "corpus_id": "ontology_corpus:tests",
                "notebook_ids": ["notebook:one"],
            },
        )
        asked = client.post(
            "/api/search/ask/simple", json=_ask_body(notebook_ids=["notebook:one"])
        )
    assert response.status_code == 400
    assert "not enabled" in response.json()["detail"]
    assert asked.status_code == 400
    retrieve.assert_not_called()


def test_search_ontology_requires_the_feature(client, monkeypatch):
    body = {
        "query": "clause 4.2",
        "retrieval_mode": "ontology",
        "corpus_id": "ontology_corpus:tests",
        "notebook_ids": ["notebook:one"],
    }
    response = client.post("/api/search", json=body)
    assert response.status_code == 400
    assert "not enabled" in response.json()["detail"]


def test_search_ontology_requires_a_corpus(client, enabled):
    with patch(
        "open_notebook.ontology.readiness.evaluate_readiness",
        new=AsyncMock(
            return_value=MagicMock(ask_ready=True, ask_issues=(), checks={}, issues=())
        ),
    ):
        response = client.post(
            "/api/search",
            json={
                "query": "clause 4.2",
                "retrieval_mode": "ontology",
                "notebook_ids": ["notebook:one"],
            },
        )
    assert response.status_code == 400
    assert "corpus" in response.json()["detail"]


def _registry_with_evidence():
    from open_notebook.ontology.retrieval import (
        EvidenceRegistry,
        EvidenceRow,
        RetrievalScope,
    )

    registry = EvidenceRegistry(
        scope=RetrievalScope(
            corpus="ontology_corpus:tests",
            notebook_ids=["notebook:one"],
            terms=("clause 4.2",),
        ),
        corpus_id="ontology_corpus:tests",
        snapshot_id="ontology_snapshot:published",
        snapshot_key="ontology_snapshot:published",
        notebook_ids=("notebook:one",),
        binding_generation=2,
    )
    registry.returned(
        [
            EvidenceRow(
                evidence_id="ontology_evidence:aaa",
                corpus="ontology_corpus:tests",
                revision="ontology_assertion_revision:aaa",
                assertion="ontology_assertion:aaa",
                statement="The hose shall resist 120 °C.",
                source="source:one",
                asset="ontology_source_asset:one",
                binding_sha256="a" * 64,
                edition="ISO 1402:2019",
                page=1,
                printed_label=None,
                clause="4.2.1.1",
                table=None,
                row=None,
                row_label=None,
                column=None,
                figure=None,
                bbox=None,
                tier="exact_clause",
                score=1.0,
            )
        ]
    )
    return registry


def test_search_ontology_returns_the_evidence_registry(client, enabled):
    registry = _registry_with_evidence()
    with patch(
        "api.routers.search.retrieve_evidence", new=AsyncMock(return_value=registry)
    ):
        response = client.post(
            "/api/search",
            json={
                "query": "clause 4.2",
                "retrieval_mode": "ontology",
                "corpus_id": enabled,
                "notebook_ids": ["notebook:one"],
            },
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["search_type"] == "ontology"
    # The results are the structured evidence records, not bare ID strings.
    assert payload["total_count"] == 1
    assert [row["evidence_id"] for row in payload["results"]] == [
        "ontology_evidence:aaa"
    ]
    assert payload["results"][0]["clause"] == "4.2.1.1"
    assert payload["ontology"]["evidence_ids"] == ["ontology_evidence:aaa"]
    assert payload["ontology"]["snapshot_key"] == "ontology_snapshot:published"


def test_ontology_ask_never_widens_an_empty_scope(client, enabled):
    with patch(
        "api.routers.search.resolve_notebook_scope",
        new=AsyncMock(return_value=["notebook:everything"]),
    ) as resolve:
        response = client.post(
            "/api/search/ask/simple", json=_ask_body(notebook_ids=[])
        )
    assert response.status_code == 400
    assert "notebooks" in response.json()["detail"]
    resolve.assert_not_called()


def test_ontology_ask_rejects_a_model_the_policy_does_not_allow(client, enabled):
    models = [_model("model:strategy"), _model("model:answer"), _model("model:final")]
    with (
        patch("api.routers.search.Model.get", new=AsyncMock(side_effect=models)),
        patch(
            "api.routers.search.guard_ask_models",
            new=AsyncMock(side_effect=ConfigurationError("endpoint is not approved")),
        ),
        patch("api.routers.search.ontology_graph") as graph,
    ):
        response = client.post("/api/search/ask/simple", json=_ask_body(enabled=True))
    assert response.status_code == 422
    graph.assert_not_called()


@pytest.mark.asyncio
async def test_both_ask_routes_return_the_verified_prose(client, enabled):
    models = [
        _model("model:strategy"),
        _model("model:answer"),
        _model("model:final"),
        _model("model:strategy"),
        _model("model:answer"),
        _model("model:final"),
    ]
    unverified = "Resists 120 °C [evidence:ontology_evidence:ffff]."
    verified = "Resists 120 °C."
    chunks = [
        {"write_ontology_answer": {"final_answer": unverified}},
        {
            "verify": {
                "final_answer": verified,
                "ontology_evidence": {**_report(), "rejected_citations": ["ffff"]},
            }
        },
    ]
    with (
        patch("api.routers.search.Model.get", new=AsyncMock(side_effect=models)),
        patch("api.routers.search.guard_ask_models", new=AsyncMock(return_value=None)),
        patch(
            "api.routers.search.ontology_graph",
            return_value=MagicMock(astream=_graph(*chunks)),
        ),
        patch(
            "open_notebook.graphs.ask_ontology.evaluate_ask_models",
            new=AsyncMock(return_value=MagicMock(missing=("embedding",), usable=())),
        ),
    ):
        simple = client.post("/api/search/ask/simple", json=_ask_body())
        stream = client.post("/api/search/ask", json=_ask_body())

    # A rejected citation never reaches the client, by either route.
    assert simple.status_code == 200, simple.text
    assert simple.json()["answer"] == verified
    events = [
        json.loads(line[len("data: ") :])
        for line in stream.text.splitlines()
        if line.startswith("data: ")
    ]
    assert [event["type"] for event in events] == ["final_answer", "complete"]
    assert events[0]["content"] == verified
    assert events[-1]["final_answer"] == verified
    # The rejected key is reported as rejected, never as the answer.
    assert events[-1]["evidence"]["rejected_citations"] == ["ffff"]


@pytest.mark.asyncio
async def test_both_ask_routes_report_the_same_evidence(client, enabled):
    models = [
        _model("model:strategy"),
        _model("model:answer"),
        _model("model:final"),
        _model("model:strategy"),
        _model("model:answer"),
        _model("model:final"),
    ]
    chunks = [
        {"retrieve": {"answers": ["partial"]}},
        {"write_ontology_answer": {"final_answer": "The hose resists 120 °C."}},
        {
            "verify": {
                "final_answer": "The hose resists 120 °C.",
                "ontology_evidence": _report(),
            }
        },
    ]
    with (
        patch("api.routers.search.Model.get", new=AsyncMock(side_effect=models)),
        patch("api.routers.search.guard_ask_models", new=AsyncMock(return_value=None)),
        # No embedding model is configured: ontology Ask must not need one.
        patch(
            "api.routers.search.model_manager.get_embedding_model",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "api.routers.search.ontology_graph",
            return_value=MagicMock(astream=_graph(*chunks)),
        ),
        patch(
            "open_notebook.graphs.ask_ontology.evaluate_ask_models",
            new=AsyncMock(
                return_value=MagicMock(
                    missing=("embedding",),
                    usable=("strategy", "answer", "final_answer"),
                )
            ),
        ),
    ):
        simple = client.post("/api/search/ask/simple", json=_ask_body())
        stream = client.post("/api/search/ask", json=_ask_body())

    assert simple.status_code == 200, simple.text
    assert simple.json()["answer"] == "The hose resists 120 °C."
    assert simple.json()["ontology"]["evidence_ids"] == ["ontology_evidence:aaa"]
    assert simple.json()["ontology"]["snapshot_key"] == "ontology_snapshot:published"

    assert stream.status_code == 200, stream.text
    events = [
        json.loads(line[len("data: ") :])
        for line in stream.text.splitlines()
        if line.startswith("data: ")
    ]
    # The events this route always sent: the partial answers, the final
    # answer, and the completion carrying the evidence report.
    assert [event["type"] for event in events] == ["final_answer", "complete"]
    complete = events[-1]
    assert complete["final_answer"] == simple.json()["answer"]
    assert complete["evidence"] == simple.json()["ontology"]


def test_raw_ask_graph_is_untouched_by_ontology_mode(client):
    from open_notebook.graphs.ask import graph, ontology_graph

    assert graph is not ontology_graph()
    assert ontology_graph() is ontology_graph()


def test_an_ontology_ask_without_a_corpus_is_refused(client, enabled):
    with patch("api.routers.search.Model.get") as model:
        response = client.post("/api/search/ask/simple", json=_ask_body(corpus_id=None))
    assert response.status_code == 400
    assert "corpus" in response.json()["detail"]
    model.assert_not_called()


def test_the_evidence_routes_require_the_scope(client):
    response = client.get("/api/ontology/evidence/ontology_evidence:abc")
    assert response.status_code in (401, 404)
    with patch(
        "api.routers.ontology.retrieval_module.resolve_evidence",
        new=AsyncMock(side_effect=InvalidInputError("notebook_ids must not be empty")),
    ):
        response = client.get(
            "/api/ontology/evidence/ontology_evidence:abc", params={"corpus": "c"}
        )
    # The route only exists while ontology mode is enabled; either it is
    # absent or it reports the scope error, never an unscoped read.
    assert response.status_code in (404, 400)


# --------------------------------------------------------------------------
# Round-3 review findings, each as a regression test


@pytest.mark.asyncio
async def test_ontology_ask_without_vectors_needs_no_embedding_model(enabled):
    from open_notebook.ai.models import DefaultModels

    received: list[bool] = []

    async def guard(strategy, answer, final, settings=None, *, require_embedding=True):
        received.append(require_embedding)
        if require_embedding:
            raise ConfigurationError("Ask requires a default embedding model")

    defaults = SimpleNamespace(default_embedding_model=None)

    async def get_model(model_id):
        return _model(model_id)

    with (
        patch.object(
            DefaultModels, "get_instance", new=AsyncMock(return_value=defaults)
        ),
        patch("api.routers.search.Model.get", new=get_model),
        patch("api.routers.search.guard_ask_models", new=guard),
        patch("api.routers.search.prepare", new=AsyncMock(return_value=None)),
    ):
        # A keyword-and-graph ontology Ask does not need an embedding model.
        await _prepare_ask_for_test(_ask_body())
        # One that selects vector discovery does.
        with pytest.raises(ConfigurationError, match="embedding"):
            await _prepare_ask_for_test(_ask_body(vector=True))
    assert received == [False, True]


async def _prepare_ask_for_test(body: dict):
    from api.models import AskRequest
    from api.routers.search import _prepare_ask

    return await _prepare_ask(AskRequest(**body))
