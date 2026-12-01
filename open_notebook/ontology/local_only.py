import os
from typing import Any

from loguru import logger

from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import (
    EndpointRole,
    OntologySettings,
    get_ontology_settings,
)

_MODALITY_SUFFIXES = {
    "language": "LLM",
    "embedding": "EMBEDDING",
    "speech_to_text": "STT",
    "text_to_speech": "TTS",
}

# Azure's own config key per modality is ``endpoint_<modality>``, which is
# ``Credential.to_esperanto_config()``'s form for the modality-specific fields;
# only ``endpoint_embedding`` happens to coincide with our spelling. Its clients
# also read the generic ``endpoint`` and ``AZURE_OPENAI_ENDPOINT``, so both are
# candidates after the modality-specific one.
_AZURE_ENDPOINT_KEYS = {
    "language": ("endpoint_llm",),
    "embedding": ("endpoint_embedding",),
    "speech_to_text": ("endpoint_stt",),
    "text_to_speech": ("endpoint_tts",),
}

# What each provider reads from the environment, in precedence order, for the
# endpoints a client is built with. Esperanto resolves endpoints from these
# variables; ``config`` values set from a credential or a caller win over them.
_ENDPOINT_ENV = {
    "openai": ("OPENAI_BASE_URL",),
    "anthropic": ("ANTHROPIC_BASE_URL",),
    "google": (),
    "groq": ("GROQ_BASE_URL",),
    "mistral": ("MISTRAL_BASE_URL",),
    "deepseek": ("DEEPSEEK_BASE_URL",),
    "xai": ("XAI_BASE_URL",),
    "openrouter": ("OPENROUTER_BASE_URL",),
    "dashscope": ("DASHSCOPE_BASE_URL",),
    "minimax": ("MINIMAX_BASE_URL",),
    "novita": ("NOVITA_BASE_URL",),
    "siliconflow": ("SILICONFLOW_BASE_URL",),
    "zai": ("ZAI_BASE_URL",),
    "ppq": ("PPQ_BASE_URL",),
    "cohere": ("COHERE_BASE_URL",),
    "voyage": ("VOYAGE_API_BASE",),
    "elevenlabs": ("ELEVENLABS_BASE_URL",),
    "deepgram": ("DEEPGRAM_BASE_URL",),
}


def _settings(settings: OntologySettings | None) -> OntologySettings:
    return settings if settings is not None else get_ontology_settings()


def _provider_name(provider: str) -> str:
    return provider.lower().replace("-", "_")


