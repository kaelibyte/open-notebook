"""Scoped retrieval, the evidence registry and citation checking (issue #23).

Every test here runs against a real SurrealDB v2 (see ``conftest.py``) because
what is under test is the scope: which evidence a set of notebooks reaches, at
which snapshot, and what happens when a binding is deleted, unlinked or
replaced between the answer and the citation. The fixtures are synthetic: a
coolant-hose standard with two editions, an exact clause, a table row, an
unreviewed candidate and a link between two requirements for the graph hop.
"""

from __future__ import annotations

from typing import Any

import pytest

from open_notebook.exceptions import (
    ConfigurationError,
    InvalidInputError,
    NotFoundError,
)
from open_notebook.ontology import repository as repo
from open_notebook.ontology import retrieval
from open_notebook.ontology.models import (
    StagedItem,
    canonical_json,
    make_key,
    sha256_text,
)
from open_notebook.ontology.retrieval import RetrievalScope
from tests.ontology import appsbuilder as fx
from tests.ontology import dbsupport

pytestmark = pytest.mark.usefixtures("surreal")

CORPUS = "ontology_corpus:retrievaltests"
ISO_2019 = "ISO 1402:2019"


# --------------------------------------------------------------------------
# Fixture: one published snapshot


class _Corpus:
    def __init__(self, seed: dict[str, str]) -> None:
        self.seed = seed
        self.source = ""
        self.items: list[StagedItem] = []
        self.snapshot = ""
        self.requirements: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, str] = {}
        self.assertion_keys: dict[str, str] = {}

    def notebook(self, name: str = "notebook_a") -> str:
        return self.seed[name]

    def evidence_id(self, name: str) -> str:
        """The staged evidence record's id (its key survives link rewriting)."""
        return str(self.keys[name])


