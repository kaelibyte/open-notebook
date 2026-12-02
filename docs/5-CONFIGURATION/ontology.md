# Ontology mode

Ontology mode is an opt-in, protected installation profile. It is for controlled engineering evidence: drawings, supplier claims and requirement clauses that must not leave the machine. The feature is absent by default. Ordinary Source, Search, Ask, Chat, transformations and podcasts behave as before unless it is enabled.

This page covers steps 1, 3 and 5 of the native ontology work: the feature gate, operator boundary, local-only processing policy, readiness, local file import with page-aware extraction, local semantic review, publication with an auditable history, the pinned Open Ontologies verifier, and the protected deployment.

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
| Review and publication | App password, valid configuration, operator identity and credential, verifier path/digest/version and a passing preflight, and the review, publication and evidence tables the decision history is written to (`evidence_store`) |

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
| Review or publish request is malformed, names a client-supplied actor, or records a deviation without supporting evidence | `400` |
| Snapshot is not staged, is empty or states no claim, or its scope is not the one the review names | `400` |
| Snapshot is missing | `404` |
| Two decisions race on one review version, the corpus pointer moved, or the binding generation changed | `409` |
| A review preflight names a version that is no longer current | `409` with `kind: "review_stale"` |
| An evidence id, or the file behind it, is outside the caller's live scope, or the original changed since the evidence was read | `404` from the evidence routes (`/view` and `/asset`); `/view` answers `200` with `render.mode: "unavailable"` and the reason when the record is readable but its file is not |
| The review cannot be approved or the publication is refused: a required check is incomplete, a conclusion or assertion was not acknowledged, or the approved binding changed | `409` with the gate problems |

## Model policy: strict-local and hosted-enabled

The feature flag and the model transport policy are separate decisions. `OPEN_NOTEBOOK_ONTOLOGY_ENABLED` turns the ontology routes on; `OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS` decides which model endpoints ontology **language and embedding** work may call. Both settings are enforced in the API and the worker.

The policy lives in `open_notebook/ontology/` and is shared by the API and worker. It applies to every flow that can read a source, not only the ontology routes. A guard runs before a client is constructed and judges the **effective endpoint** the client will call against a role-specific allowlist, so an unapproved endpoint is never contacted and the caller gets a typed `ConfigurationError` (`422` from the API, a failed job in the worker). The provider's name is not the test: a hosted-provider client pointed at an approved self-hosted endpoint is allowed, and a local provider whose client would reach a public service is not.

| Setting | Language and embedding clients | Parser, speech-to-text, text-to-speech | Open Ontologies verifier |
|---|---|---|---|
| `OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS` unset or false (strict-local, the protected deployment) | Endpoint allowlist, exactly as before | Endpoint allowlist | Local executable, digest-pinned |
| `OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS=true` (hosted-enabled deployment) | Open Notebook's own provider and credential selection: a model is used if it is configured with a credential or provider key | Endpoint allowlist, unchanged | Local executable, digest-pinned |

A value that is neither true nor false records `hosted_models` as a configuration error and keeps strict-local.

- **What the hosted policy changes.** Ontology Search, both Ask routes, the Ask strategy/answer/final models and the optional vector-discovery embedding call use the configured models as any other Open Notebook flow would. A hosted model is selected through the configured model or the configured default; nothing about the provider's name is special.
- **What it never changes.** Document parsing stays local in every deployment: the parser allowlist, the local OCR engines and the refusal of MinerU, Firecrawl, Jina, Docling vision endpoints, remote Crawl4AI and YouTube are unaffected. Speech-to-text and text-to-speech clients are judged by the model allowlist in both settings, because they process content rather than answer ontology questions. The verifier is a local digest-pinned executable in both; its status never depends on a model.
- **What still reaches a model.** Ontology retrieval applies the corpus and notebook scope first, and only the bounded, scoped evidence is assembled into the Ask prompt. A hosted deployment therefore sends the selected evidence passages, the question and the strategy terms, never the whole corpus and never a file. Embedding calls receive only the scoped evidence text.
- **Readiness.** `ask_models_local` and `ask_embedding_local` report whether the configured default models are usable **under the deployment's own policy**. With the hosted policy, a configured hosted default makes them true. Keyword and graph retrieval work without an embedding model, so a corpus can be searched and asked about with no embedding model at all; only vector discovery and the ordinary (non-ontology) Ask need one.

