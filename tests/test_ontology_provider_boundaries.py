from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import SecretStr

from open_notebook.ai.models import Model, ModelManager
from open_notebook.domain.credential import Credential
from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import (
    Endpoint,
    OntologySettings,
    reset_ontology_settings,
)
from open_notebook.ontology.local_only import guard_ask_models, guard_model_record

_PROVIDER_ENV_VARS = (
    "OLLAMA_BASE_URL",
    "OLLAMA_API_BASE",
    "OMLX_API_BASE",
    "OPENAI_COMPATIBLE_BASE_URL",
    "OPENAI_COMPATIBLE_BASE_URL_LLM",
    "OPENAI_COMPATIBLE_BASE_URL_EMBEDDING",
    "OPENAI_COMPATIBLE_BASE_URL_STT",
    "OPENAI_COMPATIBLE_BASE_URL_TTS",
    "ANTHROPIC_COMPATIBLE_API_KEY",
    "ANTHROPIC_COMPATIBLE_BASE_URL",
)


@pytest.fixture(autouse=True)
def _clean_ontology_environment(monkeypatch):
    for name in _PROVIDER_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", raising=False)
    monkeypatch.delenv("OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS", raising=False)
    monkeypatch.delenv("OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS", raising=False)
    reset_ontology_settings()
    yield
    reset_ontology_settings()


def _enable(monkeypatch, *, model="http://model.local/v1", embedding=None):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS", model)
    if embedding:
        monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS", embedding)
    reset_ontology_settings()


def _model(provider="openai_compatible", modality="language", credential=None):
    return Model(
        id="model:test",
        name="test-model",
        provider=provider,
        type=modality,
        credential=credential,
    )


def _credential(provider="openai_compatible", base_url="http://model.local/v1"):
    return Credential(
        name="Local",
        provider=provider,
        base_url=base_url,
        api_key=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("modality", "factory_name"),
    [
        ("language", "create_language"),
        ("embedding", "create_embedding"),
        ("speech_to_text", "create_speech_to_text"),
        ("text_to_speech", "create_text_to_speech"),
    ],
)
async def test_model_manager_allows_approved_local_modalities(
    monkeypatch, modality, factory_name
):
    url = "http://model.local/v1"
    _enable(monkeypatch, model=url, embedding=url)
    model = _model(modality=modality, credential="credential:test")
    credential = _credential(base_url=url)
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
        model_name="test-model",
        provider="openai-compatible",
        config={"base_url": url},
    )


@pytest.mark.asyncio
async def test_model_manager_rejects_hosted_model_before_factory(monkeypatch):
    _enable(monkeypatch)
    model = _model(provider="openai")
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch(
            "open_notebook.ai.key_provider.provision_provider_keys",
            AsyncMock(return_value=False),
        ),
        patch("open_notebook.ai.models.AIFactory.create_language") as factory,
        pytest.raises(ConfigurationError, match="no configured endpoint"),
    ):
        await ModelManager().get_model(model.id)
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_model_manager_guard_sees_final_kwargs(monkeypatch):
    _enable(monkeypatch)
    model = _model(credential="credential:test")
    credential = _credential()
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch.object(Model, "get_credential_obj", AsyncMock(return_value=credential)),
        patch("open_notebook.ai.models.validate_url", AsyncMock()),
        patch("open_notebook.ai.models.AIFactory.create_language") as factory,
        pytest.raises(ConfigurationError, match="not in the role allowlist"),
    ):
        await ModelManager().get_model(
            model.id, base_url="https://hosted.example/v1", max_tokens=100
        )
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_unlinked_ollama_rejects_stale_higher_precedence_env(monkeypatch):
    _enable(monkeypatch, model="http://model.local")
    model = _model(provider="ollama")
    credential = _credential(provider="ollama", base_url="http://model.local")
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://hosted.example")
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch.object(
            Credential, "get_by_provider", AsyncMock(return_value=[credential])
        ),
        patch("open_notebook.ai.models.AIFactory.create_language") as factory,
        pytest.raises(ConfigurationError, match="not in the role allowlist"),
    ):
        await ModelManager().get_model(model.id)
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_unlinked_ollama_uses_default_database_credential(monkeypatch):
    _enable(monkeypatch, model="http://model.local")
    model = _model(provider="ollama")
    credential = _credential(provider="ollama", base_url="http://model.local")
    factory_result = SimpleNamespace()
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch.object(
            Credential, "get_by_provider", AsyncMock(return_value=[credential])
        ),
        patch(
            "open_notebook.ai.models.AIFactory.create_language",
            return_value=factory_result,
        ) as factory,
    ):
        result = await ModelManager().get_model(model.id, num_ctx=4096)

    assert result is factory_result
    factory.assert_called_once_with(
        model_name="test-model", provider="ollama", config={"num_ctx": 4096}
    )