def _build() -> _Corpus:
    seed = dbsupport.seed_notebooks_and_sources()
    dbsupport.run(repo.create_corpus("Retrieval test", corpus_key=CORPUS))
    corpus = _Corpus(seed)
    asset_text = b"synthetic coolant-hose standard"
    asset = make_key("ontology_source_asset", CORPUS, sha256_text("asset"))
    source = seed["source_a"]
    binding = make_key("ontology_source_binding", CORPUS, source, asset)
    extraction = make_key("ontology_extraction", CORPUS, source, asset, "parser")
    digest = sha256_text(asset_text.decode())
    corpus.source = source
    corpus.items.extend(
        [
            StagedItem(
                "ontology_source_asset",
                {
                    "corpus": CORPUS,
                    "asset_key": make_key("ontology_source_asset", CORPUS, "a"),
                    "sha256": digest,
                    "size_bytes": len(asset_text),
                    "media_type": "application/pdf",
                    "label": "Coolant hose standard",
                    "metadata": {"manifest_key": "spec.pdf"},
                },
                key=asset,
            ),
            StagedItem(
                "ontology_source_binding",
                {
                    "corpus": CORPUS,
                    "binding_key": binding,
                    "source": source,
                    "asset": asset,
                    "asset_sha256": digest,
                    "source_sha256": digest,
                    "status": "active",
                },
                key=binding,
            ),
            StagedItem(
                "ontology_extraction",
                {
                    "corpus": CORPUS,
                    "extraction_key": extraction,
                    "source": source,
                    "asset": asset,
                    "binding": binding,
                    "status": "complete",
                    "parser": "synthetic",
                    "parser_version": "1",
                },
                key=extraction,
            ),
            StagedItem(
                "ontology_spec_family",
                {
                    "corpus": CORPUS,
                    "family_key": make_key("ontology_spec_family", CORPUS, "ISO 1402"),
                    "label": "ISO 1402",
                    "metadata": {"designation": "ISO 1402"},
                },
            ),
            fx.edition_item(corpus=CORPUS, designation=ISO_2019, family="ISO 1402"),
            fx.edition_item(
                corpus=CORPUS, designation="ISO 1402:2015", family="ISO 1402"
            ),
        ]
    )

    cases: dict[str, dict[str, Any]] = {
        # An exact clause, with a limit the query names.
        "temperature": dict(
            statement="The hose shall resist a continuous coolant temperature "
            "of 120 °C for 1000 h without swelling.",
            edition=ISO_2019,
            locator={"page": 1, "clause": "4.2.1.1", "bbox": [72, 190, 400, 206]},
        ),
        # A fuzzy keyword hit: the query's words, but not its target.
        "flexibility": dict(
            statement="The hose shall stay flexible at low ambient temperatures.",
            edition=ISO_2019,
            locator={"page": 1, "clause": "4.3.2"},
        ),
        # An unreviewed candidate about the same limit, on another page.
        "candidate": dict(
            statement="The coolant temperature limit is under review for 2026.",
            edition=ISO_2019,
            review_state="unreviewed",
            locator={"page": 2, "clause": "7.1"},
        ),
        # A table row with a row and column label.
        "table": dict(
            statement="Torque (Nm): 18",
            edition="ISO 1402:2015",
            locator={
                "page": 2,
                "table": "Table 2",
                "row": 1,
                "row_label": "DN8",
                "column": "Torque (Nm)",
            },
        ),
        # A requirement of a method edition the corpus also holds, with no
        # word in common with the temperature requirement.
        "pressure": dict(
            statement="The assembly shall not leak above 2 bar.",
            edition="ISO 1402:2015",
            locator={"page": 2, "clause": "5"},
        ),
    }
    for name, case in cases.items():
        requirement = fx.requirement(
            corpus=CORPUS,
            name=name,
            statement=case["statement"],
            edition=case.get("edition"),
            review_state=case.get("review_state", "approved"),
            locator=case["locator"],
            source=source,
        )
        corpus.requirements[name] = requirement
        # The staged evidence record: content-addressed (no explicit key) like
        # every record an import stages, so its id is its content key.
        evidence_record = {**requirement["evidence"], "asset": asset}
        corpus.keys[name] = make_key(
            "ontology_evidence", CORPUS, canonical_json(evidence_record)
        )
        corpus.assertion_keys[name] = make_key(
            "ontology_assertion",
            CORPUS,
            canonical_json(requirement["assertion"]),
        )
        corpus.items.extend(
            [
                StagedItem("ontology_assertion", requirement["assertion"]),
                StagedItem("ontology_assertion_revision", requirement["revision"]),
                StagedItem("ontology_evidence", evidence_record),
            ]
        )
    # A typed reference from the pressure requirement to the temperature one,
    # so the graph expansion has something to follow.
    corpus.items.append(
        StagedItem(
            "ontology_reference",
            {
                "corpus": CORPUS,
                "reference_key": make_key(
                    "ontology_reference", CORPUS, "pressure", "temperature"
                ),
                "from_assertion": corpus.requirements["pressure"]["assertion"][
                    "assertion_key"
                ],
                "to_assertion": corpus.requirements["temperature"]["assertion"][
                    "assertion_key"
                ],
                "relation": "informative",
                "resolution": "resolved",
                "locator": {"page": 2, "clause": "5"},
            },
        )
    )
    corpus.snapshot = dbsupport.run(
        _stage_and_publish(corpus.items, [corpus.notebook()])
    )
    return corpus


async def _stage_and_publish(
    items: list[StagedItem], notebooks: list[str], *, previous: str | None = None
) -> str:
    result = await repo.stage_batch(
        CORPUS,
        notebooks,
        items,
        expected_item_count=len(items),
        batch_index=1 if previous is None else 2,
        parent_snapshot=previous,
        baseline_snapshot=previous,
    )
    snapshot = str(result["snapshot_id"])
    await repo.publish_snapshot(
        CORPUS,
        snapshot,
        notebook_ids=notebooks,
        expected_item_count=len(items),
        expected_binding_generation=0 if previous is None else 1,
        expected_previous_snapshot=previous,
    )
    return snapshot


@pytest.fixture()
def corpus() -> _Corpus:
    return _build()


def _scope(
    corpus: _Corpus, notebook: str | None = None, **kwargs: Any
) -> RetrievalScope:
    return RetrievalScope(
        corpus=CORPUS,
        notebook_ids=[notebook or corpus.notebook()],
        **kwargs,
    )


def _retrieve(corpus: _Corpus, query: str, **kwargs: Any) -> retrieval.EvidenceRegistry:
    return dbsupport.run(retrieval.retrieve_evidence(_scope(corpus, **kwargs), query))


