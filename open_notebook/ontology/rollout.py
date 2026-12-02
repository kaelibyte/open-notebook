"""Staged corpus rollout and review coverage (#25, step 9/9).

The full RACN corpus does not go live at once. It moves through reviewed
stages, each of which is a scope the operator deliberately widened:

``pilot``
    One coolant-hose slice, released only after an engineer approves its matrix
    against an actual drawing.
``customer_internal``
    Customer and internal specifications and methods.
``international``
    International standards and methods.
``supplier``
    Supplier grades.

Two records make that accountable, and this module produces both without a
database:

**Inventory versus manifest.** Every file the operator *holds* is inventoried,
and every manifest entry is reconciled against what is held. A held file the
manifest does not name is a gap in the corpus, not a silent omission; a manifest
entry with no held file is an explicit gap, not a broken import. The report
enumerates both directions.

**Review coverage.** For each staged slice the report counts assertions by
application, by clause, and by source family, and separates reviewed from
unreviewed, so "remaining manual review" is a number rather than an impression.
Unsupported cases stay explicitly unresolved: they are counted as ``unsupported``,
never folded into a total that looks complete.

The private benchmark, evidence and sign-off records stay in the authorized
local environment: this module reports aggregates and identifiers only, and
never copies cited text.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.ontology.manifest import (
    MATCHED,
    MISSING,
    UNRESOLVED,
    UNSUPPORTED,
    Inventory,
    Manifest,
    scan_inventory,
)

#: The reviewed rollout stages, in the order they may be released.
STAGES: tuple[str, ...] = (
    "pilot",
    "customer_internal",
    "international",
    "supplier",
)

#: What each stage is allowed to contain, by corpus collection.
STAGE_COLLECTIONS: dict[str, frozenset[str]] = {
    "pilot": frozenset({"pilot", "coolant_hose"}),
    "customer_internal": frozenset({"customer", "internal"}),
    "international": frozenset({"international", "iso", "iec", "sae"}),
    "supplier": frozenset({"supplier"}),
}

#: ``format`` of a rollout report.
ROLLOUT_FORMAT = "racn-rollout-report/1"

#: Review states that count as decided, as opposed to outstanding.
REVIEWED_STATES = frozenset({"approved", "rejected"})


class RolloutError(ValueError):
    """A rollout report cannot be produced from the given inputs."""


@dataclass
class StageScope:
    """One reviewed slice of the corpus."""

    stage: str
    collections: frozenset[str] = frozenset()
    note: str | None = None

    @classmethod
    def for_stage(cls, stage: str) -> "StageScope":
        if stage not in STAGES:
            raise RolloutError(
                f"unknown rollout stage {stage!r}; expected one of {', '.join(STAGES)}"
            )
        return cls(stage=stage, collections=STAGE_COLLECTIONS[stage])

    def accepts(self, collection: str | None) -> bool:
        if collection is None:
            return False
        return collection.strip().lower() in self.collections


def slice_inventory(inventory: Inventory, scope: StageScope) -> Inventory:
    """The part of an inventory that belongs to one stage."""
    items = [item for item in inventory.items if scope.accepts(item.collection)]
    return Inventory(
        corpus=inventory.corpus,
        label=inventory.label,
        items=items,
        formats=inventory.formats,
    )


def held_files(
    root: Path | None, *, display_root: str | None = None
) -> list[dict[str, Any]]:
    """Every file the operator holds under an import root, with its digest.

    The digest is what makes a held file the *same* file a manifest names: a
    re-labelled copy is a different file, and a silently edited one no longer
    matches the manifest entry that claims it.
    """
    if root is None or not root.is_dir():
        return []
    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root).as_posix()
        if display_root is not None:
            relative = f"{display_root}/{relative}"
        files.append(
            {
                "path": relative,
                "size_bytes": path.stat().st_size,
                # A collection is the file's first directory, which is how the
                # import manifest groups the corpus. A file at the root has no
                # collection and cannot be attributed to a stage.
                "collection": (
                    path.relative_to(root).parts[0]
                    if len(path.relative_to(root).parts) > 1
                    else None
                ),
            }
        )
    return files


def reconcile(
    inventory: Inventory,
    held: Sequence[Mapping[str, Any]],
    *,
    undeclared: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Reconcile manifest entries against held files, in both directions.

    ``held`` is what the inventory matched; ``undeclared`` is the part of the
    held collection the manifest never names. Both are needed: a manifest that
    is internally consistent can still omit half the corpus.
    """
    counts = inventory.counts()
    matched = [item for item in inventory.items if item.outcome == MATCHED]
    unsupported = [item for item in inventory.items if item.outcome == UNSUPPORTED]
    missing = [item for item in inventory.items if item.outcome == MISSING]
    unresolved = [item for item in inventory.items if item.outcome == UNRESOLVED]
    declared_keys = {item.key for item in inventory.items}
    matched_keys = {item.key for item in matched}
    return {
        "counts": counts,
        "manifest_entries": len(inventory.items),
        "held_files": len(held),
        "matched": [
            {"key": item.key, "label": item.label, "sha256": item.sha256}
            for item in matched
        ],
        "unsupported": [
            {"key": item.key, "label": item.label, "reason": item.reason}
            for item in unsupported
        ],
        "missing": [
            {"key": item.key, "label": item.label, "reason": item.reason}
            for item in missing
        ],
        "unresolved": [
            {"key": item.key, "label": item.label, "reason": item.reason}
            for item in unresolved
        ],
        "held_not_in_manifest": sorted(
            (
                {"path": str(item.get("path") or "")}
                for item in undeclared
                if str(item.get("path") or "") not in declared_keys
            ),
            key=lambda entry: entry["path"],
        ),
        "manifest_not_held": sorted(
            (
                {
                    "key": item.key,
                    "label": item.label,
                    "outcome": item.outcome,
                    "reason": item.reason,
                }
                for item in inventory.items
                if item.key not in matched_keys
            ),
            key=lambda entry: entry["key"],
        ),
        # A stage is reconciled only when nothing about it is unexplained.
        # An unsupported file is a held item the pipeline cannot read, so it
        # blocks the stage exactly like a missing or unresolved entry: the
        # release decision needs a human to record it, not to inherit a
        # predicate that quietly calls it complete.
        "complete": not missing and not unresolved and not unsupported,
        "fully_supported": counts.get(MATCHED, 0) == len(inventory.items),
    }


