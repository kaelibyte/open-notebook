"""Local semantic review of a staged ontology snapshot (issue #21, step 5/9).

Before a snapshot may become the corpus' active snapshot it is exported as
deterministic Turtle (:mod:`open_notebook.ontology.export`), reasoned over by
the pinned Open Ontologies tool, and adjudicated here. This module owns the
second half of that:

* it builds the batches :mod:`open_notebook.ontology.verifier` runs, with
  controlled filenames and one fresh store per batch, so the two closures are
  computed independently and on the pinned ``owl-rl`` profile;
* it parses the batch's NDJSON strictly, one record per command, and decides
  every verdict from the parsed record rather than from the process exit code:
  the pinned CLI exits zero with ``conforms: false``;
* it compares the active and candidate closures in both directions, so an
  added conclusion and a *lost* conclusion are reported separately, and a
  comparison it cannot make (a missing closure, a parse failure) is reported as
  undecidable instead of as "no change";
* it reports assertion-level consequences for the pilot: a member of the active
  snapshot that the candidate no longer governs is a removed conclusion even
  when the plan reports no new consequences;
* it applies the publication gates and computes the *binding* an approval is
  tied to: the snapshot ids, the export digests, the shapes and mapping
  versions, and the exact tool build and reasoning profile.

The binding is recomputed at the publish step and compared with what the
reviewer approved, so a changed active snapshot, a changed candidate export,
or a verifier upgraded in place invalidates an approval instead of carrying it
over. Open Notebook alone performs the transactional publish
(:mod:`open_notebook.ontology.publication`); nothing here writes to the
database.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.exceptions import ConfigurationError, InvalidInputError
from open_notebook.ontology import export as export_module
from open_notebook.ontology.config import OntologySettings, get_ontology_settings
from open_notebook.ontology.verifier import (
    VerifierCommand,
    VerifierProvenance,
    VerifierRun,
    preflight_verifier,
    run_batch,
)

#: The rule profile the review reasons under. Pinned: a closure comparison is
#: only meaningful when both runs used the same table.
PROFILE = "owl-rl"

#: ``format`` value of the review document this module produces.
REVIEW_FORMAT = "racn-semantic-review/2"

#: The files a review batch may write; a certificate directory and the two
#: closures. Nothing else leaves the scratch directory.
REVIEW_OUTPUTS: tuple[str, ...] = ("base-closure.ttl", "candidate-closure.ttl")
CERTIFICATE_NAME = "cert"
CERTIFICATE_FILES: tuple[str, ...] = (
    "cert/asserted.tsv",
    "cert/derivations.tsv",
    "cert/asserted.sha256",
    "cert/scope.tsv",
)

#: The checks a review must complete for a publication gate to pass.
REQUIRED_CHECKS: tuple[str, ...] = (
    "plan",
    "shacl",
    "base_reasoning",
    "candidate_reasoning",
    "closure_comparison",
)

#: A namespace every export is expected to speak in. A graph that shares none
#: of them (or no IRI at all) cannot be compared meaningfully across tool
#: versions, and its closure comparison is reported as undecidable.
KNOWN_NAMESPACES: tuple[str, ...] = export_module.KNOWN_NAMESPACES

#: Publication gates, in the order a reviewer reads them.
COMPARABLE_STATES = ("semantically_identical", "added_only", "removed_only", "both")

_RISK_SCORES = ("low", "medium", "high")
#: A plan risk the gate refuses outright: locked terms were removed.
_BLOCKED_RISK = "high"


class SemanticReviewError(InvalidInputError):
    """The verifier's output could not be read as a review."""


# --------------------------------------------------------------------------
# The review document


@dataclass
class SemanticReview:
    """What one semantic review of a candidate snapshot found.

    ``document`` is the stored, canonical form: it is stable across runs over
    the same inputs (no timestamps, no paths), so it can be hashed into the
    approval. The other fields are the parts the API and the publication gate
    read without re-parsing it.
    """

    document: dict[str, Any]
    findings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def binding(self) -> dict[str, Any]:
        return dict(self.document.get("binding") or {})

    @property
    def digest(self) -> str:
        from open_notebook.ontology.models import sha256_text

        return sha256_text(_canonical(self.document))

    @property
    def required_checks_passed(self) -> bool:
        checks = self.document.get("checks") or {}
        return all(
            (checks.get(key) or {}).get("passed") is True for key in REQUIRED_CHECKS
        )

    @property
    def conforms(self) -> bool:
        return (self.document.get("shacl") or {}).get("conforms") is True

    @property
    def requires_acknowledgement(self) -> bool:
        return bool(self.document.get("requires_acknowledgement"))

    @property
    def comparison(self) -> dict[str, Any]:
        return dict(self.document.get("comparison") or {})

    @property
    def plan(self) -> dict[str, Any]:
        return dict(self.document.get("plan") or {})

    def gate_problems(self) -> list[str]:
        """Every reason the review may not be approved for publication."""
        problems: list[str] = []
        if not self.required_checks_passed:
            problems.extend(
                f"required_check_incomplete:{key}"
                for key in REQUIRED_CHECKS
                if (self.document.get("checks") or {}).get(key, {}).get("passed")
                is not True
            )
        if not self.conforms:
            problems.append("shacl_not_conformant")
        comparison = self.comparison
        if comparison.get("comparable") is not True:
            problems.append("closure_comparison_undecidable")
        removed = comparison.get("removed_conclusions") or []
        if removed:
            problems.append("removed_conclusions")
        if any(item.get("locked") for item in self.plan.get("removed_terms") or []):
            problems.append("locked_terms_removed")
        return problems

    def as_document(self) -> dict[str, Any]:
        return dict(self.document)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


