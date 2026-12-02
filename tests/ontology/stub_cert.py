#!/usr/bin/env python3
"""A stub of the independent ``oo-cert`` certificate checker, for tests.

The stub mirrors the one contract the replay relies on: a supported certificate
whose ``asserted.sha256`` matches its ``asserted.tsv`` is accepted, and a
modified ``derivations.tsv`` is rejected. The real checker is a Lean-compiled
binary that returns exit 0 with ``{"ok": true}`` for a sound certificate and
exit 1 with ``{"ok": false}`` for a forged one.

Usage is the real checker's: ``oo-cert asserted.tsv derivations.tsv``.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

#: The rule the real checker reports for a sound certificate.
THEOREM = "OOCert.certificate_sound"

#: The term a tampered derivations file must not contain.
FORBIDDEN_TERM = "Enemy"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(json.dumps({"ok": False, "error": "expected two files"}))
        return 2
    asserted = Path(argv[0])
    derivations = Path(argv[1])
    if not asserted.is_file() or not derivations.is_file():
        print(json.dumps({"ok": False, "error": "missing input"}))
        return 1
    sidecar = asserted.with_name("asserted.sha256")
    if sidecar.is_file():
        expected = sidecar.read_text(encoding="utf-8").strip()
        actual = hashlib.sha256(asserted.read_bytes()).hexdigest()
        if expected != actual:
            print(json.dumps({"ok": False, "error": "asserted digest mismatch"}))
            return 1
    text = derivations.read_text(encoding="utf-8", errors="replace")
    if FORBIDDEN_TERM in text:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "a derivation term is not in the asserted closure",
                }
            )
        )
        return 1
    if not text.strip():
        print(json.dumps({"ok": False, "error": "empty derivations"}))
        return 1
    print(json.dumps({"ok": True, "theorem": THEOREM}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
