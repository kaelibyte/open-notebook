"""Recovery rehearsal for a protected ontology deployment (#25, step 9/9).

Issue #25 asks an operator to prove, before the full corpus is rolled out, that
the deployment can be recovered: that a backup of everything together restores,
that turning the feature off is a *setting* rather than a migration, that the
active snapshot can be rolled back, and that a destructive schema down/up round
trip leaves the evidence it did not touch alone.

Two properties drive the design:

* **Everything that must restore together is listed together.** The database,
  the import collection (the only copy of the originals), the application data
  volume, the configuration, and the verifier assets are described in one
  manifest, with a digest per member. The encryption key and the secret files
  are recorded by digest only and are *not* part of the default backup: the key
  is kept separately from the backup, on purpose.
* **A rehearsal is read-only against production.** Every drill here either runs
  against a path the caller names, or takes its destructive step against a
  copy. The migration rehearsal refuses to run against the live deployment
  unless the caller explicitly points it at a disposable database URL.

Nothing here is imported by the API, the worker, or a request handler: all of
it is operator tooling, invoked from ``scripts/ontology/``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology.models import canonical_json

#: ``format`` of a backup manifest.
BACKUP_FORMAT = "racn-ontology-backup/1"

#: Every component a complete backup covers. ``secrets`` is listed so its
#: absence is deliberate and visible, never an oversight.
REQUIRED_COMPONENTS: tuple[str, ...] = (
    "database",
    "import_root",
    "data_volume",
    "configuration",
    "verifier_assets",
)
SEPARATE_COMPONENTS: tuple[str, ...] = ("encryption_key", "secret_files")

#: Component kinds. A ``tree`` is copied member by member; a ``file`` is one
#: document; a ``reference`` is recorded by digest and never copied.
KIND_TREE = "tree"
KIND_FILE = "file"
KIND_REFERENCE = "reference"

_MANIFEST_VERSION = 1


class RecoveryError(InvalidInputError):
    """A drill could not be prepared or its result is not trustworthy."""


#: A configuration key whose value is a secret. Matched case-insensitively on
#: the name, so ``OPEN_NOTEBOOK_ENCRYPTION_KEY``, ``SURREAL_PASS`` and a
#: provider API key are all redacted without naming each one.
_SECRET_KEY = re.compile(
    r"(PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ENCRYPTION_KEY|PRIVATE_KEY|"
    r"CREDENTIAL|_PASS\b)",
    re.IGNORECASE,
)

#: What replaces a secret value. It is not a digest: a backup is not the place
#: to prove a secret was unchanged, and a digest of a password is still an
#: offline guess target.
REDACTION = "«redacted»"


def _redacted_configuration(data: bytes) -> tuple[bytes, list[str]]:
    """Replace the value of every secret-looking key, reporting which keys.

    Only ``KEY=value`` and ``KEY: value`` lines are touched, so a file that is
    not a configuration document at all is copied unchanged. The original bytes
    stay on the deployment; the backup keeps the key names, which is what a
    restore needs to reproduce the layout.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data, []
    redacted: list[str] = []
    lines: list[str] = []
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            lines.append(line)
            continue
        key, _sep, value = line.partition("=")
        name = key.strip().lstrip("export ").strip()
        if name and _SECRET_KEY.search(name) and value.strip():
            lines.append(
                f"{key}={REDACTION}\n" if line.endswith("\n") else f"{key}={REDACTION}"
            )
            redacted.append(name)
        else:
            lines.append(line)
    return "".join(lines).encode("utf-8"), redacted


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class Component:
    """One thing a backup covers."""

    name: str
    kind: str
    path: Path | None = None
    required: bool = True
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "path": str(self.path) if self.path else None,
            "required": self.required,
            "note": self.note,
        }


@dataclass
class BackupMember:
    relative: str
    sha256: str
    size: int

    def as_dict(self) -> dict[str, Any]:
        return {"relative": self.relative, "sha256": self.sha256, "size": self.size}


@dataclass
class BackupResult:
    directory: Path
    manifest: dict[str, Any]
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict[str, Any]:
        return {
            "directory": str(self.directory),
            "manifest": self.manifest,
            "problems": list(self.problems),
            "ok": self.ok,
        }


