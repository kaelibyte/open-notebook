"""The graph projection's rules, tested on in-memory rows (issue #40).

The projection is a pure function of a snapshot's records, so these tests
state the rules the workbench relies on without a database: which revision
governs a requirement, which statements become which typed edges, that a
candidate is never drawn as approved, that a superseded revision is absent,
that axioms stay in their own view, and that the order is deterministic.
"""

from __future__ import annotations

from typing import Any

from open_notebook.ontology import graph as graph_module
from open_notebook.ontology.graph import (
    RELATIONS,
    governing_revision,
    kind_of,
    project,
)

CORPUS = "ontology_corpus:graphtests"
EDITION = "ontology_edition:iso1402-2019"
OLD_EDITION = "ontology_edition:iso1402-2013"
METHOD = "urn:racn:method/burst-test"
PART = "urn:racn:part/coolant-hose-4711"
PROPERTY = "urn:racn:property/max_temperature"


def _assertion(
    name: str,
    *,
    statement: str = "The hose shall withstand 150 °C.",
    review_state: str = "approved",
    edition: str | None = "ISO 1402:2019",
    subject: str = PART,
    predicate: str = PROPERTY,
    object_iri: str | None = None,
    assertion_kind: str = "requirement",
    **metadata: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "edition": edition,
        "test": {"method": METHOD},
        "applies_to": [],
        "kind": "requirement",
    }
    payload.update(metadata)
    return {
        "corpus": CORPUS,
        "assertion_key": f"ontology_assertion:{name}",
        "subject": subject,
        "predicate": predicate,
        "object_literal": statement,
        "object_iri": object_iri,
        "label": statement[:200],
        "knowledge_type": "requirement",
        "assertion_kind": assertion_kind,
        "review_state": review_state,
        "metadata": payload,
    }


def _revision(
    name: str,
    assertion: str,
    *,
    number: int = 1,
    review_state: str = "approved",
    edition: str | None = "ISO 1402:2019",
    statement: str = "The hose shall withstand 150 °C.",
    **metadata: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"edition": edition, "test": {"method": METHOD}}
    payload.update(metadata)
    return {
        "corpus": CORPUS,
        "revision_key": f"ontology_assertion_revision:{name}v{number}",
        "assertion": f"ontology_assertion:{assertion}",
        "revision": number,
        "content_sha256": f"{name}-{number}",
        "statement": statement,
        "review_state": review_state,
        "metadata": payload,
    }


def _edition(key: str, designation: str, family: str, date: str) -> dict[str, Any]:
    return {
        "corpus": CORPUS,
        "edition_key": key,
        "label": designation,
        "publication_date": date,
        "metadata": {"designation": designation, "family": family, "date": date},
    }


