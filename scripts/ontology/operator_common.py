"""Shared helpers for the ontology operator scripts (#25).

The scripts under ``scripts/ontology/`` are run by an operator against a
protected deployment; they are not imported by the API or the worker. This
module keeps the parts they all need in one place: reading the deployment's
environment, refusing to run against a live database by accident, and printing
a JSON or Markdown report.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

from open_notebook.ontology import recovery


def read_env_file(path: Path) -> dict[str, str]:
    """Read a ``KEY=value`` env file without importing or expanding it."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _sep, value = stripped.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def apply_env(values: dict[str, str]) -> None:
    """Put an env file into the process environment for this script only."""
    for key, value in values.items():
        os.environ.setdefault(key, value)


def surreal_dump_command(
    *, command: str | None = None, namespace: str, database: str
) -> list[str]:
    """The SurrealDB export command, ready for the caller to run.

    The deployment's database has no published port, so the default runs
    ``surreal export`` inside the ``surrealdb`` service and writes to the
    container's ``/dump``. An operator with a different layout passes their own
    ``--dump-command``; the script never guesses at container names beyond the
    documented Compose service.
    """
    if command:
        # Shell-style tokenisation, so a quoted argument stays one argument;
        # the command is still executed without a shell.
        return shlex.split(command)
    return [
        "docker",
        "compose",
        "exec",
        "-T",
        "surrealdb",
        "surreal",
        "export",
        "--endpoint",
        "ws://127.0.0.1:8000",
        "--namespace",
        namespace,
        "--database",
        database,
        "--username",
        "root",
        "/dump/export.jsonl",
    ]


def run_command(command: Sequence[str], *, stdin: str | None = None) -> tuple[int, str]:
    """Run a command, returning its exit code and combined output."""
    try:
        completed = subprocess.run(
            list(command),
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return 127, str(exc)
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


def emit(document: dict[str, Any], *, as_markdown: str | None = None) -> None:
    """Print a report, as JSON, or as Markdown when one is supplied."""
    if as_markdown is not None:
        sys.stdout.write(as_markdown)
        return
    json.dump(document, sys.stdout, indent=2, sort_keys=True, ensure_ascii=False)
    sys.stdout.write("\n")


#: The loopback endpoint identity is owned by the recovery module, so the
#: library and the scripts can never disagree about what counts as the live
#: database.
database_identity = recovery.database_identity


def guarded_live_drill(
    target_url: str | None, live_url: str | None, allow_live: bool
) -> list[str]:
    """Refuse a destructive drill that would run against the live database."""
    if allow_live:
        return []
    if not target_url:
        return ["the drill needs a database URL (SURREAL_URL) to run against"]
    if live_url and database_identity(target_url) == database_identity(live_url):
        return [
            "the drill target resolves to the live database; point it at a "
            "restored disposable copy, or pass --allow-live to migrate the live "
            "deployment down and back up on purpose",
        ]
    return []


def parse_path(value: str | None) -> Path | None:
    if not value:
        return None
    return Path(value).expanduser()
