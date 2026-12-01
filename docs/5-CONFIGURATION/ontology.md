# Ontology mode

Ontology mode is an opt-in, protected installation profile. It is for controlled engineering evidence: drawings, supplier claims and requirement clauses that must not leave the machine. The feature is absent by default. Ordinary Source, Search, Ask, Chat, transformations and podcasts behave as before unless it is enabled.

This page covers steps 1 and 3 of the native ontology work: the feature gate, operator boundary, local-only processing policy, readiness, local file import with page-aware extraction, the pinned Open Ontologies verifier, and the protected deployment. Review and publication arrive in later steps; their routes exist now at their final paths but return `501`.

## What the gate controls

`/api/ontology/*` is registered only when **both** conditions hold:

1. `OPEN_NOTEBOOK_ONTOLOGY_ENABLED` is `1`, `true`, `yes` or `on` (case-insensitive).
2. `OPEN_NOTEBOOK_PASSWORD` (or `OPEN_NOTEBOOK_PASSWORD_FILE`) is set.

If either is missing, the routes are not registered: they return `404` and do not appear in `/openapi.json`. Restart the API after changing either value.

The app password remains the outer authentication gate for every route. Operator mutations require an additional, separately configured credential.

## Operator authentication

Operator mutations are `POST /api/ontology/imports`, `POST /api/ontology/reviews` and `POST /api/ontology/snapshots/{id}/publish`. Each requires the operator identity and credential to be configured (an unconfigured operator is `503`), and then both headers:

```http
Authorization: Bearer <app password>
X-Open-Notebook-Operator-Token: <operator credential>
```

The actor written to future audit records is always `OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_ID`. The server never reads an operator ID from the request, so a caller cannot choose or forge the actor. A missing or wrong operator credential is `403`, including when the operator configuration is incomplete. The app password alone is never enough.

Store the credential in a file and point `OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN_FILE` at it in the protected deployment. The inline variable is for development. Rotate the operator credential by replacing the secret file and restarting the API; rotate the app password independently through its own secret.

## Readiness

`GET /api/ontology/readiness` is available to any app-password session. It returns booleans and check IDs only: never the operator ID, password, token, endpoint values or executable path.

```json
{
  "enabled": true,
  "import_ready": true,
  "ask_ready": false,
  "publication_ready": false,
  "checks": {
    "app_password": true,
    "operator_identity": true,
    "operator_credential": true,
    "config_valid": true,
    "parser_selection_local": true,
    "parser_runtime": true,
    "ask_models_local": false,
    "ask_embedding_local": false,
    "verifier_configured": false,
    "verifier_digest": false,
    "verifier_preflight": false
  },
  "issues": ["ask_models_local", "ask_embedding_local", "verifier_configured"]
}
```

Readiness is per operation, not one global switch:

| Operation | Required checks |
|---|---|
| Import (local file or text) | App password, valid configuration, local parser selection and runtime. No language, TTS, parser HTTP endpoint or verifier is required when unused. Audio and video additionally need a local speech-to-text model. Embedding is only needed when the import asks for it |
| Ask | App password, valid configuration, and the actual request's strategy, answer and final-answer models plus its default embedding model. Import parser and verifier settings are irrelevant |
| Review and publication | App password, valid configuration, operator identity and credential, verifier path/digest/version and a passing preflight |

`GET /api/ontology/operator` requires the operator credential. It returns the configured operator ID and the cached verifier version, SHA-256 and preflight status. It never returns the token or executable path.

Startup logs one warning listing the failing check IDs when the mode is enabled but not ready. The log never includes configuration values. The verifier preflight runs once after migrations and is cached for the process; replacing the executable or its environment requires a restart.

### Router status codes

