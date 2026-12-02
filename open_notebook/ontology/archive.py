"""The archived verification bundle of a released snapshot (#25, step 9/9).

A release of the coolant-hose pilot has to be replayable months later, from a
machine that has no database, no import collection and no verifier. Everything
a later operator needs must therefore travel together:

* the exact Turtle documents that were reviewed (their bytes, not a pointer to
  a live export that a later publish would change);
* their digests, the snapshot ids, the export scope, and the shapes and mapping
  versions;
* the pinned tool build and reasoning profile that produced the closures, and
  the identity of the certificate checker;
* the SHACL and semantic review reports and the reviewer decisions;
* the derivation certificate, when the run emitted one.

This module writes that as a directory tree plus one canonical manifest, so the
manifest alone is enough to detect a tampered or re-exported member. Reading it
back re-computes every digest and compares it with the manifest: an archive that
was edited after it was written is reported as damaged, never silently accepted.

The archive holds locators and digests, never cited text. Cited passages stay in
the live database, as the export's own scope statement already says.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology.models import canonical_json, sha256_text

#: ``format`` of the archive manifest this module writes.
ARCHIVE_FORMAT = "racn-verification-archive/1"

#: The manifest's own name inside an archive directory.
MANIFEST_NAME = "archive.json"

#: Member groups, so a reader can tell a document from a report.
GROUP_DOCUMENTS = "documents"
GROUP_REPORTS = "reports"
GROUP_CERTIFICATE = "certificate"
GROUPS: tuple[str, ...] = (GROUP_DOCUMENTS, GROUP_REPORTS, GROUP_CERTIFICATE)

#: The Turtle documents an export contributes, in a stable order. The export
#: manifest digests exactly these documents and never itself, so it is not a
#: digest-bearing member; its fields are copied into the archive manifest
#: instead of being hashed as a separate document.
EXPORT_MEMBERS: tuple[str, ...] = (
    "base.ttl",
    "candidate.ttl",
    "schema.ttl",
    "shapes.ttl",
)

#: The baseline's own axioms, when the archive carries them. The merged
#: ``schema.ttl`` cannot serve baseline reasoning: reasoning the baseline under
#: the candidate's axioms would report the candidate's TBox change in both
#: closures. This member is optional because an older archive may predate it.
BASELINE_SCHEMA_MEMBER = "active-schema.ttl"

#: The certificate members a reasoning run may contribute.
CERTIFICATE_MEMBERS: tuple[str, ...] = (
    "cert/asserted.tsv",
    "cert/derivations.tsv",
    "cert/asserted.sha256",
    "cert/scope.tsv",
)

#: The review reports a bundle carries.
REPORT_MEMBERS: tuple[str, ...] = (
    "review.json",
    "decisions.json",
)

#: A member name must stay inside the archive; nothing may climb out of it.
_MAX_MEMBER_LENGTH = 512


class ArchiveError(InvalidInputError):
    """An archive is incomplete, damaged, or was written by another format."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _as_bytes(value: str | bytes) -> bytes:
    """Archive members are bytes; a caller may hand over text."""
    return value if isinstance(value, bytes) else str(value).encode("utf-8")


def _check_member_name(name: str) -> str:
    """Reject a member name that is absolute, climbing, or otherwise unsafe."""
    if not name or len(name) > _MAX_MEMBER_LENGTH:
        raise ArchiveError("archive member name is empty or too long")
    if "\\" in name or "\x00" in name:
        raise ArchiveError(f"archive member name is not a POSIX path: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in {"..", "."} for part in path.parts):
        raise ArchiveError(f"archive member name escapes the archive: {name!r}")
    if name.endswith("/"):
        raise ArchiveError(f"archive member name is a directory: {name!r}")
    return name


@dataclass(frozen=True)
class ArchiveMember:
    """One file in an archive, with the digest it must have."""

    group: str
    name: str
    sha256: str
    size: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "group": self.group,
            "name": self.name,
            "sha256": self.sha256,
            "size": self.size,
        }


