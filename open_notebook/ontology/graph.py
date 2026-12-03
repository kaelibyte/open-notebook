"""The corpus as one scoped graph, for the Graph workbench (issue #40).

The module answers three read-only questions about a corpus a reader's
notebooks reach:

* :func:`graph` projects the pinned published snapshot as nodes and edges:
  requirements, the specifications that state them, the methods that verify
  them, the parts, materials and properties they concern, the references
  between specifications and the TBox the corpus asserts. This is the
  workbench's working projection.
* :func:`applicability_view` re-keys one *recorded* matrix by assertion, so
  the workbench paints what was decided and when, never a second evaluation.
* :func:`lineage` replays a snapshot's publication chain and diffs consecutive
  snapshots assertion by assertion.

The rules the projection keeps, and why:

* **Scope on every call.** Every read goes through
  :func:`repository.read_snapshot_items`, which applies
  :func:`repository.resolve_scope` first. A corpus whose notebooks reach no
  live binding is refused, never drawn empty, because an empty graph would
  present "I cannot see it" as "it is not there".
* **Only what was asserted.** An edge exists because a claim identifier, a
  reference row or an axiom says so. The dotted ``asExtracted`` edge is the
  one exception, and it is drawn as extracted — dotted, labelled and counted
  apart — so a reader can tell the corpus' own vocabulary from a raw statement
  an extractor wrote.
* **Only a governing revision promotes.** ``verifiedBy``,
  ``appliesToComponent``, ``appliesToMaterial`` and ``constrainsProperty``
  come from the revision that governs: the highest approved revision, or, when
  none is approved, the highest one that is not superseded. A superseded
  revision contributes nothing, and a statement or revision nobody approved is
  drawn as a candidate and never reads as approved.
* **The TBox stays apart.** Axioms appear only in ``mode=schema``, and only as
  asserted ``subClassOf`` edges: no transitive edge is inferred, because a
  picture that showed a conclusion as an assertion would contradict the export
  and the review.
* **Nothing is truncated silently.** Nodes and edges are sorted by id, so the
  same request returns the same bytes; bounding keeps the highest-degree nodes
  and reports what it dropped by kind.
* **No source text.** A node or edge carries identifiers, designations,
  locators and digests — never a cited passage.

The module writes nothing and defines no table: the graph is a pure read, so
it inherits review, supersession and the live binding without a new lifecycle
(ADR-0XX-ontology-graph-workbench).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError, NotFoundError
from open_notebook.ontology import repository
from open_notebook.ontology.export import (
    CLASS_HIERARCHY_PREDICATE,
    ONTOLOGY_AXIOM_PREDICATES,
    RDFS,
    SCHEMA_ASSERTION_KINDS,
)
from open_notebook.ontology.models import canonical_json

#: The projection's version. An edge kind or a field added later is a bump,
#: so a client can detect a shape it does not know.
GRAPH_FORMAT = "racn-graph/1"

#: The views a request may ask for.
MODES: tuple[str, ...] = ("all", "evidence", "references", "scope", "schema")

#: The relation groups, in the order the workbench lists them. Every relation
#: belongs to exactly one, and a mode hides the groups it does not own rather
#: than dimming their edges.
GROUPS: tuple[str, ...] = ("evidence", "scope", "references", "statement", "schema")

#: Which groups each mode keeps. ``all`` keeps every instance group; the
#: schema is its own view and never mixes with the instance groups.
MODE_GROUPS: dict[str, frozenset[str]] = {
    "all": frozenset({"evidence", "scope", "references", "statement"}),
    "evidence": frozenset({"evidence", "statement"}),
    "references": frozenset({"references", "statement"}),
    "scope": frozenset({"scope", "statement"}),
    "schema": frozenset({"schema"}),
}

#: How deep a guided view follows from its focus.
MAX_DEPTH = 2
#: The default node cap, and the largest one a request may state.
GRAPH_MAX_NODES = 1200
#: The longest lens a request may state.
MAX_QUERY = 200
#: The longest label a node states, cut at a word boundary.
MAX_LABEL = 120
#: The longest reference designation kept in diagnostics.
MAX_DESIGNATION = 120
#: How many changed requirements one lineage step reports.
MAX_LINEAGE_DIFFS = 200

#: The kinds a node may be drawn as, in the workbench's legend order.
NODE_KINDS: tuple[str, ...] = (
    "requirement",
    "specification",
    "method",
    "part",
    "component",
    "material",
    "property",
    "fluid",
    "system",
    "external_standard",
    "class",
    "other",
)

#: Identifier prefix to node kind. A *vocabulary*, not data: the corpus writes
#: identifiers with a table name (``urn:racn:part/<key>``,
#: ``urn:racn:ontology_edition/<key>``) following :func:`catalog.shared_iri`,
#: and the workbench reads the kind from that name. An identifier whose prefix
#: is not here becomes ``other`` and keeps its raw value as its label — never a
#: guessed kind, because a wrong kind changes what the picture claims.
ID_PREFIXES: dict[str, str] = {
    "ontology_edition": "specification",
    "ontology_spec_family": "specification",
    "ontology_spec_part": "specification",
    "ontology_assertion": "requirement",
    "ontology_assertion_revision": "requirement",
    "method": "method",
    "test": "method",
    "test_method": "method",
    "material": "material",
    "component": "component",
    "fluid": "fluid",
    "system": "system",
    "property": "property",
    "part": "part",
    "standard": "external_standard",
    "external_standard": "external_standard",
    "class": "class",
}


# --------------------------------------------------------------------------
# Vocabulary


@dataclass(frozen=True)
class Relation:
    """One edge kind the projection can draw."""

    rel: str
    group: str
    #: The label the workbench shows, translated from ``graph.relations.<rel>``.
    label: str
    from_kind: str | None
    to_kind: str | None


RELATIONS: dict[str, Relation] = {
    # Evidence: what a specification states, and what verifies a requirement.
    "hasRequirement": Relation(
        "hasRequirement", "evidence", "Has requirement", "specification", "requirement"
    ),
    "verifiedBy": Relation(
        "verifiedBy", "evidence", "Verified by", "requirement", "method"
    ),
    # Scope: what a statement ranges over.
    "appliesToComponent": Relation(
        "appliesToComponent",
        "scope",
        "Applies to component",
        "requirement",
        "component",
    ),
    "appliesToMaterial": Relation(
        "appliesToMaterial",
        "scope",
        "Applies to material",
        "requirement",
        "material",
    ),
    "concernsPart": Relation(
        "concernsPart", "scope", "Concerns part", "requirement", "part"
    ),
    "constrainsProperty": Relation(
        "constrainsProperty",
        "scope",
        "Constrains property",
        "requirement",
        "property",
    ),
    "concernsFluid": Relation(
        "concernsFluid", "scope", "Concerns fluid", "requirement", "fluid"
    ),
    "addressesSystem": Relation(
        "addressesSystem", "scope", "Addresses system", "requirement", "system"
    ),
    # References: what one statement says about another document.
    "referencesSpecification": Relation(
        "referencesSpecification",
        "references",
        "References specification",
        "specification",
        "specification",
    ),
    "referencesExternalStandard": Relation(
        "referencesExternalStandard",
        "references",
        "References external standard",
        "specification",
        "external_standard",
    ),
    "supersession": Relation(
        "supersession", "references", "Supersedes", "specification", "specification"
    ),
    "hasRelatedEdition": Relation(
        "hasRelatedEdition",
        "references",
        "Has related edition",
        "specification",
        "specification",
    ),
    # The corpus' own extracted statements, drawn apart from the vocabulary.
    "asExtracted": Relation("asExtracted", "statement", "As extracted", None, None),
    # The TBox.
    "subClassOf": Relation("subClassOf", "schema", "Subclass of", "class", "class"),
}

#: The reference relations a mention of another document yields.
REFERENCE_RELATIONS: dict[str, str] = {
    "normative": "referencesSpecification",
    "informative": "referencesSpecification",
    "supersedes": "supersession",
}


def relation(rel: str) -> dict[str, Any]:
    """One relation as the response states it."""
    entry = RELATIONS[rel]
    return {"label": entry.label, "group": entry.group}


def kind_of(identifier: str) -> str:
    """The node kind an identifier states, or ``other`` when it states none.

    A record key (``ontology_edition:<key>``) and the IRI it exports under
    (``urn:racn:ontology_edition/<key>``) name the same kind, because they
    name the same record.
    """
    text = str(identifier or "").strip()
    if not text:
        return "other"
    if text.startswith("urn:racn:"):
        head = text.removeprefix("urn:racn:").split("/", 1)[0]
        return ID_PREFIXES.get(head.partition(":")[0], "other")
    return ID_PREFIXES.get(text.partition(":")[0].strip(), "other")


# --------------------------------------------------------------------------
# Reading rows


def _mapping(value: Any) -> dict[str, Any]:
    """An object field, whether the driver returned a dict or JSON text."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _ident(value: Any) -> str:
    """A record link as its identifier, whatever the driver returned."""
    if value is None:
        return ""
    if isinstance(value, Mapping):
        return str(value.get("id") or "") if value.get("id") else ""
    return str(value)


