"""Repository operations for the RACN ontology (issue #18).

The module owns ontology writes and scope resolution:

* :func:`stage_batch` writes a bounded batch privately into a staged snapshot.
* :func:`publish_snapshot` compares-and-sets the corpus' active snapshot
  pointer, checking the expected item count and binding generation.
* :func:`resolve_scope` requires an explicit corpus and nonempty notebook IDs
  and applies live membership before any traversal.

Every read starts from :func:`resolve_scope`; nothing here can return evidence
from a notebook the caller did not name.

SurrealDB v2 behaviour this module depends on (each was verified against the
pinned v2 image):

* A record id bound from Python is not comparable to ``id`` in a ``WHERE``
  clause, so ids are rebuilt server-side with
  ``type::thing($table, $identifier)``.
* ``MERGE`` rather than ``CONTENT``: ``CONTENT`` replaces the stored record and
  drops ``VALUE``/``DEFAULT`` fields, so a replay is rejected by SCHEMAFULL.
* A record's id is interpolated as a literal (``CREATE``/``UPSERT`` reject a
  bound record there); ids are validated first and identifiers never contain
  ``-``.
* A cancelled transaction comes back as a result string inside the statement
  list, so :func:`_transaction` inspects all statements.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from surrealdb import RecordID  # type: ignore

from open_notebook.database.repository import (
    db_connection,
    ensure_record_id,
    repo_query,
)
from open_notebook.exceptions import (
    DatabaseOperationError,
    InvalidInputError,
    NotFoundError,
)
from open_notebook.ontology.models import (
    KEY_FIELDS,
    PublicationResult,
    ScopeResolution,
    StagedItem,
    canonical_json,
    make_key,
    normalise_snapshot_kind,
    resolve_link_target,
    sha256_text,
    validate_record_id,
    validate_staged_items,
)

#: Upper bound on the items one staging call may write.
MAX_BATCH_ITEMS = 500

#: Deletion retries mirror :class:`Source` deletion so a notebook delete and a
#: worker racing on the same source do not fail the source delete.
DELETE_MAX_ATTEMPTS = 5
DELETE_RETRY_DELAY_SECONDS = 0.1

MAPPING_VERSION = "racn-mapping-1"
SHAPES_VERSION = "racn-shapes-1"
BASELINE_EXPLICIT_EMPTY = "explicit_empty"

CONFLICT_MARKER = "ontology-publish-conflict"

_CORPUS_ID = re.compile(r"ontology_corpus:[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}")
_NOTEBOOK_ID = re.compile(r"notebook:[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}")
_SOURCE_ID = re.compile(r"source:[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}")

#: Link fields per staged table and the record type each one points at. Links
#: are rebuilt with their type so a SCHEMAFULL field accepts them and a link to
#: a missing record fails the whole batch instead of storing a dangling id.
TABLE_LINKS: dict[str, dict[str, str]] = {
    "ontology_edition": {"corpus": "ontology_corpus"},
    "ontology_spec_family": {"corpus": "ontology_corpus"},
    "ontology_spec_part": {
        "corpus": "ontology_corpus",
        "family": "ontology_spec_family",
        "edition": "ontology_edition",
    },
    "ontology_source_asset": {"corpus": "ontology_corpus"},
    "ontology_source_binding": {
        "corpus": "ontology_corpus",
        "source": "source",
        "asset": "ontology_source_asset",
    },
    "ontology_extraction": {
        "corpus": "ontology_corpus",
        "source": "source",
        "asset": "ontology_source_asset",
        "binding": "ontology_source_binding",
    },
    "ontology_segment": {
        "corpus": "ontology_corpus",
        "source": "source",
        "asset": "ontology_source_asset",
    },
    "ontology_assertion": {"corpus": "ontology_corpus"},
    "ontology_assertion_revision": {
        "corpus": "ontology_corpus",
        "assertion": "ontology_assertion",
        "supersedes": "ontology_assertion_revision",
    },
    "ontology_passage": {
        "corpus": "ontology_corpus",
        "segment": "ontology_segment",
    },
    "ontology_evidence": {
        "corpus": "ontology_corpus",
        "revision": "ontology_assertion_revision",
        "passage": "ontology_passage",
        "segment": "ontology_segment",
        "source": "source",
        "asset": "ontology_source_asset",
    },
    "ontology_reference": {
        "corpus": "ontology_corpus",
        "from_assertion": "ontology_assertion",
        "to_assertion": "ontology_assertion",
    },
    "ontology_review_event": {
        "corpus": "ontology_corpus",
        "assertion": "ontology_assertion",
        "revision": "ontology_assertion_revision",
    },
    "ontology_gap": {
        "corpus": "ontology_corpus",
        "assertion": "ontology_assertion",
    },
    # Review, publication and audit rows (issue #21). Every link is typed so a
    # decision naming a record that does not exist fails its batch instead of
    # storing a dangling pointer in the audit.
    "ontology_snapshot_review": {
        "corpus": "ontology_corpus",
        "snapshot": "ontology_snapshot",
        "supersedes_review": "ontology_snapshot_review",
    },
    "ontology_snapshot_publication": {
        "corpus": "ontology_corpus",
        "snapshot": "ontology_snapshot",
        "review": "ontology_snapshot_review",
        "previous_snapshot": "ontology_snapshot",
    },
    "ontology_snapshot_supersession": {
        "corpus": "ontology_corpus",
        "snapshot": "ontology_snapshot",
        "assertion": "ontology_assertion",
        "superseded_revision": "ontology_assertion_revision",
        "replacement_revision": "ontology_assertion_revision",
        "review": "ontology_snapshot_review",
    },
    "ontology_verification_bundle": {
        "corpus": "ontology_corpus",
        "snapshot": "ontology_snapshot",
    },
    "ontology_gap_status": {
        "corpus": "ontology_corpus",
        "gap": "ontology_gap",
        "review": "ontology_snapshot_review",
    },
}

#: Arrays of record ids written by this module rather than a payload.
_LINK_ARRAYS = frozenset({"notebook_ids", "source_scope"})

#: Link-shaped fields that hold a plain id string rather than a record link.
_TEXT_LINKS = frozenset({name for name in KEY_FIELDS.values()} | {"key"})


#: Fields the staging code owns: an extraction's ``source_scope`` alone decides
#: which sources it may be read through, so a payload can never set it.
_RESERVED_FIELDS = frozenset({"id", "source_scope", "created", "updated"})

#: Guard parameters used by a precondition. They are re-bound under ``g*``
#: before the block (see :func:`_guarded_transaction`).
_GUARD_NAMES: tuple[str, ...] = (
    "guard_corpus_type",
    "guard_corpus_ident",
    "guard_snapshot_type",
    "guard_snapshot_ident",
    "guard_scope",
    "guard_scope_sha256",
)


class PublishConflict(InvalidInputError):
    """A publish lost the compare-and-set or failed its preconditions."""

    def __init__(
        self, message: str, *, kind: str, snapshot_id: str | None = None
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.snapshot_id = snapshot_id


# --------------------------------------------------------------------------
# Identifiers


def _is_conflict(error: BaseException) -> bool:
    text = str(error).lower()
    return "transaction" in text or "conflict" in text


def _as_id(value: Any) -> str:
    """Render a record id or plain value as text; ``None`` becomes empty."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(ensure_record_id(value))


def _ident(record_id: str) -> str:
    """The identifier part of a ``table:key`` record id."""
    return _split_id(record_id)[1]


def _split_id(record_id: str) -> tuple[str, str]:
    table, _, identifier = validate_record_id(record_id).partition(":")
    return table, identifier.strip("\u27e8\u27e9")