@dataclass
class ArchiveContents:
    """What an archive says about itself once it has been read back."""

    manifest: dict[str, Any]
    members: dict[str, bytes] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def snapshot_id(self) -> str | None:
        value = self.manifest.get("snapshot", {}).get("id")
        return str(value) if value else None

    @property
    def active_snapshot_id(self) -> str | None:
        value = self.manifest.get("snapshot", {}).get("active_id")
        return str(value) if value else None

    @property
    def certificate(self) -> dict[str, Any]:
        return dict(self.manifest.get("certificate") or {})

    def file(self, name: str) -> bytes:
        try:
            return self.members[name]
        except KeyError as exc:
            raise ArchiveError(f"archive member is missing: {name}") from exc


# --------------------------------------------------------------------------
# Writing


def _normalise_documents(
    documents: Mapping[str, str | bytes],
    export_digests: Mapping[str, str],
) -> dict[str, bytes]:
    """Turn a snapshot export into archive bytes, checking every digest.

    A caller passes either the export's own documents or a re-read copy of
    them; either way the bytes must hash to what the export manifest recorded,
    so an archive can never carry a document that disagrees with the digests
    the review was approved under.
    """
    members: dict[str, bytes] = {}
    for name in EXPORT_MEMBERS:
        digest = export_digests.get(name)
        if digest is None:
            raise ArchiveError(f"the export digest for {name} is missing")
        value = documents.get(name)
        if value is None:
            raise ArchiveError(f"the export document {name} is missing")
        data = value.encode("utf-8") if isinstance(value, str) else bytes(value)
        actual = _sha256_bytes(data)
        if actual != str(digest):
            raise ArchiveError(
                f"the export document {name} does not match its digest "
                f"(expected {digest}, got {actual})"
            )
        members[name] = data
    return members


def _normalise_reports(reports: Mapping[str, Any]) -> dict[str, bytes]:
    members: dict[str, bytes] = {}
    for name in REPORT_MEMBERS:
        if name not in reports:
            continue
        value = reports[name]
        if isinstance(value, (bytes, bytearray)):
            members[f"{GROUP_REPORTS}/{name}"] = bytes(value)
        elif isinstance(value, str):
            members[f"{GROUP_REPORTS}/{name}"] = value.encode("utf-8")
        else:
            text = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)
            members[f"{GROUP_REPORTS}/{name}"] = (text + "\n").encode("utf-8")
    return members


def _normalise_certificate(
    certificate: Mapping[str, str | bytes] | None,
) -> dict[str, bytes]:
    members: dict[str, bytes] = {}
    for name, value in (certificate or {}).items():
        name = _check_member_name(name)
        if name not in CERTIFICATE_MEMBERS:
            raise ArchiveError(f"unexpected certificate member: {name}")
        members[f"{GROUP_CERTIFICATE}/{name}"] = (
            value.encode("utf-8") if isinstance(value, str) else bytes(value)
        )
    return members


def _tool_profile(
    *,
    tool_version: str | None,
    tool_sha256: str | None,
    profile: str,
    checker: Mapping[str, Any] | None,
) -> dict[str, Any]:
    return {
        "verifier": {
            "version": tool_version,
            "sha256": tool_sha256,
        },
        "profile": profile,
        "checker": dict(checker) if checker else None,
    }


