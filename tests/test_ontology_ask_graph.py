"""The ontology Ask graph and its citation check (issue #23).

The retrieval itself is covered against a real database in
``tests/ontology/test_ontology_retrieval.py``. These tests cover the graph
around it: only the retrieved, scoped evidence reaches the answer model, both
Ask routes report it, and a hallucinated citation never survives into the
answer.
"""

from dataclasses import replace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from open_notebook.exceptions import ConfigurationError, IncompleteGenerationError
from open_notebook.graphs import ask_ontology
from open_notebook.graphs.ask import ThreadState
from open_notebook.ontology.config import reset_ontology_settings
from open_notebook.ontology.retrieval import (
    CitationResult,
    EvidenceRegistry,
    EvidenceRow,
    RetrievalScope,
)


def _row(name: str = "aaa", *, hops: int = 0) -> EvidenceRow:
    return EvidenceRow(
        evidence_id=f"ontology_evidence:{name}",
        corpus="ontology_corpus:tests",
        revision=f"ontology_assertion_revision:{name}",
        assertion=f"ontology_assertion:{name}",
        statement=f"The hose shall resist 120 °C ({name}).",
        source="source:one",
        asset="ontology_source_asset:one",
        binding_sha256="a" * 64,
        edition="ISO 1402:2019",
        page=1,
        printed_label=None,
        clause="4.2.1.1",
        table=None,
        row=None,
        row_label=None,
        column=None,
        figure=None,
        bbox=(72.0, 190.0, 400.0, 206.0),
        tier="keyword",
        score=1.0,
        hops=hops,
    )


def _registry(*rows: EvidenceRow) -> EvidenceRegistry:
    registry = EvidenceRegistry(
        scope=RetrievalScope(
            corpus="ontology_corpus:tests",
            notebook_ids=["notebook:one"],
            terms=("clause 4.2.1.1",),
        ),
        corpus_id="ontology_corpus:tests",
        snapshot_id="ontology_snapshot:published",
        snapshot_key="ontology_snapshot:published",
        notebook_ids=("notebook:one",),
        binding_generation=4,
        diagnostics={
            "condition": {"editions": [], "clauses": ["4.2.1.1"]},
            "target": {"kind": "clause", "value": "4.2.1.1", "status": "held"},
            "counts": {"returned": len(rows)},
            "warnings": [],
        },
        applicability=[{"assertion_id": "ontology_assertion:aaa", "candidate": False}],
    )
    registry.returned(rows)
    return registry


def _model(content: str) -> MagicMock:
    model = MagicMock()

    async def ainvoke(*args: Any, **kwargs: Any) -> MagicMock:
        return MagicMock(content=content)

    model.ainvoke = ainvoke
    return model


def _async_return(value: Any):
    async def provision(*args: Any, **kwargs: Any) -> Any:
        return value

    return provision


def _patch_retrieval(monkeypatch: pytest.MonkeyPatch, registry: EvidenceRegistry):
    """Return ``registry`` from retrieval and record the queries it saw."""
    seen: list[str] = []

    async def retrieve_evidence(scope: Any, query: str) -> EvidenceRegistry:
        seen.append(query)
        return registry

    # The graph imports the module, so this is what its nodes resolve.
    monkeypatch.setattr(ask_ontology.retrieval, "retrieve_evidence", retrieve_evidence)
    return seen


@pytest.fixture()
def ontology_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    reset_ontology_settings()
    yield
    reset_ontology_settings()


def test_an_ontology_ask_requires_a_corpus(ontology_on):
    with pytest.raises(ask_ontology.OntologyContext, match="corpus"):
        ask_ontology.scope_for({"notebook_ids": ["notebook:one"]})
    with pytest.raises(ask_ontology.OntologyContext, match="notebooks"):
        ask_ontology.scope_for({"corpus_id": "ontology_corpus:tests"})


def test_an_ontology_ask_requires_the_feature():
    with pytest.raises(ask_ontology.OntologyContext, match="not enabled"):
        ask_ontology.scope_for(
            {"corpus_id": "ontology_corpus:tests", "notebook_ids": ["notebook:one"]}
        )


