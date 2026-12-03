import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import OntologySettings, get_ontology_settings

_HELP_TIMEOUT_SECONDS = 15
_STATUS_TIMEOUT_SECONDS = 15
_BATCH_TIMEOUT_SECONDS = 120
_FAILED_RUN_LIMIT = 3
_FAILED_RUN_BYTES = 32 * 1024 * 1024
_FAILED_RUN_TTL_SECONDS = 24 * 60 * 60

_SMOKE_TURTLE = """@prefix ex: <http://example.org/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:Espresso rdfs:subClassOf ex:Coffee .
ex:Coffee rdfs:subClassOf ex:Drink .
ex:myCup a ex:Espresso .
"""


@dataclass(frozen=True)
class VerifierPreflight:
    version: str
    sha256: str
    help_ok: bool = True
    status_ok: bool = True
    batch_ok: bool = True


@dataclass(frozen=True)
class VerifierStatus:
    configured: bool
    digest_ok: bool
    preflight_ok: bool
    version: str | None
    sha256: str | None


@dataclass(frozen=True)
class VerifierProvenance:
    input_snapshot_ids: tuple[str, ...] = ()
    input_export_digests: Mapping[str, str] = field(default_factory=dict)
    shapes_version: str | None = None
    mapping_version: str | None = None

    def as_manifest(self) -> dict[str, Any]:
        def text(value: str, label: str) -> str:
            if (
                not isinstance(value, str)
                or not value.strip()
                or value != value.strip()
                or any(ord(character) < 32 for character in value)
                or "/" in value
                or "\\" in value
            ):
                raise ConfigurationError(f"Verifier provenance {label} is invalid")
            return value

        snapshots = [text(value, "snapshot ID") for value in self.input_snapshot_ids]
        digests: dict[str, str] = {}
        for name, digest in self.input_export_digests.items():
            key = text(name, "export name")
            if not isinstance(digest, str) or not re.fullmatch(
                r"[0-9a-fA-F]{64}", digest
            ):
                raise ConfigurationError("Verifier provenance export digest is invalid")
            digests[key] = digest.lower()
        return {
            "input_snapshot_ids": snapshots,
            "input_export_digests": dict(sorted(digests.items())),
            "shapes_version": (
                text(self.shapes_version, "shapes version")
                if self.shapes_version is not None
                else None
            ),
            "mapping_version": (
                text(self.mapping_version, "mapping version")
                if self.mapping_version is not None
                else None
            ),
        }


@dataclass(frozen=True)
class _PreflightFailure:
    error: str


_PREFLIGHT_CACHE: dict[
    tuple[str | None, str | None, str | None, str],
    VerifierPreflight | _PreflightFailure,
] = {}
_PREFLIGHT_LOCK = threading.Lock()


def reset_verifier_preflight() -> None:
    """Clear the process cache when tests reset ontology settings."""
    with _PREFLIGHT_LOCK:
        _PREFLIGHT_CACHE.clear()


def _settings(settings: OntologySettings | None) -> OntologySettings:
    return settings if settings is not None else get_ontology_settings()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_verifier(settings: OntologySettings | None = None) -> Path:
    settings = _settings(settings)
    if not settings.config_valid:
        raise ConfigurationError("Ontology verifier configuration is invalid")
    if not settings.verifier_path or not settings.verifier_sha256:
        raise ConfigurationError("Ontology verifier path and SHA-256 are required")

    configured = Path(settings.verifier_path)
    if not configured.is_absolute():
        raise ConfigurationError("Ontology verifier path must be absolute")
    try:
        binary = configured.resolve(strict=True)
        file_stat = binary.stat()
    except OSError as exc:
        raise ConfigurationError("Ontology verifier executable is unavailable") from exc
    if not stat.S_ISREG(file_stat.st_mode):
        raise ConfigurationError("Ontology verifier must be a regular file")
    if not file_stat.st_mode & 0o111 or not os.access(binary, os.X_OK):
        raise ConfigurationError("Ontology verifier is not executable")

    actual_digest = _sha256_file(binary)
    if actual_digest != settings.verifier_sha256:
        raise ConfigurationError("Ontology verifier SHA-256 does not match the pin")
    return binary


