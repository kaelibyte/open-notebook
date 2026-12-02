"""Offline replay of an archived verification bundle (#25, step 9/9).

An operator has to be able to take a released archive to an air-gapped machine
with the pinned Open Ontologies assets and reproduce the review that approved
it, without the Open Notebook database, the import collection, or the network.
This module does that in three separable steps, each of which reports its
outcome rather than raising past the first failure:

``check_archive``
    Re-hashes every member of the archive against its manifest and against the
    export digests, and reports the snapshot ids, scope and tool/profile
    metadata it carries. A tampered archive stops here.

``replay_checks``
    Runs the same verifier batches the semantic review ran — a plan against the
    baseline, a SHACL validation, and both ``owl-rl`` closures with a
    derivation certificate — from the archived ``base.ttl``,
    ``candidate.ttl``, ``schema.ttl`` and ``shapes.ttl``. The verdicts are read
    from the parsed records, exactly as the review reads them, so a replay that
    disagrees with the archived verdicts is reported as a disagreement.

``verify_certificate``
    Runs the independent ``oo-cert`` checker over the archived certificate. It
    accepts a supported certificate and rejects a modified one. A missing
    checker, or an unsupported platform, is reported as ``unsupported`` — never
    as a pass — so an unverifiable certificate is visible as unresolved.

Nothing here writes to the database, and nothing here parses a request body: an
operator runs it from the command line against a directory they extracted.
"""

from __future__ import annotations

import json
import platform
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology import archive as archive_module
from open_notebook.ontology.config import OntologySettings
from open_notebook.ontology.verifier import (
    VerifierCommand,
    VerifierProvenance,
    VerifierRun,
    preflight_verifier,
    run_batch,
)

#: ``format`` of a replay report.
REPLAY_FORMAT = "racn-replay-report/1"

#: Outcomes a replay step reports. ``unsupported`` is distinct from ``failed``:
#: it means the check could not be made, not that it was made and did not hold.
PASSED = "passed"
FAILED = "failed"
UNSUPPORTED = "unsupported"

#: The reasoning profile a closure comparison is only meaningful under.
PROFILE = "owl-rl"


def host_platform() -> str:
    """The name the verifier lock uses for this machine."""
    machine = platform.machine().lower()
    if sys.platform == "linux" and machine in {"x86_64", "amd64"}:
        return "linux-x86_64"
    if sys.platform == "darwin" and machine in {"arm64", "aarch64"}:
        return "darwin-aarch64"
    if sys.platform == "darwin" and machine == "x86_64":
        return "darwin-x86_64"
    if sys.platform in {"win32", "cygwin"} and machine in {"x86_64", "amd64"}:
        return "windows-x86_64"
    return f"{sys.platform}-{machine}"