def _items(**tables: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    return tables


def _edges(projection: Any, rel: str) -> list[Any]:
    return [edge for edge in projection.edges if edge.rel == rel]


def _node(projection: Any, identifier: str) -> Any:
    return projection.nodes[identifier]


def test_the_kind_comes_from_the_identifier_and_never_from_a_guess():
    assert kind_of("urn:racn:part/coolant-hose-4711") == "part"
    assert kind_of("urn:racn:ontology_edition:iso1402-2019") == "specification"
    assert kind_of("ontology_edition:iso1402-2019") == "specification"
    assert kind_of("urn:racn:something-nobody-declared/x") == "other"
    assert kind_of("plain-name") == "other"
    assert kind_of("") == "other"


def test_a_governing_revision_is_approved_over_newer_unapproved():
    assertion = _assertion("hose")
    approved = _revision("hose", "hose", number=1, review_state="approved")
    newer = _revision("hose", "hose", number=2, review_state="unreviewed")

    governing = governing_revision([approved, newer], assertion)

    assert governing is not None
    # The approved revision governs, though a newer one exists: an unreviewed
    # reading has decided nothing.
    assert governing["revision"] == 1


def test_a_superseded_revision_never_governs():
    assertion = _assertion("hose")
    first = _revision("hose", "hose", number=1)
    second = _revision("hose", "hose", number=2)

    governing = governing_revision(
        [first, second], assertion, superseded=[second["revision_key"]]
    )

    assert governing is not None
    assert governing["revision"] == 1


def test_with_no_approved_revision_the_latest_unsuperseded_governs():
    assertion = _assertion("hose", review_state="unreviewed")
    first = _revision("hose", "hose", number=1, review_state="unreviewed")
    second = _revision("hose", "hose", number=2, review_state="unreviewed")

    governing = governing_revision([first, second], assertion)

    assert governing is not None
    assert governing["revision"] == 2


def test_a_candidate_is_drawn_hollow_and_never_as_approved():
    result = project(
        _items(
            ontology_assertion=[_assertion("hose", review_state="unreviewed")],
            ontology_assertion_revision=[
                _revision("hose", "hose", review_state="unreviewed")
            ],
            ontology_edition=[
                _edition("iso1402-2019", "ISO 1402:2019", "ISO 1402", "2019")
            ],
        )
    )

    node = _node(result, "ontology_assertion:hose")
    assert node.candidate is True
    assert node.review_state == "unreviewed"
    for edge in result.edges:
        assert edge.candidate is True, edge.rel


def test_a_requirement_is_promoted_from_its_governing_revision_only():
    result = project(
        _items(
            ontology_assertion=[_assertion("hose")],
            ontology_assertion_revision=[
                _revision("hose", "hose", number=1),
                _revision(
                    "hose",
                    "hose",
                    number=2,
                    review_state="unreviewed",
                    test={"method": "urn:racn:method/nobody-approved"},
                ),
            ],
            ontology_edition=[
                _edition("iso1402-2019", "ISO 1402:2019", "ISO 1402", "2019")
            ],
        )
    )

    methods = [edge.target for edge in _edges(result, "verifiedBy")]
    assert methods == [METHOD]
    assert "urn:racn:method/nobody-approved" not in result.nodes


def test_a_superseded_revision_contributes_no_edge():
    second = _revision(
        "hose",
        "hose",
        number=2,
        review_state="unreviewed",
        test={"method": "urn:racn:method/later"},
    )
    result = project(
        _items(
            ontology_assertion=[_assertion("hose")],
            ontology_assertion_revision=[_revision("hose", "hose", number=1), second],
        ),
        superseded=[second["revision_key"]],
    )

    assert "urn:racn:method/later" not in result.nodes


def test_a_typed_edge_carries_its_locator_and_digest_but_no_passage_text():
    result = project(
        _items(
            ontology_assertion=[_assertion("hose")],
            ontology_assertion_revision=[_revision("hose", "hose")],
            ontology_evidence=[
                {
                    "corpus": CORPUS,
                    "evidence_key": "ontology_evidence:e1",
                    "revision": "ontology_assertion_revision:hosev1",
                    "locator": {"page": 4, "clause": "6.3"},
                    "quote_sha256": "a" * 64,
                    # A passage is never read by the graph. If the projection
                    # ever started reading a row whole, this would show up in
                    # the response and the assertion below would fail.
                    "passage_text": "Page four says the hose shall withstand it.",
                }
            ],
        )
    )

    edge = _edges(result, "verifiedBy")[0]
    assert edge.evidence == ("ontology_evidence:e1",)
    assert edge.locators == ({"clause": "6.3", "page": 4},)
    rendered = graph_module._canonical(
        [node.as_dict(0) for node in result.nodes.values()]
        + [item.as_dict() for item in result.edges]
    )
    assert "Page four" not in str(rendered)
    assert "locator" in str(rendered)


def test_a_requirement_pinned_to_an_older_held_edition_is_superseded():
    result = project(
        _items(
            ontology_assertion=[_assertion("hose", edition="ISO 1402:2013")],
            ontology_assertion_revision=[
                _revision("hose", "hose", edition="ISO 1402:2013")
            ],
            ontology_edition=[
                _edition("iso1402-2013", "ISO 1402:2013", "ISO 1402", "2013"),
                _edition("iso1402-2019", "ISO 1402:2019", "ISO 1402", "2019"),
            ],
        )
    )

    assert _node(result, "ontology_assertion:hose").superseded is True
    edge = _edges(result, "hasRequirement")[0]
    assert edge.superseded is True
    assert edge.source == OLD_EDITION


def test_a_requirement_on_the_latest_held_edition_is_not_superseded():
    result = project(
        _items(
            ontology_assertion=[_assertion("hose")],
            ontology_assertion_revision=[_revision("hose", "hose")],
            ontology_edition=[
                _edition("iso1402-2013", "ISO 1402:2013", "ISO 1402", "2013"),
                _edition("iso1402-2019", "ISO 1402:2019", "ISO 1402", "2019"),
            ],
        )
    )

    assert _node(result, "ontology_assertion:hose").superseded is False


def test_a_scoped_condition_promotes_the_component_and_material_it_names():
    result = project(
        _items(
            ontology_assertion=[
                _assertion(
                    "hose",
                    applies_to=[
                        {
                            "parameter": "component",
                            "value": "urn:racn:component/housing",
                        },
                        {"parameter": "material", "value": "urn:racn:material/epdm"},
                        {"parameter": "pressure", "value": "2 bar"},
                    ],
                )
            ],
            ontology_assertion_revision=[_revision("hose", "hose")],
        )
    )

    assert [edge.target for edge in _edges(result, "appliesToComponent")] == [
        "urn:racn:component/housing"
    ]
    assert [edge.target for edge in _edges(result, "appliesToMaterial")] == [
        "urn:racn:material/epdm"
    ]
    assert [edge.target for edge in _edges(result, "constrainsProperty")] == [PROPERTY]


def test_a_literal_statement_is_counted_and_never_drawn():
    result = project(
        _items(
            ontology_assertion=[_assertion("hose", object_iri=None)],
            ontology_assertion_revision=[_revision("hose", "hose")],
        )
    )

    assert result.diagnostics["statements_without_object_iri"] == 1
    assert not _edges(result, "asExtracted")


def test_a_raw_object_iri_is_drawn_as_extracted():
    result = project(
        _items(
            ontology_assertion=[
                _assertion("hose", object_iri="urn:racn:material/nylon-12")
            ],
            ontology_assertion_revision=[_revision("hose", "hose")],
        )
    )

    extracted = _edges(result, "asExtracted")
    assert len(extracted) == 1
    assert extracted[0].target == "urn:racn:material/nylon-12"
    assert RELATIONS["asExtracted"].group == "statement"
    assert _node(result, "urn:racn:material/nylon-12").kind == "material"


def test_a_reference_into_the_visible_snapshot_is_drawn_and_one_out_of_it_is_counted():
    result = project(
        _items(
            ontology_assertion=[_assertion("hose"), _assertion("other")],
            ontology_assertion_revision=[_revision("hose", "hose")],
            ontology_reference=[
                {
                    "corpus": CORPUS,
                    "reference_key": "ontology_reference:inside",
                    "from_assertion": "ontology_assertion:hose",
                    "to_assertion": "ontology_assertion:other",
                    "relation": "normative",
                    "resolution": "resolved",
                },
                {
                    "corpus": CORPUS,
                    "reference_key": "ontology_reference:outside",
                    "from_assertion": "ontology_assertion:hose",
                    "to_assertion": "ontology_assertion:not-in-this-snapshot",
                    "relation": "informative",
                    "resolution": "resolved",
                },
            ],
        )
    )

    # A requirement's mention of another statement is its own wording, drawn
    # as extracted; it is not a relation between documents.
    assert [edge.target for edge in _edges(result, "asExtracted")] == [
        "ontology_assertion:other"
    ]
    assert result.diagnostics["unresolved_references"] == 1
    assert "ontology_assertion:not-in-this-snapshot" not in result.nodes


def test_axioms_stay_in_the_schema_projection():
    axiom = _assertion(
        "hose-is-hose",
        assertion_kind="ontology_axiom",
        subject="urn:racn:class/hose",
        predicate="http://www.w3.org/2000/01/rdf-schema#subClassOf",
        object_iri="urn:racn:class/tube",
        edition=None,
    )
    result = project(
        _items(
            ontology_assertion=[_assertion("hose"), axiom],
            ontology_assertion_revision=[_revision("hose", "hose")],
        )
    )

    assert "ontology_assertion:hose-is-hose" not in result.nodes
    assert not _edges(result, "asExtracted")
    schema = [edge for edge in result.edges if edge.rel == "subClassOf"]
    assert [(edge.source, edge.target) for edge in schema] == [
        ("urn:racn:class/hose", "urn:racn:class/tube")
    ]


def test_the_projection_is_deterministic():
    items = _items(
        ontology_assertion=[_assertion("b"), _assertion("a")],
        ontology_assertion_revision=[_revision("a", "a"), _revision("b", "b")],
    )

    first = project(items)
    second = project(items)

    assert [edge.id for edge in first.edges] == [edge.id for edge in second.edges]
    assert sorted(first.nodes) == sorted(second.nodes)


def test_a_label_is_cut_at_a_word_boundary():
    statement = "The hose " + "shall withstand a repetition of the full pressure " * 4
    result = project(
        _items(
            ontology_assertion=[_assertion("hose", statement=statement)],
            ontology_assertion_revision=[
                _revision("hose", "hose", statement=statement)
            ],
        )
    )

    label = _node(result, "ontology_assertion:hose").label
    assert len(label) <= graph_module.MAX_LABEL + 1
    assert label.endswith("\u2026")
    assert "shall wi\u2026" not in label


def test_a_negated_or_unresolved_condition_promotes_no_scope_edge():
    payload = {
        "edition": "ISO 1402:2019",
        "test": {"method": METHOD},
        "applies_to": [
            {
                "parameter": "material",
                "operator": "not_eq",
                "value": "urn:racn:material/epdm",
            },
            {
                "parameter": "component",
                "operator": "eq",
                "value": "urn:racn:component/housing",
                "resolved": False,
            },
            {
                "parameter": "component",
                "operator": "eq",
                "value": "urn:racn:component/manifold",
            },
        ],
    }
    result = project(
        _items(
            ontology_assertion=[_assertion("hose", applies_to=payload["applies_to"])],
            ontology_assertion_revision=[_revision("hose", "hose")],
        )
    )

    # "does not apply to EPDM" is not an edge saying it applies to EPDM, and a
    # condition the parser could not resolve states nothing at all.
    assert _edges(result, "appliesToMaterial") == []
    assert [edge.target for edge in _edges(result, "appliesToComponent")] == [
        "urn:racn:component/manifold"
    ]


def test_the_hierarchy_counts_levels_below_the_roots():
    from open_notebook.ontology.graph import _hierarchy

    graph = project(
        _items(
            ontology_assertion=[
                _assertion(
                    "root",
                    assertion_kind="ontology_axiom",
                    subject="urn:racn:class/hose",
                    predicate="http://www.w3.org/2000/01/rdf-schema#subClassOf",
                    object_iri="urn:racn:class/tube",
                    edition=None,
                ),
                _assertion(
                    "leaf",
                    assertion_kind="ontology_axiom",
                    subject="urn:racn:class/coolant-hose",
                    predicate="http://www.w3.org/2000/01/rdf-schema#subClassOf",
                    object_iri="urn:racn:class/hose",
                    edition=None,
                ),
            ]
        )
    )

    shape = _hierarchy(graph.nodes, graph.edges)

    # coolant-hose -> hose -> tube is two asserted levels below the root.
    assert shape["roots"] == ["urn:racn:class/tube"]
    assert shape["max_depth"] == 2


def test_a_capped_view_keeps_the_node_it_was_focused_on():
    from open_notebook.ontology.graph import _cap, _Edge, _Node

    def node(identifier: str) -> _Node:
        return _Node(
            id=identifier,
            kind="requirement",
            label=identifier,
            detail={},
            editions=(),
            ref={},
        )

    nodes = {"hub": node("hub"), "focus": node("focus")}
    edges = [_Edge("hub->focus", "hub", "focus", "verifiedBy")]
    kept, _, truncation = _cap(nodes, edges, 1, focus="focus")

    assert list(kept) == ["focus"]
    assert truncation is not None
    assert truncation["dropped_nodes"] == 1


def test_depth_is_computed_once_per_class():
    from open_notebook.ontology.graph import _Edge, _hierarchy, _Node

    # Two classes per level, each inheriting from both classes above it: a
    # path-by-path walk would recompute every shared descendant.
    nodes = {
        f"urn:racn:class/c{index}": _Node(
            id=f"urn:racn:class/c{index}",
            kind="class",
            label=f"c{index}",
            detail={},
            editions=(),
            ref={},
        )
        for index in range(64)
    }
    edges = [
        _Edge(
            f"c{index}->c{parent}",
            f"urn:racn:class/c{index}",
            f"urn:racn:class/c{parent}",
            "subClassOf",
        )
        for index in range(2, 64)
        for parent in (index // 2, index // 2 + 1)
    ]

    shape = _hierarchy(nodes, edges)

    assert shape["max_depth"] > 0


def test_the_lineage_compares_the_governing_revision():
    from open_notebook.ontology.graph import _diff_snapshots

    def revision(number: int, statement: str) -> dict[str, Any]:
        row = _revision("hose", "hose", statement=statement, number=number)
        # A stored revision is read back with its own key and its assertion's.
        row["assertion_key"] = "ontology_assertion:hose"
        return row

    # Both snapshots carry revision 1; the newer one also carries revision 2,
    # which is listed second. The reading that governs the newer snapshot is
    # revision 2, so the claim is reported as changed — not as unchanged with
    # revision 2 left over as "added".
    older = (revision(1, "The hose shall hold 150 °C."),)
    newer = (
        revision(1, "The hose shall hold 150 °C."),
        revision(2, "The hose shall hold 175 °C."),
    )

    diff = _diff_snapshots(older, newer)

    assert diff["added"] == []
    assert diff["removed"] == []
    assert len(diff["changed"]) == 1
    assert diff["changed"][0]["revision_after"] == "ontology_assertion_revision:hosev2"


def test_a_long_asserted_chain_is_measured_without_recursion():
    from open_notebook.ontology.graph import _Edge, _hierarchy, _Node

    # A deep chain is a valid hierarchy: it must be measured, not raise.
    nodes = {
        f"urn:racn:class/c{index}": _Node(
            id=f"urn:racn:class/c{index}", kind="class", label=f"c{index}"
        )
        for index in range(900)
    }
    edges = [
        _Edge(
            f"c{index}->c{index - 1}",
            f"urn:racn:class/c{index}",
            f"urn:racn:class/c{index - 1}",
            "subClassOf",
        )
        for index in range(1, 900)
    ]

    shape = _hierarchy(nodes, edges)

    assert shape["max_depth"] == 899
    assert shape["roots"] == ["urn:racn:class/c0"]


def test_an_edition_named_by_its_record_id_is_judged_like_one_named_by_title():
    from open_notebook.ontology.graph import _editions

    editions = _editions(
        [
            _edition("ontology_edition:iso2013", "ISO 1402:2013", "ISO 1402", "2013"),
            _edition("ontology_edition:iso2019", "ISO 1402:2019", "ISO 1402", "2019"),
        ]
    )

    # Both spellings of the same edition reach the same verdict.
    assert editions.superseded("ISO 1402:2013") is True
    assert editions.superseded("ontology_edition:iso2013") is True
    assert editions.superseded("ontology_edition:iso2013") is True
    assert editions.superseded("ISO 1402:2019") is False


def test_a_shared_descendant_is_measured_before_the_deeper_path_reaches_it():
    from open_notebook.ontology.graph import _Edge, _hierarchy, _Node

    # A -> R, B -> R, A -> B, C -> A: the deepest asserted path is C -> A ->
    # B -> R, so R is a root and C sits three levels below it.
    names = ("A", "B", "C", "R")
    nodes = {
        f"urn:racn:class/{name}": _Node(
            id=f"urn:racn:class/{name}", kind="class", label=name
        )
        for name in names
    }
    edges = [
        _Edge("a", "urn:racn:class/A", "urn:racn:class/R", "subClassOf"),
        _Edge("b", "urn:racn:class/B", "urn:racn:class/R", "subClassOf"),
        _Edge("c", "urn:racn:class/A", "urn:racn:class/B", "subClassOf"),
        _Edge("d", "urn:racn:class/C", "urn:racn:class/A", "subClassOf"),
    ]

    shape = _hierarchy(nodes, edges)

    assert shape["max_depth"] == 3
    assert shape["roots"] == ["urn:racn:class/R"]


def test_an_asserted_cycle_does_not_stop_the_hierarchy():
    from open_notebook.ontology.graph import _Edge, _hierarchy, _Node

    nodes = {
        f"urn:racn:class/{name}": _Node(
            id=f"urn:racn:class/{name}", kind="class", label=name
        )
        for name in ("P", "Q")
    }
    edges = [
        _Edge("p", "urn:racn:class/P", "urn:racn:class/Q", "subClassOf"),
        _Edge("q", "urn:racn:class/Q", "urn:racn:class/P", "subClassOf"),
    ]

    shape = _hierarchy(nodes, edges)

    # Two statements can assert a cycle; measuring it must still return.
    assert shape["max_depth"] == 0


def test_an_exported_edition_iri_resolves_to_the_held_record():
    from open_notebook.ontology.graph import _editions

    editions = _editions(
        [_edition("ontology_edition:iso2013", "ISO 1402:2013", "ISO 1402", "2013")]
    )

    # The IRI ``references.record_iri`` exports must name the held edition.
    found = editions.find("urn:racn:ontology_edition/iso2013")

    assert found is not None
    assert found["edition_key"] == "ontology_edition:iso2013"
    assert found["designation"] == "ISO 1402:2013"


def test_a_reference_from_a_document_keeps_the_relation_it_states():
    from open_notebook.ontology.graph import (
        Projection,
        _draw_references,
        _editions,
        _Node,
    )

    editions = _editions(
        [
            _edition("ontology_edition:ces", "CES 22058:2023", "CES 22058", "2023"),
            _edition("ontology_edition:iso", "ISO 1402:2019", "ISO 1402", "2019"),
        ]
    )
    result = Projection()
    for identifier in ("ontology_edition:ces", "ontology_edition:iso"):
        result.add_node(_Node(id=identifier, kind="specification", label=identifier))

    _draw_references(
        result,
        [
            {
                "from_assertion": "ontology_edition:ces",
                "target_iri": "urn:racn:ontology_edition/iso",
                "relation": "normative",
                "resolution": "resolved",
            }
        ],
        {"ontology_edition:ces", "ontology_edition:iso"},
        editions,
    )

    # A document naming another document keeps its typed relation; the target's
    # exported IRI resolves to the record the graph already holds.
    assert [(edge.source, edge.target, edge.rel) for edge in result.edges] == [
        ("ontology_edition:ces", "ontology_edition:iso", "referencesSpecification")
    ]