# --------------------------------------------------------------------------
# The export the review consumes


@dataclass(frozen=True)
class ReviewInputs:
    """Everything the review binds to, read from the two snapshots.

    ``active`` is ``None`` when the corpus has no active snapshot yet: the
    candidate is then reviewed against an empty baseline.
    """

    candidate_snapshot: str
    active_snapshot: str | None
    candidate_export: export_module.SnapshotExport
    active_export: export_module.SnapshotExport | None
    scope: tuple[str, ...]
    scope_sha256: str
    active_record_digest: str | None
    candidate_record_digest: str

    def files(self) -> dict[str, bytes]:
        """The documents the verifier reads, under controlled names.

        The baseline's own ontology axioms are its own file: reasoning the
        active snapshot under the *candidate's* axioms would report the
        candidate's TBox change in both closures and hide it from the
        comparison.
        """
        active_export = self.active_export
        return {
            "candidate.ttl": self.candidate_export.candidate.encode("utf-8"),
            "shapes.ttl": self.candidate_export.shapes.encode("utf-8"),
            "schema.ttl": self.candidate_export.schema.encode("utf-8"),
            "base.ttl": self.base_bytes(),
            "active-schema.ttl": (
                active_export.schema.encode("utf-8") if active_export else b""
            ),
        }

    def base_bytes(self) -> bytes:
        active = self.active_export.candidate if self.active_export else ""
        return active.encode("utf-8")

    def digests(self) -> dict[str, Any]:
        return {
            "active_snapshot": self.active_snapshot,
            "active_snapshot_digest": self.active_record_digest,
            "candidate_snapshot": self.candidate_snapshot,
            "candidate_snapshot_digest": self.candidate_record_digest,
            "candidate_documents": dict(self.candidate_export.digests),
            "active_documents": (
                dict(self.active_export.digests) if self.active_export else None
            ),
        }

    def as_binding_inputs(self) -> dict[str, Any]:
        # Every document the export produces, including the schema axioms the
        # candidate export adds. ``schema.ttl`` is a digest like the others.
        candidate_documents = dict(self.candidate_export.digests)
        active_export = self.active_export
        active_documents = dict(active_export.digests) if active_export else None
        return {
            "active_snapshot": self.active_snapshot,
            "candidate_snapshot": self.candidate_snapshot,
            "candidate_documents": candidate_documents,
            "active_documents": active_documents,
            "active_record_digest": self.active_record_digest,
            "candidate_record_digest": self.candidate_record_digest,
            "scope": list(self.scope),
            "scope_sha256": self.scope_sha256,
            "shapes_version": self.candidate_export.manifest_data.get("shapes_version"),
            "mapping_version": self.candidate_export.manifest_data.get(
                "mapping_version"
            ),
        }


# --------------------------------------------------------------------------
# Batch construction


def review_commands() -> list[VerifierCommand]:
    """The four pinned batches, each in its own store.

    They run as one verifier invocation (one scratch directory, one process
    option set) but as four independent batches, because a plan needs the
    active store untouched and a SHACL run must not reason. The shared verifier
    already gives every invocation a fresh store; the file names are fixed here
    so no record or claim text ever reaches a command line. The two reasoning
    batches load their own snapshot's axioms: ``base.ttl`` with
    ``active-schema.ttl``, ``candidate.ttl`` with ``schema.ttl``.
    """
    return [
        VerifierCommand("load", ("base.ttl",)),
        VerifierCommand("plan", ("candidate.ttl",)),
        VerifierCommand("load", ("candidate.ttl",)),
        VerifierCommand("shacl", ("shapes.ttl",)),
        VerifierCommand("load", ("base.ttl", "active-schema.ttl")),
        VerifierCommand("reason", ("--profile", PROFILE)),
        VerifierCommand("save", ("base-closure.ttl",)),
        VerifierCommand("load", ("candidate.ttl", "schema.ttl")),
        VerifierCommand(
            "reason", ("--profile", PROFILE, "--certificate", CERTIFICATE_NAME)
        ),
        VerifierCommand("save", ("candidate-closure.ttl",)),
    ]


#: Where each command sits in :func:`review_commands`.
_PLAN, _SHACL, _BASE_REASON, _BASE_SAVE, _CANDIDATE_REASON, _CANDIDATE_SAVE = (
    1,
    3,
    5,
    6,
    8,
    9,
)


def _fail(reason: str, detail: str | None = None) -> dict[str, Any]:
    failure: dict[str, Any] = {"passed": False, "reason": reason}
    if detail:
        failure["detail"] = _short(detail)
    return failure


