"""
Guard that the published release manifest matches this build's version.

The fork's repository is private, so the update check cannot read its
``pyproject.toml`` anonymously. It reads ``version.json`` from the public
mirror repository instead (``UPDATE_VERSION_MANIFEST_URL``), and this
repository keeps its own copy of that file in ``version.json``.

The copy is only useful if it cannot drift: a release that bumps
``pyproject.toml`` without updating ``version.json`` would leave every install
reporting "update check failed", and one that updates ``version.json`` past
``pyproject.toml`` would claim a release that does not exist. This test runs in
the ordinary suite, so CI fails on either mistake, and the fix is to put the
same bump in both files.
"""

import json
from pathlib import Path

from open_notebook.utils.version_utils import (
    UPDATE_REPOSITORY_URL,
    compare_versions,
    get_local_version,
)

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "version.json").read_text())


def test_manifest_version_matches_pyproject():
    expected = get_local_version(ROOT / "pyproject.toml")

    assert expected != "unknown", "pyproject.toml must carry a project version"
    assert compare_versions(MANIFEST["version"], expected) == 0, (
        f"version.json says {MANIFEST['version']} but pyproject.toml says "
        f"{expected}; bump both in the same change"
    )


def test_manifest_names_this_repository():
    assert MANIFEST["repository"] == UPDATE_REPOSITORY_URL


def test_manifest_has_a_parseable_release_date():
    date = MANIFEST["released_at"]
    year, month, day = date.split("-")

    assert len(year) == 4 and len(month) == 2 and len(day) == 2, (
        f"released_at {date!r} must be YYYY-MM-DD"
    )