def _first_url(config: dict, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = config.get(key)
        if value:
            return str(value)
    return None


def _configured_url(provider: str, config: dict, modality: str | None) -> str | None:
    """The endpoint a credential or caller pinned, in the client's own order.

    ``base_url`` is the credential form nearly every provider uses; a caller's
    ``endpoint`` wins over it because that is what Open Notebook's own model
    resolvers pass. Modality-specific keys are read first for hosts that expose
    one endpoint per modality.
    """
    if modality is None:
        return _first_url(config, ("endpoint", "base_url"))
    if provider == "azure":
        # ``endpoint`` is no caller override for Azure: the credential emits it
        # as a copy of ``base_url``. Judging that copy first would hide the
        # modality-specific endpoint, which wins in the client; a copy is
        # judged by the same ``base_url``, so the endpoint judged is unchanged.
        generic = (
            "base_url"
            if config.get("endpoint") == config.get("base_url")
            else "endpoint"
        )
        return _first_url(
            config,
            _AZURE_ENDPOINT_KEYS[modality] + (generic, "base_url", "azure_endpoint"),
        )
    return _first_url(
        config,
        (
            f"endpoint_{modality}",
            f"base_url_{_MODALITY_SUFFIXES[modality].lower()}",
            "endpoint",
            "base_url",
        ),
    )


def _effective_model_url(
    provider: str, modality: str | None, config: dict
) -> str | None:
    """The URL the client for this provider and modality will actually call.

    ``None`` means "no configured endpoint", which the guard rejects: for a
    hosted provider that means Esperanto would use its own public default, so
    an empty result must fail closed rather than pass.
    """
    provider = _provider_name(provider)
    configured = _configured_url(provider, config, modality)
    if provider == "ollama":
        return (
            configured
            or os.getenv("OLLAMA_BASE_URL")
            or os.getenv("OLLAMA_API_BASE")
            or "http://localhost:11434"
        )
    if provider == "omlx":
        return configured or os.getenv("OMLX_API_BASE") or "http://localhost:11435/v1"
    if provider == "openai_compatible":
        modality_endpoint = (
            os.getenv(f"OPENAI_COMPATIBLE_BASE_URL_{_MODALITY_SUFFIXES[modality]}")
            if modality is not None
            else None
        )
        return (
            configured or modality_endpoint or os.getenv("OPENAI_COMPATIBLE_BASE_URL")
        )
    if provider == "anthropic_compatible":
        # Open Notebook's resolver only reads the environment for an entirely
        # empty config; a partial linked config must not acquire a new fallback.
        value = (
            os.getenv("ANTHROPIC_COMPATIBLE_BASE_URL")
            if not config
            else config.get("base_url")
        )
        if value:
            from open_notebook.ai.connection_tester import (
                normalize_anthropic_compatible_base_url,
            )

            return normalize_anthropic_compatible_base_url(str(value))
        return None
    if provider == "azure":
        # The vision credential reuses this path with no modality.
        modality_endpoint = None
        if modality is not None:
            modality_endpoint = os.getenv(
                f"AZURE_OPENAI_ENDPOINT_{_MODALITY_SUFFIXES[modality]}"
            )
        return configured or modality_endpoint or os.getenv("AZURE_OPENAI_ENDPOINT")
    if provider == "vertex":
        # Vertex clients address models under a regional public host and carry
        # no configurable base URL, so they can never be allowlisted.
        return None
    candidates = _ENDPOINT_ENV.get(provider)
    if candidates is None:
        return None
    return configured or next(
        (value for name in candidates if (value := os.getenv(name))), None
    )


def _endpoint_state(url: str | None) -> str:
    """Name the failure without printing the endpoint the operator approved."""
    if not url:
        return "it has no configured endpoint"
    return "its endpoint is not in the role allowlist"


def guard_resolved_model(
    provider: str,
    modality: str,
    config: dict,
    settings: OntologySettings | None = None,
) -> None:
    settings = _settings(settings)
    if not settings.enabled:
        return
    if modality not in _MODALITY_SUFFIXES:
        raise ConfigurationError(f"Invalid model modality: {modality}")
    role: EndpointRole = "embedding" if modality == "embedding" else "model"
    url = _effective_model_url(provider, modality, config)
    if not settings.allows_provider_endpoint(_provider_name(provider), role, url):
        raise ConfigurationError(
            f"Provider '{provider}' modality '{modality}' does not resolve to an "
            f"endpoint approved in ontology mode: {_endpoint_state(url)}"
        )


def guard_local_endpoint(
    provider: str, value: str | None, settings: OntologySettings | None = None
) -> None:
    """Guard a management URL, which may serve either model or embedding models."""
    settings = _settings(settings)
    if not settings.enabled:
        return
    roles: tuple[EndpointRole, EndpointRole] = ("model", "embedding")
    if not any(
        settings.allows_provider_endpoint(_provider_name(provider), role, value)
        for role in roles
    ):
        raise ConfigurationError(
            f"Provider '{provider}' management endpoint is not approved in "
            f"ontology mode: {_endpoint_state(value)}"
        )


def guard_credential_config(
    provider: str, config: dict, settings: OntologySettings | None = None
) -> None:
    """Guard the explicit-config endpoint used by credential management APIs."""
    settings = _settings(settings)
    if not settings.enabled:
        return
    normalized = _provider_name(provider)
    value = _effective_model_url(normalized, None, config)
    if normalized == "anthropic_compatible" and value:
        from open_notebook.ai.connection_tester import (
            normalize_anthropic_compatible_base_url,
        )

        value = normalize_anthropic_compatible_base_url(str(value))
    guard_local_endpoint(normalized, value, settings)


async def guard_model_record(
    model: Any, settings: OntologySettings | None = None, **kwargs
) -> tuple[str, dict]:
    """Resolve and guard a model exactly as ModelManager does before construction."""
    from open_notebook.ai.key_provider import provision_provider_keys
    from open_notebook.ai.models import (
        _revalidate_config_urls,
        resolve_anthropic_compatible_config,
    )

    if not _settings(settings).enabled:
        return await _resolve_without_policy(model, **kwargs)

    config: dict = {}
    if model.credential:
        credential = await model.get_credential_obj()
        if credential:
            config = credential.to_esperanto_config()
            if model.provider != "anthropic_compatible":
                await _revalidate_config_urls(config, model.provider)
            logger.debug(f"Using credential '{credential.name}' for model {model.name}")
        else:
            logger.warning(
                f"Model {model.id} has credential {model.credential} but it could "
                "not be loaded. Falling back to env vars."
            )
            await provision_provider_keys(model.provider)
    else:
        await provision_provider_keys(model.provider)

    if model.provider == "anthropic_compatible":
        provider, config = await resolve_anthropic_compatible_config(config, **kwargs)
    else:
        config.update(kwargs)
        provider = model.provider.replace("_", "-")

    guard_resolved_model(model.provider, model.type, config, settings)
    return provider, config


async def _resolve_without_policy(model: Any, **kwargs) -> tuple[str, dict]:
    """Resolve a model exactly as ModelManager did before ontology mode.

    Feature-off callers must keep byte-for-byte factory inputs, including the
    provider-name spelling Esperanto expects (underscores become hyphens, and
    anthropic-compatible models are constructed as ``anthropic``).
    """
    from loguru import logger

    from open_notebook.ai.key_provider import provision_provider_keys
    from open_notebook.ai.models import resolve_anthropic_compatible_config

    config: dict = {}
    if model.credential:
        credential = await model.get_credential_obj()
        if credential:
            config = credential.to_esperanto_config()
        else:
            logger.warning(
                f"Model {model.id} has credential {model.credential} but it "
                "could not be loaded. Falling back to env vars."
            )
            await provision_provider_keys(model.provider)
    else:
        await provision_provider_keys(model.provider)

    if model.provider == "anthropic_compatible":
        return await resolve_anthropic_compatible_config(config, **kwargs)
    config.update(kwargs)
    return model.provider.replace("_", "-"), config


async def guard_ask_models(
    strategy_model: Any,
    answer_model: Any,
    final_answer_model: Any,
    settings: OntologySettings | None = None,
) -> None:
    """Validate Ask's selected language models and its default embedding model."""
    settings = _settings(settings)
    if not settings.enabled:
        return

    for role, model in (
        ("strategy", strategy_model),
        ("answer", answer_model),
        ("final answer", final_answer_model),
    ):
        if model is None or model.type != "language":
            raise ConfigurationError(f"Ask {role} model must be a language model")
        await guard_model_record(model, settings=settings)

    from open_notebook.ai.models import DefaultModels, Model

    defaults = await DefaultModels.get_instance()
    embedding_id = defaults.default_embedding_model
    if not embedding_id:
        raise ConfigurationError("Ask requires a default embedding model")
    try:
        embedding_model = await Model.get(embedding_id)
    except Exception as exc:
        raise ConfigurationError(
            "Ask default embedding model could not be loaded"
        ) from exc
    if embedding_model.type != "embedding":
        raise ConfigurationError("Ask default model must be an embedding model")
    await guard_model_record(embedding_model, settings=settings)


def guard_parser_selection(config, *, content_state=None, settings=None):
    """Lazily re-export the parser policy without introducing an import cycle."""
    from open_notebook.ontology.parser_policy import (
        guard_parser_selection as implementation,
    )

    return implementation(config, content_state=content_state, settings=settings)
