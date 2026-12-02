#!/usr/bin/env python3
"""Replay an archived verification bundle offline (#25).

Run this on the air-gapped machine that holds the archive and the pinned Open
Ontologies assets. It re-runs the semantic checks the review ran — a plan
against the baseline, a SHACL validation, and both ``owl-rl`` closures — and
verifies an archived derivation certificate with the independent ``oo-cert``
checker, including a synthetically modified copy that must be rejected.

An unavailable check is reported ``unsupported``, never ``passed``:
an unresolved certificate is visible as a gap, not as a clean result.

    python scripts/ontology/replay.py ./archive/2026-12-02 \\
        --verifier /opt/oo/open-ontologies \\
        --checker /opt/oo/oo-cert --output replay.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from operator_common import emit, parse_path  # noqa: E402

from open_notebook.ontology import replay as replay_module  # noqa: E402
from open_notebook.ontology.config import OntologySettings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", help="the extracted archive directory")
    parser.add_argument("--verifier", help="the pinned open-ontologies executable")
    parser.add_argument("--verifier-sha256", help="its expected digest")
    parser.add_argument("--checker", help="the oo-cert executable")
    parser.add_argument(
        "--skip-checks",
        action="store_true",
        help="verify the archive and certificate only, without re-running the verifier",
    )
    parser.add_argument(
        "--no-tamper-probe",
        action="store_true",
        help="do not prove that a modified certificate is rejected",
    )
    parser.add_argument(
        "--scratch", help="a writable scratch directory for the verifier"
    )
    parser.add_argument("--output", help="write the report to this file")
    args = parser.parse_args()

    archive_dir = parse_path(args.archive)
    assert archive_dir is not None
    settings = OntologySettings(
        enabled=True,
        verifier_path=args.verifier,
        verifier_sha256=args.verifier_sha256,
        verifier_scratch_root=parse_path(args.scratch)
        or Path("./data/ontology/verifier-runs"),
    )
    report = replay_module.replay(
        archive_dir,
        settings,
        checker=parse_path(args.checker),
        run_checks=not args.skip_checks,
        tamper_probe=not args.no_tamper_probe,
    )
    document = report.as_dict()
    if args.output:
        Path(args.output).write_text(
            json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    emit(document)
    # Any result that is not a clean pass is a nonzero exit: a damaged archive,
    # a failed check and an unmakeable check must never look like a pass to
    # release automation. ``ok`` is true only when every check passed and the
    # certificate verified; ``supported`` only says nothing *failed*.
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