def _scratch_root(settings: OntologySettings) -> Path:
    try:
        root = settings.verifier_scratch_root.expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise ConfigurationError(
            "Ontology verifier scratch root is unavailable"
        ) from exc
    if not root.is_dir():
        raise ConfigurationError("Ontology verifier scratch root must be a directory")
    return root


def _run_environment(run_dir: Path) -> dict[str, str]:
    home = run_dir / "home"
    temporary = run_dir / "tmp"
    empty_path = run_dir / "bin"
    for directory in (home, temporary, empty_path):
        directory.mkdir(mode=0o700, exist_ok=True)
    environment = {
        "HOME": str(home),
        "TMPDIR": str(temporary),
        "PATH": str(empty_path),
        "OPEN_ONTOLOGIES_STORAGE_MODE": "memory",
    }
    if os.name == "nt" and os.environ.get("SystemRoot"):
        environment["SystemRoot"] = os.environ["SystemRoot"]
    return environment


def _run_process(
    argv: list[str],
    *,
    cwd: Path,
    environment: dict[str, str],
    timeout: float,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            input=stdin,
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ConfigurationError("Ontology verifier subprocess timed out") from exc
    except OSError as exc:
        raise ConfigurationError(
            "Ontology verifier subprocess could not start"
        ) from exc


def _status_version(
    binary: Path,
    run_dir: Path,
    environment: dict[str, str],
    expected_version: str | None,
) -> str:
    process = _run_process(
        [
            str(binary),
            "--no-connect",
            "--data-dir",
            str(run_dir / "status-store"),
            "--json",
            "status",
        ],
        cwd=run_dir,
        environment=environment,
        timeout=_STATUS_TIMEOUT_SECONDS,
    )
    if process.returncode != 0:
        raise ConfigurationError("Ontology verifier status probe failed")
    try:
        result = json.loads(process.stdout)
    except json.JSONDecodeError as exc:
        raise ConfigurationError(
            "Ontology verifier status returned invalid JSON"
        ) from exc
    if not isinstance(result, dict) or result.get("status") != "ok":
        raise ConfigurationError("Ontology verifier status is not ok")
    version = result.get("version")
    if not isinstance(version, str) or not version:
        raise ConfigurationError("Ontology verifier status has no version")
    if expected_version is not None and version != expected_version:
        raise ConfigurationError("Ontology verifier version does not match the pin")
    return version


def _parse_records(
    stdout: str, commands: list[dict[str, Any]], exit_code: int
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ConfigurationError(
                "Ontology verifier batch returned invalid NDJSON"
            ) from exc
        if not isinstance(record, dict) or not isinstance(record.get("result"), dict):
            raise ConfigurationError(
                "Ontology verifier batch record has an invalid shape"
            )
        seq = record.get("seq")
        if seq != len(records) or seq >= len(commands):
            raise ConfigurationError(
                "Ontology verifier batch record sequence is invalid"
            )
        if record.get("command") != commands[seq]["command"]:
            raise ConfigurationError(
                "Ontology verifier batch command record is inconsistent"
            )
        records.append(record)
    if exit_code == 0 and len(records) != len(commands):
        raise ConfigurationError("Ontology verifier batch output is incomplete")
    return records


def _invoke_batch(
    binary: Path,
    run_dir: Path,
    commands: list[dict[str, Any]],
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]]]:
    process = _run_process(
        [
            str(binary),
            "--no-connect",
            "--data-dir",
            str(run_dir / "store"),
            "--json",
            "batch",
            "--bail",
            "-",
        ],
        cwd=run_dir,
        environment=_run_environment(run_dir),
        timeout=_BATCH_TIMEOUT_SECONDS,
        stdin=json.dumps(commands),
    )
    return process, _parse_records(process.stdout, commands, process.returncode)


