"""Review, publication and audit history for ontology snapshots (issue #21).

A staged snapshot does not become the corpus' active snapshot when an import
finishes; it becomes one only after an operator reviews it and an approval
survives the compare-and-set publication step. This module owns that path:

* :func:`list_gaps` answers "which inputs or editions are still unresolved"
  from the current gap rows and the append-only placement of each gap into the
  snapshot that introduced or resolved it.
* :func:`validate_snapshot` decides whether a snapshot can even be reviewed:
  the policy gate, a live notebook scope, a staged status and a non-empty
  export.
* :func:`create_review` runs the local semantic review
  (:mod:`open_notebook.ontology.semantic_review`), stores its document and
  records an append-only decision under the snapshot's review version.
* :func:`publish_snapshot` runs its own semantic review of the current inputs,
  reloads the approved one, compares the two bindings (snapshot ids, export
  digests, shapes and mapping versions, tool build and profile) with what was
  approved, and hands the result to the transactional publish
  (:func:`open_notebook.ontology.repository.publish_snapshot`).
* :func:`snapshot_history` reconstructs, from the append-only rows alone,
  which snapshot was active at any moment, what each publication replaced,
  which assertion revisions it superseded, and when each gap entered or left.

Every decision is append-only and keyed by (corpus, kind, snapshot, expected
version, input digests, decision, actor), so replaying one decision upserts its
own row, a second decision on the same version gets a different key and loses
the compare-and-set, and nothing is ever overwritten in place.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from loguru import logger

from open_notebook.exceptions import (
    ConfigurationError,
    DatabaseOperationError,
    InvalidInputError,
    NotFoundError,
    OpenNotebookError,
)
from open_notebook.ontology import repository, semantic_review
from open_notebook.ontology.export import build_export
from open_notebook.ontology.models import canonical_json, make_key, sha256_text
from open_notebook.ontology.semantic_review import (
    AssertionIdentity,
    ReviewInputs,
    SemanticReview,
)
from open_notebook.ontology.verifier import VerifierRun

#: A snapshot's review lifecycle. ``pending`` has never been decided for the
#: current review version; the others name the latest decision.
SNAPSHOT_REVIEW_STATES: tuple[str, ...] = (
    "pending",
    "approved",
    "rejected",
    "superseded",
)

#: Review kinds: a full semantic review, an approval, a rejection, or a decision
#: that publishes (or refuses to publish) after its own semantic review.
REVIEW_KINDS: tuple[str, ...] = ("semantic", "approve", "reject", "publish")

#: A gap's placement in the reviewed history.
GAP_STATUSES: tuple[str, ...] = ("open", "resolved", "waived", "deferred")

#: The document formats this module stores.
REVIEW_FORMAT = "racn-review-row/1"
PUBLICATION_FORMAT = "racn-publication-row/1"

MAX_RATIONALE = 4000
MAX_EVIDENCE = 50
MAX_ERRORS = 20


class PublishRejected(InvalidInputError):
    """A publication was refused by a gate; the active snapshot is unchanged."""

    def __init__(self, message: str, *, problems: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.problems = list(problems)


def _text(value: Any, name: str, *, limit: int = MAX_RATIONALE) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidInputError(f"'{name}' is required")
    if len(value) > limit:
        raise InvalidInputError(f"'{name}' must be at most {limit} characters")
    return value.strip()


def _positive_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise InvalidInputError(f"'{name}' must be an integer >= {minimum}")
    return value


def _json_ready(value: Any) -> Any:
    return json.loads(canonical_json(value))


def _require_snapshot_inputs(
    snapshot_id: Any, notebook_ids: Any
) -> tuple[str, list[str]]:
    parsed = repository.parse_snapshot_id(str(snapshot_id or ""))
    scope = repository.parse_scope(notebook_ids)
    return parsed, scope


# --------------------------------------------------------------------------
# Gaps


def _gap_key(row: Mapping[str, Any]) -> str:
    return str(row.get("gap_key") or row.get("key") or row.get("id") or "")


def _event_order(event: Mapping[str, Any]) -> tuple[str, str]:
    return (str(event.get("created") or ""), str(event.get("status_key") or ""))


def _latest_statuses(
    events: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """The latest placement of every gap."""
    latest: dict[str, dict[str, Any]] = {}
    for event in events:
        gap = str(event.get("gap_key") or "")
        if not gap:
            continue
        current = latest.get(gap)
        if current is None or _event_order(event) >= _event_order(current):
            latest[gap] = dict(event)
    return latest


def _gap_view(
    row: Mapping[str, Any], status: Mapping[str, Any] | None
) -> dict[str, Any]:
    return {
        "gap_key": _gap_key(row),
        "kind": row.get("kind"),
        "statement": row.get("statement"),
        "assertion": str(row["assertion"]) if row.get("assertion") else None,
        "status": (status or {}).get("status") or row.get("status") or "open",
        "snapshot": (status or {}).get("snapshot"),
        "review": (status or {}).get("review"),
        "disposition": (status or {}).get("disposition") or "introduced",
        "actor": (status or {}).get("actor"),
        "reason": (status or {}).get("reason"),
        "metadata": row.get("metadata") or {},
    }


async def list_gaps(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """The corpus' gaps, one stable page at a time.

    A gap is listed only when the assertion it names is still readable in the
    caller's scope (or it names no assertion), so a gap cannot be used to name
    an assertion from a notebook the caller did not select. Ordering is by
    status, then kind and gap key, so a later page of the same queue is stable
    even while reviews are being recorded.
    """
    if status is not None and status not in GAP_STATUSES:
        raise InvalidInputError(f"unknown gap status: {status!r}")
    limit = _positive_int(limit, "limit", minimum=1)
    offset = _positive_int(offset, "offset")
    if limit > 200:
        raise InvalidInputError("'limit' must be at most 200")
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    rows = _rows(await repository.list_gaps(corpus_id, notebook_ids))
    latest = _latest_statuses(
        _rows(await repository.list_gap_events(corpus_id, notebook_ids))
    )
    visible_assertions = {
        str(record.get("key") or record.get("id"))
        for record in await repository.list_assertions(corpus_id, notebook_ids)
    }
    gaps: list[dict[str, Any]] = []
    for row in rows:
        assertion = str(row["assertion"]) if row.get("assertion") else None
        if assertion is not None and assertion not in visible_assertions:
            continue
        gap = _gap_view(row, latest.get(_gap_key(row)))
        if status is not None and gap["status"] != status:
            continue
        gaps.append(gap)
    gaps.sort(
        key=lambda gap: (gap["status"] != "open", str(gap["kind"]), gap["gap_key"])
    )
    page = gaps[offset : offset + limit]
    following = offset + len(page)
    return {
        "corpus_id": scope.corpus_id,
        "scope_sha256": sha256_text(canonical_json(list(scope.notebooks))),
        "status": status,
        "limit": limit,
        "offset": offset,
        "total": len(gaps),
        "has_more": following < len(gaps),
        "next_offset": following if following < len(gaps) else None,
        "gaps": page,
    }


def gap_events_from_rows(
    rows: Sequence[Mapping[str, Any]], gap_keys: Sequence[str]
) -> list[dict[str, Any]]:
    """The placements of ``gap_keys``, newest first, as an audit row."""
    wanted = set(gap_keys)
    events = [
        {
            "gap_key": str(row.get("gap_key")),
            "status": row.get("status"),
            "disposition": row.get("disposition"),
            "snapshot": row.get("snapshot"),
            "review": row.get("review"),
            "reason": row.get("reason"),
        }
        for row in rows
        if str(row.get("gap_key")) in wanted
    ]
    events.sort(key=lambda item: _event_order(item), reverse=True)
    return events


async def _record_gaps(
    context: "ReviewContext",
    review_id: str,
    *,
    actor: str,
) -> list[str]:
    """Give every open gap a placement in the snapshot that carries it.

    Placing a gap in a reviewed snapshot is what makes "why was this gap still
    open when it was published" answerable afterwards: the placement names the
    snapshot, the review and the operator, and it is never edited. A gap that
    is already placed in this snapshot keeps the placement it has, so
    re-reviewing a snapshot does not write a second one.
    """
    scope = repository.parse_scope(list(context.inputs.scope))
    rows = await repository.list_gaps(context.corpus_id, scope)
    placed_already = {
        str(event.get("gap_key"))
        for event in await repository.list_gap_events(context.corpus_id, scope)
        if str(event.get("snapshot")) == context.snapshot_id
        and str(event.get("status")) == "open"
    }
    placed: list[str] = []
    for row in rows:
        gap = _gap_key(row)
        if not gap or str(row.get("status") or "open") != "open":
            continue
        if gap in placed_already:
            continue
        key = make_key(
            "ontology_gap_status",
            context.corpus_id,
            gap,
            context.snapshot_id,
            "open",
        )
        await repository.append_decision(
            "ontology_gap_status",
            {
                "corpus": context.corpus_id,
                "status_key": key,
                "gap": gap,
                "gap_key": gap,
                "status": "open",
                "reason": str(row.get("status_reason") or row.get("kind") or ""),
                "review": review_id,
                "review_key": review_id,
                "actor": actor,
                "disposition": "introduced",
            },
            key,
        )
        placed.append(gap)
    return placed


# --------------------------------------------------------------------------
# Snapshot resolution


@dataclass
class ReviewContext:
    """A snapshot resolved for review or publication."""

    snapshot: dict[str, Any]
    candidate_items: dict[str, list[dict[str, Any]]]
    active_snapshot: str | None
    active_items: dict[str, list[dict[str, Any]]]
    inputs: ReviewInputs

    @property
    def snapshot_id(self) -> str:
        return str(self.snapshot.get("id") or self.snapshot.get("key"))

    @property
    def corpus_id(self) -> str:
        return str(self.snapshot.get("corpus") or "")

    @property
    def review_version(self) -> int:
        return int(self.snapshot.get("review_version") or 0)

    @property
    def review_state(self) -> str:
        return str(self.snapshot.get("review_state") or "pending")

    @property
    def current_review_id(self) -> str | None:
        value = self.snapshot.get("current_review_id")
        return str(value) if value else None

    @property
    def active_identities(self) -> AssertionIdentity:
        return AssertionIdentity.from_records(
            self.active_items.get("ontology_assertion", []),
            self.active_items.get("ontology_assertion_revision", []),
        )

    @property
    def candidate_identities(self) -> AssertionIdentity:
        return AssertionIdentity.from_records(
            self.candidate_items.get("ontology_assertion", []),
            self.candidate_items.get("ontology_assertion_revision", []),
        )


def policy_gate() -> dict[str, Any]:
    """What the operator declared: the local-only policy and the verifier pin.

    Only endpoint *hosts* are recorded, never a model or credential: the policy
    gate is part of the review history and the history is readable through the
    API.
    """
    from open_notebook.ontology.config import get_ontology_settings

    settings = get_ontology_settings()
    return {
        "enabled": settings.enabled,
        "config_valid": settings.config_valid,
        "operator_id": settings.operator_id,
        "verifier_version": settings.verifier_version,
        "verifier_sha256": settings.verifier_sha256,
        "model_endpoints": sorted(
            {endpoint.host for endpoint in settings.model_endpoints}
        ),
        "embedding_endpoints": sorted(
            {endpoint.host for endpoint in settings.embedding_endpoints}
        ),
        "parser_endpoints": sorted(
            {endpoint.host for endpoint in settings.parser_endpoints}
        ),
        "ocr_engine": settings.ocr_engine,
    }


async def validate_snapshot(
    snapshot_id: str, notebook_ids: Sequence[str] | None
) -> dict[str, Any]:
    """Everything that must hold before a snapshot can be reviewed at all.

    The policy gate comes first: a deployment whose ontology configuration is
    invalid reviews nothing, whatever the snapshot looks like. Then the
    snapshot must be staged, belong to a live corpus, and list a non-empty
    export the caller's own notebooks reach. A failure is a typed error and
    nothing is written.
    """
    from open_notebook.ontology.config import get_ontology_settings

    settings = get_ontology_settings()
    if not settings.enabled:
        raise InvalidInputError("Ontology mode is not enabled")
    if not settings.config_valid:
        raise ConfigurationError(
            "Ontology configuration is invalid: " + ", ".join(settings.config_errors)
        )
    snapshot = await repository.get_snapshot(snapshot_id)
    corpus_id = str(snapshot.get("corpus") or "")
    scope = await repository.resolve_scope(
        corpus_id, notebook_ids, include_bindings=False
    )
    snapshot_notebooks = [str(item) for item in snapshot.get("notebook_keys") or []]
    if sorted(snapshot_notebooks) != sorted(scope.notebooks):
        raise InvalidInputError(
            "the snapshot's notebook scope is not the scope this review names"
        )
    if snapshot.get("status") != "staged":
        raise InvalidInputError(
            f"a snapshot in status {snapshot.get('status')!r} cannot be reviewed"
        )
    if snapshot.get("review_state") == "superseded":
        raise InvalidInputError(
            "another candidate of this corpus was published after this one was "
            "approved; the snapshot must be reviewed again"
        )
    items = await repository.read_snapshot_items_unscoped(snapshot_id)
    counts = {table: len(rows) for table, rows in sorted(items.items()) if rows}
    if not counts:
        raise InvalidInputError("the snapshot is empty and cannot be reviewed")
    if not _states_a_claim(items):
        raise InvalidInputError(
            "the snapshot states no claim and no ontology axiom, so there is "
            "nothing to review"
        )
    return {
        "snapshot_id": snapshot_id,
        "corpus_id": corpus_id,
        "status": snapshot.get("status"),
        "review_state": snapshot.get("review_state") or "pending",
        "review_version": int(snapshot.get("review_version") or 0),
        "notebooks": scope.notebooks,
        "item_counts": counts,
        "policy": policy_gate(),
    }


def _states_a_claim(items: Mapping[str, Sequence[Mapping[str, Any]]]) -> bool:
    """True when the snapshot holds something a reviewer can review.

    A snapshot of only bookkeeping records (an asset, a binding, a segment,
    a catalogue entry) would export without a subject: its two closures would
    be identical because neither says anything, and an approval over it would
    claim a review of a claim that does not exist.
    """
    from open_notebook.ontology.models import CLAIM_KNOWLEDGE_TYPES

    for record in items.get("ontology_assertion", []):
        if str(record.get("knowledge_type") or "") in CLAIM_KNOWLEDGE_TYPES:
            return True
    for record in items.get("ontology_gap", []):
        if str(record.get("kind") or "") not in ("", "review_decision"):
            return True
    return False


def _export_for(
    snapshot: Mapping[str, Any], items: Mapping[str, Sequence[Mapping[str, Any]]]
) -> Any:
    return build_export(
        corpus_id=str(snapshot.get("corpus") or ""),
        snapshot_id=str(snapshot.get("id") or snapshot.get("key")),
        scope=[str(item) for item in snapshot.get("notebook_keys") or []],
        mapping_version=str(snapshot.get("mapping_version") or ""),
        shapes_version=str(snapshot.get("shapes_version") or ""),
        candidate=items,
        include_base=False,
    )


async def build_context(
    snapshot_id: str, notebook_ids: Sequence[str] | None
) -> ReviewContext:
    """Resolve a snapshot, its export and the active snapshot it would replace."""
    parsed = repository.parse_snapshot_id(snapshot_id)
    await validate_snapshot(parsed, notebook_ids)
    snapshot = await repository.get_snapshot(parsed)
    corpus_id = str(snapshot.get("corpus") or "")
    candidate_items = await repository.read_snapshot_items_unscoped(parsed)
    active_snapshot = await repository.get_active_snapshot_id(corpus_id)
    active_items: dict[str, list[dict[str, Any]]] = {}
    active_export = None
    active_record_digest = None
    if active_snapshot == parsed:
        raise InvalidInputError("the snapshot is already the corpus' active snapshot")
    if active_snapshot:
        active_row = await repository.get_snapshot(active_snapshot)
        active_items = await repository.read_snapshot_items_unscoped(active_snapshot)
        active_export = _export_for(active_row, active_items)
        active_record_digest = (
            active_export.manifest_data.get("record_digests") or {}
        ).get("candidate")
    candidate_export = _export_for(snapshot, candidate_items)
    candidate_digest = str(
        (candidate_export.manifest_data.get("record_digests") or {}).get("candidate")
        or ""
    )
    scope = [str(item) for item in snapshot.get("notebook_keys") or []]
    inputs = ReviewInputs(
        candidate_snapshot=parsed,
        active_snapshot=active_snapshot,
        candidate_export=candidate_export,
        active_export=active_export,
        scope=tuple(scope),
        scope_sha256=str(snapshot.get("scope_sha256") or ""),
        active_record_digest=active_record_digest,
        candidate_record_digest=candidate_digest,
    )
    return ReviewContext(
        snapshot=snapshot,
        candidate_items=candidate_items,
        active_snapshot=active_snapshot,
        active_items=active_items,
        inputs=inputs,
    )


# --------------------------------------------------------------------------
# Running and storing a review


def _run(
    context: ReviewContext, *, retain: bool
) -> tuple[SemanticReview, VerifierRun | None]:
    """Run the pinned verifier, or report why the review could not run."""
    try:
        semantic_review.require_tool_available()
    except ConfigurationError as exc:
        logger.warning(f"Ontology semantic review could not run: {exc}")
        review = semantic_review.unavailable_review(context.inputs, str(exc))
        return review, None
    active_identities = context.active_identities
    candidate_identities = context.candidate_identities
    try:
        review, run = semantic_review.run_review(
            context.inputs,
            active_identities=active_identities,
            candidate_identities=candidate_identities,
            retain=retain,
        )
    except (OpenNotebookError, OSError) as exc:
        # The verifier was configured and preflighted but the run failed (a
        # timeout, an unreadable output). That is an unavailable required check,
        # not an approved review: the prior snapshot stays active.
        logger.warning(f"Ontology semantic review did not complete: {exc}")
        review = semantic_review.unavailable_review(context.inputs, str(exc))
        return review, None
    return review, run


def _keep_artifacts(
    context: ReviewContext, review: SemanticReview, run: VerifierRun
) -> None:
    """Retain the certificate beside the review when the tool emitted one.

    A certificate is the proof an auditor re-checks offline (#25); a run that
    emitted none is a supported pilot case and the review says so in its
    ``certificate`` block.
    """
    certificate = review.document.get("certificate") or {}
    if certificate.get("status") != "emitted":
        return
    try:
        from open_notebook.ontology.verifier import retain_artifacts

        retain_artifacts(
            run,
            run.scratch_path.parent / f"{run.scratch_path.name}-certificate",
            semantic_review.CERTIFICATE_FILES,
        )
    except (OpenNotebookError, OSError) as exc:
        logger.warning(f"Ontology review certificate was not retained: {exc}")


def _close(run: VerifierRun | None) -> None:
    if run is not None:
        try:
            run.close()
        except OSError:
            logger.debug("Ontology review scratch directory could not be removed")


async def _store_bundle(context: ReviewContext, document: Mapping[str, Any]) -> str:
    """Keep the review document as a content-addressed, scoped bundle.

    The bundle carries the snapshot's notebook scope and binding generation, so
    it is readable only while that scope is still live, and it carries locators
    and digests, never cited text.
    """
    digest = sha256_text(canonical_json(document))
    binding_generation = await repository.get_binding_generation(context.corpus_id)
    key = make_key(
        "ontology_verification_bundle",
        context.corpus_id,
        context.snapshot_id,
        digest,
    )
    await repository.append_decision(
        "ontology_verification_bundle",
        {
            "corpus": context.corpus_id,
            "bundle_id": key,
            "snapshot": context.snapshot_id,
            "snapshot_key": context.snapshot_id,
            "scope_sha256": context.inputs.scope_sha256,
            "binding_generation": binding_generation,
            "digest": digest,
            "document": canonical_json(document),
        },
        key,
    )
    return key


def _review_key(
    context: ReviewContext,
    *,
    kind: str,
    version: int,
    decision: str,
    input_digest: str,
    actor: str,
    acknowledge: bool,
) -> str:
    return make_key(
        "ontology_snapshot_review",
        context.corpus_id,
        kind,
        context.snapshot_id,
        version,
        decision,
        input_digest,
        actor,
        acknowledge,
    )


async def _append_review(
    context: ReviewContext,
    *,
    actor: str,
    kind: str,
    decision: str,
    document: Mapping[str, Any],
    rationale: str,
    evidence: Sequence[Mapping[str, Any]],
    expected_version: int,
    acknowledgement: Mapping[str, Any] | None,
    previous_review: str | None,
) -> dict[str, Any]:
    """Append one review decision and move the snapshot's review state.

    The state move is a compare-and-set on ``review_version``: two reviewers
    who read version 0 both write version 1, one transaction commits and the
    other is rejected as stale. The decision row is written first, so a lost
    compare-and-set still leaves a record of the attempt that lost.
    """
    version = expected_version + 1
    binding = dict(document.get("binding") or {})
    input_digest = semantic_review.binding_digest(binding)
    acknowledged = bool(acknowledgement)
    key = _review_key(
        context,
        kind=kind,
        version=version,
        decision=decision,
        input_digest=input_digest,
        actor=actor,
        acknowledge=acknowledged,
    )
    bundle_id = await _store_bundle(context, document)
    record: dict[str, Any] = {
        "corpus": context.corpus_id,
        "review_id": key,
        "snapshot": context.snapshot_id,
        "snapshot_key": context.snapshot_id,
        "kind": kind,
        "decision": decision,
        "actor": actor,
        "rationale": rationale,
        "evidence": _json_ready(
            {
                "format": REVIEW_FORMAT,
                "operator": list(evidence),
                "acknowledgement": dict(acknowledgement) if acknowledgement else None,
                "bundle": bundle_id,
                "gate_problems": list(document.get("gate_problems") or []),
            }
        ),
        "expected_review_version": expected_version,
        "binding": _json_ready(binding),
        "findings": _json_ready(document.get("findings") or []),
    }
    if previous_review:
        record["supersedes_review"] = previous_review
    await repository.append_decision("ontology_snapshot_review", record, key)

    # The compare-and-set moves the version the caller read to the next one, so
    # two reviewers who read the same version cannot both write: the loser's
    # filter matches nothing because the winner already moved the version, and
    # the migration backfilled `review_version` on every earlier snapshot so the
    # filter always has a number to compare. A replay of the same decision is
    # refused here rather than appending a second row for one version.
    current = await repository.get_snapshot(context.snapshot_id)
    if int(current.get("review_version") or 0) != expected_version:
        raise repository.PublishConflict(
            "the snapshot is at review version "
            f"{current.get('review_version') or 0} while this review was being "
            f"recorded (it read {expected_version})",
            kind="review_stale",
            snapshot_id=context.snapshot_id,
        )
    previous_decision = None
    if context.current_review_id:
        previous = await repository.get_decision(
            "ontology_snapshot_review", context.current_review_id
        )
        previous_decision = (previous or {}).get("decision")
    if decision == "approved" and previous_decision == "approved":
        raise repository.PublishConflict(
            "this review version is already approved; a new decision needs a new "
            "review version",
            kind="review_stale",
            snapshot_id=context.snapshot_id,
        )
    committed, detail, written = await repository._transaction(  # noqa: SLF001
        "BEGIN TRANSACTION; UPDATE "
        + repository._literal_id(context.snapshot_id)  # noqa: SLF001
        + " SET review_state = $state, current_review_id = $review, "
        "review_version = $next, export_digests = $digests "
        f"WHERE review_version = {int(expected_version)}; COMMIT TRANSACTION;",
        {
            "state": decision,
            "review": key,
            "next": version,
            "digests": _json_ready(dict(context.inputs.candidate_export.digests)),
        },
    )
    if not committed or not written:
        raise repository.PublishConflict(
            "another decision moved the snapshot while this review was being "
            f"recorded (it read review version {expected_version})"
            + (f": {repository._conflict_detail(detail)}" if detail else ""),  # noqa: SLF001
            kind="review_stale",
            snapshot_id=context.snapshot_id,
        )
    await _append_snapshot_event(
        context,
        review_id=key,
        actor=actor,
        decision=decision,
        version=version,
        acknowledgement=acknowledgement,
    )
    return {
        "review_id": key,
        "snapshot_id": context.snapshot_id,
        "corpus_id": context.corpus_id,
        "kind": kind,
        "decision": decision,
        "actor": actor,
        "expected_review_version": expected_version,
        "review_version": version,
        "binding_digest": input_digest,
        "bundle_id": bundle_id,
    }


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


async def _append_snapshot_event(
    context: ReviewContext,
    *,
    review_id: str,
    actor: str,
    decision: str,
    version: int,
    acknowledgement: Mapping[str, Any] | None,
) -> str:
    """Add this decision to the corpus' review-event stream.

    The stream already holds the importer's assertion events; a snapshot
    decision joins it so one read answers "what happened to this corpus, in
    order". The event is append-only and keyed by the decision it reports.

    A snapshot event carries no assertion or revision link. The stream is a
    convenience read over decisions that are already durable, so a failed
    insert is logged and does not fail the decision that it describes.
    """
    event_key = make_key(
        "ontology_review_event", context.corpus_id, review_id, decision
    )
    try:
        await repository.append_decision(
            "ontology_review_event",
            {
                "corpus": context.corpus_id,
                "event_key": event_key,
                "action": "rejected" if decision == "rejected" else "approved",
                "actor": actor,
                "occurred_at": _now(),
                "kind": "snapshot",
                "snapshot": context.snapshot_id,
                "snapshot_key": context.snapshot_id,
                "decision": decision,
                "review_id": review_id,
                "evidence": _json_ready(dict(acknowledgement or {})),
                "details": {"review_version": version},
            },
            event_key,
        )
    except DatabaseOperationError as exc:
        logger.warning(f"Ontology review event {event_key} was not written: {exc}")
    return event_key


# --------------------------------------------------------------------------
# Public operations


def _evidence(value: Any) -> list[dict[str, Any]]:
    """The operator's supporting evidence, bounded and stored as given.

    Evidence is a list of small objects (a record id, a URL, a digest, a note).
    It is kept verbatim because it is what makes a deviation or precedence
    decision reviewable; it is bounded so a request cannot write megabytes into
    the audit history.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise InvalidInputError("'evidence' must be a list of objects")
    if len(value) > MAX_EVIDENCE:
        raise InvalidInputError(f"'evidence' may hold at most {MAX_EVIDENCE} entries")
    entries: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise InvalidInputError("every evidence entry must be an object")
        entry = _json_ready(dict(item))
        if not isinstance(entry, dict):
            raise InvalidInputError("every evidence entry must be an object")
        entries.append(entry)
    return entries


def _supported(evidence: Sequence[Mapping[str, Any]]) -> bool:
    """True when some evidence entry points at a record, URL, digest or locator.

    An approved deviation or precedence decision has to say what it rests on:
    "we decided so" is not evidence a later audit can follow. The locator is
    the same field evidence records use, so a decision can name the passage it
    read exactly as a citation does.
    """
    for entry in evidence:
        if any(entry.get(name) for name in ("record", "record_id", "url", "digest")):
            return True
        locator = entry.get("locator")
        if isinstance(locator, Mapping) and locator:
            return True
    return False


def _acknowledgement(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise InvalidInputError("'acknowledgement' must be an object")
    acknowledged = {
        "reported": value.get("reported") is True,
        "loss": value.get("loss") is True,
        "note": str(value.get("note") or "").strip()[:MAX_RATIONALE] or None,
    }
    return acknowledged


def _review_document(
    context: ReviewContext, review: SemanticReview, policy: Mapping[str, Any]
) -> dict[str, Any]:
    document = dict(review.as_document())
    document["format"] = semantic_review.REVIEW_FORMAT
    document["policy"] = _json_ready(dict(policy))
    document["snapshot"] = context.snapshot_id
    document["corpus"] = context.corpus_id
    document["findings"] = _json_ready(review.findings)
    return document


def _public_review(row: Mapping[str, Any]) -> dict[str, Any]:
    row = repository.decode_decision(row)
    return {
        "review_id": row.get("review_id"),
        "snapshot_id": row.get("snapshot_key") or row.get("snapshot"),
        "kind": row.get("kind"),
        "decision": row.get("decision"),
        "actor": row.get("actor"),
        "occurred_at": str(row.get("occurred_at") or ""),
        "rationale": row.get("rationale"),
        "expected_review_version": row.get("expected_review_version"),
        "binding": row.get("binding"),
        "findings": row.get("findings"),
        "evidence": row.get("evidence"),
    }


async def create_review(
    *,
    snapshot_id: str,
    notebook_ids: Sequence[str] | None,
    actor: str,
    decision: str = "approve",
    rationale: str | None = None,
    evidence: Any = None,
    acknowledgement: Any = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Review a staged snapshot and record the operator's decision.

    ``decision`` ``approve`` runs the semantic review and approves the
    snapshot for publication when every required check passed and the reviewer
    acknowledged any change the review found. ``reject`` records the refusal;
    it runs no semantic review and takes no verifier time.

    ``expected_version`` is the review version the operator read. A caller that
    omits it gets the version this request read, so the compare-and-set still
    protects two operators who act at once.
    """
    parsed_snapshot, scope = _require_snapshot_inputs(snapshot_id, notebook_ids)
    if decision not in ("approve", "reject"):
        raise InvalidInputError("'decision' must be 'approve' or 'reject'")
    reason = (
        _text(rationale, "rationale")
        if rationale is not None
        else ("approved" if decision == "approve" else "rejected")
    )
    operator_evidence = _evidence(evidence)
    acknowledged = _acknowledgement(acknowledgement)
    if (
        acknowledged is not None
        and acknowledged.get("reported") is True
        and not _supported(operator_evidence)
    ):
        raise InvalidInputError(
            "an acknowledgement that reports semantic changes needs supporting "
            "evidence: at least one evidence entry with a record, URL, digest or locator"
        )
    context = await build_context(parsed_snapshot, scope)
    if expected_version is not None:
        expected_version = _positive_int(expected_version, "expected_version")
        if expected_version != context.review_version:
            raise repository.PublishConflict(
                f"the snapshot review moved to version {context.review_version}",
                kind="review_stale",
                snapshot_id=parsed_snapshot,
            )
    expected = context.review_version
    policy = policy_gate()

    if decision == "reject":
        if not reason.strip():
            raise InvalidInputError("'rationale' is required to reject a snapshot")
        stored = await _append_review(
            context,
            actor=actor,
            kind="reject",
            decision="rejected",
            document={
                "format": semantic_review.REVIEW_FORMAT,
                "snapshot": parsed_snapshot,
                "corpus": context.corpus_id,
                "policy": _json_ready(policy),
                "binding": dict(context.inputs.as_binding_inputs()),
                "gate_problems": ["rejected_by_operator"],
                "findings": [],
            },
            rationale=reason,
            evidence=operator_evidence,
            expected_version=expected,
            acknowledgement=acknowledged,
            previous_review=context.current_review_id,
        )
        return {"snapshot": await snapshot_state(context.snapshot_id, scope), **stored}

    if not context.inputs.candidate_export.digests:
        raise InvalidInputError("the snapshot export is empty")
    review, run = _run(context, retain=True)
    try:
        if run is not None:
            _keep_artifacts(context, review, run)
        document = _review_document(context, review, policy)
        problems = review.gate_problems()
        try:
            semantic_review.check_acknowledgement(document, acknowledged)
        except InvalidInputError:
            await _append_review(
                context,
                actor=actor,
                kind="semantic",
                decision="rejected",
                document=document,
                rationale=reason,
                evidence=operator_evidence,
                expected_version=expected,
                acknowledgement=acknowledged,
                previous_review=context.current_review_id,
            )
            raise
        stored = await _append_review(
            context,
            actor=actor,
            kind="semantic",
            decision="approved" if not problems else "rejected",
            document=document,
            rationale=reason,
            evidence=operator_evidence,
            expected_version=expected,
            acknowledgement=acknowledged,
            previous_review=context.current_review_id,
        )
        if problems:
            raise PublishRejected(
                "the snapshot cannot be approved until these checks pass: "
                + ", ".join(problems),
                problems=problems,
            )
        gaps = await _record_gaps(context, stored["review_id"], actor=actor)
    finally:
        _close(run)
    return {
        "snapshot": await snapshot_state(parsed_snapshot, scope),
        "review": {
            **stored,
            "review": document,
            "findings": document.get("findings"),
            "requires_acknowledgement": review.requires_acknowledgement,
            "gate_problems": [],
            "gaps": gaps,
        },
    }


async def snapshot_state(
    snapshot_id: str, notebook_ids: Sequence[str] | None
) -> dict[str, Any]:
    """One snapshot's review and publication state, under a live scope."""
    parsed = repository.parse_snapshot_id(snapshot_id)
    snapshot = await repository.get_snapshot(parsed)
    scope = await repository.resolve_scope(
        str(snapshot.get("corpus") or ""), notebook_ids, include_bindings=False
    )
    return {
        "snapshot_id": parsed,
        "corpus_id": scope.corpus_id,
        "status": snapshot.get("status"),
        "review_state": snapshot.get("review_state") or "pending",
        "review_version": int(snapshot.get("review_version") or 0),
        "current_review_id": _id_text(snapshot.get("current_review_id")),
        "published_review_id": _id_text(snapshot.get("published_review_id")),
        "export_digests": _json_field(snapshot.get("export_digests") or {}),
        "staged_item_count": int(snapshot.get("staged_item_count") or 0),
        "published_at": str(snapshot.get("published_at") or "") or None,
        "lifecycle_reason": snapshot.get("lifecycle_reason"),
    }


async def publish_snapshot(
    *,
    snapshot_id: str,
    notebook_ids: Sequence[str] | None,
    actor: str,
    expected_version: int,
    expected_binding_generation: int | None = None,
    expected_previous_snapshot: Any = "__current__",
    acknowledgement: Any = None,
    rationale: str | None = None,
) -> dict[str, Any]:
    """Publish an approved snapshot after re-verifying what was approved.

    Publication is where the approval is enforced rather than trusted:

    1. the snapshot must be approved for the review version the caller read;
    2. its semantic review is run again over the *current* inputs, so the
       binding is computed from the active snapshot and the candidate export
       as they are now, not as they were when the reviewer looked;
    3. that binding must equal the approved one, or the approval is stale.
       This is what catches an active snapshot that moved (a competing
       publication) and an export digest that changed under the candidate;
    4. only then does the compare-and-set publish run, inside one SurrealDB
       transaction, and it re-checks the pointer, the count and the binding
       generation itself.

    A refusal records an append-only publication row with its reason and
    leaves the previous active snapshot in place.
    """
    parsed_snapshot, scope = _require_snapshot_inputs(snapshot_id, notebook_ids)
    expected_version = _positive_int(expected_version, "expected_version")
    if expected_binding_generation is not None:
        expected_binding_generation = _positive_int(
            expected_binding_generation, "expected_binding_generation"
        )
    acknowledged = _acknowledgement(acknowledgement)
    context = await build_context(parsed_snapshot, scope)
    previous = context.active_snapshot
    if expected_previous_snapshot != "__current__":
        expected_previous = (
            repository.parse_snapshot_id(str(expected_previous_snapshot))
            if expected_previous_snapshot
            else None
        )
        if expected_previous != previous:
            # The attempt is recorded and the pointer is left alone: a
            # publication the caller's compare-and-set refused is part of the
            # audit, not a request that never happened.
            await _append_publication(
                context,
                actor=actor,
                outcome="rejected",
                review_id=str(context.current_review_id or ""),
                binding=dict(context.inputs.as_binding_inputs()),
                problems=["conflict:compare_and_set"],
                rationale=rationale,
                acknowledged=acknowledged,
            )
            raise repository.PublishConflict(
                f"the corpus' active snapshot is {previous!r}, not "
                f"{expected_previous!r}",
                kind="compare_and_set",
                snapshot_id=parsed_snapshot,
            )
    if context.review_state != "approved":
        raise PublishRejected(
            f"the snapshot is {context.review_state}, not approved",
            problems=[f"review_not_approved:{context.review_state}"],
        )
    if expected_version != context.review_version:
        raise repository.PublishConflict(
            f"the snapshot review is at version {context.review_version}, not "
            f"{expected_version}",
            kind="review_stale",
            snapshot_id=parsed_snapshot,
        )
    approved_row = (
        await repository.get_decision(
            "ontology_snapshot_review", context.current_review_id
        )
        if context.current_review_id
        else None
    )
    if approved_row is None or approved_row.get("decision") != "approved":
        raise PublishRejected(
            "the approved review this snapshot names no longer exists",
            problems=["review_missing"],
        )
    approved_binding = dict(approved_row.get("binding") or {})
    generator = await repository.get_binding_generation(context.corpus_id)
    if (
        expected_binding_generation is not None
        and expected_binding_generation != generator
    ):
        raise repository.PublishConflict(
            f"the corpus binding generation is {generator}, not "
            f"{expected_binding_generation}",
            kind="generation",
            snapshot_id=parsed_snapshot,
        )

    review, run = _run(context, retain=False)
    try:
        current_binding = dict(review.binding)
        mismatched = semantic_review.binding_mismatches(
            approved_binding, current_binding
        )
        problems = review.gate_problems()
        if mismatched:
            problems = [f"binding_changed:{name}" for name in mismatched] + problems
        try:
            semantic_review.check_acknowledgement(
                _review_document(context, review, policy_gate()), acknowledged
            )
        except InvalidInputError as error:
            problems.append(str(error))
    finally:
        _close(run)
    if problems:
        await _append_publication(
            context,
            actor=actor,
            outcome="rejected",
            review_id=str(context.current_review_id or ""),
            binding=current_binding,
            problems=problems,
            rationale=rationale,
            acknowledged=acknowledged,
        )
        raise PublishRejected(
            "publishing the snapshot was refused; the previous active snapshot "
            "is unchanged: " + ", ".join(problems),
            problems=problems,
        )

    items = await repository.snapshot_item_counts(parsed_snapshot)
    expected_item_count = sum(items.values())
    # The successful publication row and the supersessions it caused are part
    # of the same transaction as the pointer move, so a failure there leaves
    # nothing published and nothing recorded and a retry sees the same staged
    # snapshot. The approval is re-read and compared here, just before that
    # transaction, because on this build a comparison guarded by
    # ``IF``/``THROW`` inside a transaction cancels the commit without
    # reporting why: the window it closes is the one between reading the
    # approval and starting the publish, and a decision that lands after this
    # read is caught by the snapshot's own version in the publish's checks.
    await _require_approved(
        context,
        expected_version,
        actor=actor,
        rationale=rationale,
        acknowledged=acknowledged,
        binding=current_binding,
    )
    publication_key, publication_record = _publication_row(
        context,
        actor=actor,
        outcome="published",
        review_id=str(context.current_review_id or ""),
        binding=current_binding,
        problems=[],
        rationale=rationale,
        acknowledged=acknowledged,
        previous=previous,
        binding_generation=generator,
    )
    supersession_rows = await _supersession_rows(
        context, review_id=str(context.current_review_id or "")
    )
    extra_statements = " ".join(
        [
            f"INSERT INTO ontology_snapshot_publication {canonical_json(publication_record)} "
            "ON DUPLICATE KEY UPDATE key = key; ",
            *(
                f"INSERT INTO ontology_snapshot_supersession {canonical_json(row)} "
                "ON DUPLICATE KEY UPDATE key = key; "
                for _, row in supersession_rows
            ),
            f"UPDATE {repository._literal_id(parsed_snapshot)} SET "  # noqa: SLF001
            "published_review_id = $published_review, export_digests = $published_digests; ",
        ]
    )
    try:
        result = await repository.publish_snapshot(
            context.corpus_id,
            parsed_snapshot,
            notebook_ids=scope,
            expected_item_count=expected_item_count,
            expected_binding_generation=generator,
            expected_previous_snapshot=previous,
            extra_guards={
                "review_key": context.current_review_id,
                "review_version": expected_version,
                "published_review": context.current_review_id,
                "published_digests": canonical_json(
                    dict(context.inputs.candidate_export.digests)
                ),
            },
            extra_statements=extra_statements,
        )
    except repository.PublishConflict as conflict:
        await _append_publication(
            context,
            actor=actor,
            outcome="rejected",
            review_id=str(context.current_review_id or ""),
            binding=current_binding,
            problems=[f"conflict:{conflict.kind}"],
            rationale=rationale,
            acknowledged=acknowledged,
        )
        raise
    publication_id = publication_key
    superseded = {"superseded": len(supersession_rows)}
    return {
        "snapshot": await snapshot_state(parsed_snapshot, scope),
        "publication": {
            "publication_id": publication_id,
            "outcome": "published",
            "previous_snapshot": previous,
            "review_id": context.current_review_id,
            "binding_digest": semantic_review.binding_digest(current_binding),
            "superseded": superseded,
        },
        "result": result.as_dict(),
    }


async def review_preflight(
    snapshot_id: str,
    notebook_ids: Sequence[str] | None,
    *,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Whether a review of this snapshot may start, without writing anything.

    This is the check an operator queue runs before it shows the review
    controls. A review records its decision with an optimistic compare-and-set
    on ``review_version``, so a reviewer who read version *n* must be told that
    it has already moved *before* they acknowledge anything — otherwise the
    refusal arrives only after they confirmed, and the acknowledgement they
    gave describes a state nobody reads any more.

    A review that may start returns the state plus the gates the operator has
    to clear; a review whose version moved raises
    :class:`repository.PublishConflict` (``kind='review_stale'``), which the API
    answers as ``409``. A version the caller did not name is reported as the
    current one, so the first call is always a plain state read.
    """
    state = await snapshot_state(snapshot_id, notebook_ids)
    current = int(state["review_version"])
    if expected_version is not None and int(expected_version) != current:
        raise repository.PublishConflict(
            "the snapshot is at review version "
            f"{current} while this review read version {expected_version}; "
            "reload the queue to review what is there now",
            kind="review_stale",
            snapshot_id=state["snapshot_id"],
        )
    snapshot = await repository.get_snapshot(state["snapshot_id"])
    gates: list[str] = []
    if state["status"] != "staged":
        gates.append("snapshot_not_staged")
    if state["review_state"] == "superseded":
        gates.append("snapshot_superseded")
    if snapshot.get("status") == "staged":
        items = await repository.read_snapshot_items_unscoped(state["snapshot_id"])
        if not _states_a_claim(items):
            gates.append("no_claims")
    gates.extend(f"policy_{name}" for name in _policy_gates())
    return {
        **state,
        "expected_review_version": current,
        "can_review": not gates,
        "gates": gates,
    }


def _policy_gates() -> list[str]:
    """The policy gates this deployment currently fails.

    These are the states a review cannot proceed without, named exactly as
    :func:`policy_gate` reports them: ontology mode off, an invalid
    configuration, a missing operator identity or no pinned verifier.
    """
    policy = policy_gate()
    return [
        name
        for name in ("enabled", "config_valid", "operator_id", "verifier_version")
        if not policy.get(name)
    ]


def _record_ident(key: str) -> str:
    """A record identifier for a decision key, safe to interpolate.

    Every decision key is produced by :func:`make_key`, so it is a hex-derived
    identifier; it is still checked here because it is interpolated into
    SurrealQL, which cannot bind a record id in that position.
    """
    identifier = str(key).partition(":")[2]
    if not identifier or not identifier.replace("-", "").isalnum():
        raise InvalidInputError(f"{key!r} is not a usable record identifier")
    return identifier


def _publication_row(
    context: ReviewContext,
    *,
    actor: str,
    outcome: str,
    review_id: str,
    binding: Mapping[str, Any],
    problems: Sequence[str],
    rationale: str | None,
    acknowledged: Mapping[str, Any] | None,
    previous: str | None = None,
    binding_generation: int = 0,
) -> tuple[str, dict[str, Any]]:
    """One publication attempt as a decision key and its row."""
    digests = _json_ready(dict(context.inputs.candidate_export.digests))
    key = make_key(
        "ontology_snapshot_publication",
        context.corpus_id,
        context.snapshot_id,
        outcome,
        review_id,
        semantic_review.binding_digest(binding),
        list(problems),
    )
    return key, {
        "corpus": context.corpus_id,
        "publication_id": key,
        "snapshot": context.snapshot_id,
        "snapshot_key": context.snapshot_id,
        "review": review_id or None,
        "review_key": review_id or None,
        "previous_snapshot": previous,
        "previous_snapshot_key": previous or "",
        "actor": actor,
        "rationale": (rationale or "").strip()[:MAX_RATIONALE] or None,
        "binding": _json_ready(dict(binding)),
        "digests": {
            "format": PUBLICATION_FORMAT,
            "outcome": outcome,
            "documents": digests,
            "problems": list(problems)[:MAX_ERRORS],
            "acknowledgement": dict(acknowledged) if acknowledged else None,
        },
        "binding_generation": binding_generation,
    }


async def _require_approved(
    context: ReviewContext,
    expected_version: int,
    *,
    actor: str,
    rationale: str | None,
    acknowledged: Mapping[str, Any] | None,
    binding: Mapping[str, Any],
) -> None:
    """Refuse unless the snapshot's review is still the approved one.

    Reads the snapshot again rather than trusting what the request loaded: a
    rejection or a second review that was recorded meanwhile moves the
    snapshot's review version, and the publish must not carry on as if it had
    not.
    """
    snapshot = await repository.get_snapshot(context.snapshot_id)
    state = str(snapshot.get("review_state") or "")
    version = int(snapshot.get("review_version") or 0)
    current = str(snapshot.get("current_review_id") or "")
    if (
        state != "approved"
        or version != expected_version
        or current != str(context.current_review_id or "")
    ):
        # A refused publish is still a decision the history keeps.
        await _append_publication(
            context,
            actor=actor,
            outcome="rejected",
            review_id=str(context.current_review_id or ""),
            binding=binding,
            problems=[f"review_stale:{state}"],
            rationale=rationale,
            acknowledged=acknowledged,
        )
        raise repository.PublishConflict(
            f"the snapshot's review is {state} at version {version}, not the "
            "approval this request was made against",
            kind="review_stale",
            snapshot_id=context.snapshot_id,
        )


async def _append_publication(
    context: ReviewContext,
    *,
    actor: str,
    outcome: str,
    review_id: str,
    binding: Mapping[str, Any],
    problems: Sequence[str],
    rationale: str | None,
    acknowledged: Mapping[str, Any] | None,
    previous: str | None = None,
    binding_generation: int = 0,
) -> str:
    """Append one refused or otherwise out-of-transaction publication attempt."""
    key, record = _publication_row(
        context,
        actor=actor,
        outcome=outcome,
        review_id=review_id,
        binding=binding,
        problems=problems,
        rationale=rationale,
        acknowledged=acknowledged,
        previous=previous,
        binding_generation=binding_generation,
    )
    await repository.append_decision("ontology_snapshot_publication", record, key)
    return key


async def _supersession_rows(
    context: ReviewContext, *, review_id: str
) -> list[tuple[str, dict[str, Any]]]:
    """The rows that record which assertion revisions this publication replaces.

    The active snapshot's revisions stay where they are (evidence cites them),
    but the audit has to show which of them a later approval superseded, so a
    superseded revision can never govern a matrix after the snapshot that
    replaced it is published.
    """

    # The prior snapshot's revisions are compared by claim (subject and
    # predicate), because a changed value makes a new revision key. A revision
    # that is gone but whose claim the candidate still governs was replaced;
    # one whose claim is gone too was superseded with nothing in its place.
    # Revision records link their assertion as a record id, so the claim of each
    # revision is read from the snapshot's assertion records by the same id.
    def claim_of(assertion: str) -> str:
        return assertion or ""

    def revisions_by_claim(
        items: Mapping[str, Sequence[Mapping[str, Any]]],
    ) -> tuple[dict[str, str], dict[str, str]]:
        raw: dict[str, str] = {}
        for record in items.get("ontology_assertion_revision", []):
            assertion = _id_text(record.get("assertion"))
            revision = str(record.get("key") or record.get("id") or "")
            if assertion and revision:
                raw[revision] = assertion
        groups: dict[str, str] = {}
        for record in items.get("ontology_assertion", []):
            key = _id_text(record.get("key") or record.get("id"))
            if key:
                groups[key] = "|".join(
                    (
                        str(record.get("subject") or ""),
                        str(record.get("predicate") or ""),
                    )
                )
        return raw, groups

    previous_revisions, previous_groups = revisions_by_claim(context.active_items)
    current_revisions, current_groups = revisions_by_claim(context.candidate_items)
    current_by_claim: dict[str, list[str]] = {}
    for revision, assertion in current_revisions.items():
        claim = current_groups.get(assertion)
        if claim:
            current_by_claim.setdefault(claim, []).append(revision)
    # A claim can be revised more than once in one snapshot (a limit and then
    # its unit, say), so a prior revision gets a named replacement only when
    # exactly one candidate revision states that claim. A revision whose claim
    # is gone entirely is superseded with nothing in its place, and an
    # unchanged revision is not superseded at all.
    replacement_by_claim = {
        claim: sorted(revisions)[0]
        for claim, revisions in current_by_claim.items()
        if len(revisions) == 1
    }
    replacements: dict[str, str] = {}
    for revision, assertion in previous_revisions.items():
        if revision in current_revisions:
            continue
        # Only a claim this snapshot could identify, and that the candidate
        # still states in a different revision, has a replacement.
        claim = previous_groups.get(assertion)
        if claim and claim in replacement_by_claim:
            replacements[revision] = replacement_by_claim[claim]
    replaced = {
        revision: assertion
        for revision, assertion in previous_revisions.items()
        if revision not in current_revisions
    }
    rows: list[tuple[str, dict[str, Any]]] = []
    for revision, assertion in sorted(replaced.items()):
        if revision in current_revisions:
            continue
        key = make_key(
            "ontology_snapshot_supersession",
            context.corpus_id,
            context.snapshot_id,
            revision,
        )
        rows.append(
            (
                key,
                {
                    "corpus": context.corpus_id,
                    "snapshot": context.snapshot_id,
                    "assertion": assertion,
                    "snapshot_key": context.snapshot_id,
                    "superseded_revision": revision,
                    "superseded_revision_key": revision,
                    "replacement_revision": replacements.get(revision),
                    "replacement_revision_key": replacements.get(revision),
                    "review": review_id,
                },
            )
        )
    return rows


def _id_text(value: Any) -> str | None:
    """A stored record link or id as plain text."""
    if value is None:
        return None
    text = str(value)
    return text or None


async def _rows_with_times(
    corpus_id: str,
    notebook_ids: Sequence[str],
    table: str,
    lister: Any,
) -> list[dict[str, Any]]:
    """A decision table's rows for a corpus, each with the time it was recorded.

    The scoped listing decides visibility; the rows themselves are then read
    with their ``created`` column, which the projected read of a whole record
    does not carry. Both reads go through the same helpers, so the ids are
    simply the listing's order.
    """
    listed = _rows(await lister(corpus_id, notebook_ids))
    keys = [str(row.get("key") or row.get("id") or "") for row in listed]
    with_times = await repository.decision_rows(table, [key for key in keys if key])
    by_key = {str(row.get("key") or row.get("id")): row for row in with_times}
    order = {key: position for position, key in enumerate(keys)}
    rows = [by_key[key] for key in keys if key in by_key]
    return sorted(rows, key=lambda row: order[str(row.get("key") or row.get("id"))])


def _json_field(value: Any) -> dict[str, Any]:
    """An object stored as JSON text (the SCHEMAFULL shape), decoded."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value:
        try:
            decoded = json.loads(value)
        except ValueError:
            return {}
        return dict(decoded) if isinstance(decoded, dict) else {}
    return {}


def _rows(value: Any) -> list[dict[str, Any]]:
    """Rows from a repository read, whatever shape the driver returned."""
    if isinstance(value, dict):
        return [value]
    return [row for row in value or [] if isinstance(row, dict)]


async def snapshot_history(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    *,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """The corpus' review, publication and supersession history, rebuilt.

    Every entry comes from an append-only row, so the history reproduces the
    decisions and their order rather than trusting the current snapshot
    status. ``active_at`` for each publication is what the pointer became; a
    later publication row shows what it replaced, and the earliest one shows
    the empty baseline.
    """
    limit = _positive_int(limit, "limit", minimum=1)
    offset = _positive_int(offset, "offset")
    if limit > 200:
        raise InvalidInputError("'limit' must be at most 200")
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    reviews = [
        repository.decode_decision(row)
        for row in _rows(
            await repository.list_review_decisions(corpus_id, notebook_ids)
        )
    ]
    publications = [
        repository.decode_decision(row)
        for row in _rows(await repository.list_publications(corpus_id, notebook_ids))
    ]
    supersessions = _rows(await repository.list_supersessions(corpus_id, notebook_ids))
    gaps = [
        repository.decode_decision(row)
        for row in _rows(await repository.list_gap_events(corpus_id, notebook_ids))
    ]
    events: list[dict[str, Any]] = [
        {
            "kind": "review",
            "at": str(row.get("created") or row.get("occurred_at") or ""),
            "position": str(row.get("review_id") or ""),
            "review": _public_review(row),
        }
        for row in reviews
    ]
    events.extend(
        {
            "kind": "publication",
            "at": str(row.get("created") or row.get("occurred_at") or ""),
            "position": str(row.get("publication_id") or ""),
            "publication": {
                "publication_id": row.get("publication_id"),
                "snapshot_id": _id_text(row.get("snapshot_key")),
                "previous_snapshot": _id_text(
                    row.get("previous_snapshot_key") or row.get("previous_snapshot")
                ),
                "actor": row.get("actor"),
                "outcome": _json_field(row.get("digests")).get("outcome"),
                "problems": _json_field(row.get("digests")).get("problems") or [],
                "rationale": row.get("rationale"),
            },
        }
        for row in publications
    )
    events.extend(
        {
            "kind": "supersession",
            "at": str(row.get("created") or ""),
            "position": str(row.get("superseded_revision_key") or ""),
            "supersession": {
                "snapshot_id": _id_text(row.get("snapshot_key")),
                "assertion": str(row.get("assertion")),
                "superseded_revision": row.get("superseded_revision_key"),
                "replacement_revision": row.get("replacement_revision_key"),
                "review_id": row.get("review"),
            },
        }
        for row in supersessions
    )
    events.extend(
        {
            "kind": "gap",
            "at": str(row.get("created") or ""),
            "position": str(row.get("status_key") or ""),
            "gap": {
                "gap_key": row.get("gap_key"),
                "status": row.get("status"),
                "disposition": row.get("disposition"),
                "snapshot_id": _id_text(row.get("snapshot_key")),
                "review_id": row.get("review_key"),
                "reason": row.get("reason"),
            },
        }
        for row in gaps
    )
    # The pointer is replayed from the publication rows in the order they were
    # recorded: sorted by their creation time, and, where two writes share a
    # timestamp, chained by the snapshot each one replaced (the first replaced
    # an empty corpus).
    successful = [
        row
        for row in publications
        if _json_field(row.get("digests")).get("outcome") == "published"
    ]
    # Follow the chain from its root instead of appending: a row is next when
    # it replaced the snapshot the chain now ends at. Recording times are not
    # evidence here, because the audit is rebuilt from the rows alone and two
    # writes can share one, so every step is chosen by the pointer each row
    # names. Rows outside the chain (a publication the chain cannot reach) are
    # left to the timeline and do not move the reproduced pointer.
    _chain: list[Mapping[str, Any]] = []
    _current: str | None = None
    _used: set[int] = set()
    while True:
        _next = [
            row
            for index, row in enumerate(successful)
            if index not in _used
            and (_id_text(row.get("previous_snapshot_key")) or None) == _current
        ]
        if not _next:
            break
        _row = sorted(_next, key=lambda row: str(row.get("key") or ""))[0]
        _used.add(successful.index(_row))
        _chain.append(_row)
        _current = _id_text(_row.get("snapshot_key")) or None
    active: str | None = None
    for row in _chain:
        active = _id_text(row.get("snapshot_key") or row.get("snapshot"))
    timeline = sorted(
        events, key=lambda item: (item["at"] or "~", item["kind"], item["position"])
    )
    replayed: str | None = None
    for event in timeline:
        if event["kind"] != "publication":
            continue
        if event["publication"]["outcome"] == "published":
            replayed = event["publication"]["snapshot_id"]
        event["publication"]["active_snapshot"] = replayed
    page = timeline[offset : offset + limit]
    following = offset + len(page)
    archive = await repository.get_corpus(scope.corpus_id)
    return {
        "corpus_id": scope.corpus_id,
        "active_snapshot": (
            str(archive["active_snapshot_id"])
            if archive.get("active_snapshot_id")
            else None
        ),
        "reproduced_active_snapshot": active,
        "limit": limit,
        "offset": offset,
        "total": len(timeline),
        "has_more": following < len(timeline),
        "next_offset": following if following < len(timeline) else None,
        "events": page,
    }


async def published_evidence_access(
    corpus_id: str,
    snapshot_id: str,
    revision_id: str,
    notebook_ids: Sequence[str] | None,
) -> dict[str, Any]:
    """Whether a published revision's evidence is still reachable.

    Historical evidence stays reachable only while the caller's notebooks
    still reach the cited source (attested by the publication that recorded
    the binding generation the bound revision was published under), the
    revision is not superseded by a later publication, and the evidence row
    itself still resolves. Otherwise the answer names the reason and returns no
    evidence.
    """
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    parsed_snapshot = repository.parse_snapshot_id(snapshot_id)
    snapshot = await repository.get_snapshot(parsed_snapshot)
    if str(snapshot.get("corpus")) != scope.corpus_id:
        raise NotFoundError(f"Ontology snapshot {snapshot_id} not found")
    corpus = await repository.get_corpus(scope.corpus_id)
    active = corpus.get("active_snapshot_id")
    if not active or str(active) != parsed_snapshot:
        return {"accessible": False, "reason": "snapshot_not_active", "evidence": []}
    superseded = await repository.list_superseded_assertions(corpus_id, notebook_ids)
    if revision_id in superseded:
        return {"accessible": False, "reason": "revision_superseded", "evidence": []}
    if int(corpus.get("binding_generation") or 0) != int(
        snapshot.get("binding_generation") or 0
    ):
        # The active snapshot was published under a binding generation that no
        # longer holds, so a member of its scope may have lost access.
        return {
            "accessible": False,
            "reason": "binding_changed_since_publication",
            "evidence": [],
        }
    visible = {
        str(row.get("key") or row.get("id"))
        for row in await repository.list_evidence(corpus_id, notebook_ids)
    }
    if not scope.sources:
        return {"accessible": False, "reason": "no_live_binding", "evidence": []}
    revision_evidence = [
        row
        for row in await repository.list_evidence(corpus_id, notebook_ids)
        if str(row.get("revision")) == revision_id and str(row.get("key")) in visible
    ]
    if not revision_evidence:
        return {
            "accessible": False,
            "reason": "evidence_not_in_scope",
            "evidence": [],
        }
    return {
        "accessible": True,
        "reason": None,
        "evidence": [
            {
                "evidence_key": row.get("evidence_key") or row.get("key"),
                "source": str(row.get("source")) if row.get("source") else None,
                "locator": row.get("locator") or {},
                "quote_sha256": row.get("quote_sha256"),
                "role": row.get("role"),
            }
            for row in revision_evidence
        ],
    }
