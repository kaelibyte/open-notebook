"""Keep the DeepSeek model names the API actually serves (issue: source processing)."""

from __future__ import annotations

from open_notebook.ai.model_discovery import DEEPSEEK_MODEL_TYPES, classify_model_type
from open_notebook.ai.provider_registry import PROVIDERS

#: Names the DeepSeek API refuses with HTTP 400 ("The supported API model
#: names are deepseek-flash, deepseek-v4-pro").
RETIRED = frozenset({"deepseek-chat", "deepseek-reasoner", "deepseek-coder"})


def test_connection_test_uses_a_served_model() -> None:
    """A retired name in the connection test makes every provider test fail."""
    spec = PROVIDERS["deepseek"]
    assert spec.test_model == "deepseek-flash"
    assert spec.test_model not in RETIRED


def test_discovery_offers_no_retired_names() -> None:
    """Discovery must not seed models the API will reject."""
    for patterns in DEEPSEEK_MODEL_TYPES.values():
        assert RETIRED.isdisjoint(patterns)


def test_current_names_are_language_models() -> None:
    for name in ("deepseek-flash", "deepseek-v4-pro"):
        assert classify_model_type(name, "deepseek") == "language"