| Situation | Status |
|---|---|
| Feature off, or no app password | `404` (route absent) |
| No or wrong app bearer | `401` |
| Required readiness gate fails | `503` with the failing check IDs |
| Readiness passes, operator header missing or wrong | `403` |
| Import request is invalid (no manifest key, a key that leaves the root, an empty notebook list, a client-supplied operator or root) | `400` |
| Named corpus, notebook or expected snapshot does not exist | `404` |
| An import ran and its report is answered | `202` queued, or `200` for a dry run |
| Valid operator on a placeholder write | `501` |

## Local-only processing

The policy lives in `open_notebook/ontology/` and is shared by the API and worker. It applies to every flow that can read a source, not only the ontology routes. A guard runs before a client is constructed, so a hosted service is never contacted and the caller gets a typed `ConfigurationError` (`422` from the API, a failed job in the worker).

### Endpoints

Each of the three allowlists is a role:

- `OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS` for language, vision, speech-to-text and text-to-speech.
- `OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS` for embeddings.
- `OPEN_NOTEBOOK_ONTOLOGY_PARSER_ENDPOINTS` for an HTTP parser only.

An approved endpoint is an absolute `http` or `https` URL without credentials, query or fragment. Matching is exact on scheme, host and port, plus a path prefix on segment boundaries. Wildcard hosts are not allowed. A model origin does not authorize embedding or parser traffic. Ollama and oMLX receive no per-modality base URL when configured from the environment, so for those two providers an approved origin also admits the provider's own request paths on that same origin.

A provider's name never decides. A model, credential and management endpoint are allowed only when the endpoint the client will actually call resolves into the allowlist for that role. The resolved endpoint comes from the credential or request first, then the provider's own variables (for example `OPENAI_BASE_URL`, `MISTRAL_BASE_URL` or `AZURE_OPENAI_ENDPOINT`). A provider with no configured endpoint is rejected, because its client would fall back to a public service. Vertex is never allowed, since its clients take no configurable endpoint. A stale higher-precedence variable is still judged, for example a hosted `OLLAMA_BASE_URL` overriding a local `OLLAMA_API_BASE`.

Azure is resolved the way an Azure credential stores it: a modality-specific endpoint comes from `endpoint_llm`, `endpoint_embedding`, `endpoint_stt` or `endpoint_tts` (the `AZURE_OPENAI_ENDPOINT_LLM`, `_EMBEDDING`, `_STT` and `_TTS` variables), and the generic `endpoint` / `AZURE_OPENAI_ENDPOINT` is the fallback. So a credential with only an approved `endpoint_llm` is admitted, and the policy judges that endpoint rather than a generic one.

### Parsers

In ontology mode:

- `mineru`, `firecrawl` and `jina` are rejected.
- URL `auto` is resolved to a local path rather than content-core's hosted fallback chain.
- A remote Crawl4AI URL must match `OPEN_NOTEBOOK_ONTOLOGY_PARSER_ENDPOINTS`.
- Docling vision, when enabled, must point at an approved model endpoint.
- YouTube fetching is rejected because transcripts are outbound.
- The native PDF chain never falls back to MinerU.

In-process `marker`, `simple` and `docling` need no parser endpoint. Marker and Docling may download model weights on first use; a truly offline installation must bake or mount those assets read-only before activation.

### Speech and podcasts

Audio and video sources require a configured default speech-to-text model that satisfies the model policy. With no such model, processing fails before content-core constructs its default hosted Whisper client. Text and PDF imports do not need a speech model.

Podcast outline/transcript language models and every voice model are checked at the actual worker entry point, using each model record's real type. In ontology mode a policy rejection fails the job; it never deletes a profile to continue with another model.

### Ask

Both Ask endpoints validate the request's three selected models and its effective embedding model before the graph or the streaming response starts. A valid local Ask therefore works even when import parsing and publication are unconfigured. An unrelated hosted default model does not block Ask; a hosted model actually selected by the request is rejected.

## Importing local files

