#!/usr/bin/env python3
"""Back up a protected ontology deployment, and check a restored backup (#25).

Back up the database, the import collection, the application data volume, the
configuration and the verifier assets together, and record the encryption key
and secret files by digest only: the key is kept *apart* from the backup on
purpose, so a stolen backup cannot decrypt the database.

    python scripts/ontology/backup.py create --output /secure/backups/2026-12-02
    python scripts/ontology/backup.py verify /secure/backups/2026-12-02

``create`` refuses to overwrite a non-empty directory. ``verify`` re-hashes a
backup that was copied or restored, and names every member that is missing or
changed.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from operator_common import (  # noqa: E402
    apply_env,
    emit,
    parse_path,
    read_env_file,
    run_command,
    surreal_dump_command,
)

from open_notebook.ontology import recovery  # noqa: E402


def _deployment(env: Path, args: argparse.Namespace) -> dict[str, object]:
    values = read_env_file(env) if env else {}
    apply_env(values)
    return {
        "compose_project": values.get("COMPOSE_PROJECT_NAME"),
        "surreal_namespace": values.get("SURREAL_NAMESPACE"),
        "surreal_database": values.get("SURREAL_DATABASE"),
        "import_root": str(args.import_root) if args.import_root else None,
        "data_volume": str(args.data_volume) if args.data_volume else None,
    }


def create(args: argparse.Namespace) -> int:
    output = parse_path(args.output)
    assert output is not None
    values = read_env_file(args.env) if args.env else {}
    apply_env(values)
    problems = []

    # The database is dumped into a staging directory *outside* the backup:
    # ``write_backup`` owns the backup directory and refuses a non-empty one,
    # so creating ``output/database`` first would make every documented
    # invocation fail. The staged dump is removed afterwards.
    staging: tempfile.TemporaryDirectory[str] | None = None
    dump_source: Path | None = None
    if args.dump_file:
        source = Path(args.dump_file).expanduser()
        if not source.is_file():
            print(f"ERROR: database dump is missing: {source}", file=sys.stderr)
            return 1
        staging = tempfile.TemporaryDirectory(prefix="ontology-dump-")
        dump_source = Path(staging.name) / "database"
        dump_source.mkdir()
        (dump_source / source.name).write_bytes(source.read_bytes())
    elif args.dump_command:
        staging = tempfile.TemporaryDirectory(prefix="ontology-dump-")
        dump_source = Path(staging.name) / "database"
        dump_source.mkdir()
        command = surreal_dump_command(
            command=args.dump_command,
            namespace=str(values.get("SURREAL_NAMESPACE", "open_notebook")),
            database=str(values.get("SURREAL_DATABASE", "open_notebook")),
        )
        # The dump command writes into a directory the script owns, so a
        # successful command always leaves a dump to back up. The directory is
        # substituted for ``{output}``; a command that names no output would
        # otherwise be reported ok while backing up an empty directory.
        substituted = [part.replace("{output}", str(dump_source)) for part in command]
        if not any("{output}" in part for part in command):
            problems.append(
                "the --dump-command must write its export into the directory "
                "given by the {output} placeholder"
            )
        code, log = run_command(substituted)
        if code != 0:
            # A partial export must never reach the backup: whatever the
            # command wrote is incomplete, and a file present on disk would
            # otherwise be archived as a valid database component and verify.
            problems.append(f"the database dump failed: {log.strip()[:500]}")
            dump_source = None
        elif not any(path.is_file() for path in dump_source.rglob("*")):
            problems.append(
                "the --dump-command succeeded but wrote no file into {output}"
            )
            dump_source = None
    else:
        problems.append(
            "no database dump was supplied; pass --dump-file or --dump-command"
        )

    components = recovery.build_components(
        import_root=parse_path(args.import_root),
        data_volume=parse_path(args.data_volume),
        configuration=[parse_path(item) for item in args.configuration or []],
        verifier_assets=parse_path(args.verifier_assets),
        encryption_key_path=parse_path(args.encryption_key),
        secret_paths=[parse_path(item) for item in args.secret_file or []],
    )
    database_component = next(
        component for component in components if component.name == "database"
    )
    database_component.path = dump_source
    database_component.required = True

    try:
        result = recovery.write_backup(
            output,
            components,
            deployment=_deployment(args.env, args) if args.env else {},
        )
    except recovery.RecoveryError as exc:
        emit(
            {
                "directory": str(output),
                "problems": [str(exc), *problems],
                "ok": False,
            }
        )
        return 1
    finally:
        if staging is not None:
            staging.cleanup()
    problems.extend(result.problems)
    report = {
        "directory": str(output),
        "backup_sha256": result.manifest.get("backup_sha256"),
        "member_count": result.manifest.get("member_count"),
        "total_bytes": result.manifest.get("total_bytes"),
        "problems": problems,
        "ok": not problems,
    }
    emit(report)
    return 0 if not problems else 1


def verify(args: argparse.Namespace) -> int:
    directory = parse_path(args.directory)
    assert directory is not None
    report = recovery.backup_status(directory)
    emit(report)
    return 0 if report["ok"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_parser = subparsers.add_parser("create", help="write a new backup")
    create_parser.add_argument("--output", required=True, help="a new, empty directory")
    create_parser.add_argument("--env", type=Path, help="the deployment's .env")
    create_parser.add_argument("--dump-file", help="an existing SurrealDB export")
    create_parser.add_argument(
        "--dump-command",
        help="a shell command that writes the database export; use {output} "
        "for the directory it must write into",
    )
    create_parser.add_argument("--import-root", help="the read-only import collection")
    create_parser.add_argument("--data-volume", help="the application data directory")
    create_parser.add_argument(
        "--configuration",
        action="append",
        help="a configuration file (repeatable)",
    )
    create_parser.add_argument(
        "--verifier-assets", help="the pinned verifier directory"
    )
    create_parser.add_argument(
        "--encryption-key", help="recorded by digest, never copied"
    )
    create_parser.add_argument(
        "--secret-file",
        action="append",
        help="a secret file, recorded by digest only (repeatable)",
    )
    create_parser.set_defaults(func=create)

    verify_parser = subparsers.add_parser(
        "verify", help="re-hash a backup that was copied or restored"
    )
    verify_parser.add_argument("directory")
    verify_parser.set_defaults(func=verify)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
