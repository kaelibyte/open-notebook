from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from open_notebook.exceptions import ConfigurationError


@pytest.fixture
def client():
    from api.main import app

    return TestClient(app)


def _model(model_id: str, model_type: str = "language"):
    model = AsyncMock()
    model.id = model_id
    model.type = model_type
    model.name = model_id
    model.provider = "ollama"
    return model


def _ask_body():
    return {
        "question": "Which requirement governs this hose?",
        "strategy_model": "model:strategy",
        "answer_model": "model:answer",
        "final_answer_model": "model:final",
    }


@pytest.mark.asyncio
async def test_hosted_ask_model_is_rejected_before_graph(client):
    models = [_model("model:strategy"), _model("model:answer"), _model("model:final")]
    stream = AsyncMock()
    with (
        patch(
            "api.routers.search.resolve_notebook_scope",
            new=AsyncMock(return_value=[]),
        ),
        patch("api.routers.search.Model.get", new=AsyncMock(side_effect=models)),
        patch(
            "api.routers.search.guard_ask_models",
            new=AsyncMock(
                side_effect=ConfigurationError(
                    "Ontology mode allows only approved local model endpoints"
                )
            ),
        ),
        patch("api.routers.search.ask_graph.astream", new=stream),
        patch(
            "api.routers.search.stream_ask_response",
            side_effect=AssertionError("streaming must not start"),
        ),
    ):
        response = client.post("/api/search/ask", json=_ask_body())

    assert response.status_code == 422
    assert "approved local model endpoints" in response.json()["detail"]
    stream.assert_not_called()


@pytest.mark.asyncio
async def test_hosted_ask_is_rejected_on_simple_route_before_graph(client):
    models = [_model("model:strategy"), _model("model:answer"), _model("model:final")]
    stream = AsyncMock()
    with (
        patch(
            "api.routers.search.resolve_notebook_scope",
            new=AsyncMock(return_value=[]),
        ),
        patch("api.routers.search.Model.get", new=AsyncMock(side_effect=models)),
        patch(
            "api.routers.search.guard_ask_models",
            new=AsyncMock(side_effect=ConfigurationError("hosted embedding rejected")),
        ),
        patch("api.routers.search.ask_graph.astream", new=stream),
    ):
        response = client.post(
            "/api/search/ask/simple",
            json=_ask_body(),
        )

    assert response.status_code == 422
    stream.assert_not_called()


@pytest.mark.asyncio
async def test_local_ask_reaches_graph_even_when_import_and_publication_are_unconfigured(
    client,
):
    async def empty_graph(**_kwargs):
        if False:
            yield {}

    models = [_model("model:strategy"), _model("model:answer"), _model("model:final")]
    with (
        patch(
            "api.routers.search.resolve_notebook_scope",
            new=AsyncMock(return_value=[]),
        ),
        patch("api.routers.search.Model.get", new=AsyncMock(side_effect=models)),
        patch("api.routers.search.guard_ask_models", new=AsyncMock(return_value=None)),
        patch(
            "api.routers.search.model_manager.get_embedding_model",
            new=AsyncMock(return_value=object()),
        ),
        patch("api.routers.search.ask_graph.astream", new=empty_graph),
    ):
        response = client.post("/api/search/ask/simple", json=_ask_body())

    # Reaching the graph proves the local gate did not require a parser,
    # verifier, or any unrelated hosted default.
    assert response.status_code == 500
    assert "No answer generated" in response.json()["detail"]