# --------------------------------------------------------------------------
# Scope


def test_retrieval_requires_a_corpus_and_its_notebooks(corpus):
    with pytest.raises(InvalidInputError, match="corpus"):
        RetrievalScope(corpus="", notebook_ids=[corpus.notebook()])
    with pytest.raises(InvalidInputError, match="notebooks"):
        RetrievalScope(corpus=CORPUS, notebook_ids=[])


def test_scope_applies_before_ranking(corpus):
    registry = _retrieve(corpus, "coolant temperature")
    assert registry.evidence_ids
    assert {row.source for row in registry.rows} == {corpus.source}
    # The other notebook reaches no binding, so the same query there finds
    # nothing rather than falling back to the whole corpus.
    with pytest.raises(InvalidInputError, match="binding"):
        _retrieve(corpus, "coolant temperature", notebook=corpus.notebook("notebook_b"))


def test_an_empty_corpus_has_nothing_to_read(corpus):
    dbsupport.run(repo.create_corpus("Second", corpus_key="ontology_corpus:second"))
    with pytest.raises(InvalidInputError, match="published snapshot"):
        dbsupport.run(
            retrieval.retrieve_evidence(
                RetrievalScope(
                    corpus="ontology_corpus:second",
                    notebook_ids=[corpus.notebook()],
                ),
                "temperature",
            )
        )


def test_an_unknown_corpus_is_not_found(corpus):
    with pytest.raises(NotFoundError):
        dbsupport.run(
            retrieval.retrieve_evidence(
                RetrievalScope(
                    corpus="ontology_corpus:nosuch", notebook_ids=[corpus.notebook()]
                ),
                "temperature",
            )
        )


# --------------------------------------------------------------------------
# Ranking


def test_an_exact_clause_outranks_a_higher_keyword_hit(corpus):
    # "temperature" alone matches the fuzzy hit more often than the target, so
    # only the exact clause can put the target first.
    registry = _retrieve(corpus, "what does clause 4.2.1.1 require")
    assert registry.evidence_ids[0] == corpus.evidence_id("temperature")
    assert registry.diagnostics["target"] == {
        "kind": "clause",
        "value": "4.2.1.1",
        "status": "held",
    }


def test_the_clause_alone_names_its_passage(corpus):
    registry = _retrieve(corpus, "clause 4.3.2")
    assert registry.evidence_ids[0] == corpus.evidence_id("flexibility")
    first = registry.rows[0]
    assert first.clause == "4.3.2"
    assert first.page == 1
    assert first.tier == "exact_clause"


def test_a_held_edition_outranks_fuzzy_hits(corpus):
    registry = _retrieve(corpus, "ISO 1402:2015 requirements")
    assert registry.diagnostics["target"]["status"] == "held"
    first = registry.rows[0]
    assert first.tier == "edition"
    assert first.edition == "ISO 1402:2015"
    # The fuzzy hit of the other edition never overtakes the exact target.
    assert registry.evidence_ids[0] != corpus.evidence_id("candidate")


def test_a_missing_edition_is_reported_and_not_substituted(corpus):
    registry = _retrieve(corpus, "what does ISO 1402:2009 require")
    assert registry.diagnostics["target"]["status"] == "missing"
    assert all(row.tier != "edition" for row in registry.rows)


def test_the_table_row_keeps_its_cell_locator(corpus):
    registry = _retrieve(corpus, "torque values for DN8")
    row = next(
        item
        for item in registry.rows
        if item.evidence_id == corpus.evidence_id("table")
    )
    assert row.locator()["table"] == "Table 2"
    assert row.locator()["row"] == 1
    assert row.locator()["row_label"] == "DN8"
    assert row.locator()["column"] == "Torque (Nm)"


def test_the_graph_hop_adds_a_neighbour_inside_the_scope(corpus):
    registry = _retrieve(corpus, "leak above")
    assert registry.diagnostics["counts"]["graph"] == 1
    neighbour = registry.get(corpus.evidence_id("temperature"))
    assert neighbour is not None
    assert neighbour.hops >= 1
    # The reference order is the matched claim first and the hop after it; the
    # hop has its own tier, below keyword, and is citable because this
    # request read it.
    assert neighbour.tier == "graph"
    assert retrieval._TIER_BONUS[neighbour.tier] < retrieval._TIER_BONUS["keyword"]
    assert registry.rows[0].tier == "keyword"
    assert registry.evidence_ids[-1] == neighbour.evidence_id
    assert neighbour.evidence_id in registry.citation_ids()


