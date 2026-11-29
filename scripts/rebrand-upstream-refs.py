#!/usr/bin/env python3
"""Rebrand Open Notebook references from upstream lfnovo to the kaelibyte fork.

Rewrites only the project itself. Several sibling repositories owned by the same
upstream author (esperanto, surreal-commands, podcast-creator) are third-party
dependencies, not this project, and their URLs must keep pointing at their real
home. Matching is therefore anchored on ``lfnovo/open-notebook`` rather than on
``lfnovo`` alone.

Author credit is preserved: Luis Novo wrote Open Notebook, and his name, email
and social handle stay untouched.

Idempotent: rerunning finds nothing to change.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]

INCLUDE_SUFFIXES = {
    ".md",
    ".yml",
    ".yaml",
    ".toml",
    ".ts",
    ".tsx",
    ".json",
    ".sh",
    ".py",
    ".example",
    ".html",
    ".css",
}
INCLUDE_NAMES = {"Makefile", "Dockerfile", "Dockerfile.overlay", ".env.example"}

# Directories that never hold project prose or links worth rebranding.
EXCLUDE_DIRS = {
    "node_modules",
    ".git",
    ".venv",
    ".next",
    "dist",
    "build",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "uvcache",
    "coverage",  # generated test reports
}

# This changelog is release history: rewriting it would falsify what shipped
# under which image name.
EXCLUDE_FILES = {
    "CHANGELOG.md",
    # This script: its own substitution table contains the strings being
    # replaced, so scanning it would rewrite its rules.
    "scripts/rebrand-upstream-refs.py",
    "frontend/package-lock.json",
    "uv.lock",
}

# Ordered so the longest/most specific patterns run first.
SUBSTITUTIONS = [
    # Docker images (Docker Hub + GHCR).
    ("lfnovo/open_notebook", "kaelibyte/kaeli-notebook"),
    ("ghcr.io/lfnovo/open-notebook", "ghcr.io/kaelibyte/open-notebook"),
    # GitHub URLs, including the .git clone URL and raw content host.
    ("github.com/lfnovo/open-notebook", "github.com/kaelibyte/open-notebook"),
    (
        "raw.githubusercontent.com/lfnovo/open-notebook",
        "raw.githubusercontent.com/kaelibyte/open-notebook",
    ),
    # Bare repo slug in prose, badges and labels (e.g. "lfnovo%2Fopen-notebook").
    ("lfnovo/open-notebook", "kaelibyte/open-notebook"),
    ("lfnovo%2Fopen-notebook", "kaelibyte%2Fopen-notebook"),
    ("lfnovo/open_notebook", "kaelibyte/kaeli-notebook"),
    ("lfnovo%2Fopen_notebook", "kaelibyte%2Fkaeli-notebook"),
]

# Lines that must never be rewritten, whatever else matches.
PROTECTED = re.compile(
    r"lfnovo/(esperanto|surreal-commands|podcast-creator)"
    r"|lfnovo@gmail\.com"
    r"|@lfnovo\b"
    r"|x\.com/lfnovo"
    # Issue numbers are upstream's tracker: #712 is their multi-user umbrella,
    # not something this fork's tracker knows. Rewriting these produces links to
    # unrelated or nonexistent issues.
    r"|open-notebook/issues/\d+"
    r"|linkedin\.com/in/lfnovo"
)


def iter_files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        rel_str = str(rel)
        if rel_str in EXCLUDE_FILES:
            continue
        if path.suffix not in INCLUDE_SUFFIXES and path.name not in INCLUDE_NAMES:
            continue
        yield path, rel_str


def main() -> int:
    changed_files = 0
    total_lines = 0

    for path, rel_str in iter_files():
        try:
            original = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if "lfnovo" not in original:
            continue

        out_lines = []
        file_changed = 0
        for line in original.splitlines(keepends=True):
            if "lfnovo" not in line or PROTECTED.search(line):
                out_lines.append(line)
                continue
            new_line = line
            for old, new in SUBSTITUTIONS:
                new_line = new_line.replace(old, new)
            if new_line != line:
                file_changed += 1
            out_lines.append(new_line)

        if file_changed:
            path.write_text("".join(out_lines), encoding="utf-8")
            changed_files += 1
            total_lines += file_changed
            print(f"{rel_str}: {file_changed} line(s)")

    print(f"\n{changed_files} file(s), {total_lines} line(s) rewritten")
    return 0


if __name__ == "__main__":
    sys.exit(main())