@pytest.mark.asyncio
async def test_the_answer_model_sees_only_the_retrieved_evidence(
    monkeypatch, ontology_on
):
    row = _row("aaa")
    _patch_retrieval(monkeypatch, _registry(row))
    prompts: list[str] = []

    async def provision(prompt: str, model_id: Any, kind: str, **kwargs: Any):
        prompts.append(prompt)
        return _model(f"Restated [{row.evidence_id}].")

    monkeypatch.setattr(ask_ontology, "provision_langchain_model", provision)
    state = {
        "question": "What temperature must the hose resist?",
        "notebook_ids": ["notebook:one"],
        "corpus_id": "ontology_corpus:tests",
    }
    result = await ask_ontology.retrieve(cast(ThreadState, state), {"configurable": {}})
    assert result["answers"] == [f"Restated [{row.evidence_id}]."]
    assert result["ontology_registry"] is not None
    assert len(prompts) == 1
    # The scoped evidence text is what was sent; nothing else from the source.
    assert "The hose shall resist 120 °C (aaa)" in prompts[0]
    assert row.evidence_id in prompts[0]
    assert "source:one" not in prompts[0]


@pytest.mark.asyncio
async def test_strategy_terms_are_searched_after_the_question(monkeypatch, ontology_on):
    from open_notebook.graphs.ask import Search, Strategy

    seen = _patch_retrieval(monkeypatch, _registry(_row()))
    monkeypatch.setattr(
        ask_ontology,
        "provision_langchain_model",
        _async_return(_model("partial")),
    )
    state = {
        "question": "temperature limit",
        "strategy": Strategy(
            reasoning="r", searches=[Search(term="ISO 1402:2019", instructions="x")]
        ),
        "notebook_ids": ["notebook:one"],
        "corpus_id": "ontology_corpus:tests",
    }
    await ask_ontology.retrieve(cast(ThreadState, state), {"configurable": {}})
    assert seen == ["temperature limit", "ISO 1402:2019"]


@pytest.mark.asyncio
async def test_an_empty_retrieval_answers_without_a_model(monkeypatch, ontology_on):
    _patch_retrieval(monkeypatch, _registry())

    async def unexpected(*args: Any, **kwargs: Any):
        raise AssertionError("no model runs without evidence")

    monkeypatch.setattr(ask_ontology, "provision_langchain_model", unexpected)
    state = {
        "question": "anything",
        "notebook_ids": ["notebook:one"],
        "corpus_id": "ontology_corpus:tests",
    }
    retrieved = await ask_ontology.retrieve(
        cast(ThreadState, state), {"configurable": {}}
    )
    assert retrieved["answers"] == []
    final = await ask_ontology.write_ontology_answer(
        cast(
            ThreadState, {**state, "ontology_registry": retrieved["ontology_registry"]}
        ),
        {"configurable": {}},
    )
    assert "no ontology evidence" in final["final_answer"]
    assert final["ontology_evidence"]["evidence_ids"] == []


@pytest.mark.asyncio
async def test_an_empty_final_answer_is_incomplete(monkeypatch, ontology_on):
    monkeypatch.setattr(
        ask_ontology, "provision_langchain_model", _async_return(_model("   "))
    )
    state = {
        "question": "q",
        "notebook_ids": ["notebook:one"],
        "corpus_id": "ontology_corpus:tests",
        "ontology_registry": _registry(_row()),
    }
    with pytest.raises(IncompleteGenerationError):
        await ask_ontology.write_ontology_answer(
            cast(ThreadState, state), {"configurable": {}}
        )


async def _fake_issue(registry: EvidenceRegistry, text: str) -> CitationResult:
    """The registry check alone: hallucinated keys, without a database."""
    emitted: list[str] = []
    rejected: list[dict[str, Any]] = []
    kept = text
    for match in ask_ontology.retrieval._CITATION.finditer(text):
        key = match.group(1).strip().removeprefix("evidence:")
        if registry.get(key) is None:
            rejected.append({"key": key, "reason": "not_registered"})
            kept = kept.replace(match.group(0), "")
        elif key not in emitted:
            emitted.append(key)
    return CitationResult(
        text=" ".join(kept.split()),
        evidence_ids=tuple(emitted),
        rejected=tuple(rejected),
    )


@pytest.mark.asyncio
async def test_verify_drops_a_hallucinated_citation(monkeypatch):
    row = _row("aaa")
    monkeypatch.setattr(ask_ontology.retrieval, "issue_citations", _fake_issue)
    state = {
        "final_answer": (
            f"Resists 120 °C [{row.evidence_id}], and also "
            "[evidence:ontology_evidence:ffffffffffffffffffffffffffffffffffffffff]."
        ),
        "ontology_registry": _registry(row),
    }
    result = await ask_ontology.verify(cast(ThreadState, state), {"configurable": {}})
    assert row.evidence_id in result["final_answer"]
    assert "ffff" not in result["final_answer"]
    report = result["ontology_evidence"]
    assert report["evidence_ids"] == [row.evidence_id]
    assert report["rejected_citations"] == [
        {
            "key": "ontology_evidence:ffffffffffffffffffffffffffffffffffffffff",
            "reason": "not_registered",
        }
    ]
    assert report["snapshot_key"] == "ontology_snapshot:published"
    assert report["scope"] == {"notebooks": ["notebook:one"], "binding_generation": 4}


