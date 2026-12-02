#!/usr/bin/env python3
"""Archive and verify the verification bundle of a released snapshot (#25).

``archive`` writes one immutable directory per release: the exact Turtle
documents that were reviewed, their digests, the snapshot ids and export scope,
the shapes and mapping versions, the pinned tool build and reasoning profile,
the review reports and the reviewer decisions. An operator runs it from the
authorized local environment against a snapshot export it already holds.

``verify`` re-hashes an archive, and reports whether it is intact, which
snapshot it describes, and whether the installed verifier is the build it was
made with — the checks to run *before* replaying anything.

    python scripts/ontology/archive.py archive --export ./export \\
        --snapshot snapshot:abc --active-snapshot snapshot:xyz \\
        --scope notebook:1 --output ./archive/2026-12-02
    python scripts/ontology/archive.py verify ./archive/2026-12-02
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from operator_common import emit, parse_path  # noqa: E402

from open_notebook.ontology import archive as archive_module  # noqa: E402
from open_notebook.ontology import replay as replay_module  # noqa: E402

#: The documents an export directory must contain.
EXPORT_DOCUMENTS_KEY = "export_documents"


def _load_manifest(export_dir: Path) -> dict[str, Any]:
    path = export_dir / "manifest.json"
    if not path.is_file():
        raise SystemExit(f"ERROR: {path} is missing")
    return json.loads(path.read_text(encoding="utf-8"))


def _documents(export_dir: Path) -> dict[str, bytes]:
    documents: dict[str, bytes] = {}
    for name in archive_module.EXPORT_MEMBERS:
        path = export_dir / name
        if path.is_file():
            documents[name] = path.read_bytes()
    return documents


def _reports(args: argparse.Namespace) -> dict[str, object]:
    reports: dict[str, object] = {}
    for name, value in (
        ("review.json", args.review),
        ("decisions.json", args.decisions),
    ):
        path = parse_path(value)
        if path is not None:
            reports[name] = json.loads(path.read_text(encoding="utf-8"))
    return reports


def archive(args: argparse.Namespace) -> int:
    export_dir = parse_path(args.export)
    output = parse_path(args.output)
    assert export_dir is not None and output is not None
    manifest = _load_manifest(export_dir)
    digests = manifest.get("digests")
    if not isinstance(digests, dict):
        print("ERROR: the export manifest carries no document digests", file=sys.stderr)
        return 1
    # The export manifest is the authority on export scope. An archive that
    # recorded an empty scope for a scoped export would describe a different
    # release from the one that shipped, so the scope is taken from the
    # manifest and an explicit --scope must agree with it.
    export_scope = manifest.get("scope")
    if not isinstance(export_scope, list):
        print("ERROR: the export manifest carries no scope", file=sys.stderr)
        return 1
    scope = [str(item) for item in args.scope or []]
    if scope and sorted(scope) != sorted(str(item) for item in export_scope):
        print(
            "ERROR: --scope does not match the export manifest scope "
            f"({sorted(scope)} != {sorted(str(item) for item in export_scope)})",
            file=sys.stderr,
        )
        return 1
    scope = [str(item) for item in export_scope]
    # The export manifest names the snapshot its documents belong to. An
    # archive labelled with any other id would describe a different release
    # while carrying this one's bytes and digests, so a conflicting override
    # is refused rather than preferred.
    export_snapshot = manifest.get("snapshot_id")
    if args.snapshot and export_snapshot and args.snapshot != export_snapshot:
        print(
            "ERROR: --snapshot does not match the export manifest snapshot "
            f"({args.snapshot!r} != {export_snapshot!r})",
            file=sys.stderr,
        )
        return 1
    snapshot = {
        "id": export_snapshot or args.snapshot,
        "active_id": args.active_snapshot,
        "corpus_id": manifest.get("corpus_id"),
        "scope_sha256": None,
        "shapes_version": manifest.get("shapes_version"),
        "mapping_version": manifest.get("mapping_version"),
    }
    if not snapshot["id"]:
        print(
            "ERROR: no snapshot id was supplied or found in the export", file=sys.stderr
        )
        return 1
    checker = None
    if args.checker:
        checker = {
            "name": Path(args.checker).name,
            "sha256": replay_module.sha256_file(Path(args.checker)),
            "platform": replay_module.host_platform(),
        }
    certificate: dict[str, bytes] = {}
    if args.certificate_dir:
        root = Path(args.certificate_dir).expanduser()
        for name in archive_module.CERTIFICATE_MEMBERS:
            path = root / name
            if path.is_file():
                certificate[name] = path.read_bytes()
    try:
        written = archive_module.write_archive(
            output,
            snapshot=snapshot,
            scope=scope,
            documents=_documents(export_dir),
            export_digests={str(k): str(v) for k, v in digests.items()},
            reports=_reports(args),
            certificate=certificate,
            tool_version=args.tool_version,
            tool_sha256=args.tool_sha256,
            profile=args.profile,
            checker=checker,
            notes=args.notes,
        )
    except archive_module.ArchiveError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    emit(
        {
            "directory": str(output),
            "archive_sha256": written.get("archive_sha256"),
            "snapshot": written.get("snapshot"),
            "certificate": written.get("certificate"),
            "ok": True,
        }
    )
    return 0


def verify(args: argparse.Namespace) -> int:
    directory = parse_path(args.directory)
    assert directory is not None
    contents, problems = replay_module.check_archive(directory)
    report: dict[str, object] = {
        "directory": str(directory),
        "archive_sha256": contents.manifest.get("archive_sha256"),
        "snapshot": contents.manifest.get("snapshot"),
        "tool": contents.manifest.get("tool"),
        "problems": problems,
        "ok": not problems,
    }
    if contents.manifest and args.preflight:
        preflight = replay_module.preflight_matches(contents)
        report["preflight"] = preflight
        # A check the operator asked for that did not pass is a failed
        # verification, not a footnote: an operator reading the exit code must
        # not be told a build is fine when its verifier is not the archived one
        # or could not be resolved at all.
        if preflight.get("status") != replay_module.PASSED:
            report["problems"] = [
                *problems,
                f"preflight: {preflight.get('reason') or preflight.get('status')}",
            ]
            report["ok"] = False
    emit(report)
    return 0 if report["ok"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    archive_parser = subparsers.add_parser("archive", help="write a new archive")
    archive_parser.add_argument("--export", required=True, help="an export directory")
    archive_parser.add_argument("--output", required=True, help="a new directory")
    archive_parser.add_argument("--snapshot", help="the candidate snapshot id")
    archive_parser.add_argument("--active-snapshot", help="the baseline snapshot id")
    archive_parser.add_argument("--scope", action="append", help="a notebook id")
    archive_parser.add_argument("--review", help="the semantic review document")
    archive_parser.add_argument("--decisions", help="the reviewer decisions")
    archive_parser.add_argument("--certificate-dir", help="a retained certificate")
    archive_parser.add_argument("--tool-version", required=True)
    archive_parser.add_argument("--tool-sha256", required=True)
    archive_parser.add_argument("--profile", default="owl-rl")
    archive_parser.add_argument("--checker", help="the oo-cert executable used")
    archive_parser.add_argument("--notes")
    archive_parser.set_defaults(func=archive)

    verify_parser = subparsers.add_parser("verify", help="re-hash an archive")
    verify_parser.add_argument("directory")
    verify_parser.add_argument(
        "--preflight",
        action="store_true",
        help="also compare the installed verifier with the archived build",
    )
    verify_parser.set_defaults(func=verify)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