def _family_of(assertion: Mapping[str, Any]) -> str:
    metadata = assertion.get("metadata") or {}
    family = (
        metadata.get("family")
        or metadata.get("source_family")
        or assertion.get("source_family")
    )
    return str(family) if family else "unclassified"


def _clause_of(assertion: Mapping[str, Any]) -> str:
    metadata = assertion.get("metadata") or {}
    position = metadata.get("position") or {}
    clause = metadata.get("clause") or position.get("clause")
    if clause:
        return str(clause)
    edition = metadata.get("edition")
    return f"{edition}" if edition else "unclassified"


def _application_of(assertion: Mapping[str, Any]) -> str:
    metadata = assertion.get("metadata") or {}
    for key in ("application", "platform", "part", "application_profile"):
        value = metadata.get(key)
        if value:
            return str(value)
    return "unclassified"


@dataclass
class Coverage:
    """Reviewed and outstanding counts for one dimension."""

    dimension: str
    total: int = 0
    reviewed: int = 0
    unreviewed: int = 0
    unsupported: int = 0
    groups: dict[str, dict[str, int]] = field(default_factory=dict)

    def add(self, key: str, state: str) -> None:
        bucket = self.groups.setdefault(
            key, {"total": 0, "reviewed": 0, "unreviewed": 0}
        )
        bucket["total"] += 1
        self.total += 1
        if state in REVIEWED_STATES:
            bucket["reviewed"] += 1
            self.reviewed += 1
        else:
            bucket["unreviewed"] += 1
            self.unreviewed += 1

    def unsupported_count(self, count: int) -> None:
        self.unsupported += count

    @property
    def reviewed_fraction(self) -> float:
        return (self.reviewed / self.total) if self.total else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "total": self.total,
            "reviewed": self.reviewed,
            "unreviewed": self.unreviewed,
            "unsupported": self.unsupported,
            "reviewed_fraction": round(self.reviewed_fraction, 4),
            "groups": dict(sorted(self.groups.items())),
        }