def _cache_key(
    settings: OntologySettings,
) -> tuple[str | None, str | None, str | None, str]:
    return (
        settings.verifier_path,
        settings.verifier_sha256,
        settings.verifier_version,
        str(settings.verifier_scratch_root),
    )


def _run_preflight(settings: OntologySettings) -> VerifierPreflight:
    binary = resolve_verifier(settings)
    root = _scratch_root(settings)
    try:
        with tempfile.TemporaryDirectory(prefix="preflight-", dir=root) as temporary:
            run_dir = Path(temporary)
            run_dir.chmod(0o700)
            environment = _run_environment(run_dir)
            help_process = _run_process(
                [str(binary), "--help"],
                cwd=run_dir,
                environment=environment,
                timeout=_HELP_TIMEOUT_SECONDS,
            )
            if (
                help_process.returncode != 0
                or "batch" not in help_process.stdout.lower()
            ):
                raise ConfigurationError("Ontology verifier help probe failed")

            version = _status_version(
                binary, run_dir, environment, settings.verifier_version
            )
            (run_dir / "smoke.ttl").write_text(_SMOKE_TURTLE)
            commands = [
                {"command": "load", "args": ["smoke.ttl"]},
                {"command": "reason", "args": ["--profile", "rdfs"]},
                {"command": "stats", "args": []},
            ]
            process, records = _invoke_batch(binary, run_dir, commands)
            if process.returncode != 0:
                raise ConfigurationError("Ontology verifier smoke batch failed")
            load = records[0]["result"]
            reason = records[1]["result"]
            stats = records[2]["result"]
            if load.get("ok") is not True or load.get("triples_loaded") != 3:
                raise ConfigurationError("Ontology verifier smoke load failed")
            if (
                reason.get("fixpoint_reached") is not True
                or not isinstance(reason.get("inferred_count"), int)
                or reason["inferred_count"] < 1
            ):
                raise ConfigurationError("Ontology verifier smoke reasoning failed")
            if stats.get("triples") != reason.get("final_triples"):
                raise ConfigurationError(
                    "Ontology verifier smoke stats are inconsistent"
                )
            return VerifierPreflight(
                version=version,
                sha256=settings.verifier_sha256 or "",
            )
    except ConfigurationError:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise ConfigurationError("Ontology verifier preflight failed") from exc


def preflight_verifier(
    settings: OntologySettings | None = None,
) -> VerifierPreflight:
    settings = _settings(settings)
    key = _cache_key(settings)
    with _PREFLIGHT_LOCK:
        cached = _PREFLIGHT_CACHE.get(key)
        if isinstance(cached, VerifierPreflight):
            return cached
        if isinstance(cached, _PreflightFailure):
            raise ConfigurationError(cached.error)
        try:
            result = _run_preflight(settings)
        except ConfigurationError as exc:
            _PREFLIGHT_CACHE[key] = _PreflightFailure(str(exc))
            raise
        _PREFLIGHT_CACHE[key] = result
        return result


def get_verifier_status(
    settings: OntologySettings | None = None,
) -> VerifierStatus:
    settings = _settings(settings)
    configured = bool(
        settings.config_valid
        and settings.verifier_path
        and settings.verifier_sha256
        and Path(settings.verifier_path).is_absolute()
    )
    if not configured:
        return VerifierStatus(False, False, False, settings.verifier_version, None)
    try:
        resolve_verifier(settings)
    except ConfigurationError:
        return VerifierStatus(True, False, False, settings.verifier_version, None)
    try:
        preflight = preflight_verifier(settings)
    except ConfigurationError:
        return VerifierStatus(
            True, True, False, settings.verifier_version, settings.verifier_sha256
        )
    return VerifierStatus(
        True,
        True,
        True,
        preflight.version,
        settings.verifier_sha256,
    )


@dataclass(frozen=True)
class VerifierCommand:
    command: str
    args: tuple[str, ...] = ()


