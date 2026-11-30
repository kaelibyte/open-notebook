"""Helpers for exercising the ontology repository against a real database.

Tests are synchronous: each step talks to SurrealDB in its own event loop, as
the API and worker processes do, so nothing here relies on a shared loop or on
in-process state that would hide a committed-versus-staged mistake.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, TypeVar

from open_notebook.database.repository import repo_query

T = TypeVar("T")


def run(coroutine: Awaitable[T]) -> T:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


async def _migrate() -> None:
    from open_notebook.database.async_migrate import AsyncMigrationManager

    await AsyncMigrationManager().run_migration_up()


def migrate() -> None:
    run(_migrate())


async def _query(statement: str, variables: dict[str, Any] | None = None) -> Any:
    return await repo_query(statement, variables or {})


def query(statement: str, variables: dict[str, Any] | None = None) -> Any:
    return run(_query(statement, variables))


async def _create_seed() -> dict[str, str]:
    from open_notebook.domain.notebook import Notebook, Source

    notebook_a = Notebook(name="Notebook A", description="n")
    await notebook_a.save()
    notebook_b = Notebook(name="Notebook B", description="n")
    await notebook_b.save()
    source = Source(title="Coolant hose spec", full_text="Clause 4.2")
    await source.save()
    await source.add_to_notebook(notebook_a.id)
    source_b = Source(title="Other source", full_text="Clause 1.1")
    await source_b.save()
    await source_b.add_to_notebook(notebook_b.id)
    return {
        "notebook_a": str(notebook_a.id),
        "notebook_b": str(notebook_b.id),
        "source_a": str(source.id),
        "source_b": str(source_b.id),
    }


def seed_notebooks_and_sources() -> dict[str, str]:
    return run(_create_seed())


async def _add_source_to_notebook(source_id: str, notebook_id: str) -> None:
    from open_notebook.domain.notebook import Source

    source = await Source.get(source_id)
    await source.add_to_notebook(notebook_id)


def add_source_to_notebook(source_id: str, notebook_id: str) -> None:
    run(_add_source_to_notebook(source_id, notebook_id))


async def _unlink_source(source_id: str, notebook_id: str) -> None:
    from open_notebook.database.repository import ensure_record_id, repo_query

    # Delete by the edge record's id: neither a two-term filter nor a bound
    # record is reliable in a DELETE on this build.
    edges = await repo_query("SELECT * FROM reference;")
    edges = edges if isinstance(edges, list) else [edges]
    for edge in edges:
        if str(edge.get("in")) == source_id and str(edge.get("out")) == notebook_id:
            table, _, identifier = str(edge["id"]).partition(":")
            await repo_query(
                f"DELETE {table}:{identifier.strip(chr(0x27E8) + chr(0x27E9))};"
            )


def unlink_source(source_id: str, notebook_id: str) -> None:
    run(_unlink_source(source_id, notebook_id))


async def _delete_source(source_id: str) -> None:
    from open_notebook.domain.notebook import Source

    source = await Source.get(source_id)
    await source.delete()


def delete_source(source_id: str) -> None:
    run(_delete_source(source_id))


def with_loop(coro_factory: Callable[[], Awaitable[T]]) -> T:
    return asyncio.run(coro_factory())