def review_coverage(assertions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Coverage by application, by clause, and by source family."""
    by_application = Coverage("application")
    by_clause = Coverage("clause")
    by_family = Coverage("source_family")
    by_state: dict[str, int] = {}
    for assertion in assertions:
        state = str(assertion.get("review_state") or "unreviewed")
        by_state[state] = by_state.get(state, 0) + 1
        by_application.add(_application_of(assertion), state)
        by_clause.add(_clause_of(assertion), state)
        by_family.add(_family_of(assertion), state)
    return {
        "assertions": len(assertions),
        "by_state": dict(sorted(by_state.items())),
        "by_application": by_application.as_dict(),
        "by_clause": by_clause.as_dict(),
        "by_source_family": by_family.as_dict(),
        "remaining_manual_review": by_family.unreviewed,
    }


def _blocking(
    has_content: bool,
    review_supplied: bool,
    reconciliation: Mapping[str, Any],
    coverage: Mapping[str, Any],
    unresolved_cases: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Why a stage is not ready, in the order an operator would fix it."""
    reasons: list[str] = []
    if not has_content:
        reasons.append("no_manifest_entries")
    if not review_supplied:
        reasons.append("no_review_inputs")
    counts = reconciliation.get("counts") or {}
    for outcome in ("missing", "unresolved", "unsupported"):
        if counts.get(outcome):
            reasons.append(f"{outcome}_entries")
    if not reconciliation.get("complete"):
        reasons.append("incomplete_reconciliation")
    if coverage.get("remaining_manual_review"):
        reasons.append("outstanding_review")
    if unresolved_cases:
        reasons.append("unresolved_cases")
    if reconciliation.get("held_not_in_manifest"):
        reasons.append("undeclared_held_files")
    return reasons


def stage_report(
    *,
    scope: StageScope,
    inventory: Inventory,
    assertions: Sequence[Mapping[str, Any]],
    unresolved_cases: Sequence[Mapping[str, Any]] = (),
    held: Sequence[Mapping[str, Any]] = (),
    undeclared: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Everything a release review needs to know about one staged slice."""
    staged = slice_inventory(inventory, scope)
    # A held file the manifest omits is a gap in *this* stage when it lives in
    # one of the stage's collections, so the stage sees it directly instead of
    # relying on the corpus-level list, which no stage readiness reads.
    declared = {item.key for item in inventory.items}
    stage_undeclared = [
        entry
        for entry in undeclared
        if str(entry.get("path") or "") not in declared
        and scope.accepts(str(entry.get("collection") or ""))
    ]
    reconciliation = reconcile(staged, held, undeclared=stage_undeclared)
    coverage = review_coverage(assertions)
    # An empty stage is not "ready": nothing has been rolled out, and a report
    # that called four empty stages ready would say the corpus had been
    # released when none of it had.
    has_content = reconciliation["manifest_entries"] > 0
    # A stage with content but no supplied review inputs has an *unknown* review
    # state, not a completed one: zero assertions means "nothing was reported",
    # and reading that as "nothing outstanding" would release an entirely
    # unreviewed stage.
    review_supplied = bool(assertions)
    return {
        "format": ROLLOUT_FORMAT,
        "stage": scope.stage,
        "collections": sorted(scope.collections),
        "inventory": reconciliation,
        "coverage": coverage,
        "unresolved": [
            {
                "key": str(item.get("key") or ""),
                "reason": str(item.get("reason") or ""),
            }
            for item in unresolved_cases
        ],
        "unresolved_count": len(unresolved_cases),
        "review_supplied": review_supplied,
        "release_ready": (
            has_content
            and review_supplied
            and reconciliation["complete"]
            and coverage["remaining_manual_review"] == 0
            and not unresolved_cases
            and not reconciliation["held_not_in_manifest"]
        ),
        "blocking": _blocking(
            has_content, review_supplied, reconciliation, coverage, unresolved_cases
        ),
    }


def rollout_report(
    *,
    manifest: Manifest,
    assertions_by_stage: Mapping[str, Sequence[Mapping[str, Any]]],
    root: Path | None,
    held: Sequence[Mapping[str, Any]] | None = None,
    inventory: Inventory | None = None,
    unresolved_by_stage: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """The full staged rollout: one stage report, plus the corpus total."""
    # Hashes are verified: an operator releases on this report, and a file that
    # changed after it was reviewed must not read as matched because the digest
    # was never compared. The scan is local, so the cost is a directory walk.
    inventory = inventory or scan_inventory(root, manifest, verify_hashes=True)
    undeclared = list(held) if held is not None else held_files(root)
    stages: list[dict[str, Any]] = []
    for stage in STAGES:
        scope = StageScope.for_stage(stage)
        stages.append(
            stage_report(
                scope=scope,
                inventory=inventory,
                assertions=list(assertions_by_stage.get(stage, [])),
                unresolved_cases=list((unresolved_by_stage or {}).get(stage, [])),
                held=[entry for entry in undeclared if entry.get("path")],
                undeclared=[
                    entry
                    for entry in undeclared
                    if entry.get("path") and entry.get("collection")
                ],
            )
        )
    staged_keys = {
        entry.get("key") for stage in stages for entry in stage["inventory"]["matched"]
    }
    corpus = reconcile(
        inventory,
        held=undeclared,
        undeclared=[
            entry for entry in undeclared if entry.get("path") not in staged_keys
        ],
    )
    return {
        "format": ROLLOUT_FORMAT,
        "corpus": manifest.corpus,
        "label": manifest.label,
        "stages": stages,
        "corpus_inventory": corpus,
        "next_stage": next(
            (stage["stage"] for stage in stages if not stage["release_ready"]), None
        ),
    }


def load_rollout_inputs(path: Path) -> dict[str, Any]:
    """Read the operator's local rollout inputs.

    The inputs are deliberately a plain local document: the assertions each
    stage holds, the unresolved cases, and the held files. They are produced in
    the authorized local environment and never committed.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RolloutError(f"rollout inputs cannot be read: {path}") from exc
    except ValueError as exc:
        raise RolloutError("rollout inputs are not valid JSON") from exc
    if not isinstance(data, dict):
        raise RolloutError("rollout inputs must be an object")
    return data


def render_markdown(report: Mapping[str, Any]) -> str:
    """A short human report of the staged rollout."""
    lines = [f"# Rollout: {report.get('corpus')}", ""]
    corpus = report.get("corpus_inventory") or {}
    counts = corpus.get("counts") or {}
    lines.append(
        f"Held files: {corpus.get('held_files', 0)} · manifest entries: "
        f"{corpus.get('manifest_entries', 0)} · matched {counts.get(MATCHED, 0)}, "
        f"unsupported {counts.get(UNSUPPORTED, 0)}, missing {counts.get(MISSING, 0)}, "
        f"unresolved {counts.get(UNRESOLVED, 0)}."
    )
    undeclared = corpus.get("held_not_in_manifest") or []
    lines.append(f"Held but not in the manifest: {len(undeclared)}.")
    lines.append("")
    lines.append("| Stage | Entries | Reviewed | Outstanding | Unresolved | Ready |")
    lines.append("|---|---|---|---|---|---|")
    for stage in report.get("stages") or []:
        coverage = stage.get("coverage") or {}
        lines.append(
            "| {stage} | {entries} | {reviewed} | {outstanding} | {unresolved} | {ready} |".format(
                stage=stage.get("stage"),
                entries=stage.get("inventory", {}).get("manifest_entries", 0),
                reviewed=coverage.get("by_source_family", {}).get("reviewed", 0),
                outstanding=coverage.get("remaining_manual_review", 0),
                unresolved=stage.get("unresolved_count", 0),
                ready="yes" if stage.get("release_ready") else "no",
            )
        )
    next_stage = report.get("next_stage")
    lines.append("")
    lines.append(
        "Next stage to release: "
        + (next_stage if next_stage else "none — all stages ready")
    )
    return "\n".join(lines) + "\n"