@dataclass
class VerifierRun:
    scratch_path: Path
    records: list[dict[str, Any]]
    exit_code: int
    stdout: str
    stderr: str
    tool_version: str
    tool_sha256: str
    profile: str | None
    retain: bool = False
    closed: bool = False
    provenance: VerifierProvenance = field(default_factory=VerifierProvenance)

    @property
    def path(self) -> Path:
        return self.scratch_path

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if not self.retain:
            self.cleanup()

    def cleanup(self) -> None:
        self.closed = True
        if self.scratch_path.exists():
            shutil.rmtree(self.scratch_path)


_ALLOWED_COMMANDS = {
    "load",
    "save",
    "stats",
    "query",
    "validate",
    "lint",
    "reason",
    "shacl",
    "plan",
    "drift",
    "convert",
}
_SINGLE_PATH_COMMANDS = {"load", "save", "validate", "lint", "plan"}
_FORMAT_RE = re.compile(r"[A-Za-z0-9_-]+")


def _relative_path(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or "\\" in value
        or value.startswith("-")
    ):
        raise ConfigurationError("Verifier paths must be non-empty relative paths")
    windows = PureWindowsPath(value)
    posix = PurePosixPath(value)
    if (
        posix.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or urlsplit(value).scheme
        or value.startswith("//")
        or ".." in posix.parts
    ):
        raise ConfigurationError("Verifier paths must remain beneath the run directory")
    normalized = str(posix)
    if normalized in {"", "."}:
        raise ConfigurationError("Verifier path must name a file or directory")
    return normalized


def _format(value: str) -> str:
    if not _FORMAT_RE.fullmatch(value):
        raise ConfigurationError("Verifier format contains invalid characters")
    return value


def _parse_arguments(name: str, args: list[str]) -> list[str]:
    if name == "query":
        if len(args) != 1 or not args[0].strip() or "\x00" in args[0]:
            raise ConfigurationError("Verifier query requires one SPARQL string")
        return args
    if name == "stats":
        if args:
            raise ConfigurationError("Verifier stats takes no arguments")
        return []
    if name in _SINGLE_PATH_COMMANDS and name not in {"save", "plan"}:
        # A load may name more than one document: a schema is loaded together
        # with the data it describes (``candidate.ttl`` with ``schema.ttl``),
        # and the semantic review's own batches already ask for that.
        if not args:
            raise ConfigurationError(f"Verifier {name} requires a path")
        return [_relative_path(value) for value in args]
    if name == "drift":
        if len(args) != 2:
            raise ConfigurationError("Verifier drift requires two paths")
        return [_relative_path(args[0]), _relative_path(args[1])]

    value_flags = {
        "save": {"--format"},
        "reason": {"--profile", "--certificate"},
        "convert": {"--to", "--output"},
    }.get(name, set())
    boolean_flags = {"shacl": {"--verified"}, "plan": {"--no-conservativity"}}.get(
        name, set()
    )
    positional: list[str] = []
    options: list[tuple[str, str | None]] = []
    index = 0
    while index < len(args):
        value = args[index]
        if value in boolean_flags:
            options.append((value, None))
            index += 1
        elif value in value_flags:
            if index + 1 >= len(args):
                raise ConfigurationError(f"Verifier {name} flag {value} needs a value")
            options.append((value, args[index + 1]))
            index += 2
        elif value.startswith("--"):
            raise ConfigurationError(f"Verifier {name} flag is not allowed: {value}")
        else:
            positional.append(value)
            index += 1

    expected_positionals = {
        "save": 1,
        "reason": 0,
        "shacl": 1,
        "plan": 1,
        "convert": 1,
    }.get(name)
    if expected_positionals is None or len(positional) != expected_positionals:
        raise ConfigurationError(f"Verifier {name} arguments are invalid")

    result = [_relative_path(value) for value in positional]
    for flag, flag_value in options:
        if flag_value is None:
            result.append(flag)
            continue
        if flag in {"--certificate", "--output"}:
            flag_value = _relative_path(flag_value)
        elif flag in {"--format", "--to"}:
            flag_value = _format(flag_value)
        result.extend([flag, flag_value])

    if name == "reason" and "--profile" in result:
        profile = result[result.index("--profile") + 1]
        if profile not in {"rdfs", "owl-rl", "owl-rl-ext", "owl-dl"}:
            raise ConfigurationError("Verifier reasoning profile is not supported")
        if profile == "owl-dl" and "--certificate" in result:
            raise ConfigurationError(
                "Verifier owl-dl cannot emit a derivation certificate"
            )
    if name == "convert" and "--to" not in result:
        raise ConfigurationError("Verifier convert requires --to")
    return result


