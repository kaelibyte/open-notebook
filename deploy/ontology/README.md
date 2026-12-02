# Protected ontology deployment

This is a complete standalone Compose deployment for issue #17. It is not an
override for the repository's unrestricted root Compose file. Run it with the
exact `-f deploy/ontology/docker-compose.yml` path; do not add another `-f`.

## Security and process layout

- `api`, `worker`, and `frontend` are separate containers built from the same
  immutable image. The worker does not receive the app password or operator
  token; the frontend receives no database credential.
- `app`, `database`, and `endpoints` networks are all internal. Only the API
  (`5055`) and UI (`8502`) are published, and only on `127.0.0.1`.
- SurrealDB has no host port. Synthetic services cannot join the database
  network. No service uses host networking, privileged mode, or the Docker
  socket, and all containers drop Linux capabilities.
- Secrets and the Open Ontologies executable are mounted read-only. Secret
  values are not interpolated into the Compose model. A pinned BusyBox init
  container supplies a static shell through `shell-bin` because the SurrealDB
  image is distroless and cannot expand a mounted password file by itself.
- Marker, Docling, and local Crawl4AI installation are disabled. Use the
  `simple` parser for protected local file/text ingestion. The stock image
  pre-bakes tiktoken only; Marker and other model weights must be baked into a
  separate image before enabling them offline.
- Hugging Face downloads and LangSmith tracing are disabled. Model, embedding,
  parser, and verifier settings use the `OPEN_NOTEBOOK_ONTOLOGY_*` names from
  issue #17. The verifier gets fresh writable scratch below `/app/data`; its
  executable remains read-only and storage mode is `memory`.
- The import root (`ONTOLOGY_IMPORT_ROOT_HOST_PATH`, mounted read-only at
  `/app/import-root`) holds the JSON manifest and the files it names. Put the
  collection there and keep it read-only: imports read it and write nothing
  back. Scanned PDFs need an OCR engine configured with
  `OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE` (this image ships neither Vision nor
  Tesseract, so add one to the image or import text-layer PDFs with `none`),
  and legacy DOC/RTF needs `OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER`.