def build_manifest(
    *,
    snapshot: Mapping[str, Any],
    scope: Sequence[str],
    documents: Mapping[str, bytes],
    reports: Mapping[str, bytes],
    tool: Mapping[str, Any],
    certificate_status: Mapping[str, Any] | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Assemble the canonical manifest of one verification archive."""
    members: list[ArchiveMember] = []
    for name, data in sorted(documents.items()):
        members.append(
            ArchiveMember(
                group=GROUP_DOCUMENTS,
                name=name,
                sha256=_sha256_bytes(data),
                size=len(data),
            )
        )
    for name, data in sorted(reports.items()):
        members.append(
            ArchiveMember(
                group=GROUP_REPORTS,
                name=name.split("/", 1)[1],
                sha256=_sha256_bytes(data),
                size=len(data),
            )
        )
    for name, value in sorted((certificate_status or {}).get("files", {}).items()):
        data = _as_bytes(value)
        members.append(
            ArchiveMember(
                group=GROUP_CERTIFICATE,
                name=name,
                sha256=_sha256_bytes(data),
                size=len(data),
            )
        )
    manifest: dict[str, Any] = {
        "format": ARCHIVE_FORMAT,
        "snapshot": {
            "id": str(snapshot.get("id") or snapshot.get("key") or ""),
            "active_id": snapshot.get("active_id"),
            "corpus_id": snapshot.get("corpus_id"),
            "scope": sorted(str(item) for item in scope),
            "scope_sha256": snapshot.get("scope_sha256"),
            "shapes_version": snapshot.get("shapes_version"),
            "mapping_version": snapshot.get("mapping_version"),
        },
        "export_digests": {
            name: entry.sha256
            for name, entry in (
                (member.name, member)
                for member in members
                if member.group == GROUP_DOCUMENTS
            )
        },
        "tool": dict(tool),
        "certificate": {
            "status": (certificate_status or {}).get("status", "absent"),
            "reason": (certificate_status or {}).get("reason"),
            "members": sorted(
                member.name for member in members if member.group == GROUP_CERTIFICATE
            ),
        },
        "members": [member.as_dict() for member in members],
        "notes": notes,
    }
    # The archive's own identity is a digest of everything above, so two
    # operators who archive the same release get the same id.
    manifest["archive_sha256"] = sha256_text(canonical_json(manifest))
    return manifest


def write_archive(
    directory: Path,
    *,
    snapshot: Mapping[str, Any],
    scope: Sequence[str],
    documents: Mapping[str, str | bytes],
    export_digests: Mapping[str, str],
    reports: Mapping[str, Any] | None = None,
    certificate: Mapping[str, str | bytes] | None = None,
    certificate_status: Mapping[str, Any] | None = None,
    tool_version: str | None,
    tool_sha256: str | None,
    profile: str,
    checker: Mapping[str, Any] | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Write one verification archive and return its manifest.

    Members are written under ``documents/``, ``reports/`` and ``certificate/``.
    Refusing to overwrite an existing archive keeps a released bundle immutable:
    a re-run writes a sibling directory, and compares by ``archive_sha256``.
    """
    if directory.exists() and any(directory.iterdir()):
        raise ArchiveError(f"archive directory is not empty: {directory}")
    export_members = _normalise_documents(documents, export_digests)
    if certificate_status is None:
        certificate_status = {
            "status": "emitted" if certificate else "absent",
            "files": dict(certificate or {}),
        }
    else:
        certificate_status = {
            **certificate_status,
            "files": dict(certificate or {}),
        }
    report_members = _normalise_reports(reports or {})
    certificate_members = _normalise_certificate(certificate)
    tool = _tool_profile(
        tool_version=tool_version,
        tool_sha256=tool_sha256,
        profile=profile,
        checker=checker,
    )
    manifest = build_manifest(
        snapshot=snapshot,
        scope=scope,
        documents=export_members,
        reports=report_members,
        tool=tool,
        certificate_status=certificate_status,
        notes=notes,
    )

    directory.mkdir(parents=True, exist_ok=True)
    _write_private(directory / MANIFEST_NAME, _manifest_bytes(manifest))
    for name in EXPORT_MEMBERS:
        if name in export_members:
            _write_private(directory / GROUP_DOCUMENTS / name, export_members[name])
    for relative, data in sorted(report_members.items()):
        _write_private(directory / relative, data)
    for relative, data in sorted(certificate_members.items()):
        _write_private(directory / relative, data)
    return manifest


def _manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    text = json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False)
    return (text + "\n").encode("utf-8")


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)


# --------------------------------------------------------------------------
# Reading


def _member_path(directory: Path, group: str, name: str) -> Path:
    _check_member_name(name)
    return directory / group / name


def read_manifest(directory: Path) -> dict[str, Any]:
    path = directory / MANIFEST_NAME
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ArchiveError(f"the archive manifest cannot be read: {path}") from exc
    try:
        manifest = json.loads(raw)
    except ValueError as exc:
        raise ArchiveError("the archive manifest is not valid JSON") from exc
    if not isinstance(manifest, dict):
        raise ArchiveError("the archive manifest is not an object")
    if manifest.get("format") != ARCHIVE_FORMAT:
        raise ArchiveError(
            f"the archive manifest has an unknown format: {manifest.get('format')!r}"
        )
    recorded = manifest.get("archive_sha256")
    identity = {
        key: value for key, value in manifest.items() if key != "archive_sha256"
    }
    if recorded != sha256_text(canonical_json(identity)):
        raise ArchiveError("the archive manifest was modified after it was written")
    return manifest


