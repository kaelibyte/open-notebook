"""Queueing an ontology import reaches the command queue (issue #40).

``POST /api/ontology/imports`` writes the job, then submits an
``open_notebook.ontology_import`` command that names only the job id. The
command's input model is built by LangChain from the command signature, and the
API validates the arguments against it before writing a row, so a model that
cannot resolve its own types rejects every submission.

These tests run the API app in process against a real SurrealDB v2 (see
``conftest.py``) and read the queued ``command`` row back. What broke was the
hand-off to ``surreal-commands``, which the request's own validation could not
show on its own.
"""

import asyncio
import json
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from open_notebook.ontology import importer
from open_notebook.ontology import repository as repo
from tests.ontology import dbsupport

pytestmark = pytest.mark.usefixtures("surreal")

CORPUS = "ontology_corpus:queuetestscorpus"
TOKEN = "queue-test-operator-token"


@pytest.fixture()
def queue_app(
    surreal: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    """The API app with the ontology settings an import needs, and a root."""
    from fastapi import FastAPI

    from api.routers import ontology as ontology_router
    from open_notebook.ontology.config import get_ontology_settings

    monkeypatch.setenv("OPEN_NOTEBOOK_PASSWORD", "queue-test-password")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_ID", "operator-1")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN", TOKEN)
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT", str(tmp_path))
    get_ontology_settings.cache_clear()

    app = FastAPI()
    # Deployment readiness is covered elsewhere; these tests start from the
    # request admitted to queueing, which is the part that failed.
    app.dependency_overrides[ontology_router.require_import_ready] = lambda: None
    app.include_router(ontology_router.router, prefix="/api")
    try:
        yield app
    finally:
        get_ontology_settings.cache_clear()


def _prepare(root: Path) -> None:
    asyncio.run(repo.create_corpus("Queue test", corpus_key=CORPUS))
    (root / "notes.txt").write_text("Alarm set point 2 bar\n", encoding="utf-8")
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "corpus": CORPUS,
                "items": [{"key": "notes.txt", "collection": "customer"}],
            }
        ),
        encoding="utf-8",
    )


def _post_import(app: Any, notebook_id: str) -> Any:
    body = {
        "manifest_key": "manifest.json",
        "corpus": CORPUS,
        "notebook_ids": [notebook_id],
        "dry_run": False,
    }

    async def go() -> Any:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.post(
                "/api/ontology/imports",
                headers={"X-Open-Notebook-Operator-Token": TOKEN},
                json=body,
            )

    return asyncio.run(go())


def _queued_command(job_id: str) -> dict[str, Any] | None:
    rows = dbsupport.query(
        "SELECT id, status, args FROM command "
        "WHERE app = 'open_notebook' AND name = 'ontology_import' "
        "AND args.job_id = $job LIMIT 1;",
        {"job": job_id},
    )
    return rows[0] if rows else None


def test_an_import_is_queued_as_a_command_naming_its_job(queue_app, tmp_path):
    """A queued import answers 202 and leaves one ``new`` command row.

    A submission rejected by the command's input model instead failed the job
    with ``queue_failed`` and answered 503.
    """
    seed = dbsupport.seed_notebooks_and_sources()
    _prepare(tmp_path)

    response = _post_import(queue_app, seed["notebook_a"])

    assert response.status_code == 202, response.text
    queued = response.json()
    assert queued["status"] == "queued"
    assert queued["command_id"]
    command = _queued_command(str(queued["job_id"]))
    assert command is not None, "the import job was not queued"
    assert command["status"] == "new"
    assert command["args"] == {"job_id": queued["job_id"]}
    assert queued["command_id"] == str(command["id"])


def test_the_worker_parses_the_queued_arguments(queue_app, tmp_path):
    """The worker's own parse of the queued row accepts the job id.

    The row is executed as the worker executes it, with the import itself
    replaced, so an input model the worker cannot build fails here instead of
    in production.
    """
    from surreal_commands import CommandService

    seed = dbsupport.seed_notebooks_and_sources()
    _prepare(tmp_path)
    queued = _post_import(queue_app, seed["notebook_a"]).json()

    seen: dict[str, Any] = {}

    async def record(job_id: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        seen["job_id"] = job_id
        return {"status": "succeeded"}

    with patch.object(importer, "run_import", new=record):
        asyncio.run(
            CommandService().execute_command(
                str(queued["command_id"]),
                "open_notebook.ontology_import",
                {"job_id": queued["job_id"]},
            )
        )
    assert seen.get("job_id") == queued["job_id"]
