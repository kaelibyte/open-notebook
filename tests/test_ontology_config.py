import pytest

from open_notebook.ontology.config import (
    Endpoint,
    get_ontology_settings,
    reset_ontology_settings,
)


@pytest.fixture(autouse=True)
def reset_settings(monkeypatch: pytest.MonkeyPatch):
    for name in list(__import__("os").environ):
        if name.startswith("OPEN_NOTEBOOK_ONTOLOGY_"):
            monkeypatch.delenv(name, raising=False)
    reset_ontology_settings()
    yield
    reset_ontology_settings()


def test_defaults_are_disabled_and_valid():
    settings = get_ontology_settings()

    assert settings.enabled is False
    assert settings.config_valid is True
    assert settings.operator_configured is False
    assert settings.model_endpoints == ()
    assert settings.embedding_endpoints == ()
    assert settings.parser_endpoints == ()


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_strict_true_values(monkeypatch: pytest.MonkeyPatch, value: str):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", value)
    reset_ontology_settings()

    assert get_ontology_settings().enabled is True


@pytest.mark.parametrize("value", ["", "0", "false", "FALSE", "no", "off"])
def test_false_values(monkeypatch: pytest.MonkeyPatch, value: str):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", value)
    reset_ontology_settings()

    settings = get_ontology_settings()
    assert settings.enabled is False
    assert settings.config_valid is True


def test_invalid_enabled_value_disables_and_records_check_id(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "sometimes")
    reset_ontology_settings()

    settings = get_ontology_settings()
    assert settings.enabled is False
    assert settings.config_valid is False
    assert settings.config_errors == ("enabled_flag",)


def test_operator_token_file_takes_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    token_file = tmp_path / "operator-token"
    token_file.write_text("file-token\n")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN", "inline-token")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_ID", " reviewer ")
    reset_ontology_settings()

    settings = get_ontology_settings()
    assert settings.operator_token == "file-token"
    assert settings.operator_id == "reviewer"
    assert settings.operator_configured is True
    assert "file-token" not in repr(settings)
    assert "inline-token" not in repr(settings)


def test_endpoint_normalization_and_segment_matching():
    endpoint = Endpoint.parse("http://[::1]:11434/v1/")

    assert endpoint.scheme == "http"
    assert endpoint.host == "::1"
    assert endpoint.port == 11434
    assert endpoint.path_prefix == "/v1"
    assert endpoint.matches("http://[::1]:11434/v1/chat/completions")
    assert not endpoint.matches("http://[::1]:11434/v10")
    assert not endpoint.matches("https://[::1]:11434/v1/chat/completions")


def test_default_ports_and_localhost():
    assert Endpoint.parse("https://localhost").port == 443
    assert Endpoint.parse("http://localhost").matches("http://localhost:80/v1")


@pytest.mark.parametrize(
    "value",
    [
        "relative/path",
        "ftp://localhost/resource",
        "http://user:pass@localhost/v1",
        "http://localhost/v1?query=yes",
        "http://localhost/v1#fragment",
        "http://*/v1",
    ],
)
def test_invalid_allowlist_endpoints_are_configuration_errors(
    monkeypatch: pytest.MonkeyPatch, value: str
):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS", value)
    reset_ontology_settings()

    settings = get_ontology_settings()
    assert settings.model_endpoints == ()
    assert "model_endpoints" in settings.config_errors


def test_roles_do_not_share_allowlists(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS", "http://model:11434")
    monkeypatch.setenv(
        "OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS", "http://embedding:8080/v1"
    )
    reset_ontology_settings()
    settings = get_ontology_settings()

    assert settings.allows_endpoint("model", "http://model:11434/chat")
    assert not settings.allows_endpoint("embedding", "http://model:11434/embed")
    assert settings.allows_endpoint("embedding", "http://embedding:8080/v1/embed")
    assert not settings.allows_endpoint("parser", "http://embedding:8080/v1/embed")


def test_settings_cache_has_an_explicit_reset(monkeypatch: pytest.MonkeyPatch):
    assert get_ontology_settings().enabled is False
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")

    assert get_ontology_settings().enabled is False
    reset_ontology_settings()
    assert get_ontology_settings().enabled is True


def test_invalid_digest_and_blank_version_are_config_errors(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SHA256", "not-a-digest")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION", "")
    reset_ontology_settings()

    settings = get_ontology_settings()
    assert "verifier_sha256" in settings.config_errors
    assert "verifier_version" in settings.config_errors


def test_ollama_and_omlx_accept_their_own_paths_on_an_approved_origin():
    from open_notebook.ontology.config import OntologySettings

    settings = OntologySettings(
        enabled=True,
        model_endpoints=(Endpoint.parse("http://model:11434"),),
        embedding_endpoints=(Endpoint.parse("http://model:11434"),),
    )

    assert settings.allows_provider_endpoint(
        "ollama", "model", "http://model:11434/api/chat"
    )
    assert settings.allows_provider_endpoint(
        "ollama", "embedding", "http://model:11434/api/embed"
    )
    assert settings.allows_provider_endpoint(
        "omlx", "model", "http://model:11434/v1/chat/completions"
    )
    prefix_only = OntologySettings(
        enabled=True,
        model_endpoints=(Endpoint.parse("http://model:11434/openai"),),
    )
    assert not prefix_only.allows_provider_endpoint(
        "openai_compatible", "model", "http://model:11434/api/chat"
    )
    assert not settings.allows_provider_endpoint(
        "ollama", "model", "http://other:11434/api/chat"
    )


def test_import_root_is_resolved_once(monkeypatch: pytest.MonkeyPatch, tmp_path):
    collection = tmp_path / "collection"
    collection.mkdir()
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT", str(collection))
    reset_ontology_settings()

    settings = get_ontology_settings()
    assert settings.config_valid is True
    assert settings.import_root == collection.resolve()


def test_a_relative_or_missing_import_root_is_a_configuration_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT", "relative/dir")
    reset_ontology_settings()
    assert get_ontology_settings().config_errors == ("import_root",)

    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT", str(tmp_path / "absent"))
    reset_ontology_settings()
    settings = get_ontology_settings()
    assert settings.import_root is None
    assert "import_root" in settings.config_errors


def test_an_office_converter_must_be_an_executable(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    reset_ontology_settings()
    assert get_ontology_settings().office_converter is None

    absent = tmp_path / "no-such-converter"
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER", str(absent))
    reset_ontology_settings()
    settings = get_ontology_settings()
    assert settings.office_converter is None
    assert "office_converter" in settings.config_errors

    usable = tmp_path / "soffice"
    usable.write_text("#!/bin/sh\nexit 0\n")
    usable.chmod(0o755)
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER", str(usable))
    reset_ontology_settings()
    settings = get_ontology_settings()
    assert settings.office_converter == str(usable)
    assert settings.config_valid is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("auto", "auto"),
        ("VISION", "vision"),
        ("tesseract", "tesseract"),
        ("none", "none"),
    ],
)
def test_ocr_engine_values(monkeypatch: pytest.MonkeyPatch, value: str, expected: str):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE", value)
    reset_ontology_settings()
    settings = get_ontology_settings()
    assert settings.ocr_engine == expected
    assert settings.config_valid is True


def test_an_unknown_ocr_engine_is_recorded_not_guessed(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE", "magic")
    reset_ontology_settings()
    settings = get_ontology_settings()
    assert settings.ocr_engine == "auto"
    assert settings.config_errors == ("ocr_engine",)