@dataclass
class ReplayReport:
    """What one offline replay found, step by step."""

    format: str = REPLAY_FORMAT
    archive_dir: str = ""
    archive_sha256: str | None = None
    snapshot: dict[str, Any] = field(default_factory=dict)
    archive: dict[str, Any] = field(default_factory=dict)
    checks: list[dict[str, Any]] = field(default_factory=list)
    certificate: dict[str, Any] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True only when every step passed and nothing was left unresolved."""
        if self.problems or not self.checks or not self.certificate:
            return False
        if any(check["status"] != PASSED for check in self.checks):
            return False
        return self.certificate.get("status") == PASSED

    @property
    def supported(self) -> bool:
        """True when nothing failed, counting an unresolved check as a gap."""
        if self.problems:
            return False
        if any(check["status"] == FAILED for check in self.checks):
            return False
        return self.certificate.get("status") != FAILED

    def as_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "archive_dir": self.archive_dir,
            "archive_sha256": self.archive_sha256,
            "snapshot": self.snapshot,
            "archive": self.archive,
            "checks": self.checks,
            "certificate": self.certificate,
            "problems": self.problems,
            "ok": self.ok,
            "supported": self.supported,
        }


def _record(run: VerifierRun, command: str) -> dict[str, Any]:
    for record in run.records:
        if record.get("command") == command:
            result = record.get("result")
            return dict(result) if isinstance(result, dict) else {}
    return {}


def _shacl_verdict(result: Mapping[str, Any]) -> tuple[str, str | None]:
    """A SHACL run passes only on an explicit ``conforms`` true."""
    if "error" in result:
        return FAILED, str(result.get("error"))
    if result.get("conforms") is not True:
        violations = result.get("violation_count")
        return FAILED, f"the candidate does not conform (violations: {violations})"
    return PASSED, None


def _reasoning_verdict(result: Mapping[str, Any]) -> tuple[str, str | None]:
    if "error" in result:
        return FAILED, str(result.get("error"))
    if result.get("fixpoint_reached") is not True:
        return FAILED, "reasoning did not reach a fixpoint"
    if (result.get("profile_used") or PROFILE) != PROFILE:
        return FAILED, f"reasoning ran under {result.get('profile_used')!r}"
    return PASSED, None


def _plan_verdict(result: Mapping[str, Any]) -> tuple[str, str | None]:
    """Judge the plan exactly as the review did.

    The review's plan check passes whenever a risk score was reported, and a
    high score is handled by requiring an explicit acknowledgement at approval
    time — ``SemanticReview.gate_problems`` does not forbid it. A replay that
    applied a stricter rule would fail an acknowledged, publishable release and
    report a spurious disagreement with its own review.
    """
    if "error" in result:
        return FAILED, str(result.get("error"))
    risk = result.get("risk_score")
    if risk not in {"low", "medium", "high"}:
        return FAILED, f"the plan reported no usable risk score: {risk!r}"
    return PASSED, None


def check_archive(directory: Path) -> tuple[archive_module.ArchiveContents, list[str]]:
    """Re-hash an archive, and report every mismatch rather than raising it."""
    try:
        contents = archive_module.verify_archive(directory)
    except archive_module.ArchiveError as exc:
        return archive_module.ArchiveContents(manifest={}, problems=[str(exc)]), [
            str(exc)
        ]
    return contents, list(contents.problems)


def _stage_files(contents: archive_module.ArchiveContents) -> dict[str, bytes]:
    """The verifier inputs an archive carries, under their controlled names."""
    files: dict[str, bytes] = {}
    for name in ("base.ttl", "candidate.ttl", "schema.ttl", "shapes.ttl"):
        data = contents.members.get(name)
        if data is None:
            raise ConfigurationError(
                f"the archive carries no {name}; it cannot be replayed offline"
            )
        files[name] = data
    baseline_schema = contents.members.get(archive_module.BASELINE_SCHEMA_MEMBER)
    if baseline_schema is not None:
        files[archive_module.BASELINE_SCHEMA_MEMBER] = baseline_schema
    return files


def replay_checks(
    contents: archive_module.ArchiveContents,
    settings: OntologySettings,
    *,
    provenance: VerifierProvenance | None = None,
) -> list[dict[str, Any]]:
    """Re-run the semantic checks the review ran, from archived documents."""
    try:
        files = _stage_files(contents)
    except ConfigurationError as exc:
        return [
            {"check": "inputs", "status": UNSUPPORTED, "reason": str(exc)},
        ]
    provenance = provenance or VerifierProvenance(
        input_snapshot_ids=tuple(
            str(item)
            for item in (
                contents.active_snapshot_id,
                contents.snapshot_id,
            )
            if item
        ),
        input_export_digests=dict(contents.manifest.get("export_digests") or {}),
        shapes_version=(contents.manifest.get("snapshot") or {}).get("shapes_version"),
        mapping_version=(contents.manifest.get("snapshot") or {}).get(
            "mapping_version"
        ),
    )
    checks: list[dict[str, Any]] = []

    def run(
        name: str,
        commands: Sequence[VerifierCommand | Mapping[str, Any]],
        verdict: Any,
        command: str,
    ) -> dict[str, Any]:
        try:
            batch = run_batch(
                commands,
                settings,
                input_files=files,
                provenance=provenance,
            )
        except ConfigurationError as exc:
            return {"check": name, "status": UNSUPPORTED, "reason": str(exc)}
        try:
            if batch.exit_code != 0:
                return {
                    "check": name,
                    "status": FAILED,
                    "reason": (batch.stderr or "").strip()[:500]
                    or "the verifier exited non-zero",
                }
            result = _record(batch, command)
            status, reason = (
                verdict(result)
                if result
                else (
                    FAILED,
                    f"the {command} command produced no record",
                )
            )
            entry: dict[str, Any] = {"check": name, "status": status}
            if reason:
                entry["reason"] = reason
            return entry
        finally:
            try:
                batch.close()
            except OSError:
                pass

    checks.append(
        run(
            "plan",
            [
                {"command": "load", "args": ["base.ttl"]},
                {"command": "plan", "args": ["candidate.ttl"]},
            ],
            _plan_verdict,
            "plan",
        )
    )
    checks.append(
        run(
            "shacl",
            [
                {"command": "load", "args": ["candidate.ttl"]},
                {"command": "shacl", "args": ["shapes.ttl"]},
            ],
            _shacl_verdict,
            "shacl",
        )
    )
    # Each reasoning batch loads its own snapshot's assertions together with
    # the ontology axioms, exactly as the review does: reasoning over the
    # assertions alone would drop the TBox and produce a closure that is not
    # the one the review compared. The archive carries the export's merged
    # ``schema.ttl`` (baseline and candidate axioms), which is the document the
    # stored export digests cover.
    # The baseline reasons under its own axioms, as the review does: the
    # candidate's axioms would carry the candidate's TBox change into the
    # baseline closure and hide it from the comparison.
    baseline_schema = (
        archive_module.BASELINE_SCHEMA_MEMBER
        if archive_module.BASELINE_SCHEMA_MEMBER in files
        else "schema.ttl"
    )
    for name, source, axioms in (
        ("base_reasoning", "base.ttl", baseline_schema),
        ("candidate_reasoning", "candidate.ttl", "schema.ttl"),
    ):
        checks.append(
            run(
                name,
                [
                    # This build's ``load`` takes one path, so the axioms are
                    # loaded in their own command before reasoning, which is
                    # how ``semantic_review.review_commands`` stages them.
                    {"command": "load", "args": [source]},
                    {"command": "load", "args": [axioms]},
                    {"command": "reason", "args": ["--profile", PROFILE]},
                ],
                _reasoning_verdict,
                "reason",
            )
        )
    return checks


def find_checker(settings: OntologySettings | None = None) -> Path | None:
    """The configured ``oo-cert`` checker, or ``None`` when it is not available."""
    import os

    raw = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_CERT_CHECKER_PATH", "").strip()
    if not raw and settings is not None:
        raw = str(getattr(settings, "cert_checker_path", "") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_file():
        return None
    return path


@dataclass(frozen=True)
class CheckerVerdict:
    status: str
    reason: str | None = None
    output: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "output": self.output,
        }


def _run_checker(checker: Path, asserted: Path, derivations: Path) -> CheckerVerdict:
    try:
        completed = subprocess.run(
            [str(checker), str(asserted), str(derivations)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckerVerdict(UNSUPPORTED, f"the checker could not be run: {exc}")
    output: dict[str, Any] | None = None
    try:
        parsed = json.loads(completed.stdout or "{}")
        output = parsed if isinstance(parsed, dict) else None
    except ValueError:
        output = None
    if completed.returncode == 0 and (output or {}).get("ok") is not False:
        return CheckerVerdict(PASSED, None, output)
    reason = (completed.stderr or "").strip()[:500] or (
        "the checker rejected the certificate"
    )
    return CheckerVerdict(FAILED, reason, output)


def verify_certificate(
    contents: archive_module.ArchiveContents,
    checker: Path | None,
    *,
    tamper_probe: bool = True,
) -> dict[str, Any]:
    """Verify the archived certificate, and prove a modified one is rejected.

    ``tamper_probe`` makes the replay do what the acceptance criteria ask: after
    the archived certificate verifies, a synthetically modified copy of its
    derivations must be rejected. Without a checker both the positive and the
    tampered result are reported ``unsupported``, never ``passed``.
    """
    certificate = contents.certificate
    status = str(certificate.get("status") or "absent")
    if status != "emitted":
        return {
            "status": UNSUPPORTED,
            "reason": (
                certificate.get("reason")
                or "the archived run emitted no derivation certificate"
            ),
            "positive": None,
            "tampered": None,
        }
    # A sound certificate proves a consequence of *its own* asserted graph. If
    # it was produced from a different run, it proves nothing about this
    # release however well it verifies, so the asserted graph is checked
    # against the archived candidate before the certificate is trusted.
    binding = _certificate_binding(contents)
    if binding["status"] != PASSED:
        return {
            "status": binding["status"],
            "reason": binding["reason"],
            "positive": None,
            "tampered": None,
            "binding": binding,
        }
    asserted = contents.members.get("cert/asserted.tsv")
    derivations = contents.members.get("cert/derivations.tsv")
    if asserted is None or derivations is None:
        return {
            "status": UNSUPPORTED,
            "reason": "the archived certificate is incomplete",
            "positive": None,
            "tampered": None,
        }
    if checker is None:
        return {
            "status": UNSUPPORTED,
            "reason": (
                "no oo-cert checker is configured or available for this platform; "
                "the certificate is retained but unresolved"
            ),
            "positive": None,
            "tampered": None,
        }
    import tempfile

    with tempfile.TemporaryDirectory(prefix="oo-cert-") as scratch:
        root = Path(scratch)
        asserted_path = root / "asserted.tsv"
        asserted_path.write_bytes(asserted)
        derivations_path = root / "derivations.tsv"
        derivations_path.write_bytes(derivations)
        positive = _run_checker(checker, asserted_path, derivations_path)
        result: dict[str, Any] = {
            "status": positive.status,
            "reason": positive.reason,
            "positive": positive.as_dict(),
            "tampered": None,
            "checker": {
                "path": str(checker),
                "sha256": sha256_file(checker),
                "platform": host_platform(),
            },
        }
        if not tamper_probe or positive.status != PASSED:
            return result
        tampered = root / "tampered.tsv"
        tampered.write_bytes(_mutate(derivations))
        probe = _run_checker(checker, asserted_path, tampered)
        result["tampered"] = probe.as_dict()
        if probe.status != FAILED:
            result["status"] = FAILED
            result["reason"] = (
                "a synthetically modified certificate was not rejected, so the "
                "checker does not establish soundness for this bundle"
            )
        return result


#: Turtle keywords that stand for a full IRI.
_TURTLE_KEYWORDS = {"a": "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"}

_PREFIX_DECLARATION = re.compile(r"@prefix\s+([A-Za-z][\w.-]*):\s*<([^>]+)>\s*\.")
_PREFIXED_NAME = re.compile(r"(?<![\w<>/:#])([A-Za-z][\w.-]*):([A-Za-z_][\w.-]*)")


def _iri_terms(data: bytes) -> set[str]:
    """Every IRI a Turtle or TSV document mentions, expanded to its full form.

    A real export writes ``a racn:ontology_assertion`` and other prefixed
    names, while a certificate's asserted table uses full IRIs. Comparing the
    literal text would report terms the candidate plainly contains as unknown,
    so both are expanded: ``a`` becomes ``rdf:type`` and every declared
    ``@prefix`` is substituted.
    """
    text = data.decode("utf-8", errors="replace")
    terms: set[str] = set(re.findall(r"<([^<>\s]+)>", text))
    prefixes = dict(_PREFIX_DECLARATION.findall(text))
    for name, local in _PREFIXED_NAME.findall(text):
        namespace = prefixes.get(name)
        if namespace is not None:
            terms.add(f"{namespace}{local}")
    for keyword, iri in _TURTLE_KEYWORDS.items():
        if re.search(rf"(?<![\w<]){keyword}(?![\w>])", text):
            terms.add(iri)
    return terms


def _certificate_binding(contents: archive_module.ArchiveContents) -> dict[str, Any]:
    """Check the archived certificate's assertions belong to this candidate.

    The asserted table names the IRIs the proof starts from. Every one of them
    must appear in the archived ``candidate.ttl`` or ``schema.ttl``, and the
    candidate must contribute at least one: a certificate from another corpus
    would otherwise verify perfectly while proving a theorem about a different
    set of records.
    """
    asserted = contents.members.get("cert/asserted.tsv")
    candidate = contents.members.get("candidate.ttl")
    schema = contents.members.get("schema.ttl") or b""
    if asserted is None or candidate is None:
        return {
            "status": UNSUPPORTED,
            "reason": "the archive does not carry both a certificate and a candidate",
        }
    # The asserted table holds whole triples, one per line, with tab-separated
    # subject/predicate/object. Comparing only the set of terms would accept a
    # certificate that uses the same vocabulary to assert something else
    # (``b parent a`` for ``a parent b``), and the checker would then prove a
    # consequence of a graph this release does not contain.
    asserted_triples = _asserted_triples(asserted)
    if not asserted_triples:
        return {
            "status": UNSUPPORTED,
            "reason": "the archived certificate asserts no triple, so it cannot be bound",
        }
    known = _graph_triples(candidate) | _graph_triples(schema)
    missing = sorted(triple for triple in asserted_triples if triple not in known)
    if missing:
        return {
            "status": FAILED,
            "reason": (
                "the archived certificate asserts statements this candidate does "
                f"not contain (for example {' '.join(missing[0])}), so it proves "
                "nothing about this release"
            ),
            "unbound": [" ".join(triple) for triple in missing[:20]],
        }
    return {
        "status": PASSED,
        "reason": None,
        "asserted_triples": len(asserted_triples),
    }


def _asserted_triples(data: bytes) -> set[tuple[str, str, str]]:
    """The triples in an asserted table, one tab-separated triple per line."""
    triples: set[tuple[str, str, str]] = set()
    text = data.decode("utf-8", errors="replace")
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) == 3 and all(parts):
            triples.add((parts[0], parts[1], parts[2]))
    return triples


_IRI = r"<[^<>\s]+>"
_LITERAL = (
    r'"[^"\\]*(?:\\.[^"\\]*)*"'
    r"(?:@[A-Za-z-]+|\^\^(?:<[^<>\s]+>|[A-Za-z][\w.-]*:[\w.-]+))?"
)
_TERM = rf"(?:{_IRI}|{_LITERAL}|(?:[A-Za-z][\w.-]*:[\w.-]+)|a)"
_TRIPLE = re.compile(rf"^\s*({_TERM})\s+({_TERM})\s+({_TERM})\s*\.\s*$")


def _graph_triples(data: bytes) -> set[tuple[str, str, str]]:
    """The triples a Turtle document asserts, with prefixes and ``a`` expanded.

    A real export writes ``@prefix`` declarations and the ``a`` keyword, while
    the asserted table names full IRIs, so both sides are normalised before
    they are compared. Only whole-line ``subject predicate object .``
    statements are read; a document this reader cannot fully understand yields
    no triples and the caller reports the binding as unbound rather than
    guessing.
    """
    text = data.decode("utf-8", errors="replace")
    prefixes = dict(_PREFIX_DECLARATION.findall(text))
    triples: set[tuple[str, str, str]] = set()
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith(("#", "@", "PREFIX", "BASE")):
            continue
        match = _TRIPLE.match(line)
        if not match:
            continue
        subject, predicate, obj = match.groups()
        triples.add(
            (
                _expand_term(subject, prefixes),
                _expand_term(predicate, prefixes),
                _expand_term(obj, prefixes),
            )
        )
    return triples


def _expand_term(term: str, prefixes: Mapping[str, str]) -> str:
    """A Turtle term in the full-IRI form the asserted table uses."""
    value = term.strip()
    if value == "a":
        return f"<{_TURTLE_KEYWORDS['a']}>"
    if value.startswith('"'):
        # A typed literal such as ``"0.9"^^xsd:double``: the export writes the
        # datatype as a prefixed name, so it is expanded inside the literal.
        head, separator, datatype = value.rpartition("^^")
        if separator and not datatype.startswith("<"):
            return f"{head}^^<{_expand_name(datatype, prefixes).strip('<>')}>"
        return value
    if value.startswith("<"):
        return value
    return _expand_name(value, prefixes)


def _expand_name(value: str, prefixes: Mapping[str, str]) -> str:
    """A prefixed name expanded to ``<iri>``; unchanged when undeclared."""
    name, _sep, local = value.partition(":")
    namespace = prefixes.get(name)
    if namespace is None:
        return value
    return f"<{namespace}{local}>"


def _mutate(derivations: bytes) -> bytes:
    """Alter one IRI a derivation mentions, so the conclusion changes.

    The probe has to change something the certificate *asserts*: a change to
    whitespace or to a trailing byte is one a checker may reasonably ignore,
    and a checker that ignored it would still be sound. Replacing the last
    character inside an IRI turns a conclusion about one term into a conclusion
    about a different term, which no sound checker may accept.

    A reader must never be able to mistake "changed nothing" for "rejected
    tampering", so the mutation always changes at least one byte.
    """
    text = derivations.decode("utf-8", errors="replace")
    start = text.find("<")
    if start != -1:
        end = text.find(">", start + 1)
        if end > start + 1:
            iri = text[start + 1 : end]
            mutated = ("Enemy" if "Enemy" not in iri else "Friend") + iri[-4:]
            changed = text[: start + 1] + mutated + text[end:]
            if changed != text:
                return changed.encode("utf-8")
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if line.strip():
            lines[index] = line + "Enemy"
            return "\n".join(lines).encode("utf-8")
    return (text + "\nEnemy\n").encode("utf-8")


def sha256_file(path: Path) -> str:
    """The SHA-256 of a file, chunked so a large executable is not read twice."""
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def replay(
    directory: Path,
    settings: OntologySettings | None = None,
    *,
    checker: Path | None = None,
    run_checks: bool = True,
    tamper_probe: bool = True,
) -> ReplayReport:
    """Replay one archived bundle end to end and report each step's outcome."""
    report = ReplayReport(archive_dir=str(directory))
    contents, problems = check_archive(directory)
    report.problems.extend(problems)
    if not contents.manifest:
        return report
    report.archive_sha256 = contents.manifest.get("archive_sha256")
    report.snapshot = dict(contents.manifest.get("snapshot") or {})
    report.archive = {
        "members": [
            {"group": entry.get("group"), "name": entry.get("name")}
            for entry in contents.manifest.get("members") or []
        ],
        "tool": contents.manifest.get("tool"),
        "scope_statement": contents.manifest.get("scope_statement"),
    }
    if problems:
        return report
    # A replay is only a reproduction if it used the build the archive was made
    # with, under the profile it recorded. A different verifier or profile can
    # produce closures that agree today and would not have years ago, so a
    # mismatch is a failed check rather than a detail of the report.
    identity = _archive_identity_check(contents, settings)
    if identity["status"] != PASSED:
        report.checks = [identity]
        report.certificate = verify_certificate(
            contents, checker or find_checker(settings), tamper_probe=tamper_probe
        )
        return report
    if run_checks:
        try:
            report.checks = replay_checks(contents, settings or OntologySettings())
        except ConfigurationError as exc:
            report.checks = [
                {"check": "inputs", "status": UNSUPPORTED, "reason": str(exc)}
            ]
        # A replay reproduces the review only if it reaches the same verdicts.
        # Establishing that today's checks pass is not the same thing: a review
        # that recorded a nonconforming SHACL result has to be reported as a
        # disagreement, not silently replaced by a fresh pass.
        agreement = compare_with_review(contents, report.checks)
        if agreement is not None:
            report.checks.insert(0, agreement)
    report.certificate = verify_certificate(
        contents, checker or find_checker(settings), tamper_probe=tamper_probe
    )
    return report