An import reads a JSON manifest inside the read-only import root
(`OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT`) and turns each file into an ordinary,
managed Source plus the ontology records a later snapshot cites. Parsing is
local: PDF layout comes from `pdfplumber`, OCR from Apple Vision or a local
Tesseract, DOCX structure from `python-docx`, and legacy DOC/RTF from the
operator-approved LibreOffice converter. Nothing is uploaded.

### The manifest

The manifest is a file at the top of the import root. It names its corpus and
its items; each item names a file by a relative key and, optionally, the
collection it belongs to, a label, an expected SHA-256 and a reference the
operator uses to find it.

```json
{
  "version": "racn-manifest-1",
  "corpus": "coolant-hose",
  "label": "Coolant hose collection",
  "items": [
    {"key": "customer/CES 25025 Rev 001.pdf", "collection": "customer",
     "label": "Hose, plastic coolant resistant"},
    {"key": "internal/GMW15468.pdf", "collection": "internal"},
    {"key": "supplier/annex.docx", "collection": "supplier", "sha256": "…"}
  ]
}
```

Keys are validated before they are resolved and again on the resolved form, so
`..`, an absolute path, a reserved device name or a symlink that points out of
the root is reported as `unresolved` rather than read.

### Requesting an import

```http
POST /api/ontology/imports
Authorization: Bearer <app password>
X-Open-Notebook-Operator-Token: <operator credential>

{
  "manifest_key": "manifest.json",
  "corpus": "ontology_corpus:…",
  "notebook_ids": ["notebook:…"],
  "expected_snapshot": null,
  "dry_run": false
}
```

The operator is always the server-configured identity, and the root always
comes from the environment: a body that sets `operator_id` or `root` is
rejected. `POST` answers `202` with the queued job, or `200` with the finished
report when `dry_run` is true. `GET /api/ontology/imports/{job_id}` answers one
job and `GET /api/ontology/imports?corpus=…` lists recent ones. A job reports
document counts and manifest-reference counts separately:

```json
{
  "job_id": "6f0c…", "status": "succeeded", "dry_run": false,
  "document_count": 2, "reference_count": 2,
  "report": {
    "counts": {"created": 1, "reused": 1, "reextracted": 0,
               "failed": 0, "skipped": 0},
    "references": {"customer": 1, "internal": 1},
    "inventory": {"counts": {"matched": 2, "unsupported": 0,
                             "missing": 0, "unresolved": 0}},
    "items": [{"key": "customer/CES 25025 Rev 001.pdf", "outcome": "created",
               "source_id": "source:…", "segment_count": 84, "…": "…"}]
  }
}
```

A dry run classifies every item as **matched**, **unsupported**, **missing** or
**unresolved**, and writes no Source, binding, asset or segment. The report
names manifest keys and record ids only, never configured paths.

### What the extract keeps

Every segment keeps the document's original-language text (a bilingual page
stays bilingual) and the locators a citation needs: the physical page, the
printed page label when the page carries one, the clause number a paragraph
belongs to (including multi-level numbers such as `4.2.1.1`), table, row and
column labels, footnotes and figure references, and a bounding box. So that a
citation opens the right place:

- A running header, footer, repeated legal notice or page furniture is not
  content and never becomes a segment. Only the page margins are furniture:
  a requirement quoted again in the body of another page stays in both.
- A decimal in running text (`0.8 mm`, `120.5 mm`) is a measurement, not a
  clause; a number is a clause when it continues the document's numbering.
- A merged table cell is recorded once and marked, never repeated as a value.
- A page with no text layer is OCR'd when an engine is configured; OCR reads
  only that page. A page that can be neither read nor OCR'd (or a mixed
  document whose scanned page OCR cannot read) fails the item with the page
  numbers and the reason: `ocr_unsupported` when no engine is configured,
  `page_unreadable` when an engine returned nothing. A scan is never skipped
  while the import reports success.
- Glyphs the PDF gives no Unicode mapping for are dropped rather than stored
  as `(cid:N)` placeholders.

