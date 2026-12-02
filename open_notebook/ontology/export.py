"""Deterministic RDF export of one published ontology snapshot.

The export is what downstream tooling (Open Ontologies, review, diffing)
consumes, so it must be reproducible: the same snapshot always produces the
same bytes, in the same order, with the same digests. Nothing here reads the
current database state: only the exact records of the snapshot are exported,
so a later publish never changes an earlier export.

Four Turtle documents are produced:

``base.ttl``
    The baseline the candidate is compared against: the parent snapshot's
    candidate when the snapshot has one, otherwise an empty baseline. It is
    produced only when a caller asks for it.
``candidate.ttl``
    The snapshot's assertions, revisions, evidence and review state.
``shapes.ttl``
    The SHACL shapes of the snapshot's shapes version. They are about the
    records of this export (a quote digest, a review state), which is why they
    are validated against the records rather than against the asserted graph:
    the asserted graph is what the reasoning profile reads.
``schema.ttl``
    The TBox: the ontology axioms the snapshot asserts (a class hierarchy, a
    domain or range axiom, a sub-property axiom). They are separated because
    they are what a reasoning profile reads directly: a change to one of them
    changes conclusions about instance records that did not change, and the
    semantic review must show that change.

Alongside them a manifest records the snapshot ids, scope, versions and the
SHA-256 digest of every document.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.ontology.models import canonical_json, sha256_text
from open_notebook.ontology.repository import SHAPES_VERSION

#: Prefix used for every exported ontology record.
RACN = "urn:racn:"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"

PREFIXES: tuple[tuple[str, str], ...] = (
    ("racn", RACN),
    ("rdf", "http://www.w3.org/1999/02/22-rdf-syntax-ns#"),
    ("rdfs", "http://www.w3.org/2000/01/rdf-schema#"),
    ("owl", "http://www.w3.org/2002/07/owl#"),
    ("xsd", "http://www.w3.org/2001/XMLSchema#"),
    ("sh", "http://www.w3.org/ns/shacl#"),
    ("prov", "http://www.w3.org/ns/prov#"),
)

KNOWN_NAMESPACES = tuple(uri for _, uri in PREFIXES)

#: Statements that are unreviewed drafts: exported as candidates only.
UNREVIEWED_STATES = frozenset({"proposed", "draft", "needs_review"})

#: Fields never exported as literals: links are exported as references.
LINK_FIELDS = frozenset(
    {
        "id",
        "corpus",
        "source",
        "asset",
        "segment",
        "passage",
        "assertion",
        "revision",
        "parent_snapshot",
        "baseline_snapshot",
        "snapshot",
        "family",
        "edition",
        "part",
        "from_assertion",
        "to_assertion",
        "supersedes",
    }
)

#: Timestamps are excluded so an export stays byte-identical across runs.
VOLATILE_FIELDS = frozenset({"created", "updated", "published_at"})

#: Predicates whose statements are ontology axioms (the TBox) rather than
#: statements about a record. The export separates them into ``schema.ttl`` so a
#: reasoning profile can read them as axioms, and the review can show what a
#: changed axiom does to conclusions about unchanged instance records.
ONTOLOGY_AXIOM_PREDICATES = frozenset(
    {
        "subClassOf",
        "subPropertyOf",
        "domain",
        "range",
        "equivalentClass",
        "equivalentProperty",
        "inverseOf",
        "disjointWith",
        "disjointUnionOf",
        "complementOf",
        "unionOf",
        "intersectionOf",
        "oneOf",
        "onProperty",
        "someValuesFrom",
        "allValuesFrom",
        "hasValue",
        "cardinality",
        "minCardinality",
        "maxCardinality",
    }
)

#: The assertion kinds whose statements are the TBox. Together with an
#: ``rdfs:`` axiom predicate this is what makes an assertion an axiom; no
#: ordinary knowledge type qualifies, so an extracted requirement whose text
#: merely mentions "subClassOf" stays a record.
SCHEMA_ASSERTION_KINDS = frozenset({"ontology_axiom", "tbox"})

#: The one TBox predicate the graph draws. The other axiom predicates are
#: stated in the export's ``schema.ttl`` but have no edge shape a reader can
#: follow between two class nodes, so the graph shows ``subClassOf`` alone
#: rather than inventing a drawing for the rest.
CLASS_HIERARCHY_PREDICATE = "subClassOf"

#: What an export does and does not say about the evidence it cites. It is
#: written into every manifest, because the export carries locators and
#: digests, never the cited text itself.
SCOPE_STATEMENT = (
    "This export contains ontology records, their evidence locators and digests, "
    "and the ontology axioms the snapshot asserts. It does not contain source "
    "text: cited passages are available only through a live binding and a current "
    "notebook scope in the Open Notebook database."
)


class ExportError(ValueError):
    """The snapshot cannot be exported deterministically."""


@dataclass(frozen=True)
class SnapshotExport:
    """The Turtle documents and their manifest.

    ``base`` is empty when the caller asked for candidate documents only: a
    review always reasons over the *active* snapshot's candidate, so the
    baseline of a parent snapshot is not needed for one.
    """

    base: str
    candidate: str
    shapes: str
    manifest: str
    manifest_data: dict[str, Any] = field(default_factory=dict)
    schema: str = ""

    @property
    def digests(self) -> dict[str, str]:
        return dict(self.manifest_data.get("digests", {}))

    def files(self) -> dict[str, bytes]:
        """The export as the files a caller writes or hands to a verifier."""
        files = {
            "candidate.ttl": self.candidate.encode("utf-8"),
            "shapes.ttl": self.shapes.encode("utf-8"),
            "manifest.json": self.manifest.encode("utf-8"),
        }
        if self.schema:
            files["schema.ttl"] = self.schema.encode("utf-8")
        if self.base:
            files["base.ttl"] = self.base.encode("utf-8")
        return files


def _escape(text: str) -> str:
    """Escape a value for a double-quoted Turtle literal."""
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def _literal(value: Any) -> str | None:
    """Render one field value as a Turtle object, or ``None`` when unsupported."""
    if value is None:
        return None
    if isinstance(value, bool):
        return f'"{"true" if value else "false"}"^^xsd:boolean'
    if isinstance(value, int) and not isinstance(value, bool):
        return f'"{value}"^^xsd:integer'
    if isinstance(value, float):
        return f'"{value!r}"^^xsd:double'
    if isinstance(value, str):
        return f'"{_escape(value)}"'
    # Maps and lists are exported as their canonical JSON text: a shape for
    # them would depend on the record's arbitrary key order.
    return f'"{_escape(json.dumps(value, sort_keys=True))}"^^rdfs:Literal'


def _identifier(value: Any) -> str:
    """Turn a record key or link into an IRI-safe local name."""
    text = str(value).strip()
    if ":" in text:
        table, _, identifier = text.partition(":")
        return f"{table}/{_safe(identifier)}"
    return _safe(text)


def _safe(text: str) -> str:
    """Percent-encode the characters a Turtle local name cannot hold unquoted."""
    safe = []
    for character in text:
        if character.isalnum() or character in "-_.":
            safe.append(character)
        else:
            safe.append(f"%{ord(character):02X}")
    return "".join(safe)


def _iri(key: str) -> str:
    return f"<{RACN}{_identifier(key)}>"


def _field_predicate(name: str) -> str:
    # A field predicate is a declared IRI: ``racn:field/x`` is not valid
    # Turtle (a local name may not start with ``/``), while a full IRI is.
    return f"<{RACN}field/{_safe(name)}>"


def _record_key(record: Mapping[str, Any], table: str) -> str:
    for candidate in (record.get("key"), record.get("id")):
        if candidate:
            return str(candidate)
    raise ExportError(f"{table} record without a key cannot be exported")


def _assertion_subject(record: Mapping[str, Any]) -> str:
    subject = record.get("subject")
    if not isinstance(subject, str) or not subject.strip():
        raise ExportError("an assertion without a subject cannot be exported")
    if subject.startswith(("http://", "https://", "urn:")):
        return f"<{subject}>"
    return f"<{RACN}subject/{_safe(subject)}>"


def _assertion_predicate(record: Mapping[str, Any]) -> str:
    predicate = record.get("predicate")
    if not isinstance(predicate, str) or not predicate.strip():
        raise ExportError("an assertion without a predicate cannot be exported")
    if predicate.startswith(("http://", "https://", "urn:")):
        return f"<{predicate}>"
    return f"<{RACN}predicate/{_safe(predicate)}>"


def _assertion_object(record: Mapping[str, Any]) -> str:
    """The assertion's object: a literal first, then an IRI, then a link."""
    literal = _literal(record.get("object_literal"))
    if literal is not None:
        return literal
    object_iri = record.get("object_iri")
    if isinstance(object_iri, str) and object_iri.strip():
        return (
            f"<{object_iri.strip()}>"
            if object_iri.strip().startswith(("http://", "https://", "urn:"))
            else f"<{RACN}entity/{_safe(object_iri.strip())}>"
        )
    linked = record.get("object_assertion") or record.get("object")
    if linked:
        return _iri(str(linked))
    raise ExportError("an assertion without an object cannot be exported")