def test_applicability_is_reported_beside_the_evidence(corpus):
    registry = _retrieve(corpus, "coolant temperature limit under review")
    rows = {item["assertion_id"]: item for item in registry.applicability}
    candidate = rows[corpus.assertion_keys["candidate"]]
    assert candidate["candidate"] is True
    assert candidate["review_state"] == "unreviewed"


@pytest.fixture()
def ontology_enabled(monkeypatch):
    from open_notebook.ontology.config import reset_ontology_settings

    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    reset_ontology_settings()
    yield
    reset_ontology_settings()


def test_vector_discovery_needs_a_usable_embedding_model(
    corpus, monkeypatch, ontology_enabled
):
    async def no_embedding_model():
        return None

    monkeypatch.setattr(
        "open_notebook.ai.models.model_manager.get_embedding_model",
        no_embedding_model,
    )
    with pytest.raises(ConfigurationError, match="embedding model"):
        dbsupport.run(
            retrieval.retrieve_evidence(_scope(corpus, vector=True), "clause 4.2.1.1")
        )


def test_vector_discovery_ranks_below_a_keyword_hit(
    corpus, monkeypatch, ontology_enabled
):
    class _Embedding:
        async def aembed(self, texts):
            # The query and the rows that name a hose point one way, so
            # discovery has exactly those rows to offer beside the term hit;
            # the tier still decides the order.
            return [
                [1.0, 0.0]
                if "kit" in text.lower()
                or "hose" in text.lower()
                or "assembly" in text.lower()
                else [0.0, 0.0]
                for text in texts
            ]

    async def embedding_model():
        return _Embedding()

    monkeypatch.setattr(
        "open_notebook.ai.models.model_manager.get_embedding_model",
        embedding_model,
    )
    registry = dbsupport.run(
        retrieval.retrieve_evidence(_scope(corpus, vector=True), "coolant kit")
    )
    tiers = [row.tier for row in registry.rows]
    assert "vector" in tiers
    # "coolant" is a term hit; the rows only the embedding found follow it,
    # whatever their similarity.
    keyword = [index for index, tier in enumerate(tiers) if tier != "vector"]
    assert keyword and max(keyword) < tiers.index("vector")
    assert registry.diagnostics["counts"]["vector"] > 0


# --------------------------------------------------------------------------
# Resolving one record


def test_evidence_resolves_with_its_live_binding(corpus):
    resolved = dbsupport.run(
        retrieval.resolve_evidence(_scope(corpus), corpus.evidence_id("temperature"))
    )
    assert resolved["evidence_id"] == corpus.evidence_id("temperature")
    assert resolved["citation"] == f"[{corpus.evidence_id('temperature')}]"
    assert resolved["page"] == 1
    assert resolved["clause"] == "4.2.1.1"
    assert resolved["bbox"] == [72.0, 190.0, 400.0, 206.0]
    assert resolved["snapshot_key"] == corpus.snapshot
    assert resolved["asset"]["manifest_key"] == "spec.pdf"
    assert resolved["binding"]["asset_sha256"]
    assert resolved["live"] is True


def test_evidence_outside_the_scope_is_not_found(corpus):
    # A notebook that reaches nothing, and an id the corpus does not hold,
    # are answered the same way: not found, never an unscoped read.
    with pytest.raises((NotFoundError, InvalidInputError)):
        dbsupport.run(
            retrieval.resolve_evidence(
                RetrievalScope(
                    corpus=CORPUS, notebook_ids=[corpus.notebook("notebook_b")]
                ),
                corpus.evidence_id("temperature"),
            )
        )
    with pytest.raises(NotFoundError):
        dbsupport.run(
            retrieval.resolve_evidence(_scope(corpus), "ontology_evidence:nothing")
        )


def test_a_deleted_source_stops_resolving(corpus):
    evidence_id = corpus.evidence_id("temperature")
    dbsupport.run(repo.invalidate_source_bindings(corpus.source, reason="deleted"))
    # Once the binding is gone the notebooks reach no source at all, which is
    # a typed, explicit answer rather than an empty one.
    with pytest.raises(InvalidInputError, match="binding"):
        dbsupport.run(retrieval.resolve_evidence(_scope(corpus), evidence_id))


