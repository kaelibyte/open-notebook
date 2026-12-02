# ADR-0XX: The ontology graph is one scoped projection, and shows what was asserted, never what was inferred

- **Status**: Accepted
- **Date**: 2026-12
- **Related**: #16, #18, #20, #21, #22, #40, [ADR-008](ADR-008-notebook-scoped-search.md), [ADR-011](ADR-011-design-token-system.md)

## Context

The corpus records a knowledge graph — editions, requirements and their
evidence, references between specifications, and, through `ontology_axiom`
assertions, the class hierarchy — but nothing in Open Notebook lets a reader
see it. The Requirements workspace shows one application matrix; the evidence
viewer opens one citation. A reader asking "what else references this
standard", "what does this requirement rest on", or "which test methods does the
corpus actually cite" rebuilds the answer from PDFs one at a time.

Two forces decide the shape of the answer. A class hierarchy *is* an asserted
relation here: the ontology stores TBox statements as `ontology_assertion`
rows, the export separates them into `schema.ttl`, and the semantic review
refuses to reason over them as knowledge, so a picture that drew the hierarchy
as fact — or drew an unapproved candidate as a requirement — would contradict
both. And the graph is not corpus-wide: every ontology read is scoped by the
corpus, the caller's notebooks resolved live to sources and assets
(`repository.resolve_scope`) and the corpus' active published snapshot, so a
graph endpoint that read all assertions of a corpus would be the first
ontology surface to ignore that scope.

## Decision

- **One read-only projection, `GET /api/ontology/graph`,** answers with nodes,
  edges and the provenance of each: candidates and review state, the editions
  a statement was read under, and `superseded` for a statement resting on an
  edition the corpus has replaced. `mode`, `focus`, `depth`, `limit` and
  `query` narrow the view; every scope check is `resolve_scope`'s, and an
  unscopeable corpus is a `400`, never an empty picture.
- **Only a governing revision promotes.** Requirement-level edges
  (`verifiedBy`, `appliesToComponent`, `appliesToMaterial`,
  `constrainsProperty`, `concernsPart`) come from the highest approved
  revision, or from the highest unsuperseded one when none is approved. A
  superseded revision contributes nothing.
- **The TBox is its own view.** `mode=schema` returns `subClassOf` edges only,
  drawn as asserted axioms, and never infers a transitive edge. Axioms appear
  in no instance mode.
- **A raw statement stays raw.** A statement whose object is an IRI is drawn on
  a dotted `asExtracted` edge labelled as extracted; a statement whose object
  is a literal is counted in `diagnostics` rather than drawn.
- **Size is bounded on the server.** Nodes and edges are sorted by id, so the
  same request returns the same bytes; a capped view keeps the highest-degree
  nodes and reports `truncated` with per-kind counts.
- **Outcomes and lineage are read, not computed twice.**
  `POST /api/ontology/graph/applicability` re-keys one recorded matrix (flagging
  a matrix whose snapshot is no longer active as `stale`), and
  `GET /api/ontology/graph/lineage` replays the publication chain with a diff
  per step through `comparison.compare_assertions`.
- **No source text.** The response carries identifiers, designations, locators
  and digests only.

## Alternatives considered

- **A client-side graph built from the existing endpoints.** Cheapest, but it
  shows only what one matrix chose: no references, no hierarchy, no
  cross-edition view, and no way to bound a corpus-wide read.
- **A generic graph API over the ontology tables.** It hands the browser raw
  records under a scope the client would have to re-implement, making the
  client responsible for the live-binding, revision and axiom rules.
- **A materialized edge table written on publish.** A second source of truth
  that can disagree with the snapshot and the scope, plus a new lifecycle.

## Consequences

- `open_notebook/ontology/graph.py` owns the projection, vocabulary and
  bounding; API handlers stay thin and the frontend owns layout and
  interaction only.
- The relation vocabulary is versioned (`GRAPH_FORMAT`), so an edge kind added
  later is a bump a client can detect.
- A graph read loads the pinned snapshot's items, so its cost grows with the
  snapshot. Narrowing through `focus` and `query` narrows the response, not
  necessarily the read; caching is a later decision made on measurement.
- The graph inherits review, supersession and the live binding without a new
  lifecycle, because it writes nothing.
- Extending the workbench to inferred edges, SPARQL-style queries or a
  materialized projection changes what the picture *claims*, and needs a new
  record.
