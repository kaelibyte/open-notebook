"""
Regression test for the update check behind GET /api/config (issue #38).

The repository this fork ships from is private, so raw.githubusercontent.com
answers 404 for its pyproject.toml. A release asset stays readable without
repository access, so the check reads the version this build publishes from the
version.json attached to its latest release, and must never report an upstream
version the fork did not release.
"""

import inspect
from unittest.mock import AsyncMock, patch

import pytest

from api.routers import config as config_module
from open_notebook.utils.version_utils import (
    UPDATE_RELEASE_ASSET_URL,
    UPDATE_REPOSITORY_URL,
    compare_versions,
    parse_released_version,
)


@pytest.fixture(autouse=True)
def reset_version_cache():
    """The cache lives for the process; start every test with a cold one."""
    with patch.object(
        config_module,
        "_version_cache",
        {
            "latest_version": None,
            "has_update": False,
            "timestamp": 0,
            "check_failed": False,
        },
    ):
        yield


class TestParseReleasedVersion:
    def test_reads_the_published_version(self):
        assert parse_released_version({"version": "1.15.2"}) == "1.15.2"

    def test_strips_surrounding_whitespace(self):
        assert parse_released_version({"version": " 1.15.2\n"}) == "1.15.2"

    def test_missing_version_is_an_error(self):
        with pytest.raises(KeyError):
            parse_released_version({"repository": UPDATE_REPOSITORY_URL})

    def test_blank_version_is_an_error(self):
        with pytest.raises(KeyError):
            parse_released_version({"version": "   "})

    def test_unusable_version_is_an_error(self):
        with pytest.raises(ValueError):
            parse_released_version({"version": "not a version"})


class TestUpdateCheckTargetsTheFork:
    def test_update_check_does_not_query_upstream(self):
        """The upstream repository must not appear in the update path."""
        source = inspect.getsource(config_module)
        assert "lfnovo" not in source

    def test_default_version_url_is_the_forks_release_asset(self):
        url = config_module.get_update_version_url()
        assert url == UPDATE_RELEASE_ASSET_URL
        # A release asset, not a raw repository file: raw.githubusercontent.com
        # needs repository access for a private repository and would answer 404.
        assert url == (
            "https://github.com/kaelibyte/open-notebook"
            "/releases/latest/download/version.json"
        )
        assert "raw.githubusercontent.com" not in url

    def test_version_url_can_be_overridden(self, monkeypatch):
        monkeypatch.setenv(
            "OPEN_NOTEBOOK_UPDATE_VERSION_URL", "https://example.test/version.json"
        )
        assert (
            config_module.get_update_version_url()
            == "https://example.test/version.json"
        )

    def test_no_authorization_header_without_a_token(self, monkeypatch):
        monkeypatch.delenv("OPEN_NOTEBOOK_UPDATE_VERSION_TOKEN", raising=False)
        assert config_module._get_update_version_headers() is None

    def test_token_becomes_a_bearer_header(self, monkeypatch):
        monkeypatch.setenv("OPEN_NOTEBOOK_UPDATE_VERSION_TOKEN", "s3cret")
        assert config_module._get_update_version_headers() == {
            "Authorization": "Bearer s3cret"
        }

    @pytest.mark.asyncio
    async def test_latest_version_comes_from_the_published_file(self):
        fetch = AsyncMock(return_value="1.16.0")
        with patch.object(config_module, "get_published_version_async", new=fetch):
            latest, has_update = await config_module.get_latest_version_cached("1.15.2")

        assert latest == "1.16.0"
        assert has_update is True
        fetch.assert_awaited_once_with(
            config_module.DEFAULT_UPDATE_VERSION_URL, headers=None
        )

    @pytest.mark.asyncio
    async def test_a_newer_fork_release_after_an_upstream_release_is_not_reported(
        self,
    ):
        """Releasing past upstream means there is nothing left to update to."""
        fetch = AsyncMock(return_value="1.16.0")
        with patch.object(config_module, "get_published_version_async", new=fetch):
            latest, has_update = await config_module.get_latest_version_cached("1.16.0")

        assert latest == "1.16.0"
        assert has_update is False
        assert compare_versions("1.16.0", latest) == 0