def _short(text: str, limit: int = 500) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _record(run: VerifierRun, index: int) -> dict[str, Any] | None:
    """The parsed result of one command, when the batch got that far."""
    if index >= len(run.records):
        return None
    result = run.records[index].get("result")
    return result if isinstance(result, dict) else None


def _command_name(run: VerifierRun, index: int) -> str:
    if index >= len(run.records):
        return ""
    return str(run.records[index].get("command") or "")


# --------------------------------------------------------------------------
# Parsing one run


def _plan_report(result: Mapping[str, Any]) -> dict[str, Any]:
    risk = result.get("risk_score")
    conservativity = result.get("conservativity")
    if not isinstance(conservativity, dict):
        conservativity = {"ran": False, "skipped": "the plan reported no block"}
    conservativity = {
        "ran": conservativity.get("ran") is True,
        "verdict": conservativity.get("conservativity_verdict"),
        "conservative": conservativity.get("conservative_under_rule_table"),
        "rule_table": conservativity.get("rule_table"),
        "skipped": conservativity.get("skipped"),
        "new_consequences_total": conservativity.get("new_consequences_total"),
    }
    lock_reason: dict[str, str | None] = {}
    locked: list[dict[str, Any]] = []
    removed_terms = [
        *(str(item) for item in result.get("removed_classes") or []),
        *(str(item) for item in result.get("removed_properties") or []),
    ]
    for violation in result.get("locked_violations") or []:
        if isinstance(violation, dict) and violation.get("iri"):
            lock_reason[str(violation["iri"])] = violation.get("reason")
    for iri in removed_terms:
        locked.append(
            {"iri": iri, "locked": iri in lock_reason, "reason": lock_reason.get(iri)}
        )
    return {
        "risk_score": risk if risk in _RISK_SCORES else None,
        "triple_delta": result.get("triple_delta") or {},
        "blast_radius": result.get("blast_radius") or {},
        "removed_terms": locked,
        "added_classes": len(result.get("added_classes") or []),
        "added_properties": len(result.get("added_properties") or []),
        "added_individuals": len(result.get("added_individuals") or []),
        "removed_classes": len(result.get("removed_classes") or []),
        "removed_properties": len(result.get("removed_properties") or []),
        "removed_individuals": len(result.get("removed_individuals") or []),
        "conservativity": conservativity,
    }


def _shacl_report(result: Mapping[str, Any]) -> dict[str, Any]:
    violations = result.get("violations")
    skipped = result.get("skipped_constraints")
    return {
        # ``True`` only on a literal true: the pinned validator answers
        # ``null`` when a constraint it cannot evaluate suppresses the verdict.
        "conforms": True if result.get("conforms") is True else False,
        "undetermined": result.get("conforms") is None,
        "violation_count": int(result.get("violation_count") or 0),
        "violations": [
            dict(item) for item in violations or [] if isinstance(item, dict)
        ][:50],
        "skipped_constraints": [
            dict(item) for item in skipped or [] if isinstance(item, dict)
        ][:50],
    }


def _reasoning_report(result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "fixpoint_reached": result.get("fixpoint_reached") is True,
        "inferred_count": int(result.get("inferred_count") or 0),
        "initial_triples": result.get("initial_triples"),
        "final_triples": result.get("final_triples"),
        "profile_used": result.get("profile_used"),
    }


def _save_report(run: VerifierRun, index: int, relative: str) -> dict[str, Any]:
    """A persisted closure, read back from the run's own scratch directory."""
    result = _record(run, index)
    if result is None:
        return _fail("save_not_reported")
    if result.get("ok") is not True:
        return _fail("save_failed", str(result.get("error")))
    path = run.scratch_path / relative
    try:
        content = path.read_text(encoding="utf-8", errors="strict")
    except OSError:
        return _fail("closure_missing", relative)
    return {"passed": True, "content": content}


#: RDF collections and RDF-star nodes do not survive a text set difference
#: meaningfully, so a closure holding one is compared as undecidable rather
#: than with half its triples silently dropped.
_BNODE_PREFIXES = ("_:", "<<", "[]")


@dataclass(frozen=True)
class ClosureTriples:
    triples: frozenset[tuple[str, str, str]]
    undecidable: str | None = None


def parse_closure(content: str) -> ClosureTriples:
    """Parse a saved closure into compared triples.

    The document must be N-Triples, which is the subset the comparison is
    well-defined on: three terms and a dot, one statement per line, no
    prefixes. Any other Turtle construct (a prefix block, a blank node, a
    collection) makes the comparison undecidable rather than dropping the
    lines it cannot read: a lost conclusion hidden behind an unparsed line is
    exactly the failure this comparison exists to prevent.
    """
    triples: set[tuple[str, str, str]] = set()
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if (
            line.startswith("@")
            or line.startswith("PREFIX")
            or line.startswith("prefix")
        ):
            return ClosureTriples(frozenset(), "not_ntriples")
        if not line.endswith(" ."):
            return ClosureTriples(frozenset(), "unparseable_statement")
        terms = _split_terms(line[:-2].strip())
        if terms is None or len(terms) != 3:
            return ClosureTriples(frozenset(), "unparseable_statement")
        for term in terms:
            if term.startswith(_BNODE_PREFIXES):
                return ClosureTriples(frozenset(), "blank_nodes_or_collections")
        triples.add((terms[0], terms[1], terms[2]))
    return ClosureTriples(frozenset(triples))


