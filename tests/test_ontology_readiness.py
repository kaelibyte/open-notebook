from unittest.mock import AsyncMock, patch

import pytest

from open_notebook.ontology.config import (
    Endpoint,
    OntologySettings,
    reset_ontology_settings,
)
from open_notebook.ontology.readiness import evaluate_readiness


@pytest.fixture(autouse=True)
def reset_settings():
    reset_ontology_settings()
    yield
    reset_ontology_settings()


def _settings(**overrides) -> OntologySettings:
    values: dict = dict(
        enabled=True,
        operator_id="engineer-7",
        operator_token="operator-secret",
        model_endpoints=(Endpoint.parse("http://model:11434"),),
        embedding_endpoints=(Endpoint.parse("http://embedding:8080"),),
        verifier_path="/opt/verifier/open-ontologies",
        verifier_sha256="a" * 64,
    )
    values.update(overrides)
    return OntologySettings(**values)


def _patch_checks(*, parser=True, ask=True, publication=True, password=True):
    parser_checks = {
        "parser_selection_local": parser,
        "parser_runtime": parser,
    }
    ask_checks = {
        "ask_models_local": ask,
        "ask_embedding_local": ask,
    }

    class Status:
        configured = publication
        digest_ok = publication
        preflight_ok = publication
        version = "2.1.0"
        sha256 = "a" * 64

    return [
        patch(
            "open_notebook.ontology.readiness._local_file_import_checks",
            new=AsyncMock(return_value=parser_checks),
        ),
        patch(
            "open_notebook.ontology.readiness._ask_default_checks",
            new=AsyncMock(return_value=ask_checks),
        ),
        patch(
            "open_notebook.ontology.readiness.get_secret_from_env",
            return_value="app-password" if password else None,
        ),
        patch(
            "open_notebook.ontology.verifier.get_verifier_status",
            return_value=Status(),
        ),
        # The decision tables a review writes its evidence into.
        patch(
            "open_notebook.ontology.readiness._evidence_store_check",
            new=AsyncMock(return_value=True),
        ),
    ]


@pytest.mark.asyncio
async def test_disabled_mode_reports_nothing_ready():
    readiness = await evaluate_readiness(_settings(enabled=False))

    assert readiness.enabled is False
    assert readiness.import_ready is False
    assert readiness.ask_ready is False
    assert readiness.publication_ready is False


@pytest.mark.asyncio
async def test_operations_are_ready_independently():
    parsers, asks, password, verifier, evidence = _patch_checks(
        parser=False, ask=True, publication=False
    )
    with parsers, asks, password, verifier, evidence:
        readiness = await evaluate_readiness(_settings())

    assert readiness.import_ready is False
    assert readiness.ask_ready is True
    assert readiness.publication_ready is False
    assert "parser_selection_local" in readiness.import_issues
    assert "verifier_digest" in readiness.publication_issues


@pytest.mark.asyncio
async def test_valid_local_ask_does_not_require_parser_or_verifier():
    parsers, asks, password, verifier, evidence = _patch_checks(
        parser=False, ask=True, publication=False
    )
    with parsers, asks, password, verifier, evidence:
        readiness = await evaluate_readiness(_settings())

    assert readiness.ask_ready is True
    assert "app_password" not in readiness.ask_issues
    assert "parser_runtime" not in readiness.ask_issues
    assert "verifier_preflight" not in readiness.ask_issues


@pytest.mark.asyncio
async def test_missing_operator_configuration_only_blocks_publication():
    parsers, asks, password, verifier, evidence = _patch_checks()
    with (
        parsers,
        asks,
        password,
        verifier,
        evidence,
        patch(
            "open_notebook.ontology.readiness.get_secret_from_env",
            return_value="app-password",
        ),
    ):
        readiness = await evaluate_readiness(
            _settings(operator_id=None, operator_token=None)
        )

    assert readiness.import_ready is True
    assert readiness.ask_ready is True
    assert readiness.publication_ready is False
    assert readiness.publication_issues == (
        "operator_identity",
        "operator_credential",
    )


@pytest.mark.asyncio
async def test_missing_app_password_blocks_every_operation():
    parsers, asks, _password, verifier, evidence = _patch_checks()
    with (
        parsers,
        asks,
        verifier,
        evidence,
        patch(
            "open_notebook.ontology.readiness.get_secret_from_env", return_value=None
        ),
    ):
        readiness = await evaluate_readiness(_settings())

    assert readiness.import_ready is False
    assert readiness.ask_ready is False
    assert readiness.publication_ready is False


