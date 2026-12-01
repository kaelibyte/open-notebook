"""A stored applicability matrix: pinning, storage and reading it back (issue #22).

The evaluation itself (:mod:`open_notebook.ontology.applicability`) is a pure
function of the profile and the records of one scope. Recording it makes one
matrix reproducible: a request names a pinned snapshot, the matrix is
evaluated against that snapshot's exact records, and the row is
content-addressed by the profile, the snapshot and the notebook scope.
Replaying the same evaluation writes the same row, and a different snapshot or
profile writes a different one, so a reviewer opens the matrix an engineer
evaluated and reads the same outcomes.

A matrix is stored in the ``ontology_gap_status`` decision table, whose
``snapshot``-less keys it already permits, with the matrix document as its
``details`` text. Keeping it beside the review history means one append-only
audit surface and no schema change: the row records which evaluation it is,
the profile, the scope and the outcomes.

* :func:`pin_snapshot` resolves the snapshot a request evaluates, and refuses
  one that is not in force: a matrix that governs a part is a statement about
  what is in force.
* :func:`evaluate_and_record` evaluates, compares the pairs a request names,
  and appends the row.
* :func:`get_matrix` and :func:`list_matrices` read it back under a live
  notebook scope.

Every read starts from :func:`repository.resolve_scope`, like every other
ontology read, so a matrix never names evidence from a notebook the caller did
not select.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError, NotFoundError
from open_notebook.ontology import applicability as applicability_module
from open_notebook.ontology import comparison as comparison_module
from open_notebook.ontology import repository
from open_notebook.ontology.models import canonical_json, make_key, sha256_text

#: The format of a stored matrix document.
MATRIX_FORMAT = "racn-applicability-matrix/1"
#: The row prefix that tells a matrix row from a gap-status row.
MATRIX_PREFIX = "matrix"
#: The ``gap_kind`` a matrix row records.
MATRIX_GAP_KIND = "applicability_matrix"

MAX_SESSION_TEXT = 200
MAX_NOTE = 4000
MAX_LISTED = 200


# --------------------------------------------------------------------------
# Pinning


async def pin_snapshot(corpus_id: str, snapshot_id: str | None) -> dict[str, Any]:
    """The snapshot a request evaluates, pinned and inside the corpus.

    A request that names a snapshot pins it, and it must be the corpus' active
    one: evaluating a part against a snapshot that is not in force would report
    what governed it, not what governs it. A request that names none pins the
    active snapshot. Only a published snapshot can be pinned, because a staged
    candidate states nothing in force yet.
    """
    corpus = await repository.get_corpus(repository.parse_corpus_id(corpus_id))
    active = corpus.get("active_snapshot_id")
    if snapshot_id:
        pinned = repository.parse_snapshot_id(snapshot_id)
        snapshot = await repository.get_snapshot(pinned)
        if str(snapshot.get("corpus")) != str(corpus["corpus_key"]):
            raise NotFoundError(
                f"ontology snapshot {snapshot_id} not found in corpus {corpus_id}"
            )
        if not active or str(active) != pinned:
            raise InvalidInputError(
                "the requested snapshot is not the corpus' active snapshot; an "
                "applicability matrix evaluates what is in force"
            )
    else:
        if not active:
            raise InvalidInputError(
                "the corpus has no published snapshot, so nothing governs a part yet"
            )
        snapshot = await repository.get_snapshot(str(active))
    if str(snapshot.get("status") or "") != "published":
        raise InvalidInputError(
            "the corpus' active snapshot is not published and cannot be pinned"
        )
    return snapshot


# --------------------------------------------------------------------------
# The stored row


def session_view(session: Mapping[str, Any] | None) -> dict[str, Any]:
    """The reviewer's own wording about one evaluation.

    ``reviewed_by``, ``requested_at`` and ``note`` are the request's; the
    server never fills them. An empty object is stored when none is given, so
    the shape is stable.
    """
    if session is None:
        return {}
    if not isinstance(session, Mapping):
        raise InvalidInputError("'session' must be an object")
    allowed = {"reviewed_by", "requested_at", "note"}
    unknown = sorted(str(item) for item in set(session) - allowed)
    if unknown:
        raise InvalidInputError(
            "'session' accepts only reviewed_by, requested_at and note; "
            "unknown keys: " + ", ".join(unknown)
        )
    view: dict[str, Any] = {}
    for name in ("reviewed_by", "requested_at", "note"):
        value = session.get(name)
        if value is None:
            continue
        if not isinstance(value, str):
            raise InvalidInputError(f"'session.{name}' must be a string")
        text = " ".join(value.split())
        if not text:
            continue
        limit = MAX_NOTE if name == "note" else MAX_SESSION_TEXT
        if len(text) > limit:
            raise InvalidInputError(
                f"'session.{name}' must be at most {limit} characters"
            )
        view[name] = text
    return view


def matrix_key(
    *,
    corpus_id: str,
    snapshot_id: str,
    profile_sha256: str,
    scope_sha256: str,
) -> str:
    """A matrix's content-addressed identifier."""
    return make_key(
        "ontology_matrix",
        corpus_id,
        MATRIX_PREFIX,
        snapshot_id,
        profile_sha256,
        scope_sha256,
    )


