"""Versioned record keys and staged batch payloads for the RACN ontology.

Every ontology record carries a deterministic `key` derived from its content
and logical identity, so importing or replaying the same batch upserts the same
record instead of creating a duplicate (issue #18: "versioned deterministic
keys for import and replay"). Record IDs are that key, which keeps SurrealDB's
natural upsert semantics.

Only stable, exported data takes part in a key. Internal timestamps never do,
so re-importing a batch produces the same keys byte for byte.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from open_notebook.exceptions import InvalidInputError

#: Table for each staged item type, in dependency order (referenced tables
#: first) so the migration can type record links without forward references.
STAGED_TABLES: tuple[str, ...] = (
    "ontology_edition",
    "ontology_spec_family",
    "ontology_spec_part",
    "ontology_source_asset",
    "ontology_source_binding",
    "ontology_extraction",
    "ontology_segment",
    "ontology_assertion",
    "ontology_assertion_revision",
    "ontology_passage",
    "ontology_evidence",
    "ontology_reference",
    "ontology_review_event",
    "ontology_gap",
)

#: Every table an ontology link may point at: the ontology records, the two
#: existing tables evidence and bindings reference, and the decision rows a
#: publication or a supersession points back at.
ALL_TABLES: frozenset[str] = frozenset(
    {
        "source",
        "notebook",
        "source_asset",
        "ontology_corpus",
        "ontology_snapshot",
        "ontology_snapshot_item",
        "ontology_snapshot_review",
        "ontology_snapshot_publication",
        "ontology_snapshot_supersession",
        "ontology_verification_bundle",
        "ontology_gap_status",
        "ontology_applicability_matrix",
    }
    | set(STAGED_TABLES)
)

KEY_FIELDS: dict[str, str] = {
    "ontology_edition": "edition_key",
    "ontology_spec_family": "family_key",
    "ontology_spec_part": "part_key",
    "ontology_source_asset": "asset_key",
    "ontology_source_binding": "binding_key",
    "ontology_extraction": "extraction_key",
    "ontology_segment": "segment_key",
    "ontology_assertion": "assertion_key",
    "ontology_assertion_revision": "revision_key",
    "ontology_passage": "passage_key",
    "ontology_evidence": "evidence_key",
    "ontology_reference": "reference_key",
    "ontology_review_event": "event_key",
    "ontology_gap": "gap_key",
    "ontology_snapshot_review": "review_id",
    "ontology_snapshot_publication": "publication_id",
    "ontology_snapshot_supersession": "superseded_revision_key",
    "ontology_verification_bundle": "bundle_id",
    "ontology_gap_status": "status_key",
}

KNOWLEDGE_TYPES: tuple[str, ...] = (
    "specification",
    "concept",
    "requirement",
    "design_rule",
    "equation",
    "material",
    "failure_mode",
    "test_method",
    "decision_method",
    "case_study",
    "lesson_learned",
    "knowledge_gap",
    "training_module",
)
ASSERTION_KINDS: tuple[str, ...] = (
    "requirement",
    "supplier_property_claim",
    "lab_observation",
    "departure",
    "engineering_resolution",
)
REVIEW_STATES: tuple[str, ...] = ("unreviewed", "in_review", "approved", "rejected")

_SNAPSHOT_KINDS = {"staged", "published", "failed"}
_MAX_KEY_LENGTH = 200


def canonical_json(value: Any) -> str:
    """Serialise a value deterministically for hashing and export."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def describe_content(digest_of: Iterable[Any]) -> dict[str, str]:
    """Digest a sequence of values in the order given."""
    digest = hashlib.sha256()
    for item in digest_of:
        digest.update(canonical_json(item).encode("utf-8"))
        digest.update(b"\n")
    return {"sha256": digest.hexdigest()}


def make_key(table: str, *parts: Any) -> str:
    """Return the deterministic `<table>:<hash>` key for a logical record.

    A caller that supplies an explicit id for a staged item uses it verbatim
    (still validated); otherwise the key hashes the table and the supplied
    identity parts. Keys use hex only: a SurrealQL ``table:key`` position does
    not accept a hyphen without quoting.
    """
    digest = describe_content([table, *parts])["sha256"][:40]
    return f"{table}:{digest}"


