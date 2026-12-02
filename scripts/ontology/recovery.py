#!/usr/bin/env python3
"""Rehearse recovery of a protected ontology deployment (#25).

Three drills, each printed as a plan or a result:

``feature-off``
    Print the exact steps that turn ontology mode off. This is a configuration
    change, not a migration, and it drops nothing.

``rollback``
    Print the steps that move a corpus back to an earlier published snapshot.
    A rollback is a publication, so the history records it and nothing is
    deleted.

``migrations``
    Run one schema step down and back up against the configured database, and
    report the version before, after the down step, and after the up step. This
    is destructive, so it refuses to target the live deployment unless the
    operator passes ``--allow-live``, and the runbook is to point it at a
    backup restored into a disposable instance.

    python scripts/ontology/recovery.py migrations \\
        --database-url ws://127.0.0.1:18001/rpc --live-url "$SURREAL_URL"
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from operator_common import emit, guarded_live_drill  # noqa: E402

from open_notebook.ontology import recovery  # noqa: E402


def feature_off(args: argparse.Namespace) -> int:
    emit(recovery.feature_disable_plan(enabled_variable=args.variable))
    return 0


def rollback(args: argparse.Namespace) -> int:
    plan = recovery.snapshot_rollback_plan(
        corpus_id=args.corpus,
        current_active=args.current,
        target=args.target,
    )
    emit(plan)
    return 0 if plan.get("supported") else 2


def _effective_live_url() -> str | None:
    """The live database URL, however the deployment configures it.

    ``SURREAL_URL`` is only the first choice: a deployment may set the legacy
    ``SURREAL_ADDRESS``/``SURREAL_PORT`` pair, or nothing at all and rely on
    the ``ws://localhost:8000/rpc`` default. Comparing the drill target with
    ``SURREAL_URL`` alone would accept the live database as a "disposable"
    target, so the resolved URL is read through the application's own
    resolver.
    """
    from open_notebook.database.repository import get_database_url

    try:
        return get_database_url()
    except Exception:  # noqa: BLE001 - an unresolvable URL is its own refusal
        return None


def migrations(args: argparse.Namespace) -> int:
    live = args.live_url or _effective_live_url()
    if live is None:
        emit(
            {
                "ok": False,
                "problems": [
                    "the live database URL could not be resolved; refusing to run "
                    "a destructive drill without knowing what the live deployment is"
                ],
            }
        )
        return 2
    problems = guarded_live_drill(args.database_url, live, args.allow_live)
    if problems:
        emit({"ok": False, "problems": problems})
        return 2
    # The drill talks to whichever database SURREAL_URL names; the caller
    # already proved it is not the live one above.
    os.environ["SURREAL_URL"] = args.database_url
    result = asyncio.run(recovery.migration_round_trip())
    emit(result)
    return 0 if result.get("ok") else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    feature_parser = subparsers.add_parser("feature-off")
    feature_parser.add_argument("--variable", default="OPEN_NOTEBOOK_ONTOLOGY_ENABLED")
    feature_parser.set_defaults(func=feature_off)

    rollback_parser = subparsers.add_parser("rollback")
    rollback_parser.add_argument("--corpus", required=True)
    rollback_parser.add_argument("--current", help="the current active snapshot id")
    rollback_parser.add_argument("--target", help="the snapshot to publish again")
    rollback_parser.set_defaults(func=rollback)

    migration_parser = subparsers.add_parser("migrations")
    migration_parser.add_argument(
        "--database-url", required=True, help="a disposable restored database"
    )
    migration_parser.add_argument(
        "--live-url", help="the live SURREAL_URL, to refuse targeting it"
    )
    migration_parser.add_argument(
        "--allow-live",
        action="store_true",
        help="migrate the live deployment down and back up on purpose",
    )
    migration_parser.set_defaults(func=migrations)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