def _literal_end(body: str, start: int) -> int | None:
    """The index just past the literal beginning at ``start``, or ``None``."""
    index = start + 1
    while index < len(body):
        if body[index] == "\\":
            index += 2
            continue
        if body[index] == '"':
            index += 1
            # A language tag or datatype belongs to the literal term.
            while index < len(body) and not body[index].isspace():
                index += 1
            return index
        index += 1
    return None


def _split_terms(body: str) -> list[str] | None:
    """Split one N-Triples statement body into its three terms."""
    terms: list[str] = []
    index = 0
    while index < len(body):
        if body[index].isspace():
            index += 1
            continue
        if body[index] == '"':
            end = _literal_end(body, index)
            if end is None:
                return None
            terms.append(body[index:end])
            index = end
            continue
        if body[index] == "<":
            end = body.find(">", index)
            if end < 0:
                return None
            terms.append(body[index : end + 1])
            index = end + 1
            continue
        end = index
        while end < len(body) and not body[end].isspace():
            end += 1
        terms.append(body[index:end])
        index = end
    return terms


def _render(triple: Sequence[str]) -> str:
    return f"{triple[0]} {triple[1]} {triple[2]}"


def _shares_known_namespace(triples: Iterable[Sequence[str]]) -> bool:
    for triple in triples:
        for term in triple:
            if term.startswith("<") and term[1:].startswith(KNOWN_NAMESPACES):
                return True
    return False


def _triple_sort_key(triple: Sequence[str]) -> tuple[str, str, str]:
    return (str(triple[0]), str(triple[1]), str(triple[2]))


def compare_closures(
    active: ClosureTriples, candidate: ClosureTriples
) -> dict[str, Any]:
    """Compare the two closures in both directions.

    ``added`` and ``removed`` describe the *closure*: conclusions the candidate
    reaches that the active one does not, and conclusions the active one
    reached that the candidate does not. A lost conclusion is reported even
    when the plan reports zero new consequences, which is why this comparison
    exists next to the plan.
    """
    if active.undecidable or candidate.undecidable:
        return {
            "comparable": False,
            "reason": active.undecidable or candidate.undecidable,
            "state": "undecidable",
            "added": [],
            "added_count": 0,
            "removed": [],
            "removed_count": 0,
        }
    if not (
        _shares_known_namespace(active.triples)
        or _shares_known_namespace(candidate.triples)
    ):
        return {
            "comparable": False,
            "reason": "unknown_vocabulary",
            "state": "undecidable",
            "added": [],
            "added_count": 0,
            "removed": [],
            "removed_count": 0,
        }
    added = sorted(candidate.triples - active.triples, key=_triple_sort_key)
    removed = sorted(active.triples - candidate.triples, key=_triple_sort_key)
    if added and removed:
        state = "both"
    elif added:
        state = "added_only"
    elif removed:
        state = "removed_only"
    else:
        state = "semantically_identical"
    return {
        "comparable": True,
        "reason": None,
        "state": state,
        "added": [_render(item) for item in added],
        "added_count": len(added),
        "removed": [_render(item) for item in removed],
        "removed_count": len(removed),
    }


