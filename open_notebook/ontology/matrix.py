"""A stored applicability matrix: pinning, storage and reading it back (issue #22).

The evaluation itself (:mod:`open_notebook.ontology.applicability`) is a pure
function of the profile and the records of one scope. Recording it makes one
matrix reproducible: a request names a pinned snapshot, the matrix is
evaluated against that snapshot's exact records, and the record's identity
covers everything that changes the result, so replaying one evaluation keeps
one record and any change writes a new one.

The identity is the **result**, not the request. Two calls that state the same
profile, snapshot and notebooks but compare different pairs, use different
vocabulary or pass a different resolution produce different matrices: hashing
only the request would let the second call answer with the first call's
document, which no longer says what was asked.

A matrix is its own append-only record (migration 32), under
``ontology_applicability_matrix``. It is read back as the corpus' *active*
snapshot's matrix for the caller's notebook scope, and while every source and
asset its evidence cited still resolves in that scope: unlinking a source from
a notebook removes the evidence, and a matrix whose citations no longer
resolve is refused rather than served with rows nobody can open.

* :func:`pin_snapshot` resolves the snapshot a request evaluates, and refuses
  one that is not in force: a matrix that governs a part is a statement about
  what is in force.
* :func:`evaluate_and_record` evaluates, compares the pairs a request names,
  and appends the record.
* :func:`get_matrix` and :func:`list_matrices` read it back.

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
# The stored record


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
    result_sha256: str,
) -> str:
    """A matrix's content-addressed identifier.

    Every part that changes what the matrix says is in the key: the profile,
    the snapshot, the notebook scope and the comparison results. A replay of
    the same evaluation reproduces the key; anything else writes a new record.
    """
    return make_key(
        "ontology_applicability_matrix",
        corpus_id,
        snapshot_id,
        profile_sha256,
        scope_sha256,
        result_sha256,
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
    binding_generation: int = 0,
) -> dict[str, Any]:
    """The matrix document, and the record that carries it.

    The document is immutable once written: it is the evaluation, its inputs
    and its outcomes. Its key covers the outcomes and the comparisons, so two
    evaluations that differ in any result are two records.
    """
    scope_sha256 = sha256_text(canonical_json(sorted(scope)))
    snapshot_id = str(snapshot.get("key") or snapshot.get("id") or "")
    profile_sha256 = profile.sha256()
    stated = session_view(session)
    reviewed = _review_view(snapshot)
    evaluated = {
        "outcome_counts": rows["outcome_counts"],
        "rows": rows["rows"],
        "evidence_registry": rows["evidence_registry"],
        "editions": rows["editions"],
        "gaps": rows["gaps"],
        "conflicts": [dict(item) for item in conflicts],
    }
    result_sha256 = sha256_text(canonical_json(evaluated))
    key = matrix_key(
        corpus_id=corpus_id,
        snapshot_id=snapshot_id,
        profile_sha256=profile_sha256,
        scope_sha256=scope_sha256,
        result_sha256=result_sha256,
    )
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
        "result_sha256": result_sha256,
        # The snapshot's review state at evaluation time, so a reviewer reads
        # which edition of the corpus a row governs under.
        "snapshot_review": reviewed,
        "session": stated,
        **evaluated,
    }

    record: dict[str, Any] = {
        "key": key,
        "matrix_id": key,
        "corpus": corpus_id,
        "snapshot": snapshot_id,
        "snapshot_key": snapshot_id,
        "profile_sha256": profile_sha256,
        "scope_sha256": scope_sha256,
        "notebook_keys": sorted(scope),
        "binding_generation": int(binding_generation),
        "review_version": reviewed["review_version"],
        "actor": stated.get("reviewed_by") or "unrecorded",
        "session": stated,
        "document": canonical_json(document),
        "outcome_counts": rows["outcome_counts"],
    }
    return {"key": key, "document": document, "record": record}


def _review_view(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """A published snapshot's review and publication state, as the matrix saw it."""
    return {
        "review_version": int(snapshot.get("review_version") or 0),
        "review_state": snapshot.get("review_state") or "pending",
        "published_at": str(snapshot.get("published_at") or "") or None,
    }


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
    the matrix, and the comparisons are part of the record's identity.
    """
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    snapshot = await pin_snapshot(scope.corpus_id, snapshot_id)
    snapshot_key = str(snapshot.get("key") or snapshot.get("id"))
    items = await repository.read_snapshot_items(snapshot_key, scope.notebooks)
    rows = applicability_module.evaluate_applicability(
        profile=profile,
        assertions=items.get("ontology_assertion", []),
        revisions=items.get("ontology_assertion_revision", []),
        evidence=items.get("ontology_evidence", []),
        references=items.get("ontology_reference", []),
        held_editions=await repository._rows_in_scope("ontology_edition", scope),
        gaps=await repository.list_gaps(scope.corpus_id, scope.notebooks),
    )
    conflicts = _compare(
        compare,
        assertions=items.get("ontology_assertion", []),
        revisions=items.get("ontology_assertion_revision", []),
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
        binding_generation=scope.binding_generation,
    )
    await repository.append_matrix(scope.corpus_id, snapshot_key, built["record"])
    return {
        "matrix_id": built["key"],
        "corpus_id": scope.corpus_id,
        "snapshot_id": built["document"]["snapshot_id"],
        "profile_sha256": built["document"]["profile_sha256"],
        "scope_sha256": built["document"]["scope_sha256"],
        "result_sha256": built["document"]["result_sha256"],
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


def _notebook_keys(row: Mapping[str, Any]) -> list[str]:
    keys = row.get("notebook_keys")
    if isinstance(keys, list) and keys:
        return sorted(str(item) for item in keys)
    document = _document(row.get("document"))
    return sorted(str(item) for item in document.get("scope") or [])


def _summary(row: Mapping[str, Any]) -> dict[str, Any]:
    document = _document(row.get("document"))
    return {
        "matrix_id": document.get("matrix_id") or row.get("matrix_id"),
        "snapshot_id": document.get("snapshot_id") or row.get("snapshot_key"),
        "profile_sha256": document.get("profile_sha256") or row.get("profile_sha256"),
        "profile": document.get("profile"),
        "session": document.get("session") or {},
        "outcome_counts": document.get("outcome_counts"),
        "recorded_at": str(row.get("created") or "") or None,
        "actor": row.get("actor"),
    }


async def _visible(document: Mapping[str, Any], scope: Any) -> bool:
    """Whether a matrix may be served to the caller's scope.

    It may while its snapshot is still the corpus' active one, every notebook
    it was evaluated in is in the caller's scope, and every source and asset
    its evidence cited still resolves in the live scope. Unlinking a source
    from a notebook removes it from ``scope.sources``, and the matrix's rows
    would then name evidence nobody can open.
    """
    if not set(str(item) for item in document.get("scope") or []).issubset(
        set(scope.notebooks)
    ):
        return False
    corpus = await repository.get_corpus(scope.corpus_id)
    if str(corpus.get("active_snapshot_id") or "") != str(document.get("snapshot_id")):
        return False
    live_sources = set(scope.sources)
    live_assets = set(scope.assets)
    for entry in document.get("evidence_registry") or []:
        if not isinstance(entry, Mapping):
            continue
        for view in entry.get("evidence") or []:
            if not isinstance(view, Mapping):
                continue
            source = view.get("source")
            asset = view.get("asset")
            if source and str(source) not in live_sources:
                return False
            if asset and str(asset) not in live_assets:
                return False
    return True


async def list_matrices(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    *,
    snapshot_id: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """A corpus' recorded matrices the caller's scope may read, newest first."""
    if not 1 <= limit <= MAX_LISTED:
        raise InvalidInputError(f"'limit' must be between 1 and {MAX_LISTED}")
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    matrices: list[dict[str, Any]] = []
    for row in await repository.matrix_rows(scope.corpus_id):
        document = _document(row.get("document"))
        if (
            snapshot_id
            and str(document.get("snapshot_id") or row.get("snapshot_key"))
            != snapshot_id
        ):
            continue
        if not await _visible(document, scope):
            continue
        matrices.append(_summary(row))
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
    """One recorded matrix, under a live scope and while its snapshot is active."""
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    for row in await repository.matrix_rows(scope.corpus_id):
        document = _document(row.get("document"))
        if (
            str(document.get("matrix_id")) != matrix_id
            and str(row.get("matrix_id")) != matrix_id
        ):
            continue
        if not await _visible(document, scope):
            raise InvalidInputError(
                "the matrix is no longer readable in this scope: its snapshot is "
                "not active, its notebooks are outside the request, or evidence "
                "it cited is no longer reachable"
            )
        return {"matrix_id": matrix_id, **document}
    raise NotFoundError(f"applicability matrix {matrix_id} not found")


__all__ = (
    "MATRIX_FORMAT",
    "build_matrix",
    "evaluate_and_record",
    "get_matrix",
    "list_matrices",
    "matrix_key",
    "pin_snapshot",
    "session_view",
)
