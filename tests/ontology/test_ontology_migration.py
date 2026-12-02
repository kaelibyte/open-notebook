"""Migrations 29 to 33 add the ontology schema without touching existing data.

All five migrations are additive: an existing notebook database must keep
every notebook, source and reference across an up/down cycle, and the ontology
tables must disappear cleanly on the way down so the same database can be
migrated again. Each step is checked on its own, so a rollback of the
applicability step leaves the review tables from step 31 in place, a rollback
of the review step leaves the import tables from step 30 in place, and a
rollback of that step leaves the ontology schema from step 29 in place.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from open_notebook.database.async_migrate import AsyncMigrationManager
from open_notebook.ontology.models import ALL_TABLES
from tests.ontology import dbsupport

pytestmark = pytest.mark.usefixtures("surreal")

MIGRATIONS = Path(__file__).resolve().parents[2] / "open_notebook/database/migrations"


async def _migrate_up() -> None:
    await AsyncMigrationManager().run_migration_up()


async def _migrate_down() -> None:
    # The manager only runs whole up-migrations; one down step is the
    # runner's ``run_one_down``.
    await AsyncMigrationManager().runner.run_one_down()


async def _version() -> int:
    return await AsyncMigrationManager().get_current_version()


async def _tables() -> set[str]:
    from open_notebook.database.repository import repo_query

    rows = await repo_query("INFO FOR DB;")
    tables = rows.get("tables") if isinstance(rows, dict) else None
    if isinstance(tables, dict):
        return set(tables)
    return set()


def test_migration_adds_and_removes_the_ontology_schema() -> None:
    dbsupport.migrate()
    dbsupport.seed_notebooks_and_sources()
    assert dbsupport.run(_version()) == 33

    # A rollback of the applicability step keeps every review table and the
    # gap placements the matrix rows live beside.
    dbsupport.run(_migrate_down())
    assert dbsupport.run(_version()) == 32
    assert "ontology_retrieval_run" not in dbsupport.run(_tables())
    dbsupport.run(_migrate_down())
    assert dbsupport.run(_version()) == 31
    assert "ontology_gap_status" in dbsupport.run(_tables())

    tables = dbsupport.run(_tables())
    assert "ontology_import_job" in tables
    assert "ontology_snapshot_review" in tables
    import_sql = (MIGRATIONS / "30.surrealql").read_text().lower()
    assert "ontology_import_job" in import_sql
    assert "schemafull" in import_sql and "permissions none" in import_sql
    # A rollback of the review step removes its own tables only: the import
    # and snapshot schemas stay.
    dbsupport.run(_migrate_down())
    assert dbsupport.run(_version()) == 30
    tables = dbsupport.run(_tables())
    for table in (
        "ontology_snapshot_review",
        "ontology_snapshot_publication",
        "ontology_snapshot_supersession",
        "ontology_verification_bundle",
        "ontology_gap_status",
    ):
        assert table not in tables, table
    assert "ontology_import_job" in tables and "ontology_snapshot" in tables
    # A rollback of the import step removes its table only.
    dbsupport.run(_migrate_down())
    assert dbsupport.run(_version()) == 29
    assert "ontology_import_job" not in dbsupport.run(_tables())
    assert "ontology_snapshot" in dbsupport.run(_tables())
    dbsupport.run(_migrate_up())
    dbsupport.run(_migrate_up())
    dbsupport.run(_migrate_up())
    dbsupport.run(_migrate_up())
    assert dbsupport.run(_version()) == 33

    tables = dbsupport.run(_tables())
    ontology_tables = [table for table in ALL_TABLES if table.startswith("ontology_")]
    assert ontology_tables
    for table in ontology_tables:
        assert table in tables, table

    # Every ontology schema is declared: a schemafull table rejects unknown
    # fields, and a private table denies record access to client sessions.
    sql = (MIGRATIONS / "29.surrealql").read_text().lower()
    defined = [line for line in sql.splitlines() if line.startswith("define table")]
    assert defined
    assert all("schemafull" in line for line in defined)
    assert all("permissions none" in line for line in defined)
    run_sql = (MIGRATIONS / "33.surrealql").read_text().lower()
    run_table = [
        line
        for line in run_sql.splitlines()
        if line.startswith("define table") and "ontology_retrieval_run" in line
    ]
    assert run_table
    assert all("schemafull" in line for line in run_table)
    assert all("permissions none" in line for line in run_table)

    for _ in range(5):
        dbsupport.run(_migrate_down())
    assert dbsupport.run(_version()) == 28
    tables = dbsupport.run(_tables())
    for table in ontology_tables:
        assert table not in tables, table

    # The pre-existing data survives the rollback untouched.
    assert _count("notebook") == 2
    assert _count("source") == 2
    assert _count("reference") == 2

    # Migrating again restores the schema in the same database.
    for _ in range(5):
        dbsupport.run(_migrate_up())
    assert dbsupport.run(_version()) == 33
    assert "ontology_retrieval_run" in dbsupport.run(_tables())
    tables = dbsupport.run(_tables())
    for table in ontology_tables:
        assert table in tables, table


def _count(table: str) -> int:
    rows = dbsupport.query(f"SELECT count() AS count FROM {table} GROUP ALL;")
    if not rows:
        return 0
    return int(rows[0]["count"]) if isinstance(rows, list) else int(rows["count"])