def _normalize_commands(
    commands: Iterable[VerifierCommand | Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if isinstance(commands, (str, bytes)):
        raise ConfigurationError("Verifier commands must use the typed command builder")
    normalized: list[dict[str, Any]] = []
    try:
        supplied = list(commands)
    except TypeError as exc:
        raise ConfigurationError("Verifier commands must be iterable") from exc
    if not supplied:
        raise ConfigurationError("Verifier batch must contain at least one command")
    for item in supplied:
        name: Any
        if isinstance(item, VerifierCommand):
            name = item.command
            raw_args: Any = item.args
        elif isinstance(item, Mapping):
            name = item.get("command")
            raw_args = item.get("args", [])
        else:
            raise ConfigurationError(
                "Verifier commands must be typed objects or mappings"
            )
        if name not in _ALLOWED_COMMANDS:
            raise ConfigurationError("Verifier command is not allowlisted")
        if isinstance(raw_args, str):
            args = [raw_args]
        elif isinstance(raw_args, (list, tuple)) and all(
            isinstance(value, str) for value in raw_args
        ):
            args = list(raw_args)
        else:
            raise ConfigurationError("Verifier command arguments must be strings")
        normalized.append({"command": name, "args": _parse_arguments(name, args)})
    return normalized


def _command_paths(commands: list[dict[str, Any]]) -> Iterable[str]:
    for command in commands:
        name = command["command"]
        args = command["args"]
        if name in _SINGLE_PATH_COMMANDS or name == "shacl":
            yield args[0]
        elif name == "drift":
            yield from args[:2]
        elif name == "reason" and "--certificate" in args:
            yield args[args.index("--certificate") + 1]
        elif name == "convert":
            yield args[0]
            if "--output" in args:
                yield args[args.index("--output") + 1]


def _resolve_beneath(run_dir: Path, relative: str) -> Path:
    try:
        resolved = (run_dir / relative).resolve(strict=False)
        resolved.relative_to(run_dir.resolve())
    except (OSError, ValueError) as exc:
        raise ConfigurationError("Verifier path escapes the run directory") from exc
    if resolved == run_dir.resolve():
        raise ConfigurationError("Verifier path must name a file or directory")
    return resolved


def _stage_inputs(run_dir: Path, input_files: Mapping[str, str | bytes]) -> None:
    for supplied_name, content in input_files.items():
        relative = _relative_path(supplied_name)
        destination = _resolve_beneath(run_dir, relative)
        try:
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if isinstance(content, str):
                destination.write_text(content)
            elif isinstance(content, bytes):
                destination.write_bytes(content)
            else:
                raise ConfigurationError(
                    "Verifier input contents must be text or bytes"
                )
        except OSError as exc:
            raise ConfigurationError("Verifier input could not be staged") from exc


def _check_output_paths(run_dir: Path, commands: list[dict[str, Any]]) -> None:
    outputs: list[str] = []
    for command in commands:
        name = command["command"]
        args = command["args"]
        if name == "save":
            outputs.append(args[0])
        elif name == "reason" and "--certificate" in args:
            outputs.append(args[args.index("--certificate") + 1])
        elif name == "convert" and "--output" in args:
            outputs.append(args[args.index("--output") + 1])
    seen: set[str] = set()
    for output in outputs:
        if output in seen:
            raise ConfigurationError("Verifier output path is declared more than once")
        seen.add(output)
        path = _resolve_beneath(run_dir, output)
        if path.exists() or path.is_symlink():
            raise ConfigurationError("Verifier output path already exists")


def _run_profile(commands: list[dict[str, Any]]) -> str | None:
    profiles = {
        command["args"][command["args"].index("--profile") + 1]
        if "--profile" in command["args"]
        else "rdfs"
        for command in commands
        if command["command"] == "reason"
    }
    if len(profiles) > 1:
        raise ConfigurationError("Verifier run cannot mix reasoning profiles")
    return next(iter(profiles), None)


def _directory_size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += (Path(root) / name).lstat().st_size
            except OSError:
                continue
    return total


def _prune_failed_runs(root: Path) -> int:
    try:
        failed = [path for path in root.glob("failed-*") if path.is_dir()]
        failed.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
        retained_size = 0
        removed = 0
        now = time.time()
        for index, path in enumerate(failed):
            size = _directory_size(path)
            expired = now - path.stat().st_mtime > _FAILED_RUN_TTL_SECONDS
            if (
                expired
                or index >= _FAILED_RUN_LIMIT
                or retained_size + size > _FAILED_RUN_BYTES
            ):
                shutil.rmtree(path)
                removed += 1
            else:
                retained_size += size
        return removed
    except OSError as exc:
        raise ConfigurationError("Verifier failed-run cleanup failed") from exc


def cleanup_failed_runs(settings: OntologySettings | None = None) -> int:
    """Prune expired and over-limit failed runs without touching live runs."""
    return _prune_failed_runs(_scratch_root(_settings(settings)))


def _finish_failed_run(run_dir: Path, root: Path, retain: bool) -> Path:
    if not retain:
        shutil.rmtree(run_dir, ignore_errors=True)
        return run_dir
    failed_path = root / f"failed-{run_dir.name.removeprefix('run-')}"
    if failed_path.exists():
        failed_path = root / f"{failed_path.name}-{time.time_ns()}"
    run_dir.rename(failed_path)
    _prune_failed_runs(root)
    return failed_path


def _fail_run(run: VerifierRun) -> None:
    failed_path = _finish_failed_run(run.scratch_path, run.scratch_path.parent, True)
    run.scratch_path = failed_path
    run.closed = True


def run_batch(
    commands: Iterable[VerifierCommand | Mapping[str, Any]],
    settings: OntologySettings | None = None,
    retain: bool = False,
    *,
    input_files: Mapping[str, str | bytes] | None = None,
    provenance: VerifierProvenance | None = None,
) -> VerifierRun:
    settings = _settings(settings)
    normalized = _normalize_commands(commands)
    profile = _run_profile(normalized)
    provenance = provenance or VerifierProvenance()
    provenance.as_manifest()
    preflight = preflight_verifier(settings)
    binary = resolve_verifier(settings)
    root = _scratch_root(settings)
    run_dir: Path | None = None
    try:
        run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=root))
        run_dir.chmod(0o700)
        _stage_inputs(run_dir, input_files or {})
        for relative in _command_paths(normalized):
            _resolve_beneath(run_dir, relative)
        _check_output_paths(run_dir, normalized)
    except ConfigurationError:
        if run_dir is not None:
            _finish_failed_run(run_dir, root, retain)
        raise
    except OSError as exc:
        if run_dir is not None:
            _finish_failed_run(run_dir, root, retain)
        raise ConfigurationError(
            "Verifier run directory could not be prepared"
        ) from exc

    try:
        process, records = _invoke_batch(binary, run_dir, normalized)
    except ConfigurationError:
        _finish_failed_run(run_dir, root, retain)
        raise
    run = VerifierRun(
        scratch_path=run_dir,
        records=records,
        exit_code=process.returncode,
        stdout=process.stdout,
        stderr=process.stderr,
        tool_version=preflight.version,
        tool_sha256=preflight.sha256,
        profile=profile,
        retain=retain,
        provenance=provenance,
    )
    if run.exit_code != 0 and run.retain:
        _fail_run(run)
    return run