The protected Compose profile (`deploy/ontology/`) adds a second, independent layer: it removes external egress from the containers and keeps the internal-only networks, so even a hosted-enabled policy cannot reach a public service there. A separate hosted-enabled profile that permits connections to configured model endpoints from the API and worker is described in [Hosted-enabled deployment](#hosted-enabled-deployment).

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

Both Ask endpoints validate the request's three selected models before the graph or the streaming response starts, so a model the deployment's policy does not allow fails before any content is sent. An unrelated default model does not block a request that does not use it; the models the request actually selects are what the guard judges. The embedding model is required by the ordinary Ask and by ontology Ask only when vector discovery is selected.

`GET /api/ontology/readiness` reports `ask_models_local` and `ask_embedding_local` for the **configured defaults**, not for a particular request. Readiness is a hint; the request-time check is the authority.

## Search and Ask over the ontology

Search and both Ask routes opt into ontology retrieval per request. Nothing changes for a request that does not ask for it.

### What a request needs

- **The feature on.** `OPEN_NOTEBOOK_ONTOLOGY_ENABLED` must be true. With it off, an ontology request is `400` and the ontology routes stay absent.
- **The corpus.** `corpus_id` names the ontology corpus. It is mandatory: the selected notebooks belong to any number of corpora, so they cannot name one by themselves.
- **The notebooks.** `notebook_ids` must name at least one notebook. An empty scope is refused rather than read as "every notebook".
- **The snapshot, optional.** `snapshot_id` may pin a snapshot, and it must be the corpus' **active, published** snapshot. Without it the active snapshot is pinned. A staged or superseded snapshot is never read, because answering from it would cite what no longer governs.

### What retrieval does

1. The corpus, the notebooks and the pinned snapshot are resolved first, and the snapshot's records are read **through the live notebook scope**. Scope is applied before any ranking, and every graph hop (a typed reference from one claim, the edition a reference names, the evidence of a neighbour) re-checks it. A statement that a source was deleted, its file replaced or its notebook unlinked therefore removes access immediately.
2. The query is read for an exact target: an edition designation the corpus holds (`ISO 1402:2019`, or a family such as `ISO 1402`), or a clause (`clause 4.3.2`). The designation must start with a recognised standard prefix (`ISO`, `IEC`, `EN`, `DIN`, `ANSI`, …), so ordinary question words in front of it are not read as part of the name. The requirements of that edition exit first, then the passage printed at the named clause — restricted to that edition when the question names both, because the same clause number in another edition is a different requirement. A designation the corpus does not hold is reported as `missing` in the response; a held sibling edition never stands in for it, and another edition's clause is never promoted into an exact target for it.
3. Passage keyword hits follow, then requirements whose own statement matches, then a bounded graph expansion (at most two hops, at most four references per claim, at most two claims' evidence per hop).
4. Vector discovery is optional (`vector_discovery` on Search, `vector` on Ask). It embeds the **scoped evidence text** with the configured embedding model and always ranks below every keyword and graph hit. Without a usable embedding model a request that selects it fails with a configuration error instead of silently skipping it.

The request's own models are used through Open Notebook's configured providers. In a strict-local deployment those are the approved local endpoints; in a hosted-enabled deployment any configured provider, with the scope applied before any evidence reaches the model.

### What the answer carries

- **An evidence registry.** Each evidence record names its evidence ID, source ID, asset digest, edition, page, printed page label, clause, table / row / column or figure labels, and an optional normalized bounding box, plus its assertion and revision.
- **Applicability, separate from the prose.** For every cited claim the answer carries the review state and whether it is a candidate, knowledge type, assertion kind, the edition it was read under, the conditions it states and the other requirements that state a condition on the same parameter. A claim is a candidate until both the claim and the revision that cites the evidence are approved, the same rule the applicability evaluator applies. This is computed from the snapshot, never asked of the model.
- **The snapshot.** The answer names the corpus, the pinned snapshot, the notebook scope and the binding generation it was read under.
- **Checked citations.** An answer cites evidence as `[ontology_evidence:…]` (or the long form `[evidence:ontology_evidence:…]`). Every key is checked against that request's registry and its live binding before the answer is returned. A key that was never registered, or one whose source was deleted, unlinked or replaced since, is removed with its brackets and reported in `rejected_citations`. Citations to ordinary Open Notebook records (`[source:…]`) are left as they are.

### Endpoints

- `POST /api/search` with `retrieval_mode: "ontology"`, `corpus_id`, `notebook_ids` and optionally `snapshot_id` and `vector_discovery`. The response keeps `results` (the structured evidence records, in reference order), `total_count` and `search_type: "ontology"`, and adds `ontology` with the snapshot, scope, evidence, evidence IDs, applicability and diagnostics. Keyword retrieval needs no model at all; only `vector_discovery: true` needs a usable embedding model, and a deployment without one is answered with a configuration error rather than a silent downgrade. It needs the same app authentication as every other route; it does not need the operator credential.
- `POST /api/search/ask` (streaming) and `POST /api/search/ask/simple` with `retrieval_mode: "ontology"` and the same fields (or one nested `ontology` object). The question's words are searched first, then the strategy's own search terms; every query's evidence is kept, under the snapshot the first query pinned. The streaming events are unchanged, but the ontology final answer is emitted once, after the citation check, so a rejected citation never reaches the client; the final `complete` event adds `evidence`, and the simple response adds `ontology`. Both carry the same verified answer, the same evidence IDs and the same snapshot for the same question. Streamed partial answers are one text event, because ontology Ask reads one evidence set instead of fanning out several vector searches. The preflight judges the three models the request selected, not an unrelated default.
- `GET /api/ontology/evidence/{evidence_id}` with `corpus`, `notebook_ids` and optionally `snapshot_id` returns one evidence record, its citation and its live binding. An id outside the scope is a `404`, exactly as an id that names nothing.
- `GET /api/ontology/evidence/{evidence_id}/asset` with the same parameters serves the original file the evidence was read from, from the read-only import root at the manifest key the import recorded, and only while the file's digest still matches the one the evidence was staged against. An imported Source has no uploaded copy, so this is what opens the exact page, clause or table behind a citation.

### Limitations

- Ontology Search does not search notes or ordinary Sources; it reads the corpus' evidence only.
- Recognition is keyword, clause, edition and reference based. There is no fuzzy designator matching beyond spelling variants of the same designation (`ISO 1402:2019` and `ISO 1402 (2019)`), so a misspelled edition is reported as missing rather than guessed.
- Vector discovery is a linear scan over the scoped evidence of one snapshot, intended for discovery rather than for large corpora.
- Neither Ask route persists the run in this release's API surface; the evidence report is returned with the answer.

### Hosted-enabled deployment

`deploy/ontology/docker-compose.hosted.yml` is an override for the protected profile that keeps the parser and verifier protection but lets the API and worker reach the model endpoints the operator configures (`OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS`, `OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS` and the provider's own base URL variables). It sets `OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS=true`; the model-policy ADR has the reasoning.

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

A dry run is more than an inventory pass, but less than a full rehearsal:

- It parses every matched file with the configured extractor, so a scanned
  page nobody can read or a document without a text layer is reported as a
  failed item with its reason instead of as `matched`.
- It can reuse a stored extract its own earlier **import** produced, when the
  file's bytes are unchanged. A file imported before with identical bytes is
  not parsed again, so the dry run does not necessarily exercise the current
  OCR engine or Office converter. Change the OCR or converter setting and you
  need bytes the importer has not imported for the dry run to test them. A
  dry run itself never writes an extract, so it does not make a later dry run
  skip parsing.
- It **does** persist the import job and its report. It creates, updates and
  links no Source and stages no ontology record, binding, asset or segment,
  and it publishes nothing.

The Source holds the page-aware text and its provenance (`processing_info`).
The generic source-parsing path is not run again for a file the importer
handled: serving the file reuses the stored extract while its provenance still
matches the file on disk.

### Editions and engineering claims (issue #20)

An import can also read what each document *is* and what it *states*. That
pass is off by default and belongs to corpora that want it; it produces
catalogue and claim records next to the segments, never an approved
requirement.

- **The edition.** A file name, the document's own title block and the
  metadata an operator states are reconciled. The family (issuer and
  designation, including a type suffix such as `SAE J20R3`), the edition
  (`ISO 1402:2019`), the release or draft state, the language and any
  revision are kept as separate fields. A disagreement is not resolved by
  preference: the file's reading, the document's reading and the stated
  metadata are all recorded, and the representation gets an open
  `edition_check` gap naming every field that disagrees. A revision word on
  its own (`Rev 3`) names no dated edition and is never used as one.
- **References.** Each statement's mentions of other designations are typed
  as normative (the statement depends on it: "in accordance with"), informative
  ("see … for guidance") or supersession ("supersedes", "replaced by"), and a
  mention nobody's wording decides stays `unclassified` and is never
  governing. A reference to a dated edition this corpus does not hold is an
  explicit gap: a held newer edition never stands in for it. An undated
  reference points at its family, lists the held editions as candidates and
  binds none of them, and `usage_summary` reports what each designation is
  cited for.
- **Claims.** Each clause and table row becomes a candidate assertion
  (`review_state: unreviewed`) with its value, unit, comparator, test
  conditions, applicability conditions and source locator. A dash, `unknown`,
  `TBD`, `N/A` and zero are five different values; units convert only within
  their dimension (pressure, temperature, length, torque, time, mass flow,
  force), and a unit nobody declared is kept as written and marked
  `comparable: false`. A cell value keeps its row, column, page, test
  condition and footnote, and a footnote that qualifies the value ("Only for
  DN16") becomes an explicit condition instead of being dropped. A
  supplier claim, a lab observation, a departure and an engineering
  resolution are evidence and never obligations. A claim's identity is its
  requirement text; its revision identity covers the semantic content and its
  evidence, so a changed limit or test condition is a new revision rather
  than an approval that silently carries over.
- **The legacy seed.** A collection imported from the pre-ontology seed
  document maps every legacy id to a stable native id, stages its claims and
  references as candidates with their provenance, and reports three lists:
  the identities it preserved, the drafts a reviewer must settle, and the
  evidence that stayed unresolved (a claim with no Source, a reference to a
  document nobody holds).

The import report's per-item `normalization` block and the staged records are
what a reviewer reads; nothing in this pass approves an assertion or makes
one govern an applicability decision. Review and publication of these records
is described under [Review and publication](#review-and-publication).

### What an imported Source contains, and what users can open

An imported Source holds the extracted text and its locators; it is not a copy
of the file.

- **The original stays where the operator put it.** The collection directory
  the import root points at is the only place the file lives. The import reads
  it, writes nothing back, and does not copy it into `./data/uploads/`.
- **`GET /api/sources/{id}/download` cannot serve it.** That route reads the
  Source's stored file path under the uploads directory; an imported Source has
  none, so `file_available` is `false` and the download is a `404`. Opening the
  original is a deliberate operator step against the collection directory, not
  a UI action.
- **The page-aware text is served from the database.** The importer stores the
  text and the segment locators on the Source's `processing_info`, and
  `open_notebook/ontology/source_store.py` reads them back when their
  provenance still matches the bytes. That helper has no production caller
  yet: the generic source-processing path is not invoked for an imported Source
  and nothing else asks for the stored extract, so today the text is read
  directly from the Source record.
- **Back up the collection directory with the database.** A snapshot's evidence
  locators refer to source records and to the files they were read from, and
  neither the file nor a copy of it lives in the database or the uploads
  volume. Restoring the database without the collection leaves locators that
  point at nothing.
- **Navigation that depends on later steps.** The reviewed applicability
  matrix, the exact evidence viewer that opens a page, clause or table cell,
  and verified publication are deliverables of
  [#16](https://github.com/kaelibyte/open-notebook/issues/16)'s later steps: the
  evidence-free query and scope work is [#24](https://github.com/kaelibyte/open-notebook/issues/24),
  and hosted retrieval and Ask are [#23](https://github.com/kaelibyte/open-notebook/issues/23).
  Importing a collection into this release gives an operator the staged text
  and locators; it does not yet give end users a UI that opens them.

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

Preflight is a **startup capability check of the pinned binary**, not a verification of any snapshot. It fails below `publication_ready` until it passes, and it is cached for the process.

Each run gets a new private directory under `OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SCRATCH_ROOT`, a fresh store, `--no-connect`, and no reused data directory. The runner accepts only local batch verbs and paths beneath its own run directory; it refuses URLs, absolute paths and `..`. The verifier reads staged files and writes only its own output. SurrealDB remains the source of record, and a scratch path is never durable evidence. Publication steps in #21 copy closure exports and certificates into an artifact manifest before the run is closed.

### The snapshot export is internal

Every snapshot can be exported as Turtle (`base.ttl`, `candidate.ttl`,
`shapes.ttl` and a manifest). That exporter is **internal**: it has no
operator-authorized API route in this release. It is also not yet the
release-review artifact: the candidate graph can include draft (unreviewed)
assertions and extracted passage text, and it does not itself enforce the
requested notebook scope. The reviewed export for release review must contain
only reviewed assertions with stable evidence references, exclude document
text and local paths, and enforce the requested scope. That gap belongs to the
snapshot/export work of [#18](https://github.com/kaelibyte/open-notebook/issues/18)
and is tracked as a follow-up in
[#31](https://github.com/kaelibyte/open-notebook/issues/31); until it lands, do
not treat an exported snapshot as a release record.

## Review and publication

A staged snapshot governs nothing until it is reviewed and published. The two
operator routes below do that, and `GET` routes let a reviewer read the same
facts back.

### What a review does

`POST /api/ontology/reviews` with `snapshot_id`, `notebook_ids` and, for a
refusal, `"decision": "reject"`:

1. **Validates the snapshot.** Ontology mode and its configuration must be
   valid, the snapshot must be staged, its notebook scope must be the one the
   request names, and it must state at least one claim or ontology axiom. An
   empty or bookkeeping-only snapshot is `400`.
2. **Exports it.** The candidate records go to `candidate.ttl`, the ontology
   axioms to `schema.ttl`, and the SHACL shapes to `shapes.ttl`, all
   deterministic. An export is not an evidence read: it carries locators and
   digests, not cited text.
3. **Runs the pinned verifier locally**, in a fresh scratch directory with an
   in-memory store, a blank environment and controlled file names: a plan
   against the active snapshot's documents, a SHACL validation of the
   candidate, and two independent `owl-rl` closure runs (active, candidate),
   the candidate's run emitting a derivation certificate when the tool
   supports one.
4. **Judges the report, not the exit status.** The pinned CLI exits zero with
   `conforms: false`, so conformance is `result.conforms === true`, both
   reasoning runs must reach a fixpoint (`null` conformance is "undetermined",
   never a pass), and the plan must report a risk score. A missing record is an
   incomplete required check.
5. **Compares both directions.** The two closures are compared as N-Triples:
   added and removed conclusions are reported separately, and a document that
   cannot be parsed as N-Triples is reported as *undecidable* instead of being
   read as "no change". Separately, the snapshots' assertion revisions are
   compared by claim: a requirement the candidate no longer states is a lost
   assertion, and a claim whose revision content moved is a changed claim.
6. **Binds the approval.** The review records the snapshot ids, every export
   digest, the scope, the shapes and mapping versions, the tool version, its
   SHA-256 and the reasoning profile. It also records the policy the deployment
   declared: which model, embedding and parser hosts are allowlisted.
7. **Records an append-only decision.** Accepted and refused reviews are both
   written. A reviewer must acknowledge what changed: any added or lost
   conclusion, a lost assertion, or a plan risk of `medium` or higher needs an
   `acknowledgement`; a first snapshot also needs one, so every corpus names
   the person who approved its baseline. An acknowledgement that reports
   changes needs `evidence` that points at a record, URL, digest or locator.

A review that fails a required check or is missing its acknowledgement records
its refusal and answers `409` with the failing checks in `problems`; the
snapshot is left `rejected` and the corpus is unchanged. `"decision": "reject"`
records an operator's rejection with a rationale and runs no verifier.

### What a publication does

`POST /api/ontology/snapshots/{id}/publish` with `notebook_ids`,
`expected_version` (the review version the operator read) and optionally
`expected_binding_generation`, `expected_previous_snapshot`
(`null` means "the corpus had none") and an acknowledgement:

1. The snapshot must be approved for that review version.
2. **The semantic review runs again**, on the inputs as they are now.
3. The new binding must equal the approved one. A moved active snapshot, a
   changed candidate export, or a verifier replaced in place all make the
   approval stale, and the publish is refused with `409` and the changed
   fields.
4. Only then does the compare-and-set publish run, inside one SurrealDB
   transaction that re-checks the pointer, the item count and the binding
   generation. A failure leaves the previous snapshot active.

Every attempt is written to the publication history, refused ones included,
with its reason. A successful publication also records which assertion
revisions it superseded and which claim each one was replaced by, and names the
review and the export digests it published. Other staged candidates of the
corpus become `superseded` and must be reviewed again.

### Reading the history

- `GET /api/ontology/reviews?corpus=…&notebook_ids=…` — review and publication
  events, newest paged with `limit` and `offset`.
- `GET /api/ontology/history?corpus=…&notebook_ids=…` — the same plus
  supersessions and gap placements, with the active snapshot the history
  reproduces.
- `GET /api/ontology/snapshots/{id}`, `…/validation`, `…/history` — one
  snapshot's review state, whether it can be reviewed and why not, and its
  events.
- `GET /api/ontology/gaps?corpus=…&notebook_ids=…` — the unresolved-inputs
  queue, status and kind ordered, paged the same way.
- `GET /api/ontology/evidence/{revision_id}/access?corpus=…&snapshot=…&notebook_ids=…`
  — whether a published revision's evidence is still reachable. It is not once
  the snapshot is no longer active, the revision is superseded, the binding
  generation changed, or the cited source left the caller's notebooks.
- `POST /api/ontology/reviews/preflight` with `snapshot_id`, `notebook_ids` and
  optionally `expected_version` — whether the caller may review this snapshot
  now, and the version it would decide against. It writes nothing. When the
  version it names is not the current one it answers `409` with
  `kind: "review_stale"`, which is the same answer a review whose
  compare-and-set lost gets, so the queue turns a reviewer away before they
  acknowledge anything. The operator queue in the UI reads it first.

## Applicability and conflicts

A published snapshot can be read as an applicability matrix: which reviewed
requirements govern one part, what verifies each one, and which questions are
still open.

- `POST /api/ontology/applicability` evaluates one application profile against
  the corpus' active snapshot and records the matrix. The body names `corpus`,
  `notebook_ids`, `profile` and optionally `snapshot_id` (the active snapshot
  is pinned otherwise), `session` (`reviewed_by`, `requested_at`, `note`) and
  `compare` (pairs of assertions or revisions to compare for conflicts). Every
  read goes through the notebook scope, so the matrix sees only what the
  caller's notebooks reach.
- `GET /api/ontology/applicability/{matrix_id}?corpus=…&notebook_ids=…` returns
  a recorded matrix while its snapshot is still active, its notebooks are in
  the request, and every source and asset its evidence cited still resolves in
  the caller's scope. Unlinking a Source from a notebook is what removes that
  evidence, and the matrix is then refused rather than served with rows nobody
  can open.
- `GET /api/ontology/applicability?corpus=…&notebook_ids=…` lists them.

### The profile

`drawing` and `revision` identify the part. `application` states its
parameters: `application` (or `platform`), `customer`, `part` (or `model`),
`component`, `construction`, `material`, `service_fluid`, `pressure`,
`temperature`, and dimensions as `nominal_size` or as
`"dimension": {"field": "outer_diameter", "value": "20 mm"}`. A field whose
name is a dimension (`outer_diameter: "20 mm"`) is that dimension. `range`
states the part's operating envelope: a known extent (`{"temperature":
{"limit": "130 °C"}}`) or that it is not settled (`{"pressure":
"undetermined"}`). `editions` lists the document editions you invoked and
`uninvoked_editions` the ones held but deliberately not invoked. `unknown`
means nobody recorded a value; an omitted parameter means the same, and both
stay undetermined rather than satisfied.

A requirement's scope conditions are the ones a reviewer stated in its
revision's `applies_to` metadata. The claim parser's own `conditions` are the
test conditions its value holds under ("rated 150 °C, tested at 120 °C"), so
they qualify the value and never become the requirement's scope.

### The four outcomes

| Outcome | Means |
|---|---|
| **Applies** | Every condition the requirement states holds for the part, the profile records what it is read against, and every edition it depends on governs. |
| **Excluded** | A checked condition is false: a footnote limits the value to DN8 and the part is DN16, or the part's material is not the one the requirement names. A false condition excludes even while the part's range is unsettled, because nothing found later makes it true. |
| **Conditional** | The part's pressure or temperature range is the only thing open, and the requirement's own condition holds only for the known extent. The row names the trigger and what each resolution would make of it. |
| **Undetermined** | Nothing can be decided yet: a candidate assertion or revision, a condition that could not be read, a missing or uninvoked edition, a precedence nobody recorded, units or terms that cannot be compared, or evidence that does not resolve. |

Every row carries its reasons, the conditions it checked with each side of the
comparison, its test method and conditions, the acceptance criteria, the
editions it depends on, the evidence records it read and their exact locators,
plus the profile and its digest so the evaluation reproduces. A candidate
assertion never produces a governing row.

### Conflicts

Two requirements are compared only when their property, their scope (subject
and applicability conditions) and their test conditions are the same. Scope
conditions are compared as a set of identical restrictions, so the result does
not depend on which side is given first. A maximum
and a minimum that share a value are one range, not a conflict; two fixed
values, two disjoint ranges or two different materials are. Conflicts are open
unless the request passes a reviewed `resolution` naming a revision, so a
reviewer's decision is recorded rather than inferred. Verification methods and
their editions are compared with the test conditions: a method that states an
edition the corpus does not hold is reported, never compared with another
edition's conditions.

### What the matrix does not decide

**Undetermined** and **Conditional** rows are questions for a reviewer, not
answers: they say which value, edition or clause to collect next. The matrix
never resolves an applicability question by preference, and it is not a
compliance opinion.

## The Requirements workspace and the exact evidence viewer

Both are UI of step [#24](https://github.com/kaelibyte/open-notebook/issues/24)
over the API this page documents. Nothing in them widens a scope: what a
reader chooses, and what the server pinned, is what is read.

### Turning it on

The Ask and Search page offers **Requirements mode (ontology)** when the page
is opened with `?mode=requirements`, or from its own switch. With the mode off,
the page is the Ask and Search page it has always been and no ontology route
is called. With it on, the page states the **corpus** (mandatory) and
optionally a **snapshot** (the corpus' active published one otherwise), and a
third tab, **Requirements**, reads an applicability matrix:

- **The application profile.** `drawing` and `revision` are mandatory, and so
  is at least one notebook: the workspace refuses to evaluate without them and
  the API refuses an empty scope too. Material, pressure, temperature, nominal
  size and the editions invoked are optional. An empty field is omitted, not
  sent as an empty string; `unknown` and `undetermined` are sent as written,
  because they are different absences.
- **The matrix.** Every row states one of the four outcomes — **Applies**,
  **Conditional**, **Excluded**, **Undetermined** — as text, not as a colour,
  with the reasons behind it, the requirement's edition, its acceptance method
  and criteria, and its exact locators. The chips filter by outcome and are
  buttons with `aria-pressed`. A matrix names the snapshot it was evaluated
  against and that snapshot's review version, so a reader sees which edition
  of the corpus a row governs under.
- **Conflicts and gaps.** The rows carry the reasons a requirement cannot be
  decided yet, and the matrix lists the corpus' open inputs (missing editions,
  unresolved references) beneath it.
- **The operator review queue.** It reads one snapshot's review state and the
  open inputs, and offers **Approve** and **Reject** with a rationale (a
  rejection needs one). Every decision carries the review version the queue
  read. When that version has moved — another operator decided first — the
  queue shows that as its own state: the `409`, the newer version and state,
  and a reload, never as a generic failure.

  The queue's Approve and Reject controls are shown, and stated as unavailable, when
  the deployment requires the separate operator credential before a review can be recorded.

### Opening the exact evidence

A citation in an ontology answer is `[ontology_evidence:…]` (or the long form
`[evidence:ontology_evidence:…]`). Clicking one, or a row's evidence button,
opens **`GET /api/ontology/evidence/{id}/view`** with the same corpus,
notebooks and pinned snapshot the answer or matrix was read under. The view is
the record's structured locator, its statement, its source and its file
digest, plus how the browser opens it:

- **A PDF** opens at the recorded page, with the served asset as its URL and a
  `#page=` link. The page is checked against the document's own page count
  first, so a citation can never open past the end of the file; when it does,
  the view says so and offers no page link. A recorded bounding box is page
  coordinates on the cited page (`coordinate_system: page_points`); the page's
  own size is not recorded with it, so the viewer states the box by the
  document's measure instead of drawing an overlay it could not place.
- **An Office document** has no viewer here, so the view gives its structural
  position — page (when the PDF derivative has one), clause, table, row and
  column — and reports that no page is shown. A page link exists only when a
  PDF generated locally from the document sits beside it in the import root
  (`…/annex.docx` and `…/annex.pdf`); nothing is converted on demand. That
  derivative is served by
  `GET /api/ontology/evidence/{id}/derivative` under the same scope.
- **A citation with no locator field** is reported as incomplete and names the
  field the extraction never read. Nothing is inferred from the quote.
- **A source deleted, unlinked or replaced since the citation was given** is
  reported as unavailable, with the server's reason, and nothing is shown.

The two file routes (`/asset` and `/derivative`) are opened by the browser's own PDF
viewer, which sends no `Authorization` header. The app's session is kept in the request
header only — the app password is never accepted in a query parameter, so it cannot reach
a log, a proxy or a history entry. `/view` always returns the readable locator, the
record and the structural position, so a citation whose file the browser cannot fetch
still names exactly where it was read from. Serving that file in the frame needs a
session the browser can present to a plain navigation; that is not part of this step.

Record-level citations (`[source:…]`) keep their existing behaviour: they open
the record, not a page.

### What the workspace does not do

It does not approve, publish or edit anything on its own: the queue records a
review decision, and publication stays with
`POST /api/ontology/snapshots/{id}/publish`. It does not search notes or
ordinary Sources; ontology mode reads published evidence only.

### What is not covered yet

The certificate is produced and retained, but this step does not run the Lean
`oo-cert` checker: the deployment has no Lean toolchain. The review records
`certificate.checker: null`, and offline replay and checker verification are
[#25](https://github.com/kaelibyte/open-notebook/issues/25). A review of a very
large corpus runs the verifier inside the API request rather than in the
worker.

## Protected deployment

Use the standalone file [deploy/ontology/docker-compose.yml](../../deploy/ontology/docker-compose.yml), not an override of the repository's ordinary compose file. It runs separate API and worker services from the same digest-pinned image, attaches every service only to internal networks, publishes the minimum UI/API ports on `127.0.0.1`, mounts secrets and the verifier read-only, and supplies only approved local endpoints. The [deployment README](../../deploy/ontology/README.md) covers preparation, image and model preloading, startup, the egress check and teardown.

Do not add a second network to these containers. Network isolation is what stops a third-party library from using an unapproved URL; the application policy gives an actionable error for the app's own model and parser paths, not a guarantee for arbitrary sockets.

## Local storage and backup

Ontology mode keeps everything in SurrealDB: the corpus, its snapshots, the records an import stages and one `ontology_import_job` row per import attempt (migration 30). The imported files themselves stay in the read-only collection directory the operator mounted; an import reads them and writes nothing back. OCR renders and converter output go to a private scratch directory that is deleted when the item finishes, and verifier scratch runs are disposable, so neither belongs in a backup.

Back up the SurrealDB volume together with the collection directory; a snapshot's evidence locators refer to source records and the files they were read from, which must be restored together. The imported files are **not** copied into `./data/uploads/` and cannot be downloaded from the Source, so the collection directory in the operator's read-only mount is the only copy the backup has to include; a database backup alone restores the text and locators but not the originals. Keep secrets (`app_password`, `encryption_key`, `operator_token`) out of the backup archive, or encrypt the archive. Losing `OPEN_NOTEBOOK_ENCRYPTION_KEY` makes stored provider credentials unreadable.

## Troubleshooting

**`/api/ontology` returns 404.** The feature flag is off, it is not one of the accepted true values, or no app password is set. Check both and restart the API.

**Writes return 503.** Read `GET /api/ontology/readiness` and the check IDs in the response. Import needs a local parser; publication needs the operator configuration and a verified verifier.

**Writes return 403.** The operator header is missing, wrong, or the operator ID/credential is not configured. The app password is not the operator credential.

**Model or parser calls fail with a configuration error.** The endpoint the selected client resolves to has no effective URL or is not in the matching allowlist, not the provider's name. Remember that an environment variable can outrank a credential-linked URL. Readiness and the error message name the issue without printing the endpoint. Hosted ontology retrieval and Ask await [#23](https://github.com/kaelibyte/open-notebook/issues/23).

**Preflight fails.** Confirm the executable architecture matches the worker, the SHA-256 matches the file you mounted, the file is executable, and the scratch root is writable by both the API and worker users. Version mismatch means `OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION` and the binary disagree.

**An import answers 503 about `import_root`.** `OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT` is unset, relative, or not a directory the process can read. Set it to an absolute path in both the API and the worker and restart them.

**Import items are `unsupported`.** The file's format needs a local component that is not configured: set `OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER` for DOC/RTF, or convert a spreadsheet to PDF or DOCX. A scanned PDF needs `OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE` with an installed engine.

**Import items are `unresolved`.** The key is outside the import root (it contains `..`, is absolute, or a symlink points out of the root), is not a regular file, or is empty. The item's `detail` says which.

**An item failed with `integrity`.** The file changed or disappeared while it was being read. Re-run the import; the new bytes become a new asset version rather than overwriting the old one.

**An import stays `queued`.** The worker is not running. `make worker-start` (or the protected compose worker) processes the queued `ontology_import` command.

**First source processing fails offline.** Marker, Docling and tiktoken assets were not pre-baked. Either prepare and mount them read-only or use the `simple` parser for the initial protected setup.
