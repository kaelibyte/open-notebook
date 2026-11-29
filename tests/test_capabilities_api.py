"""
Tests for GET /api/capabilities (api/routers/capabilities.py).

The endpoint reports the *actual* availability of the opt-in heavy extraction
runtimes (Docling, Crawl4AI local) so the frontend can gate engine options.
These tests lock the composition rule: crawl4ai_available is true when EITHER a
local package is installed OR a remote server is configured.
"""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from api.main import app

    return TestClient(app)


def _patch_probes(
    monkeypatch,
    *,
    docling,
    crawl4ai_local,
    crawl4ai_remote,
    marker=False,
    mineru=False,
):
    monkeypatch.setattr("api.routers.capabilities.docling_available", lambda: docling)
    monkeypatch.setattr(
        "api.routers.capabilities.crawl4ai_remote_configured",
        lambda: crawl4ai_remote,
    )
    # Local readiness means package installed AND a Chromium browser present.
    monkeypatch.setattr(
        "api.routers.capabilities.crawl4ai_local_ready", lambda: crawl4ai_local
    )
    monkeypatch.setattr("api.routers.capabilities.marker_available", lambda: marker)
    # The MinerU probe reads the database, so it is stubbed rather than left to
    # reach a real connection in unit tests.
    monkeypatch.setattr(
        "api.routers.capabilities.mineru_remote_configured",
        lambda settings=None: mineru,
    )
    monkeypatch.setattr(
        "api.routers.capabilities.ContentSettings.get_instance",
        lambda: _settings(),
    )


async def _settings():
    return _FakeSettings()


class _FakeSettings:
    """Stands in for ContentSettings so the endpoint never touches SurrealDB."""


class TestCapabilitiesEndpoint:
    def test_all_unavailable(self, client, monkeypatch):
        _patch_probes(
            monkeypatch, docling=False, crawl4ai_local=False, crawl4ai_remote=False
        )
        response = client.get("/api/capabilities")
        assert response.status_code == 200
        assert response.json() == {
            "docling_available": False,
            "crawl4ai_available": False,
            "crawl4ai_remote_configured": False,
            "marker_available": False,
            "mineru_configured": False,
        }

    def test_docling_available_is_independent_of_crawl4ai(self, client, monkeypatch):
        _patch_probes(
            monkeypatch, docling=True, crawl4ai_local=False, crawl4ai_remote=False
        )
        body = client.get("/api/capabilities").json()
        assert body["docling_available"] is True
        assert body["crawl4ai_available"] is False

    def test_local_crawl4ai_makes_it_available(self, client, monkeypatch):
        _patch_probes(
            monkeypatch, docling=False, crawl4ai_local=True, crawl4ai_remote=False
        )
        body = client.get("/api/capabilities").json()
        assert body["crawl4ai_available"] is True
        assert body["crawl4ai_remote_configured"] is False

    def test_remote_crawl4ai_makes_it_available_without_local(
        self, client, monkeypatch
    ):
        _patch_probes(
            monkeypatch, docling=False, crawl4ai_local=False, crawl4ai_remote=True
        )
        body = client.get("/api/capabilities").json()
        assert body["crawl4ai_available"] is True
        assert body["crawl4ai_remote_configured"] is True


class TestCrawl4aiLocalReadiness:
    """Local Crawl4AI needs the package AND a Chromium browser on disk."""

    def test_not_ready_when_package_missing(self, monkeypatch):
        import open_notebook.utils.runtime_capabilities as cap

        monkeypatch.setattr(cap.importlib.util, "find_spec", lambda name, *a, **k: None)
        assert cap.crawl4ai_local_ready() is False

    def test_not_ready_when_browser_missing(self, monkeypatch, tmp_path):
        import open_notebook.utils.runtime_capabilities as cap

        monkeypatch.setattr(
            cap.importlib.util, "find_spec", lambda name, *a, **k: object()
        )
        # PLAYWRIGHT_BROWSERS_PATH set to an empty dir → no chromium installed.
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
        assert cap.crawl4ai_local_ready() is False

    def test_ready_when_browser_present(self, monkeypatch, tmp_path):
        import open_notebook.utils.runtime_capabilities as cap

        monkeypatch.setattr(
            cap.importlib.util, "find_spec", lambda name, *a, **k: object()
        )
        (tmp_path / "chromium-1140").mkdir()
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
        assert cap.crawl4ai_local_ready() is True

    def test_dev_default_cache_without_browser_is_not_ready(
        self, monkeypatch, tmp_path
    ):
        """No PLAYWRIGHT_BROWSERS_PATH: fall back to the default cache, fail closed if empty."""
        import open_notebook.utils.runtime_capabilities as cap

        monkeypatch.setattr(
            cap.importlib.util, "find_spec", lambda name, *a, **k: object()
        )
        monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
        monkeypatch.setattr(cap, "_default_playwright_cache", lambda: str(tmp_path))
        assert cap.crawl4ai_local_ready() is False

    def test_dev_default_cache_with_browser_is_ready(self, monkeypatch, tmp_path):
        import open_notebook.utils.runtime_capabilities as cap

        monkeypatch.setattr(
            cap.importlib.util, "find_spec", lambda name, *a, **k: object()
        )
        monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
        (tmp_path / "chromium-1140").mkdir()
        monkeypatch.setattr(cap, "_default_playwright_cache", lambda: str(tmp_path))
        assert cap.crawl4ai_local_ready() is True


class TestPdfEngineCapabilities:
    """marker (local runtime) and MinerU (stored token) are separate signals."""

    def test_both_pdf_engines_reported(self, client, monkeypatch):
        _patch_probes(
            monkeypatch,
            docling=False,
            crawl4ai_local=False,
            crawl4ai_remote=False,
            marker=True,
            mineru=True,
        )
        body = client.get("/api/capabilities").json()
        assert body["marker_available"] is True
        assert body["mineru_configured"] is True
        # A PDF engine being available must not imply the unrelated ones are.
        assert body["docling_available"] is False
        assert body["crawl4ai_available"] is False

    def test_mineru_unavailable_when_settings_read_fails(self, client, monkeypatch):
        """An unreadable settings record must not break the whole endpoint."""

        async def boom():
            raise RuntimeError("db down")

        _patch_probes(
            monkeypatch, docling=False, crawl4ai_local=False, crawl4ai_remote=False
        )
        monkeypatch.setattr(
            "api.routers.capabilities.ContentSettings.get_instance", boom
        )
        response = client.get("/api/capabilities")
        assert response.status_code == 200
        assert response.json()["mineru_configured"] is False