- Imported Sources can be read as text in the app, but the UI does not open a
  page, clause or table cell yet. Scoped ontology Search and Ask are available
  through the API (`retrieval_mode: "ontology"`), and `GET
  /api/ontology/evidence/{id}` with `/asset` serves exactly the cited page,
  clause or table. The Requirements workspace that puts those pieces in the UI
  is #24. Publication routes are implemented (#21); the snapshot exporter is
  internal (#31).

## Hosted-enabled override

The default profile above permits no external egress. A deployment that must
answer with hosted language or embedding models adds the override:

```bash
docker compose --env-file .env --env-file .env.hosted \
  -f docker-compose.yml -f docker-compose.hosted.yml up -d
```

It sets `OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS=true`, joins the API and worker
to one `egress` bridge network, and changes nothing else: the protected
networks stay internal, the frontend gets no egress, the image flags that
disable Marker, Docling and Crawl4AI and the local parser allowlist are
inherited, and the verifier stays a read-only local mount. List the model and
embedding origins in `.env.hosted` (`OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS`,
`OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS`, and the provider's own
`*_BASE_URL`), provide the provider credential in Manage → Models or the
provider's key to both services, and validate the resolved model with
`python scripts/ontology/validate_compose.py --hosted < resolved.json`.
Scope is applied before anything is sent: only the question, the strategy
terms and the bounded evidence of the selected notebooks and the pinned
snapshot reach a model, and embeddings receive only that evidence's text.

Keyword and graph retrieval work without an embedding model, so an offline
deployment can import, search and ask without any hosted connection.

An internal network blocks outbound routing, not connections between services
on that network. The application allowlist must still reject an unapproved
internal endpoint. Loopback publishing intentionally lets the host reach the
API/UI; use SSH port forwarding rather than changing `127.0.0.1` to `0.0.0.0`
for remote access.

## Immutable images

`.env.example` records these resolutions from 2026-11-30:

| Purpose | Source tag | Immutable reference |
|---|---|---|
| Open Notebook, Linux AMD64 | `kaelibyte/kaeli-notebook:v1-dev` | `sha256:c08801b33da58a143b1ec40b06035b0a97135d28b704827d40f9d9fcf5769db6` |
| SurrealDB | `surrealdb/surrealdb:v2` | index `sha256:e5d7387e3727bbe2f7cd6d869e48cd34777272258572ead37c9656b25f745723` |
| Static shell | `busybox:1.37.0-uclibc` | index `sha256:7aa3d3c53cc1ed823c6a5967ebaac87700a5b0766af45ff599dbca3506c8b072` |
| Synthetic test services | `python:3.12-slim-trixie` | index `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` |

Docker Desktop on macOS does not route connections from the host to
containers behind `127.0.0.1` port mappings when every network is
`internal: true`. The production file above stays strict (only internal
networks); the integration suite therefore uses a separate, test-only
Compose file that adds a loopback-only ingress proxy to the same internal
networks and publishes no application port.

The production file's own loopback publishing is therefore unverified on
Docker Desktop. It is also unverified on the current CI image, whose Docker
daemon serves containers on internal-only networks but publishes no host port
for them. The integration job reports that runner gap instead of failing as an
application error. To use this deployment, confirm on your own host that
`curl http://127.0.0.1:5055/health` answers from outside the containers before
relying on it.

The stable `1.15.1` and `v1-latest` Docker Hub app manifests exposed only Linux
ARM64 when checked. The protected worker needs Linux AMD64 because Open
Ontologies v2.1.0 has no Linux ARM64 release asset. The pinned `v1-dev` child
manifest is therefore a reproducible **base image**, not a claim to contain
unreleased #17 changes. Replace it deliberately when a suitable stable AMD64
image is published.

For an unreleased PR, build from the repository root and set
`ONTOLOGY_APP_IMAGE` in the untracked `.env` only for that test:

```bash
docker build --platform linux/amd64 --target runtime \
  -t open-notebook:ontology-pr .
```

The resolved-config validator rejects mutable app images by default. Its
explicit local-app exception is for integration tests, not production.

## Prepare secrets and verifier

Run from `deploy/ontology`. Keep `.env`, `secrets/`, and downloaded executables
out of version control.

```bash
cp .env.example .env
mkdir -p secrets
umask 077
openssl rand -hex 32 > secrets/app_password
openssl rand -hex 32 > secrets/encryption_key
openssl rand -hex 32 > secrets/operator_token
openssl rand -hex 32 > secrets/surreal_password
```

Download the Linux x86-64 Open Ontologies asset named in `.env.example`, verify
its SHA-256 against `verifier.lock`, and make it executable. The lock records
the v2.1.0 release, asset URLs, platform-specific digests, and the certificate
checker pin. The expected executable digest is also repeated in `.env.example`
so the application can revalidate the exact mounted file. Do not use the macOS
executable inside Docker on Apple Silicon; use the Linux AMD64 executable under
Docker's AMD64 emulation.

To run the pinned-binary integration test, set `OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH`
to that executable and, for the Linux-only certificate checker, download
`oo-cert-x86_64-unknown-linux-gnu` into a Linux AMD64 container and set
`OPEN_NOTEBOOK_ONTOLOGY_TEST_OO_CERT` to its in-container path; set
`OPEN_NOTEBOOK_ONTOLOGY_TEST_SHASUMS` to the release `SHASUMS.txt`. Without the
executable the test skips with a reason; the dedicated CI job fails instead of
skipping.

## Start

Validate before creating containers:

```bash
docker compose --env-file .env -f docker-compose.yml config --quiet
python3 ../../scripts/ontology/validate_compose.py \
  < <(docker compose --env-file .env -f docker-compose.yml config --format json)
```

Then start the base stack:

```bash
docker compose --env-file .env -f docker-compose.yml up -d
curl -H "Authorization: Bearer $(cat secrets/app_password)" \
  http://127.0.0.1:5055/health
```

The base stack expects real offline endpoints named `model`, `embedding`, and
`parser` on the Compose `endpoints` network. Attach pre-provisioned local
services to that network or change the three endpoint allowlists in the Compose
environment to match the actual internal DNS names. Pull images and model
weights before connecting them to the internal-only network. The parser
allowlist may be empty when only `simple` local file/text ingestion is used.

For synthetic integration fixtures only, add `--profile test` to Compose
commands. These fixtures return canned responses and are not inference servers.

The `shell-bin` named volume caches the static shell. If its pinned image
changes, stop the stack and remove only `<project>_shell-bin` before starting
again; do not remove `notebook-data` or `surreal-data` during an upgrade.

## Storage and tests

`notebook-data` is shared by API and worker for uploads, SQLite checkpoints,
podcast files, and verifier scratch. `surreal-data` holds RocksDB. Back up both
named volumes together with the encryption key, and keep the key separate from
the backup. The import root is a host directory outside both volumes and outside
`notebook-data`: an imported Source stores the extracted text and locators only,
the file is never copied into `uploads/`, and `GET /api/sources/{id}/download`
cannot serve it (`file_available` is `false`). Back the collection up yourself,
together with the database, because it is the only copy of the originals.

From the repository root:

```bash
uv run pytest tests/test_ontology_deployment_config.py -v
ONTOLOGY_APP_IMAGE=open-notebook:ontology-pr \
ONTOLOGY_INTEGRATION_REQUIRED=1 \
uv run pytest -m integration \
  tests/integration/test_ontology_egress.py \
  tests/integration/test_ontology_runtime.py -v
```

Integration tests require Docker, a locally built `ONTOLOGY_APP_IMAGE`, the
Linux AMD64 verifier, and generated temporary secrets. They use unique Compose
projects and clean up containers/networks/volumes in fixture teardown. Egress
probes run in both the API and worker network namespaces and real API/worker
operations provide process-level application coverage; an `exec` probe alone
is not described as process-level proof. A non-internal Internet control keeps
negative egress checks from passing merely because the CI host is offline.

Docker Desktop does not publish host ports when every attached network is
internal. On Darwin only, the integration fixture therefore adds
`docker-compose.darwin-test.yml`: a disposable `darwin-loopback-ingress`
container joins the internal `app` network and a separate **test-only**
non-internal ingress network, with API/UI bound to loopback. The helper has no
secrets and does not change API/worker networks or the production Compose
model. Direct base-stack API/UI access from a Docker Desktop host is not
available through the internal-only production networks. Actual Compose
loopback publishing, host-gateway behavior, and verifier execution remain
authoritative only in Linux AMD64 CI; Darwin results prove the application and
API/worker egress paths through the test helper, not host publishing.

## Secret file ownership

The application image runs as root under Docker Desktop but as an
unprivileged `app` user on Linux runners, so the files behind
`ONTOLOGY_*_FILE` must be readable by that user. Create them with `umask 077`
for operators who run as the same user, or make them group/world readable
(`chmod 0644`) when the container runs as another UID and the host directory is
not shared. Never make the parent directory world-readable; restrict access by
directory permissions or by running the container as the secret owner.