def test_an_unlinked_notebook_cannot_resolve_the_evidence(corpus):
    evidence_id = corpus.evidence_id("temperature")
    dbsupport.unlink_source(corpus.source, corpus.notebook())
    with pytest.raises(InvalidInputError):
        dbsupport.run(retrieval.resolve_evidence(_scope(corpus), evidence_id))


# --------------------------------------------------------------------------
# Citations


def test_a_registered_citation_is_emitted(corpus):
    registry = _retrieve(corpus, "clause 4.2.1.1")
    cited = corpus.evidence_id("temperature")
    issued = dbsupport.run(
        retrieval.issue_citations(registry, f"The hose resists 120 °C [{cited}].")
    )
    assert issued.evidence_ids == (cited,)
    assert issued.rejected == ()
    assert cited in issued.text


def test_a_hallucinated_key_is_rejected(corpus):
    registry = _retrieve(corpus, "clause 4.2.1.1")
    cited = corpus.evidence_id("temperature")
    invented = "ontology_evidence:0123456789abcdef0123456789abcdef01234567"
    issued = dbsupport.run(
        retrieval.issue_citations(registry, f"Restated [{invented}], real [{cited}].")
    )
    assert issued.evidence_ids == (cited,)
    assert issued.rejected == ({"key": invented, "reason": "not_registered"},)
    assert invented not in issued.text


def test_a_deleted_source_citation_is_rejected(corpus):
    registry = _retrieve(corpus, "clause 4.2.1.1")
    cited = corpus.evidence_id("temperature")
    dbsupport.run(repo.invalidate_source_bindings(corpus.source, reason="deleted"))
    issued = dbsupport.run(retrieval.issue_citations(registry, f"Restated [{cited}]."))
    assert issued.evidence_ids == ()
    assert issued.rejected == (
        {"key": cited, "reason": "the scope no longer reaches the corpus"},
    )
    assert cited not in issued.text


def test_an_unlinked_notebook_citation_is_rejected(corpus):
    registry = _retrieve(corpus, "clause 4.2.1.1")
    cited = corpus.evidence_id("temperature")
    dbsupport.unlink_source(corpus.source, corpus.notebook())
    issued = dbsupport.run(retrieval.issue_citations(registry, f"Restated [{cited}]."))
    assert issued.evidence_ids == ()
    assert issued.rejected[0]["reason"] == "the scope no longer reaches the corpus"


def test_a_recorded_run_reports_the_same_evidence_and_snapshot(corpus):
    registry = _retrieve(corpus, "clause 4.2.1.1")
    cited = corpus.evidence_id("temperature")
    issued = dbsupport.run(retrieval.issue_citations(registry, f"Restated [{cited}]."))
    row = retrieval.run_record(
        registry,
        run_id="run-1",
        snapshot_id=registry.snapshot_key,
        evidence_ids=issued.evidence_ids,
        exit_target=registry.diagnostics["target"],
        citation_issues=issued.rejected,
    )
    dbsupport.run(retrieval.record_run(row))
    read = dbsupport.run(
        retrieval.read_run(
            row["run_id"], {"corpus": CORPUS, "notebook_ids": [corpus.notebook()]}
        )
    )
    assert read is not None
    assert read["evidence_ids"] == [cited]
    assert read["snapshot_key"] == corpus.snapshot
    # Another scope cannot read the same run.
    other = dbsupport.run(
        retrieval.read_run(
            row["run_id"],
            {"corpus": CORPUS, "notebook_ids": [corpus.notebook("notebook_b")]},
        )
    )
    assert other is None


# --------------------------------------------------------------------------
# Findings from the adversarial review, each as a regression test


def test_a_missing_edition_with_a_clause_stays_missing(corpus):
    # "ISO 1402:2099 clause 4.3.2": every held edition has a clause 4.3.2 (the
    # 2019 one prints it, the 2015 one reaches it through a reference), but
    # none of them is the edition that was asked for.
    registry = _retrieve(corpus, "ISO 1402:2099 clause 4.3.2")
    assert registry.diagnostics["target"] == {
        "kind": "edition",
        "value": "ISO 1402:2099",
        "status": "missing",
    }
    assert all(row.tier != "exact_clause" for row in registry.rows)
    assert all(row.tier != "edition" for row in registry.rows)