@dataclass
class AssertionIdentity:
    """The conclusions one snapshot draws, for the assertion-level comparison.

    Two separate sets are kept because they answer different questions:

    * ``revisions`` maps an assertion's content key to the set of revision
      content keys that revise it. A revision that disappears while its
      assertion keeps another revision is a *changed claim*, not a lost one.
    * ``assertions`` maps an assertion's content key to its ``subject``.
      Assertion keys are content-addressed (the claim text), so changed wording
      produces a new key; comparing assertion keys alone would report every
      rewording as a lost requirement.
    """

    revisions: dict[str, set[str]]
    subjects: dict[str, str]
    #: Revision key -> the claim group (subject and predicate) its assertion
    #: states. A revision key is content-addressed, so changed content makes a
    #: new key; the group is what says two revisions, under different assertion
    #: keys, are the same requirement.
    revision_groups: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_records(
        cls,
        assertions: Sequence[Mapping[str, Any]],
        revisions: Sequence[Mapping[str, Any]],
    ) -> "AssertionIdentity":
        identity = cls({}, {}, {})
        claim_groups: dict[str, str] = {}
        for record in assertions:
            key = str(record.get("key") or record.get("id") or "")
            if key:
                identity.subjects[key] = str(record.get("subject") or "")
                claim_groups[key] = "|".join(
                    (
                        str(record.get("subject") or ""),
                        str(record.get("predicate") or ""),
                    )
                )
        for record in revisions:
            assertion = str(record.get("assertion") or "")
            if not assertion:
                continue
            revision = str(record.get("key") or record.get("id") or assertion)
            identity.subjects.setdefault(assertion, "")
            if assertion in claim_groups:
                identity.revision_groups[revision] = claim_groups[assertion]
            identity.revisions.setdefault(assertion, set()).add(revision)
        return identity

    def group_of_revision(self, revision: str) -> str | None:
        """The claim group a revision states, or ``None`` when unknown.

        ``None`` is not "unknown claim": it means this snapshot could not say
        which requirement the revision belongs to, and a comparison that
        cannot say does not report the revision as unchanged.
        """
        return self.revision_groups.get(revision)

    def group_of(self, assertion: str) -> str:
        """The claim group of an assertion, from any revision that states it."""
        for revision in self.revisions.get(assertion, ()):
            group = self.revision_groups.get(revision)
            if group:
                return group
        return self.subjects.get(assertion) or assertion

    def lost_assertions(self, other: "AssertionIdentity") -> list[str]:
        """Assertions this snapshot governs that ``other`` does not.

        An assertion is lost when its key is absent from ``other``. A claim
        key is content-addressed, so a reworded requirement also gets a new
        key; it is reported as a lost assertion *and* as a changed claim, so a
        reviewer sees the change and a lost requirement cannot hide behind the
        comparison that recognises rewording.
        """
        return [key for key in sorted(self.revisions) if key not in other.revisions]

    def lost_revisions(self, other: "AssertionIdentity") -> list[str]:
        """Revision content keys this snapshot holds that ``other`` does not.

        A revision is lost when its assertion survives in ``other`` but none of
        that assertion's revisions there match it (or this snapshot has no
        revision for the assertion at all).
        """
        lost: list[str] = []
        for assertion, revisions in sorted(self.revisions.items()):
            other_revisions = other.revisions.get(assertion)
            if not other_revisions:
                continue
            if not revisions & other_revisions:
                lost.extend(sorted(revisions - other_revisions))
        return lost

    def added_assertions(self, other: "AssertionIdentity") -> list[str]:
        return [key for key in sorted(other.revisions) if key not in self.revisions]

    def changed_groups(self, other: "AssertionIdentity") -> list[str]:
        """Claim groups both snapshots govern whose revision content differs."""
        return sorted({group for group, _ in self._changed(other)})

    def changed_revisions(self, other: "AssertionIdentity") -> list[str]:
        """Revision keys this snapshot holds whose claim ``other`` revised."""
        return sorted({revision for _, revision in self._changed(other)})

    def _changed(self, other: "AssertionIdentity") -> list[tuple[str, str]]:
        theirs: dict[str, set[str]] = {}
        for key, revisions in other.revisions.items():
            group = other.group_of(key)
            if group:
                theirs.setdefault(group, set()).update(revisions)
        changed: list[tuple[str, str]] = []
        for key, revisions in self.revisions.items():
            group = self.group_of(key)
            if not group or group not in theirs:
                continue
            # Every revision of the claim that the other snapshot no longer
            # holds is a revision this snapshot reached and that one did not;
            # a revision both hold was not revised.
            differing = revisions - theirs[group]
            changed.extend((group, revision) for revision in sorted(differing))
        return changed


def compare_assertions(
    active: AssertionIdentity,
    candidate: AssertionIdentity,
    *,
    active_snapshot: str | None,
    candidate_snapshot: str,
) -> dict[str, Any]:
    """What the candidate stops (or starts) asserting, assertion by assertion.

    A claim's revision carries its semantic identity, so a revision only the
    active snapshot holds is a conclusion the candidate no longer reaches, and
    an assertion only the active snapshot governs is a requirement the
    candidate dropped. Both are reported; a reworded claim is neither.
    """
    removed = active.lost_assertions(candidate)
    removed_revisions = active.lost_revisions(candidate)
    added = candidate.added_assertions(active)
    added_revisions = candidate.lost_revisions(active)
    return {
        "active_snapshot": active_snapshot,
        "candidate_snapshot": candidate_snapshot,
        "active_assertions": len(active.revisions),
        "candidate_assertions": len(candidate.revisions),
        "removed": removed,
        "removed_count": len(removed),
        "added": added,
        "added_count": len(added),
        "changed": active.changed_groups(candidate),
        "changed_count": len(active.changed_groups(candidate)),
        "changed_revisions": active.changed_revisions(candidate),
        "changed_revision_count": len(active.changed_revisions(candidate)),
        "removed_revisions": removed_revisions,
        "removed_revision_count": len(removed_revisions),
        "added_revisions": added_revisions,
        "added_revision_count": len(added_revisions),
    }


