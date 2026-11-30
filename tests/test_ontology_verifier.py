import hashlib
import json
import stat
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import cast

import pytest

import open_notebook.ontology.verifier as verifier_module
from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import OntologySettings
from open_notebook.ontology.verifier import (
    get_verifier_status,
    preflight_verifier,
    reset_verifier_preflight,
    resolve_verifier,
    run_batch,
)

FAKE_EXECUTABLE = r"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARGS = sys.argv[1:]


def record(stdin=None):
    event = {
        "argv": ARGS,
        "cwd": os.getcwd(),
        "stdin": stdin,
        "tmp": os.environ.get("TMPDIR"),
        "home": os.environ.get("HOME"),
        "path": os.environ.get("PATH"),
        "storage": os.environ.get("OPEN_ONTOLOGIES_STORAGE_MODE"),
        "ambient_secret_seen": bool(os.environ.get("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN")),
    }
    with (ROOT / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps(event) + "\n")


if (ROOT / "sleep").exists():
    time.sleep(float((ROOT / "sleep").read_text()))

if "--help" in ARGS:
    record()
    if (ROOT / "fail-help").exists():
        print("no useful help")
        raise SystemExit(1)
    print("open ontologies: batch, status, load, reason, stats")
    raise SystemExit(0)

if "status" in ARGS:
    record()
    version = (ROOT / "version").read_text().strip() if (ROOT / "version").exists() else "2.1.0"
    print(json.dumps({"status": "ok", "version": version, "triples_loaded": 0}))
    raise SystemExit(0)

if "batch" not in ARGS:
    record()
    raise SystemExit(2)

payload = sys.stdin.read()
record(payload)
if (ROOT / "bad-output").exists():
    Path("diagnostic.bin").write_bytes(b"x" * 128)
    print("not-json")
    raise SystemExit(0)
commands = json.loads(payload)
triples = 0
exit_code = 0
for seq, item in enumerate(commands):
    name = item["command"]
    args = item.get("args", [])
    result = {}
    if name == "load":
        path = Path(args[0])
        if (ROOT / "fail-batch").exists() or not path.is_file():
            result = {"error": "load failed"}
        else:
            triples += 3
            result = {"ok": True, "triples_loaded": 3, "path": args[0]}
    elif name == "reason":
        profile = args[args.index("--profile") + 1] if "--profile" in args else "rdfs"
        result = {
            "profile_used": profile,
            "inferred_count": 1,
            "fixpoint_reached": True,
            "initial_triples": triples,
            "final_triples": triples + 1,
        }
        triples += 1
        if "--certificate" in args:
            directory = Path(args[args.index("--certificate") + 1])
            directory.mkdir(parents=True)
            asserted = b"<s>\t<p>\t<o>\n"
            (directory / "asserted.tsv").write_bytes(asserted)
            (directory / "asserted.sha256").write_text(hashlib.sha256(asserted).hexdigest() + "\n")
            (directory / "derivations.tsv").write_text("rdfs2\t<s>\t<p>\t<o>\n")
            (directory / "scope.tsv").write_text("oo-scope/1\ngraph\t*\n")
            result["certificate"] = {"format": "oo-cert/1", "asserted": 1, "derivations": 1}
    elif name == "stats":
        result = {"triples": triples, "classes": 1, "individuals": 1}
    elif name == "save":
        Path(args[0]).write_text("closure\n")
        result = {"ok": True, "path": args[0], "format": "turtle"}
    elif name == "shacl":
        conforms = "FAIL" not in Path(args[0]).read_text()
        result = {"conforms": conforms, "violation_count": 0 if conforms else 1}
    elif name == "plan":
        temporary = Path(os.environ["TMPDIR"]) / "oo-plan-conservativity-test" / "source"
        temporary.mkdir(parents=True)
        (temporary / "asserted.tsv").write_text("internal\n")
        result = {"risk_score": "low", "conservativity": {"ran": True}}
    elif name == "query":
        result = {"rows": [], "argument_count": len(args)}
    elif name == "validate":
        result = {"ok": True, "triples": 1, "statements": 1}
    elif name == "lint":
        result = {"issues": []}
    elif name == "drift":
        result = {"added": 1, "removed": 0}
    elif name == "convert":
        if "--output" in args:
            Path(args[args.index("--output") + 1]).write_text("converted\n")
        result = {"ok": True, "format": args[args.index("--to") + 1]}
    else:
        result = {"error": "unknown command"}
    if "error" in result:
        exit_code = 1
    print(json.dumps({"seq": seq, "command": name, "result": result}), flush=True)
    if exit_code:
        break