def test_a_clause_is_scoped_to_the_edition_named_with_it(corpus):
    # The named edition's own requirements exit first, then its clause.
    registry = _retrieve(corpus, "ISO 1402:2015 clause 5")
    assert registry.diagnostics["target"]["status"] == "held"
    tiers = [row.tier for row in registry.rows]
    assert tiers[0] == "edition"
    ids = [row.evidence_id for row in registry.rows]
    assert corpus.evidence_id("pressure") in ids
    assert ids.index(corpus.evidence_id("pressure")) < len(ids)
    # Clauses 4.2.1.1 and 4.3.2 belong to the 2019 edition, so asking for them
    # in the held 2015 edition finds no exact clause there, even though the
    # 2015 edition reaches clause 4.3.2 through a reference.
    for clause in ("4.2.1.1", "4.3.2"):
        other = _retrieve(corpus, f"ISO 1402:2015 clause {clause}")
        assert other.diagnostics["target"]["status"] == "held"
        assert all(row.tier != "exact_clause" for row in other.rows)


def test_the_request_limit_bounds_the_returned_evidence(corpus):
    full = _retrieve(corpus, "hose coolant temperature")
    assert len(full.rows) > 1
    limited = dbsupport.run(
        retrieval.retrieve_evidence(_scope(corpus, limit=1), "hose coolant temperature")
    )
    assert len(limited.rows) == 1
    assert limited.evidence_ids == full.evidence_ids[:1]


def test_a_vector_hit_never_replaces_a_keyword_candidate(corpus, monkeypatch):
    class _Embedding:
        async def aembed(self, texts):
            return [[1.0, 0.0] for _ in texts]

    async def embedding_model():
        return _Embedding()

    monkeypatch.setattr(
        "open_notebook.ai.models.model_manager.get_embedding_model",
        embedding_model,
    )
    from open_notebook.ontology.config import reset_ontology_settings

    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    reset_ontology_settings()
    try:
        registry = dbsupport.run(
            retrieval.retrieve_evidence(_scope(corpus, vector=True), "coolant")
        )
    finally:
        monkeypatch.delenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", raising=False)
        reset_ontology_settings()
    by_id = {row.evidence_id: row.tier for row in registry.rows}
    # A row the keyword tier found stays a keyword row even when the vector
    # tier also finds it.
    assert by_id[corpus.evidence_id("temperature")] == "keyword"


def _applicability_row(corpus, assertion: str) -> dict[str, Any]:
    registry = dbsupport.run(
        retrieval.retrieve_evidence(
            _scope(corpus), "coolant temperature limit under review"
        )
    )
    return next(
        item for item in registry.applicability if item["assertion_id"] == assertion
    )


def _set_review_state(corpus, assertion: str, state: str) -> None:
    """Put every record of one claim into ``state``.

    An UPDATE with a record-typed ``WHERE`` filter is unreliable on this
    driver, so the update runs a few times per record, as a reviewer would.
    """
    ident = assertion.partition(":")[2]
    dbsupport.query_or_error(
        "UPDATE type::thing('ontology_assertion', $ident) SET "
        "review_state = $state RETURN AFTER;",
        {"ident": ident, "state": state},
    )
    revisions = dbsupport.query(
        "SELECT id FROM ontology_assertion_revision "
        "WHERE assertion = type::thing('ontology_assertion', $ident);",
        {"ident": ident},
    )
    for revision in revisions or []:
        for _ in range(3):
            dbsupport.query_or_error(
                "UPDATE $rid SET review_state = $state RETURN AFTER;",
                {"rid": revision["id"], "state": state},
            )


def test_candidacy_requires_the_claim_and_its_revision_approved(corpus):
    # The same rule the applicability evaluator applies: a claim is a
    # candidate until both the claim and the revision citing the evidence are
    # approved.
    assertion = corpus.assertion_keys["candidate"]
    start = _applicability_row(corpus, assertion)
    assert start["candidate"] is True
    assert start["review_state"] != "approved"

    _set_review_state(corpus, assertion, "approved")
    approved = _applicability_row(corpus, assertion)
    assert approved["candidate"] is False
    assert approved["review_state"] == "approved"


