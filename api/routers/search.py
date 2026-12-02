import json
from typing import Any, AsyncGenerator, List, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from loguru import logger

from api.models import AskRequest, AskResponse, SearchRequest, SearchResponse
from open_notebook.ai.models import Model, model_manager
from open_notebook.domain.notebook import (
    resolve_notebook_scope,
    text_search,
    vector_search,
)
from open_notebook.exceptions import (
    ConfigurationError,
    DatabaseOperationError,
    InvalidInputError,
    OpenNotebookError,
)
from open_notebook.graphs.ask import graph as ask_graph
from open_notebook.graphs.ask import ontology_graph
from open_notebook.graphs.ask_ontology import prepare
from open_notebook.ontology.local_only import guard_ask_models
from open_notebook.ontology.retrieval import RetrievalScope, retrieve_evidence

router = APIRouter()


def _ontology_scope(
    *,
    corpus_id: Optional[str],
    notebook_ids: List[str],
    snapshot_id: Optional[str] = None,
    vector: bool = False,
    limit: int = 10,
    terms: tuple = (),
) -> RetrievalScope:
    """The retrieval scope a request names, or a typed error that says what is missing."""
    try:
        return RetrievalScope(
            corpus=str(corpus_id or ""),
            notebook_ids=notebook_ids,
            mode="ontology",
            snapshot_id=snapshot_id,
            limit=limit,
            vector=vector,
            terms=terms,
        )
    except InvalidInputError as error:
        raise InvalidInputError(f"{error} (retrieval_mode=ontology)") from error


async def _require_ontology_enabled() -> None:
    """Ontology retrieval is offered only where ontology mode is on and gated.

    The same activation prerequisite as the ontology router: the flag, a valid
    configuration, and an app password. Without the password the auth
    middleware lets anonymous requests through, so this check is what keeps
    published evidence behind the gate the router applies.
    """
    from open_notebook.ontology.config import get_ontology_settings
    from open_notebook.utils.encryption import get_secret_from_env

    settings = get_ontology_settings()
    if not settings.enabled or not get_secret_from_env("OPEN_NOTEBOOK_PASSWORD"):
        raise InvalidInputError("Ontology retrieval is not enabled on this deployment")
    if not settings.config_valid:
        raise ConfigurationError(
            "Ontology configuration is invalid: " + ", ".join(settings.config_errors)
        )


async def _search_ontology(search_request: SearchRequest, notebook_ids: List[str]):
    """Ontology search: no model is needed unless vector discovery is asked for."""
    from open_notebook.ontology.readiness import evaluate_ask_models

    await _require_ontology_enabled()
    if search_request.vector_discovery:
        readiness = await evaluate_ask_models()
        if "embedding" in readiness.missing:
            raise ConfigurationError(
                "Ontology vector discovery needs an embedding model that is "
                "usable in this deployment. Configure one under Manage → Models, "
                "or search without vector discovery."
            )
    scope = _ontology_scope(
        corpus_id=search_request.corpus_id,
        notebook_ids=notebook_ids,
        snapshot_id=search_request.snapshot_id,
        vector=search_request.vector_discovery,
        limit=search_request.limit,
        terms=(search_request.query,),
    )
    registry = await retrieve_evidence(scope, search_request.query)
    return SearchResponse(
        results=registry.evidence,
        total_count=len(registry.rows),
        search_type="ontology",
        ontology=registry.as_response(),
    )