@pytest.mark.asyncio
async def test_response_contains_only_booleans_and_check_ids():
    parsers, asks, password, verifier, evidence = _patch_checks(publication=False)
    with parsers, asks, password, verifier, evidence:
        readiness = await evaluate_readiness(_settings())

    payload = readiness.as_response()
    assert set(payload) == {
        "enabled",
        "import_ready",
        "ask_ready",
        "publication_ready",
        "checks",
        "issues",
    }
    assert all(isinstance(value, bool) for value in payload["checks"].values())
    serialized = str(payload)
    assert "http://model" not in serialized
    assert "http://embedding" not in serialized
    assert "/opt/verifier" not in serialized
    assert "operator-secret" not in serialized


@pytest.mark.asyncio
async def test_startup_warning_lists_failing_check_ids_without_values():
    from open_notebook.ontology.readiness import log_startup_readiness

    parsers, asks, password, verifier, evidence = _patch_checks(publication=False)
    warnings: list[str] = []
    with (
        parsers,
        asks,
        password,
        verifier,
        evidence,
        patch(
            "open_notebook.ontology.readiness.get_ontology_settings",
            return_value=_settings(),
        ),
        patch("open_notebook.ontology.readiness.logger.warning", warnings.append),
    ):
        await log_startup_readiness()

    assert warnings
    assert "verifier_digest" in warnings[0]
    assert "http://" not in warnings[0]
    assert "operator-secret" not in warnings[0]
    assert "/opt/verifier" not in warnings[0]


class _ContentSettings:
    def __init__(self, engine="marker", vision=False, vision_url=None):
        self.default_content_processing_engine_doc = engine
        self.docling_vision = vision
        self.docling_vision_url = vision_url
        self.docling_vision_model = None
        self.docling_vision_prompt = None


@pytest.mark.parametrize("engine", ["marker", "simple", "docling"])
def test_in_process_parser_is_ready_without_an_http_endpoint(engine):
    from open_notebook.ontology import parser_policy

    settings = _settings(parser_endpoints=())
    with patch.object(parser_policy, "engine_runtime_missing", return_value=None):
        checks = parser_policy.evaluate_parser_readiness(
            _ContentSettings(engine=engine), settings
        )

    assert checks == {"parser_selection_local": True, "parser_runtime": True}


def test_mineru_is_not_a_local_parser():
    from open_notebook.ontology import parser_policy

    checks = parser_policy.evaluate_parser_readiness(
        _ContentSettings(engine="mineru"), _settings()
    )

    assert checks["parser_selection_local"] is False


def test_remote_crawl4ai_requires_the_parser_allowlist():
    from content_core import ContentCoreConfig

    from open_notebook.exceptions import ConfigurationError
    from open_notebook.ontology import parser_policy

    config = ContentCoreConfig(
        url_engine="crawl4ai", crawl4ai_api_url="http://parser:11235"
    )
    content_state = {"url": "http://parser:11235/spec"}
    with patch.object(parser_policy, "engine_runtime_missing", return_value=None):
        with pytest.raises(ConfigurationError, match="not in the ontology parser"):
            parser_policy.guard_parser_selection(
                config, content_state=content_state, settings=_settings()
            )

        allowed = parser_policy.guard_parser_selection(
            config,
            content_state=content_state,
            settings=_settings(
                parser_endpoints=(Endpoint.parse("http://parser:11235"),)
            ),
        )
    assert allowed.url_engine == "crawl4ai"


def test_youtube_is_rejected_in_ontology_mode():
    from content_core import ContentCoreConfig

    from open_notebook.exceptions import ConfigurationError
    from open_notebook.ontology import parser_policy

    config = ContentCoreConfig(url_engine="simple")
    with pytest.raises(ConfigurationError, match="YouTube"):
        parser_policy.guard_parser_selection(
            config,
            content_state={"url": "https://www.youtube.com/watch?v=abc"},
            settings=_settings(),
        )


def test_parser_policy_is_inert_when_the_feature_is_off():
    from content_core import ContentCoreConfig

    from open_notebook.ontology import parser_policy

    config = ContentCoreConfig(url_engine="jina")
    guarded = parser_policy.guard_parser_selection(
        config,
        content_state={"url": "https://www.youtube.com/watch?v=abc"},
        settings=OntologySettings(enabled=False),
    )

    assert guarded is config
    assert guarded.url_engine == "jina"