def _label(value: Any) -> str:
    """A label cut at a word boundary, so a unit is never split in two."""
    text = " ".join(str(value or "").split())
    if len(text) <= MAX_LABEL:
        return text
    cut = text[:MAX_LABEL]
    space = cut.rfind(" ")
    return (cut[:space] if space > MAX_LABEL // 2 else cut).rstrip(",;:") + "\u2026"


def _short(value: Any, limit: int = MAX_DESIGNATION) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def _canonical(value: Any) -> Any:
    """A value as the deterministic JSON a response is compared by."""
    return json.loads(canonical_json(value))


def _locator(value: Any) -> dict[str, Any]:
    """A locator as a reader opens it: its own stated fields only."""
    locator = _mapping(value)
    return {
        name: locator[name] for name in sorted(locator) if locator[name] is not None
    }


def _as_record_key(value: str, table: str) -> str:
    """A stored link as the record key the projection names nodes by."""
    text = str(value or "").strip()
    if not text:
        return ""
    return text if ":" in text else f"{table}:{text}"


# --------------------------------------------------------------------------
# The projection


@dataclass
class _Node:
    id: str
    kind: str
    label: str
    detail: dict[str, Any] = field(default_factory=dict)
    candidate: bool = False
    review_state: str = "unreviewed"
    editions: tuple[str, ...] = ()
    superseded: bool = False
    ref: dict[str, Any] = field(default_factory=dict)

    def as_dict(self, degree: int) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "detail": _canonical(self.detail),
            "degree": degree,
            "candidate": self.candidate,
            "review_state": self.review_state,
            "editions": list(self.editions),
            "superseded": self.superseded,
            "ref": _canonical(self.ref),
        }


@dataclass
class _Edge:
    id: str
    source: str
    target: str
    rel: str
    candidate: bool = False
    review_state: str = "unreviewed"
    superseded: bool = False
    editions: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    locators: tuple[dict[str, Any], ...] = ()
    statement: str | None = None

    def as_dict(self) -> dict[str, Any]:
        entry = RELATIONS[self.rel]
        return {
            "id": self.id,
            "from": self.source,
            "to": self.target,
            "rel": self.rel,
            "label": entry.label,
            "group": entry.group,
            "candidate": self.candidate,
            "review_state": self.review_state,
            "superseded": self.superseded,
            "editions": list(self.editions),
            "evidence": list(self.evidence),
            "locators": [dict(item) for item in self.locators],
            "statement": self.statement,
        }


@dataclass
class Projection:
    """What one snapshot asserts, before any view narrows it."""

    nodes: dict[str, _Node] = field(default_factory=dict)
    edges: list[_Edge] = field(default_factory=list)
    diagnostics: dict[str, int] = field(default_factory=dict)
    #: The governing revision of each statement node, by node id.
    governing: dict[str, str] = field(default_factory=dict)

    def add_node(self, node: _Node) -> _Node:
        current = self.nodes.get(node.id)
        if current is None:
            self.nodes[node.id] = node
            return node
        # A node named by two statements keeps the strongest provenance. A
        # node another statement only *mentioned* carries that statement's
        # review state and an identifier for a label, so the record's own
        # declaration replaces it; between two declarations the approved one
        # and then the richer one wins.
        current_mentioned = not current.detail
        node_mentioned = not node.detail
        if current_mentioned and not node_mentioned:
            current.candidate = node.candidate
            current.review_state = node.review_state
            current.detail = node.detail
            current.ref = node.ref
            current.label = node.label or current.label
        elif node.detail:
            if node.review_state == "approved":
                current.candidate = node.candidate
                current.review_state = node.review_state
            if node.detail and not current.detail:
                current.detail = node.detail
            if node.ref and not current.ref:
                current.ref = node.ref
            if node.label and not current.label:
                current.label = node.label
        current.superseded = current.superseded or node.superseded
        current.editions = tuple(sorted(set(current.editions) | set(node.editions)))
        return current

    def bump(self, name: str, count: int = 1) -> None:
        self.diagnostics[name] = self.diagnostics.get(name, 0) + count


def _assertion_id(assertion: Mapping[str, Any]) -> str:
    """A statement node's id: its assertion record key."""
    return _as_record_key(
        str(
            assertion.get("assertion_key")
            or assertion.get("key")
            or assertion.get("id")
            or ""
        ),
        "ontology_assertion",
    )


def _revision_id(revision: Mapping[str, Any]) -> str:
    return _as_record_key(
        str(
            revision.get("revision_key")
            or revision.get("key")
            or revision.get("id")
            or ""
        ),
        "ontology_assertion_revision",
    )


def _is_axiom(assertion: Mapping[str, Any]) -> bool:
    """The export's own rule, applied to the stored record."""
    if str(assertion.get("assertion_kind") or "") in SCHEMA_ASSERTION_KINDS:
        return True
    predicate = str(assertion.get("predicate") or "")
    return predicate.startswith(RDFS) and predicate.rsplit("#", 1)[-1] in (
        ONTOLOGY_AXIOM_PREDICATES
    )


def _axiom_predicate(assertion: Mapping[str, Any]) -> str:
    return str(assertion.get("predicate") or "").rsplit("#", 1)[-1]


def _review_state(
    assertion: Mapping[str, Any], revision: Mapping[str, Any] | None
) -> str:
    """The state a statement reads as: the assertion and its revision together."""
    assertion_state = str(assertion.get("review_state") or "unreviewed")
    if revision is None or assertion_state != "approved":
        return assertion_state
    return str(revision.get("review_state") or "unreviewed")