def _edition_iri(key: str) -> str:
    return f"urn:racn:ontology_edition/{key.partition(':')[2]}"


def test_a_requirement_invokes_an_edition_through_its_canonical_iri(corpus):
    # The normalizer stages a reference's target as a urn:racn: IRI, never as
    # a printed designation: that is how the 2015 edition's requirements are
    # recognized as invoking it.
    view = dbsupport.run(retrieval._view(_scope(corpus)))
    editions = {
        str(row.get("key") or row.get("id")): row
        for row in view.table("ontology_edition")
    }
    edition = next(
        key for key, row in editions.items() if "2015" in str(row.get("label"))
    )
    evidence = view.table("ontology_evidence")
    found = retrieval._claim_rows_for_edition(
        view, "ISO 1402:2015", evidence, "edition", editions=editions
    )
    assert found
    # The IRI of the edition itself is also a usable designation: it names the
    # record, so every requirement of that edition is matched.
    by_iri = retrieval._claim_rows_for_edition(
        view, _edition_iri(edition), evidence, "edition", editions=editions
    )
    assert {row.evidence_id for row in found} <= {row.evidence_id for row in by_iri}


def test_exact_targets_keep_their_reading_order(corpus):
    registry = _retrieve(corpus, "ISO 1402:2015 requirements")
    exact = [row for row in registry.rows if row.tier == "edition"]
    assert len(exact) > 1
    # The target's rows exit in the order the corpus lists them, which for
    # this edition is page order: ties never reverse it.
    pages = [row.page for row in exact]
    assert all(page is not None for page in pages)
    assert pages == sorted(pages)  # type: ignore[type-var]


def test_an_explicitly_named_top_level_clause_is_a_target(corpus):
    condition = retrieval.parse_condition("what does clause 5 require?")
    assert condition.clauses == ("5",)
    registry = _retrieve(corpus, "what does clause 5 require?")
    target = registry.diagnostics["target"]
    assert target["kind"] == "clause"
    assert target["value"] == "5"
    assert target["status"] == "held"
    assert registry.rows[0].evidence_id == corpus.evidence_id("pressure")
    assert registry.rows[0].clause == "5"


def test_a_reference_to_another_edition_is_not_this_editions_evidence(corpus):
    # A requirement of another standard that cites the 2019 edition is not
    # evidence *of* the 2015 edition, and the other way round.
    view = dbsupport.run(retrieval._view(_scope(corpus)))
    editions = {
        str(row.get("key") or row.get("id")): row
        for row in view.table("ontology_edition")
    }
    key_2015 = next(k for k, row in editions.items() if "2015" in str(row.get("label")))
    key_2019 = next(k for k, row in editions.items() if "2019" in str(row.get("label")))
    evidence = view.table("ontology_evidence")
    of_2015 = {
        row.evidence_id
        for row in retrieval._claim_rows_for_edition(
            view, "ISO 1402:2015", evidence, "edition", editions=editions
        )
    }
    # A question naming the 2019 edition never yields the 2015 edition's rows
    # through a reference, only its own.
    of_2019 = {
        row.evidence_id
        for row in retrieval._claim_rows_for_edition(
            view, "ISO 1402:2019", evidence, "edition", editions=editions
        )
    }
    assert key_2015 != key_2019
    assert of_2015 and of_2019
    assert not (of_2015 & of_2019)


def test_the_graph_follows_a_reference_that_cites_an_edition(corpus):
    """Imports stage a reference as a canonical target IRI, not a claim pointer."""
    assertion = corpus.assertion_keys["pressure"]
    view = dbsupport.run(retrieval._view(_scope(corpus)))
    edition = next(
        str(row.get("key"))
        for row in view.table("ontology_edition")
        if "2015" in str(row.get("label"))
    )
    iri = retrieval._edition_iri(edition)
    link = {
        "from_assertion": assertion,
        "target_iri": iri,
        "relation": "informative",
        "resolution": "resolved",
    }
    assert not link.get("to_assertion")  # the shape a reference_item() stages
    neighbour = retrieval._link_target(view, link)
    reached = {
        str(row.get("key"))
        for row in view.table("ontology_assertion")
        if retrieval._edition_of(view, str(row.get("key"))) == "ISO 1402:2015"
    }
    assert reached
    assert neighbour in reached
    # A reference to a claim pointer still resolves, and one to an unknown
    # record resolves to nothing rather than to the wrong claim.
    direct = {**link, "target_iri": None, "to_assertion": sorted(reached)[0]}
    assert retrieval._link_target(view, direct) == sorted(reached)[0]
    unknown = {**link, "target_iri": "urn:racn:ontology_edition/does-not-exist"}
    assert retrieval._link_target(view, unknown) == ""


