"""GET/PUT /api/settings for the Docling vision endpoint fields (#1561)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

VISION_URL = "http://192.168.1.20:1234/v1/chat/completions"


@pytest.fixture
def client():
    """Create test client after environment variables have been cleared by conftest."""
    from api.main import app

    return TestClient(app)


def _stored_settings(**overrides):
    """A ContentSettings stand-in whose update() keeps the assigned values."""
    fields = {
        "default_content_processing_engine_doc": "docling",
        "default_content_processing_engine_url": "auto",
        "default_embedding_option": "ask",
        "auto_delete_files": "yes",
        "docling_ocr": True,
        "docling_formulas": False,
        "docling_vision": True,
        "docling_vision_url": None,
        "docling_vision_model": None,
        "docling_vision_prompt": None,
        "youtube_preferred_languages": ["en"],
    }
    settings = SimpleNamespace(**{**fields, **overrides})
    settings.update = AsyncMock(return_value=settings)
    return settings


def _patch_settings(settings):
    """Serve `settings` from ContentSettings.get_instance in the router."""
    return patch(
        "api.routers.settings.ContentSettings.get_instance",
        new=AsyncMock(return_value=settings),
    )


class TestDoclingVisionSettings:
    def test_get_returns_vision_fields(self, client):
        settings = _stored_settings(
            docling_vision_url=VISION_URL,
            docling_vision_model="qwen2.5-vl-7b",
            docling_vision_prompt="Describe the chart.",
        )
        with _patch_settings(settings):
            response = client.get("/api/settings")

        assert response.status_code == 200
        body = response.json()
        assert body["docling_vision_url"] == VISION_URL
        assert body["docling_vision_model"] == "qwen2.5-vl-7b"
        assert body["docling_vision_prompt"] == "Describe the chart."
        assert "docling_vision_api_key" not in body

    def test_put_stores_trimmed_vision_fields(self, client):
        settings = _stored_settings()
        with _patch_settings(settings):
            response = client.put(
                "/api/settings",
                json={
                    "docling_vision_url": f"  {VISION_URL} ",
                    "docling_vision_model": " qwen2.5-vl-7b",
                    "docling_vision_prompt": "Describe the chart.\n",
                },
            )

        assert response.status_code == 200
        settings.update.assert_awaited_once()
        assert settings.docling_vision_url == VISION_URL
        assert settings.docling_vision_model == "qwen2.5-vl-7b"
        assert settings.docling_vision_prompt == "Describe the chart."
        assert response.json()["docling_vision_url"] == VISION_URL

    def test_put_empty_strings_clear_vision_fields(self, client):
        """Clearing a field stores None, so the env var applies again."""
        settings = _stored_settings(
            docling_vision_url=VISION_URL,
            docling_vision_model="qwen2.5-vl-7b",
            docling_vision_prompt="Describe the chart.",
        )
        with _patch_settings(settings):
            response = client.put(
                "/api/settings",
                json={
                    "docling_vision_url": "",
                    "docling_vision_model": "   ",
                    "docling_vision_prompt": "",
                },
            )

        assert response.status_code == 200
        assert settings.docling_vision_url is None
        assert settings.docling_vision_model is None
        assert settings.docling_vision_prompt is None

    def test_put_without_vision_fields_leaves_them_unchanged(self, client):
        settings = _stored_settings(
            docling_vision_url=VISION_URL, docling_vision_model="qwen2.5-vl-7b"
        )
        with _patch_settings(settings):
            response = client.put("/api/settings", json={"docling_ocr": False})

        assert response.status_code == 200
        assert settings.docling_ocr is False
        assert settings.docling_vision_url == VISION_URL
        assert settings.docling_vision_model == "qwen2.5-vl-7b"

    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://169.254.169.254/latest/meta-data/",
            "file:///etc/passwd",
            "ftp://192.168.1.20/v1/chat/completions",
        ],
    )
    def test_put_rejects_unsafe_vision_url(self, bad_url, client):
        """The vision URL goes through validate_url() like every other
        user-supplied URL, and a rejected URL is not saved."""
        settings = _stored_settings(docling_vision_url=VISION_URL)
        with _patch_settings(settings):
            response = client.put("/api/settings", json={"docling_vision_url": bad_url})

        assert response.status_code == 400
        settings.update.assert_not_awaited()
        assert settings.docling_vision_url == VISION_URL

    def test_rejected_vision_url_leaves_other_fields_untouched(self, client):
        """The form sends every field in one PUT; a bad URL must not leave the
        other fields applied to the in-memory settings either."""
        settings = _stored_settings(docling_ocr=True)
        with _patch_settings(settings):
            response = client.put(
                "/api/settings",
                json={
                    "docling_ocr": False,
                    "docling_vision_url": "http://169.254.169.254/latest/meta-data/",
                },
            )

        assert response.status_code == 400
        assert settings.docling_ocr is True
        settings.update.assert_not_awaited()


class TestMineruTokenApi:
    """The MinerU token is a credential: encrypted at rest, write-only over HTTP.

    Unlike the Docling vision fields above, this token is stored in the settings
    record, so the contract these lock is different: it is never echoed back, it
    survives an unrelated save, and it can be cleared explicitly.

    These use a real ContentSettings (with the DB stubbed) rather than the
    SimpleNamespace stand-in, because the encrypt/decrypt behaviour under test
    lives on the model, not the router.
    """

    @pytest.fixture
    def store(self, monkeypatch):
        from open_notebook.domain.content_settings import ContentSettings

        monkeypatch.setenv("OPEN_NOTEBOOK_ENCRYPTION_KEY", "test-passphrase")
        ContentSettings.clear_instance()
        settings = ContentSettings()
        stored: dict = {}

        async def fake_update(self):
            stored.clear()
            stored.update(self.model_dump())

        monkeypatch.setattr(ContentSettings, "update", fake_update)
        monkeypatch.setattr(
            ContentSettings,
            "get_instance",
            classmethod(lambda cls: _return(settings)),
        )
        yield settings, stored
        ContentSettings.clear_instance()

    def test_token_is_stored_encrypted_and_never_returned(self, client, store):
        _, stored = store

        response = client.put("/api/settings", json={"mineru_api_key": "tok-secret"})
        assert response.status_code == 200

        body = response.json()
        assert body["mineru_api_key_set"] is True
        assert "mineru_api_key" not in body
        assert "tok-secret" not in response.text

        assert str(stored["mineru_api_key"]).startswith("pbkdf2v1:")
        assert "tok-secret" not in str(stored["mineru_api_key"])

    def test_unrelated_update_preserves_the_token(self, client, store):
        settings, _ = store
        client.put("/api/settings", json={"mineru_api_key": "tok-secret"})

        response = client.put("/api/settings", json={"docling_ocr": False})
        assert response.status_code == 200
        assert response.json()["mineru_api_key_set"] is True
        assert settings.mineru_api_key.get_secret_value() == "tok-secret"

    def test_empty_string_clears_the_token(self, client, store):
        _, stored = store
        client.put("/api/settings", json={"mineru_api_key": "tok-secret"})

        response = client.put("/api/settings", json={"mineru_api_key": ""})
        assert response.status_code == 200
        assert response.json()["mineru_api_key_set"] is False
        assert stored["mineru_api_key"] is None

    def test_get_reports_only_whether_a_token_exists(self, client, store):
        client.put("/api/settings", json={"mineru_api_key": "tok-secret"})

        body = client.get("/api/settings").json()
        assert body["mineru_api_key_set"] is True
        assert "mineru_api_key" not in body

    @pytest.mark.parametrize("engine", ["marker", "mineru"])
    def test_pdf_engines_are_accepted(self, client, store, engine):
        response = client.put(
            "/api/settings", json={"default_content_processing_engine_doc": engine}
        )
        assert response.status_code == 200
        assert response.json()["default_content_processing_engine_doc"] == engine


async def _return(value):
    return value