def _walk_tree(root: Path) -> Iterable[tuple[str, Path]]:
    """Every regular file under ``root``, as (relative POSIX path, path)."""
    return _walk_tree_reporting(root)[0]


def _walk_tree_reporting(
    root: Path,
) -> tuple[list[tuple[str, Path]], list[str]]:
    """The regular files under ``root``, and the links the walk refused.

    A manifest may name a symlink whose target stays inside the import root,
    and ``manifest.resolve_inside`` accepts it. The walker does not copy links,
    so returning them separately is what lets ``write_backup`` report the
    component as incomplete instead of silently leaving the file out.
    """
    files: list[tuple[str, Path]] = []
    skipped: list[str] = []
    unreadable: list[str] = []

    def _on_error(error: OSError) -> None:
        # ``os.walk`` skips a directory it cannot read without saying so, which
        # would leave part of the collection out of the backup silently. A
        # volume holding directories owned by another container user hits this.
        unreadable.append(str(getattr(error, "filename", "") or error))

    for current, directories, names in os.walk(
        root, followlinks=False, onerror=_on_error
    ):
        # ``os.walk`` lists a directory symlink under ``directories`` and does
        # not descend into it, so it would otherwise be skipped without a
        # trace. Each one is reported like a file symlink, then pruned.
        kept: list[str] = []
        for name in sorted(directories):
            entry = Path(current) / name
            if _is_symlink(entry):
                skipped.append(entry.relative_to(root).as_posix())
                continue
            kept.append(name)
        directories[:] = kept
        for name in sorted(names):
            path = Path(current) / name
            owner = _sqlite_owner(path)
            if owner is not None and _is_sqlite_database(owner):
                # Owned by a SQLite database that is backed up through the
                # backup API; that snapshot already holds their committed
                # contents. A ``-journal`` file whose owner is not a SQLite
                # database is an ordinary file and is copied like any other.
                continue
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                # A symlink is copied as its target by the operator's tool of
                # choice; here it is refused so a backup can never silently
                # follow a link out of the collection. It is not omitted
                # quietly: the caller reports it.
                skipped.append(path.relative_to(root).as_posix())
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            files.append((path.relative_to(root).as_posix(), path))
    skipped.extend(f"unreadable:{entry}" for entry in unreadable)
    return files, skipped


#: SQLite sidecar suffixes, longest first so ``-shm``/``-wal`` are not parsed
#: as part of the database name.
_SQLITE_SUFFIXES = ("-journal", "-shm", "-wal")


def _is_symlink(path: Path) -> bool:
    try:
        return stat.S_ISLNK(path.lstat().st_mode)
    except OSError:
        return False


def _sqlite_owner(path: Path) -> Path | None:
    """The SQLite database a sidecar belongs to, or ``None`` for any file.

    Only the suffix is consulted here; the caller decides by looking at the
    owner's contents, so a source file that merely ends in ``-journal`` is
    never mistaken for a sidecar.
    """
    for suffix in _SQLITE_SUFFIXES:
        if path.name.endswith(suffix) and len(path.name) > len(suffix):
            return path.with_name(path.name[: -len(suffix)])
    return None


def _is_sqlite_database(path: Path) -> bool:
    """True when the file is a SQLite database (its header names one)."""
    try:
        with path.open("rb") as handle:
            return handle.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _copy_sqlite_snapshot(source: Path, destination: Path) -> None:
    """Copy a SQLite database through its backup API, consistently."""
    import sqlite3

    reader = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        writer = sqlite3.connect(destination)
        try:
            reader.backup(writer)
        finally:
            writer.close()
    finally:
        reader.close()


def _copy_tree(source: Path, destination: Path) -> tuple[list[BackupMember], list[str]]:
    members: list[BackupMember] = []
    skipped: list[str] = []
    destination.mkdir(parents=True, exist_ok=True)
    walked, skipped = _walk_tree_reporting(source)
    for relative, path in walked:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if _is_sqlite_database(path):
            # The chat graphs keep a live SqliteSaver database in this volume.
            # Copying a database and its journal files one at a time can read
            # the main file before a checkpoint and the journal after it, so
            # the restored store is unusable even though every digest matches.
            # SQLite's own backup API takes a consistent snapshot instead.
            _copy_sqlite_snapshot(path, target)
        else:
            shutil.copyfile(path, target)
        # A restored verifier that lost its executable bit is not a usable
        # verifier, and the deployment mounts it as an executable. Permission
        # bits are not part of a digest, so they are preserved explicitly.
        shutil.copymode(path, target)
        members.append(
            BackupMember(
                relative=relative,
                sha256=_sha256_file(target),
                size=target.stat().st_size,
            )
        )
    return members, skipped


