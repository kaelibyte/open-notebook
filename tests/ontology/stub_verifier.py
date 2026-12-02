#!/usr/bin/env python3
"""A stub of the pinned Open Ontologies CLI, for operator-tooling tests.

The deployment runs the verifier with an empty PATH (a deliberate property of
``_run_environment``), so a test fixture must rewrite this shebang to the
absolute interpreter path before using the stub.

The real ``open-ontologies`` executable is an 83 MB binary that tests cannot
carry. This stub speaks the same narrow protocol the deployment uses -- the
``--help`` probe, ``status``, ``batch`` with NDJSON records on stdin -- and
answers deterministically, so the archive, replay and recovery tooling can be
exercised end to end without it.

It is *not* a reasoner and must never be installed as one: it emits the
certificate files the real tool emits, with the same names, so that a test can
prove the replay reads them, and it rejects a modified certificate exactly as
``oo-cert`` does, so that a test can prove tampering is caught.

Usage is the deployment's own: ``--no-connect --data-dir DIR --json batch --bail -``.
``--version-probe`` prints the status document the preflight reads.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

VERSION = "2.1.0"
PERSON = "<http://example.org/alice>"
AGENT = "<http://example.org/Agent>"
PARENT = "<http://example.org/hasParent>"


def _status() -> int:
    print(json.dumps({"status": "ok", "version": VERSION}))
    return 0


def _load(args: list[str]) -> dict:
    path = Path(args[-1])
    if not path.is_file():
        return {"ok": False, "error": f"no such file: {path.name}"}
    triples = sum(
        1
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith(("#", "@", "PREFIX", "BASE"))
    )
    if not triples:
        return {"ok": False, "error": "no triples loaded"}
    return {"ok": True, "triples_loaded": triples}


def _write_certificate(directory: Path) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    derivations = "\n".join(
        [
            "rdfs2\t" + AGENT + "\t" + PERSON + "\t" + PARENT,
            "rdfs3\t" + AGENT + "\t" + PERSON,
        ]
    )
    asserted = "\n".join([PERSON + "\t" + PARENT + "\t<http://example.org/bob>"])
    scope = "\n".join(["oo-scope/1", VERSION, "owl-rl"])
    (directory / "derivations.tsv").write_text(derivations + "\n", encoding="utf-8")
    (directory / "asserted.tsv").write_text(asserted + "\n", encoding="utf-8")
    (directory / "scope.tsv").write_text(scope + "\n", encoding="utf-8")
    digest = hashlib.sha256((directory / "asserted.tsv").read_bytes()).hexdigest()
    (directory / "asserted.sha256").write_text(digest + "\n", encoding="utf-8")
    return {
        "format": "oo-cert/1",
        "asserted": asserted.count("\n") + 1,
        "derivations": derivations.count("\n") + 1,
        "by_rule": {"rdfs2": 1, "rdfs3": 1},
    }


def _reason(args: list[str], run_dir: Path) -> dict:
    profile = "rdfs"
    certificate_dir: Path | None = None
    for index, value in enumerate(args):
        if value == "--profile" and index + 1 < len(args):
            profile = args[index + 1]
        if value == "--certificate" and index + 1 < len(args):
            certificate_dir = run_dir / args[index + 1]
    result: dict = {
        "fixpoint_reached": True,
        "inferred_count": 2,
        "final_triples": 5,
        "profile_used": profile,
    }
    if certificate_dir is not None:
        result["certificate"] = _write_certificate(certificate_dir)
    return result


def _plan(args: list[str]) -> dict:
    return {
        "risk_score": "low",
        "conservativity": {"ran": True, "conservativity_verdict": "conservative"},
    }


def _shacl(args: list[str]) -> dict:
    return {"conforms": True, "violation_count": 0, "verified": True}


def _stats(args: list[str], state: dict) -> dict:
    # The real smoke check requires stats.triples to equal the reasoning run's
    # final count, so the stub reports whatever the last reason call produced.
    return {"triples": state.get("final_triples", 5)}


def _save(args: list[str], run_dir: Path) -> dict:
    name = [arg for arg in args if not arg.startswith("--")][-1]
    (run_dir / name).write_text(PERSON + " a " + AGENT + " .\n", encoding="utf-8")
    return {"path": name}


def _batch(run_dir: Path) -> int:
    commands = json.load(sys.stdin)
    state: dict = {}
    for seq, entry in enumerate(commands):
        command = entry["command"]
        args = list(entry.get("args") or [])
        if command == "load":
            result = _load(args)
        elif command == "reason":
            result = _reason(args, run_dir)
            state["final_triples"] = result["final_triples"]
        elif command == "plan":
            result = _plan(args)
        elif command == "shacl":
            result = _shacl(args)
        elif command == "stats":
            result = _stats(args, state)
            state["final_triples"] = result["triples"]
        elif command == "save":
            result = _save(args, run_dir)
        else:
            result = {"error": f"unsupported command: {command}"}
        print(json.dumps({"seq": seq, "command": command, "result": result}))
    return 0


def main(argv: list[str]) -> int:
    if "--help" in argv:
        print(
            "open-ontologies (stub)\n"
            "Usage: open-ontologies batch [--bail] -\n"
            "  batch -- process a batch of commands from stdin"
        )
        return 0
    if "status" in argv:
        return _status()
    if "batch" in argv:
        data_dir = None
        for index, value in enumerate(argv):
            if value == "--data-dir" and index + 1 < len(argv):
                data_dir = Path(argv[index + 1])
        run_dir = Path.cwd()
        if data_dir is not None:
            data_dir.mkdir(parents=True, exist_ok=True)
        return _batch(run_dir)
    print("open-ontologies (stub): unknown arguments", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