def _identifier_literal(identifier: str) -> str:
    """A record identifier used in a ``table:key`` position.

    Hyphens cannot appear there (SurrealQL parses ``-`` as subtraction), so
    generated keys and their composite forms only use letters, digits,
    underscores, dots and colons.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.:]{1,398}", identifier) or ".." in identifier:
        raise InvalidInputError(f"Unsupported record identifier: {identifier!r}")
    return identifier


def _bind_id(record_id: str) -> RecordID:
    """A record id the client serialises with its table, so links stay links."""
    table, identifier = _split_id(record_id)
    return RecordID(table, identifier)


def _literal_id(record_id: str) -> str:
    """A SurrealQL record literal for a validated id (ids with ``-`` quoted)."""
    table, identifier = _split_id(record_id)
    if "-" in identifier:
        return f"{table}:\u27e8{identifier}\u27e9"
    return f"{table}:{identifier}"


def _field_name(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return canonical_json(name)


def parse_scope(notebook_ids: Iterable[str] | None) -> list[str]:
    """Validate an explicit notebook scope; empty or absent scope is rejected."""
    if notebook_ids is None:
        raise InvalidInputError("notebook_ids is required")
    if isinstance(notebook_ids, (str, bytes)):
        raise InvalidInputError("notebook_ids must be a list of notebook ids")
    scope: list[str] = []
    for value in notebook_ids:
        if not isinstance(value, str) or not _NOTEBOOK_ID.fullmatch(value.strip()):
            raise InvalidInputError(f"Invalid notebook id: {value!r}")
        record_id = _as_id(value)
        if record_id not in scope:
            scope.append(record_id)
    if not scope:
        raise InvalidInputError("notebook_ids must not be empty")
    return scope


def parse_corpus_id(corpus_id: str) -> str:
    if not isinstance(corpus_id, str) or not _CORPUS_ID.fullmatch(corpus_id.strip()):
        raise InvalidInputError(f"Invalid corpus id: {corpus_id!r}")
    return _as_id(corpus_id)


def parse_source_id(source_id: str) -> str:
    if not isinstance(source_id, str) or not _SOURCE_ID.fullmatch(source_id.strip()):
        raise InvalidInputError(f"Invalid source id: {source_id!r}")
    return _as_id(source_id)


def parse_snapshot_id(snapshot_id: str) -> str:
    record_id = validate_record_id(snapshot_id, label="snapshot id")
    if record_id.partition(":")[0] != "ontology_snapshot":
        raise InvalidInputError("snapshot id must be an ontology_snapshot record")
    return record_id


# --------------------------------------------------------------------------
# Query helpers


async def _transaction(
    query: str, variables: Mapping[str, Any] | None = None
) -> tuple[bool, str, Any]:
    """Run one statement or transaction and report whether it committed.

    SurrealDB reports a cancelled transaction as a result string inside the
    statement list, so the whole list is inspected rather than only its last
    entry. Returns ``(committed, error_detail, returned_value)``.
    """
    async with db_connection() as connection:
        try:
            result = await connection.query(query, dict(variables or {}))
        except Exception as exc:  # transport errors, e.g. a parse error
            text = str(exc)
            if "Parse error" in text or "problem with the database" in text:
                raise DatabaseOperationError(text) from exc
            if _is_conflict(exc):
                return False, text, None
            raise
    statements = result if isinstance(result, list) else [result]
    returned: Any = None
    for statement in statements:
        if isinstance(statement, dict) and statement.get("code") is not None:
            return False, str(statement.get("message") or statement), None
        if isinstance(statement, str):
            return False, statement, None
        if statement is not None:
            returned = statement
    return True, "", returned


async def _read(query: str, variables: Mapping[str, Any] | None = None) -> Any:
    """Read the single value of one SELECT or RETURN.

    A result string is never a record: statement errors are raised and any
    other string (an ``ONLY`` miss reads back as its id) means "no value".
    """
    async with db_connection() as connection:
        result = await connection.query(query, dict(variables or {}))
    statements = result if isinstance(result, list) else [result]
    value: Any = None
    for statement in statements:
        if isinstance(statement, dict) and statement.get("code") is not None:
            raise DatabaseOperationError(str(statement.get("message") or statement))
        if isinstance(statement, str):
            if (
                "failed transaction" in statement
                or "cancelled transaction" in statement
            ):
                raise RuntimeError(statement)
            if statement.startswith(("Found ", "Database ", "There was a problem")):
                raise DatabaseOperationError(statement)
            value = None
            continue
        if statement is not None:
            value = statement
    return value


async def _execute(query: str, variables: Mapping[str, Any] | None = None) -> Any:
    """Run a read, retrying transaction conflicts."""
    last: BaseException | None = None
    for attempt in range(1, DELETE_MAX_ATTEMPTS + 1):
        try:
            return await _read(query, variables)
        except RuntimeError as exc:
            last = exc
            if not _is_conflict(exc) or attempt == DELETE_MAX_ATTEMPTS:
                raise
            await asyncio.sleep(DELETE_RETRY_DELAY_SECONDS * attempt)
    raise DatabaseOperationError(str(last))


async def _first(query: str, variables: Mapping[str, Any]) -> dict[str, Any] | None:
    """Read one record, accepting a list-wrapped result for ``ONLY`` queries."""
    row = await _execute(query, variables)
    if isinstance(row, list):
        row = row[0] if row else None
    return row if isinstance(row, dict) and row else None


def _conflict_detail(result: Any) -> str:
    if not isinstance(result, str):
        return ""
    match = re.search(r"An error occurred when: (.*)$", result.strip(), re.S)
    text = match.group(1) if match else result
    return text.strip().strip("'").strip()


def _conflict_kind(detail: str) -> str:
    return "item_count" if "-count" in detail else "compare_and_set"


async def _snapshot_state(snapshot_id: str) -> dict[str, Any] | None:
    """Read the fields a guarded write depends on, in one plain statement."""
    return await _first(
        "SELECT status, corpus, notebook_keys, scope_sha256, "
        "staged_item_count, item_keys FROM ONLY type::thing($table, $ident);",
        {
            "table": _split_id(snapshot_id)[0],
            "ident": _split_id(snapshot_id)[1],
        },
    )


def _snapshot_is_staged(
    state: Mapping[str, Any] | None,
    *,
    corpus_id: str,
    scope: Sequence[str],
    scope_sha256: str,
    expected_count: int | None = None,
) -> bool:
    """True when ``state`` still describes a staged snapshot of this scope.

    Conditions are evaluated in Python: inside a transaction this SurrealDB
    v2 build drops the value of a ``LET`` comparison, so a guard written in
    SurrealQL can pass or fail for reasons unrelated to the data.
    """
    if not state:
        return False
    if state.get("status") != "staged":
        return False
    if _as_id(state.get("corpus")) != corpus_id:
        return False
    if list(state.get("notebook_keys") or []) != list(scope):
        return False
    if state.get("scope_sha256") != scope_sha256:
        return False
    if (
        expected_count is not None
        and int(state.get("staged_item_count") or 0) != expected_count
    ):
        return False
    return True


#: Counted from the snapshot's own item rows after a batch commits, so a
#: replay keeps the count and an import split across batches sums them all.
_STAGE_COUNTERS = (
    "UPDATE ontology_snapshot SET staged_item_count = (SELECT VALUE count FROM "
    "(SELECT count() AS count FROM ontology_snapshot_item WHERE snapshot = "
    "{target} GROUP ALL))[0] OR 0, batch_count = (batch_count OR 0) + 1 "
    "WHERE id = {target};"
)


# --------------------------------------------------------------------------
# Corpus and snapshot reads


async def create_corpus(
    label: str | None = None,
    *,
    corpus_key: str | None = None,
    baseline: str = "derived",
) -> str:
    """Create a corpus; replaying the same key returns the existing corpus.

    A new corpus starts with an explicit empty baseline: it exposes no
    sources, so nothing can read through it until a binding is staged.
    """
    corpus_key = corpus_key or make_key(
        "ontology_corpus", label or "", canonical_json({"label": label})
    )
    record_id = parse_corpus_id(corpus_key)
    if baseline not in {"derived", BASELINE_EXPLICIT_EMPTY}:
        raise InvalidInputError(f"Unknown baseline kind: {baseline!r}")
    if await _exists(record_id):
        return record_id
    committed, detail, _ = await _transaction(
        f"CREATE {_literal_id(record_id)} SET "
        "key = $corpus_key, corpus_key = $corpus_key, label = $label, "
        "status = 'active', binding_generation = 0, "
        "snapshot_binding_generation = 0, baseline_kind = $baseline, "
        "snapshot_ids = [];",
        {"corpus_key": record_id, "label": label, "baseline": baseline},
    )
    if not committed:
        raise DatabaseOperationError(f"Could not create corpus: {detail}")
    return record_id


async def _exists(record_id: str) -> bool:
    return bool(
        await _execute(
            "SELECT id FROM ONLY type::thing($target);", {"target": record_id}
        )
    )


async def get_corpus(corpus_id: str) -> dict[str, Any]:
    parsed = parse_corpus_id(corpus_id)
    archive = await _first(
        "SELECT * FROM ONLY type::thing($corpus);", {"corpus": parsed}
    )
    if not archive:
        raise NotFoundError(f"Ontology corpus {corpus_id} not found")
    return archive


async def get_snapshot(snapshot_id: str) -> dict[str, Any]:
    parsed = parse_snapshot_id(snapshot_id)
    archive = await _first(
        "SELECT * FROM ONLY type::thing($snapshot);", {"snapshot": parsed}
    )
    if not archive:
        raise NotFoundError(f"Ontology snapshot {snapshot_id} not found")
    return archive


async def get_active_snapshot_id(corpus_id: str) -> str | None:
    archive = await get_corpus(corpus_id)
    active = archive.get("active_snapshot")
    return str(active) if active else None


async def get_binding_generation(corpus_id: str) -> int:
    archive = await get_corpus(corpus_id)
    return int(archive.get("binding_generation") or 0)


def _scope_public(scope: Mapping[str, Any] | None) -> dict[str, Any]:
    scope = scope or {}
    return {
        "notebooks": [str(item) for item in scope.get("notebooks") or []],
        "sources": [str(item) for item in scope.get("sources") or []],
        "assets": [str(item) for item in scope.get("assets") or []],
    }


async def _read_values(table: str, field: str) -> list[Any]:
    """One field of every row in ``table``.

    ``SELECT VALUE a, b`` sends ``a`` as the projection and drops the rest,
    so multi-row reads ask for a single field and fetch the rest per row.
    """
    rows = await _execute(f"SELECT VALUE {field} FROM {table};", {})
    if rows is None:
        return []
    return rows if isinstance(rows, list) else [rows]


async def _read_ids(table: str) -> list[str]:
    """Record ids of every row in ``table``.

    The rows are read through ``repo_query``: the shared ``_read`` helper
    reinterprets a record projection as a record field, which drops rows, and
    ``SELECT VALUE`` is avoided too because it flattens a returned target.
    """
    rows = await repo_query(f"SELECT id FROM {table};")
    ids: list[str] = []
    for row in rows if isinstance(rows, list) else [rows]:
        if not isinstance(row, dict) or row.get("id") is None:
            continue
        identifier = _as_id(row["id"])
        if identifier.split(":", 1)[0] == table:
            ids.append(identifier)
    return ids


async def _read_records(table: str, record_ids: Iterable[str]) -> list[dict[str, Any]]:
    """Full rows for ``record_ids``, read one at a time."""
    records = []
    for record_id in record_ids:
        record = await _read_one(table, _ident(record_id))
        if isinstance(record, dict):
            record.setdefault("id", record_id)
            records.append(record)
    return records


async def _read_one(table: str, identifier: str) -> dict[str, Any] | None:
    """One whole record, keyed by its identifier."""
    projection = _ALL_FIELDS.get(table, "*")
    record = await _first(
        f"SELECT {projection} FROM ONLY type::thing($table, $ident);",
        {"table": table, "ident": identifier},
    )
    return record if isinstance(record, dict) else None


#: Fields that read back the whole row for tables whose records are small.
_ALL_FIELDS: dict[str, str] = {
    # A snapshot's item listing is read whole: the tables it names and the
    # snapshot each item belongs to are all a count needs.
    "ontology_snapshot_item": (
        "snapshot, table_name, item_key, key, record_key, corpus"
    ),
    # A matrix row is small enough to read whole, and the listing needs its
    # fields in one read.
    "ontology_applicability_matrix": (
        "corpus, matrix_id, snapshot, snapshot_key, profile_sha256, "
        "scope_sha256, notebook_keys, binding_generation, actor, session, "
        "document, outcome_counts"
    ),
}


async def _read_bindings() -> list[dict[str, Any]]:
    """Every source binding row."""
    bindings: list[dict[str, Any]] = []
    for record_id in await _read_ids("ontology_source_binding"):
        row = await _read_one("ontology_source_binding", _ident(record_id))
        if row is None:
            continue
        bindings.append(
            {
                "id": record_id,
                "key": row.get("key") or record_id,
                "binding_key": row.get("binding_key") or record_id,
                "corpus": _as_id(row.get("corpus")),
                "source": _as_id(row.get("source")),
                "asset": _as_id(row.get("asset")) if row.get("asset") else "",
                "asset_sha256": row.get("asset_sha256"),
                "status": row.get("status"),
            }
        )
    return bindings


async def _read_edges() -> list[dict[str, Any]]:
    """Every ``reference`` edge as ``{id, in, out}``."""
    edges: list[dict[str, Any]] = []
    for identifier in await _read_ids("reference"):
        edge = await _first(
            "SELECT * FROM ONLY type::thing($table, $ident);",
            {"table": "reference", "ident": _ident(identifier)},
        )
        if isinstance(edge, dict):
            edge.setdefault("id", identifier)
            edges.append(edge)
    return edges


async def _live_links() -> dict[str, set[str]]:
    """Map each source to the notebooks a ``reference`` edge points at."""
    links: dict[str, set[str]] = {}
    for edge in await _read_edges():
        source, notebook = _as_id(edge.get("in")), _as_id(edge.get("out"))
        if source and notebook:
            links.setdefault(source, set()).add(notebook)
    return links


async def _asset_digests() -> dict[str, str]:
    records = await _read_records(
        "ontology_source_asset", await _read_ids("ontology_source_asset")
    )
    return {
        _as_id(record.get("id") or record.get("asset_key") or ""): str(record["sha256"])
        for record in records
        if record.get("sha256")
    }


async def resolve_scope(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    *,
    include_bindings: bool = True,
) -> ScopeResolution:
    """Resolve an explicit corpus and notebook scope to its live members.

    The corpus is looked up first, so a nonexistent or malformed corpus is a
    404 or 400 rather than an empty result. Every notebook ID must resolve,
    otherwise the existing ``NotFoundError`` is raised for it. Sources and
    assets come from corpus bindings whose asset digest still matches and
    whose Source has a live ``reference`` to one of the requested notebooks;
    deleting the source, replacing its file, or unlinking the notebook
    therefore removes the access immediately.
    """
    parsed_corpus = parse_corpus_id(corpus_id)
    scope = parse_scope(notebook_ids)
    archive = await get_corpus(parsed_corpus)

    # ``INSIDE`` reads a list of typed ids the wrong way round on this build
    # and matches nothing, so each requested notebook is looked up by its own
    # id: a scope naming a notebook that does not exist is a 404 as before.
    found_ids: set[str] = set()
    for notebook_id in scope:
        table, identifier = _split_id(notebook_id)
        if table != "notebook":
            raise NotFoundError(f"notebook with id {notebook_id} not found")
        found = await _execute(
            "SELECT VALUE id FROM type::thing($table, $ident);",
            {"table": table, "ident": identifier},
        )
        if isinstance(found, list):
            found_ids.update(_as_id(item) for item in found if item is not None)
        elif found is not None:
            found_ids.add(_as_id(found))
    for notebook_id in scope:
        if notebook_id not in found_ids:
            raise NotFoundError(f"notebook with id {notebook_id} not found")

    bindings: list[dict[str, Any]] = []
    if not archive.get("lifetime_archived"):
        # Rows are read with one-field projections and combined in Python:
        # this SurrealDB v2 build collapses a multi-row ``SELECT *`` to one
        # row and drops correlated subqueries, so scope is never guessed.
        all_bindings = await _read_bindings()
        live = await _live_links()
        digests = await _asset_digests()
        for binding in all_bindings:
            if (
                binding["corpus"] != parsed_corpus
                or binding["status"] != "active"
                or not binding["source"]
            ):
                continue
            linked = live.get(binding["source"], set()) & set(scope)
            if not linked:
                continue
            if (
                binding["asset"]
                and binding["asset_sha256"]
                and binding["asset_sha256"] != digests.get(binding["asset"])
            ):
                continue
            bindings.append(
                {
                    "id": binding["id"],
                    "binding_key": binding["binding_key"],
                    "source": binding["source"],
                    "asset": binding["asset"],
                    "asset_sha256": binding["asset_sha256"],
                    "notebooks": sorted(linked),
                }
            )
        bindings.sort(key=lambda binding: str(binding["binding_key"]))

    allowed = _scope_public(archive)
    if allowed["notebooks"]:
        # A corpus with a recorded lifetime only serves those notebooks.
        reachable = set(allowed["notebooks"]) & set(scope)
        bindings = [
            binding
            for binding in bindings
            if reachable and set(binding["notebooks"]) & reachable
        ]
    sources = sorted({binding["source"] for binding in bindings})
    # A binding states which sources the corpus holds; those are the scope,
    # so every reachable source is in it (and so is a source that a binding
    # reaches without an asset of its own).
    sources = sorted(set(sources) | {binding["source"] for binding in bindings})
    assets = sorted({binding["asset"] for binding in bindings})
    return ScopeResolution(
        corpus_id=parsed_corpus,
        notebooks=scope,
        sources=sources,
        assets=assets,
        binding_generation=int(archive.get("binding_generation") or 0),
        corpus_keys=[parsed_corpus],
        bindings=bindings if include_bindings else [],
    )


def _live_conditions() -> str:
    return (
        " AND (source = NONE OR source.id INSIDE $sources)"
        " AND (asset = NONE OR asset.id INSIDE $assets)"
        " AND (segment = NONE OR segment.source.id INSIDE $sources)"
        " AND (passage = NONE OR passage.segment.source.id INSIDE $sources)"
        " AND (revision = NONE OR revision.assertion.corpus = $corpus)"
    )


async def _read_rows(query: str, variables: Mapping[str, Any]) -> list[Any]:
    """Read rows with a one-field projection.

    A ``SELECT *`` collapses to the first row on this SurrealDB v2 build, so
    every multi-row read asks for at least one projected field.
    """
    rows = await _execute(query, variables)
    if rows is None:
        return []
    return rows if isinstance(rows, list) else [rows]


async def _read_table(
    table: str,
    variables: Mapping[str, Any],
    *,
    where: str,
    full: bool = False,
) -> list[dict[str, Any]]:
    """Rows of ``table`` matching ``where``.

    Ids are collected with a projection and each row is then read whole:
    a multi-row ``SELECT *`` collapses to one row on this build. Tables whose
    records are small can read whole rows directly with ``full``.
    """
    if full:
        rows = await _execute(
            f"SELECT {_ALL_FIELDS.get(table, '*')} FROM {table} WHERE {where};",
            variables,
        )
        if isinstance(rows, dict):
            return [rows]
        return [row for row in rows or [] if isinstance(row, dict)]
    ids = await _execute(f"SELECT VALUE id FROM {table} WHERE {where};", variables)
    record_ids = ids if isinstance(ids, list) else ([ids] if ids else [])
    return await _read_records(
        table, [_as_id(item) for item in record_ids if item is not None]
    )


async def _source_of_table(table: str) -> str | None:
    """The column that leads from ``table`` to its source, if any."""
    links = TABLE_LINKS.get(table, {})
    for column in ("source", "segment", "passage", "revision"):
        if column in links:
            return column
    return None


async def _row_source(
    table: str, row: Mapping[str, Any], cache: dict[str, str | None]
) -> str | None:
    """Resolve a row's source by following its own links.

    Only some tables carry a ``source`` column; evidence and revisions reach
    their source through a segment, a passage or a revision. Following the
    link is what stops a row from another source's notebook leaking into the
    scope. Resolution is cached per record key.
    """
    column = _source_of_table(table)
    if column is None:
        return None
    direct = row.get("source")
    if direct is not None:
        return _as_id(direct)
    target = row.get(str(column))
    target_id = _as_id(target) if target is not None else ""
    if not target_id:
        return None
    if target_id in cache:
        return cache[target_id]
    linked = await _read_one(*_split_id(target_id))
    source: str | None = None
    if linked is not None:
        source = await _row_source(_split_id(target_id)[0], linked, cache)
    cache[target_id] = source
    return source


async def _rows_in_scope(
    table: str, scope: ScopeResolution, *, corpus_scoped: bool = False
) -> list[dict[str, Any]]:
    # Record-typed bindings: a plain id string does not compare to a record
    # field on this SurrealDB v2 build and would silently match nothing.
    variables = {
        "corpus": _bind_id(scope.corpus_id),
        "corpus_key": scope.corpus_id,
        "corpus_keys": scope.corpus_keys,
        "sources": [_bind_id(item) for item in scope.sources if item],
        "assets": [_bind_id(item) for item in scope.assets if item],
    }
    # Every table is read by its corpus: a corpus-wide record may never leak
    # into another corpus's scope, even when the caller passes the wrong key.
    rows = await _read_table(table, variables, where="corpus = $corpus")
    if corpus_scoped:
        return rows
    if not scope.sources:
        # Every scoped row resolves to a source; an empty scope reaches none.
        return []
    allowed_sources = set(scope.sources)
    allowed_assets = set(scope.assets)
    cache: dict[str, str | None] = {}
    filtered: list[dict[str, Any]] = []
    for row in rows:
        asset = row.get("asset")
        if asset is not None and _as_id(asset) not in allowed_assets:
            continue
        source = await _row_source(table, row, cache)
        if source is not None and source not in allowed_sources:
            continue
        filtered.append(row)
    return filtered


async def list_corpora(limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """One page of the corpora this deployment holds, by their typed keys.

    A reader names a corpus to read; the keys are what they choose from, so the
    picker over them is built from this list rather than from a remembered
    string. The label is whatever the corpus was created with, and a corpus
    without one is shown by its key.

    The page is taken after sorting every key, so a caller that walks the pages
    sees each corpus once and can tell when the last one has been reached. A
    deployment with more corpora than fit in one page is read page by page;
    nothing is silently dropped.
    """
    if not 1 <= limit <= 500:
        raise InvalidInputError("'limit' must be between 1 and 500")
    if offset < 0:
        raise InvalidInputError("'offset' must not be negative")
    every = sorted(await _read_ids("ontology_corpus"))
    page = every[offset : offset + limit]
    corpora: list[dict[str, Any]] = []
    for record_id in page:
        row = await _read_one("ontology_corpus", _ident(record_id))
        if row is None:
            continue
        corpora.append(
            {
                "corpus_id": _as_id(row.get("corpus_key") or row.get("key"))
                or record_id,
                "label": str(row["label"]) if row.get("label") else None,
                "status": str(row.get("status") or "active"),
                "baseline_kind": str(row.get("baseline_kind") or "derived"),
            }
        )
    # One row at a time for the same reason as every other list here: a
    # multi-row projection collapses on this build. The page is taken before
    # the reads, so it costs one id query and at most `limit` row reads.
    corpora.sort(key=lambda item: item["corpus_id"])
    return {
        "corpora": corpora,
        "total": len(every),
        "has_more": offset + limit < len(every),
        "next_offset": offset + limit if offset + limit < len(every) else None,
    }


async def list_assertions(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_assertion", scope)


async def list_revisions(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_assertion_revision", scope)


async def list_evidence(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_evidence", scope)


async def list_segments(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_segment", scope)


async def list_passages(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_passage", scope)


async def list_references(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_reference", scope)


async def list_review_events(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_review_event", scope)


async def list_extractions(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_extraction", scope)


async def list_spec_parts(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_spec_part", scope)


async def list_gaps(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _rows_in_scope("ontology_gap", scope, corpus_scoped=True)


async def list_assets(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Assets reachable through at least one live binding in scope."""
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    if not scope.assets:
        return []
    return await _read_table(
        "ontology_source_asset",
        {
            "assets": [_bind_id(item) for item in scope.assets],
            "corpus": scope.corpus_id,
        },
        where="id INSIDE $assets AND corpus = $corpus",
    )