def test_a_comparison_retrieves_every_edition_it_names(corpus):
    registry = _retrieve(corpus, "Compare ISO 1402:2015 with ISO 1402:2019")
    target = registry.diagnostics["target"]
    assert target["kind"] == "edition"
    assert target["status"] == "held"
    assert target["editions"] == ["ISO 1402:2015", "ISO 1402:2019"]
    editions = {row.edition for row in registry.rows if row.tier == "edition"}
    assert editions == {"ISO 1402:2015", "ISO 1402:2019"}


def test_a_hop_skips_a_claim_the_walk_already_holds(corpus):
    view = dbsupport.run(retrieval._view(_scope(corpus)))
    edition = next(
        str(row.get("key"))
        for row in view.table("ontology_edition")
        if "2015" in str(row.get("label"))
    )
    link = {
        "target_iri": retrieval._edition_iri(edition),
        "relation": "informative",
        "resolution": "resolved",
    }
    first = retrieval._link_target(view, link)
    assert first
    # Holding the first neighbour, the reference still leads to another one
    # instead of resolving to nothing.
    second = retrieval._link_target(view, link, {first})
    assert second and second != first
    all_claims = {
        str(row.get("key"))
        for row in view.table("ontology_assertion")
        if retrieval._edition_of(view, str(row.get("key"))) == "ISO 1402:2015"
    }
    assert retrieval._link_target(view, link, all_claims) == ""


def test_a_record_key_or_iri_resolves_the_held_edition(corpus):
    view = dbsupport.run(retrieval._view(_scope(corpus)))
    edition = next(
        str(row.get("key"))
        for row in view.table("ontology_edition")
        if "2015" in str(row.get("label"))
    )
    for designation in (edition, retrieval._edition_iri(edition)):
        registry = dbsupport.run(
            retrieval.retrieve_evidence(
                _scope(corpus), f"what does {designation} require?"
            )
        )
        target = registry.diagnostics["target"]
        assert target["kind"] == "edition"
        assert target["status"] == "held", designation
        # The record named by key or IRI resolves to that edition's own
        # requirements, read under it (a later keyword or hop row may cite
        # another edition the corpus links to).
        assert registry.rows[0].tier == "edition"
        assert registry.rows[0].edition == "ISO 1402:2015"
        assert corpus.evidence_id("pressure") in registry.evidence_ids


def test_graph_evidence_ranks_below_a_keyword_match(corpus):
    # Graph neighbours have their own tier, below keyword, whatever their
    # fixed score: a passage that matched the question's words comes first.
    view = dbsupport.run(retrieval._view(_scope(corpus)))
    seed = corpus.requirements["pressure"]["assertion"]["assertion_key"]
    registry = dbsupport.run(
        retrieval.retrieve_evidence(_scope(corpus, limit=1), "hose pressure rating")
    )
    assert seed
    assert registry.rows[0].tier != "graph"
    keyword = [
        row
        for row in retrieval._expand_graph(view, [], view.table("ontology_evidence"))
    ]
    assert keyword == []
    bonus = retrieval._TIER_BONUS
    assert bonus["keyword"] > bonus["graph"] > bonus["vector"]


def test_record_lookup_does_not_materialise_the_table(corpus):
    view = dbsupport.run(retrieval._view(_scope(corpus)))
    assertion = corpus.assertion_keys["pressure"]
    indexed = view._by_table
    first = view.record("ontology_assertion", assertion)
    assert first is not None
    assert "ontology_assertion" in indexed
    table = view.table("ontology_assertion")
    # The index is built once and reused by both lookups.
    assert indexed["ontology_assertion"][assertion] is first
    assert any(row is first for row in table)
