"""Context-local, credential-explicit content-core model construction."""

from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, AsyncIterator, Mapping, Optional

from esperanto import AIFactory

from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import OntologySettings, get_ontology_settings


@dataclass(frozen=True)
class _ValidatedModel:
    provider: str
    model_name: str
    config: Mapping[str, Any]


_VALIDATED_MODELS: ContextVar[Optional[dict[str, _ValidatedModel]]] = ContextVar(
    "ontology_content_core_models", default=None
)

# These wrappers are installed once and carry no per-call global state. The
# ContextVar keeps concurrent extractions on their own validated credentials.
from content_core.models import ModelFactory as _ContentCoreModelFactory
from content_core.processors.media import audio as _content_core_audio

_ORIGINAL_CREATE_STT = _content_core_audio._create_stt_model
_ORIGINAL_GET_MODEL = _ContentCoreModelFactory.get_model
_ORIGINAL_BUILD_FROM_CONFIG = _ContentCoreModelFactory._build_from_config


def _enabled_without_context(models: Optional[dict[str, _ValidatedModel]]) -> bool:
    return models is None and get_ontology_settings().enabled


def _context_model(
    models: Optional[dict[str, _ValidatedModel]], key: str
) -> _ValidatedModel:
    if models is None or key not in models:
        raise ConfigurationError(
            "content-core model construction lacks validated ontology-local context"
        )
    return models[key]


def _create_stt_model(provider: str, model: str, stt_config: dict):
    models = _VALIDATED_MODELS.get()
    if _enabled_without_context(models):
        raise ConfigurationError(
            "content-core STT construction lacks validated ontology-local context"
        )
    if models is None:
        return _ORIGINAL_CREATE_STT(provider, model, stt_config)

    validated = _context_model(models, "speech_to_text")
    # content-core supplies stt_timeout here; retain it alongside the exact
    # credential/endpoint config validated by guard_model_record().
    config = {**validated.config, **stt_config}
    return AIFactory.create_speech_to_text(
        validated.provider, validated.model_name, config
    )


def _build_from_config(model_alias: str, cfg):
    models = _VALIDATED_MODELS.get()
    if _enabled_without_context(models):
        raise ConfigurationError(
            "content-core model construction lacks validated ontology-local context"
        )
    if models is None:
        return _ORIGINAL_BUILD_FROM_CONFIG(model_alias, cfg)

    if model_alias == "speech_to_text":
        validated = _context_model(models, "speech_to_text")
        stt_config = {"timeout": cfg.stt_timeout} if cfg.stt_timeout else {}
        return AIFactory.create_speech_to_text(
            validated.provider,
            validated.model_name,
            {**validated.config, **stt_config},
        )

    if model_alias in ("summary_model", "default_model"):
        validated = _context_model(models, "language")
        return AIFactory.create_language(
            validated.provider,
            validated.model_name,
            config={
                **validated.config,
                "timeout": 120,
                "max_tokens": 4096,
            },
        )

    raise ConfigurationError(f"Unknown content-core model alias: {model_alias}")


def _get_model(model_alias: str, config=None):
    models = _VALIDATED_MODELS.get()
    if _enabled_without_context(models):
        raise ConfigurationError(
            "content-core model construction lacks validated ontology-local context"
        )
    if models is None:
        return _ORIGINAL_GET_MODEL(model_alias, config=config)

    # ModelFactory's process-wide cache is not credential/context safe. Enabled
    # calls deliberately bypass it; an explicit or default config supplies only
    # content-core's timeout controls, never ambient provider credentials.
    if config is None:
        from content_core.config import get_default_config

        config = get_default_config()
    return _build_from_config(model_alias, config)


def _install() -> None:
    # content-core has no supported construction hook; these are its only
    # factory entry points, so the wrappers are installed once and delegate
    # exactly when the feature is off.
    _content_core_audio._create_stt_model = _create_stt_model  # type: ignore[method-assign]
    _ContentCoreModelFactory.get_model = staticmethod(_get_model)  # type: ignore[method-assign]
    _ContentCoreModelFactory._build_from_config = staticmethod(  # type: ignore[method-assign]
        _build_from_config
    )


_install()


async def _validated_model(
    model: Any, modality: str, settings
) -> Optional[_ValidatedModel]:
    from open_notebook.ontology.config import get_ontology_settings
    from open_notebook.ontology.local_only import guard_model_record

    policy = settings or get_ontology_settings()
    if not policy.enabled:
        # Feature off: content-core resolves the client itself from the
        # provisioned environment, exactly as before.
        return None  # type: ignore[return-value]

    if getattr(model, "type", None) != modality:
        raise ConfigurationError(
            f"Expected a {modality} model for content-core, got {getattr(model, 'type', None)!r}"
        )

    provider, config = await guard_model_record(model, settings=settings)
    return _ValidatedModel(
        provider=provider,
        model_name=model.name,
        config=dict(config),
    )


@asynccontextmanager
async def validated_content_core_models(
    *,
    stt_model: Any = None,
    language_model: Any = None,
    settings: Optional[OntologySettings] = None,
) -> AsyncIterator[None]:
    """Inject exact validated model configs into content-core factory calls.

    Ordinary extraction can use an empty context: no language model is required,
    while an unexpected STT/language construction still fails closed. With the
    feature disabled and no context, both wrappers delegate to content-core's
    original functions unchanged.
    """

    if not (settings or get_ontology_settings()).enabled:
        yield
        return

    models: dict[str, _ValidatedModel] = {}
    if stt_model is not None:
        validated = await _validated_model(stt_model, "speech_to_text", settings)
        if validated is not None:
            models["speech_to_text"] = validated
    if language_model is not None:
        validated = await _validated_model(language_model, "language", settings)
        if validated is not None:
            models["language"] = validated

    token = _VALIDATED_MODELS.set(models)
    try:
        yield
    finally:
        _VALIDATED_MODELS.reset(token)


def content_core_stt_model(model: Any, *, settings: Optional[OntologySettings] = None):
    """Async context manager for content-core's direct audio STT factory path."""

    return validated_content_core_models(stt_model=model, settings=settings)


def content_core_language_model(
    model: Any, *, settings: Optional[OntologySettings] = None
):
    """Async context manager for summary_model and default_model construction."""

    return validated_content_core_models(language_model=model, settings=settings)