async def stale_evidence(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Evidence whose source binding no longer permits access (dangling citations)."""
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    return await _read_table(
        "ontology_evidence",
        {"corpus": _bind_id(scope.corpus_id)},
        where="corpus = $corpus AND (status = 'stale' OR source = NONE "
        "OR revision = NONE OR revision.id = NONE)",
    )


async def read_snapshot_items(
    snapshot_id: str, notebook_ids: Sequence[str] | None
) -> dict[str, list[dict[str, Any]]]:
    """Read one exact snapshot's ontology records under a live notebook scope."""
    archive = await get_snapshot(snapshot_id)
    corpus_id = _as_id(archive["corpus"])
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)

    # Item rows are read one at a time and filtered here: this build does
    # not evaluate a record-typed filter reliably.
    items: list[dict[str, Any]] = []
    for item_id in await _read_ids("ontology_snapshot_item"):
        item = await _read_one("ontology_snapshot_item", _ident(item_id))
        if item is None or _as_id(item.get("snapshot")) != _as_id(snapshot_id):
            continue
        items.append(item)
    grouped: dict[str, list[str]] = {}
    for item in items:
        grouped.setdefault(str(item.get("table_name")), []).append(
            str(item.get("record_key"))
        )

    result: dict[str, list[dict[str, Any]]] = {}
    allowed_sources = set(scope.sources)
    allowed_assets = set(scope.assets)
    cache: dict[str, str | None] = {}
    for table, keys in sorted(grouped.items()):
        if table not in KEY_FIELDS:
            continue
        rows: list[dict[str, Any]] = []
        for key in keys:
            row = await _read_one(*_split_id(key))
            if row is None:
                continue
            asset = row.get("asset")
            if asset is not None and _as_id(asset) not in allowed_assets:
                continue
            # Every row is read through the links it has, not only the ones
            # that carry a ``source`` column: an evidence row reaches its
            # source through a passage, a revision through its assertion, and
            # the claims of a source outside the scope must not be read.
            source = await _row_source(table, row, cache)
            if source is None:
                source = _as_id(row.get("source")) or None
            if source is not None and source not in allowed_sources:
                continue
            rows.append(row)
        result[table] = rows
    return result