@pytest.mark.asyncio
async def test_guard_model_record_returns_exact_anthropic_provider_and_config():
    model = _model(
        provider="anthropic_compatible",
        credential="credential:test",
    )
    credential = _credential(
        provider="anthropic_compatible", base_url="http://model.local"
    )
    credential.api_key = SecretStr("test-key")
    settings = OntologySettings(
        enabled=True,
        model_endpoints=(Endpoint.parse("http://model.local"),),
    )
    with (
        patch.object(Model, "get_credential_obj", AsyncMock(return_value=credential)),
        patch("open_notebook.ai.models.validate_url", AsyncMock()),
    ):
        provider, config = await guard_model_record(
            model, settings=settings, max_tokens=123
        )

    assert provider == "anthropic"
    assert config == {
        "api_key": "test-key",
        "base_url": "http://model.local/v1",
        "max_tokens": 123,
    }


@pytest.mark.asyncio
async def test_feature_off_keeps_hosted_factory_path(monkeypatch):
    model = _model(provider="openai")
    factory_result = SimpleNamespace()
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch(
            "open_notebook.ai.key_provider.provision_provider_keys",
            AsyncMock(return_value=False),
        ),
        patch(
            "open_notebook.ai.models.AIFactory.create_language",
            return_value=factory_result,
        ) as factory,
    ):
        result = await ModelManager().get_model(model.id)

    assert result is factory_result
    factory.assert_called_once_with(
        model_name="test-model", provider="openai", config={}
    )


@pytest.mark.asyncio
async def test_guard_ask_models_feature_off_does_not_load_defaults():
    from open_notebook.ai.models import DefaultModels

    hosted = _model(provider="openai")
    with (
        patch.object(
            DefaultModels, "get_instance", new_callable=AsyncMock
        ) as get_defaults,
    ):
        await guard_ask_models(
            hosted, hosted, hosted, settings=OntologySettings(enabled=False)
        )
    get_defaults.assert_not_called()


@pytest.mark.asyncio
async def test_guard_ask_models_validates_three_languages_and_default_embedding(
    monkeypatch,
):
    from open_notebook.ai.models import DefaultModels

    _enable(monkeypatch, embedding="http://model.local/v1")
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL", "http://model.local/v1")
    selected = [_model() for _ in range(3)]
    embedding = _model(modality="embedding")
    defaults = SimpleNamespace(default_embedding_model="model:embedding")
    with (
        patch.object(DefaultModels, "get_instance", AsyncMock(return_value=defaults)),
        patch.object(Model, "get", AsyncMock(return_value=embedding)),
        patch.object(Credential, "get_by_provider", AsyncMock(return_value=[])),
    ):
        await guard_ask_models(*selected)


@pytest.mark.asyncio
async def test_guard_ask_models_rejects_non_language_selection(monkeypatch):
    _enable(monkeypatch)
    with pytest.raises(ConfigurationError, match="strategy model must be a language"):
        await guard_ask_models(_model(modality="embedding"), _model(), _model())