def governing_revision(
    revisions: Sequence[Mapping[str, Any]],
    assertion: Mapping[str, Any],
    superseded: Iterable[str] = (),
) -> dict[str, Any] | None:
    """The revision that governs a requirement, or ``None`` when none does.

    An approved revision outranks a newer unapproved one, because the newer
    one has not been reviewed and governs nothing yet. When no revision is
    approved, the highest revision that is not superseded governs as a
    candidate. A superseded revision never governs.
    """
    excluded = {str(item) for item in superseded}
    owner = _assertion_id(assertion)
    rows = [
        dict(row)
        for row in revisions
        if _revision_id(row) not in excluded
        and _as_record_key(_ident(row.get("assertion")), "ontology_assertion") == owner
    ]
    if not rows:
        return None
    approved = (
        [row for row in rows if str(row.get("review_state") or "") == "approved"]
        if str(assertion.get("review_state") or "") == "approved"
        else []
    )
    pool = approved or rows
    return max(pool, key=lambda row: (int(row.get("revision") or 0), _revision_id(row)))


def _revisions_by_assertion(
    revisions: Iterable[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for revision in revisions:
        owner = _as_record_key(_ident(revision.get("assertion")), "ontology_assertion")
        if owner:
            grouped.setdefault(owner, []).append(dict(revision))
    return grouped


def _evidence_by_revision(
    evidence: Iterable[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in evidence:
        owner = _as_record_key(
            _ident(row.get("revision")), "ontology_assertion_revision"
        )
        if owner:
            grouped.setdefault(owner, []).append(dict(row))
    for rows in grouped.values():
        rows.sort(key=lambda row: str(row.get("evidence_key") or row.get("key") or ""))
    return grouped


#: The fields :func:`_edition_entry` returns; an entry that already has them
#: needs no normalising.
_EDITION_FIELDS = ("designation", "edition_key", "family", "date", "state")


def _edition_entry(edition: Mapping[str, Any]) -> dict[str, Any]:
    # An index hit is already normalised: reading it again would take its
    # designation, family and date from a ``metadata`` block it does not have.
    if "metadata" not in edition and all(name in edition for name in _EDITION_FIELDS):
        return {name: edition[name] for name in _EDITION_FIELDS}
    metadata = _mapping(edition.get("metadata"))
    designation = metadata.get("designation") or edition.get("label")
    return {
        "designation": str(designation) if designation else None,
        "edition_key": str(edition.get("edition_key") or edition.get("key") or ""),
        "family": str(metadata.get("family")) if metadata.get("family") else None,
        "date": metadata.get("date") or edition.get("publication_date"),
        "state": metadata.get("state"),
    }


@dataclass(frozen=True)
class _Editions:
    """The corpus' held editions, indexed the ways a statement names one."""

    by_id: Mapping[str, dict[str, Any]]
    names: Mapping[str, dict[str, Any]]
    latest: Mapping[str, dict[str, Any]]

    def find(self, value: Any) -> dict[str, Any] | None:
        """The held edition an identifier or a printed designation names."""
        text = str(value or "").strip()
        if not text:
            return None
        # ``references.record_iri`` exports a catalogue record under
        # ``urn:racn:<table>/<key>``, so the key after the last separator —
        # and the ``<table>:<key>`` spelling of it — both name the record.
        last = text.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        candidates = [text, text.rsplit("/", 1)[-1], text.rsplit(":", 1)[-1]]
        if last:
            for table in ("ontology_edition", "ontology_spec_family"):
                candidates.append(f"{table}:{last}")
        for candidate in candidates:
            if not candidate:
                continue
            if candidate in self.by_id:
                # The index holds the stored row; a caller reads the fields
                # ``names`` and ``latest`` hold, so the row is normalised the
                # same way whichever name found it.
                return _edition_entry(self.by_id[candidate])
            found = self.names.get(candidate.casefold())
            if found is not None:
                return found
        return None

    def superseded(self, designation: Any) -> bool:
        """Whether a statement pays for an edition the corpus has replaced.

        True only when the corpus holds a *newer* edition of the same family.
        An edition the corpus no longer names is missing, not superseded, and
        the two are drawn differently because they mean different things.
        """
        entry = self.find(designation)
        if entry is None:
            return False
        family = entry.get("family") or entry.get("designation")
        newest = self.latest.get(str(family))
        if newest is None or newest.get("edition_key") == entry.get("edition_key"):
            return False
        return str(newest.get("date") or "") > str(entry.get("date") or "")


def _editions(rows: Iterable[Mapping[str, Any]]) -> _Editions:
    by_id: dict[str, dict[str, Any]] = {}
    entries: dict[str, dict[str, Any]] = {}
    for row in rows:
        identifier = _as_record_key(
            str(row.get("edition_key") or row.get("key") or ""), "ontology_edition"
        )
        if not identifier:
            continue
        by_id[identifier] = dict(row)
        entries[identifier] = _edition_entry(row)
    names: dict[str, dict[str, Any]] = {}
    latest: dict[str, dict[str, Any]] = {}
    for entry in entries.values():
        for name in (
            entry.get("designation"),
            entry.get("edition_key"),
            entry.get("family"),
        ):
            if name:
                names.setdefault(str(name).casefold(), entry)
        family = entry.get("family") or entry.get("designation")
        if not family:
            continue
        rank = (str(entry.get("date") or ""), str(entry.get("designation") or ""))
        current = latest.get(str(family))
        if current is None or rank > (
            str(current.get("date") or ""),
            str(current.get("designation") or ""),
        ):
            latest[str(family)] = entry
    return _Editions(by_id=by_id, names=names, latest=latest)


def _specification_node(edition: Mapping[str, Any]) -> _Node:
    entry = _edition_entry(edition)
    identifier = _as_record_key(entry["edition_key"], "ontology_edition")
    return _Node(
        id=identifier,
        kind="specification",
        label=_label(entry["designation"] or entry["edition_key"]),
        detail={"edition": entry},
        editions=(entry["designation"],) if entry["designation"] else (),
        ref={"edition": entry},
    )


def _claim_payload(
    revision: Mapping[str, Any] | None, assertion: Mapping[str, Any]
) -> dict[str, Any]:
    """The typed claim a requirement states, from its governing revision.

    The revision carries what it was read as; a field it does not state
    falls back to the assertion's own metadata, which holds the claim's
    conditions, so a component or material condition is not lost because the
    governing revision was written without it.
    """
    payload = _mapping(assertion.get("metadata"))
    if revision is not None:
        stated = _mapping(revision.get("metadata"))
        payload = {**payload, **stated}
    return payload


def _identifiers(value: Any) -> list[str]:
    """Identifiers from a claim field, whatever shape a parser wrote it in."""
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, Mapping):
        for name in ("iri", "identifier", "id", "key", "designation"):
            member = value.get(name)
            if isinstance(member, str) and member.strip():
                return [member.strip()]
        return []
    if isinstance(value, (list, tuple)):
        found: list[str] = []
        for item in value:
            found.extend(_identifiers(item))
        return found
    return []


def _method_identifiers(payload: Mapping[str, Any]) -> list[str]:
    """The methods one requirement's verification test names."""
    test = _mapping(payload.get("test"))
    found: list[str] = []
    for name in ("method", "method_iri", "designation", "standard"):
        member = test.get(name)
        if isinstance(member, str) and member.strip():
            found.append(member.strip())
    for name in ("methods", "acceptance_methods"):
        found.extend(_identifiers(test.get(name)))
    found.extend(_identifiers(payload.get("acceptance_methods")))
    return _unique(found)


def _unique(values: Iterable[str]) -> list[str]:
    """The values in their first order, without repeats."""
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


#: Operators that state a requirement applies *to* a value. A negated
#: operator states the opposite, and promoting it would draw the requirement
#: as applying to something it explicitly excludes.
_POSITIVE_OPERATORS = frozenset({"eq", "in", "contains"})


def _scope_identifiers(payload: Mapping[str, Any], parameter: str) -> list[str]:
    """The identifiers one stated applicability condition names.

    A condition states a component or a material by its identifier; a
    condition on a measured parameter (``DN16``, ``2 bar``) names no record,
    so it yields nothing and the parameter stays a value, never a node. Only a
    condition that was read and states a positive operator promotes an edge:
    ``not_eq`` says the requirement does *not* apply to the value, and a
    condition the parser could not resolve says nothing at all.
    """
    found: list[str] = []
    for entry in payload.get("applies_to") or ():
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("parameter") or "") != parameter:
            continue
        if entry.get("resolved") is False:
            continue
        operator = str(entry.get("operator") or "eq").strip().lower()
        if operator not in _POSITIVE_OPERATORS:
            continue
        for identifier in _identifiers(entry.get("value")):
            if ":" in identifier or "/" in identifier:
                found.append(identifier)
    return found


def _related_identifiers(payload: Mapping[str, Any]) -> list[str]:
    """The records a claim states it concerns, from its own typed fields."""
    found: list[str] = []
    for name in (
        "part",
        "part_iri",
        "component",
        "component_iri",
        "system",
        "system_iri",
        "fluid",
        "fluid_iri",
    ):
        member = payload.get(name)
        if isinstance(member, str) and member.strip():
            found.append(member.strip())
    return found


def project(
    items: Mapping[str, Sequence[Mapping[str, Any]]],
    superseded: Iterable[str] = (),
) -> Projection:
    """Project one snapshot's items to nodes and edges.

    ``items`` is what :func:`repository.read_snapshot_items` returns: the
    snapshot's records grouped by table. The function is pure, so the
    projection rules are tested without a database. Every statement it draws
    is one the snapshot asserts; nothing is inferred.
    """
    excluded = frozenset(str(item) for item in superseded)
    result = Projection()
    editions = _editions(items.get("ontology_edition") or ())
    assertions = [dict(row) for row in items.get("ontology_assertion") or ()]
    revisions = _revisions_by_assertion(
        row
        for row in items.get("ontology_assertion_revision") or ()
        if _revision_id(row) not in excluded
    )
    evidence = _evidence_by_revision(items.get("ontology_evidence") or ())
    instances = [row for row in assertions if not _is_axiom(row)]
    axioms = [row for row in assertions if _is_axiom(row)]
    for assertion in instances:
        _draw_requirement(result, assertion, revisions, evidence, editions)
    _draw_references(
        result,
        items.get("ontology_reference") or (),
        set(revisions) | set(_assertion_id(row) for row in instances),
        editions,
    )
    excluded_axioms = _draw_schema(result, axioms)
    result.diagnostics["excluded_axioms"] = excluded_axioms
    return result


def _node_for_identifier(
    result: Projection,
    identifier: str,
    *,
    kind: str | None = None,
    label: str | None = None,
    candidate: bool = False,
    review_state: str = "unreviewed",
    superseded: bool = False,
    detail: Mapping[str, Any] | None = None,
) -> _Node:
    """The node an identifier names, created with the kind it states."""
    drawn = kind or kind_of(identifier)
    return result.add_node(
        _Node(
            id=identifier,
            kind=drawn,
            label=_label(label or identifier.rsplit("/", 1)[-1] or identifier),
            detail=dict(detail or {"identifier": identifier}),
            candidate=candidate,
            review_state=review_state,
            superseded=superseded,
        )
    )


def _draw_requirement(
    result: Projection,
    assertion: Mapping[str, Any],
    revisions: Mapping[str, list[dict[str, Any]]],
    evidence: Mapping[str, list[dict[str, Any]]],
    editions: _Editions,
) -> None:
    identifier = _assertion_id(assertion)
    if not identifier:
        return
    governing = governing_revision(revisions.get(identifier, ()), assertion)
    approved = _review_state(assertion, governing) == "approved"
    state = _review_state(assertion, governing)
    payload = _claim_payload(governing, assertion)
    statement = (
        str(governing.get("statement") or "") if governing is not None else ""
    ) or str(assertion.get("label") or "")
    edition_name = payload.get("edition")
    superseded = editions.superseded(edition_name)
    supporting = (
        evidence.get(_revision_id(governing), []) if governing is not None else []
    )
    evidence_ids = tuple(
        sorted(
            str(row.get("evidence_key") or row.get("key") or "") for row in supporting
        )
    )
    locators = tuple(
        sorted(
            (
                _locator(row.get("locator"))
                for row in supporting
                if _locator(row.get("locator"))
            ),
            key=canonical_json,
        )
    )
    editions_stated = (str(edition_name),) if edition_name else ()
    node = result.add_node(
        _Node(
            id=identifier,
            kind="requirement",
            label=_label(statement) or identifier,
            detail={
                "knowledge_type": assertion.get("knowledge_type"),
                "assertion_kind": assertion.get("assertion_kind"),
                "statement": statement,
                "edition": str(edition_name) if edition_name else None,
            },
            candidate=not approved,
            review_state=state,
            editions=editions_stated,
            superseded=superseded,
            ref={
                "assertion": identifier,
                "revision": _revision_id(governing) if governing is not None else None,
                "evidence": list(evidence_ids),
            },
        )
    )
    if governing is not None:
        result.governing[identifier] = _revision_id(governing)

    def promote(rel: str, target: str, *, kind: str | None = None) -> None:
        _node_for_identifier(
            result,
            target,
            kind=kind,
            candidate=not approved,
            review_state=state,
            superseded=superseded,
        )
        result.edges.append(
            _Edge(
                id=_edge_id(rel, identifier, target),
                source=identifier,
                target=target,
                rel=rel,
                candidate=not approved,
                review_state=state,
                superseded=superseded,
                editions=editions_stated,
                evidence=evidence_ids,
                locators=locators,
                statement=(node.ref.get("revision") if node.ref else None),
            )
        )

    if governing is not None:
        for method in _method_identifiers(payload):
            promote("verifiedBy", method, kind="method")
        for component in _scope_identifiers(payload, "component"):
            promote("appliesToComponent", component, kind="component")
        for material in _scope_identifiers(payload, "material"):
            promote("appliesToMaterial", material, kind="material")
        for related in _related_identifiers(payload):
            promote(_related_relation(related), related)
        subject = str(assertion.get("subject") or "")
        if subject and kind_of(subject) in ("part", "component", "specification"):
            if _kind_for_subject(subject) != "specification":
                promote(
                    "concernsPart"
                    if _kind_for_subject(subject) == "part"
                    else "appliesToComponent",
                    subject,
                    kind=_kind_for_subject(subject),
                )
        predicate = str(assertion.get("predicate") or "")
        if predicate and kind_of(predicate) == "property":
            promote("constrainsProperty", predicate, kind="property")

    if edition_name:
        edition = editions.find(edition_name)
        if edition is None:
            result.bump("statements_without_edition")
        else:
            specification = result.add_node(_specification_node(edition))
            result.edges.append(
                _Edge(
                    id=_edge_id("hasRequirement", specification.id, identifier),
                    source=specification.id,
                    target=identifier,
                    rel="hasRequirement",
                    candidate=not approved,
                    review_state=state,
                    superseded=superseded,
                    editions=editions_stated,
                    evidence=evidence_ids,
                    locators=locators,
                    statement=node.ref.get("revision") if node.ref else None,
                )
            )
    _draw_statement(result, assertion, state)


def _kind_for_subject(subject: str) -> str:
    kind = kind_of(subject)
    return kind if kind in ("part", "component", "specification") else "other"


def _related_relation(identifier: str) -> str:
    kind = kind_of(identifier)
    if kind == "part":
        return "concernsPart"
    if kind == "component":
        return "appliesToComponent"
    if kind == "fluid":
        return "concernsFluid"
    if kind == "system":
        return "addressesSystem"
    return "concernsPart"


def _draw_statement(
    result: Projection, assertion: Mapping[str, Any], state: str
) -> None:
    """The dotted edge a raw ``object_iri`` states, or a diagnostic count.

    A raw statement is the corpus' own, not the workbench's vocabulary, so it
    is drawn on its own dotted edge labelled with what it says. A statement
    whose object is a literal names no node, so it is counted rather than
    drawn: an edge from a requirement to a number would claim a relation
    nobody stated.
    """
    identifier = _assertion_id(assertion)
    object_iri = str(assertion.get("object_iri") or "").strip()
    if not object_iri:
        result.bump("statements_without_object_iri")
        return
    if object_iri not in result.nodes:
        _node_for_identifier(
            result,
            object_iri,
            candidate=state != "approved",
            review_state=state,
        )
    result.edges.append(
        _Edge(
            id=_edge_id("asExtracted", identifier, object_iri),
            source=identifier,
            target=object_iri,
            rel="asExtracted",
            candidate=state != "approved",
            review_state=state,
            statement=_short(assertion.get("predicate")) or None,
        )
    )


def _is_document(identifier: str) -> bool:
    """Whether an identifier names a document rather than a clause."""
    return identifier.startswith(("ontology_edition:", "ontology_spec_family:"))


def _draw_references(
    result: Projection,
    references: Iterable[Mapping[str, Any]],
    statement_ids: set[str],
    editions: _Editions,
) -> None:
    """The reference rows whose both endpoints are visible.

    A reference points from one statement at another statement or at a
    catalogue record. When the target is neither, or the relation says
    nothing about dependence, the row is counted in ``unresolved_references``
    instead of drawn: it names no node the graph can show. A reference out of
    a requirement to another statement is the requirement's own mention, so
    it is drawn as extracted — it is not a relation between documents.
    """
    drawn: set[str] = set()
    for reference in references:
        source = _as_record_key(
            _ident(reference.get("from_assertion")), "ontology_assertion"
        )
        rel = REFERENCE_RELATIONS.get(str(reference.get("relation") or ""))
        linked = _as_record_key(
            _ident(reference.get("to_assertion")), "ontology_assertion"
        )
        target_id = "" if linked == "" or linked not in statement_ids else linked
        target_kind = "requirement"
        if not target_id:
            edition = editions.find(reference.get("target_iri"))
            if edition is not None:
                target_id = _as_record_key(
                    str(edition.get("edition_key") or ""), "ontology_edition"
                )
                target_kind = "specification"
            elif reference.get("target_iri"):
                target_id = str(reference.get("target_iri"))
                target_kind = kind_of(target_id)
        if not source or not rel or not target_id:
            result.bump("unresolved_references")
            continue
        if source not in statement_ids:
            result.bump("unresolved_references")
            continue
        if target_id not in result.nodes:
            _node_for_identifier(
                result,
                target_id,
                kind=target_kind,
                label=_short(reference.get("designation")) or None,
                candidate=str(reference.get("resolution") or "") != "resolved",
                review_state=(
                    "unreviewed"
                    if str(reference.get("resolution") or "") != "resolved"
                    else "approved"
                ),
            )
        if _is_document(source) and _is_document(target_id):
            # Document to document: the row states which document depends on
            # which, and that is the relation the vocabulary has.
            pass
        elif rel == "supersession" and not _is_document(target_id):
            # A supersession is said between editions, never about a clause.
            rel = "asExtracted"
        else:
            # A requirement's mention of another statement is the
            # requirement's own wording, not a typed relation between
            # documents.
            rel = "asExtracted"
        locator = _locator(reference.get("locator"))
        edge_id = _edge_id(rel, source, target_id)
        if edge_id in drawn:
            continue
        drawn.add(edge_id)
        result.edges.append(
            _Edge(
                id=edge_id,
                source=source,
                target=target_id,
                rel=rel,
                locators=(locator,) if locator else (),
                statement=_short(reference.get("reference_key")) or None,
            )
        )


def _draw_schema(result: Projection, axioms: Sequence[Mapping[str, Any]]) -> int:
    """The TBox: asserted ``subClassOf`` edges only, never a transitive one.

    Returns how many axiom statements stated no class edge the workbench can
    draw, so the response says what it left out.
    """
    drawn = 0
    for assertion in axioms:
        if _axiom_predicate(assertion) != CLASS_HIERARCHY_PREDICATE:
            continue
        subject = str(assertion.get("subject") or "")
        parent = str(assertion.get("object_iri") or "").strip()
        if not subject or not parent:
            continue
        state = str(assertion.get("review_state") or "unreviewed")
        for identifier in (subject, parent):
            if identifier not in result.nodes:
                result.add_node(
                    _Node(
                        id=identifier,
                        kind="class",
                        label=_label(identifier.rsplit("/", 1)[-1] or identifier),
                        detail={"identifier": identifier, "axiom": True},
                        candidate=state != "approved",
                        review_state=state,
                        ref={"axiom": _assertion_id(assertion)},
                    )
                )
            result.nodes[identifier].detail.setdefault("axiom", True)
        result.edges.append(
            _Edge(
                id=_edge_id("subClassOf", subject, parent),
                source=subject,
                target=parent,
                rel="subClassOf",
                candidate=state != "approved",
                review_state=state,
                statement=_assertion_id(assertion) or None,
            )
        )
        drawn += 1
    return len(axioms) - drawn


def _edge_id(rel: str, source: str, target: str) -> str:
    return f"{rel}:{source}->{target}"


# --------------------------------------------------------------------------
# Views


class _Dag:
    """A child-to-parent graph, measured from its leaves without recursion.

    The edges are asserted, so two statements can assert a cycle; a walk that
    follows them must still end. Each class is finished once, after the
    descendants it reaches, which keeps a shared descendant from being
    measured before the deeper path that reaches it.
    """

    def __init__(self, children: Mapping[str, set[str]]) -> None:
        self.children = {key: sorted(value) for key, value in children.items()}
        self.depths: dict[str, int] = {}

    def depth(self, start: str) -> int:
        if start in self.depths:
            return self.depths[start]
        stack: list[tuple[str, int]] = [(start, 0)]
        on_stack: set[str] = {start}
        while stack:
            node, index = stack[-1]
            below = self.children.get(node, [])
            if index < len(below):
                child = below[index]
                stack[-1] = (node, index + 1)
                if child in self.depths or child in on_stack:
                    # A cycle contributes nothing: the edge to a class that
                    # is still being measured is not a longer path.
                    continue
                on_stack.add(child)
                stack.append((child, 0))
                continue
            stack.pop()
            on_stack.discard(node)
            values = [
                self.depths[child]
                for child in below
                if child in self.depths and child != node
            ]
            self.depths[node] = 0 if not values else 1 + max(values)
        return self.depths.get(start, 0)


def _hierarchy(nodes: Mapping[str, _Node], edges: Sequence[_Edge]) -> dict[str, Any]:
    """The asserted hierarchy's shape: roots, orphans, multi-parents, depth.

    A ``subClassOf`` edge is drawn from the subclass to its superclass, so the
    edge's target is a parent and its source a child. ``max_depth`` counts the
    asserted levels from the top: a root's own subclass is one level below it.
    """
    parents: dict[str, set[str]] = {}
    children: dict[str, set[str]] = {}
    for edge in edges:
        if edge.rel != "subClassOf":
            continue
        parents.setdefault(edge.source, set()).add(edge.target)
        children.setdefault(edge.target, set()).add(edge.source)
    classes = [node.id for node in nodes.values() if node.kind == "class"]
    roots = sorted(item for item in classes if item in children and item not in parents)
    orphans = sorted(
        item for item in classes if item not in parents and item not in children
    )

    class_hierarchy = _Dag(children)

    def depth(start: str) -> int:
        return class_hierarchy.depth(start)

    return {
        "roots": roots,
        "orphans": orphans,
        "max_depth": max((depth(root) for root in roots), default=0),
        "multi_parent": sorted(
            item for item, owners in parents.items() if len(owners) > 1
        ),
    }


def _degrees(nodes: Mapping[str, _Node], edges: Sequence[_Edge]) -> dict[str, int]:
    degrees = {identifier: 0 for identifier in nodes}
    for edge in edges:
        for identifier in (edge.source, edge.target):
            if identifier in degrees:
                degrees[identifier] += 1
    return degrees


def _merge(edges: Sequence[_Edge]) -> list[_Edge]:
    """One edge per relation between two nodes, with every reading kept."""
    merged: dict[str, _Edge] = {}
    locators_seen: dict[str, set[str]] = {}
    for edge in edges:
        current = merged.get(edge.id)
        if current is None:
            merged[edge.id] = _Edge(
                id=edge.id,
                source=edge.source,
                target=edge.target,
                rel=edge.rel,
                candidate=edge.candidate,
                review_state=edge.review_state,
                superseded=edge.superseded,
                editions=edge.editions,
                evidence=edge.evidence,
                locators=edge.locators,
                statement=edge.statement,
            )
            locators_seen[edge.id] = {canonical_json(item) for item in edge.locators}
            continue
        current.candidate = current.candidate and edge.candidate
        current.superseded = current.superseded or edge.superseded
        current.editions = tuple(sorted(set(current.editions) | set(edge.editions)))
        current.evidence = tuple(sorted(set(current.evidence) | set(edge.evidence)))
        for item in edge.locators:
            key = canonical_json(item)
            if key not in locators_seen[edge.id]:
                locators_seen[edge.id].add(key)
                current.locators = current.locators + (item,)
        current.statement = current.statement or edge.statement
    return [merged[key] for key in sorted(merged)]


def _reachable(nodes: dict[str, _Node], edges: Sequence[_Edge]) -> dict[str, _Node]:
    kept = {edge.source for edge in edges} | {edge.target for edge in edges}
    return {key: node for key, node in nodes.items() if key in kept}


def _focus(
    nodes: dict[str, _Node], edges: list[_Edge], identifier: str, depth: int
) -> tuple[dict[str, _Node], list[_Edge]]:
    """The focus and its neighbours, ``depth`` hops out."""
    if identifier not in nodes:
        raise InvalidInputError(
            f"the graph has no node {identifier!r} in this scope and view"
        )
    kept = {identifier}
    frontier = {identifier}
    for _ in range(depth):
        following: set[str] = set()
        for edge in edges:
            if edge.source in frontier and edge.target not in kept:
                following.add(edge.target)
            elif edge.target in frontier and edge.source not in kept:
                following.add(edge.source)
        kept |= following
        frontier = following
    return (
        {key: node for key, node in nodes.items() if key in kept},
        [edge for edge in edges if edge.source in kept and edge.target in kept],
    )


def _lens(
    nodes: dict[str, _Node], edges: list[_Edge], query: str
) -> tuple[dict[str, _Node], list[_Edge], int]:
    """Nodes whose own text states every term, and one hop around them."""
    terms = [term.casefold() for term in query.split() if term.strip()]
    if not terms:
        return nodes, edges, 0

    def states(node: _Node) -> bool:
        text = (
            node.id + " " + node.label + " " + canonical_json(node.detail)
        ).casefold()
        return all(term in text for term in terms)

    seeds = {key for key, node in nodes.items() if states(node)}
    kept = set(seeds)
    for edge in edges:
        if edge.source in seeds:
            kept.add(edge.target)
        if edge.target in seeds:
            kept.add(edge.source)
    return (
        {key: node for key, node in nodes.items() if key in kept},
        [edge for edge in edges if edge.source in kept and edge.target in kept],
        len(seeds),
    )


def _cap(
    nodes: dict[str, _Node],
    edges: list[_Edge],
    limit: int,
    *,
    focus: str | None = None,
) -> tuple[dict[str, _Node], list[_Edge], dict[str, Any] | None]:
    """Keep the highest-degree nodes up to ``limit`` and report every drop.

    The node the caller focused on is always kept: a capped view of a
    neighbourhood that drops the node it was focused on is not that
    neighbourhood.
    """
    if len(nodes) <= limit:
        return nodes, edges, None
    degrees = _degrees(nodes, edges)
    ordered = sorted(nodes.values(), key=lambda node: (-degrees[node.id], node.id))
    kept: set[str] = set()
    if focus and focus in nodes:
        kept.add(focus)
    for node in ordered:
        if len(kept) >= limit:
            break
        kept.add(node.id)
    dropped = [node for node in ordered if node.id not in kept]
    by_kind: dict[str, int] = {}
    for node in dropped:
        by_kind[node.kind] = by_kind.get(node.kind, 0) + 1
    kept_degrees = [degrees[node_id] for node_id in kept]
    return (
        {key: node for key, node in nodes.items() if key in kept},
        [edge for edge in edges if edge.source in kept and edge.target in kept],
        {
            "reason": "node_limit",
            "focus": focus,
            "kept_degree": min(kept_degrees) if kept_degrees else 0,
            "dropped_nodes": len(dropped),
            "by_kind": dict(sorted(by_kind.items())),
        },
    )


def _counts(nodes: Mapping[str, _Node]) -> dict[str, int]:
    counts = {kind: 0 for kind in NODE_KINDS}
    for node in nodes.values():
        counts[node.kind] = counts.get(node.kind, 0) + 1
    return counts


# --------------------------------------------------------------------------
# The read layer


async def _snapshot(
    corpus_field: str, snapshot_id: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The corpus and the published snapshot a graph request reads."""
    corpus = await repository.get_corpus(repository.parse_corpus_id(corpus_field))
    if corpus.get("lifetime_archived"):
        raise InvalidInputError("the ontology corpus is archived")
    active = corpus.get("active_snapshot_id") or corpus.get("active_snapshot")
    if snapshot_id:
        pinned = repository.parse_snapshot_id(str(snapshot_id))
        snapshot = await repository.get_snapshot(pinned)
        if str(snapshot.get("corpus")) != str(corpus.get("corpus_key")):
            raise NotFoundError(
                f"ontology snapshot {snapshot_id} not found in corpus {corpus_field}"
            )
        if not active or str(active) != pinned:
            raise InvalidInputError(
                "the requested snapshot is not the corpus' active snapshot; the "
                "graph reads what is in force"
            )
    else:
        if not active:
            raise InvalidInputError(
                "the corpus has no published snapshot, so there is nothing to graph"
            )
        snapshot = await repository.get_snapshot(str(active))
    if str(snapshot.get("status") or "published") != "published":
        raise InvalidInputError(
            "the corpus' active snapshot is not published and cannot be read"
        )
    return corpus, snapshot


async def graph(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    *,
    snapshot_id: str | None = None,
    mode: str = "all",
    focus: str | None = None,
    depth: int = 1,
    limit: int = GRAPH_MAX_NODES,
    query: str | None = None,
) -> dict[str, Any]:
    """One scope's asserted graph, as nodes and edges with their provenance."""
    if mode not in MODES:
        raise InvalidInputError(
            f"'mode' must be one of {', '.join(MODES)}; got {mode!r}"
        )
    if (
        isinstance(depth, bool)
        or not isinstance(depth, int)
        or not 1 <= depth <= MAX_DEPTH
    ):
        raise InvalidInputError(f"'depth' must be an integer between 1 and {MAX_DEPTH}")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= GRAPH_MAX_NODES
    ):
        raise InvalidInputError(f"'limit' must be between 1 and {GRAPH_MAX_NODES}")
    lens = " ".join(str(query or "").split())
    if len(lens) > MAX_QUERY:
        raise InvalidInputError(f"'query' must be at most {MAX_QUERY} characters")
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    if not scope.sources:
        raise InvalidInputError(
            "none of the selected notebooks reaches a live ontology binding, so "
            "there is no graph to read"
        )
    _, snapshot = await _snapshot(scope.corpus_id, snapshot_id)
    snapshot_key = str(snapshot.get("id") or snapshot.get("key") or "")
    items = await repository.read_snapshot_items(snapshot_key, list(scope.notebooks))
    superseded = await repository.list_superseded_assertions(
        scope.corpus_id, list(scope.notebooks)
    )
    projected = project(items, superseded)
    groups = MODE_GROUPS[mode]
    kept = [edge for edge in projected.edges if RELATIONS[edge.rel].group in groups]
    nodes = _reachable(projected.nodes, kept)
    edges = _merge(kept)
    # The lens narrows first, and a guided view then keeps what the focus
    # reaches from what the lens left: a focus that names a node the search
    # excluded is refused by ``_focus``, so a guided view and a search can be
    # combined without one silently overriding the other. Bounding is last, so
    # what a request drops is always reported by the truncation it gets.
    matched = 0
    if lens:
        nodes, edges, matched = _lens(nodes, edges, lens)
    if focus is not None:
        nodes, edges = _focus(nodes, edges, focus, depth)
    nodes, edges, truncation = _cap(nodes, edges, limit, focus=focus)
    degrees = _degrees(nodes, edges)
    hierarchy = _hierarchy(nodes, edges) if mode == "schema" else {}
    relations = sorted({edge.rel for edge in edges})
    return {
        "format": GRAPH_FORMAT,
        "corpus_id": scope.corpus_id,
        "snapshot_id": snapshot_key,
        "snapshot_status": str(snapshot.get("status") or "published"),
        "scope": {
            "notebooks": list(scope.notebooks),
            "sources": len(scope.sources),
            "assets": len(scope.assets),
            "binding_generation": int(scope.binding_generation),
        },
        "mode": mode,
        "focus": focus,
        "depth": depth if focus is not None else None,
        "query": lens or None,
        "matched": matched,
        "nodes": [
            node.as_dict(degrees[node.id])
            for node in sorted(nodes.values(), key=lambda node: node.id)
        ],
        "edges": [edge.as_dict() for edge in edges],
        "relations": {rel: relation(rel) for rel in relations},
        "groups": [group for group in GROUPS if group in groups],
        "class_hierarchy": hierarchy,
        "counts": _counts(nodes),
        "truncated": truncation is not None,
        "truncation": truncation,
        "limits": {"nodes": GRAPH_MAX_NODES, "depth": MAX_DEPTH},
        "diagnostics": dict(sorted(projected.diagnostics.items())),
    }


async def _scoped_matrix(scope: Any, matrix_id: str) -> dict[str, Any]:
    """One recorded matrix readable in this scope, whatever snapshot it pinned.

    The corpus' matrices are listed by its own rows and filtered here: the
    caller's notebooks must include every notebook the matrix was evaluated
    in, and the evidence it cited must still resolve. A matrix whose snapshot
    is no longer active is *not* refused here — the caller reports it as
    ``stale`` instead, because a decision recorded under an earlier snapshot
    is history the graph is allowed to show as such.
    """
    from open_notebook.ontology import matrix as matrix_module

    for row in await repository.matrix_rows(scope.corpus_id):
        document = matrix_module._document(row.get("document"))
        if (
            str(document.get("matrix_id")) != matrix_id
            and str(row.get("matrix_id")) != matrix_id
        ):
            continue
        if not set(str(item) for item in document.get("scope") or []).issubset(
            set(scope.notebooks)
        ):
            raise InvalidInputError(
                "the matrix is no longer readable in this scope: the notebooks it "
                "was evaluated in are outside the request"
            )
        live_sources = set(scope.sources)
        live_assets = set(scope.assets)
        for entry in document.get("evidence_registry") or ():
            if not isinstance(entry, Mapping):
                continue
            for view in entry.get("evidence") or ():
                if not isinstance(view, Mapping):
                    continue
                source = view.get("source")
                asset = view.get("asset")
                if source and str(source) not in live_sources:
                    raise InvalidInputError(
                        "the matrix is no longer readable in this scope: evidence it "
                        "cited is no longer reachable"
                    )
                if asset and str(asset) not in live_assets:
                    raise InvalidInputError(
                        "the matrix is no longer readable in this scope: evidence it "
                        "cited is no longer reachable"
                    )
        return {"matrix_id": matrix_id, **document}
    raise NotFoundError(f"applicability matrix {matrix_id} not found")


async def applicability_view(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    matrix_id: str,
) -> dict[str, Any]:
    """One recorded matrix's rows keyed by assertion, for the graph overlay.

    Nothing is re-evaluated: the rows are the matrix's own, so the graph
    paints what was decided and when. A matrix pinned to a snapshot that is
    not the corpus' active one is still read — its rows name real decisions,
    and the overlay says they are not in force — as long as every notebook it
    was evaluated in is in the caller's scope and every source and asset its
    evidence cited still resolves live, which is the scope rule the matrix
    read applies minus the snapshot check.
    """
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    corpus = await repository.get_corpus(scope.corpus_id)
    active = corpus.get("active_snapshot_id") or corpus.get("active_snapshot")
    document = await _scoped_matrix(scope, matrix_id)
    snapshot_id = str(document.get("snapshot_id") or "")
    rows: dict[str, Any] = {}
    for row in document.get("rows") or ():
        if not isinstance(row, Mapping):
            continue
        assertion = str(row.get("assertion") or "")
        if not assertion or assertion in rows:
            continue
        rows[assertion] = {
            "outcome": row.get("outcome"),
            "candidate": bool(row.get("candidate")),
            "reasons": [dict(item) for item in row.get("reasons") or ()],
            "triggers": [dict(item) for item in row.get("triggers") or ()],
            "acceptance": dict(row.get("acceptance") or {}),
            "claim": dict(row.get("claim") or {}),
            "revision": row.get("revision"),
        }
    return {
        "matrix_id": document.get("matrix_id") or matrix_id,
        "corpus_id": scope.corpus_id,
        "snapshot_id": snapshot_id,
        "active_snapshot_id": str(active) if active else None,
        "stale": not active or str(active) != snapshot_id,
        "profile": document.get("profile") or {},
        "snapshot_review": document.get("snapshot_review") or {},
        "outcome_counts": document.get("outcome_counts") or {},
        "rows": {name: rows[name] for name in sorted(rows)},
    }


#: The page size the audit history is read with.
_HISTORY_PAGE = 200
#: How many pages the history read follows before it stops and says so.
_HISTORY_MAX_PAGES = 50


async def _history(corpus_id: str, notebook_ids: Sequence[str]) -> dict[str, Any]:
    """Every page of the corpus' audit history, as one timeline.

    ``snapshot_history`` pages the whole review, publication, supersession and
    gap timeline, so a corpus can have far more events than snapshots. The
    lineage needs every publication, and a chain that silently stopped at the
    first page would label the active snapshot over a partial history, so the
    pages are followed until the history reports no more.
    """
    from open_notebook.ontology import review as review_module

    pages: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = await review_module.snapshot_history(
            corpus_id, notebook_ids, limit=_HISTORY_PAGE, offset=offset
        )
        pages.append(page)
        if not page.get("has_more") or page.get("next_offset") is None:
            break
        if len(pages) >= _HISTORY_MAX_PAGES:
            break
        offset = int(page["next_offset"])
    first = pages[0]
    first["events"] = [event for page in pages for event in page.get("events") or ()]
    return first


def _published_chain(history: Mapping[str, Any]) -> list[str]:
    """The publication chain in recorded order, ending at the active snapshot."""
    chain: list[str] = []
    events = [item for item in history.get("events") or () if isinstance(item, Mapping)]
    for event in sorted(
        events,
        key=lambda item: (str(item.get("at") or "~"), str(item.get("kind") or "")),
    ):
        if event.get("kind") != "publication":
            continue
        publication = event.get("publication") or {}
        snapshot_id = publication.get("snapshot_id")
        if publication.get("outcome") == "published" and snapshot_id:
            if snapshot_id not in chain:
                chain.append(str(snapshot_id))
    return chain


def _diff_snapshots(
    older: Sequence[Mapping[str, Any]], newer: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """What changed between two readings, assertion by assertion.

    A reading whose content digest moved is compared with the comparison
    module, so a changed limit reads as the check that failed rather than as
    two unrelated statements. A reading whose content is identical is counted
    as unchanged and not reported per assertion.
    """

    def index(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
        # One read per assertion — the revision that governs it — so a
        # snapshot holding several revisions of a claim is compared by what it
        # says now, not by whichever row happens to be listed first.
        by_owner: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            owner = _as_record_key(_ident(row.get("assertion")), "ontology_assertion")
            if owner:
                by_owner.setdefault(owner, []).append(dict(row))
        found: dict[str, dict[str, Any]] = {}
        for owner, candidates in by_owner.items():
            if len(candidates) == 1:
                found[owner] = candidates[0]
                continue
            # The governing revision is the approved one, or the highest
            # unsuperseded reading when none is approved. Supersession is
            # reported separately from this diff, so none is excluded here.
            state = (
                "approved"
                if any(
                    str(row.get("review_state") or "") == "approved"
                    for row in candidates
                )
                else ""
            )
            chosen = governing_revision(
                candidates, {"assertion_key": owner, "review_state": state}
            )
            if chosen is not None:
                found[owner] = chosen
        return found

    before, after = index(older), index(newer)
    shared = sorted(set(before) & set(after))
    changed: list[dict[str, Any]] = []
    incomparable: list[str] = []
    identical = 0
    for identifier in shared:
        left, right = before[identifier], after[identifier]
        entry: dict[str, Any] = {
            "assertion": identifier,
            "label": _label(right.get("statement")),
            "revision_before": _revision_id(left) or None,
            "revision_after": _revision_id(right) or None,
            "edition_before": _mapping(left.get("metadata")).get("edition"),
            "edition_after": _mapping(right.get("metadata")).get("edition"),
        }
        if left.get("content_sha256") and left.get("content_sha256") == right.get(
            "content_sha256"
        ):
            identical += 1
            continue
        entry.update(_compare_readings(left, right))
        if not entry.get("comparable"):
            incomparable.append(identifier)
        changed.append(entry)
    return {
        "added": sorted(set(after) - set(before)),
        "removed": sorted(set(before) - set(after)),
        "changed": changed[:MAX_LINEAGE_DIFFS],
        "changed_total": len(changed),
        "unchanged": identical,
        "incomparable": incomparable[:MAX_LINEAGE_DIFFS],
        "truncated": len(changed) > MAX_LINEAGE_DIFFS,
    }


def _compare_readings(
    left: Mapping[str, Any], right: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare two readings of one requirement through the comparison module."""
    from open_notebook.ontology import comparison

    sides = []
    for row in (left, right):
        payload = _mapping(row.get("metadata"))
        sides.append(
            {
                "assertion": {
                    "subject": payload.get("subject") or row.get("subject"),
                    "predicate": payload.get("predicate") or row.get("predicate"),
                    "metadata": payload,
                },
                "revision": {**payload, "statement": row.get("statement")},
            }
        )
    try:
        result = comparison.compare_assertions(sides[0], sides[1])
    except InvalidInputError as error:
        return {"comparable": False, "reason": _short(error), "comparison": None}
    return {"comparable": True, "reason": None, "comparison": _canonical(result)}


async def lineage(
    corpus_id: str,
    notebook_ids: Sequence[str] | None,
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    """One snapshot's publication chain, with a diff per consecutive step.

    The chain comes from the append-only publication rows
    (:func:`review.snapshot_history`), not from the snapshots' own links, so a
    publication that never reached the pointer still appears in order. The
    supersessions are listed beside the diffs because a superseded revision
    explains why a reading changed.
    """
    scope = await repository.resolve_scope(corpus_id, notebook_ids)
    if not scope.sources:
        raise InvalidInputError(
            "none of the selected notebooks reaches a live ontology binding, so "
            "there is no lineage to read"
        )
    corpus, pinned = await _snapshot(scope.corpus_id, snapshot_id)
    history = await _history(scope.corpus_id, list(scope.notebooks))
    chain = _published_chain(history)
    pinned_id = str(pinned.get("id") or pinned.get("key"))
    if pinned_id in chain:
        chain = chain[: chain.index(pinned_id) + 1]
    supersessions = [
        {
            "assertion": str((event.get("supersession") or {}).get("assertion") or ""),
            "superseded_revision": (event.get("supersession") or {}).get(
                "superseded_revision"
            ),
            "replacement_revision": (event.get("supersession") or {}).get(
                "replacement_revision"
            ),
            "snapshot_id": (event.get("supersession") or {}).get("snapshot_id"),
        }
        for event in history.get("events") or ()
        if isinstance(event, Mapping) and event.get("kind") == "supersession"
    ]
    supersessions.sort(
        key=lambda item: (
            item["assertion"],
            str(item.get("superseded_revision") or ""),
        )
    )
    diffs = []
    for older_id, newer_id in zip(chain, chain[1:]):
        older = await repository.read_snapshot_items(older_id, list(scope.notebooks))
        newer = await repository.read_snapshot_items(newer_id, list(scope.notebooks))
        diffs.append(
            {
                "from_snapshot": older_id,
                "to_snapshot": newer_id,
                **_diff_snapshots(
                    older.get("ontology_assertion_revision") or (),
                    newer.get("ontology_assertion_revision") or (),
                ),
            }
        )
    active = corpus.get("active_snapshot_id") or corpus.get("active_snapshot")
    return {
        "format": GRAPH_FORMAT,
        "corpus_id": scope.corpus_id,
        "snapshot_id": pinned_id,
        "active_snapshot_id": str(active) if active else None,
        "reproduced_active_snapshot": history.get("reproduced_active_snapshot"),
        "chain": chain,
        "supersessions": supersessions,
        "diffs": diffs,
        "limits": {"diffs_per_step": MAX_LINEAGE_DIFFS},
    }


__all__ = (
    "GRAPH_FORMAT",
    "GRAPH_MAX_NODES",
    "GROUPS",
    "ID_PREFIXES",
    "MAX_DEPTH",
    "MODES",
    "NODE_KINDS",
    "RELATIONS",
    "Projection",
    "applicability_view",
    "governing_revision",
    "graph",
    "kind_of",
    "lineage",
    "project",
    "relation",
)
