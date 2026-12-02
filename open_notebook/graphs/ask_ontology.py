"""Ask over the engineering ontology (issue #23).

An ontology Ask runs the ordinary strategy stage first (the same
``ask.entry`` prompt and the request's strategy model), then:

* :func:`retrieve` searches the request's question and the strategy's terms
  with :func:`open_notebook.ontology.retrieval.retrieve_evidence`, under the
  corpus, the selected notebooks and one pinned published snapshot, and asks
  the answer model for a partial answer from that evidence alone. Only the
  evidence retrieval returned — bounded, and already inside the scope —
  reaches the model.
* :func:`write_ontology_answer` synthesises the final answer from the same
  evidence, and
* :func:`verify` re-reads every ``[evidence:…]`` citation the prose wrote: a
  key that is not in this request's registry, or one whose source was deleted
  or replaced since, is dropped and reported.

The applicability data returned beside the evidence is computed from the
snapshot, never asked of the model, and it travels beside the answer rather
than inside the prose.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping, Sequence, cast

from ai_prompter import Prompter
from langchain_core.runnables import RunnableConfig
from loguru import logger

from open_notebook.ai.provision import provision_langchain_model
from open_notebook.exceptions import (
    ConfigurationError,
    IncompleteGenerationError,
    InvalidInputError,
    OpenNotebookError,
)
from open_notebook.graphs.ask import ASK_MAX_TOKENS, ThreadState
from open_notebook.ontology import retrieval
from open_notebook.ontology.readiness import evaluate_ask_models
from open_notebook.ontology.retrieval import CitationResult, EvidenceRegistry
from open_notebook.utils import clean_thinking_content
from open_notebook.utils.text_utils import extract_text_content

#: Roles whose models an ontology Ask needs before it can answer.
ASK_ROLES = ("strategy", "answer", "final_answer")


class OntologyContext(InvalidInputError):
    """The request names no corpus, or one this deployment cannot read."""


def scope_for(thread: Mapping[str, Any], query: str = "") -> retrieval.RetrievalScope:
    """The retrieval scope an ontology Ask request names.

    The feature flag and the model policy are separate decisions, but the
    ontology routes only exist while the feature is on; a request that arrives
    anywhere else is refused rather than answered from an unscoped corpus.
    """
    from open_notebook.ontology.config import get_ontology_settings

    settings = get_ontology_settings()
    if not settings.enabled:
        raise OntologyContext("Ontology mode is not enabled")
    if not settings.config_valid:
        raise ConfigurationError(
            "Ontology configuration is invalid: " + ", ".join(settings.config_errors)
        )
    corpus = str(thread.get("corpus_id") or thread.get("corpus") or "").strip()
    if not corpus:
        raise OntologyContext(
            "ontology retrieval requires a corpus (corpus_id); the selected "
            "notebooks alone do not name one"
        )
    notebooks = list(thread.get("notebook_ids") or [])
    if not notebooks:
        raise OntologyContext(
            "ontology retrieval requires the selected notebooks (notebook_ids)"
        )
    return retrieval.RetrievalScope(
        corpus=corpus,
        notebook_ids=notebooks,
        mode="ontology",
        snapshot_id=thread.get("snapshot_id"),
        limit=int(thread.get("limit") or 10),
        vector=bool(thread.get("vector")),
        terms=(query or "prepare",),
    )


def _query_scope(
    thread: Mapping[str, Any], registry: EvidenceRegistry | None, query: str
) -> retrieval.RetrievalScope:
    """The scope for one query; the snapshot is pinned once per question."""
    if registry is None:
        return scope_for(thread, query)
    return replace(scope_for(thread, query), snapshot_id=registry.snapshot_id)


def _queries(state: Mapping[str, Any]) -> list[str]:
    """The question, then the strategy's search terms."""
    queries = [str(state.get("question") or "").strip()]
    strategy = state.get("strategy")
    for search in getattr(strategy, "searches", None) or []:
        term = str(getattr(search, "term", "") or "").strip()
        if term:
            queries.append(term)
    return [query for query in queries if query]


async def prepare(
    thread: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    strategy_model: Any = None,
    answer_model: Any = None,
    final_answer_model: Any = None,
) -> None:
    """Refuse an ontology Ask whose models cannot run here, before any prose.

    The models the request selected are judged when they are passed: they are
    what the workflow uses, and an unrelated default must not block them.
    Without them the configured default Tools (or Chat) model stands in for
    all three Ask roles.
    """
    scope = scope_for(thread)
    readiness = await evaluate_ask_models(
        strategy_model=strategy_model,
        answer_model=answer_model,
        final_answer_model=final_answer_model,
    )
    missing = [role for role in ASK_ROLES if role in readiness.missing]
    if missing:
        raise ConfigurationError(
            "Ontology Ask cannot use its models in this deployment: "
            + ", ".join(f"the {role} model" for role in missing)
            + ". Configure them under Manage → Models, or allow configured "
            "hosted models for this deployment."
        )
    if scope.vector and "embedding" in readiness.missing:
        raise ConfigurationError(
            "Ontology Ask vector discovery needs an embedding model, and none "
            "is usable in this deployment."
        )


