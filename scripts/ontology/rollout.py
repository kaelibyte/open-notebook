#!/usr/bin/env python3
"""Report the staged corpus rollout and its review coverage (#25).

Reconciles every held file against the import manifest in both directions,
and reports, per reviewed stage, how many assertions are reviewed and how many
are still outstanding. Unsupported cases stay explicitly unresolved.

    python scripts/ontology/rollout.py --manifest ./import-root/manifest.json \\
        --root ./import-root --inputs ./rollout-inputs.json --markdown
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from operator_common import emit, parse_path  # noqa: E402

from open_notebook.ontology import rollout  # noqa: E402
from open_notebook.ontology.manifest import load_manifest  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, help="the import manifest")
    parser.add_argument("--root", help="the import collection root")
    parser.add_argument(
        "--inputs",
        help="a local rollout-inputs document: assertions and unresolved cases per stage",
    )
    parser.add_argument("--markdown", action="store_true", help="print Markdown")
    parser.add_argument("--output", help="write the JSON report to this file")
    args = parser.parse_args()

    manifest_path = parse_path(args.manifest)
    assert manifest_path is not None
    try:
        manifest, _text = load_manifest(manifest_path)
    except Exception as exc:  # noqa: BLE001 - a bad manifest is an operator error
        print(f"ERROR: the manifest cannot be read: {exc}", file=sys.stderr)
        return 1

    inputs: dict[str, object] = {}
    inputs_path = parse_path(args.inputs)
    if inputs_path is not None:
        try:
            inputs = rollout.load_rollout_inputs(inputs_path)
        except rollout.RolloutError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

    assertions = inputs.get("assertions") or {}
    unresolved = inputs.get("unresolved") or {}
    if not isinstance(assertions, dict) or not isinstance(unresolved, dict):
        print("ERROR: inputs must map stages to lists", file=sys.stderr)
        return 1

    try:
        report = rollout.rollout_report(
            manifest=manifest,
            assertions_by_stage=assertions,
            root=parse_path(args.root),
            unresolved_by_stage=unresolved,
        )
    except rollout.RolloutError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.output:
        Path(args.output).write_text(
            json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    emit(report, as_markdown=rollout.render_markdown(report) if args.markdown else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
