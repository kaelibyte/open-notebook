# ADR-0XX: Ontology mode uses one local-only policy and a digest-pinned verifier

- **Status**: Accepted
- **Date**: 2026-11
- **Updated**: 2026-12 (model policy, after #28 / #23)
- **Related**: #16, #17, #18, #21, #23, #28

## Context

The native RACN engineering ontology handles controlled engineering evidence: drawings, supplier claims and requirement clauses. A hosted parser, embedding, language or speech service would send that content outside the protected installation. Several existing app flows can read the same source, including transformations, Chat, Ask, source processing and podcasts, so gating only the new ontology endpoints would not protect it. The app password authenticates a session but cannot identify the actor who imported or published an ontology snapshot.

## Decision

`OPEN_NOTEBOOK_ONTOLOGY_ENABLED` plus a configured app password is the single feature gate. Without both, `/api/ontology/*` is not registered and ordinary flows are unchanged. Operator mutations require a separately configured operator ID and credential, sent as a dedicated header; the actor is always the server-configured ID, never a request value.

Local-only processing is one shared policy in `open_notebook/ontology/`, enforced at client-construction boundaries in both API and worker, not only in the ontology router. Each client resolves its **effective endpoint** and that endpoint must match the role-specific allowlist for the modality; a provider's name is never the test, so a hosted-provider client pointed at an approved self-hosted endpoint is allowed. Since [#28](https://github.com/kaelibyte/open-notebook/pull/28) the judge is the endpoint, not the provider. Parser selection resolves `auto` to local engines, rejects hosted PDF/URL/YouTube paths and validates Docling vision. Audio requires a configured local speech-to-text model; the content-core adapter passes validated configuration explicitly instead of trusting ambient variables. Readiness is per operation, so a valid local Ask does not need import or publication configuration.

Publication uses an operator-supplied, digest-pinned Open Ontologies executable run as a subprocess with `--no-connect` and a fresh private data directory. The network control of the protected deployment is the second, independent layer; application checks provide actionable errors for flows the network cannot distinguish.

## Alternatives considered

- Reusing the app password as the operator credential. It provides no actor identity, so every authenticated session would become an operator.
- Accepting an operator ID header from the client. It is trivially forgeable and would make audit records untrustworthy.
- Gating only the ontology router. Transformations, Chat, Ask, source processing and podcasts can read the same evidence.
- Relying only on network egress. It stops data leaving, but generic flows would hang instead of returning a clear configuration error.
- Importing the verifier as a library or downloading it at runtime. It would add an unpinned runtime dependency and bypass digest verification.

## Update: the model policy is endpoint-based, not provider-based

The original decision text above said hosted model selections were rejected. That
was the intent at the time, but [#28](https://github.com/kaelibyte/open-notebook/pull/28)
made the policy judge each client's effective endpoint against the role's
allowlist. A hosted provider therefore works when its client talks to an approved
endpoint, and a provider with no configured endpoint is rejected because its
client would reach a public service. The protected Compose profile remains the
second layer, removing external egress entirely.

Allowing hosted models for ontology **retrieval and Ask** with scoped inputs was a
separate policy decision, taken in [#23](https://github.com/kaelibyte/open-notebook/issues/23)
and recorded in the update below.

## Update: hosted language and embedding models are a separate, opt-in policy (step 7, #23)

The feature flag and the transport policy are now two decisions.
`OPEN_NOTEBOOK_ONTOLOGY_ENABLED` turns ontology mode on;
`OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS` chooses which of two policies ontology
language and embedding callers run under.

- **Strict-local (default).** The endpoint allowlist described above still
  judges every model, embedding, speech and parser client. This is the
  protected deployment and it is unchanged by this step.
- **Hosted-enabled.** Language and embedding clients built for ontology
  Search and both Ask routes use Open Notebook's ordinary provider and
  credential selection, including the optional vector-discovery embedding
  call. The scope is applied *before* anything is sent: only the query, the
  bounded evidence inside the pinned snapshot and the selected notebooks, and
  the scoped evidence text for embeddings, leave the deployment. The whole
  corpus, a file and a source never do.

What stays local in both policies, because it is not an ontology Ask:

- Document parsing: the parser allowlist, local OCR engines, and the refusal
  of MinerU, Firecrawl, Jina, Docling vision endpoints, remote Crawl4AI and
  YouTube are unchanged and are independent of the model policy.
- Speech-to-text and text-to-speech clients remain judged by the model
  allowlist, because they process source content rather than answer ontology
  questions.
- Open Ontologies verification remains a local, digest-pinned executable; its
  readiness checks do not depend on a model.

Reasoning. The protected installation exists so that controlled engineering
evidence is not sent outside it. That protection is a property of the
deployment's network and of what a flow sends, not of a provider's name. A
hosted-enabled deployment is an explicit operator choice: it removes the
egress restriction for the two app services and accepts that the selected
evidence leaves the machine. Keeping it a separate flag means a deployment can
never switch policy by setting a default model by accident, and the strict
local behaviour, its error messages and its readiness checks stay exactly as
they were for everyone who does not set the flag.

Consequences.

- A hosted-enabled deployment needs a provider credential or key for the
  models it selects, configured in Open Notebook; there is no implicit
  fallback to a model with no credential.
- The deployment ships two Compose shapes: the protected profile (all
  networks internal) and the hosted-enabled override
  (`deploy/ontology/docker-compose.hosted.yml`, which adds an egress network
  for the API and worker only). `scripts/ontology/validate_compose.py` checks
  each, and `--hosted` checks that parsing and verification stayed local.
- Keyword and graph retrieval do not need an embedding model, so a
  deployment with no usable embedding model can still search and ask; only
  vector discovery and the ordinary Ask need one.

## Staging, export and publication (step 2 and after)

Migration 29 (#18) added the versioned ontology schema and private staging:
records a batch stages live in snapshot tables that are private to the
repository, and publication switches the corpus to a snapshot in one
compare-and-set transaction. Publication is **atomic but not yet controlled**:
the review and publish API routes return `501`, and the transaction does not
require a verifier report or a reviewer's approval. Those controls are
[#21](https://github.com/kaelibyte/open-notebook/issues/21).

The snapshot exporter is internal, has no operator-authorized route, and is not
yet the release-review artifact: the candidate graph can include draft
assertions and extracted passage text. The reviewed export (reviewed assertions,
stable evidence references, no document text or local paths, enforced notebook
scope) is tracked in [#31](https://github.com/kaelibyte/open-notebook/issues/31).

The verifier preflight is a startup capability check of the pinned binary, not a
verification of any snapshot.

## Import extraction (step 3)

An import (#19) reads a manifest inside one configured read-only root and extracts locally, with nothing sent anywhere:

- PDF text and layout come from `pdfplumber`; a page with no text layer is rendered and OCR'd by a local engine only (Apple Vision on macOS, a local Tesseract otherwise), configured by `OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE`.
- DOCX is read structurally with `python-docx` (already a content-core dependency). Legacy DOC and RTF need an operator-approved local converter (`OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER`, normally LibreOffice); without one they are reported as unsupported rather than silently skipped.
- Marker, MinerU and any hosted parser or OCR service are never used for an import, because none of them return the page, clause, table-cell and bounding-box locators a citation needs (see [ADR-0XX marker/MinerU](ADR-0XX-marker-mineru-pdf-engines.md)).
- The import stores the page-aware text directly on the managed Source and does not run the generic source graph again; serving that file reuses the stored extract while its provenance matches the file.

## Consequences

- The deployment must prepare local model, embedding and parser endpoints before activation; incomplete configuration fails closed with check IDs rather than falling back to hosted services.
- Operator credentials and endpoint allowlists are operational responsibilities, documented in [Ontology mode](../../5-CONFIGURATION/ontology.md).
- The verifier is a separate executable pinned per platform; v2.1.0 has no Linux aarch64 asset, so the protected worker must be Linux x86-64 or use a separately pinned build.
- Review and publication routes return `501` until their owning steps implement them. They already enforce the final authentication and readiness boundaries; the import route is implemented by #19.
- Migration 29 (#18) adds the ontology schema, and migration 30 (#19) adds one import job row per attempt. #21 persists the verifier evidence that governs publication
