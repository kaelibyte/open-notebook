"""Manifest parsing and inventory scanning for an ontology import (#19).

A manifest is a JSON document resolved inside the configured read-only import
root. Every entry names a file by a relative key and may carry the metadata the
operator knows about it (a label, a corpus collection, an explicit body
selection, an expected digest). Nothing in a request can name a path outside the
root: keys are validated, then resolved, then checked again on the resolved
form so a symlink inside the root cannot point outside it.

:func:`scan_inventory` turns a manifest into matched, unsupported, missing and
unresolved items without reading file contents beyond a signature, so a dry run
answers "would this import work?" without extracting anything.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology.extraction.registry import (
    ExtractionOptions,
    sniff,
    supported_formats,
)

MANIFEST_VERSION = "racn-manifest-1"

#: Inventory outcomes. Every manifest entry ends in exactly one of these.
MATCHED = "matched"
UNSUPPORTED = "unsupported"
MISSING = "missing"
UNRESOLVED = "unresolved"

#: Bounded so one manifest cannot turn an API request into a directory walk.
MAX_MANIFEST_ITEMS = 1000
MAX_KEY_LENGTH = 512

_SAFE_KEY = re.compile(r"^[^\\\x00]+$")
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.I)


class ImportRootError(InvalidInputError):
    """The import root is not configured, or a manifest key leaves it."""


@dataclass(frozen=True)
class ManifestEntry:
    """One file an import should read, as the manifest describes it."""

    key: str
    label: str | None = None
    collection: str | None = None
    body: str | None = None
    sha256: str | None = None
    note: str | None = None
    #: The key resolved inside the import root. It is always the manifest key:
    #: a request never supplies a path.
    relative_path: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "collection": self.collection,
            "body": self.body,
            "sha256": self.sha256,
            "note": self.note,
        }


@dataclass(frozen=True)
class Manifest:
    corpus: str
    label: str | None
    items: tuple[ManifestEntry, ...]
    version: str = MANIFEST_VERSION
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class InventoryItem:
    """One manifest entry and what the inventory found for it."""

    outcome: str
    key: str
    label: str | None = None
    collection: str | None = None
    body: str | None = None
    relative_path: str = ""
    media_type: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    reason: str | None = None
    detail: str | None = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "key": self.key,
            "label": self.label,
            "collection": self.collection,
            "body": self.body,
            "relative_path": self.relative_path,
            "media_type": self.media_type,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "reason": self.reason,
            "detail": self.detail,
            "notes": list(self.notes),
        }


@dataclass
class Inventory:
    corpus: str
    label: str | None
    items: list[InventoryItem]
    formats: dict[str, Any]

    def counts(self) -> dict[str, int]:
        counts = {MATCHED: 0, UNSUPPORTED: 0, MISSING: 0, UNRESOLVED: 0}
        for item in self.items:
            counts[item.outcome] = counts.get(item.outcome, 0) + 1
        return counts

    @property
    def importable(self) -> list[InventoryItem]:
        return [item for item in self.items if item.outcome == MATCHED]

    def as_dict(self) -> dict[str, Any]:
        return {
            "corpus": self.corpus,
            "label": self.label,
            "counts": self.counts(),
            "formats": self.formats,
            "items": [item.as_dict() for item in self.items],
        }


# --------------------------------------------------------------------------
# Manifest parsing


def _text(value: Any, name: str, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise InvalidInputError(f"manifest {name} is required")
        return None
    if not isinstance(value, str):
        raise InvalidInputError(f"manifest {name} must be a string")
    value = value.strip()
    if not value:
        if required:
            raise InvalidInputError(f"manifest {name} must not be empty")
        return None
    return value


def _sha(value: Any) -> str | None:
    digest = _text(value, "item sha256")
    if digest is None:
        return None
    if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise InvalidInputError("manifest item sha256 must be a SHA-256 hex digest")
    return digest.lower()


def check_key(key: Any) -> str:
    """Reject any manifest key that could escape the import root."""
    if not isinstance(key, str) or not key:
        raise InvalidInputError("manifest item key must be a non-empty string")
    key = key.strip()
    if len(key) > MAX_KEY_LENGTH:
        raise InvalidInputError("manifest item key is too long")
    if not _SAFE_KEY.match(key) or "\\" in key:
        raise InvalidInputError(f"manifest item key is not a portable path: {key!r}")
    if key.startswith("/") or re.match(r"^[A-Za-z]:", key):
        raise InvalidInputError(
            f"manifest item key must be relative to the import root: {key!r}"
        )
    parts = PurePosixPath(key).parts
    if any(part in ("..", ".") for part in parts):
        raise InvalidInputError(f"manifest item key must not contain . or ..: {key!r}")
    if any(_WINDOWS_RESERVED.match(part) for part in parts):
        raise InvalidInputError(f"manifest item key names a reserved device: {key!r}")
    return key


def manifest_file_key(key: Any) -> str:
    """A top-level manifest key: the name of one manifest file in the root."""
    if not isinstance(key, str) or not key.strip():
        raise InvalidInputError("'manifest_key' is required")
    key = check_key(key)
    if "/" in key:
        raise InvalidInputError(
            "the manifest key names a file at the top of the import root"
        )
    return key


def parse_manifest(data: Any) -> Manifest:
    """Validate a decoded manifest document."""
    if not isinstance(data, dict):
        raise InvalidInputError("a manifest must be a JSON object")
    version = _text(data.get("version"), "version") or MANIFEST_VERSION
    if version != MANIFEST_VERSION:
        raise InvalidInputError(
            f"unsupported manifest version {version!r}; this build reads {MANIFEST_VERSION}"
        )
    corpus = _text(data.get("corpus"), "corpus", required=True)
    assert corpus is not None
    raw_items = data.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise InvalidInputError("a manifest must list at least one item")
    if len(raw_items) > MAX_MANIFEST_ITEMS:
        raise InvalidInputError(
            f"a manifest may list at most {MAX_MANIFEST_ITEMS} items"
        )
    items: list[ManifestEntry] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            raise InvalidInputError(f"manifest item {index} must be an object")
        key = check_key(raw.get("key"))
        if key in seen:
            raise InvalidInputError(f"manifest lists {key!r} twice")
        seen.add(key)
        items.append(
            ManifestEntry(
                key=key,
                label=_text(raw.get("label"), f"item {index} label"),
                collection=_text(raw.get("collection"), f"item {index} collection"),
                body=_text(raw.get("body"), f"item {index} body"),
                sha256=_sha(raw.get("sha256")),
                note=_text(raw.get("note"), f"item {index} note"),
                relative_path=key,
            )
        )
    metadata = data.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        raise InvalidInputError("manifest metadata must be an object")
    return Manifest(
        corpus=corpus,
        label=_text(data.get("label"), "label"),
        items=tuple(items),
        version=version,
        metadata=dict(metadata or {}),
    )


def load_manifest(path: Path) -> tuple[Manifest, str]:
    """Read a manifest file inside the import root. Returns it and its digest."""
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise InvalidInputError(
            f"the manifest could not be read ({error.strerror})"
        ) from error
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InvalidInputError(f"the manifest is not valid JSON ({error})") from error
    return parse_manifest(data), hashlib.sha256(raw).hexdigest()


# --------------------------------------------------------------------------
# Import root resolution


def resolve_root(root: Path | None) -> Path:
    if root is None:
        raise ImportRootError(
            "the import root is not configured; set "
            "OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT to the read-only directory that "
            "holds the collection"
        )
    try:
        resolved = root.resolve(strict=True)
    except OSError as error:
        raise ImportRootError("the configured import root does not exist") from error
    if not resolved.is_dir():
        raise ImportRootError("the configured import root is not a directory")
    return resolved


def resolve_inside(root: Path, key: str) -> Path:
    """Resolve a validated key beneath ``root``, refusing anything outside it."""
    candidate = (root / key).resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise ImportRootError(
            f"manifest key {key!r} resolves outside the import root"
        ) from error
    return candidate


def resolve_manifest_key(root: Path, key: str) -> Path:
    return resolve_inside(root, check_key(key))


# --------------------------------------------------------------------------
# Inventory


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def scan_inventory(
    root: Path | None,
    manifest: Manifest,
    *,
    options: ExtractionOptions | None = None,
    verify_hashes: bool = True,
) -> Inventory:
    """Classify every manifest entry: matched, unsupported, missing, unresolved."""
    formats = supported_formats(options or ExtractionOptions())
    supported_suffixes = set(formats["suffixes"])
    inventory = Inventory(
        corpus=manifest.corpus, label=manifest.label, items=[], formats=formats
    )
    resolved_root: Path | None
    try:
        resolved_root = resolve_root(root)
    except ImportRootError as error:
        resolved_root = None
        root_problem = str(error)
    for entry in manifest.items:
        item = InventoryItem(
            outcome=UNRESOLVED,
            key=entry.key,
            label=entry.label or PurePosixPath(entry.key).name,
            collection=entry.collection,
            body=entry.body,
            relative_path=entry.key,
        )
        if resolved_root is None:
            item.reason = "import_root"
            item.detail = root_problem
            inventory.items.append(item)
            continue
        try:
            path = resolve_manifest_key(resolved_root, entry.key)
        except InvalidInputError as error:
            item.outcome = UNRESOLVED
            item.reason = "key_outside_root"
            item.detail = str(error)
            inventory.items.append(item)
            continue
        try:
            info = path.stat()
        except FileNotFoundError:
            item.outcome = MISSING
            item.reason = "not_found"
            item.detail = f"{entry.key} is not present under the import root"
            inventory.items.append(item)
            continue
        except OSError as error:
            item.outcome = UNRESOLVED
            item.reason = "unreadable"
            item.detail = f"{entry.key} could not be inspected ({error.strerror})"
            inventory.items.append(item)
            continue
        if not stat.S_ISREG(info.st_mode):
            item.outcome = UNRESOLVED
            item.reason = "not_a_file"
            item.detail = f"{entry.key} is not a regular file"
            inventory.items.append(item)
            continue
        item.size_bytes = info.st_size
        if info.st_size == 0:
            item.outcome = UNRESOLVED
            item.reason = "empty_file"
            item.detail = f"{entry.key} is empty"
            inventory.items.append(item)
            continue
        try:
            kind = sniff(path)
        except Exception as error:  # unreadable content is a per-item outcome
            item.outcome = UNRESOLVED
            item.reason = "unreadable"
            item.detail = f"{entry.key} could not be read ({error})"
            inventory.items.append(item)
            continue
        suffix = path.suffix.lower()
        item.media_type = _media_type(kind, suffix)
        if suffix not in supported_suffixes:
            item.outcome = UNSUPPORTED
            item.reason = _unsupported_reason(suffix, kind, formats)
            item.detail = (
                f"{suffix or 'files without a suffix'} cannot be extracted on this "
                "installation"
            )
            if suffix in (".doc", ".rtf") and formats.get("legacy_office") is False:
                item.detail = (
                    "legacy Office files need a local converter; set "
                    "OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER and re-run"
                )
            if kind in ("zip", "ole") and suffix in (".xlsx", ".pptx", ".xls", ".ppt"):
                item.detail = (
                    "spreadsheets and presentations are not extracted as ontology "
                    f"assets; export the relevant sheets as PDF or DOCX ({suffix})"
                )
            inventory.items.append(item)
            continue
        if verify_hashes:
            try:
                item.sha256, measured = _hash_file(path)
            except OSError as error:
                item.outcome = UNRESOLVED
                item.reason = "unreadable"
                item.detail = f"{entry.key} could not be hashed ({error.strerror})"
                inventory.items.append(item)
                continue
            if measured != info.st_size:
                item.notes.append("size changed while hashing")
            if entry.sha256 and entry.sha256 != item.sha256:
                # The manifest names the exact bytes the operator reviewed. A
                # file that no longer hashes to it is not the reviewed file,
                # and a release must not treat it as matched.
                item.outcome = UNRESOLVED
                item.reason = "digest_mismatch"
                item.detail = (
                    f"{entry.key} does not match the manifest digest "
                    f"(expected {entry.sha256}, measured {item.sha256})"
                )
                inventory.items.append(item)
                continue
        item.outcome = MATCHED
        inventory.items.append(item)
    return inventory


def _media_type(kind: str, suffix: str) -> str:
    if kind == "pdf":
        return "application/pdf"
    if suffix == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if suffix == ".doc":
        return "application/msword"
    if suffix == ".rtf":
        return "application/rtf"
    return {".txt": "text/plain", ".md": "text/markdown", ".csv": "text/csv"}.get(
        suffix, "application/octet-stream"
    )


def _unsupported_reason(suffix: str, kind: str, formats: dict[str, Any]) -> str:
    if suffix == ".docx" and not formats.get("docx"):
        return "docx_reader_unavailable"
    if suffix in (".doc", ".rtf"):
        return "converter_unavailable"
    if kind in ("zip", "ole"):
        return "unsupported_office_format"
    return "unsupported_format"


def collection_counts(entries: Iterable[ManifestEntry]) -> dict[str, int]:
    """Manifest references per collection, reported next to document counts."""
    counts: dict[str, int] = {}
    for entry in entries:
        collection = entry.collection or "unassigned"
        counts[collection] = counts.get(collection, 0) + 1
    return counts