def _archived_review(contents: archive_module.ArchiveContents) -> dict[str, Any] | None:
    """The semantic review document the archive carries, if it carries one."""
    raw = contents.members.get("review.json")
    if not raw:
        return None
    try:
        document = json.loads(raw)
    except ValueError:
        return None
    return document if isinstance(document, dict) else None


def compare_with_review(
    contents: archive_module.ArchiveContents,
    checks: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Report where a replay disagrees with the archived review.

    The archived review records a ``checks`` object keyed by required check
    with a ``passed`` flag. A replayed check that passes while the review
    recorded a failure — or the reverse — is a disagreement, and a disagreement
    means the replay did not reproduce what was released.
    """
    document = _archived_review(contents)
    if document is None:
        return None
    archived = document.get("checks")
    if not isinstance(archived, dict):
        return None
    disagreements: list[str] = []
    for check in checks:
        name = str(check.get("check"))
        if name not in archived:
            continue
        recorded = archived.get(name)
        recorded_passed = (
            bool(recorded.get("passed")) if isinstance(recorded, dict) else False
        )
        replayed_passed = check.get("status") == PASSED
        if recorded_passed != replayed_passed:
            disagreements.append(
                f"{name}: the review recorded "
                f"{'pass' if recorded_passed else 'fail'}, the replay "
                f"{'passes' if replayed_passed else 'fails'}"
            )
    if disagreements:
        return {
            "check": "review_agreement",
            "status": FAILED,
            "reason": "; ".join(disagreements),
            "archived_decision": (document.get("comparison") or {}).get("state"),
        }
    return {
        "check": "review_agreement",
        "status": PASSED,
        "reason": None,
        "archived_decision": (document.get("comparison") or {}).get("state"),
    }


def _archive_identity_check(
    contents: archive_module.ArchiveContents,
    settings: OntologySettings | None,
) -> dict[str, Any]:
    """Compare the effective verifier and profile with the archived ones."""
    tool = contents.manifest.get("tool") or {}
    recorded = tool.get("verifier") or {}
    archived_profile = tool.get("profile")
    if archived_profile != PROFILE:
        return {
            "check": "archive_identity",
            "status": FAILED,
            "reason": (
                f"the archive was made under {archived_profile!r}; this replay "
                f"reasons under {PROFILE!r}"
            ),
        }
    try:
        preflight = preflight_verifier(settings)
    except ConfigurationError as exc:
        return {
            "check": "archive_identity",
            "status": UNSUPPORTED,
            "reason": str(exc),
        }
    if (
        recorded.get("version") != preflight.version
        or recorded.get("sha256") != preflight.sha256
    ):
        return {
            "check": "archive_identity",
            "status": FAILED,
            "reason": (
                "the verifier is not the build the archive was made with "
                f"(archive {recorded.get('version')}/{recorded.get('sha256')}, "
                f"running {preflight.version}/{preflight.sha256})"
            ),
            "installed": {"version": preflight.version, "sha256": preflight.sha256},
            "archived": dict(recorded),
        }
    return {
        "check": "archive_identity",
        "status": PASSED,
        "installed": {"version": preflight.version, "sha256": preflight.sha256},
        "archived": dict(recorded),
        "profile": PROFILE,
    }


def preflight_matches(contents: archive_module.ArchiveContents) -> dict[str, Any]:
    """Compare the installed verifier with the build the archive was made with."""
    tool = contents.manifest.get("tool") or {}
    recorded = tool.get("verifier") or {}
    try:
        preflight = preflight_verifier()
    except ConfigurationError as exc:
        return {
            "status": UNSUPPORTED,
            "reason": str(exc),
            "archived": dict(recorded),
        }
    matches = preflight.version == recorded.get(
        "version"
    ) and preflight.sha256 == recorded.get("sha256")
    return {
        "status": PASSED if matches else FAILED,
        "reason": None
        if matches
        else (
            "the installed verifier is not the build the archive was made with "
            f"(archive {recorded.get('version')}/{recorded.get('sha256')}, "
            f"installed {preflight.version}/{preflight.sha256})"
        ),
        "installed": {"version": preflight.version, "sha256": preflight.sha256},
        "archived": dict(recorded),
        "profile": tool.get("profile"),
        "profile_matches": tool.get("profile") == PROFILE,
    }