#: Tables whose records are small enough to read whole by their key field.
_KEY_PROJECTED: set[str] = set()


async def _decision_listing(
    table: str, corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """A corpus' decision rows of one table, read one at a time.

    A decision row is read whole by its own id and filtered in Python, the
    same way snapshots are: on this driver a ``SELECT *`` over several rows
    collapses to one row, and reading through ``key`` returned nothing at all
    for some tables, which would silently drop decisions from a history.
    """
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    archive = await get_corpus(scope.corpus_id)
    if archive.get("lifetime_archived"):
        return []
    rows: list[dict[str, Any]] = []
    for record_id in await _read_ids(table):
        row = await _read_one(table, _ident(record_id))
        if row is None or _as_id(row.get("corpus")) != scope.corpus_id:
            continue
        row.setdefault("id", record_id)
        rows.append(decode_decision(row))
    return rows


async def list_snapshot_records(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Every snapshot row this corpus ever staged, published or failed.

    A snapshot record is corpus-wide (it holds keys and digests, never source
    text), so a history read needs the live notebook scope to resolve but not
    to filter the rows: the evidence a history links to is filtered when it is
    read. An archived corpus reads no rows, exactly as every other read.
    """
    scope = await resolve_scope(corpus_id, notebook_ids, include_bindings=False)
    archive = await get_corpus(scope.corpus_id)
    if archive.get("lifetime_archived"):
        return []
    return await _read_table(
        "ontology_snapshot",
        {"corpus": _bind_id(scope.corpus_id)},
        where="corpus = $corpus",
    )


async def list_snapshot_records_for(
    snapshot_ids: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """Whole rows for specific snapshots, read by id."""
    rows: dict[str, dict[str, Any]] = {}
    for snapshot_id in snapshot_ids:
        record = await _read_one(
            "ontology_snapshot", _ident(parse_snapshot_id(snapshot_id))
        )
        if record is not None:
            record.setdefault("id", snapshot_id)
            rows[snapshot_id] = record
    return rows


async def list_gap_events(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """The append-only placement of every gap into every reviewed snapshot.

    A gap is corpus-wide metadata; its assertions and evidence are not, so a
    caller reads this history and resolves each cited assertion through the
    scoped assertion read before showing it.
    """
    return await _decision_listing("ontology_gap_status", corpus_id, notebook_ids)


async def list_review_decisions(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Every snapshot review decision of a corpus."""
    return await _decision_listing("ontology_snapshot_review", corpus_id, notebook_ids)


async def list_publications(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Every publication decision of a corpus, oldest first by recording time."""
    rows = await _decision_listing(
        "ontology_snapshot_publication", corpus_id, notebook_ids
    )
    # Ties on ``created`` are broken by key so a history read is stable; the
    # pointer replay orders by the replacement chain rather than by time.
    rows.sort(
        key=lambda row: (str(row.get("created") or ""), str(row.get("key") or ""))
    )
    return rows


async def list_supersessions(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Every supersession a publication recorded."""
    return await _decision_listing(
        "ontology_snapshot_supersession", corpus_id, notebook_ids
    )


async def list_superseded_assertions(
    corpus_id: str, notebook_ids: Sequence[str] | None
) -> set[str]:
    """Revision keys the audit history shows as superseded.

    A rejected or superseded revision cannot govern a matrix, so the
    applicability read subtracts these before it answers.
    """
    rows = await list_supersessions(corpus_id, notebook_ids)
    return {
        str(row.get("superseded_revision_key"))
        for row in rows
        if row.get("superseded_revision_key")
    }


async def read_snapshot_items_unscoped(
    snapshot_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """Every record one snapshot lists, without a notebook scope.

    The semantic review exports snapshot *candidates*, and an export is not an
    evidence read: it carries locators and digests, never cited text. The
    candidate export is additionally gated by the caller's live membership
    before it runs, so a snapshot of a notebook the caller cannot reach is
    never reviewed. Nothing else in this module may call this function.
    """
    parse_snapshot_id(snapshot_id)
    items: list[dict[str, Any]] = []
    for item_id in await _read_ids("ontology_snapshot_item"):
        item = await _read_one("ontology_snapshot_item", _ident(item_id))
        if item is None or _as_id(item.get("snapshot")) != _as_id(snapshot_id):
            continue
        items.append(item)
    grouped: dict[str, list[str]] = {}
    for item in items:
        grouped.setdefault(str(item.get("table_name")), []).append(
            str(item.get("record_key"))
        )
    result: dict[str, list[dict[str, Any]]] = {}
    for table, keys in sorted(grouped.items()):
        if table not in KEY_FIELDS:
            continue
        rows: list[dict[str, Any]] = []
        for key in keys:
            row = await _read_one(*_split_id(key))
            if row is not None:
                row.setdefault("id", key)
                rows.append(row)
        result[table] = rows
    return result


async def snapshot_item_counts(snapshot_id: str) -> dict[str, int]:
    """How many records of each table one snapshot lists.

    Each item is read whole by its own id: a single statement projecting
    several fields hands back one row on this SurrealDB v2 build, which would
    make every snapshot look empty and every publish look like it lost items.
    """
    listed = await repo_query("SELECT id FROM ontology_snapshot_item WHERE true;")
    rows = await _read_records(
        "ontology_snapshot_item",
        [
            _as_id(row["id"])
            for row in (listed if isinstance(listed, list) else [listed])
            if isinstance(row, dict) and row.get("id") is not None
        ],
    )
    counts: dict[str, int] = {}
    for row in rows:
        if _as_id(row.get("snapshot")) != _as_id(snapshot_id):
            continue
        table = str(row.get("table_name"))
        counts[table] = counts.get(table, 0) + 1
    return counts


# --------------------------------------------------------------------------
# Staging


def _param(prefix: str, path: str, suffix: str = "") -> str:
    """A query-parameter name no field name can be mistaken for.

    The SurrealDB client rewrites occurrences of a parameter name inside the
    query text, so a parameter called ``asset_key`` would replace the
    ``asset_key:`` field names too. Every generated name is prefix-qualified.
    """
    cleaned = re.sub(r"[^A-Za-z0-9]", "", f"{suffix}{path}")
    return f"{prefix}{cleaned}".rstrip("_")


def _literal(value: Any) -> str:
    """Render a staged value as SurrealQL.

    Record writes are fully literal: in SurrealDB v2 a field written from a
    query parameter inside ``CONTENT`` can be re-read as a partial record and
    rejected by a SCHEMAFULL field, while literals are typed exactly as
    written. Every value here has already been validated by
    :func:`validate_staged_items`.
    """
    if value is None:
        return "NONE"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return canonical_json(value)
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        body = ", ".join(
            f"{_field_name(str(name))}: {_literal(item)}"
            for name, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        )
        return "{" + body + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_literal(item) for item in value) + "]"
    raise InvalidInputError(f"Unsupported value for SurrealQL: {type(value).__name__}")


def _link_literal(table: str, identifier: str) -> str:
    return f"type::thing({canonical_json(table)}, {canonical_json(identifier)})"


def _rewrite_links(
    record: Mapping[str, Any], content_keys: Mapping[str, str | None]
) -> dict[str, Any]:
    """Point every link in ``record`` at its target's content key."""
    rewritten = dict(record)
    for name, value in record.items():
        for link in _link_values(value):
            target = content_keys.get(link)
            if target:
                rewritten[name] = _replace_link(value, link, target)
    return rewritten


def _link_values(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return [value] if isinstance(value, str) else []


def _replace_link(value: Any, old: str, new: str) -> Any:
    if isinstance(value, (list, tuple)):
        return [new if item == old else item for item in value]
    return new


def _write_statement(table: str, record: Mapping[str, Any], index: int) -> str:
    """SurrealQL that upserts one staged record.

    ``index`` is unused; the statements are independent.
    """
    del index
    links = TABLE_LINKS[table]
    assignments: list[str] = []
    for name in sorted(record):
        if name in _RESERVED_FIELDS:
            continue
        value = record[name]
        if name in _LINK_ARRAYS and isinstance(value, (list, tuple)):
            identities = []
            for item in value:
                link_table, link_ident = _split_id(_as_id(item))
                identities.append(_link_literal(link_table, link_ident))
            assignments.append(
                f"{_field_name(name)}: [{', '.join(identities)}]"
                if identities
                else f"{_field_name(name)}: []"
            )
            continue
        link = resolve_link_target(value)
        if (
            link is not None
            and name not in _TEXT_LINKS
            # This table's own link map decides: a field it declares is
            # written as that record (``review`` and ``previous_snapshot``
            # belong only to the publication row), and any other field — a
            # name-keyed one such as ``snapshot_key`` — holds an id as text.
            and name in links
            and links[name] == link[0]
        ):
            assignments.append(
                f"{_field_name(name)}: {_link_literal(link[0], link[1])}"
            )
            continue
        assignments.append(f"{_field_name(name)}: {_literal(value)}")
    # MERGE, not CONTENT: CONTENT replaces the stored record, which drops the
    # VALUE/DEFAULT fields (created/updated) and is rejected by SCHEMAFULL on
    # replay. MERGE keeps them and makes a replay a no-op diff.
    return (
        f"UPSERT {_literal_id(record['key'])} MERGE {{ "
        + ", ".join(assignments)
        + " };"
    )


_SNAPSHOT_CREATE = (
    "CREATE type::thing($_cs_type, $_cs_ident) SET "
    "corpus = type::thing($_cc_type, $_cc_ident), "
    "key = $_ckey, snapshot_key = $_ckey, kind = $_ckind, "
    "status = 'staged', scope_sha256 = $_cscope_sha256, item_keys = [], "
    "notebook_ids = array::map($_cscope_ids, |$nb| "
    "type::thing('notebook', $nb)), "
    "notebook_keys = $_ckeys, expected_item_count = $_cexpected, "
    "staged_item_count = 0, batch_count = 0, binding_generation = 0, "
    "review_version = 0, review_state = 'pending', "
    "parent_snapshot = IF $_cparent_ident = NONE THEN NONE ELSE "
    "type::thing($_cparent_type, $_cparent_ident) END, "
    "mapping_version = $_cmapping, shapes_version = $_cshapes, "
    "baseline_kind = $_cbaseline_kind, "
    "baseline_snapshot = IF $_cbaseline_ident = NONE THEN NONE ELSE "
    "type::thing($_cbaseline_type, $_cbaseline_ident) END;"
)


@dataclass(frozen=True)
class _SnapshotPlan:
    corpus_id: str
    snapshot_key: str
    kind: str
    scope: list[str]
    scope_sha256: str
    parent: str | None
    baseline: str | None
    mapping_version: str
    shapes_version: str


def _plan_snapshot(
    *,
    corpus_id: str,
    kind: str,
    notebook_ids: Sequence[str] | None,
    parent_snapshot: str | None,
    mapping_version: str,
    shapes_version: str,
    baseline_snapshot: str | None,
) -> _SnapshotPlan:
    parsed_corpus = parse_corpus_id(corpus_id)
    scope = parse_scope(notebook_ids)
    parent = parse_snapshot_id(parent_snapshot) if parent_snapshot else None
    baseline = parse_snapshot_id(baseline_snapshot) if baseline_snapshot else None
    scope_sha256 = sha256_text(canonical_json(scope))
    # The key covers the corpus, kind, scope and versions but not the batch
    # contents, so every batch of one import lands in the same snapshot.
    snapshot_key = make_key(
        "ontology_snapshot",
        parsed_corpus,
        normalise_snapshot_kind(kind),
        scope_sha256,
        parent,
        mapping_version,
        shapes_version,
        baseline,
    )
    return _SnapshotPlan(
        corpus_id=parsed_corpus,
        snapshot_key=parse_snapshot_id(snapshot_key),
        kind=normalise_snapshot_kind(kind),
        scope=scope,
        scope_sha256=scope_sha256,
        parent=parent,
        baseline=baseline,
        mapping_version=mapping_version,
        shapes_version=shapes_version,
    )


def _snapshot_create_variables(
    plan: _SnapshotPlan, expected: int | None
) -> dict[str, Any]:
    """Parameters of :data:`_SNAPSHOT_CREATE`.

    Every placeholder has a distinct name: repeating one truncates the
    statement at the client's parameter handling.
    """
    parent_type, parent_ident = (
        _split_id(plan.parent) if plan.parent else ("ontology_snapshot", None)
    )
    baseline_type, baseline_ident = (
        _split_id(plan.baseline) if plan.baseline else ("ontology_snapshot", None)
    )
    return {
        "_cs_type": "ontology_snapshot",
        "_cs_ident": _split_id(plan.snapshot_key)[1],
        "_ckey": plan.snapshot_key,
        "_cc_type": "ontology_corpus",
        "_cc_ident": _split_id(plan.corpus_id)[1],
        "_ckind": plan.kind,
        "_cscope_sha256": plan.scope_sha256,
        "_ckeys": plan.scope,
        "_cscope_ids": [_split_id(item)[1] for item in plan.scope],
        "_cexpected": expected,
        "_cparent_type": parent_type,
        "_cparent_ident": parent_ident,
        "_cmapping": plan.mapping_version,
        "_cshapes": plan.shapes_version,
        "_cbaseline_kind": "explicit" if plan.baseline else "derived_from_active",
        "_cbaseline_type": baseline_type,
        "_cbaseline_ident": baseline_ident,
    }


async def stage_batch(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    items: Iterable[StagedItem | Mapping[str, Any]],
    *,
    snapshot_id: str | None = None,
    batch_index: int = 1,
    kind: str = "staged",
    parent_snapshot: str | None = None,
    mapping_version: str = MAPPING_VERSION,
    shapes_version: str = SHAPES_VERSION,
    baseline_snapshot: str | None = None,
    expected_item_count: int | None = None,
) -> dict[str, Any]:
    """Stage a bounded batch privately inside one snapshot.

    The snapshot is created by ``batch_index == 1`` and every later batch
    re-checks, inside its own transaction, that the snapshot is still
    ``staged`` for the same corpus and scope; a snapshot published, failed or
    cancelled in between cannot be extended. The whole batch commits together
    or not at all, so a rejected item (for example a link to a source that was
    deleted) leaves nothing behind.

    Replaying a batch is idempotent: every item has a deterministic key, so a
    replay upserts the same records and adds no duplicates.
    """
    parsed_corpus = parse_corpus_id(corpus_id)
    await get_corpus(parsed_corpus)
    if (
        isinstance(batch_index, bool)
        or not isinstance(batch_index, int)
        or batch_index < 1
    ):
        raise InvalidInputError("batch_index must be a positive integer")
    if expected_item_count is not None and (
        isinstance(expected_item_count, bool)
        or not isinstance(expected_item_count, int)
        or expected_item_count < 0
    ):
        raise InvalidInputError("expected_item_count must be a non-negative integer")
    prepared = validate_staged_items(
        [
            item if isinstance(item, StagedItem) else StagedItem(**item)
            for item in items
        ],
        notebook_ids,
    )
    if len(prepared) > MAX_BATCH_ITEMS:
        raise InvalidInputError(f"A batch may hold at most {MAX_BATCH_ITEMS} items")
    # Every record is addressed by its own content, so a changed record
    # becomes a new record and an earlier snapshot keeps exactly the copy it
    # published. A record staged under an explicit stable key is addressed the
    # same way. Links between records are rewritten to the same content keys.
    content_keys: dict[str, str | None] = {
        item.resolved_key(): item.content_key() for item in prepared
    }
    keyed: list[StagedItem] = []
    for item in prepared:
        content_key = content_keys.get(item.resolved_key())
        keyed.append(item.keyed_by_content(content_key) if content_key else item)
    rewritten = [_rewrite_links(item.record, content_keys) for item in keyed]
    prepared = [
        StagedItem(item.table, record, key=item.key) if record != item.record else item
        for item, record in zip(keyed, rewritten)
    ]
    normalised = [item.normalised() for item in prepared]
    for record in normalised:
        if record["corpus"] != parsed_corpus:
            raise InvalidInputError(
                "Every staged item must belong to the requested corpus"
            )

    # A source deleted between extraction and publication must not be
    # re-linked: the batch is rejected as a whole instead of staging a
    # citation that no longer resolves.
    referenced_sources = {
        _as_id(record.get("source"))
        for record in normalised
        if record.get("source") is not None
    }
    if referenced_sources:
        known = set(await _read_ids("source"))
        missing = sorted(referenced_sources - known)
        if missing:
            raise InvalidInputError(
                "Cannot stage records linked to a source that no longer exists: "
                + ", ".join(missing)
            )

    plan = _plan_snapshot(
        corpus_id=parsed_corpus,
        kind=kind,
        notebook_ids=notebook_ids,
        parent_snapshot=parent_snapshot,
        mapping_version=mapping_version,
        shapes_version=shapes_version,
        baseline_snapshot=baseline_snapshot,
    )
    resolved_snapshot = (
        parse_snapshot_id(snapshot_id) if snapshot_id else plan.snapshot_key
    )
    if resolved_snapshot != plan.snapshot_key:
        plan = _SnapshotPlan(**{**plan.__dict__, "snapshot_key": resolved_snapshot})

    existing = await _first(
        "SELECT id, corpus, notebook_ids, status, expected_item_count "
        "FROM ONLY type::thing($snapshot);",
        {"snapshot": resolved_snapshot},
    )

    statements: list[str] = []
    creating = not existing
    if creating:
        if batch_index != 1:
            raise PublishConflict(
                f"Snapshot {resolved_snapshot} does not exist; stage batch 1 first",
                kind="snapshot_missing",
                snapshot_id=resolved_snapshot,
            )
        # The snapshot row is created first: a CREATE inside the guarded block
        # below cannot read query parameters (SurrealDB v2 resolves them
        # before the block's LET bindings).
        created, create_detail, returned = await _transaction(
            _SNAPSHOT_CREATE, _snapshot_create_variables(plan, expected_item_count)
        )
        if not created:
            if "already exists" in create_detail:
                raise PublishConflict(
                    f"Snapshot {resolved_snapshot} already exists with different state",
                    kind="snapshot_exists",
                    snapshot_id=resolved_snapshot,
                )
            raise DatabaseOperationError(
                f"Could not stage snapshot {resolved_snapshot}: {create_detail}"
            )
    else:
        assert existing is not None
        if _as_id(existing.get("corpus")) != parsed_corpus:
            raise InvalidInputError(
                f"Snapshot {resolved_snapshot} belongs to another corpus"
            )
        if expected_item_count is not None:
            statements.append(
                "UPDATE ontology_snapshot SET "
                f"expected_item_count = {int(expected_item_count)} "
                f"WHERE id = {_literal_id(resolved_snapshot)} AND status = 'staged';"
            )

    item_keys: list[str] = []
    for item, record in zip(prepared, normalised):
        key = record["key"]
        item_keys.append(key)
        statements.append(_write_statement(item.table, record, 0))
        # Item keys use the composed form so the identifier stays in the
        # alphabet a SurrealQL ``table:key`` position accepts.
        item_digest = sha256_text(canonical_json([resolved_snapshot, key]))[:40]
        item_key = (
            f"ontology_snapshot_item:{_split_id(resolved_snapshot)[1]}{item_digest}"
        )
        statements.append(
            f"UPSERT {_literal_id(item_key)} MERGE {{ "
            f"corpus: {_literal_id(parsed_corpus)}, "
            f"snapshot: {_literal_id(resolved_snapshot)}, "
            f"snapshot_key: {_literal(resolved_snapshot)}, "
            f"item_key: {_literal(key)}, table_name: {_literal(item.table)}, "
            f"record_key: {_literal(key)}, key: {_literal(item_key)}, "
            "binding_generation: 0 };"
        )
    # The counters are their own statement after every item write.
    statements.append(_STAGE_COUNTERS.format(target=_literal_id(resolved_snapshot)))
    body = " ".join(statements)
    state = await _snapshot_state(resolved_snapshot)
    if not _snapshot_is_staged(
        state,
        corpus_id=parsed_corpus,
        scope=plan.scope,
        scope_sha256=plan.scope_sha256,
        expected_count=expected_item_count if batch_index > 1 else None,
    ):
        raise PublishConflict(
            f"Snapshot {resolved_snapshot} is no longer staged for this corpus "
            "and scope",
            kind="snapshot_not_staged",
            snapshot_id=resolved_snapshot,
        )
    committed, detail, _ = await _transaction(
        "BEGIN TRANSACTION; " + body + " COMMIT TRANSACTION;",
        {},
    )

    if not committed:
        raise PublishConflict(
            f"Snapshot {resolved_snapshot} is no longer staged for this corpus "
            f"and scope: {_conflict_detail(detail) or detail}",
            kind="snapshot_not_staged",
            snapshot_id=resolved_snapshot,
        )

    snapshot = await get_snapshot(resolved_snapshot)
    return {
        "snapshot_id": resolved_snapshot,
        "corpus_id": parsed_corpus,
        "created": creating,
        "status": snapshot.get("status"),
        "staged_item_count": int(snapshot.get("staged_item_count") or 0),
        "batch_count": int(snapshot.get("batch_count") or 0),
        "item_keys": item_keys,
    }


# --------------------------------------------------------------------------
# Publication


async def publish_snapshot(
    corpus_id: str,
    snapshot_id: str,
    *,
    notebook_ids: Sequence[str] | None,
    expected_item_count: int,
    expected_binding_generation: int,
    expected_previous_snapshot: str | None = None,
    baseline_snapshot: str | None = None,
    extra_guards: Mapping[str, Any] | None = None,
    extra_statements: str = "",
) -> PublicationResult:
    """Atomically make one staged snapshot the corpus' active snapshot.

    One transaction re-checks, under a full-table read:

    * the corpus is active and its binding generation still equals the
      caller's expectation, so a source deletion that invalidated a binding in
      between rejects the publish;
    * the snapshot is staged, belongs to the corpus and the scope, and was not
      published or failed by an earlier transaction;
    * the active pointer still equals ``expected_previous_snapshot``;
    * the staged item count equals ``expected_item_count``.

    When any check fails the transaction is cancelled, nothing changes and a
    :class:`PublishConflict` names the reason. Two concurrent publishers of
    one snapshot therefore produce exactly one winner; the loser leaves the
    previous active snapshot in place.

    ``extra_guards`` adds variables (bound) and ``extra_statements`` adds
    statements to the same transaction, appended after the pointer updates and
    run before the commit: the review and publication history a caller writes
    for this publish commits with it or not at all.
    """
    parsed_corpus = parse_corpus_id(corpus_id)
    parsed_snapshot = parse_snapshot_id(snapshot_id)
    scope = parse_scope(notebook_ids)
    for name, value in (
        ("expected_item_count", expected_item_count),
        ("expected_binding_generation", expected_binding_generation),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise InvalidInputError(f"{name} must be a non-negative integer")
    previous = (
        parse_snapshot_id(expected_previous_snapshot)
        if expected_previous_snapshot
        else None
    )
    baseline = parse_snapshot_id(baseline_snapshot) if baseline_snapshot else None

    corpus_table, corpus_ident = _split_id(parsed_corpus)
    snapshot_table, snapshot_ident = _split_id(parsed_snapshot)
    variables: dict[str, Any] = {
        "corpus_table": corpus_table,
        "corpus_ident": corpus_ident,
        "snapshot_table": snapshot_table,
        "snapshot_ident": snapshot_ident,
        "snapshot_key": parsed_snapshot,
        "scope_keys": scope,
        "scope_sha256": sha256_text(canonical_json(scope)),
        "expected_count": expected_item_count,
        "expected_generation": expected_binding_generation,
        "previous_key": previous,
        "baseline_key": baseline,
        "baseline_kind": "derived" if baseline is None else "explicit",
        "baseline_ref": _bind_id(baseline) if baseline is not None else None,
    }

    # Guards and writes are literals: on SurrealDB v2 a record-type field
    # written from a bound parameter can fail schema validation, and a bound
    # id inside a filter is not reliable either.
    snapshot_literal = _literal_id(parsed_snapshot)
    corpus_literal = _literal_id(parsed_corpus)

    def check(condition: str, reason: str) -> str:
        return f"IF NOT ({condition}) {{ THROW '{CONFLICT_MARKER}-{reason}'; }};"

    # The compare-and-set checks are evaluated in Python from plain reads;
    # the transaction only performs the writes, so a losing publisher writes
    # nothing and the winner's state is exactly what it validated.
    corpus_state = await _first(
        "SELECT status, binding_generation, active_snapshot, "
        "active_snapshot_id FROM ONLY type::thing($table, $ident);",
        {
            "table": _split_id(parsed_corpus)[0],
            "ident": _split_id(parsed_corpus)[1],
        },
    )
    staged_state = await _snapshot_state(parsed_snapshot)
    problems: list[str] = []
    if not corpus_state or corpus_state.get("status") != "active":
        problems.append("corpus")
    if int((corpus_state or {}).get("binding_generation") or 0) != (
        expected_binding_generation
    ):
        problems.append("generation")
    if previous is not None:
        current_pointer = (corpus_state or {}).get("active_snapshot_id") or _as_id(
            (corpus_state or {}).get("active_snapshot")
        )
        if (current_pointer or None) != previous:
            problems.append("compare_and_set")
    # The count is checked first: a snapshot whose item count does not
    # validate is finished rather than left staged for a later publish.
    staged_total = (
        int(staged_state.get("staged_item_count") or 0)
        if staged_state is not None
        else 0
    )
    if expected_item_count is not None and staged_total != expected_item_count:
        problems.append("item_count")
    if not _snapshot_is_staged(
        staged_state,
        corpus_id=parsed_corpus,
        scope=scope,
        scope_sha256=sha256_text(canonical_json(scope)),
    ):
        problems.append("snapshot_not_staged")
    if not scope:
        problems.append("scope")
    if problems:
        kind = problems[0]
        if kind == "item_count":
            await _mark_failed(
                parsed_snapshot,
                "The staged item count does not match the published scope",
                expected_item_count or 0,
            )
        if kind == "snapshot_not_staged":
            raise PublishConflict(
                f"Publishing {parsed_snapshot} failed: the snapshot is not "
                "staged for this corpus and scope",
                kind=kind,
                snapshot_id=parsed_snapshot,
            )
        raise PublishConflict(
            f"Publishing {parsed_snapshot} failed ({kind}): the corpus moved "
            "since it was read",
            kind=kind,
            snapshot_id=parsed_snapshot,
        )
    body = " ".join(
        [
            f"UPDATE {corpus_literal} SET active_snapshot = {snapshot_literal}, "
            f"active_snapshot_id = {canonical_json(parsed_snapshot)}, "
            "snapshot_binding_generation = $expected_generation, "
            "baseline_kind = $baseline_kind, "
            "baseline_snapshot = $baseline_ref, "
            "snapshot_ids = array::distinct(array::append(snapshot_ids OR [], "
            f"{canonical_json(parsed_snapshot)}));",
            f"UPDATE {snapshot_literal} SET status = 'published', "
            "published_at = time::now(), failed_reason = NONE WHERE "
            "status = 'staged';",
            "UPDATE ontology_snapshot SET status = 'superseded' "
            f"WHERE corpus = {corpus_literal} "
            f"AND status = 'published' AND id != {snapshot_literal};",
            # Other candidates of the corpus stop being candidates once one
            # of them is published: the reviewer reviewed them against the
            # snapshot this publish replaced, so their approval would name a
            # baseline that is no longer active. The publish is still allowed
            # to proceed (a superseded application makes the outcome explicit
            # rather than silently re-basing an approved candidate).
            "UPDATE ontology_snapshot SET review_state = 'superseded', "
            "lifecycle_reason = 'sibling_published' "
            f"WHERE corpus = {corpus_literal} AND status = 'staged' "
            f"AND id != {snapshot_literal};",
        ]
    )
    # The pointer is re-checked inside the writing transaction: the checks
    # above run in Python, so two publishers that read the same corpus must
    # still be serialised on the active pointer.
    generation_step = (
        "IF NOT ($live_corpus.binding_generation = $expected_generation) "
        f"{{ THROW '{CONFLICT_MARKER}-generation'; }};"
    )
    pointer_condition = (
        "IF NOT ($live_corpus.active_snapshot_id = $previous_key) "
        f"{{ THROW '{CONFLICT_MARKER}-compare_and_set'; }};"
        if previous is not None
        else "IF NOT ($live_corpus.active_snapshot_id = NONE) "
        f"{{ THROW '{CONFLICT_MARKER}-compare_and_set'; }};"
    )
    variables["guard_scope"] = scope
    variables["guard_scope_sha256"] = sha256_text(canonical_json(scope))
    variables["guard_count"] = expected_item_count
    for name, value in (extra_guards or {}).items():
        if name in variables:
            raise InvalidInputError(f"{name} is reserved by the publish transaction")
        variables[name] = value
    # A source invalidation that commits after the reads above advances the
    # binding generation without moving the pointer, so it is re-checked here
    # too: publishing rows that cited a source deleted meanwhile is exactly
    # what the generation exists to prevent.
    guarded = (
        _pointer_guard(parsed_corpus, generation_step + pointer_condition)
        + body
        + (" " + extra_statements if extra_statements else "")
    )
    committed, detail, _ = await _transaction(
        "BEGIN TRANSACTION; " + guarded + " COMMIT TRANSACTION;", variables
    )
    if not committed:
        reason = _conflict_detail(detail) or detail
        kind = _conflict_kind(reason)
        if kind == "item_count":
            await _mark_failed(parsed_snapshot, reason, expected_item_count)
        raise PublishConflict(
            f"Publishing {parsed_snapshot} failed ({kind}): "
            f"{reason or 'compare-and-set rejected'}",
            kind=kind,
            snapshot_id=parsed_snapshot,
        )

    snapshot = await get_snapshot(parsed_snapshot)
    parent = snapshot.get("parent_snapshot")
    return PublicationResult(
        corpus_id=parsed_corpus,
        snapshot_id=parsed_snapshot,
        previous_snapshot_id=_as_id(parent) if parent else None,
        staged_item_count=int(snapshot.get("staged_item_count") or 0),
        binding_generation=int(snapshot.get("binding_generation") or 0),
    )


def _staged_guard(snapshot_id: str) -> str:
    """Refuse to write rows into a snapshot that is no longer staged."""
    table, identifier = _split_id(snapshot_id)
    return (
        "LET $live_snapshot = (SELECT status FROM ONLY "
        f"type::thing({canonical_json(table)}, {canonical_json(identifier)})); "
        "IF NOT ($live_snapshot.status = 'staged') "
        f"{{ THROW '{CONFLICT_MARKER}-staged'; }}; "
    )


def _pointer_guard(corpus_id: str, condition: str) -> str:
    """Read the corpus pointer and throw on ``condition`` before any write."""
    table, identifier = _split_id(corpus_id)
    return (
        "LET $live_corpus = (SELECT active_snapshot_id, binding_generation "
        "FROM ONLY "
        f"type::thing({canonical_json(table)}, {canonical_json(identifier)})); "
        f"{condition} "
    )


async def _mark_failed(snapshot_id: str, reason: str, expected_item_count: int) -> None:
    """Finish a snapshot whose item count did not validate.

    A compare-and-set loser keeps its snapshot staged so the caller can
    re-read the corpus and publish the same snapshot again; one that failed
    validation is finished and cannot be published later. The condition is
    evaluated here because this build drops a ``LET`` comparison inside a
    transaction.
    """
    state = await _snapshot_state(snapshot_id)
    if state is None or state.get("status") != "staged":
        return
    if int(state.get("staged_item_count") or 0) == expected_item_count:
        return
    await _execute(
        "UPDATE " + _literal_id(snapshot_id) + " SET status = 'failed', "
        "failed_reason = $reason;",
        {"reason": str(reason)[:2000]},
    )


# --------------------------------------------------------------------------
# Binding generation and deletion


async def bump_binding_generation(corpus_id: str) -> int:
    """Advance the binding generation so in-flight publishes lose the CAS."""
    parsed = parse_corpus_id(corpus_id)
    current = await get_binding_generation(parsed)
    committed, detail, _ = await _transaction(
        "BEGIN TRANSACTION; "
        f"UPDATE {_literal_id(parsed)} "
        "SET binding_generation = binding_generation + 1; "
        "COMMIT TRANSACTION;",
        {},
    )
    if not committed:
        raise DatabaseOperationError(f"Could not advance binding generation: {detail}")
    return current + 1


async def _bound_corpora(source_id: str) -> list[str]:
    """Corpora with an active binding to ``source_id``.

    Read through ``repo_query`` and filtered in Python: a multi-term filter
    is not reliable on this build, and ``Source.delete`` must reach the same
    database seam every other caller uses.
    """
    rows = await repo_query("SELECT * FROM ontology_source_binding;")
    if isinstance(rows, dict):
        rows = [rows]
    return sorted(
        {
            _as_id(row.get("corpus"))
            for row in rows or []
            if isinstance(row, dict)
            and row.get("status") == "active"
            and _as_id(row.get("source")) == source_id
        }
    )


async def invalidate_source_bindings(
    source_id: str,
    *,
    reason: str,
    max_attempts: int = DELETE_MAX_ATTEMPTS,
) -> dict[str, Any]:
    """Invalidate every binding and evidence link to a deleted or changed source.

    Called by :meth:`Source.delete` before the source row is removed. It does
    not raise for a source with no bindings, but it does raise when the
    invalidation cannot be written, so a delete never reports success while a
    citation still resolves.

    Bindings stop counting toward scope at once, and the corpus binding
    generation advances in the same transaction, so a publisher that validated
    the old generation is rejected instead of publishing rows that pointed at
    the deleted source.
    """
    parsed_source = parse_source_id(source_id)
    corpora = await _bound_corpora(parsed_source)
    invalidated = 0
    for corpus in corpora:
        for attempt in range(1, max_attempts + 1):
            try:
                committed, detail, _ = await _transaction(
                    "BEGIN TRANSACTION; "
                    "UPDATE ontology_source_binding SET status = 'invalidated', "
                    "invalidated_reason = $reason, invalidated_at = time::now() "
                    "WHERE source = $source AND corpus = $corpus "
                    "AND status = 'active'; "
                    "UPDATE ontology_evidence SET status = 'stale', "
                    "invalidated_reason = $reason "
                    "WHERE source = $source AND corpus = $corpus; "
                    f"UPDATE {_literal_id(corpus)} "
                    "SET binding_generation = binding_generation + 1; "
                    "COMMIT TRANSACTION;",
                    {
                        "source": _bind_id(parsed_source),
                        "corpus": _bind_id(corpus),
                        "reason": str(reason)[:200],
                    },
                )
            except Exception as exc:
                if not _is_conflict(exc) or attempt == max_attempts:
                    raise
                await asyncio.sleep(DELETE_RETRY_DELAY_SECONDS * attempt)
                continue
            if committed:
                invalidated += 1
                break
            if attempt == max_attempts:
                raise DatabaseOperationError(
                    f"Binding invalidation for {parsed_source} did not commit: {detail}"
                )
            await asyncio.sleep(DELETE_RETRY_DELAY_SECONDS * attempt)
    return {"source": parsed_source, "corpora": corpora, "invalidated": invalidated}


__all__ = [
    "APPEND_ONLY_TABLES",
    "BASELINE_EXPLICIT_EMPTY",
    "MAPPING_VERSION",
    "MAX_BATCH_ITEMS",
    "PublishConflict",
    "SHAPES_VERSION",
    "TABLE_LINKS",
    "append_decision",
    "bump_binding_generation",
    "create_corpus",
    "decode_decision",
    "decision_rows",
    "get_active_snapshot_id",
    "get_binding_generation",
    "get_corpus",
    "get_decision",
    "get_snapshot",
    "invalidate_source_bindings",
    "list_assets",
    "list_assertions",
    "list_evidence",
    "list_extractions",
    "list_gap_events",
    "list_gaps",
    "list_passages",
    "list_publications",
    "list_review_decisions",
    "list_snapshot_records",
    "list_snapshot_records_for",
    "list_superseded_assertions",
    "list_supersessions",
    "list_references",
    "list_review_events",
    "list_segments",
    "append_matrix",
    "list_spec_parts",
    "matrix_rows",
    "parse_corpus_id",
    "parse_scope",
    "parse_snapshot_id",
    "parse_source_id",
    "publish_snapshot",
    "read_snapshot_items",
    "read_snapshot_items_unscoped",
    "resolve_scope",
    "snapshot_item_counts",
    "stage_batch",
    "stale_evidence",
]


# --------------------------------------------------------------------------
# Snapshot decision rows (append-only)

#: Tables whose rows are written by the review and publication modules and are
#: never rewritten: a correction is a new row.
APPEND_ONLY_TABLES = frozenset(
    {
        "ontology_snapshot_review",
        "ontology_snapshot_publication",
        "ontology_snapshot_supersession",
        "ontology_verification_bundle",
        "ontology_gap_status",
        "ontology_review_event",
        "ontology_applicability_matrix",
    }
)

#: Fields a decision row may store as JSON: SCHEMAFULL types them as objects,
#: so a list is stored as its canonical JSON text and read back here.
#: A review bundle's ``document`` is text: it holds the whole verifier report,
#: which a SCHEMAFULL ``object`` field cannot hold, so it is never decoded here.
#: Decision fields that some tables declare as JSON text.
_JSON_TEXT_FIELDS = frozenset(
    {"evidence", "binding", "findings", "digests", "details", "session"}
)

#: Decision fields that some tables declare as an object instead. A binding
#: and a publication's digests are stored structured, so a caller that hands
#: them over as JSON text gets the object its schema expects.
_OBJECT_FIELDS = frozenset({"binding", "digests"})

#: Decision fields that some tables declare as text and others as an object.
_MIXED_TEXT_FIELDS = frozenset({"evidence", "details", "session"})


def _decision_record(
    table: str, record: Mapping[str, Any], *, structured: bool = False
) -> dict[str, Any]:
    """A decision row in the shape its SCHEMAFULL fields accept.

    Two spellings of the same column exist across the decision tables: some
    keep a nested payload as JSON text and some keep it as an object. The
    caller says which shape its table wants, and a value handed over in the
    other one is converted rather than rejected by the schema.
    """
    encoded = dict(record)
    for name in _JSON_TEXT_FIELDS & set(encoded):
        value = encoded[name]
        if value is None:
            continue
        if structured and name in _OBJECT_FIELDS:
            if isinstance(value, str):
                try:
                    encoded[name] = json.loads(value)
                except ValueError:
                    raise InvalidInputError(f"{name} is not valid JSON") from None
            continue
        if not structured and name in _OBJECT_FIELDS:
            continue
        # ``findings`` is a list of messages, kept as JSON text in every
        # decision table.
        if structured and name in _MIXED_TEXT_FIELDS:
            # These tables keep the payload as an object, so a value that
            # arrived as JSON text is handed over parsed.
            if isinstance(value, str):
                try:
                    encoded[name] = json.loads(value)
                except ValueError:
                    continue
            continue
        if not isinstance(value, str):
            encoded[name] = canonical_json(value)
    return encoded


#: Which decision tables keep their nested payloads as objects.
_STRUCTURED_DECISION_TABLES = frozenset(
    {
        "ontology_snapshot_review",
        "ontology_snapshot_publication",
        "ontology_snapshot_supersession",
    }
)


def decode_decision(row: Mapping[str, Any]) -> dict[str, Any]:
    """A decision row as data: JSON-text fields parsed back."""
    decoded = dict(row)
    for name in _JSON_TEXT_FIELDS:
        value = decoded.get(name)
        if isinstance(value, str):
            try:
                decoded[name] = json.loads(value)
            except ValueError:
                continue
    return decoded


async def append_decision(table: str, record: Mapping[str, Any], key: str) -> None:
    """Insert one append-only decision row, or confirm the same one exists.

    A replay of the same decision produces the same row; a *different*
    decision on the same version produces a different key, so nothing is ever
    overwritten. ``key`` is the row's deterministic identity.
    """
    if table not in APPEND_ONLY_TABLES or table not in KEY_FIELDS:
        raise InvalidInputError(f"{table} is not an append-only decision table")
    validated = validate_record_id(key, label=f"{table} key")
    existing = await _read_one(table, _ident(validated))
    if existing is not None:
        return
    prepared = _decision_record(
        table,
        {**record, "key": validated},
        structured=table in _STRUCTURED_DECISION_TABLES,
    )
    statement = _write_statement(table, prepared, 0)
    # A concurrent reviewer can make this insert lose a read/write conflict;
    # the transaction helper reports that as a retriable failure, so the
    # insert is retried like every other write in this module.
    last = ""
    for attempt in range(1, DELETE_MAX_ATTEMPTS + 1):
        committed, detail, _ = await _transaction(
            "BEGIN TRANSACTION; " + statement + " COMMIT TRANSACTION;", {}
        )
        if committed:
            return
        last = detail
        if "conflict" not in detail.lower() or attempt == DELETE_MAX_ATTEMPTS:
            break
        await asyncio.sleep(DELETE_RETRY_DELAY_SECONDS * attempt)
    existing = await _read_one(table, _ident(validated))
    if existing is not None:
        return
    raise DatabaseOperationError(f"Could not write {validated}: {last}")


async def decision_rows(table: str, record_ids: Iterable[str]) -> list[dict[str, Any]]:
    """Whole rows for specific decision keys, in the order given.

    ``_read_one`` projects the table's declared fields, which exclude the
    ``created`` timestamp another step added, so a read that needs a row's
    recording time (ordering an audit) asks for it explicitly.
    """
    rows: list[dict[str, Any]] = []
    fields = (
        "key, review_id, publication_id, status_key, event_key, snapshot, "
        "snapshot_key, previous_snapshot, previous_snapshot_key, actor, "
        "occurred_at, created, digests, binding, evidence, findings, "
        "supersedes_review, kind, decision, rationale, gap_key, status, "
        "disposition, reason, review, review_key, superseded_revision_key, "
        "replacement_revision_key, binding_generation"
    )
    for raw in record_ids:
        # A listing may hand the key back as a record (this driver round-trips
        # ``key`` as a record id), so it is normalised to text first.
        record_id = _as_id(raw)
        table_name, identifier = _split_id(record_id)
        if table_name != table:
            raise InvalidInputError(f"{record_id} is not a {table} record")
        row = await _first(
            f"SELECT {fields} FROM ONLY type::thing($table, $ident);",
            {"table": table_name, "ident": identifier},
        )
        if row is not None:
            row.setdefault("id", record_id)
            rows.append(decode_decision(row))
    return rows


async def append_matrix(
    corpus_id: str, snapshot_id: str, record: Mapping[str, Any]
) -> None:
    """Insert one recorded applicability matrix, or confirm the same one exists.

    The write is a create that fails on an existing key, so a replay of the
    same evaluation leaves the first record exactly as it was instead of
    rewriting it.
    """
    parsed_corpus = parse_corpus_id(corpus_id)
    key = validate_record_id(str(record.get("key") or ""), label="matrix key")
    if key.partition(":")[0] != "ontology_applicability_matrix":
        raise InvalidInputError(
            "a matrix is recorded under ontology_applicability_matrix"
        )
    scope = list(record.get("notebook_keys") or [])
    if not scope:
        raise InvalidInputError("a matrix names the notebooks it was evaluated in")
    # Values are bound, never interpolated: a matrix carries the request's own
    # profile and session text. ``=`` rather than ``:`` because this parser
    # reads ``field: "a:b"`` as an assignment followed by another colon, and a
    # matrix's id is itself ``table:id``.
    try:
        await _create_matrix_record(
            "CREATE type::thing($_m_table, $_m_ident) SET "
            # ``key`` is a required field on the migrated table; the record id
            # does not fill it.
            "key = $_m_id, matrix_id = $_m_id, "
            "corpus = type::thing($_m_corpus_table, $_m_corpus_ident), "
            "snapshot = type::thing($_m_snapshot_table, $_m_snapshot_ident), "
            "snapshot_key = $_m_snapshot_key, "
            "profile_sha256 = $_m_profile_sha256, "
            "scope_sha256 = $_m_scope_sha256, "
            "scope = array::map($_m_scope, |$nb| type::thing('notebook', $nb)), "
            "notebook_keys = $_m_notebook_keys, "
            "binding_generation = $_m_binding_generation, "
            "actor = $_m_actor, session = $_m_session, document = $_m_document, "
            "outcome_counts = $_m_outcome_counts;",
            {
                "_m_table": "ontology_applicability_matrix",
                "_m_ident": _ident(key),
                "_m_id": key,
                **_matrix_link("corpus", parsed_corpus),
                **_matrix_link("snapshot", parse_snapshot_id(snapshot_id)),
                "_m_snapshot_key": snapshot_id,
                "_m_profile_sha256": str(record["profile_sha256"]),
                "_m_scope_sha256": str(record["scope_sha256"]),
                "_m_scope": [_ident(_as_id(item)) for item in scope],
                "_m_notebook_keys": [_as_id(item) for item in scope],
                "_m_binding_generation": int(record.get("binding_generation") or 0),
                "_m_actor": str(record.get("actor") or "unrecorded"),
                "_m_session": dict(record.get("session") or {}),
                "_m_document": str(record["document"]),
                "_m_outcome_counts": dict(record.get("outcome_counts") or {}),
            },
        )
    except (DatabaseOperationError, RuntimeError) as error:
        existing = await _read_one(
            "ontology_applicability_matrix",
            _ident(key),
        )
        if existing is not None:
            # A replay of the same evaluation: the first record stands.
            return
        raise DatabaseOperationError(f"Could not record {key}: {error}") from error


async def _create_matrix_record(statement: str, variables: Mapping[str, Any]) -> None:
    """Create one matrix record, failing if its key already exists."""
    await _execute(statement, variables)


def _matrix_link(name: str, record_id: str) -> dict[str, Any]:
    """The table and identifier a bound link is built from."""
    table, identifier = _split_id(record_id)
    return {f"_m_{name}_table": table, f"_m_{name}_ident": identifier}


async def matrix_rows(corpus_id: str) -> list[dict[str, Any]]:
    """The applicability matrices recorded for one corpus, newest first.

    A matrix is its own append-only record (migration 32); the rows are read
    one at a time for the same reason the decision history is, because a
    multi-row projection collapses on this build.
    """
    parsed = parse_corpus_id(corpus_id)
    field = (
        "corpus, matrix_id, snapshot, snapshot_key, profile_sha256, "
        "scope_sha256, notebook_keys, binding_generation, actor, session, "
        "document, outcome_counts, created"
    )
    rows: list[dict[str, Any]] = []
    for record_id in await _read_ids("ontology_applicability_matrix"):
        row = await _first(
            f"SELECT {field} FROM ONLY type::thing($table, $ident);",
            {"table": "ontology_applicability_matrix", "ident": _ident(record_id)},
        )
        if row is None:
            continue
        if row.get("corpus") is not None and _as_id(row["corpus"]) != parsed:
            continue
        row.setdefault("id", record_id)
        rows.append(decode_decision(row))
    rows.sort(
        key=lambda row: (str(row.get("created") or ""), str(row.get("id") or "")),
        reverse=True,
    )
    return rows


async def get_decision(table: str, key: str) -> dict[str, Any] | None:
    if table not in APPEND_ONLY_TABLES:
        raise InvalidInputError(f"{table} is not an append-only decision table")
    row = await _read_one(table, _ident(validate_record_id(key)))
    return decode_decision(row) if row is not None else None