def _record_statements(table: str, records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Flatten records into ``<subject> predicate object .`` lines."""
    lines: list[str] = []
    for record in sorted(records, key=lambda row: _record_key(row, table)):
        key = _record_key(record, table)
        subject = _iri(key)
        type_name = f"racn:{_safe(record.get('assertion_kind') or table)}"
        lines.append(f"{subject} a {type_name} .")
        for name in sorted(record):
            if name in LINK_FIELDS or name in VOLATILE_FIELDS or name == "key":
                continue
            value = _literal(record[name])
            if value is None:
                continue
            lines.append(f"{subject} {_field_predicate(name)} {value} .")
        for name in sorted(LINK_FIELDS):
            target = record.get(name)
            if not target or name == "id":
                continue
            lines.append(f"{subject} {_field_predicate(name)} {_iri(str(target))} .")
        if table == "ontology_assertion":
            lines.append(f"{subject} a owl:ClassAssertion .")
    return lines


def is_ontology_axiom(record: Mapping[str, Any]) -> bool:
    """True when an assertion states an ontology axiom rather than a fact."""
    if str(record.get("assertion_kind") or "") in SCHEMA_ASSERTION_KINDS:
        return True
    predicate = str(record.get("predicate") or "")
    return predicate.startswith(RDFS) and predicate.rsplit("#", 1)[-1] in (
        ONTOLOGY_AXIOM_PREDICATES
    )


def _serialise_graph(triples: Iterable[tuple[str, str, str]], comment: str) -> str:
    """A document of one sorted ``<s> <p> <o> .`` line per triple.

    Plain N-Triples: no prefixes and no term abbreviations, so a diff between
    two documents is exactly the changed statement and a reader that is not a
    full Turtle parser (the closure comparison) can still read it.
    """
    lines = [f"# {comment}"]
    for subject, predicate, object_term in sorted(set(triples)):
        lines.append(f"{subject} {predicate} {object_term} .")
    return "\n".join(lines) + "\n"


def _schema_triples(
    records: Sequence[Mapping[str, Any]],
) -> list[tuple[str, str, str]]:
    """The TBox the axioms among ``records`` assert.

    Every axiom is independent of the snapshot it appears in: a class
    hierarchy stated in two different candidates becomes the same two terms,
    so a change to one axiom shows up as a removed and an added statement
    rather than as two unrelated records.
    """
    triples: list[tuple[str, str, str]] = []
    for record in records:
        if not is_ontology_axiom(record):
            continue
        predicate = _assertion_predicate(record)
        object_term = _assertion_object(record)
        triples.append((_assertion_subject(record), predicate, object_term))
    return triples


def _assertion_triples(
    records: Sequence[Mapping[str, Any]], *, include_unreviewed: bool = True
) -> list[str]:
    """One reified statement per assertion.

    ``include_unreviewed`` is false for the baseline: a baseline only asserts
    what was reviewed, while a candidate also shows the drafts awaiting a
    review so a reviewer sees what changed.
    """
    lines: list[str] = []
    for record in sorted(records, key=lambda row: _record_key(row, "assertion")):
        if (
            not include_unreviewed
            and str(record.get("review_state") or "") in UNREVIEWED_STATES
        ):
            continue
        key = _record_key(record, "ontology_assertion")
        statement = _iri(key)
        lines.append(f"{statement} a rdf:Statement .")
        lines.append(f"{statement} rdf:subject {_assertion_subject(record)} .")
        lines.append(f"{statement} rdf:predicate {_assertion_predicate(record)} .")
        lines.append(f"{statement} rdf:object {_assertion_object(record)} .")
        review_state = record.get("review_state")
        if review_state:
            lines.append(
                f'{statement} racn:reviewState "{_escape(str(review_state))}" .'
            )
    return lines


def _document(header: list[str], statements: Iterable[str]) -> str:
    body = sorted(set(statements))
    return "\n".join([*header, *body, ""]).rstrip("\n") + "\n"


def _prefix_header(comment: str) -> list[str]:
    return [
        f"# {comment}",
        *(f"@prefix {name}: <{uri}> ." for name, uri in PREFIXES),
        "",
    ]


def _summarise(records: Iterable[Mapping[str, Any]]) -> str:
    """A deterministic digest over the exported records of one document."""
    return sha256_text(canonical_json([dict(record) for record in records]))


def build_export(
    *,
    corpus_id: str,
    snapshot_id: str,
    scope: Sequence[str],
    mapping_version: str,
    shapes_version: str,
    candidate: Mapping[str, Sequence[Mapping[str, Any]]],
    baseline: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    baseline_kind: str = "derived",
    baseline_snapshot: str | None = None,
    include_base: bool = True,
) -> SnapshotExport:
    """Build the deterministic export of one snapshot.

    ``candidate`` maps ontology tables to their records, as
    :func:`open_notebook.ontology.repository.read_snapshot_items` returns
    them. ``baseline`` is the parent snapshot's records when the caller has
    them; without a parent the baseline document is empty and the manifest
    says so. ``include_base`` is false for the semantic review, which reasons
    over the active snapshot's own candidate document instead of a parent's.
    """
    candidate_tables = {
        table: list(records) for table, records in candidate.items() if records
    }
    baseline_tables = {
        table: list(records) for table, records in (baseline or {}).items() if records
    }
    candidate_assertions = _assertion_partition(candidate_tables)
    baseline_assertions = _assertion_partition(baseline_tables)

    base_statements: list[str] = []
    if include_base:
        for table in sorted(baseline_tables):
            base_statements.extend(_record_statements(table, baseline_tables[table]))
        base_statements.extend(
            _assertion_triples(
                baseline_assertions[0],
                include_unreviewed=False,
            )
        )

    candidate_statements: list[str] = []
    for table in sorted(candidate_tables):
        candidate_statements.extend(_record_statements(table, candidate_tables[table]))
    candidate_statements.extend(
        _assertion_triples(candidate_assertions[0], include_unreviewed=True)
    )

    schema = _serialise_graph(
        [
            *_schema_triples(baseline_assertions[1]),
            *_schema_triples(candidate_assertions[1]),
        ],
        f"Ontology axioms of {snapshot_id}",
    )
    base = (
        _document(
            _prefix_header(f"Baseline of {snapshot_id} ({baseline_kind})"),
            base_statements,
        )
        if include_base
        else ""
    )
    candidate_document = _document(
        _prefix_header(f"Candidate {snapshot_id}"),
        candidate_statements,
    )
    shapes = _document(
        _prefix_header(f"SHACL shapes {shapes_version}"),
        _shape_statements(),
    )

    documents = {
        "candidate.ttl": candidate_document,
        "shapes.ttl": shapes,
        "schema.ttl": schema,
    }
    if include_base:
        documents["base.ttl"] = base
    digests = {name: sha256_text(text) for name, text in sorted(documents.items())}
    manifest_data: dict[str, Any] = {
        "format": "racn-ontology-export/2",
        "corpus_id": corpus_id,
        "snapshot_id": snapshot_id,
        "scope": sorted(str(item) for item in scope),
        "mapping_version": mapping_version,
        "shapes_version": shapes_version,
        "profile": export_profile(),
        "baseline_kind": baseline_kind,
        "baseline_snapshot": baseline_snapshot,
        "documents": sorted(documents),
        "digests": digests,
        "record_digests": {
            "baseline": _summarise(
                record
                for table in sorted(baseline_tables)
                for record in baseline_tables[table]
            ),
            "candidate": _summarise(
                record
                for table in sorted(candidate_tables)
                for record in candidate_tables[table]
            ),
        },
        "table_counts": {
            "baseline": {
                table: len(baseline_tables[table]) for table in sorted(baseline_tables)
            },
            "candidate": {
                table: len(candidate_tables[table])
                for table in sorted(candidate_tables)
            },
        },
        "scope_statement": SCOPE_STATEMENT,
    }
    manifest = (
        json.dumps(manifest_data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )
    return SnapshotExport(
        base=base,
        candidate=candidate_document,
        shapes=shapes,
        manifest=manifest,
        manifest_data=manifest_data,
        schema=schema,
    )


def _assertion_partition(
    tables: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    """Split a snapshot's assertions into its records and its ontology axioms."""
    assertions = list(tables.get("ontology_assertion", []))
    statements = [record for record in assertions if not is_ontology_axiom(record)]
    axioms = [record for record in assertions if is_ontology_axiom(record)]
    return statements, axioms


def _shape_statements() -> list[str]:
    """The SHACL shapes that describe an exported assertion."""
    return [
        "racn:AssertionShape a sh:NodeShape .",
        "racn:AssertionShape sh:targetSubjectsOf rdf:subject .",
        (
            "racn:AssertionShape sh:property "
            "[ sh:path <urn:racn:field/review_state> ; sh:maxCount 1 ] ."
        ),
        (
            "racn:AssertionShape sh:property "
            "[ sh:path rdf:subject ; sh:minCount 1 ; sh:maxCount 1 ] ."
        ),
        (
            "racn:AssertionShape sh:property "
            "[ sh:path rdf:predicate ; sh:minCount 1 ; sh:maxCount 1 ] ."
        ),
        (
            "racn:AssertionShape sh:property "
            "[ sh:path rdf:object ; sh:minCount 1 ; sh:maxCount 1 ] ."
        ),
        "racn:EvidenceShape a sh:NodeShape .",
        "racn:EvidenceShape sh:targetClass racn:ontology_evidence .",
        (
            "racn:EvidenceShape sh:property "
            "[ sh:path <urn:racn:field/quote_sha256> ; sh:pattern "
            '"^[0-9a-f]{64}$" ; sh:minCount 1 ] .'
        ),
    ]


def shapes_version() -> str:
    """The shapes version documented in the export manifest."""
    return SHAPES_VERSION


def export_profile() -> str:
    """The rule profile an export's ontology axioms are meant to be reasoned under."""
    from open_notebook.ontology.semantic_review import PROFILE

    return PROFILE


__all__ = [
    "ExportError",
    "KNOWN_NAMESPACES",
    "PREFIXES",
    "SCOPE_STATEMENT",
    "SnapshotExport",
    "build_export",
    "export_profile",
    "is_ontology_axiom",
    "shapes_version",
]