def _checks(
    run: VerifierRun,
    *,
    plan_report: dict[str, Any] | None,
    shacl_report: dict[str, Any] | None,
    base_reasoning: dict[str, Any] | None,
    candidate_reasoning: dict[str, Any] | None,
    comparison: dict[str, Any],
    assertions: dict[str, Any],
    certificate: dict[str, Any],
) -> dict[str, Any]:
    checks: dict[str, Any] = {}

    if plan_report is None:
        checks["plan"] = _fail("plan_not_reported", _last_error(run, _PLAN))
    elif plan_report.get("risk_score") is None:
        checks["plan"] = _fail("plan_risk_missing")
    else:
        checks["plan"] = {"passed": True}

    if shacl_report is None:
        checks["shacl"] = _fail("shacl_not_reported", _last_error(run, _SHACL))
    elif shacl_report["conforms"]:
        checks["shacl"] = {"passed": True}
    elif shacl_report.get("undetermined"):
        checks["shacl"] = _fail("shacl_undetermined")
    else:
        checks["shacl"] = _fail(
            "shacl_violated", f"{shacl_report.get('violation_count')} violation(s)"
        )

    for name, index, report in (
        ("base_reasoning", _BASE_REASON, base_reasoning),
        ("candidate_reasoning", _CANDIDATE_REASON, candidate_reasoning),
    ):
        if report is None:
            checks[name] = _fail(f"{name}_not_reported", _last_error(run, index))
        elif not report.get("fixpoint_reached"):
            checks[name] = _fail(f"{name}_no_fixpoint")
        elif report.get("profile_used") not in (None, PROFILE):
            checks[name] = _fail(f"{name}_profile_mismatch")
        else:
            checks[name] = {"passed": True}

    if not comparison.get("comparable"):
        checks["closure_comparison"] = _fail(
            "closure_comparison_undecidable", str(comparison.get("reason") or "")
        )
    else:
        checks["closure_comparison"] = {"passed": True}

    # The certificate is a supported inference's proof; it is required for a
    # candidate that derives anything and reported as unsupported otherwise.
    if certificate.get("status") == "emitted":
        checks["certificate"] = {"passed": True}
    elif certificate.get("status") == "unsupported":
        checks["certificate"] = _fail(
            "certificate_unsupported", str(certificate.get("reason"))
        )
    else:
        checks["certificate"] = {"passed": True}

    if assertions.get("removed_count"):
        checks["assertions"] = _fail(
            "assertions_removed", f"{assertions['removed_count']} assertion(s)"
        )
    else:
        checks["assertions"] = {"passed": True}
    return checks


def _last_error(run: VerifierRun, index: int) -> str:
    name = _command_name(run, index)
    record = _record(run, index)
    if record is not None and record.get("error"):
        return str(record["error"])
    if not name:
        return f"the batch stopped before '{review_commands()[index].command}'"
    return run.stderr.strip()[-500:] or ""


def _certificate_report(run: VerifierRun) -> dict[str, Any]:
    """Whether the pinned tool wrote a derivation certificate, and its files."""
    result = _record(run, _CANDIDATE_REASON) or {}
    certificate = result.get("certificate")
    inferred = int(result.get("inferred_count") or 0)
    if not isinstance(certificate, dict):
        return {
            "status": "unsupported",
            "reason": "the run emitted no certificate block",
            "inferred_count": inferred,
        }
    files = []
    for name in CERTIFICATE_FILES:
        path = run.scratch_path / name
        try:
            files.append({"name": name, "size": path.stat().st_size})
        except OSError:
            return {
                "status": "unsupported",
                "reason": "the certificate is incomplete",
                "inferred_count": inferred,
            }
    return {
        "status": "emitted",
        "format": certificate.get("format"),
        "profile": result.get("profile_used") or PROFILE,
        "asserted": certificate.get("asserted"),
        "derivations": certificate.get("derivations"),
        "by_rule": certificate.get("by_rule") or {},
        "files": files,
        # `oo-cert` is not available in this deployment yet; the certificate is
        # retained and an external checker verifies it (see #25).
        "checker": None,
        "inferred_count": inferred,
    }


def review_binding(
    inputs: ReviewInputs,
    *,
    tool_version: str | None,
    tool_sha256: str | None,
    profile: str,
) -> dict[str, Any]:
    bound = inputs.as_binding_inputs()
    bound.update(
        {
            "format": "racn-review-binding/1",
            "profile": profile,
            "tool_version": tool_version,
            "tool_sha256": tool_sha256,
        }
    )
    return bound


def binding_identity(binding: Mapping[str, Any]) -> dict[str, Any]:
    """The fields an approval is actually tied to.

    Bookkeeping that does not change what was reviewed (when it ran, which
    scratch directory it used) is not part of the identity. Everything that
    could change the conclusions, the evidence, or the rule table is.
    """
    fields = (
        "active_snapshot",
        "candidate_snapshot",
        "active_documents",
        "candidate_documents",
        "active_record_digest",
        "candidate_record_digest",
        "scope",
        "scope_sha256",
        "shapes_version",
        "mapping_version",
        "profile",
        "tool_sha256",
    )
    return {name: binding.get(name) for name in fields}


def binding_digest(binding: Mapping[str, Any]) -> str:
    from open_notebook.ontology.models import sha256_text

    return sha256_text(_canonical(binding_identity(binding)))


# --------------------------------------------------------------------------
# Running a review


