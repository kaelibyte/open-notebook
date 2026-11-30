"""Parser selection and readiness rules for ontology-local source processing."""

import os
from typing import Any, Mapping, Optional

from content_core import ContentCoreConfig

from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import OntologySettings, get_ontology_settings
from open_notebook.utils.runtime_capabilities import engine_runtime_missing


def _is_youtube_url(url: str) -> bool:
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").lower()
    return host in ("youtube.com", "youtu.be") or host.endswith(".youtube.com")


def _settings(settings: Optional[OntologySettings]) -> OntologySettings:
    return settings if settings is not None else get_ontology_settings()


def _require_enabled_config(settings: OntologySettings) -> None:
    if not settings.config_valid:
        raise ConfigurationError("Ontology endpoint configuration is invalid")


def guard_parser_selection(
    config: ContentCoreConfig,
    *,
    content_state: Optional[Mapping[str, Any]] = None,
    settings: Optional[OntologySettings] = None,
) -> ContentCoreConfig:
    """Return a parser config whose complete enabled-mode dispatch is local.

    URL engines and vision endpoints are checked after content-core has applied
    environment and TOML configuration. File/text imports deliberately ignore
    URL-engine settings. With the feature disabled, the original object is
    returned unchanged.
    """

    policy = _settings(settings)
    if not policy.enabled:
        return config
    _require_enabled_config(policy)

    guarded = config.model_copy(deep=True)
    state = content_state or {}
    url = str(state.get("url") or "")

    if url:
        if _is_youtube_url(url):
            raise ConfigurationError(
                "YouTube extraction is not available in ontology-local mode"
            )
        if not policy.allows_endpoint("parser", url):
            raise ConfigurationError(
                "The source URL is not in the ontology parser endpoint allowlist"
            )

        engine = guarded.url_engine
        if engine in ("firecrawl", "jina"):
            raise ConfigurationError(
                f"URL parser '{engine}' is hosted and unavailable in ontology-local mode"
            )
        if engine == "auto":
            # content-core's auto chain always tries Jina and may try Firecrawl.
            guarded.url_engine = "simple"
        elif engine == "crawl4ai":
            if engine_runtime_missing("crawl4ai") is not None:
                raise ConfigurationError(
                    "The configured Crawl4AI runtime is unavailable"
                )
            remote_url = os.environ.get("CRAWL4AI_API_URL") or guarded.crawl4ai_api_url
            if remote_url and not policy.allows_endpoint("parser", remote_url):
                raise ConfigurationError(
                    "The Crawl4AI endpoint is not in the ontology parser allowlist"
                )

    docling_selected = guarded.document_engine == "docling" or (
        guarded.document_engine == "auto" and engine_runtime_missing("docling") is None
    )
    if docling_selected and guarded.docling_vision and guarded.docling_vision_url:
        if not policy.allows_endpoint("model", guarded.docling_vision_url):
            raise ConfigurationError(
                "The Docling vision endpoint is not in the ontology model allowlist"
            )

    return guarded


def evaluate_parser_readiness(
    content_settings: Any, settings: Optional[OntologySettings] = None
) -> dict[str, bool]:
    """Evaluate local file/text parser selection and runtime independently.

    Marker, simple, and Docling are in-process parsers and do not need a PARSER
    endpoint. Docling vision is a MODEL operation when an HTTP URL is configured.
    URL engines, source URLs, STT, language, TTS, and verifier settings are out of
    scope for this readiness result.
    """

    selection_local = False
    runtime_ready = False
    try:
        policy = _settings(settings)
        engine = (
            str(
                getattr(content_settings, "default_content_processing_engine_doc", None)
                or "auto"
            )
            .strip()
            .lower()
        )
        if engine not in ("auto", "simple", "docling", "marker", "mineru"):
            return {"parser_selection_local": False, "parser_runtime": False}

        try:
            runtime_ready = engine not in ("mineru",) and (
                engine_runtime_missing(engine) is None
                if engine in ("docling", "marker")
                else True
            )
        except Exception:
            runtime_ready = False

        selection_local = policy.config_valid and engine != "mineru"
        if selection_local and bool(getattr(content_settings, "docling_vision", False)):
            docling_may_run = engine == "docling" or (
                engine in ("auto", "marker")
                and engine_runtime_missing("docling") is None
            )
            if docling_may_run:
                # Mirror content_process: populated stored fields override the
                # worker environment; blank fields retain content-core defaults.
                config_kwargs: dict[str, Any] = {
                    "docling_vision": True,
                }
                for field in (
                    "docling_vision_url",
                    "docling_vision_model",
                    "docling_vision_prompt",
                ):
                    value = (getattr(content_settings, field, None) or "").strip()
                    if value:
                        config_kwargs[field] = value
                vision_url = ContentCoreConfig(**config_kwargs).docling_vision_url
                if vision_url and not policy.allows_endpoint("model", vision_url):
                    selection_local = False
    except Exception:
        selection_local = False

    return {
        "parser_selection_local": bool(selection_local),
        "parser_runtime": bool(runtime_ready),
    }