raise SystemExit(exit_code)
"""


@pytest.fixture(autouse=True)
def clear_preflight_cache():
    reset_verifier_preflight()
    yield
    reset_verifier_preflight()


def make_binary(tmp_path: Path) -> Path:
    binary = tmp_path / "fake-open-ontologies"
    binary.write_text(f"#!{sys.executable}\n" + FAKE_EXECUTABLE)
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_settings(binary: Path, tmp_path: Path, **changes) -> OntologySettings:
    values: dict = {
        "enabled": True,
        "verifier_path": str(binary),
        "verifier_sha256": digest(binary),
        "verifier_version": "2.1.0",
        "verifier_scratch_root": tmp_path / "scratch",
    }
    values.update(changes)
    return OntologySettings(**values)


def calls(binary: Path) -> list[dict]:
    path = binary.parent / "calls.jsonl"
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def test_resolve_verifier_resolves_symlink_and_validates_digest(tmp_path: Path):
    binary = make_binary(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(binary)

    resolved = resolve_verifier(make_settings(alias, tmp_path))

    assert resolved == binary.resolve()


@pytest.mark.parametrize("problem", ["relative", "not_executable", "digest", "missing"])
def test_resolve_verifier_rejects_invalid_executables(tmp_path: Path, problem: str):
    binary = make_binary(tmp_path)
    settings = make_settings(binary, tmp_path)
    if problem == "relative":
        settings = replace(settings, verifier_path="relative verifier")
    elif problem == "not_executable":
        binary.chmod(0o644)
    elif problem == "digest":
        settings = replace(settings, verifier_sha256="0" * 64)
    elif problem == "missing":
        settings = replace(settings, verifier_path=str(tmp_path / "missing"))

    with pytest.raises(ConfigurationError):
        resolve_verifier(settings)


def test_preflight_is_cached_and_status_is_secret_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    binary = make_binary(tmp_path)
    settings = make_settings(binary, tmp_path)
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN", "never-forward-me")

    first = preflight_verifier(settings)
    second = preflight_verifier(settings)
    status = get_verifier_status(settings)

    assert first is second
    assert first.version == "2.1.0"
    assert first.sha256 == settings.verifier_sha256
    assert len(calls(binary)) == 3
    assert status.configured is True
    assert status.digest_ok is True
    assert status.preflight_ok is True
    assert status.version == "2.1.0"
    assert status.sha256 == settings.verifier_sha256
    serialized = json.dumps(asdict(status))
    assert str(binary) not in serialized
    assert "never-forward-me" not in serialized
    assert all(not call["ambient_secret_seen"] for call in calls(binary))


def test_status_rechecks_digest_even_with_cached_preflight(tmp_path: Path):
    binary = make_binary(tmp_path)
    settings = make_settings(binary, tmp_path)
    preflight_verifier(settings)

    with binary.open("a") as stream:
        stream.write("\n# changed after preflight\n")
    status = get_verifier_status(settings)

    assert status.configured is True
    assert status.digest_ok is False
    assert status.preflight_ok is False
    assert status.sha256 is None


@pytest.mark.parametrize("failure", ["fail-help", "fail-batch"])
def test_preflight_failures_are_safe_readiness_failures(tmp_path: Path, failure: str):
    binary = make_binary(tmp_path)
    (binary.parent / failure).touch()
    settings = make_settings(binary, tmp_path)

    with pytest.raises(ConfigurationError):
        preflight_verifier(settings)
    status = get_verifier_status(settings)

    assert status.configured is True
    assert status.digest_ok is True
    assert status.preflight_ok is False


def test_preflight_rejects_version_mismatch(tmp_path: Path):
    binary = make_binary(tmp_path)
    (binary.parent / "version").write_text("2.0.0\n")

    with pytest.raises(ConfigurationError, match="version"):
        preflight_verifier(make_settings(binary, tmp_path))


def test_unconfigured_status_has_no_paths_or_secrets(tmp_path: Path):
    status = get_verifier_status(OntologySettings(verifier_scratch_root=tmp_path))

    assert status.configured is False
    assert status.digest_ok is False
    assert status.preflight_ok is False
    assert status.version is None
    assert status.sha256 is None
    assert str(tmp_path) not in json.dumps(asdict(status))


def test_release_lock_matches_verified_v210_pins():
    lock = json.loads(
        (Path(__file__).parents[1] / "deploy/ontology/verifier.lock").read_text()
    )

    assert lock["release"] == "v2.1.0"
    assert lock["version"] == "2.1.0"
    assert lock["assets"]["linux-x86_64"]["sha256"] == (
        "ead03c7148a66ea0fe01cbdaa289d47361c2a4d54619a60f805a72a2c57e81bb"
    )
    assert lock["assets"]["darwin-aarch64"]["sha256"] == (
        "493f6db51550112528d19f3ca88caf133b46c2a9054a195a98bc588b57ba07b6"
    )
    assert (
        lock["assets"]["linux-x86_64"]["sha256"]
        != (lock["assets"]["darwin-aarch64"]["sha256"])
    )
    assert lock["certificate_checker"]["linux-x86_64"]["sha256"] == (
        "68223b4db193783a52bd2810a66ce2ad3a3780f963a5ef84753564c051e3e532"
    )


def test_run_batch_stages_inputs_isolates_state_and_cleans_on_close(tmp_path: Path):
    binary = make_binary(tmp_path)
    settings = make_settings(binary, tmp_path)

    run = run_batch(
        [
            {"command": "load", "args": ["smoke.ttl"]},
            {"command": "reason", "args": ["--profile", "rdfs"]},
            {"command": "save", "args": ["closure.ttl"]},
            {"command": "stats", "args": []},
        ],
        settings,
        input_files={"smoke.ttl": "three triples"},
    )

    assert run.exit_code == 0
    assert [record["command"] for record in run.records] == [
        "load",
        "reason",
        "save",
        "stats",
    ]
    assert run.tool_version == "2.1.0"
    assert run.tool_sha256 == settings.verifier_sha256
    assert run.profile == "rdfs"
    assert run.scratch_path.is_dir()
    assert stat.S_IMODE(run.scratch_path.stat().st_mode) == 0o700
    assert (run.scratch_path / "closure.ttl").is_file()
    batch_call = calls(binary)[-1]
    assert batch_call["argv"] == [
        "--no-connect",
        "--data-dir",
        str(run.scratch_path / "store"),
        "--json",
        "batch",
        "--bail",
        "-",
    ]
    assert batch_call["cwd"] == str(run.scratch_path)
    assert batch_call["storage"] == "memory"
    assert batch_call["tmp"] == str(run.scratch_path / "tmp")
    assert batch_call["path"] == str(run.scratch_path / "bin")
    assert batch_call["ambient_secret_seen"] is False

    scratch_path = run.scratch_path
    run.close()
    run.close()
    assert not scratch_path.exists()


def test_run_batch_uses_fresh_directories_and_rechecks_digest(tmp_path: Path):
    binary = make_binary(tmp_path)
    settings = make_settings(binary, tmp_path)

    first = run_batch([{"command": "stats", "args": []}], settings)
    first_path = first.scratch_path
    first.close()
    second = run_batch([{"command": "stats", "args": []}], settings)
    second_path = second.scratch_path
    second.close()
    assert first_path != second_path

    with binary.open("a") as stream:
        stream.write("\n# changed\n")
    with pytest.raises(ConfigurationError, match="SHA-256"):
        run_batch([{"command": "stats", "args": []}], settings)


def test_retain_true_requires_explicit_force_cleanup(tmp_path: Path):
    binary = make_binary(tmp_path)
    run = run_batch(
        [{"command": "stats", "args": []}],
        make_settings(binary, tmp_path),
        retain=True,
    )

    path = run.scratch_path
    run.close()
    assert path.is_dir()
    run.cleanup()
    assert not path.exists()


def test_nonzero_batch_returns_records_and_live_scratch(tmp_path: Path):
    binary = make_binary(tmp_path)
    run = run_batch(
        [{"command": "load", "args": ["missing.ttl"]}],
        make_settings(binary, tmp_path),
    )

    assert run.exit_code == 1
    assert run.records[0]["result"]["error"] == "load failed"
    assert run.scratch_path.is_dir()
    run.close()


@pytest.mark.parametrize(
    "commands",
    [
        ["stats"],
        [{"command": "pull", "args": ["https://example.org/graph.ttl"]}],
        [{"command": "serve", "args": []}],
        [{"command": "ingest", "args": ["rows.csv"]}],
        [{"command": "marketplace", "args": ["list"]}],
        [{"command": "stats", "args": ["unexpected"]}],
    ],
)
def test_run_batch_rejects_raw_strings_and_disallowed_commands(
    tmp_path: Path, commands
):
    binary = make_binary(tmp_path)

    with pytest.raises(ConfigurationError):
        run_batch(commands, make_settings(binary, tmp_path))
    assert calls(binary) == []


@pytest.mark.parametrize(
    "path",
    ["/tmp/escape.ttl", "../escape.ttl", "https://example.org/x.ttl", "C:\\x.ttl"],
)
@pytest.mark.parametrize("verb", ["load", "save", "validate", "lint", "plan"])
def test_run_batch_rejects_unsafe_paths(tmp_path: Path, verb: str, path: str):
    binary = make_binary(tmp_path)

    with pytest.raises(ConfigurationError):
        run_batch([{"command": verb, "args": [path]}], make_settings(binary, tmp_path))
    assert calls(binary) == []


def test_run_batch_supports_all_typed_verbs_and_plan_tmp_is_contained(tmp_path: Path):
    binary = make_binary(tmp_path)
    commands = [
        {"command": "load", "args": ["base.ttl"]},
        {"command": "validate", "args": ["base.ttl"]},
        {"command": "lint", "args": ["base.ttl"]},
        {"command": "plan", "args": ["base.ttl"]},
        {"command": "query", "args": "SELECT ?s WHERE { ?s ?p ?o }"},
        {
            "command": "reason",
            "args": ["--profile", "owl-rl", "--certificate", "cert"],
        },
        {"command": "save", "args": ["closure.ttl"]},
        {"command": "shacl", "args": ["shapes.ttl"]},
        {"command": "drift", "args": ["base.ttl", "candidate.ttl"]},
        {
            "command": "convert",
            "args": ["base.ttl", "--to", "ntriples", "--output", "base.nt"],
        },
        {"command": "stats", "args": []},
    ]

    run = run_batch(
        cast(list, commands),
        make_settings(binary, tmp_path),
        input_files={
            "base.ttl": "base",
            "candidate.ttl": "candidate",
            "shapes.ttl": "pass",
        },
    )

    assert run.exit_code == 0
    assert run.records[4]["result"]["argument_count"] == 1
    assert run.profile == "owl-rl"
    assert (run.scratch_path / "cert/asserted.tsv").is_file()
    assert (run.scratch_path / "closure.ttl").is_file()
    assert (run.scratch_path / "base.nt").is_file()
    assert (
        run.scratch_path / "tmp/oo-plan-conservativity-test/source/asserted.tsv"
    ).is_file()
    run.close()


def test_run_batch_timeout_and_malformed_output_retain_diagnostic_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    binary = make_binary(tmp_path)
    settings = make_settings(binary, tmp_path)
    preflight_verifier(settings)
    (binary.parent / "sleep").write_text("1")
    monkeypatch.setattr(verifier_module, "_BATCH_TIMEOUT_SECONDS", 0.05)

    with pytest.raises(ConfigurationError, match="timed out"):
        run_batch([{"command": "stats", "args": []}], settings, retain=True)
    retained = list((tmp_path / "scratch").glob("failed-*"))
    assert len(retained) == 1 and retained[0].is_dir()

    (binary.parent / "sleep").unlink()
    (binary.parent / "bad-output").touch()
    with pytest.raises(ConfigurationError, match="NDJSON"):
        run_batch([{"command": "stats", "args": []}], settings, retain=True)
    assert len(list((tmp_path / "scratch").glob("failed-*"))) == 2


def test_failed_run_cleanup_and_retention_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    binary = make_binary(tmp_path)
    settings = make_settings(binary, tmp_path)
    preflight_verifier(settings)
    (binary.parent / "bad-output").touch()

    with pytest.raises(ConfigurationError, match="NDJSON"):
        run_batch([{"command": "stats", "args": []}], settings)
    assert not list((tmp_path / "scratch").glob("run-*"))
    assert not list((tmp_path / "scratch").glob("failed-*"))

    monkeypatch.setattr(verifier_module, "_FAILED_RUN_LIMIT", 1)
    for _ in range(2):
        with pytest.raises(ConfigurationError, match="NDJSON"):
            run_batch([{"command": "stats", "args": []}], settings, retain=True)
    assert len(list((tmp_path / "scratch").glob("failed-*"))) == 1

    monkeypatch.setattr(verifier_module, "_FAILED_RUN_BYTES", 1)
    with pytest.raises(ConfigurationError, match="NDJSON"):
        run_batch([{"command": "stats", "args": []}], settings, retain=True)
    assert not list((tmp_path / "scratch").glob("failed-*"))


def test_flag_first_commands_are_canonical_and_cannot_bypass_collision_checks(
    tmp_path: Path,
):
    binary = make_binary(tmp_path)
    settings = make_settings(binary, tmp_path)
    commands = [
        {"command": "load", "args": ["base.ttl"]},
        {"command": "save", "args": ["--format", "ntriples", "closure.nt"]},
        {"command": "plan", "args": ["--no-conservativity", "base.ttl"]},
        {"command": "shacl", "args": ["--verified", "shapes.ttl"]},
        {
            "command": "convert",
            "args": ["--to", "ntriples", "--output", "converted.nt", "base.ttl"],
        },
    ]

    run = run_batch(
        commands,
        settings,
        input_files={"base.ttl": "base", "shapes.ttl": "pass"},
    )

    assert run.exit_code == 0
    assert run.records[1]["result"]["path"] == "closure.nt"
    assert (run.scratch_path / "closure.nt").is_file()
    assert (run.scratch_path / "converted.nt").is_file()
    assert not (run.scratch_path / "--format").exists()
    run.close()

    before = len(calls(binary))
    with pytest.raises(ConfigurationError, match="already exists"):
        run_batch(
            [{"command": "save", "args": ["--format", "turtle", "base.ttl"]}],
            settings,
            input_files={"base.ttl": "do not overwrite"},
        )
    assert len(calls(binary)) == before

    with pytest.raises(ConfigurationError, match="more than once"):
        run_batch(
            [
                {"command": "save", "args": ["same.ttl"]},
                {"command": "save", "args": ["--format", "turtle", "same.ttl"]},
            ],
            settings,
        )


def test_nonzero_retained_run_enters_bounded_failed_lifecycle(tmp_path: Path):
    binary = make_binary(tmp_path)

    run = run_batch(
        [{"command": "load", "args": ["missing.ttl"]}],
        make_settings(binary, tmp_path),
        retain=True,
    )

    assert run.exit_code == 1
    assert run.closed is True
    assert run.scratch_path.name.startswith("failed-")
    assert run.scratch_path.is_dir()
    run.cleanup()
    assert not run.scratch_path.exists()