@pytest.mark.asyncio
async def test_prepare_refuses_a_missing_model_before_any_prose(
    monkeypatch, ontology_on
):
    from open_notebook.ontology.readiness import AskModelReadiness

    async def no_models(settings: Any = None, **kwargs: Any) -> AskModelReadiness:
        return AskModelReadiness(
            usable=("strategy",), missing=("answer", "final_answer", "embedding")
        )

    monkeypatch.setattr(ask_ontology, "evaluate_ask_models", no_models)
    with pytest.raises(ConfigurationError, match="answer model"):
        await ask_ontology.prepare(
            {"corpus_id": "ontology_corpus:tests", "notebook_ids": ["notebook:one"]},
            {},
        )


@pytest.mark.asyncio
async def test_prepare_blocks_vector_discovery_without_an_embedding_model(
    monkeypatch, ontology_on
):
    from open_notebook.ontology.readiness import AskModelReadiness

    async def no_embedding(settings: Any = None, **kwargs: Any) -> AskModelReadiness:
        return AskModelReadiness(
            usable=("strategy", "answer", "final_answer"), missing=("embedding",)
        )

    monkeypatch.setattr(ask_ontology, "evaluate_ask_models", no_embedding)
    thread = {"corpus_id": "ontology_corpus:tests", "notebook_ids": ["notebook:one"]}
    await ask_ontology.prepare(thread, {})
    with pytest.raises(ConfigurationError, match="embedding model"):
        await ask_ontology.prepare({**thread, "vector": True}, {})


# --------------------------------------------------------------------------
# The problems an adversarial review found, each as a regression test


def test_a_designation_after_prose_is_still_recognised():
    # "What does ISO 1402:2019 require?" must not read "DOES ISO" as a family.
    condition = ask_ontology.retrieval.parse_condition(
        "What does ISO 1402:2019 require?"
    )
    assert condition.editions == ("ISO 1402:2019",)
    assert ask_ontology.retrieval.parse_condition("What does ISO 1402 require?")
    assert ask_ontology.retrieval.parse_condition("DIN EN 853:2016").editions == (
        "DIN EN 853:2016",
    )[:1] or ask_ontology.retrieval.parse_condition("DIN EN 853:2016").editions == (
        "EN 853:2016",
    )


@pytest.mark.asyncio
async def test_every_strategy_query_contributes_evidence(monkeypatch, ontology_on):
    from open_notebook.graphs.ask import Search, Strategy

    first = _registry(_row("aaa"))
    second = _registry(_row("bbb"))
    calls: list[str] = []

    async def retrieve_evidence(scope: Any, query: str) -> EvidenceRegistry:
        calls.append(f"{query}@{scope.snapshot_id}")
        found = first if len(calls) == 1 else second
        if found is first:
            # What the real retrieval reports: it pinned the active snapshot.
            found = replace_record(found)
        return found

    def replace_record(registry: EvidenceRegistry) -> EvidenceRegistry:
        from open_notebook.ontology.retrieval import EvidenceRegistry as _R

        other = _R(
            scope=registry.scope,
            corpus_id=registry.corpus_id,
            snapshot_id=registry.snapshot_id,
            snapshot_key=registry.snapshot_key,
            notebook_ids=registry.notebook_ids,
            binding_generation=registry.binding_generation,
            diagnostics=registry.diagnostics,
        )
        other.returned(registry.rows)
        return other

    monkeypatch.setattr(ask_ontology.retrieval, "retrieve_evidence", retrieve_evidence)
    monkeypatch.setattr(
        ask_ontology, "provision_langchain_model", _async_return(_model("partial"))
    )
    state = {
        "question": "nothing matches these words",
        "strategy": Strategy(
            reasoning="r", searches=[Search(term="ISO 1402:2019", instructions="x")]
        ),
        "notebook_ids": ["notebook:one"],
        "corpus_id": "ontology_corpus:tests",
    }
    result = await ask_ontology.retrieve(cast(ThreadState, state), {"configurable": {}})
    registry = result["ontology_registry"]
    assert registry.evidence_ids == [
        "ontology_evidence:aaa",
        "ontology_evidence:bbb",
    ]
    # The first query has no explicit pin, so it resolves the active
    # snapshot; the strategy term reads the snapshot that first query pinned.
    assert calls == [
        "nothing matches these words@None",
        "ISO 1402:2019@ontology_snapshot:published",
    ]


