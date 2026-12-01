# ADR-0XX: marker is the default PDF engine; MinerU is a hosted-API fallback

- **Status**: Accepted
- **Date**: 2026-11
- **Related**: [ADR-007](ADR-007-optin-runtimes.md) (opt-in runtimes), [ADR-002](ADR-002-external-libraries.md) (external libraries), [Content Processing Engines](../../3-USER-GUIDE/content-processing-engines.md)

## Context

PDFs are the most common upload and the format where extraction quality matters most. Content-core's PDF path uses pdfplumber, which recovers a text layer but loses table structure, formula markup and multi-column ordering. marker-pdf and MinerU both produce structured markdown (tables, formulas, layout) and score substantially higher on layout-heavy documents.

Two constraints, both verified rather than assumed:

1. **Content-core accepts only `auto`/`simple`/`docling` for documents**, so marker and MinerU cannot be selected through it.
2. **marker and MinerU cannot share a Python environment.** marker depends on `pdftext`, which pins `pypdfium2==5.10.1` exactly; every MinerU from 4.1 onward requires `pypdfium2>=5.13.0`. No version pair satisfies both. (MinerU 4.0.12 was the one version that installed alongside marker, and it is unusable: its native `docvortex` calls a `pypdfium2` API that does not exist, so every render raises.)

## Decision

**PDFs route through a chain owned by this repository — marker, then MinerU (hosted API), then content-core — and marker is the default.**

- `open_notebook/utils/pdf_engines.py` owns the chain. `graphs/source.py` routes `.pdf` files to it only; every other type still goes to content-core's `extract_content()`, unchanged.
- **marker runs locally** and is baked into the deployment image, so the default works on the first request instead of after a boot-time install.
- **MinerU is called over its hosted API** (`mineru.net`), never installed. This is what makes "both engines available" possible at all, and it reuses the "remote service configured by env var" shape ADR-007 already established for Crawl4AI.
- **Fallback is explicit and ordered**, and a failing engine is logged with its name. MinerU is skipped entirely when no token is configured, so an unconfigured install degrades to content-core rather than failing.
- The MinerU token is a credential: stored in `ContentSettings` encrypted at rest, never returned by the settings API (only whether one is set).
- This is a deliberate exception to ADR-007's lean-image rule, scoped to a deployment that wants PDF quality as a product feature.

## Alternatives considered

- **Add the engines to content-core first** — the cleaner long-term boundary per ADR-002, but it lands in a different repo and blocks delivery; the adapter is small enough to upstream later.
- **Install both engines locally** — impossible: the `pypdfium2` conflict above. A local MinerU would require a second container and a file-handoff protocol.
- **MinerU only** — loses marker's local-first behavior and sends every confidential PDF to a third party.
- **Keep `auto`/`simple`** — the status quo; loses the structured output that motivated the change.

## Related: ontology imports do not use this chain

An ontology import (#19) needs locators this chain cannot give it: marker and MinerU return one markdown document, with no page number, clause label, table row or bounding box. `open_notebook/ontology/extraction/` therefore reads PDFs directly with `pdfplumber` (which marker and content-core both build on) and keeps those locators, per
[ADR-0XX-ontology-local-only-mode.md](ADR-0XX-ontology-local-only-mode.md)'s local-only policy. The general source-processing path keeps marker → MinerU → content-core unchanged.

## Consequences

- PDF quality improves materially, but **the image is larger** (marker's models are ~1 GB, downloaded on first use, not baked in) and the first PDF on a fresh volume is slow. `XDG_CACHE_HOME` must point at the data volume — marker ignores `HF_HOME`, so without it the models are re-downloaded on every container recreate.
- **MinerU uploads documents to a third party.** Users must be told, because marker tends to fail on exactly the scans and complex layouts someone would want a strong fallback for. The settings UI says so next to the token field. Deployments that cannot accept this should leave the token unset (the chain then stops at content-core) or point MinerU at a self-hosted instance.
- **The hosted API's output archive member name is not guaranteed** (`full.md` per its docs, `markdown.md` from the local SDK); the reader accepts either and fails loudly if neither is present.
- The fallback masks nothing: each skipped engine is logged at WARNING with its reason, so "which engine produced this text" is answerable from the worker log.
- Adding a third engine means adding one entry to the chain and one capability probe — not touching the graph.