def build_components(
    *,
    import_root: Path | None,
    data_volume: Path | None,
    configuration: Sequence[Path],
    verifier_assets: Path | None,
    encryption_key_path: Path | None = None,
    secret_paths: Sequence[Path] = (),
) -> list[Component]:
    """The component list for the protected deployment.

    The import collection, the data volume, the database dump, the
    configuration files and the verifier assets are copied. The encryption key
    and every secret file are recorded by digest only, so an operator can prove
    they were present and unchanged without the backup ever being able to
    decrypt the database.
    """
    components = [
        Component(
            "import_root",
            KIND_TREE,
            import_root,
            required=True,
            note="the only copy of the imported originals",
        ),
        Component(
            "data_volume",
            KIND_TREE,
            data_volume,
            required=True,
            note="uploads, checkpoints, podcasts and verifier scratch",
        ),
        Component(
            "database",
            KIND_TREE,
            None,
            required=True,
            note="dumped by scripts/ontology/backup.py before this runs",
        ),
        Component(
            "verifier_assets",
            KIND_TREE,
            verifier_assets,
            required=True,
            note="the pinned Open Ontologies executables and their lock",
        ),
    ]
    if not configuration:
        # Configuration is a required component. An empty list must still
        # produce it, as a required entry with no source, so ``write_backup``
        # and ``verify_backup`` both report it missing instead of the backup
        # silently covering four of five components.
        components.append(Component("configuration", KIND_FILE, None, required=True))
    for path in configuration:
        components.append(Component("configuration", KIND_FILE, path, required=True))
    if encryption_key_path is not None:
        components.append(
            Component(
                "encryption_key",
                KIND_REFERENCE,
                encryption_key_path,
                required=True,
                note="kept apart from the backup on purpose",
            )
        )
    for path in secret_paths:
        components.append(Component("secret_files", KIND_REFERENCE, path))
    return components


