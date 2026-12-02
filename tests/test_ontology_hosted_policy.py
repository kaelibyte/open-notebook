"""The ontology model policy is separate from the feature flag (issue #23).

The feature flag turns the ontology routes on. The transport policy decides
which model endpoints ontology work may call, and it has two settings:

* strict-local (the default) keeps the endpoint allowlist for language and
  embedding clients, so the protected deployment behaves as before;
* hosted (``OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS=true``) lets a hosted-enabled
  deployment use Open Notebook's own provider and credential selection for
  those clients.

Parsing and speech-to-text clients are judged by the allowlist in both
settings, and the verifier's status never depends on a model.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from open_notebook.ai.models import Model, ModelManager
from open_notebook.domain.credential import Credential
from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import reset_ontology_settings
from open_notebook.ontology.local_only import (
    guard_model_record,
    guard_parser_selection,
)

_PROVIDER_ENV_VARS = (
    "OLLAMA_BASE_URL",
    "OLLAMA_API_BASE",
    "OPENAI_BASE_URL",
    "OPEN_NOTEBOOK_ONTOLOGY_ENABLED",
    "OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS",
    "OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS",
    "OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS",
    "OPEN_NOTEBOOK_ONTOLOGY_PARSER_ENDPOINTS",
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in _PROVIDER_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    from open_notebook.ontology.config import get_ontology_settings

    # Settings are cached and other suites reset the cache without owning an
    # environment; parse once here so every test starts from this file's env.
    reset_ontology_settings()
    get_ontology_settings()
    yield
    from open_notebook.ontology.config import get_ontology_settings as current

    monkeypatch.undo()
    reset_ontology_settings()
    current()


def _enable(monkeypatch, *, hosted: bool | None = None):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS", "http://model.local")
    monkeypatch.setenv(
        "OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS", "http://embed.local"
    )
    if hosted is not None:
        monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS", str(hosted).lower())
    reset_ontology_settings()


def _hosted_model(modality: str = "language"):
    return Model(
        id="model:hosted",
        name="gpt-hosted",
        provider="openai",
        type=modality,
        credential="credential:hosted",
    )


def _hosted_credential(modality: str = "language"):
    return Credential(
        name="Hosted",
        provider="openai",
        base_url="https://api.example.com/v1",
        api_key=None,
    )


def test_the_flag_alone_keeps_strict_local(monkeypatch):
    from open_notebook.ontology.config import get_ontology_settings

    _enable(monkeypatch)
    assert get_ontology_settings().hosted_models is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("modality", "factory_name"),
    [("language", "create_language"), ("embedding", "create_embedding")],
)
async def test_a_hosted_provider_reaches_its_own_endpoint_when_hosted_is_enabled(
    monkeypatch, modality, factory_name
):
    _enable(monkeypatch, hosted=True)
    model = _hosted_model(modality)
    credential = _hosted_credential(modality)
    factory_result = SimpleNamespace()
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch.object(Model, "get_credential_obj", AsyncMock(return_value=credential)),
        patch("open_notebook.ai.models.validate_url", AsyncMock()),
        patch(
            f"open_notebook.ai.models.AIFactory.{factory_name}",
            return_value=factory_result,
        ) as factory,
    ):
        result = await ModelManager().get_model(model.id)
    assert result is factory_result
    factory.assert_called_once_with(
        model_name="gpt-hosted",
        provider="openai",
        config={"base_url": "https://api.example.com/v1"},
    )


@pytest.mark.asyncio
async def test_strict_local_still_rejects_the_same_model(monkeypatch):
    _enable(monkeypatch)
    model = _hosted_model("language")
    credential = _hosted_credential("language")
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch.object(Model, "get_credential_obj", AsyncMock(return_value=credential)),
        patch("open_notebook.ai.models.validate_url", AsyncMock()),
        patch("open_notebook.ai.models.AIFactory.create_language") as factory,
        pytest.raises(ConfigurationError, match="not in the role allowlist"),
    ):
        await ModelManager().get_model(model.id)
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_parser_and_speech_clients_stay_judged_under_hosted(monkeypatch):
    _enable(monkeypatch, hosted=True)
    # A speech model has no configured endpoint, so its client would reach a
    # public service: rejected whether or not language models may be hosted.
    for modality in ("speech_to_text", "text_to_speech"):
        model = _hosted_model(modality)
        credential = _hosted_credential(modality)
        with (
            patch.object(
                Model, "get_credential_obj", AsyncMock(return_value=credential)
            ),
            patch(
                "open_notebook.ai.key_provider.provision_provider_keys",
                AsyncMock(return_value=False),
            ),
            patch("open_notebook.ai.models._revalidate_config_urls", AsyncMock()),
            pytest.raises(ConfigurationError, match="endpoint"),
        ):
            await guard_model_record(model)


def test_parser_selection_is_not_governed_by_the_model_policy(monkeypatch):
    from content_core import ContentCoreConfig

    _enable(monkeypatch, hosted=True)
    # A hosted URL parser is refused whatever the model policy allows.
    with pytest.raises(ConfigurationError, match="ontology parser endpoint"):
        guard_parser_selection(
            ContentCoreConfig(),
            content_state={"url": "https://docs.example.com/spec.pdf"},
        )


def test_the_verifier_status_does_not_depend_on_the_model_policy(monkeypatch):
    from open_notebook.ontology.verifier import get_verifier_status

    _enable(monkeypatch, hosted=True)
    strict = get_verifier_status()
    _enable(monkeypatch, hosted=False)
    local = get_verifier_status()
    assert strict == local


@pytest.mark.asyncio
async def test_readiness_reports_the_hosted_policy_as_usable(monkeypatch):
    from open_notebook.ontology.readiness import evaluate_ask_models

    _enable(monkeypatch, hosted=True)
    model = _hosted_model("language")
    credential = _hosted_credential("language")
    defaults = SimpleNamespace(
        default_embedding_model=None,
        default_tools_model="model:hosted",
        default_chat_model=None,
    )
    with (
        patch.object(Model, "get_credential_obj", AsyncMock(return_value=credential)),
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch(
            "open_notebook.ai.models.DefaultModels.get_instance",
            AsyncMock(return_value=defaults),
        ),
        patch(
            "open_notebook.ai.key_provider.provision_provider_keys",
            AsyncMock(return_value=False),
        ),
        patch("open_notebook.ai.models._revalidate_config_urls", AsyncMock()),
    ):
        readiness = await evaluate_ask_models()
    assert readiness.policy == "hosted"
    assert set(readiness.usable) == {"strategy", "answer", "final_answer"}
    # Keyword and graph retrieval need no embedding model.
    assert readiness.missing == ("embedding",)


def test_an_invalid_hosted_value_is_a_config_error(monkeypatch):
    from open_notebook.ontology.config import get_ontology_settings

    _enable(monkeypatch, hosted=False)
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS", "maybe")
    reset_ontology_settings()
    settings = get_ontology_settings()
    assert settings.hosted_models is False
    assert "hosted_models" in settings.config_errors
    assert settings.enabled is True