@pytest.mark.asyncio
async def test_prepare_judges_the_models_the_request_selected(monkeypatch, ontology_on):
    from open_notebook.ontology.readiness import AskModelReadiness

    seen: list[tuple[Any, Any, Any]] = []

    async def readiness(settings: Any = None, **kwargs: Any) -> AskModelReadiness:
        seen.append(
            (
                kwargs.get("strategy_model"),
                kwargs.get("answer_model"),
                kwargs.get("final_answer_model"),
            )
        )
        return AskModelReadiness(
            usable=("strategy", "answer", "final_answer"), missing=("embedding",)
        )

    monkeypatch.setattr(ask_ontology, "evaluate_ask_models", readiness)
    models = ("model:strategy", "model:answer", "model:final")
    await ask_ontology.prepare(
        {"corpus_id": "ontology_corpus:tests", "notebook_ids": ["notebook:one"]},
        {},
        strategy_model=models[0],
        answer_model=models[1],
        final_answer_model=models[2],
    )
    assert seen == [models]


def test_a_measured_decimal_is_not_a_clause_reference():
    parse = ask_ontology.retrieval.parse_condition
    # "4.2 bar" is a pressure; "4.2" alone or "clause 4.2" is a clause.
    assert parse("Can the hose withstand 4.2 bar?").clauses == ()
    assert parse("is 4.2 °C within the limit?").clauses == ()
    assert parse("what does 4.3.2 require?").clauses == ("4.3.2",)
    assert parse("clause 4.2").clauses == ("4.2",)


def test_a_record_key_or_iri_is_read_whole():
    parse = ask_ontology.retrieval.parse_condition
    key = "ontology_edition:abc123"
    iri = "urn:racn:ontology_edition/abc123"
    assert parse(f"what does {key} require?").editions == (key,)
    assert parse(f"what does {iri} require?").editions == (iri,)
    # An ordinary designation is still read as before.
    assert parse("what does ISO 1402:2019 require?").editions == ("ISO 1402:2019",)


@pytest.mark.asyncio
async def test_merged_strategy_evidence_honours_the_request_limit(
    monkeypatch, ontology_on
):
    from open_notebook.graphs.ask import Search, Strategy

    first = _registry(_row("aaa"))
    second = _registry(_row("bbb"))

    async def retrieve_evidence(scope: Any, query: str) -> EvidenceRegistry:
        return first if query == "q" else second

    monkeypatch.setattr(ask_ontology.retrieval, "retrieve_evidence", retrieve_evidence)
    # The answer model is not what this test is about; no evidence, no prose.
    monkeypatch.setattr(
        ask_ontology, "provision_langchain_model", _async_return(_model("partial"))
    )
    state = {
        "question": "q",
        "strategy": Strategy(
            reasoning="r", searches=[Search(term="ISO 1402:2019", instructions="x")]
        ),
        "notebook_ids": ["notebook:one"],
        "corpus_id": "ontology_corpus:tests",
        "limit": 1,
    }

    async def run(limit: Any) -> EvidenceRegistry:
        result = await ask_ontology.retrieve(
            cast(ThreadState, {**state, "limit": limit}), {"configurable": {}}
        )
        return result["ontology_registry"]

    # Two queries, two distinct evidence rows, one requested row.
    bounded = await run(1)
    assert len(bounded.rows) == 1
    assert bounded.evidence_ids == ["ontology_evidence:aaa"]
    # The same evidence found again at a better tier replaces the weaker row.
    weak = _registry(replace(_row("aaa"), tier="graph", score=0.3, hops=1))
    weak.merge(_registry(_row("aaa")))
    assert weak.rows[0].tier == "keyword"

    # Without a limit the merge keeps everything both queries found: the
    # registry, not the reasoning step, is what this test measures.
    wide = _registry(_row("aaa"))
    wide.merge(_registry(_row("bbb")))
    assert len(wide.rows) == 2
    narrow = _registry(_row("aaa"))
    narrow.merge(_registry(_row("bbb")), limit=1)
    assert narrow.evidence_ids == ["ontology_evidence:aaa"]