def build_matrix(
    *,
    corpus_id: str,
    snapshot: Mapping[str, Any],
    profile: applicability_module.ApplicabilityProfile,
    rows: Mapping[str, Any],
    scope: Sequence[str],
    session: Mapping[str, Any] | None = None,
    conflicts: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The matrix document, and the decision row that carries it."""
    scope_sha256 = sha256_text(canonical_json(sorted(scope)))
    snapshot_id = str(snapshot.get("key") or snapshot.get("id") or "")
    profile_sha256 = profile.sha256()
    key = matrix_key(
        corpus_id=corpus_id,
        snapshot_id=snapshot_id,
        profile_sha256=profile_sha256,
        scope_sha256=scope_sha256,
    )
    stated = session_view(session)
    document: dict[str, Any] = {
        "format": MATRIX_FORMAT,
        "matrix_id": key,
        "corpus_id": corpus_id,
        "snapshot_id": snapshot_id,
        "snapshot_binding_generation": snapshot.get("binding_generation"),
        "scope": sorted(scope),
        "scope_sha256": scope_sha256,
        "profile": profile.as_dict(),
        "profile_sha256": profile_sha256,
        "session": stated,
        "outcome_counts": rows["outcome_counts"],
        "rows": rows["rows"],
        "evidence_registry": rows["evidence_registry"],
        "editions": rows["editions"],
        "gaps": rows["gaps"],
        "conflicts": [dict(item) for item in conflicts],
    }
    status_key = make_key(
        "ontology_gap_status",
        corpus_id,
        "matrix",
        snapshot_id,
        profile_sha256,
        scope_sha256,
    )
    record: dict[str, Any] = {
        "corpus": corpus_id,
        "status_key": status_key,
        "status": "recorded",
        "actor": stated.get("reviewed_by") or "unrecorded",
        "disposition": "introduced",
        "reason": stated.get("note") or f"applicability matrix {ident(key)}",
        "gap_kind": MATRIX_GAP_KIND,
        "gap_ref": key,
        "matrix_id": key,
        "snapshot_key": snapshot_id,
        "details": canonical_json(document),
    }
    return {
        "key": key,
        "status_key": status_key,
        "document": document,
        "record": record,
    }


def ident(key: str) -> str:
    return str(key).partition(":")[2] or str(key)


async def evaluate_and_record(
    *,
    corpus_id: str,
    notebook_ids: Sequence[str],
    profile: applicability_module.ApplicabilityProfile,
    snapshot_id: str | None = None,
    session: Mapping[str, Any] | None = None,
    compare: Sequence[Sequence[str]] = (),
    vocabulary: Mapping[str, Mapping[str, str]] | None = None,
    subject_equivalents: Sequence[Sequence[str]] | None = None,
    resolution: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate one application against the pinned snapshot and record it.

    Every read goes through :func:`repository.resolve_scope`, so the matrix
    sees exactly the records the caller's notebooks reach. ``compare`` names
    pairs of assertions or revisions from the pinned snapshot to compare for
    conflicts; the pairs are compared whether or not the requirements are in
    the matrix.
    """
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    snapshot = await pin_snapshot(scope.corpus_id, snapshot_id)
    snapshot_key = str(snapshot.get("key") or snapshot.get("id"))
    items = await repository.read_snapshot_items(snapshot_key, scope.notebooks)
    assertions = items.get("ontology_assertion", [])
    revisions = items.get("ontology_assertion_revision", [])
    evidence = items.get("ontology_evidence", [])
    references = items.get("ontology_reference", [])
    editions = await repository._rows_in_scope("ontology_edition", scope)
    gaps = await repository.list_gaps(scope.corpus_id, scope.notebooks)

    rows = applicability_module.evaluate_applicability(
        profile=profile,
        assertions=assertions,
        revisions=revisions,
        evidence=evidence,
        references=references,
        held_editions=editions,
        gaps=gaps,
    )
    conflicts = _compare(
        compare,
        assertions=assertions,
        revisions=revisions,
        vocabulary=vocabulary,
        subject_equivalents=subject_equivalents,
        resolution=resolution,
    )
    built = build_matrix(
        corpus_id=scope.corpus_id,
        snapshot=snapshot,
        profile=profile,
        rows=rows,
        scope=scope.notebooks,
        session=session,
        conflicts=conflicts,
    )
    await repository.append_decision(
        "ontology_gap_status", built["record"], built["status_key"]
    )
    return {
        "matrix_id": built["key"],
        "corpus_id": scope.corpus_id,
        "snapshot_id": built["document"]["snapshot_id"],
        "profile_sha256": built["document"]["profile_sha256"],
        "scope_sha256": built["document"]["scope_sha256"],
        "matrix": built["document"],
    }


def _compare(
    pairs: Sequence[Sequence[str]],
    *,
    assertions: Sequence[Mapping[str, Any]],
    revisions: Sequence[Mapping[str, Any]],
    vocabulary: Mapping[str, Mapping[str, str]] | None,
    subject_equivalents: Sequence[Sequence[str]] | None,
    resolution: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Compare the pairs a request names, on the pinned snapshot's records."""
    if not pairs:
        return []
    by_assertion = {str(row.get("key") or row.get("id")): row for row in assertions}
    by_revision = {str(row.get("key") or row.get("id")): row for row in revisions}
    latest: dict[str, Mapping[str, Any]] = {}
    for row in revisions:
        key = str(row.get("assertion") or "")
        current = latest.get(key)
        number = row.get("revision")
        if current is None or (
            isinstance(number, int) and number > int(current.get("revision") or 0)
        ):
            latest[key] = row
    findings: list[dict[str, Any]] = []
    for pair in pairs:
        if len(pair) != 2:
            raise InvalidInputError(
                "every 'compare' entry must name two assertions or revisions"
            )
        findings.append(
            {
                "pair": [pair[0], pair[1]],
                "comparison": comparison_module.compare_assertions(
                    _side(pair[0], by_assertion, by_revision, latest),
                    _side(pair[1], by_assertion, by_revision, latest),
                    vocabulary=vocabulary,
                    subject_equivalents=subject_equivalents,
                    resolution=resolution,
                ),
            }
        )
    return findings


def _side(
    identifier: str,
    assertions: Mapping[str, Mapping[str, Any]],
    revisions: Mapping[str, Mapping[str, Any]],
    latest: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """The assertion (and its revision) one identifier names, within the scope."""
    revision = revisions.get(identifier)
    if revision is not None:
        assertion_key = str(revision.get("assertion") or "")
        assertion = assertions.get(assertion_key)
        if assertion is None:
            raise NotFoundError(f"assertion of {identifier} is not in the scope")
        return {"assertion": assertion, "revision": revision}
    assertion = assertions.get(identifier)
    if assertion is not None:
        return {"assertion": assertion, "revision": latest.get(identifier)}
    raise NotFoundError(
        f"{identifier} is not an assertion or revision of the pinned snapshot and scope"
    )


# --------------------------------------------------------------------------
# Reading


def _document(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value:
        try:
            decoded = json.loads(value)
        except ValueError as error:
            raise InvalidInputError("the stored matrix is not valid JSON") from error
        return dict(decoded) if isinstance(decoded, Mapping) else {}
    return {}


def _matrix_row_view(row: Mapping[str, Any]) -> dict[str, Any]:
    document = _document(row.get("details"))
    return {
        "matrix_id": document.get("matrix_id") or row.get("matrix_id"),
        "snapshot_id": document.get("snapshot_id"),
        "profile_sha256": document.get("profile_sha256"),
        "profile": document.get("profile"),
        "session": document.get("session") or {},
        "outcome_counts": document.get("outcome_counts"),
        "recorded_at": _text(row.get("created")) or None,
        "actor": row.get("actor"),
    }


def _text(value: Any) -> str:
    return str(value) if value is not None else ""


async def list_matrices(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    *,
    snapshot_id: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """A corpus' recorded matrices, newest first, as summaries."""
    if not 1 <= limit <= MAX_LISTED:
        raise InvalidInputError(f"'limit' must be between 1 and {MAX_LISTED}")
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    rows = await repository.matrix_rows(scope.corpus_id)
    matrices = [
        _matrix_row_view(row)
        for row in rows
        if not snapshot_id or str(row.get("snapshot_key")) == snapshot_id
    ]
    matrices.sort(
        key=lambda item: (
            str(item.get("recorded_at") or ""),
            str(item.get("matrix_id")),
        ),
        reverse=True,
    )
    return {
        "corpus_id": scope.corpus_id,
        "snapshot_id": snapshot_id,
        "total": len(matrices),
        "matrices": matrices[:limit],
    }


async def get_matrix(
    corpus_id: str, notebook_ids: Sequence[str] | None, matrix_id: str
) -> dict[str, Any]:
    """One stored matrix, under a live scope and while its snapshot is active.

    A matrix is served while its snapshot is still the corpus' active one and
    its notebook scope is still what the caller names: a row that no longer
    resolves names evidence the caller can no longer reach, so it is refused
    rather than served with an empty locator.
    """
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    for row in await repository.matrix_rows(scope.corpus_id):
        document = _document(row.get("details"))
        if (
            str(document.get("matrix_id")) != matrix_id
            and str(row.get("matrix_id")) != matrix_id
        ):
            continue
        await _require_visible(document, scope)
        return {"matrix_id": matrix_id, **document}
    raise NotFoundError(f"applicability matrix {matrix_id} not found")


async def _require_visible(document: Mapping[str, Any], scope: Any) -> None:
    """Refuse a matrix whose snapshot scope no longer resolves."""
    stored = set(str(item) for item in document.get("scope") or [])
    if stored and not stored.issubset(set(scope.notebooks)):
        raise NotFoundError(
            "the matrix was evaluated against a notebook scope the request does "
            "not cover"
        )
    corpus = await repository.get_corpus(scope.corpus_id)
    if str(corpus.get("active_snapshot_id") or "") != str(document.get("snapshot_id")):
        raise InvalidInputError(
            "the matrix's snapshot is no longer the corpus' active snapshot; "
            "its evidence may have been superseded"
        )


__all__ = (
    "MATRIX_FORMAT",
    "MATRIX_GAP_KIND",
    "build_matrix",
    "evaluate_and_record",
    "get_matrix",
    "list_matrices",
    "matrix_key",
    "pin_snapshot",
    "session_view",
)
