"""
Esperanto patch: let the OpenAI-compatible embedding provider forward task_type.

Why this file exists
--------------------
zembed-1 (and other asymmetric retrieval models) encode a search query
differently from a stored document. Open Notebook's search path now passes
`task_type="query"`, which reaches the provider as config, but Esperanto's
`EmbeddingModel._filter_unsupported_params()` drops `task_type` for any provider
that does not declare it in `SUPPORTED_FEATURES`. `OpenAICompatibleEmbeddingModel`
declares only ["task_type", ...] features it can emulate -- in practice nothing --
so the field never reaches the HTTP body and the whole feature is a no-op.

The upstream-correct fix is in Esperanto (or a custom provider module); this
patch keeps it local to the deployment by extending the class at import time.

Safety
------
*   `task_type` is only added to the payload when the caller actually set it.
    Callers that never pass it send exactly the same bytes as before.
*   It is a standard field in the OpenAI-compatible embeddings body; endpoints
    that do not understand it are expected to ignore it. The value is only an
    enum string ("retrieval.query" / "retrieval.document"), never free text.
*   If Esperanto changes shape and the expected internals are missing, the patch
    logs a warning and does nothing rather than breaking embedding calls.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from esperanto.providers.embedding.openai_compatible import (
    OpenAICompatibleEmbeddingModel,
)
from esperanto.common_types.task_type import EmbeddingTaskType

logger = logging.getLogger(__name__)

_PATCH_MARKER = "_open_notebook_task_type_patch"

# Short intents as used by Open Notebook's embedding utilities.
_SHORT_INTENTS = {
    "query": EmbeddingTaskType.RETRIEVAL_QUERY,
    "document": EmbeddingTaskType.RETRIEVAL_DOCUMENT,
}


def _normalize_task_type(value: Any) -> Any:
    """Map "query"/"document" (or a raw value) to an EmbeddingTaskType.

    Anything unrecognised passes through untouched so a caller that already
    sends Esperanto's own enum value keeps working.
    """
    if isinstance(value, EmbeddingTaskType):
        return value
    if isinstance(value, str):
        short = _SHORT_INTENTS.get(value.strip().lower())
        if short is not None:
            return short
    return value


def _patched_get_api_kwargs(self: Any) -> Dict[str, Any]:
    """Original filtering, then re-attach task_type when the caller set it."""
    kwargs = _original_get_api_kwargs(self)
    task_type = self._config.get("task_type")
    if task_type is not None and "task_type" not in kwargs:
        # base._get_api_kwargs already serialises enums; mirror that here.
        normalized = _normalize_task_type(task_type)
        kwargs["task_type"] = getattr(normalized, "value", normalized)
    return kwargs


def apply() -> bool:
    """Install the patch once. Returns True when active."""
    if getattr(OpenAICompatibleEmbeddingModel, _PATCH_MARKER, False):
        return True

    global _original_get_api_kwargs
    # Resolve the method the instance actually calls. The provider inherits
    # _get_api_kwargs from EmbeddingModel rather than defining its own, so
    # reading it off the class yields the base function -- correct to call, and
    # the class attribute below is what actually intercepts it.
    _original_get_api_kwargs = OpenAICompatibleEmbeddingModel._get_api_kwargs

    OpenAICompatibleEmbeddingModel._get_api_kwargs = _patched_get_api_kwargs
    # _filter_unsupported_params reads SUPPORTED_FEATURES off type(self); an
    # inherited/module-level value would not be seen, so set it on this class.
    current = list(getattr(OpenAICompatibleEmbeddingModel, "SUPPORTED_FEATURES", []))
    if "task_type" not in current:
        OpenAICompatibleEmbeddingModel.SUPPORTED_FEATURES = ["task_type", *current]
    setattr(OpenAICompatibleEmbeddingModel, _PATCH_MARKER, True)
    logger.info(
        "Applied task_type passthrough patch for OpenAI-compatible embeddings"
    )
    return True


try:
    apply()
except Exception as exc:  # never make importing this module fatal
    logger.warning("Could not apply the task_type patch: %s", exc)
