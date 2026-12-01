import pytest

from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import Endpoint, OntologySettings
from open_notebook.ontology.local_only import guard_resolved_model


def _settings(*, model=(), embedding=()):
    return OntologySettings(
        enabled=True,
        model_endpoints=tuple(Endpoint.parse(value) for value in model),
        embedding_endpoints=tuple(Endpoint.parse(value) for value in embedding),
    )


def test_disabled_mode_preserves_hosted_provider_behavior():
    guard_resolved_model("openai", "language", {}, OntologySettings(enabled=False))


def test_hosted_provider_with_allowlisted_endpoint_is_accepted():
    guard_resolved_model(
        "openai",
        "language",
        {"base_url": "http://model.local/v1"},
        _settings(model=("http://model.local/v1",)),
    )


def test_hosted_provider_endpoint_outside_the_allowlist_is_rejected():
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model(
            "openai",
            "language",
            {"base_url": "https://api.openai.com/v1"},
            _settings(model=("http://model.local/v1",)),
        )


def test_hosted_provider_without_any_endpoint_fails_closed(monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    with pytest.raises(ConfigurationError, match="no configured endpoint"):
        guard_resolved_model(
            "openai", "language", {}, _settings(model=("http://model.local/v1",))
        )


def test_hosted_provider_env_endpoint_is_honoured(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model.local/v1")
    guard_resolved_model(
        "openai", "language", {}, _settings(model=("http://model.local/v1",))
    )
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model(
            "openai", "language", {}, _settings(model=("http://model.local/v1",))
        )


def test_hosted_provider_requires_the_embedding_role_for_embeddings():
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model(
            "mistral",
            "embedding",
            {"base_url": "http://model.local/v1"},
            _settings(model=("http://model.local/v1",)),
        )
    guard_resolved_model(
        "mistral",
        "embedding",
        {"base_url": "http://embedding.local/v1"},
        _settings(embedding=("http://embedding.local/v1",)),
    )


def test_vertex_cannot_be_allowlisted_because_it_takes_no_endpoint():
    with pytest.raises(ConfigurationError, match="no configured endpoint"):
        guard_resolved_model(
            "vertex",
            "language",
            {},
            _settings(model=("http://model.local/v1",)),
        )


def _clear_azure_endpoint_env(monkeypatch):
    for suffix in ("", "_LLM", "_EMBEDDING", "_STT", "_TTS"):
        monkeypatch.delenv(f"AZURE_OPENAI_ENDPOINT{suffix}", raising=False)


@pytest.mark.parametrize(
    ("modality", "key"),
    [
        ("language", "endpoint_llm"),
        ("embedding", "endpoint_embedding"),
        ("speech_to_text", "endpoint_stt"),
        ("text_to_speech", "endpoint_tts"),
    ],
)
def test_azure_modality_endpoint_keys_use_the_credential_form(
    monkeypatch, modality, key
):
    """Credentials emit ``endpoint_llm``/``endpoint_stt``, not ``endpoint_<modality>``."""
    _clear_azure_endpoint_env(monkeypatch)
    settings = _settings(
        model=("http://model.local/v1",), embedding=("http://embedding.local/v1",)
    )
    approved, denied = "http://embedding.local/v1", "http://model.local/v1"
    if modality != "embedding":
        approved, denied = denied, approved

    guard_resolved_model("azure", modality, {key: approved}, settings)
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model("azure", modality, {key: denied}, settings)


def test_azure_modality_key_wins_over_the_generic_endpoint(monkeypatch):
    _clear_azure_endpoint_env(monkeypatch)
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model(
            "azure",
            "language",
            {
                "endpoint": "http://model.local/v1",
                "endpoint_llm": "https://hosted.example",
            },
            _settings(model=("http://model.local/v1",)),
        )


def test_azure_generic_endpoint_is_the_fallback(monkeypatch):
    _clear_azure_endpoint_env(monkeypatch)
    guard_resolved_model(
        "azure",
        "language",
        {"endpoint": "http://model.local/v1"},
        _settings(model=("http://model.local/v1",)),
    )


def test_azure_credential_without_an_endpoint_fails_closed(monkeypatch):
    _clear_azure_endpoint_env(monkeypatch)
    with pytest.raises(ConfigurationError, match="no configured endpoint"):
        guard_resolved_model(
            "azure", "language", {}, _settings(model=("http://model.local/v1",))
        )


@pytest.mark.parametrize(
    ("provider", "modality", "config", "settings"),
    [
        (
            "ollama",
            "language",
            {"base_url": "http://model.local"},
            _settings(model=("http://model.local",)),
        ),
        (
            "omlx",
            "embedding",
            {"base_url": "http://embedding.local/v1"},
            _settings(embedding=("http://embedding.local/v1",)),
        ),
        (
            "openai_compatible",
            "speech_to_text",
            {"base_url": "http://model.local/v1"},
            _settings(model=("http://model.local/v1",)),
        ),
        (
            "anthropic_compatible",
            "language",
            {"base_url": "http://model.local/v1"},
            _settings(model=("http://model.local/v1",)),
        ),
    ],
)
def test_local_providers_require_and_accept_role_matches(
    provider, modality, config, settings
):
    guard_resolved_model(provider, modality, config, settings)


def test_model_allowlist_does_not_authorize_embedding():
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model(
            "openai_compatible",
            "embedding",
            {"base_url": "http://model.local/v1"},
            _settings(model=("http://model.local/v1",)),
        )


def test_openai_compatible_modality_env_overrides_generic_env(monkeypatch):
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL", "http://model.local/v1")
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL_STT", "https://hosted.example/v1")
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model(
            "openai_compatible",
            "speech_to_text",
            {},
            _settings(model=("http://model.local/v1",)),
        )


def test_openai_compatible_explicit_config_overrides_modality_env(monkeypatch):
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL_STT", "https://hosted.example/v1")
    guard_resolved_model(
        "openai_compatible",
        "speech_to_text",
        {"base_url": "http://model.local/v1"},
        _settings(model=("http://model.local/v1",)),
    )


def test_ollama_legacy_alias_overrides_api_base(monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://hosted.example")
    monkeypatch.setenv("OLLAMA_API_BASE", "http://model.local")
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model(
            "ollama", "language", {}, _settings(model=("http://model.local",))
        )


def test_ollama_explicit_config_overrides_both_env_vars(monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://hosted.example")
    monkeypatch.setenv("OLLAMA_API_BASE", "https://also-hosted.example")
    guard_resolved_model(
        "ollama",
        "language",
        {"base_url": "http://model.local"},
        _settings(model=("http://model.local",)),
    )


def test_omlx_env_overrides_default_and_requires_allowlist(monkeypatch):
    monkeypatch.setenv("OMLX_API_BASE", "https://hosted.example/v1")
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model(
            "omlx",
            "language",
            {},
            _settings(model=("http://localhost:11435/v1",)),
        )


def test_omlx_default_still_requires_explicit_allowlist(monkeypatch):
    monkeypatch.delenv("OMLX_API_BASE", raising=False)
    guard_resolved_model(
        "omlx",
        "language",
        {},
        _settings(model=("http://localhost:11435/v1",)),
    )
    with pytest.raises(ConfigurationError, match="not in the role allowlist"):
        guard_resolved_model("omlx", "language", {}, _settings())


def test_missing_openai_compatible_url_is_rejected(monkeypatch):
    monkeypatch.delenv("OPENAI_COMPATIBLE_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_COMPATIBLE_BASE_URL_LLM", raising=False)
    with pytest.raises(ConfigurationError, match="no configured endpoint"):
        guard_resolved_model("openai_compatible", "language", {}, _settings())