### Repeatability and integrity

The same manifest over unchanged bytes produces the same identities: the
Source, the asset version, the extraction and every segment keep their keys,
and the second run reports the item as `reused` without parsing again. Changed
bytes become a new asset version with a new Source and a new extraction; the
earlier version and its Source are left as they were.

Nothing reaches a snapshot on bad input. A truncated or empty extract fails
its item before any record is staged. The file is hashed again after it is
read; if it changed or disappeared in between, the item fails as `integrity`
and no binding points at bytes that no longer exist. A document too large for
one transaction is staged as several batches under one extraction, so size is
never a reason to refuse a file. When an item does fail, the Source it had
written is removed again, so a failed import never leaves a Source linked to a
notebook with nothing behind it; a retry reuses a Source an interrupted
attempt left and stages the missing records.

A dry run is not just an inventory pass: it parses every matched file with the
configured extractor, so a scanned page nobody can read or a document without
a text layer is reported as a failed item with its reason instead of as
`matched`. It still stages no ontology record and publishes nothing.

The Source holds the page-aware text and its provenance (`processing_info`).
The generic source-parsing path is not run again for a file the importer
handled: serving the file reuses the stored extract while its provenance still
matches the file on disk.

### Local OCR and Office support

| Format | Support |
|---|---|
| PDF | Always, with the text layer; scanned pages need an OCR engine |
| DOCX | Always (`python-docx`) |
| DOC, RTF | Only with `OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER` set to a local LibreOffice |
| TXT, MD, CSV | Read as UTF-8 text |

On macOS, `OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE=auto` uses the built-in Vision
framework (the system `swiftc` compiles a small helper once into the scratch
directory). On Linux, set `tesseract` and install the binary and language
packs, or set `none` and import text-layer PDFs only. A scanned page with no
engine, a legacy document with no converter and a spreadsheet are reported
with the exact action that fixes them.

## Pinned Open Ontologies verifier