def unavailable_review(
    inputs: ReviewInputs,
    reason: str,
    *,
    tool_version: str | None = None,
    tool_sha256: str | None = None,
) -> SemanticReview:
    """A review that could not run, with the prior snapshot staying active."""
    comparison = {
        "comparable": False,
        "reason": reason,
        "state": "undecidable",
        "added": [],
        "added_count": 0,
        "removed": [],
        "removed_count": 0,
    }
    document = {
        "format": REVIEW_FORMAT,
        "profile": PROFILE,
        "verifier_available": False,
        "checks": {
            key: _fail("verifier_unavailable", reason) for key in REQUIRED_CHECKS
        }
        | {"certificate": _fail("verifier_unavailable", reason)},
        "plan": {},
        "shacl": {},
        "closure": {},
        "comparison": comparison,
        "assertions": {},
        "certificate": {"status": "unsupported", "reason": reason},
        "binding": review_binding(
            inputs,
            tool_version=tool_version,
            tool_sha256=tool_sha256,
            profile=PROFILE,
        ),
        "requires_acknowledgement": True,
        "acknowledgement_reasons": ["semantic_review_unavailable"],
        "gate_problems": [
            f"required_check_incomplete:{key}" for key in REQUIRED_CHECKS
        ],
    }
    return SemanticReview(
        document=document,
        findings=[{"kind": "semantic_review_unavailable", "detail": _short(reason)}],
    )


def run_review(
    inputs: ReviewInputs,
    *,
    active_identities: AssertionIdentity,
    candidate_identities: AssertionIdentity,
    settings: OntologySettings | None = None,
    retain: bool = True,
) -> tuple[SemanticReview, VerifierRun]:
    """Run the pinned verifier over ``inputs`` and adjudicate its report.

    The caller owns ``run``: it must close it (or retain its artifacts) after
    the review has been stored. A verifier that is not configured or does not
    preflight raises :class:`ConfigurationError`; a verifier that runs but
    cannot produce a usable report returns a review whose required checks are
    incomplete, so the caller can store the finding without publishing.
    """
    commands = review_commands()
    provenance = VerifierProvenance(
        input_snapshot_ids=tuple(
            item for item in (inputs.active_snapshot, inputs.candidate_snapshot) if item
        ),
        input_export_digests={
            **dict(inputs.candidate_export.digests),
            **(
                {
                    "active-" + name: digest
                    for name, digest in inputs.active_export.digests.items()
                }
                if inputs.active_export
                else {}
            ),
        },
        shapes_version=inputs.candidate_export.manifest_data.get("shapes_version"),
        mapping_version=inputs.candidate_export.manifest_data.get("mapping_version"),
    )
    files = dict(inputs.files())
    files["base.ttl"] = inputs.base_bytes()
    run = run_batch(
        commands,
        settings,
        retain=retain,
        input_files=files,
        provenance=provenance,
    )

    plan_record = _record(run, _PLAN)
    shacl_record = _record(run, _SHACL)
    base_record = _record(run, _BASE_REASON)
    candidate_record = _record(run, _CANDIDATE_REASON)
    plan_report = (
        _plan_report(plan_record)
        if plan_record is not None and not plan_record.get("error")
        else None
    )
    shacl_report = (
        _shacl_report(shacl_record)
        if shacl_record is not None and not shacl_record.get("error")
        else None
    )
    base_reasoning = (
        _reasoning_report(base_record)
        if base_record is not None and not base_record.get("error")
        else None
    )
    candidate_reasoning = (
        _reasoning_report(candidate_record)
        if candidate_record is not None and not candidate_record.get("error")
        else None
    )
    base_closure = _save_report(run, _BASE_SAVE, REVIEW_OUTPUTS[0])
    candidate_closure = _save_report(run, _CANDIDATE_SAVE, REVIEW_OUTPUTS[1])
    if base_closure.get("passed") and candidate_closure.get("passed"):
        comparison = compare_closures(
            parse_closure(base_closure["content"]),
            parse_closure(candidate_closure["content"]),
        )
    else:
        comparison = {
            "comparable": False,
            "reason": "closure_not_saved",
            "state": "undecidable",
            "added": [],
            "added_count": 0,
            "removed": [],
            "removed_count": 0,
        }
    assertions = compare_assertions(
        active_identities,
        candidate_identities,
        active_snapshot=inputs.active_snapshot,
        candidate_snapshot=inputs.candidate_snapshot,
    )
    certificate = _certificate_report(run)
    checks = _checks(
        run,
        plan_report=plan_report,
        shacl_report=shacl_report,
        base_reasoning=base_reasoning,
        candidate_reasoning=candidate_reasoning,
        comparison=comparison,
        assertions=assertions,
        certificate=certificate,
    )
    requires_acknowledgement = _requires_acknowledgement(
        comparison, assertions, plan_report, shacl_report, checks
    )
    review = SemanticReview(document={})
    review.document = {
        "format": REVIEW_FORMAT,
        "profile": PROFILE,
        "verifier_available": True,
        "tool_version": run.tool_version,
        "tool_sha256": run.tool_sha256,
        "checks": checks,
        "plan": plan_report or {},
        "shacl": shacl_report or {},
        "closure": {
            "base": {
                "passed": base_closure.get("passed"),
                "triples": (
                    len(parse_closure(base_closure["content"]).triples)
                    if base_closure.get("passed")
                    else None
                ),
            },
            "candidate": {
                "passed": candidate_closure.get("passed"),
                "triples": (
                    len(parse_closure(candidate_closure["content"]).triples)
                    if candidate_closure.get("passed")
                    else None
                ),
            },
        },
        "comparison": comparison,
        "assertions": assertions,
        "certificate": certificate,
        "binding": review_binding(
            inputs,
            tool_version=run.tool_version,
            tool_sha256=run.tool_sha256,
            profile=run.profile or PROFILE,
        ),
        "requires_acknowledgement": requires_acknowledgement,
        "acknowledgement_reasons": _acknowledgement_reasons(
            comparison, assertions, plan_report, checks
        ),
    }
    review.findings = _findings(review)
    review.document["gate_problems"] = review.gate_problems()
    return review, run


