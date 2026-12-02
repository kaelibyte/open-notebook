"""
Version utilities for Open Notebook.
Handles version comparison, GitHub version fetching, and package version management.
"""

import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests  # type: ignore
import tomli
from packaging.version import parse as parse_version

# The repository this build tracks for releases. The fork publishes its own
# releases, so the check must not answer with an upstream version the fork
# never published.
UPDATE_REPOSITORY_URL = "https://github.com/kaelibyte/open-notebook"

# The private repository cannot be read anonymously, so the released version is
# mirrored to this public repository's version.json. It is written when a
# release updates pyproject.toml, and tests/test_version_manifest.py fails while
# the two disagree.
UPDATE_VERSION_MANIFEST_URL = (
    "https://raw.githubusercontent.com/kaelibyte/"
    "open-notebook-version/main/version.json"
)


def get_local_version(pyproject_path: Path) -> str:
    """
    Read the version this build ships from its own ``pyproject.toml``.

    Args:
        pyproject_path (Path): Path to the ``pyproject.toml`` to read

    Returns:
        str: The version string, or "unknown" when it cannot be read
    """
    try:
        with open(pyproject_path, "rb") as f:
            pyproject = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return "unknown"

    version_str = pyproject.get("project", {}).get("version")
    return version_str if isinstance(version_str, str) else "unknown"


def parse_released_version(publishing_data: dict) -> str:
    """
    Read the version out of the release data this build publishes.

    The data carries the version of the ``pyproject.toml`` this build released,
    so a reader learns what was published without repository access.

    Args:
        publishing_data (dict): Parsed ``version.json`` contents

    Returns:
        str: The published version string

    Raises:
        KeyError: If the data does not carry a version
        ValueError: If the published version is not a usable version string
    """
    version_str = publishing_data.get("version")
    if not isinstance(version_str, str) or not version_str.strip():
        raise KeyError("Version not found in published version data")

    version_str = version_str.strip()
    try:
        parse_version(version_str)
    except Exception as e:
        raise ValueError(f"Invalid published version '{version_str}': {e}") from e

    return version_str


async def get_published_version_async(
    version_url: str, headers: Optional[dict] = None
) -> str:
    """
    Fetch the version this build publishes from a JSON file reachable without
    repository access (async).

    This is what the update check uses: unlike the ``pyproject.toml`` readers
    below, it only needs a public URL such as a release asset, so a private
    repository can publish its own releases.

    Args:
        version_url (str): URL of the published ``version.json``
        headers (dict, optional): Extra request headers, e.g. an
            ``Authorization`` token for a URL that needs one

    Returns:
        str: The published version string

    Raises:
        httpx.HTTPStatusError: If the file cannot be fetched
        KeyError: If the file does not carry a version
        ValueError: If the published version is not a usable version string
    """
    import httpx

    # follow_redirects: a release asset URL redirects to its storage location.
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
        response = await client.get(version_url, headers=headers)
        response.raise_for_status()

    return parse_released_version(response.json())


async def get_version_from_github_async(repo_url: str, branch: str = "main") -> str:
    """
    Fetch and parse the version from pyproject.toml in a public GitHub repository (async).
    """
    from urllib.parse import urlparse

    import httpx
    import tomli

    # Parse the GitHub URL
    parsed_url = urlparse(repo_url)
    if "github.com" not in parsed_url.netloc:
        raise ValueError("Not a GitHub URL")

    # Extract owner and repo name from path
    path_parts = parsed_url.path.strip("/").split("/")
    if len(path_parts) < 2:
        raise ValueError("Invalid GitHub repository URL")

    owner, repo = path_parts[0], path_parts[1]

    # Construct raw content URL for pyproject.toml
    raw_url = (
        f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/pyproject.toml"
    )

    # Fetch the file with timeout using httpx
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(raw_url)
        response.raise_for_status()

    # Parse TOML content
    pyproject_data = tomli.loads(response.text)

    # Try to find version
    try:
        # Check tool.poetry.version
        version_str = pyproject_data["tool"]["poetry"]["version"]
    except KeyError:
        try:
            # Check project.version
            version_str = pyproject_data["project"]["version"]
        except KeyError:
            raise KeyError("Version not found in pyproject.toml")

    return version_str


def get_version_from_github(repo_url: str, branch: str = "main") -> str:
    """
    Fetch and parse the version from pyproject.toml in a public GitHub repository.

    Args:
        repo_url (str): URL of the GitHub repository
        branch (str): Branch name to fetch from (defaults to "main")

    Returns:
        str: Version string from pyproject.toml

    Raises:
        ValueError: If the URL is not a valid GitHub repository URL
        requests.RequestException: If there's an error fetching the file
        KeyError: If version information is not found in pyproject.toml
    """
    # Parse the GitHub URL
    parsed_url = urlparse(repo_url)
    if "github.com" not in parsed_url.netloc:
        raise ValueError("Not a GitHub URL")

    # Extract owner and repo name from path
    path_parts = parsed_url.path.strip("/").split("/")
    if len(path_parts) < 2:
        raise ValueError("Invalid GitHub repository URL")

    owner, repo = path_parts[0], path_parts[1]

    # Construct raw content URL for pyproject.toml
    raw_url = (
        f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/pyproject.toml"
    )

    # Fetch the file with timeout
    response = requests.get(raw_url, timeout=10)
    response.raise_for_status()

    # Parse TOML content
    pyproject_data = tomli.loads(response.text)

    # Try to find version in different possible locations
    try:
        # Check project.version first (poetry style)
        version = pyproject_data["tool"]["poetry"]["version"]
    except KeyError:
        try:
            # Check project.version (standard style)
            version = pyproject_data["project"]["version"]
        except KeyError:
            raise KeyError("Version not found in pyproject.toml")

    return version


def get_installed_version(package_name: str) -> str:
    """
    Get the version of an installed package.

    Args:
        package_name (str): Name of the installed package

    Returns:
        str: Version string of the installed package

    Raises:
        PackageNotFoundError: If the package is not installed
    """
    try:
        return version(package_name)
    except PackageNotFoundError:
        raise PackageNotFoundError(f"Package '{package_name}' not found")


def compare_versions(version1: str, version2: str) -> int:
    """
    Compare two semantic versions.

    Args:
        version1 (str): First version string
        version2 (str): Second version string

    Returns:
        int: -1 if version1 < version2
              0 if version1 == version2
              1 if version1 > version2
    """
    v1 = parse_version(version1)
    v2 = parse_version(version2)

    if v1 < v2:
        return -1
    elif v1 > v2:
        return 1
    else:
        return 0