The verifier is [Open Ontologies](https://github.com/fabio-rovai/open-ontologies), pinned to release **v2.1.0**. It is not a Python dependency and is never downloaded at runtime. The operator supplies an absolute executable path and the matching SHA-256; the app refuses a missing file, a relative path, a non-executable file or a digest mismatch.

Download the asset for the worker architecture from the v2.1.0 release and check it against the release `SHASUMS.txt`:

| Worker platform | Release asset | SHA-256 |
|---|---|---|
| Linux x86-64 (protected worker) | `open-ontologies-x86_64-unknown-linux-gnu` | `ead03c7148a66ea0fe01cbdaa289d47361c2a4d54619a60f805a72a2c57e81bb` |
| macOS Apple Silicon (local development) | `open-ontologies-aarch64-apple-darwin` | `493f6db51550112528d19f3ca88caf133b46c2a9054a195a98bc588b57ba07b6` |
| macOS x86-64 | `open-ontologies-x86_64-apple-darwin` | `d2aacac75b2301eb3ce8f49000a8cc0bc7dd7edbf01fa36ac422ffdf4aaf11ee` |
| Windows x86-64 | `open-ontologies-x86_64-pc-windows-msvc.exe` | `1d81ff3933868bfed001b63d8bdd6f9cb3c0807389d4e3064a51a41d7d60f480` |

The Apple Silicon and Linux x86-64 files have different digests and are not interchangeable. v2.1.0 has no Linux aarch64 asset: the protected worker must be Linux x86-64, or you must supply a separately pinned build and record its digest.

Mount the binary read-only into the API and worker containers at an absolute path, set `OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH` to that path, and set `OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SHA256` to the expected digest. Set `OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION=2.1.0` to require the reported version.

Preflight runs `--help`, a `status` call in a fresh data directory, and a small synthetic Turtle load/reason/stats batch in one process. A failed preflight is a readiness failure, not an API crash, so the operator can read which check failed.

Each run gets a new private directory under `OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SCRATCH_ROOT`, a fresh store, `--no-connect`, and no reused data directory. The runner accepts only local batch verbs and paths beneath its own run directory; it refuses URLs, absolute paths and `..`. The verifier reads staged files and writes only its own output. SurrealDB remains the source of record, and a scratch path is never durable evidence. Publication steps in #21 copy closure exports and certificates into an artifact manifest before the run is closed.

## Protected deployment

Use the standalone file [deploy/ontology/docker-compose.yml](../../deploy/ontology/docker-compose.yml), not an override of the repository's ordinary compose file. It runs separate API and worker services from the same digest-pinned image, attaches every service only to internal networks, publishes the minimum UI/API ports on `127.0.0.1`, mounts secrets and the verifier read-only, and supplies only approved local endpoints. The [deployment README](../../deploy/ontology/README.md) covers preparation, image and model preloading, startup, the egress check and teardown.

Do not add a second network to these containers. Network isolation is what stops a third-party library from using an unapproved URL; the application policy gives an actionable error for the app's own model and parser paths, not a guarantee for arbitrary sockets.

## Local storage and backup

Ontology mode keeps everything in SurrealDB: the corpus, its snapshots, the records an import stages and one `ontology_import_job` row per import attempt (migration 30). The imported files themselves stay in the read-only collection directory the operator mounted; an import reads them and writes nothing back. OCR renders and converter output go to a private scratch directory that is deleted when the item finishes, and verifier scratch runs are disposable, so neither belongs in a backup.

Back up the SurrealDB volume together with the collection directory; a snapshot's evidence locators refer to source records and the files they were read from, which must be restored together. Sources the importer created are ordinary Source records, so an existing `./data/uploads/` or database backup restores them as it always has. Keep secrets (`app_password`, `encryption_key`, `operator_token`) out of the backup archive, or encrypt the archive. Losing `OPEN_NOTEBOOK_ENCRYPTION_KEY` makes stored provider credentials unreadable.

## Troubleshooting

**`/api/ontology` returns 404.** The feature flag is off, it is not one of the accepted true values, or no app password is set. Check both and restart the API.

**Writes return 503.** Read `GET /api/ontology/readiness` and the check IDs in the response. Import needs a local parser; publication needs the operator configuration and a verified verifier.

**Writes return 403.** The operator header is missing, wrong, or the operator ID/credential is not configured. The app password is not the operator credential.

**Model or parser calls fail with a configuration error.** The selected provider is hosted, it has no effective URL, or its URL is not in the matching allowlist. Remember that an environment variable can outrank a credential-linked URL. Readiness and the error message name the issue without printing the endpoint.

**Preflight fails.** Confirm the executable architecture matches the worker, the SHA-256 matches the file you mounted, the file is executable, and the scratch root is writable by both the API and worker users. Version mismatch means `OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION` and the binary disagree.

**An import answers 503 about `import_root`.** `OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT` is unset, relative, or not a directory the process can read. Set it to an absolute path in both the API and the worker and restart them.

**Import items are `unsupported`.** The file's format needs a local component that is not configured: set `OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER` for DOC/RTF, or convert a spreadsheet to PDF or DOCX. A scanned PDF needs `OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE` with an installed engine.

**Import items are `unresolved`.** The key is outside the import root (it contains `..`, is absolute, or a symlink points out of the root), is not a regular file, or is empty. The item's `detail` says which.

**An item failed with `integrity`.** The file changed or disappeared while it was being read. Re-run the import; the new bytes become a new asset version rather than overwriting the old one.

**An import stays `queued`.** The worker is not running. `make worker-start` (or the protected compose worker) processes the queued `ontology_import` command.

**First source processing fails offline.** Marker, Docling and tiktoken assets were not pre-baked. Either prepare and mount them read-only or use the `simple` parser for the initial protected setup.