def _artifact_source(run_dir: Path, relative: str) -> Path:
    current = run_dir
    try:
        for part in PurePosixPath(relative).parts:
            current = current / part
            if current.is_symlink():
                raise ConfigurationError("Verifier artifacts may not contain symlinks")
        source = _resolve_beneath(run_dir, relative)
        source_stat = source.lstat()
    except OSError as exc:
        raise ConfigurationError("Verifier artifact is missing") from exc
    if not stat.S_ISREG(source_stat.st_mode):
        raise ConfigurationError("Verifier artifact must be a regular file")
    return source


def _commit_artifacts(
    run: VerifierRun,
    destination: Path,
    names: Iterable[str],
) -> dict[str, Any]:
    if isinstance(names, (str, bytes)):
        raise ConfigurationError("Verifier artifact names must be a sequence")
    provenance = run.provenance.as_manifest()
    run_dir = run.scratch_path.resolve()
    destination_path = Path(destination).expanduser()
    if destination_path.is_symlink():
        raise ConfigurationError("Verifier artifact destination may not be a symlink")
    try:
        resolved_destination = destination_path.resolve(strict=False)
    except OSError as exc:
        raise ConfigurationError(
            "Verifier artifact destination is unavailable"
        ) from exc
    if resolved_destination.is_relative_to(run_dir):
        raise ConfigurationError(
            "Verifier artifact destination must be outside scratch"
        )
    if resolved_destination.exists() or resolved_destination.is_symlink():
        raise ConfigurationError("Verifier artifact destination already exists")

    normalized_names: list[str] = []
    sources: list[tuple[str, Path, int, str]] = []
    for supplied_name in names:
        relative = _relative_path(supplied_name)
        if relative in normalized_names:
            raise ConfigurationError("Duplicate verifier artifact name")
        normalized_names.append(relative)
        source = _artifact_source(run_dir, relative)
        sources.append((relative, source, source.stat().st_size, _sha256_file(source)))
    if not sources:
        raise ConfigurationError("Verifier handoff requires at least one artifact")

    staging: Path | None = None
    try:
        resolved_destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        staging = Path(
            tempfile.mkdtemp(
                prefix=".ontology-handoff-", dir=resolved_destination.parent
            )
        )
        staging.chmod(0o700)
        artifacts: list[dict[str, Any]] = []
        for relative, source, size, expected_digest in sources:
            target = _resolve_beneath(staging, relative)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with source.open("rb") as source_stream, target.open("xb") as target_stream:
                shutil.copyfileobj(source_stream, target_stream)
            if target.stat().st_size != size or _sha256_file(target) != expected_digest:
                raise ConfigurationError(
                    "Verifier artifact copy failed digest verification"
                )
            artifacts.append(
                {"name": relative, "size": size, "sha256": expected_digest}
            )
        if resolved_destination.exists() or resolved_destination.is_symlink():
            raise ConfigurationError("Verifier artifact destination already exists")
        os.replace(staging, resolved_destination)
        staging = None
    except ConfigurationError:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        raise
    except OSError as exc:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        raise ConfigurationError(
            "Verifier artifact handoff could not be committed"
        ) from exc

    return {
        "tool_version": run.tool_version,
        "tool_sha256": run.tool_sha256,
        "profile": run.profile,
        "provenance": provenance,
        "artifacts": artifacts,
    }


def retain_artifacts(
    run: VerifierRun,
    destination: Path,
    names: Iterable[str],
) -> dict[str, Any]:
    if run.closed:
        raise ConfigurationError("Verifier run is closed")
    try:
        return _commit_artifacts(run, destination, names)
    except ConfigurationError:
        _fail_run(run)
        raise
    except OSError as exc:
        _fail_run(run)
        raise ConfigurationError("Verifier artifact handoff failed") from exc