def write_backup(
    directory: Path,
    components: Sequence[Component],
    *,
    deployment: Mapping[str, Any] | None = None,
) -> BackupResult:
    """Copy every copyable component and write one manifest over all of them.

    A component of kind ``tree`` is copied, a ``file`` is copied, and a
    ``reference`` is digested in place. A required component that is missing is
    a problem, and the backup is written anyway so the operator can see exactly
    what was missing.
    """
    if directory.exists() and any(directory.iterdir()):
        raise RecoveryError(f"backup directory is not empty: {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    entries: list[dict[str, Any]] = []
    members: list[BackupMember] = []
    # Which member names each component has already claimed, so a colliding
    # basename is reported instead of silently overwriting a member.
    copied_names: dict[str, set[str]] = {}

    for component in components:
        entry: dict[str, Any] = component.as_dict()
        if component.kind == KIND_REFERENCE:
            path = component.path
            if path is None or not path.is_file():
                problems.append(f"{component.name}: reference {path} is missing")
                entry["present"] = False
            else:
                entry["present"] = True
                entry["sha256"] = _sha256_file(path)
                entry["size"] = path.stat().st_size
            entries.append(entry)
            continue
        path = component.path
        if path is None or not path.exists():
            if component.required:
                problems.append(f"{component.name}: source {path} is missing")
            entry["present"] = False
            entries.append(entry)
            continue
        target = directory / component.name
        if component.kind == KIND_TREE:
            if not path.is_dir():
                problems.append(f"{component.name}: {path} is not a directory")
                entry["present"] = False
                entries.append(entry)
                continue
            copied, skipped = _copy_tree(path, target)
            members.extend(
                BackupMember(
                    f"{component.name}/{item.relative}", item.sha256, item.size
                )
                for item in copied
            )
            entry["members"] = len(copied)
            unreadable = [name for name in skipped if name.startswith("unreadable:")]
            linked = [name for name in skipped if not name.startswith("unreadable:")]
            if linked:
                entry["skipped_symlinks"] = sorted(linked)
                problems.append(
                    f"{component.name}: {len(linked)} symbolic link(s) were not "
                    f"backed up ({', '.join(sorted(linked)[:5])}); copy their "
                    "targets into the collection and re-run"
                )
            if unreadable:
                entry["unreadable"] = sorted(unreadable)
                problems.append(
                    f"{component.name}: {len(unreadable)} path(s) could not be "
                    f"read ({', '.join(sorted(unreadable)[:5])}); the backup is "
                    "incomplete"
                )
        elif component.kind == KIND_FILE:
            target.mkdir(parents=True, exist_ok=True)
            if not path.is_file():
                problems.append(f"{component.name}: {path} is not a file")
                entry["present"] = False
                entries.append(entry)
                continue
            if path.name in copied_names.setdefault(component.name, set()):
                # Two configuration files with the same basename would write the
                # same member, and the second would silently replace the first.
                problems.append(
                    f"{component.name}: another file is already backed up as "
                    f"{component.name}/{path.name}; give them distinct names or "
                    "back them up separately"
                )
                entry["present"] = False
                entries.append(entry)
                continue
            copied_names[component.name].add(path.name)
            target_file = target / path.name
            # Configuration is copied with every secret-looking value replaced
            # by a placeholder: a ``.env`` may inline the encryption key or a
            # password even when the deployment normally reads them from files,
            # and copying it verbatim would put the key beside the database
            # dump the runbook says it must stay apart from.
            redacted = _redacted_configuration(path.read_bytes())
            target_file.write_bytes(redacted[0])
            if redacted[1]:
                entry["redacted"] = redacted[1]
            copied_file = BackupMember(
                f"{component.name}/{path.name}",
                _sha256_file(target_file),
                target_file.stat().st_size,
            )
            members.append(copied_file)
            entry["members"] = 1
            entry["relative"] = copied_file.relative
        else:
            raise RecoveryError(f"unknown component kind: {component.kind}")
        entry["present"] = True
        entries.append(entry)

    manifest: dict[str, Any] = {
        "format": BACKUP_FORMAT,
        "version": _MANIFEST_VERSION,
        "deployment": dict(deployment or {}),
        "components": entries,
        "members": [member.as_dict() for member in members],
        "member_count": len(members),
        "total_bytes": sum(member.size for member in members),
    }
    manifest["backup_sha256"] = hashlib.sha256(
        canonical_json(manifest).encode("utf-8")
    ).hexdigest()
    (directory / "backup.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return BackupResult(directory=directory, manifest=manifest, problems=problems)


def read_backup(directory: Path) -> dict[str, Any]:
    path = directory / "backup.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RecoveryError(f"the backup manifest cannot be read: {path}") from exc
    except ValueError as exc:
        raise RecoveryError("the backup manifest is not valid JSON") from exc
    if manifest.get("format") != BACKUP_FORMAT:
        raise RecoveryError(
            f"the backup manifest has an unknown format: {manifest.get('format')!r}"
        )
    recorded = manifest.get("backup_sha256")
    identity = {key: value for key, value in manifest.items() if key != "backup_sha256"}
    actual = hashlib.sha256(canonical_json(identity).encode("utf-8")).hexdigest()
    if recorded != actual:
        raise RecoveryError("the backup manifest was modified after it was written")
    return manifest


def verify_backup(directory: Path) -> list[str]:
    """Re-hash a restored backup, and name every component that is missing.

    This is the check that answers "does a restored snapshot open the intended
    assets": every member must exist with its recorded digest, and every
    required component must be present.
    """
    manifest = read_backup(directory)
    problems: list[str] = []
    # A component is "in the backup" when any member was recorded for it.
    # A damaged member is reported once, as damage, so the same failure is
    # never described twice under two names.
    recorded: set[str] = set()
    for member in manifest.get("members") or []:
        relative = str(member.get("relative") or "")
        recorded.add(relative.split("/", 1)[0])
        path = directory / relative
        if not path.is_file():
            problems.append(f"member is missing: {relative}")
            continue
        actual = _sha256_file(path)
        if actual != str(member.get("sha256")):
            problems.append(
                f"member is damaged: {relative} (expected {member.get('sha256')}, "
                f"got {actual})"
            )
            continue
        if int(member.get("size") or 0) != path.stat().st_size:
            problems.append(f"member has the wrong size: {relative}")
            continue
    for entry in manifest.get("components") or []:
        name = str(entry.get("name") or "")
        if entry.get("required") and not entry.get("present"):
            problems.append(f"required component is not in the backup: {name}")
        elif entry.get("kind") == KIND_REFERENCE:
            path = Path(str(entry.get("path") or ""))
            if entry.get("present") and path.is_file():
                if _sha256_file(path) != str(entry.get("sha256")):
                    problems.append(f"reference changed since the backup: {name}")
            elif entry.get("required"):
                problems.append(f"required reference is missing: {name}")
        elif entry.get("present") and name not in recorded:
            problems.append(f"component has no members in the backup: {name}")
        # Creation already knows what it left out. Verification must not
        # pass a backup that records an omission just because the members it
        # did copy are intact.
        for omitted in entry.get("unreadable") or []:
            problems.append(f"{name}: recorded an unreadable path ({omitted})")
        for omitted in entry.get("skipped_symlinks") or []:
            problems.append(f"{name}: recorded a skipped symlink ({omitted})")
    return problems


def backup_status(directory: Path) -> dict[str, Any]:
    """A short report an operator reads before trusting a backup."""
    manifest = read_backup(directory)
    problems = verify_backup(directory)
    components = [
        {
            "name": entry.get("name"),
            "present": bool(entry.get("present")),
            "note": entry.get("note"),
        }
        for entry in manifest.get("components") or []
    ]
    return {
        "format": manifest.get("format"),
        "backup_sha256": manifest.get("backup_sha256"),
        "directory": str(directory),
        "components": components,
        "member_count": manifest.get("member_count"),
        "total_bytes": manifest.get("total_bytes"),
        "problems": problems,
        "ok": not problems,
    }


# --------------------------------------------------------------------------
# Feature disable


def feature_disable_plan(
    *, enabled_variable: str = "OPEN_NOTEBOOK_ONTOLOGY_ENABLED"
) -> dict[str, Any]:
    """The exact steps to turn ontology mode off without losing anything.

    The feature gate is a configuration value, not a schema migration: nothing
    is dropped, and re-enabling restores the same snapshots and reviews. The
    plan states that plainly, because an operator under pressure reaching for a
    rollback command is what turns a toggle into a data loss.
    """
    return {
        "steps": [
            {
                "action": f"set {enabled_variable}=0 for the API and worker "
                "(or remove the variable)",
                "effect": "ontology routes are not registered; existing flows are "
                "unchanged",
            },
            {
                "action": "restart the API and the worker",
                "effect": "the new configuration takes effect; the schema and every "
                "snapshot stay in place",
            },
            {
                "action": "confirm /api/ontology/readiness answers 404",
                "effect": "the gate is closed",
            },
        ],
        "migration": None,
        "drops_data": False,
        "reversible": True,
        "note": (
            "Disabling the feature is a configuration change, not a destructive "
            "operation: every ontology table, snapshot, review and publication "
            "record remains in the database and is available again when the "
            "variable is set back."
        ),
    }


# --------------------------------------------------------------------------
# Active snapshot rollback


def snapshot_rollback_plan(
    *, corpus_id: str, current_active: str | None, target: str | None
) -> dict[str, Any]:
    """The steps that return a corpus to the content of an earlier snapshot.

    A rollback is **not** a re-publish. ``repository.publish_snapshot`` guards
    on ``_snapshot_is_staged``: only a snapshot whose status is still ``staged``
    for this corpus and scope may be published, and a snapshot that was
    published or superseded is neither. Posting the publish route for the old
    snapshot therefore fails with ``snapshot_not_staged`` and changes nothing.

    The supported procedure is to stage a new snapshot that carries the older
    snapshot's records, review it, and publish that: the move is then a normal
    publication, the history records it, and nothing is mutated or deleted.
    """
    steps = [
        {
            "action": f"record the corpus's current active snapshot for {corpus_id}",
            "effect": f"the rollback is reversible while {current_active} is still "
            "recorded; no snapshot record is deleted",
        },
    ]
    if target is None:
        # There is no supported way to clear a corpus' active pointer: the
        # publish route only ever moves it to another staged snapshot, and
        # nothing else writes it. A plan that promised fallback to ordinary
        # retrieval would leave the unwanted release in force, so this case is
        # reported as unsupported rather than described as a procedure.
        return {
            "corpus_id": corpus_id,
            "current_active": current_active,
            "target": None,
            "supported": False,
            "steps": [],
            "destructive": False,
            "reason": (
                "no supported operation clears a corpus' active snapshot; name "
                "the earlier snapshot to stage and publish instead"
            ),
            "note": "A rollback must name the snapshot to return to.",
        }
    else:
        steps.extend(
            [
                {
                    "action": f"stage a new snapshot whose records are those of "
                    f"{target}",
                    "effect": "the corpus gets a fresh staged snapshot; the earlier "
                    "snapshot is read, never moved or edited",
                },
                {
                    "action": "review the staged snapshot with "
                    "POST /api/ontology/reviews and an operator credential",
                    "effect": "the rollback is reviewed like any other publication, "
                    "and the review is bound to the new export digests",
                },
                {
                    "action": "publish the staged snapshot with "
                    "POST /api/ontology/snapshots/{id}/publish",
                    "effect": "the publish guard accepts it because it is staged; "
                    "the corpus' active pointer moves and the publication and "
                    "supersession are appended to the history",
                },
                {
                    "action": "confirm GET /api/ontology/snapshots/{id} reports the "
                    "new snapshot active and the previous one superseded",
                    "effect": "the move is visible in the history",
                },
            ]
        )
    return {
        "corpus_id": corpus_id,
        "current_active": current_active,
        "target": target,
        "supported": True,
        "steps": steps,
        "destructive": False,
        "note": (
            "Rolling back never deletes a snapshot, and it never re-publishes a "
            "published one: the publish route only accepts a staged snapshot. "
            "The superseded snapshot stays readable and its records keep the "
            "export digests their review was approved under."
        ),
    }


# --------------------------------------------------------------------------
# Migration down/up rehearsal


async def migration_round_trip() -> dict[str, Any]:
    """Run one down step and one up step on the configured database.

    This is the *destructive* drill. Callers must point it at a disposable
    database (a backup restored into a scratch instance) and the CLI refuses to
    run it against the live ``SURREAL_URL`` unless the operator passes
    ``--allow-live``. The ontology migrations are additive, so a down step drops
    only the tables that step created and an up step recreates them; notebook,
    source and reference rows must survive both.
    """
    from open_notebook.database.async_migrate import AsyncMigrationManager

    manager = AsyncMigrationManager()
    before = await manager.get_current_version()
    await manager.runner.run_one_down()
    after_down = await manager.get_current_version()
    # ``run_migration_up`` applies *every* pending migration. A restored backup
    # can be older than this checkout, and upgrading it would both fail the
    # round trip and leave the disposable copy changed, so exactly the step the
    # drill removed is re-applied.
    await manager.runner.run_one_up()
    after_up = await manager.get_current_version()
    return {
        "version_before": before,
        "version_after_down": after_down,
        "version_after_up": after_up,
        "ok": after_down == before - 1 and after_up == before,
        "dropped_one_step": after_down == before - 1,
        "restored": after_up == before,
    }


#: Host names that every machine resolves to itself.
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def database_identity(url: str) -> tuple[str, int, str]:
    """The endpoint identity of a database URL, ignoring address aliases.

    ``ws://localhost:8000/rpc`` and ``ws://127.0.0.1:8000/rpc`` reach the same
    database, so a plain string comparison is not enough to keep a destructive
    drill off the live deployment.
    """
    from urllib.parse import urlsplit

    raw = (url or "").strip()
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        return ("raw", 0, raw)
    scheme = (parsed.scheme or "").lower()
    family = "ws" if scheme.startswith("ws") or scheme in {"http", "https"} else scheme
    if port is None:
        port = 443 if scheme == "https" else 80
    host = (parsed.hostname or "").lower()
    if host in LOOPBACK_NAMES:
        host = "loopback"
    path = (parsed.path or "/").rstrip("/") or "/"
    return (family, port, f"{host}{path}")


def disposable_target(
    *, settings_url: str | None, live_url: str | None
) -> tuple[bool, str | None]:
    """Whether a migration drill target is provably not the live database."""
    if not settings_url:
        return False, "no database URL is configured for the drill"
    if live_url and database_identity(settings_url) == database_identity(live_url):
        return False, (
            "the drill target is the live SURREAL_URL; point it at a restored "
            "disposable copy, or pass --allow-live if you truly intend to migrate "
            "the live deployment down and back up"
        )
    return True, None
