"""Tests for the recovery drills.

What has to hold before a full rollout: a backup of everything together
verifies after a copy, and names what is missing; the encryption key is
recorded apart from the backup and never copied into it; turning the feature
off is a configuration change, not a migration; a snapshot rollback publishes
rather than deletes; and the destructive migration drill refuses a live target.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from open_notebook.ontology import recovery


def _layout(root: Path, *, with_database: bool = True) -> dict[str, Path]:
    paths = {
        "import_root": root / "import-root",
        "data_volume": root / "data",
        "verifier_assets": root / "verifier",
        "database": root / "database",
        "configuration": root / "config",
    }
    for name in ("import_root", "data_volume", "verifier_assets", "configuration"):
        paths[name].mkdir(parents=True, exist_ok=True)
    (paths["import_root"] / "coolant-hose.pdf").write_text("%PDF-1.4 hose")
    (paths["import_root"] / "manifest.json").write_text('{"items": []}')
    (paths["data_volume"] / "uploads").mkdir()
    (paths["data_volume"] / "uploads" / "upload.txt").write_text("upload")
    (paths["data_volume"] / "sqlite-db").mkdir()
    (paths["data_volume"] / "sqlite-db" / "checkpoints.sqlite").write_text("db")
    (paths["verifier_assets"] / "open-ontologies").write_text("binary")
    (paths["verifier_assets"] / "verifier.lock").write_text("{}")
    (paths["configuration"] / ".env").write_text("OPEN_NOTEBOOK_PASSWORD=x\n")
    if with_database:
        paths["database"].mkdir(parents=True, exist_ok=True)
        (paths["database"] / "export.jsonl").write_text('{"id": "notebook:1"}\n')
    return paths


def _components(
    paths: dict[str, Path], key: Path | None = None
) -> list[recovery.Component]:
    components = recovery.build_components(
        import_root=paths["import_root"],
        data_volume=paths["data_volume"],
        configuration=[paths["configuration"] / ".env"],
        verifier_assets=paths["verifier_assets"],
        encryption_key_path=key,
    )
    database = next(
        component for component in components if component.name == "database"
    )
    database.path = paths["database"]
    return components


def test_a_complete_backup_covers_every_component(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    result = recovery.write_backup(tmp_path / "backup", _components(paths))
    assert result.problems == []
    names = {entry["name"] for entry in result.manifest["components"]}
    for component in recovery.REQUIRED_COMPONENTS:
        assert component in names
    status = recovery.backup_status(tmp_path / "backup")
    assert status["ok"] is True
    assert status["member_count"] == 8


def test_a_copied_backup_verifies(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    recovery.write_backup(tmp_path / "backup", _components(paths))
    import shutil

    shutil.copytree(tmp_path / "backup", tmp_path / "restored")
    assert recovery.verify_backup(tmp_path / "restored") == []


def test_a_damaged_member_is_named_once(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    recovery.write_backup(tmp_path / "backup", _components(paths))
    target = tmp_path / "backup" / "import_root" / "coolant-hose.pdf"
    target.write_text("%PDF-1.4 tampered")
    problems = recovery.verify_backup(tmp_path / "backup")
    assert len(problems) == 1
    assert "import_root/coolant-hose.pdf" in problems[0]


def test_a_missing_member_is_detected(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    recovery.write_backup(tmp_path / "backup", _components(paths))
    (tmp_path / "backup" / "verifier_assets" / "open-ontologies").unlink()
    problems = recovery.verify_backup(tmp_path / "backup")
    assert any("missing" in problem for problem in problems)


def test_the_encryption_key_is_recorded_but_never_copied(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    key = tmp_path / "secrets" / "encryption_key"
    key.parent.mkdir()
    key.write_text("the-encryption-key")
    result = recovery.write_backup(tmp_path / "backup", _components(paths, key))
    assert result.problems == []
    entries = {entry["name"]: entry for entry in result.manifest["components"]}
    assert entries["encryption_key"]["kind"] == recovery.KIND_REFERENCE
    assert entries["encryption_key"]["present"] is True
    assert "sha256" in entries["encryption_key"]
    # The key's bytes are nowhere under the backup directory.
    for path in (tmp_path / "backup").rglob("*"):
        if path.is_file():
            assert b"the-encryption-key" not in path.read_bytes()
    assert recovery.verify_backup(tmp_path / "backup") == []


def test_a_changed_key_is_reported(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    key = tmp_path / "encryption_key"
    key.write_text("first")
    recovery.write_backup(tmp_path / "backup", _components(paths, key))
    key.write_text("rotated")
    problems = recovery.verify_backup(tmp_path / "backup")
    assert any("reference changed" in problem for problem in problems)


def test_a_missing_database_dump_is_a_problem(tmp_path: Path) -> None:
    paths = _layout(tmp_path, with_database=False)
    result = recovery.write_backup(tmp_path / "backup", _components(paths))
    assert any("database" in problem for problem in result.problems)
    assert not result.ok


def test_a_second_backup_never_overwrites_one(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    recovery.write_backup(tmp_path / "backup", _components(paths))
    with pytest.raises(recovery.RecoveryError):
        recovery.write_backup(tmp_path / "backup", _components(paths))


def test_the_manifest_is_tamper_evident(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    recovery.write_backup(tmp_path / "backup", _components(paths))
    manifest_path = tmp_path / "backup" / "backup.json"
    import json

    manifest = json.loads(manifest_path.read_text())
    manifest["member_count"] = 99
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    with pytest.raises(recovery.RecoveryError, match="modified"):
        recovery.read_backup(tmp_path / "backup")


def test_feature_disable_drops_nothing() -> None:
    plan = recovery.feature_disable_plan()
    assert plan["drops_data"] is False
    assert plan["migration"] is None
    assert plan["reversible"] is True
    assert any(
        "OPEN_NOTEBOOK_ONTOLOGY_ENABLED=0" in step["action"] for step in plan["steps"]
    )


def test_a_rollback_stages_reviews_and_publishes_a_new_snapshot() -> None:
    """The plan must be one the publish guard actually accepts.

    ``publish_snapshot`` requires ``_snapshot_is_staged``, so re-publishing an
    earlier snapshot is impossible. The plan has to stage a new snapshot from
    the earlier one's records, review it, and publish that.
    """
    plan = recovery.snapshot_rollback_plan(
        corpus_id="ontology_corpus:1",
        current_active="snapshot:new",
        target="snapshot:old",
    )
    assert plan["destructive"] is False
    assert plan["target"] == "snapshot:old"
    actions = [step["action"] for step in plan["steps"]]
    assert any("stage a new snapshot" in action for action in actions)
    assert any("reviews" in action for action in actions)
    assert any("publish" in action.lower() for action in actions)
    # It must never tell an operator to re-publish the old snapshot.
    assert not any("re-publish" in step["action"].lower() for step in plan["steps"])
    assert "never re-publishes" in plan["note"]
    assert any("never deletes" in plan["note"] for step in [plan])


def test_a_migration_drill_refuses_the_live_database() -> None:
    ok, reason = recovery.disposable_target(
        settings_url="ws://127.0.0.1:8000/rpc", live_url="ws://127.0.0.1:8000/rpc"
    )
    assert ok is False
    assert reason is not None and "live" in reason


def test_a_migration_drill_accepts_a_disposable_copy() -> None:
    ok, reason = recovery.disposable_target(
        settings_url="ws://127.0.0.1:18001/rpc", live_url="ws://127.0.0.1:8000/rpc"
    )
    assert ok is True
    assert reason is None


def test_a_migration_drill_needs_a_target() -> None:
    ok, _reason = recovery.disposable_target(settings_url=None, live_url=None)
    assert ok is False


def test_a_missing_configuration_component_is_always_required(tmp_path: Path) -> None:
    """An empty configuration list still yields a required, failing entry."""
    components = recovery.build_components(
        import_root=None,
        data_volume=None,
        configuration=[],
        verifier_assets=None,
    )
    names = [component.name for component in components]
    assert "configuration" in names
    configuration = next(c for c in components if c.name == "configuration")
    assert configuration.required is True
    assert configuration.path is None


def test_a_backup_never_loses_the_executable_bit(tmp_path: Path) -> None:
    """A restored verifier must still be executable."""
    import stat

    paths = _layout(tmp_path)
    verifier = paths["verifier_assets"] / "open-ontologies"
    verifier.chmod(0o755)
    recovery.write_backup(tmp_path / "backup", _components(paths))
    restored = tmp_path / "backup" / "verifier_assets" / "open-ontologies"
    assert restored.stat().st_mode & stat.S_IXUSR


def test_a_skipped_symlink_makes_the_backup_incomplete(tmp_path: Path) -> None:
    """A link inside the collection is named, not quietly left out.

    The manifest accepts a symlink whose target stays inside the import root,
    so a backup that omitted it would restore without a file the corpus needs.
    """
    paths = _layout(tmp_path)
    target = paths["import_root"] / "real.pdf"
    target.write_text("%PDF-1.4 real")
    (paths["import_root"] / "linked.pdf").symlink_to(target)
    result = recovery.write_backup(tmp_path / "backup", _components(paths))
    assert not result.ok
    assert any("symbolic link" in problem for problem in result.problems)
    entry = next(
        item for item in result.manifest["components"] if item["name"] == "import_root"
    )
    assert entry["skipped_symlinks"] == ["linked.pdf"]


def test_two_configuration_files_with_one_name_are_refused(tmp_path: Path) -> None:
    """Both would write ``configuration/.env``; the second must not win silently."""
    paths = _layout(tmp_path, with_database=True)
    api = tmp_path / "api-env" / ".env"
    worker = tmp_path / "worker-env" / ".env"
    api.parent.mkdir()
    worker.parent.mkdir()
    api.write_text("SERVICE=api\n")
    worker.write_text("SERVICE=worker\n")
    components = recovery.build_components(
        import_root=paths["import_root"],
        data_volume=paths["data_volume"],
        configuration=[api, worker],
        verifier_assets=paths["verifier_assets"],
    )
    result = recovery.write_backup(tmp_path / "backup", components)
    assert not result.ok
    assert any("already backed up as configuration/.env" in p for p in result.problems)


def test_inline_secrets_never_reach_the_backup(tmp_path: Path) -> None:
    """A .env may inline the encryption key; the backup must not carry it.

    The runbook recommends backing up the deployment's .env, and a deployment
    can put ``OPEN_NOTEBOOK_ENCRYPTION_KEY`` and passwords straight into it.
    Copying it verbatim would put the key beside the database dump, which the
    whole separate-key design exists to prevent.
    """
    paths = _layout(tmp_path)
    env = paths["configuration"] / ".env"
    env.write_text(
        "APP_MODE=protected\n"
        "OPEN_NOTEBOOK_ENCRYPTION_KEY=super-secret-key\n"
        "SURREAL_PASS=hunter2\n"
    )
    result = recovery.write_backup(
        tmp_path / "backup",
        _components(paths),
    )
    assert result.ok
    for path in (tmp_path / "backup").rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        assert b"super-secret-key" not in data, path
        assert b"hunter2" not in data, path
    restored = (tmp_path / "backup" / "configuration" / ".env").read_text()
    assert "OPEN_NOTEBOOK_ENCRYPTION_KEY=«redacted»" in restored
    assert "APP_MODE=protected" in restored
    entry = next(
        item
        for item in result.manifest["components"]
        if item["name"] == "configuration"
    )
    assert entry["redacted"] == ["OPEN_NOTEBOOK_ENCRYPTION_KEY", "SURREAL_PASS"]


def test_loopback_aliases_count_as_the_live_database() -> None:
    """``localhost`` and ``127.0.0.1`` reach the same server.

    A string comparison let ``ws://127.0.0.1:8000/rpc`` pass the guard while
    the live deployment sat on ``ws://localhost:8000/rpc``, and the drill then
    ran a destructive round trip against it.
    """
    ok, reason = recovery.disposable_target(
        settings_url="ws://127.0.0.1:8000/rpc", live_url="ws://localhost:8000/rpc"
    )
    assert ok is False
    assert reason is not None
    # A different port is a different database.
    ok, _ = recovery.disposable_target(
        settings_url="ws://127.0.0.1:18001/rpc", live_url="ws://localhost:8000/rpc"
    )
    assert ok is True


def test_a_live_sqlite_store_is_snapshotted_consistently(tmp_path: Path) -> None:
    """The checkpoint store is copied through SQLite, not file by file.

    Copying a database and its WAL separately can read the main file before a
    checkpoint and the journal after it, leaving a restored store with no
    tables while every digest matches.
    """
    import sqlite3

    paths = _layout(tmp_path)
    store = paths["data_volume"] / "sqlite-db" / "checkpoints.sqlite"
    # The fixture writes a placeholder there; replace it with a real database.
    store.unlink()
    writer = sqlite3.connect(store)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("CREATE TABLE checkpoint(id TEXT)")
    writer.execute("INSERT INTO checkpoint VALUES ('c1')")
    writer.commit()
    try:
        result = recovery.write_backup(tmp_path / "backup", _components(paths))
        assert result.ok
        restored = (
            tmp_path / "backup" / "data_volume" / "sqlite-db" / "checkpoints.sqlite"
        )
        reader = sqlite3.connect(restored)
        try:
            assert reader.execute("SELECT count(*) FROM checkpoint").fetchone() == (1,)
        finally:
            reader.close()
        # No sidecar was backed up as a separate member.
        names = [member["relative"] for member in result.manifest["members"]]
        assert not any(name.endswith(("-wal", "-shm", "-journal")) for name in names)
        assert recovery.verify_backup(tmp_path / "backup") == []
    finally:
        writer.close()


def test_the_sqlite_snapshot_is_a_verified_member(tmp_path: Path) -> None:
    """The checkpoint store must be digested like any other member.

    Recording it as nothing meant the restored store could be removed or
    corrupted and verification still passed, leaving chat history unprotected.
    """
    import sqlite3

    paths = _layout(tmp_path)
    store = paths["data_volume"] / "sqlite-db" / "checkpoints.sqlite"
    store.unlink()
    writer = sqlite3.connect(store)
    writer.execute("CREATE TABLE checkpoint(id TEXT)")
    writer.execute("INSERT INTO checkpoint VALUES ('c1')")
    writer.commit()
    writer.close()

    result = recovery.write_backup(tmp_path / "backup", _components(paths))
    assert result.ok
    names = [member["relative"] for member in result.manifest["members"]]
    assert "data_volume/sqlite-db/checkpoints.sqlite" in names
    assert recovery.verify_backup(tmp_path / "backup") == []

    (tmp_path / "backup" / "data_volume" / "sqlite-db" / "checkpoints.sqlite").unlink()
    problems = recovery.verify_backup(tmp_path / "backup")
    assert any("checkpoints.sqlite" in problem for problem in problems)


def test_an_ordinary_file_ending_in_journal_is_kept(tmp_path: Path) -> None:
    """Only real SQLite sidecars are skipped, not any matching filename."""
    paths = _layout(tmp_path)
    collected = paths["import_root"] / "maintenance-journal"
    collected.write_text("an ordinary engineering document")
    result = recovery.write_backup(tmp_path / "backup", _components(paths))
    assert result.ok
    names = [member["relative"] for member in result.manifest["members"]]
    assert "import_root/maintenance-journal" in names
    assert (
        tmp_path / "backup" / "import_root" / "maintenance-journal"
    ).read_text() == "an ordinary engineering document"


def test_the_migration_drill_reapplies_only_the_step_it_removed() -> None:
    """``run_migration_up`` would upgrade an older restored copy wholesale."""
    import asyncio
    import inspect

    source = inspect.getsource(recovery.migration_round_trip)
    assert "run_one_up()" in source
    assert "run_migration_up()" not in source
    assert asyncio.iscoroutinefunction(recovery.migration_round_trip)


def test_an_unreadable_directory_makes_the_backup_incomplete(tmp_path: Path) -> None:
    """``os.walk`` skips a directory it cannot read; the backup must say so.

    A data volume can hold directories owned by another container user, and a
    backup that silently omitted one would verify clean while missing part of
    the collection.
    """
    import os
    import stat as stat_module

    if os.geteuid() == 0:
        import pytest

        pytest.skip("root can read any directory")

    paths = _layout(tmp_path)
    locked = paths["import_root"] / "locked"
    locked.mkdir()
    (locked / "hidden.pdf").write_text("%PDF-1.4 hidden")
    locked.chmod(0o000)
    try:
        result = recovery.write_backup(tmp_path / "backup", _components(paths))
    finally:
        locked.chmod(0o755)
    assert not result.ok
    assert any("could not be read" in problem for problem in result.problems)
    entry = next(
        item for item in result.manifest["components"] if item["name"] == "import_root"
    )
    assert entry["unreadable"]
    assert stat_module.S_ISDIR(locked.stat().st_mode)


def test_verification_rejects_a_backup_that_recorded_an_omission(
    tmp_path: Path,
) -> None:
    """A backup creation knows what it left out; verification must agree."""
    paths = _layout(tmp_path)
    (paths["import_root"] / "linked.pdf").symlink_to(
        paths["import_root"] / "a-real.pdf"
    )
    (paths["import_root"] / "a-real.pdf").write_text("%PDF-1.4 real")
    result = recovery.write_backup(tmp_path / "backup", _components(paths))
    assert not result.ok
    problems = recovery.verify_backup(tmp_path / "backup")
    assert any("skipped symlink" in problem for problem in problems)


def test_a_directory_symlink_is_reported_as_an_omission(tmp_path: Path) -> None:
    """``os.walk`` hides a directory link in ``directories``; it must still count."""
    paths = _layout(tmp_path)
    real = paths["import_root"] / "real"
    real.mkdir()
    (real / "a.pdf").write_text("%PDF-1.4 a")
    (paths["import_root"] / "linked").symlink_to(real, target_is_directory=True)
    result = recovery.write_backup(tmp_path / "backup", _components(paths))
    assert not result.ok
    assert any("symbolic link" in problem for problem in result.problems)
    entry = next(
        item for item in result.manifest["components"] if item["name"] == "import_root"
    )
    assert entry["skipped_symlinks"] == ["linked"]
    problems = recovery.verify_backup(tmp_path / "backup")
    assert any("skipped symlink (linked)" in problem for problem in problems)


def test_a_rollback_without_a_target_is_unsupported() -> None:
    """Nothing clears a corpus' active pointer, so a plan must name a target."""
    plan = recovery.snapshot_rollback_plan(
        corpus_id="ontology_corpus:1", current_active="snapshot:new", target=None
    )
    assert plan["supported"] is False
    assert plan["steps"] == []
    assert "no supported operation" in plan["reason"]


def test_a_rollback_with_a_target_is_supported() -> None:
    plan = recovery.snapshot_rollback_plan(
        corpus_id="c", current_active="snapshot:new", target="snapshot:old"
    )
    assert plan["supported"] is True
    assert plan["steps"]