def _requires_acknowledgement(
    comparison: Mapping[str, Any],
    assertions: Mapping[str, Any],
    plan: Mapping[str, Any] | None,
    shacl: Mapping[str, Any] | None,
    checks: Mapping[str, Any],
) -> bool:
    """Whether a reviewer must acknowledge what this candidate changes.

    A candidate that changes any conclusion, drops an assertion, or reports a
    non-low plan risk is never promoted by silence. An unchanged candidate
    still needs an acknowledgement when it is the corpus' first snapshot, so
    every corpus names the person who approved its baseline.
    """
    return bool(_acknowledgement_reasons(comparison, assertions, plan, checks))


def _acknowledgement_reasons(
    comparison: Mapping[str, Any],
    assertions: Mapping[str, Any],
    plan: Mapping[str, Any] | None,
    checks: Mapping[str, Any],
) -> list[str]:
    reasons: list[str] = []
    if comparison.get("added_count"):
        reasons.append("added_conclusions")
    if comparison.get("removed_count"):
        reasons.append("removed_conclusions")
    if assertions.get("removed_count"):
        reasons.append("assertions_removed")
    if assertions.get("added_count"):
        reasons.append("assertions_added")
    risk = (plan or {}).get("risk_score")
    if risk in ("medium", "high"):
        reasons.append(f"plan_risk_{risk}")
    if not comparison.get("comparable"):
        reasons.append("semantic_comparison_undecidable")
    return reasons


def _findings(review: SemanticReview) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    checks = review.document.get("checks") or {}
    for key, check in checks.items():
        if check.get("passed") is not True:
            findings.append(
                {
                    "kind": "incomplete_check",
                    "check": key,
                    "reason": check.get("reason"),
                    "skipped_or_failed": True,
                }
            )
    comparison = review.comparison
    for triple in comparison.get("removed") or []:
        findings.append({"kind": "removed_conclusion", "triple": triple})
    for triple in comparison.get("added") or []:
        findings.append({"kind": "added_conclusion", "triple": triple})
    for assertion in review.document.get("assertions", {}).get("removed") or []:
        findings.append({"kind": "removed_assertion", "assertion": assertion})
    certificate = review.document.get("certificate") or {}
    if certificate.get("status") == "unsupported":
        findings.append(
            {
                "kind": "certificate_unsupported",
                "detail": certificate.get("reason"),
            }
        )
    return findings


# --------------------------------------------------------------------------
# Binding checks


def binding_mismatches(
    approved: Mapping[str, Any], current: Mapping[str, Any]
) -> list[str]:
    """The binding fields that moved between approval and publication."""
    before = binding_identity(approved)
    after = binding_identity(current)
    return sorted(name for name in before if before[name] != after.get(name))


def check_acknowledgement(
    document: Mapping[str, Any], acknowledgement: Mapping[str, Any] | None
) -> None:
    """Raise unless the reviewer acknowledged every change the review found."""
    if not document.get("requires_acknowledgement"):
        return
    if not isinstance(acknowledgement, Mapping):
        raise InvalidInputError(
            "this review requires an explicit acknowledgement of its semantic changes"
        )
    reported = acknowledgement.get("reported") is True
    loss = acknowledgement.get("loss") is True
    comparison = document.get("comparison") or {}
    assertions = document.get("assertions") or {}
    if comparison.get("added_count") and not reported:
        raise InvalidInputError(
            "added conclusions must be acknowledged before approval"
        )
    if (
        comparison.get("removed_count") or assertions.get("removed_count")
    ) and not loss:
        raise InvalidInputError("lost conclusions must be acknowledged before approval")


def require_tool_available(settings: OntologySettings | None = None) -> Any:
    """Preflight the pinned verifier, or explain why the review cannot run."""
    try:
        return preflight_verifier(settings)
    except ConfigurationError as exc:
        raise ConfigurationError(
            "The semantic review cannot run: the pinned Open Ontologies verifier "
            f"is unavailable ({exc})"
        ) from exc


__all__ = [
    "get_ontology_settings",
    "CERTIFICATE_FILES",
    "ClosureTriples",
    "PROFILE",
    "REQUIRED_CHECKS",
    "REVIEW_FORMAT",
    "REVIEW_OUTPUTS",
    "ReviewInputs",
    "SemanticReview",
    "SemanticReviewError",
    "AssertionIdentity",
    "compare_assertions",
    "binding_digest",
    "binding_identity",
    "binding_mismatches",
    "check_acknowledgement",
    "compare_closures",
    "parse_closure",
    "require_tool_available",
    "review_binding",
    "review_commands",
    "run_review",
    "unavailable_review",
]