def verify_archive(directory: Path) -> ArchiveContents:
    """Read an archive back, re-hashing every member against the manifest."""
    manifest = read_manifest(directory)
    problems: list[str] = []
    members: dict[str, bytes] = {}
    for entry in manifest.get("members") or []:
        try:
            group = _check_member_name(str(entry.get("group") or ""))
            name = _check_member_name(str(entry.get("name") or ""))
        except ArchiveError as exc:
            problems.append(str(exc))
            continue
        if group not in GROUPS:
            problems.append(f"archive member has an unknown group: {group}")
            continue
        path = _member_path(directory, group, name)
        try:
            data = _read_regular_file(path)
        except ArchiveError as exc:
            problems.append(str(exc))
            continue
        actual = _sha256_bytes(data)
        if actual != str(entry.get("sha256")):
            problems.append(
                f"archive member {group}/{name} is damaged: "
                f"expected {entry.get('sha256')}, got {actual}"
            )
            continue
        if int(entry.get("size") or 0) != len(data):
            problems.append(f"archive member {group}/{name} has the wrong size")
            continue
        members[name] = data
    for name, digest in (manifest.get("export_digests") or {}).items():
        document = members.get(name)
        if document is None:
            problems.append(f"the export document {name} is missing from the archive")
            continue
        if _sha256_bytes(document) != str(digest):
            problems.append(f"the export document {name} does not match its digest")
    if not any(entry.get("group") == GROUP_DOCUMENTS for entry in manifest["members"]):
        problems.append("the archive carries no export documents")
    return ArchiveContents(manifest=manifest, members=members, problems=problems)


def _read_regular_file(path: Path) -> bytes:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ArchiveError(f"archive member is missing: {path.name}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise ArchiveError(f"archive member is a symlink: {path.name}")
    if not stat.S_ISREG(info.st_mode):
        raise ArchiveError(f"archive member is not a regular file: {path.name}")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ArchiveError(f"archive member cannot be read: {path.name}") from exc


def compare_bundles(
    archived: Mapping[str, Any], released: Mapping[str, Any]
) -> list[str]:
    """Report every field in which a re-released bundle differs from this one.

    The fields compared are the ones a released snapshot's verification bundle
    must match: both export digests, the snapshot scope, the tool and profile
    metadata, and the reviewer decision. A difference is a replay that no
    longer describes the release.
    """
    differences: list[str] = []

    def compare(path: str, left: Any, right: Any) -> None:
        if left != right:
            differences.append(f"{path}: archived {left!r}, released {right!r}")

    archived_snapshot = archived.get("snapshot") or {}
    released_snapshot = released.get("snapshot") or {}
    for key in ("id", "scope", "scope_sha256", "shapes_version", "mapping_version"):
        compare(
            f"snapshot.{key}",
            archived_snapshot.get(key),
            released_snapshot.get(key),
        )
    archived_digests = archived.get("export_digests") or {}
    released_digests = released.get("export_digests") or {}
    for name in sorted(set(archived_digests) | set(released_digests)):
        compare(
            f"export_digests.{name}",
            archived_digests.get(name),
            released_digests.get(name),
        )
    compare("tool", archived.get("tool"), released.get("tool"))
    compare(
        "certificate.status",
        (archived.get("certificate") or {}).get("status"),
        (released.get("certificate") or {}).get("status"),
    )
    if "decision" in archived or "decision" in released:
        compare("decision", archived.get("decision"), released.get("decision"))
    return differences


def iter_members(manifest: Mapping[str, Any], group: str) -> Iterable[ArchiveMember]:
    for entry in manifest.get("members") or []:
        if entry.get("group") == group:
            yield ArchiveMember(
                group=str(entry["group"]),
                name=str(entry["name"]),
                sha256=str(entry["sha256"]),
                size=int(entry["size"]),
            )