def validate_record_id(value: Any, *, label: str = "record id") -> str:
    """Reject anything that is not `<table>:<identifier>` with a safe charset.

    The identifier may be surrounded by the angle brackets SurrealDB uses to
    quote ids that contain characters such as ``-``.
    """
    if not isinstance(value, str) or not value:
        raise InvalidInputError(f"{label} must be a non-empty string")
    value = value.strip()
    if value.startswith(("_", " ")) or "//" in value:
        raise InvalidInputError(f"{label} is not a valid record id")
    match = re.fullmatch(
        r"([a-z][a-z0-9_]*):(?:\u27e8[A-Za-z0-9_\-.:\u0080-\U0010ffff]{1,199}\u27e9|"
        r"[A-Za-z0-9_\u0080-\U0010ffff][A-Za-z0-9_\-.:\u0080-\U0010ffff]{0,199})",
        value,
    )
    if not match:
        raise InvalidInputError(f"{label} is not a valid record id")
    return value


def ensure_sha256(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise InvalidInputError(f"{label} must be a lowercase SHA-256 hex digest")
    return value


def _clean_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {str(k): _clean_scalar(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_clean_scalar(v) for v in value]
    raise InvalidInputError(f"Unsupported metadata value: {type(value).__name__}")


@dataclass(frozen=True)
class StagedItem:
    """One record to stage inside a batch transaction.

    `record` holds the table's versioned fields (for example
    `assertion_key`, `subject`, `predicate`); `key` is filled from
    `record[key_field]` or derived by the repository when omitted.
    """

    table: str
    record: dict[str, Any]
    key: str | None = None

    def __post_init__(self) -> None:
        if self.table not in KEY_FIELDS:
            raise InvalidInputError(f"Unknown ontology table: {self.table}")
        if not isinstance(self.record, dict):
            raise InvalidInputError("Staged record must be an object")
        cleaned = {
            str(name): _clean_scalar(value) for name, value in self.record.items()
        }
        if "id" in cleaned or "key" in cleaned:
            raise InvalidInputError("Staged records may not set id or key directly")
        object.__setattr__(self, "record", cleaned)

    @property
    def key_field(self) -> str:
        return KEY_FIELDS[self.table]

    def content_key(self) -> str | None:
        """The key derived from this record's own content.

        It changes whenever any field changes, which is what lets a new
        snapshot keep its own copy of a record instead of rewriting the copy
        an earlier snapshot already published.
        """
        if self.key:
            return None
        parts = [self.record.get("corpus"), canonical_json(self.record)]
        return make_key(self.table, *parts)

    def resolved_key(self) -> str:
        """The record id: explicit, from the record, or derived deterministically."""
        explicit = self.key or self.record.get(self.key_field)
        if explicit is not None:
            record_id = validate_record_id(explicit, label=f"{self.table} key")
            if record_id.split(":", 1)[0] != self.table:
                raise InvalidInputError(
                    f"{self.table} key must start with '{self.table}:'"
                )
            return record_id
        return make_key(
            self.table,
            self.record.get("corpus"),
            canonical_json(self.record),
        )

    def keyed_by_content(self, content_key: str) -> "StagedItem":
        """A copy of this item recorded under ``content_key``."""
        return StagedItem(self.table, dict(self.record), key=content_key)

    def normalised(self) -> dict[str, Any]:
        """The record to upsert, with every field set to the same stable value.

        Re-normalising a record written by this module is a fixed point, so a
        record read back from the database and re-staged keeps its key.
        """
        key = self.resolved_key()
        record = dict(self.record)
        record[self.key_field] = key
        record["key"] = key
        if self.table == "ontology_extraction":
            # Scope is private to the staged batch: it is the only column that
            # decides which sources an extraction may be read through, so it
            # is never taken from an untrusted batch payload.
            record.pop("source_scope", None)
        return record


def _require(item: StagedItem) -> None:
    if "corpus" not in item.record:
        raise InvalidInputError(f"{item.table} requires corpus")
    if item.table == "ontology_reference":
        # A reference is not an assertion, so the one-field projection a
        # scoped read uses on assertions does not address it; without a
        # record key nothing identifies the reference and a batch of them
        # would look like one record staged twice.
        if not item.key and not item.record.get(item.key_field):
            raise InvalidInputError(
                "ontology_reference requires reference_key (from assertion, "
                "target, relation and locator)"
            )


def _check_sha256_field(item: StagedItem, name: str) -> None:
    value = item.record.get(name)
    if value is not None:
        ensure_sha256(value, label=f"{item.table} {name}")


def resolve_link_target(link: Any) -> tuple[str, str] | None:
    """Split a staged link value into ``(table, identifier)`` when it is a link.

    Links are explicit record ids (``source:abc123``, ``ontology_assertion:…``)
    written by the caller. A URI, an urn or any other string that only looks
    colon-separated is plain text, never a link.
    """
    if not isinstance(link, str):
        return None
    match = re.fullmatch(
        r"([a-z][a-z0-9_]*):([A-Za-z0-9_][A-Za-z0-9_.:\-]{0,397})", link
    )
    if not match:
        return None
    if match.group(1) not in ALL_TABLES:
        return None
    return match.group(1), match.group(2)


def _check_record_ref(item: StagedItem, name: str, table: str | None = None) -> None:
    value = item.record.get(name)
    if value is None:
        return
    record_id = validate_record_id(value, label=f"{item.table} {name}")
    if table is not None and record_id.split(":", 1)[0] != table:
        raise InvalidInputError(f"{item.table} {name} must be a {table} record")


def validate_staged_items(
    items: Iterable[StagedItem], notebook_ids: Iterable[str] | None
) -> list[StagedItem]:
    """Validate a whole batch before anything is written.

    The notebook scope is checked only where the batch is written under one
    (``stage_batch`` passes it). A caller validating records it has not yet
    scoped passes ``None`` and gets every check but that one; its corpus id is
    then checked for shape only, because whether the corpus exists is the
    staging step's question.
    """
    batch = list(items)
    if not batch:
        raise InvalidInputError("A batch must contain at least one item")
    from open_notebook.database.repository import ensure_record_id
    from open_notebook.ontology.repository import (  # local: avoids cycles
        _CORPUS_ID,
        parse_scope,
    )

    scoped = notebook_ids is not None
    scope = parse_scope(notebook_ids) if scoped else []
    seen: set[str] = set()
    for item in batch:
        _require(item)
        record = item.record
        if scoped:
            _check_record_ref(item, "corpus", "ontology_corpus")
        if not isinstance(record["corpus"], str) or not _CORPUS_ID.fullmatch(
            record["corpus"]
        ):
            raise InvalidInputError("corpus must be an ontology_corpus record")
        key = item.resolved_key()
        if key in seen:
            raise InvalidInputError(f"Duplicate staged record: {key}")
        seen.add(key)

        for reference_field in (
            "family",
            "edition",
            "part",
            "source",
            "segment",
            "passage",
            "supersedes",
        ):
            _check_record_ref(item, reference_field)
        for reference_field in (
            "asset",
            "binding",
            "assertion",
            "revision",
            "from_assertion",
            "to_assertion",
        ):
            if (
                item.table == "ontology_assertion_revision"
                and reference_field == "revision"
            ):
                continue
            _check_record_ref(item, reference_field)

        if item.table == "ontology_source_binding":
            _check_record_ref(item, "source", "source")
            _check_record_ref(item, "asset", "ontology_source_asset")
            _check_sha256_field(item, "asset_sha256")
            if "asset_sha256" not in record or not record["asset_sha256"]:
                raise InvalidInputError(
                    "ontology_source_binding requires the verified asset_sha256"
                )
            source_scope = record.get("source_scope")
            if source_scope is not None:
                if not isinstance(source_scope, list) or not source_scope:
                    raise InvalidInputError(
                        "ontology_source_binding source_scope must be a non-empty list"
                    )
                normalised_scope = {
                    str(ensure_record_id(value)) for value in source_scope
                }
                if not normalised_scope.issubset(set(scope)):
                    raise InvalidInputError(
                        "ontology_source_binding source_scope must stay inside the "
                        "batch notebook scope"
                    )
        elif item.table == "ontology_source_asset":
            _check_sha256_field(item, "sha256")
            if not record.get("sha256"):
                raise InvalidInputError(
                    "ontology_source_asset requires the verified file sha256"
                )
            if record.get("file_path") is not None and not isinstance(
                record["file_path"], str
            ):
                raise InvalidInputError(
                    "ontology_source_asset file_path is metadata only"
                )
        elif item.table == "ontology_assertion":
            knowledge_type = record.get("knowledge_type")
            if knowledge_type not in KNOWLEDGE_TYPES:
                raise InvalidInputError(f"Unknown knowledge_type: {knowledge_type!r}")
            if record.get("assertion_kind", "requirement") not in ASSERTION_KINDS:
                raise InvalidInputError(
                    f"Unknown assertion_kind: {record.get('assertion_kind')!r}"
                )
            if record.get("review_state", "unreviewed") not in REVIEW_STATES:
                raise InvalidInputError(
                    f"Unknown review_state: {record.get('review_state')!r}"
                )
            if not record.get("object_literal") and not record.get("object_iri"):
                raise InvalidInputError(
                    "ontology_assertion requires object_literal or object_iri"
                )
            for field_name in ("subject", "predicate"):
                if (
                    not isinstance(record.get(field_name), str)
                    or not record[field_name]
                ):
                    raise InvalidInputError(f"ontology_assertion requires {field_name}")
        elif item.table == "ontology_assertion_revision":
            _check_record_ref(item, "assertion", "ontology_assertion")
            _check_sha256_field(item, "content_sha256")
            revision = record.get("revision")
            if not isinstance(revision, int) or revision < 1:
                raise InvalidInputError("ontology_assertion_revision requires revision")
            if record.get("review_state", "unreviewed") not in REVIEW_STATES:
                raise InvalidInputError(
                    f"Unknown revision review_state: {record.get('review_state')!r}"
                )
        elif item.table == "ontology_evidence":
            _check_record_ref(item, "revision", "ontology_assertion_revision")
            _check_sha256_field(item, "quote_sha256")
            if record.get("source") is None:
                raise InvalidInputError("ontology_evidence requires a source")
        elif item.table == "ontology_segment":
            _check_record_ref(item, "source", "source")
            _check_record_ref(item, "asset", "ontology_source_asset")
            if not isinstance(record.get("text"), str):
                raise InvalidInputError("ontology_segment requires text")
            _check_sha256_field(item, "text_sha256")
        elif item.table == "ontology_review_event":
            if record.get("action") not in REVIEW_STATES:
                raise InvalidInputError(
                    f"Unknown review action: {record.get('action')!r}"
                )
            if not record.get("actor") or not record.get("occurred_at"):
                raise InvalidInputError(
                    "ontology_review_event requires actor and occurred_at"
                )
        elif item.table == "ontology_gap":
            if not record.get("kind") or not record.get("statement"):
                raise InvalidInputError("ontology_gap requires kind and statement")
    return batch


@dataclass
class PublicationResult:
    corpus_id: str
    snapshot_id: str
    previous_snapshot_id: str | None
    staged_item_count: int
    binding_generation: int
    already_published: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "corpus_id": self.corpus_id,
            "snapshot_id": self.snapshot_id,
            "previous_snapshot_id": self.previous_snapshot_id,
            "staged_item_count": self.staged_item_count,
            "binding_generation": self.binding_generation,
            "already_published": self.already_published,
        }


@dataclass
class ScopeResolution:
    corpus_id: str
    notebooks: list[str]
    sources: list[str]
    assets: list[str]
    binding_generation: int
    corpus_keys: list[str] = field(default_factory=list)
    bindings: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "corpus_id": self.corpus_id,
            "notebooks": list(self.notebooks),
            "sources": list(self.sources),
            "assets": list(self.assets),
            "binding_generation": self.binding_generation,
            "corpus_keys": list(self.corpus_keys),
            "bindings": list(self.bindings),
        }


def normalise_snapshot_kind(kind: str) -> str:
    if kind not in _SNAPSHOT_KINDS:
        raise InvalidInputError(f"Unknown snapshot kind: {kind!r}")
    return kind


#: Knowledge types whose records state a source claim or an ontology axiom.
#: A snapshot that lists none of them has nothing to reason over, so it cannot
#: be reviewed (a reviewer would be approving an export with no subject).
CLAIM_KNOWLEDGE_TYPES: frozenset[str] = frozenset(
    {
        "requirement",
        "design_rule",
        "equation",
        "material",
        "failure_mode",
        "test_method",
        "decision_method",
        "case_study",
        "lesson_learned",
        "concept",
    }
)


def key_length_ok(key: str) -> bool:
    return 0 < len(key) <= _MAX_KEY_LENGTH
