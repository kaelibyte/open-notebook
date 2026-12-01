# ADR-0XX: Ontology mode uses one local-only policy and a digest-pinned verifier

- **Status**: Accepted
- **Date**: 2026-11
- **Related**: #16, #17, #21

## Context

The native RACN engineering ontology handles controlled engineering evidence: drawings, supplier claims and requirement clauses. A hosted parser, embedding, language or speech service would send that content outside the protected installation. Several existing app flows can read the same source, including transformations, Chat, Ask, source processing and podcasts, so gating only the new ontology endpoints would not protect it. The app password authenticates a session but cannot identify the actor who imported or published an ontology snapshot.

## Decision

`OPEN_NOTEBOOK_ONTOLOGY_ENABLED` plus a configured app password is the single feature gate. Without both, `/api/ontology/*` is not registered and ordinary flows are unchanged. Operator mutations require a separately configured operator ID and credential, sent as a dedicated header; the actor is always the server-configured ID, never a request value.

Local-only processing is one shared policy in `open_notebook/ontology/`, enforced at client-construction boundaries in both API and worker, not only in the ontology router. Allowed providers resolve their effective endpoint and must match the role-specific allowlist for the modality. Parser selection resolves `auto` to local engines, rejects hosted PDF/URL/YouTube paths and validates Docling vision. Audio requires a configured local speech-to-text model; the content-core adapter passes validated configuration explicitly instead of trusting ambient variables. Readiness is per operation, so a valid local Ask does not need import or publication configuration.

Publication uses an operator-supplied, digest-pinned Open Ontologies executable run as a subprocess with `--no-connect` and a fresh private data directory. The network control of the protected deployment is the second, independent layer; application checks provide actionable errors for flows the network cannot distinguish.

## Alternatives considered

- Reusing the app password as the operator credential. It provides no actor identity, so every authenticated session would become an operator.
- Accepting an operator ID header from the client. It is trivially forgeable and would make audit records untrustworthy.
- Gating only the ontology router. Transformations, Chat, Ask, source processing and podcasts can read the same evidence.
- Relying only on network egress. It stops data leaving, but generic flows would hang instead of returning a clear configuration error.
- Importing the verifier as a library or downloading it at runtime. It would add an unpinned runtime dependency and bypass digest verification.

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
- No ontology schema or audit table exists in this step. #18 and #21 persist the resolved operator identity and verifier evidence when they add those records.
