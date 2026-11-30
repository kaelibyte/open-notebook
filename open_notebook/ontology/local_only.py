import os
from typing import Any

from loguru import logger

from open_notebook.ai.provider_registry import PROVIDERS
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


def _settings(settings: OntologySettings | None) -> OntologySettings:
    return settings if settings is not None else get_ontology_settings()


def _provider_name(provider: str) -> str:
    return provider.lower().replace("-", "_")


def _effective_model_url(provider: str, modality: str, config: dict) -> str | None:
    provider = _provider_name(provider)
    if provider == "ollama":
        return (
            config.get("base_url")
            or os.getenv("OLLAMA_BASE_URL")
            or os.getenv("OLLAMA_API_BASE")
            or "http://localhost:11434"
        )
    if provider == "omlx":
        return (
            config.get("base_url")
            or os.getenv("OMLX_API_BASE")
            or "http://localhost:11435/v1"
        )
    if provider == "openai_compatible":
        suffix = _MODALITY_SUFFIXES[modality]
        return (
            config.get("base_url")
            or os.getenv(f"OPENAI_COMPATIBLE_BASE_URL_{suffix}")
            or os.getenv("OPENAI_COMPATIBLE_BASE_URL")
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
    return None


def guard_provider(provider: str, settings: OntologySettings | None = None) -> None:
    settings = _settings(settings)
    if not settings.enabled:
        return
    normalized = _provider_name(provider)
    spec = PROVIDERS.get(normalized)
    if spec is None or not spec.local_capable:
        raise ConfigurationError(
            f"Provider '{provider}' is not local-capable in ontology mode"
        )


def guard_resolved_model(
    provider: str,
    modality: str,
    config: dict,
    settings: OntologySettings | None = None,
) -> None:
    settings = _settings(settings)
    if not settings.enabled:
        return
    guard_provider(provider, settings)
    if modality not in _MODALITY_SUFFIXES:
        raise ConfigurationError(f"Invalid model modality: {modality}")
    role: EndpointRole = "embedding" if modality == "embedding" else "model"
    url = _effective_model_url(provider, modality, config)
    if not settings.allows_provider_endpoint(_provider_name(provider), role, url):
        raise ConfigurationError(
            f"Provider '{provider}' modality '{modality}' does not resolve to an "
            f"approved local {role} endpoint in ontology mode"
        )


def guard_local_endpoint(
    provider: str, value: str | None, settings: OntologySettings | None = None
) -> None:
    """Guard a management URL, which may serve either model or embedding models."""
    settings = _settings(settings)
    if not settings.enabled:
        return
    guard_provider(provider, settings)
    roles: tuple[EndpointRole, EndpointRole] = ("model", "embedding")
    if not any(
        settings.allows_provider_endpoint(_provider_name(provider), role, value)
        for role in roles
    ):
        raise ConfigurationError(
            f"Provider '{provider}' management URL is not an approved local "
            "model or embedding endpoint in ontology mode"
        )


def guard_credential_config(
    provider: str, config: dict, settings: OntologySettings | None = None
) -> None:
    """Guard the explicit-config endpoint used by credential management APIs."""
    settings = _settings(settings)
    if not settings.enabled:
        return
    normalized = _provider_name(provider)
    guard_provider(normalized, settings)
    value = config.get("base_url")
    if normalized == "ollama":
        value = value or "http://localhost:11434"
    elif normalized == "omlx":
        value = value or "http://localhost:11435/v1"
    elif normalized == "anthropic_compatible" and value:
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