@pytest.mark.asyncio
async def test_guard_ask_models_rejects_hosted_default_embedding(monkeypatch):
    from open_notebook.ai.models import DefaultModels

    _enable(monkeypatch)
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL", "http://model.local/v1")
    selected = [_model() for _ in range(3)]
    embedding = _model(provider="openai", modality="embedding")
    defaults = SimpleNamespace(default_embedding_model="model:embedding")
    with (
        patch.object(DefaultModels, "get_instance", AsyncMock(return_value=defaults)),
        patch.object(Model, "get", AsyncMock(return_value=embedding)),
        patch.object(Credential, "get_by_provider", AsyncMock(return_value=[])),
        pytest.raises(ConfigurationError, match="no configured endpoint"),
    ):
        await guard_ask_models(*selected)


@pytest.mark.asyncio
async def test_model_manager_allows_a_hosted_provider_on_an_allowlisted_endpoint(
    monkeypatch,
):
    """The allowlist, not the provider name, decides what ontology mode runs."""
    _enable(monkeypatch, model="http://model.local/v1")
    monkeypatch.setattr("open_notebook.ai.models._revalidate_config_urls", AsyncMock())
    model = _model(provider="openai", credential="credential:test")
    credential = _credential(provider="openai", base_url="http://model.local/v1")
    factory_result = SimpleNamespace()
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch.object(Model, "get_credential_obj", AsyncMock(return_value=credential)),
        patch.object(Credential, "get_by_provider", AsyncMock(return_value=[])),
        patch(
            "open_notebook.ai.models.AIFactory.create_language",
            return_value=factory_result,
        ) as factory,
    ):
        result = await ModelManager().get_model(model.id)

    assert result is factory_result
    factory.assert_called_once_with(
        model_name="test-model",
        provider="openai",
        config={"base_url": "http://model.local/v1"},
    )


@pytest.mark.asyncio
async def test_model_manager_rejects_a_hosted_provider_on_a_hosted_endpoint(
    monkeypatch,
):
    _enable(monkeypatch)
    monkeypatch.setattr("open_notebook.ai.models._revalidate_config_urls", AsyncMock())
    model = _model(provider="openai", credential="credential:test")
    credential = _credential(provider="openai", base_url="https://api.openai.com/v1")
    with (
        patch.object(Model, "get", AsyncMock(return_value=model)),
        patch.object(Model, "get_credential_obj", AsyncMock(return_value=credential)),
        patch.object(Credential, "get_by_provider", AsyncMock(return_value=[])),
        patch("open_notebook.ai.models.AIFactory.create_language") as factory,
        pytest.raises(ConfigurationError, match="not in the role allowlist"),
    ):
        await ModelManager().get_model(model.id)
    factory.assert_not_called()


class TestCredentialManagementGuards:
    def test_hosted_credential_with_allowlisted_url_is_accepted(self):
        from open_notebook.ontology.local_only import guard_credential_config

        guard_credential_config(
            "openai",
            {"base_url": "http://model.local/v1"},
            OntologySettings(
                enabled=True,
                model_endpoints=(Endpoint.parse("http://model.local/v1"),),
            ),
        )

    def test_hosted_credential_with_hosted_url_is_rejected(self):
        from open_notebook.ontology.local_only import guard_credential_config

        with pytest.raises(ConfigurationError, match="not approved in ontology mode"):
            guard_credential_config(
                "openai",
                {"base_url": "https://api.openai.com/v1"},
                OntologySettings(
                    enabled=True,
                    model_endpoints=(Endpoint.parse("http://model.local/v1"),),
                ),
            )

    def test_ollama_credential_keeps_its_local_default(self):
        from open_notebook.ontology.local_only import guard_credential_config

        guard_credential_config(
            "ollama",
            {},
            OntologySettings(
                enabled=True,
                model_endpoints=(Endpoint.parse("http://localhost:11434"),),
            ),
        )