@router.post("/search", response_model=SearchResponse)
async def search_knowledge_base(search_request: SearchRequest):
    """Search the knowledge base using text or vector search."""
    try:
        if search_request.retrieval_mode == "ontology":
            # Ontology retrieval names a corpus, so it checks that before the
            # notebook scope: an empty scope is never widened to everything.
            await _require_ontology_enabled()
            notebook_ids = list(search_request.scope_notebook_ids) or []
            return await _search_ontology(search_request, notebook_ids)

        notebook_ids = await resolve_notebook_scope(search_request.scope_notebook_ids)

        if search_request.type == "vector":
            # Check if embedding model is available for vector search
            if not await model_manager.get_embedding_model():
                raise HTTPException(
                    status_code=400,
                    detail="Vector search requires an embedding model. Please configure one in the Models section.",
                )

            results = await vector_search(
                keyword=search_request.query,
                results=search_request.limit,
                source=search_request.search_sources,
                note=search_request.search_notes,
                minimum_score=search_request.minimum_score,
                notebook_ids=notebook_ids,
            )
        else:
            # Text search
            results = await text_search(
                keyword=search_request.query,
                results=search_request.limit,
                source=search_request.search_sources,
                note=search_request.search_notes,
                notebook_ids=notebook_ids,
            )

        return SearchResponse(
            results=results or [],
            total_count=len(results) if results else 0,
            search_type=search_request.type,
        )

    except InvalidInputError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except DatabaseOperationError as e:
        logger.error(f"Database error during search: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Unexpected error during search: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


async def _prepare_ask(ask_request: AskRequest):
    """Validate one Ask request, before any answer is generated.

    The cheapest checks come first: a malformed or unknown notebook scope fails
    before any model lookup can mask it. Ontology mode additionally requires
    the corpus, the feature flag and the models its workflow needs, and its
    notebook scope is never widened: an empty scope is refused rather than
    read as the whole knowledge base.
    """
    ontology = ask_request.ontology_options
    if ontology is not None:
        await _require_ontology_enabled()
        notebook_ids = list(ask_request.scope_notebook_ids) or []
        _ontology_scope(
            corpus_id=ontology.corpus_id,
            notebook_ids=notebook_ids,
            snapshot_id=ontology.snapshot_id,
            vector=ontology.vector,
            limit=ontology.limit,
            terms=(ask_request.question,),
        )
    else:
        # Cheapest check first: a malformed or unknown scope fails before any
        # model lookup or embedding check can mask it.
        notebook_ids = await resolve_notebook_scope(ask_request.scope_notebook_ids)

    # Validate models exist
    strategy_model = await Model.get(ask_request.strategy_model)
    answer_model = await Model.get(ask_request.answer_model)
    final_answer_model = await Model.get(ask_request.final_answer_model)

    if not strategy_model:
        raise HTTPException(
            status_code=400,
            detail=f"Strategy model {ask_request.strategy_model} not found",
        )
    if not answer_model:
        raise HTTPException(
            status_code=400,
            detail=f"Answer model {ask_request.answer_model} not found",
        )
    if not final_answer_model:
        raise HTTPException(
            status_code=400,
            detail=f"Final answer model {ask_request.final_answer_model} not found",
        )

    # In ontology mode, reject a request model the deployment's policy does not
    # allow before the streaming response starts, where the error would only
    # reach the client as an in-band event.
    await guard_ask_models(
        strategy_model,
        answer_model,
        final_answer_model,
        require_embedding=ontology is None or ontology.vector,
    )

    if ontology is not None:
        await prepare(
            {
                "corpus_id": ontology.corpus_id,
                "notebook_ids": notebook_ids,
                "snapshot_id": ontology.snapshot_id,
                "vector": ontology.vector,
                "limit": ontology.limit,
            },
            {},
            strategy_model=strategy_model,
            answer_model=answer_model,
            final_answer_model=final_answer_model,
        )

    if ontology is None:
        # Keyword and graph retrieval in ontology mode work without embeddings;
        # the ordinary Ask does not.
        if not await model_manager.get_embedding_model():
            raise HTTPException(
                status_code=400,
                detail="Ask feature requires an embedding model. Please configure one in the Models section.",
            )
    return (
        strategy_model,
        answer_model,
        final_answer_model,
        notebook_ids,
        ontology,
    )


async def stream_ask_response(
    question: str,
    strategy_model: Model,
    answer_model: Model,
    final_answer_model: Model,
    notebook_ids: List[str],
    ontology: Optional[Any] = None,
) -> AsyncGenerator[str, None]:
    """Stream the ask response as Server-Sent Events.

    The events are the ones this route always sent; ontology mode adds the
    same ones and, at the end, the evidence report both Ask routes return.
    """
    try:
        final_answer = None
        evidence: Optional[dict] = None
        if ontology is None:
            graph = ask_graph
            state: dict = dict(question=question, notebook_ids=notebook_ids)
        else:
            await _require_ontology_enabled()
            graph = ontology_graph()
            state = dict(
                question=question,
                notebook_ids=notebook_ids,
                corpus_id=ontology.corpus_id,
                snapshot_id=ontology.snapshot_id,
                vector=ontology.vector,
                limit=ontology.limit,
            )

        # LangGraph accepts a partial state dict at runtime, but its typed
        # overloads require the full state type (langgraph typing limitation).
        async for chunk in graph.astream(  # type: ignore[call-overload]
            input=state,
            config=dict(
                configurable=dict(
                    strategy_model=strategy_model.id,
                    answer_model=answer_model.id,
                    final_answer_model=final_answer_model.id,
                )
            ),
            stream_mode="updates",
        ):
            if "agent" in chunk:
                strategy_data = {
                    "type": "strategy",
                    "reasoning": chunk["agent"]["strategy"].reasoning,
                    "searches": [
                        {"term": search.term, "instructions": search.instructions}
                        for search in chunk["agent"]["strategy"].searches
                    ],
                }
                yield f"data: {json.dumps(strategy_data)}\n\n"

            elif "provide_answer" in chunk:
                for answer in chunk["provide_answer"]["answers"]:
                    answer_data = {"type": "answer", "content": answer}
                    yield f"data: {json.dumps(answer_data)}\n\n"

            elif "write_final_answer" in chunk:
                final_answer = chunk["write_final_answer"]["final_answer"]
                final_data = {"type": "final_answer", "content": final_answer}
                yield f"data: {json.dumps(final_data)}\n\n"

            elif "write_ontology_answer" in chunk:
                # Held back: the citation check may still edit this prose, and
                # an event cannot be retracted.
                final_answer = chunk["write_ontology_answer"]["final_answer"]

            elif "verify" in chunk:
                # The verified prose is the answer; a rejected citation never
                # reaches the client.
                final_answer = chunk["verify"].get("final_answer", final_answer)
                evidence = chunk["verify"].get("ontology_evidence") or evidence
                final_data = {"type": "final_answer", "content": final_answer}
                yield f"data: {json.dumps(final_data)}\n\n"

        # Send completion signal
        completion_data: dict = {
            "type": "complete",
            "final_answer": final_answer,
        }
        if evidence is not None:
            completion_data["evidence"] = evidence
        yield f"data: {json.dumps(completion_data)}\n\n"

    except Exception as e:
        from open_notebook.utils.error_classifier import classify_error

        # Typed errors already carry a user-facing message; only raw provider
        # exceptions need classifying.
        if isinstance(e, OpenNotebookError):
            user_message = str(e)
        else:
            _, user_message = classify_error(e)
        logger.error(f"Error in ask streaming: {str(e)}")
        error_data = {"type": "error", "message": user_message}
        yield f"data: {json.dumps(error_data)}\n\n"


@router.post("/search/ask")
async def ask_knowledge_base(ask_request: AskRequest):
    """Ask the knowledge base a question using AI models."""
    try:
        (
            strategy_model,
            answer_model,
            final_answer_model,
            notebook_ids,
            ontology,
        ) = await _prepare_ask(ask_request)

        # For streaming response
        return StreamingResponse(
            stream_ask_response(
                ask_request.question,
                strategy_model,
                answer_model,
                final_answer_model,
                notebook_ids,
                ontology=ontology,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error in ask endpoint: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Ask operation failed: {str(e)}")


@router.post("/search/ask/simple", response_model=AskResponse)
async def ask_knowledge_base_simple(ask_request: AskRequest):
    """Ask the knowledge base a question and return a simple response (non-streaming)."""
    try:
        (
            strategy_model,
            answer_model,
            final_answer_model,
            notebook_ids,
            ontology,
        ) = await _prepare_ask(ask_request)

        # Run the ask graph and get final result
        final_answer = None
        evidence = None
        if ontology is None:
            graph = ask_graph
            state: dict = dict(question=ask_request.question, notebook_ids=notebook_ids)
        else:
            graph = ontology_graph()
            state = dict(
                question=ask_request.question,
                notebook_ids=notebook_ids,
                corpus_id=ontology.corpus_id,
                snapshot_id=ontology.snapshot_id,
                vector=ontology.vector,
                limit=ontology.limit,
            )
        # LangGraph accepts a partial state dict at runtime, but its typed
        # overloads require the full state type (langgraph typing limitation).
        async for chunk in graph.astream(  # type: ignore[call-overload]
            input=state,
            config=dict(
                configurable=dict(
                    strategy_model=strategy_model.id,
                    answer_model=answer_model.id,
                    final_answer_model=final_answer_model.id,
                )
            ),
            stream_mode="updates",
        ):
            if "write_final_answer" in chunk:
                final_answer = chunk["write_final_answer"]["final_answer"]
            if "write_ontology_answer" in chunk:
                final_answer = chunk["write_ontology_answer"]["final_answer"]
            if "verify" in chunk:
                # The citation check may remove keys it rejected.
                final_answer = chunk["verify"].get("final_answer", final_answer)
                evidence = chunk["verify"].get("ontology_evidence") or evidence

        if not final_answer:
            raise HTTPException(status_code=500, detail="No answer generated")

        return AskResponse(
            answer=final_answer,
            question=ask_request.question,
            ontology=evidence,
        )

    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error in ask simple endpoint: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Ask operation failed: {str(e)}")
