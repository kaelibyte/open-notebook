# Asymmetric retrieval support (`task_type`)

## Problem

Asymmetric embedding models encode a search query differently from a stored
document. Zero Entropy's `zembed-1` wraps the two sides in different system
prompts (`query` vs `document`); Voyage v3+ and Cohere v3 use the same idea
under other names.

Before this change every embedding call in Open Notebook went through one path
with an identical payload, so **search queries were encoded as documents**.
Retrieval still worked, but the model was never used the way it was trained.

## Change

Four small edits plus one new module:

| File | What changed |
|---|---|
| `open_notebook/domain/notebook.py` | `vector_search()` passes `task_type="query"` |
| `open_notebook/utils/embedding.py` | `generate_embedding(s)` accept and forward `task_type` |
| `open_notebook/ai/models.py` | `get_embedding_model(task_type=...)` maps the short intent to Esperanto's `retrieval.query` / `retrieval.document` and puts it on the provider config |
| `open_notebook/ai/_esperanto_patches.py` | new — lets Esperanto's OpenAI-compatible provider actually send `task_type` |

Ingestion is deliberately untouched: it keeps `task_type=None`, so documents
are encoded exactly as before.

## Why the patch file exists

Esperanto's `EmbeddingModel._filter_unsupported_params()` drops `task_type`
for any provider that does not list it in `SUPPORTED_FEATURES`.
`OpenAICompatibleEmbeddingModel` lists nothing, so the field never reached the
HTTP body. The patch re-attaches it at `_get_api_kwargs()` time, only when a
caller actually set it.

The upstream-correct fix belongs in Esperanto (declare `task_type` support for
the OpenAI-compatible embedding provider, as it already does for google, jina
and transformers). Until then this module keeps the behaviour local.

## Safety properties

- Callers that never pass `task_type` produce byte-identical requests to before.
- Symmetric providers (openai, ollama, …) still drop the field — verified.
- If Esperanto changes shape, the patch logs a warning instead of raising.

## Verification

Live against a local `zembed-1` endpoint:

- ingest of a 53-chunk PDF logged `input_type=document` (50 + 3 batches)
- `POST /api/search` logged `input_type=query`
- both encodings of one text differ (cosine ≈ 0.93), confirming they are
  distinct and the intended one is applied

The magnitude of the retrieval-quality gain is not measured here; the small
hand-built cases used during development ranked identically under both
encodings. A corpus-level eval is the honest way to size the benefit.

## Building

```bash
docker build -f Dockerfile.overlay -t open-notebook-asym:1.15.1 .
```

`Dockerfile.overlay` sits on top of the pinned upstream image and copies only
the files above, so the frontend and virtualenv stay exactly as shipped.