async def retrieve(state: ThreadState, config: RunnableConfig) -> dict[str, Any]:
    """Retrieve the scoped evidence once for the whole question."""
    values = cast(Mapping[str, Any], state)
    registry: EvidenceRegistry | None = None
    for query in _queries(values):
        try:
            found = await retrieval.retrieve_evidence(
                _query_scope(values, registry, query), query
            )
        except OpenNotebookError:
            raise
        except Exception as e:
            error_class, message = _classify(e)
            raise error_class(message) from e
        if registry is None:
            registry = found
        else:
            # A strategy term may find what the question's words did not, so
            # every query's evidence is kept, under the first query's snapshot.
            registry.merge(found, limit=values.get("limit") or None)
    if registry is None:
        raise InvalidInputError("ontology retrieval needs a question to search for")
    if not registry.rows:
        return {"ontology_registry": registry, "answers": []}
    prompt = Prompter(prompt_template="ask/ontology_evidence").render(
        data={
            "question": values.get("question"),
            "evidence": registry.as_prompt_rows(),
            "ids": registry.citation_ids(),
        }
    )
    try:
        model = await provision_langchain_model(
            prompt,
            config.get("configurable", {}).get("answer_model"),
            "tools",
            max_tokens=ASK_MAX_TOKENS,
        )
        ai_message = await model.ainvoke(prompt)
    except OpenNotebookError:
        raise
    except Exception as e:
        error_class, message = _classify(e)
        raise error_class(message) from e
    content = clean_thinking_content(extract_text_content(ai_message.content)).strip()
    return {"ontology_registry": registry, "answers": [content] if content else []}


async def write_ontology_answer(
    state: ThreadState, config: RunnableConfig
) -> dict[str, Any]:
    """Synthesise the final answer from the retrieved, scoped evidence."""
    values = cast(Mapping[str, Any], state)
    registry = cast(EvidenceRegistry | None, values.get("ontology_registry"))
    if registry is None:
        raise InvalidInputError("the ontology answer has no retrieved evidence")
    if not registry.rows:
        return {
            "final_answer": (
                "The selected notebooks reach no ontology evidence for this "
                "question, so there is nothing to cite."
            ),
            "ontology_evidence": report(
                registry, CitationResult(text="", evidence_ids=(), rejected=())
            ),
        }
    prompt = Prompter(prompt_template="ask/ontology_final").render(
        data={
            "question": values.get("question"),
            "evidence": registry.as_prompt_rows(),
            "answers": values.get("answers") or [],
            "ids": registry.citation_ids(),
        }
    )
    try:
        model = await provision_langchain_model(
            prompt,
            config.get("configurable", {}).get("final_answer_model"),
            "tools",
            max_tokens=ASK_MAX_TOKENS,
        )
        ai_message = await model.ainvoke(prompt)
    except OpenNotebookError:
        raise
    except Exception as e:
        error_class, message = _classify(e)
        raise error_class(message) from e
    content = clean_thinking_content(extract_text_content(ai_message.content)).strip()
    if not content:
        raise IncompleteGenerationError(
            "The final answer model returned an empty response. Try again, or "
            "pick a different final answer model in the Ask page's advanced "
            "model options."
        )
    return {"final_answer": content}


async def verify(state: ThreadState, config: RunnableConfig) -> dict[str, Any]:
    values = cast(Mapping[str, Any], state)
    """Re-check every citation in the final prose against the live bindings."""
    registry = cast(EvidenceRegistry | None, values.get("ontology_registry"))
    text = str(values.get("final_answer") or "")
    if registry is None:
        return {"ontology_evidence": {}}
    try:
        issued = await retrieval.issue_citations(registry, text)
    except OpenNotebookError:
        raise
    except Exception as e:
        error_class, message = _classify(e)
        raise error_class(message) from e
    if issued.rejected:
        logger.info(
            f"Ontology Ask dropped {len(issued.rejected)} citation(s) that were "
            "not live evidence"
        )
    return {"final_answer": issued.text, "ontology_evidence": report(registry, issued)}


def report(registry: EvidenceRegistry, issued: CitationResult) -> dict[str, Any]:
    """The evidence report both Ask routes return, identical for identical runs."""
    diagnostics = registry.diagnostics or {}
    return {
        "evidence_ids": list(issued.evidence_ids),
        "evidence": [row.as_dict() for row in registry.rows],
        "rejected_citations": [dict(item) for item in issued.rejected],
        "snapshot_id": registry.snapshot_id,
        "snapshot_key": registry.snapshot_key,
        "corpus": registry.corpus_id,
        "scope": {
            "notebooks": list(registry.notebook_ids),
            "binding_generation": registry.binding_generation,
        },
        "applicability": [dict(item) for item in registry.applicability],
        "query_condition": diagnostics.get("condition"),
        "target": diagnostics.get("target"),
        "diagnostics": {
            "counts": diagnostics.get("counts", {}),
            "warnings": diagnostics.get("warnings", []),
        },
    }


def _classify(error: BaseException) -> tuple[type[Exception], str]:
    from open_notebook.utils.error_classifier import classify_error

    return classify_error(error)


__all__: Sequence[str] = (
    "ASK_ROLES",
    "OntologyContext",
    "prepare",
    "report",
    "retrieve",
    "scope_for",
    "verify",
    "write_ontology_answer",
)
