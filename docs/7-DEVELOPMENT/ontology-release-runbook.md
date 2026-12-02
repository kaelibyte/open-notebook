# Ontology release and recovery runbook

This is the operator runbook for releasing the RACN engineering ontology corpus
into a protected deployment, and for recovering that deployment afterwards. It
covers the final step of the native ontology work: rehearsing recovery, and
rolling the full corpus out in reviewed stages.

Every command here runs from the repository root. Nothing in this runbook sends
cited text anywhere: the archives it writes carry locators and digests, and the
benchmark, evidence and sign-off records stay in the authorized local
environment.

## What this runbook assumes

- A protected deployment built from [deploy/ontology/README.md](../../deploy/ontology/README.md),
  with its pinned SurrealDB and application images and its pinned Open
  Ontologies verifier.
- `OPEN_NOTEBOOK_ONTOLOGY_ENABLED` and an app password, so `/api/ontology` is
  registered. See [Ontology mode](../5-CONFIGURATION/ontology.md).
- The import collection under `OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT`, holding the
  manifest and every file it names.
- An operator credential in `OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN_FILE`.

## The tools

| Script | What it does |
|---|---|
| `scripts/ontology/backup.py` | Writes a complete backup, and re-verifies a restored one |
| `scripts/ontology/recovery.py` | Prints the feature-off and snapshot-rollback plans; rehearses a schema down/up |
| `scripts/ontology/archive.py` | Writes and verifies the verification archive of a release |
| `scripts/ontology/replay.py` | Replays the archived checks offline and verifies the certificate |
| `scripts/ontology/rollout.py` | Reports held-versus-manifest reconciliation and review coverage per stage |
| `scripts/ontology/validate_compose.py` | Validates the resolved Compose model (from #17) |

Run any of them with `--help` for the exact flags.

## Part 1 — Rehearse recovery

Do this before the first stage is released, and again before each later stage.

### 1.1 Back up everything that must restore together

The database, the import collection, the application data volume, the
configuration and the verifier assets are copied. The encryption key and the
secret files are recorded by digest only and are **not** copied: keep the key
apart from the backup on purpose, so a stolen backup cannot decrypt the
database.

The SQLite checkpoint store inside the data volume (`sqlite-db/checkpoints.sqlite`,
used by the chat graphs) is copied through SQLite's own backup API, so the
backup is a consistent snapshot even while the application is running. Its
`-wal`, `-shm` and `-journal` sidecars are not copied separately: a snapshot
already contains everything a committed transaction wrote, and copying the
files one at a time can produce a store that restores without its tables while
every digest matches. Other files in the volume are still copied as files, so
quiesce long-running writes (podcasts, a bulk import) before backing up.

A configuration file is copied with every secret-looking value replaced by
`«redacted»`. The shipped deployment reads its secrets from `*_FILE`
mounts, but a deployment that inlines `OPEN_NOTEBOOK_ENCRYPTION_KEY` or a
password in its `.env` would otherwise put that key beside the database dump.
The backup keeps the key names, which is what a restore needs to reproduce the
layout; the values stay only on the deployment. The manifest lists which keys
were redacted.

```bash
python scripts/ontology/backup.py create \
  --output /secure/backups/2026-12-02 \
  --import-root /srv/ontology/import-root \
  --data-volume /var/lib/open-notebook/data \
  --configuration /srv/ontology/.env \
  --verifier-assets /srv/ontology/verifier \
  --encryption-key /srv/ontology/secrets/encryption_key \
  --secret-file /srv/ontology/secrets/operator_token \
  --secret-file /srv/ontology/secrets/surreal_password \
  --dump-file /secure/dumps/2026-12-02.jsonl
```

Produce the database dump first (`surreal export`), and pass it with
`--dump-file`, or let the script run a `--dump-command` you choose. The script
refuses to write into a non-empty directory, so a released backup is never
overwritten; a re-run writes a sibling directory.

### 1.2 Verify the backup after a copy or a restore

```bash
python scripts/ontology/backup.py verify /secure/restored/2026-12-02
```

This re-hashes every member. A single damaged file is named once, by path, and
the exit code is non-zero. A backup that does not verify is not a backup.

### 1.3 Prove the destructive round trip on a disposable copy

Restore the backup into a scratch SurrealDB (a second container, or a local
instance on a different port), point `--database-url` at it, and run:

```bash
python scripts/ontology/recovery.py migrations \
  --database-url ws://127.0.0.1:18001/rpc \
  --live-url "$SURREAL_URL"
```

The drill drops one schema step and re-applies it. It reports the version
before, after the down step and after the up step; all three must be
consistent, and no ontology table may be lost. The drill **refuses** to run
against a URL equal to `--live-url` unless you pass `--allow-live`, so a
rehearsal cannot become an outage by accident.

### 1.4 Prove the feature can be turned off

```bash
python scripts/ontology/recovery.py feature-off
```

Ontology mode is a configuration gate, not a schema migration: turning it off
drops nothing, and setting it back restores every snapshot, review and
publication. The audit trail an operator needs for a rollback is exactly this:
"the feature was disabled; the data was never touched".

### 1.5 Prove a snapshot can be rolled back

```bash
python scripts/ontology/recovery.py rollback \
  --corpus ontology_corpus:1 \
  --current snapshot:newer \
  --target snapshot:older
```

`--target` is required. No supported operation clears a corpus' active
snapshot: the publish route only moves the pointer to another staged snapshot,
so a rollback that names no target cannot be performed and the command reports
it as unsupported.

A rollback is a *publication*, never a deletion and never a re-publish: the
publish route only accepts a snapshot that is still `staged`
(`repository._snapshot_is_staged`), so posting it for a snapshot that was
already published fails with `snapshot_not_staged` and changes nothing. The
supported procedure is to stage a new snapshot carrying the earlier one's
records, review it, and publish that. The command above prints those steps.
Every snapshot stays readable with the export digests its review was approved
under.

## Part 2 — Release in reviewed stages

The corpus is released in four reviewed stages, in order. A stage is released
only when its report says it is ready.

| Stage | Contains |
|---|---|
| `pilot` | The first coolant-hose slice |
| `customer_internal` | Customer and internal specifications and methods |
| `international` | International standards and methods |
| `supplier` | Supplier grades |

### 2.1 Inventory and reconcile

```bash
python scripts/ontology/rollout.py \
  --manifest /srv/ontology/import-root/manifest.json \
  --root /srv/ontology/import-root \
  --inputs ./rollout-inputs.json --markdown
```

The report reconciles in **both directions**:

- a held file the manifest does not name is listed under
  `held_not_in_manifest` — it is a gap in the corpus, not a silent omission;
- a manifest entry with no held file is listed under `manifest_not_held` with
  the outcome `missing` or `unresolved` — it is an explicit gap, not a broken
  import.

Every held file is accounted for in one of these lists, or as matched.

`rollout-inputs.json` is a local document, never committed:

```json
{
  "assertions": {
    "pilot": [
      {"review_state": "approved",
       "metadata": {"application": "hose-A", "position": {"clause": "4.2"},
                    "family": "SAE J20"}}
    ]
  },
  "unresolved": {"pilot": []}
}
```

### 2.2 Read the review coverage

The report counts assertions by application, by clause and by source family,
separating reviewed from outstanding. Unsupported cases stay explicitly
unresolved and block the stage. A stage is ready only when it has content, every
entry reconciles, nothing is unresolved, and no assertion is outstanding.

### 2.3 Release the pilot only after the engineer approves the matrix

Generate the applicability matrix for the drawing:

```bash
curl -sS -X POST http://127.0.0.1:5055/api/ontology/applicability \
  -H "Authorization: Bearer $APP_PASSWORD" \
  -H "Content-Type: application/json" \
  -d '{"drawing": "...", "revision": "...", "notebooks": ["notebook:1"], ...}'
```

The release criterion for the pilot is that it has **zero** governing-edition,
condition and unit errors, with each unsupported case explicitly unresolved.
Nothing else substitutes for an engineer approving that matrix against the
actual drawing.

### 2.4 Archive the verification bundle

After the pilot snapshot is reviewed and published, write the archive:

```bash
python scripts/ontology/archive.py archive \
  --export /work/export/snapshot-abc \
  --output /secure/archives/2026-12-02-pilot \
  --snapshot snapshot:abc --active-snapshot snapshot:xyz \
  --scope notebook:1 \
  --review /work/review.json --decisions /work/decisions.json \
  --certificate-dir /work/runs/run-1-certificate \
  --tool-version 2.1.0 --tool-sha256 "$VERIFIER_SHA256" \
  --profile owl-rl \
  --checker /opt/oo/oo-cert-x86_64-unknown-linux-gnu
```

The archive holds the exact Turtle documents, their digests, the snapshot IDs
and export scope, the shapes and mapping versions, the pinned tool build and
reasoning profile, the review reports, the reviewer decisions and the
derivation certificate. It is written once and never overwritten; the same
inputs produce the same `archive_sha256`.

### 2.5 Verify the archive before relying on it

```bash
python scripts/ontology/archive.py verify /secure/archives/2026-12-02-pilot --preflight
```

`verify` re-hashes every member. With `--preflight` it also compares the
installed verifier with the build the archive was made with, so an operator
never replays an archive against a different tool than the one that produced
it.

## Part 3 — Wider deployment checks

Do these for each deployment profile, with the model and provider identifiers
recorded in the sign-off record.

### 3.1 Strict-local profile

Run these against the **protected** Compose file in `deploy/ontology/`. The
repository root's `docker-compose.yml` is the unrestricted development model:
it has one `open_notebook` service rather than the separate `api`, `worker`
and `frontend` services `validate_compose.py` checks, so validating it proves
nothing about this deployment.

```bash
docker compose --env-file deploy/ontology/.env \
  -f deploy/ontology/docker-compose.yml config --quiet
python3 scripts/ontology/validate_compose.py \
  < <(docker compose --env-file deploy/ontology/.env \
      -f deploy/ontology/docker-compose.yml config --format json)
```

Then confirm from outside the containers that no external egress is possible
and that the API answers:

```bash
curl -H "Authorization: Bearer $(cat deploy/ontology/secrets/app_password)" \
  http://127.0.0.1:5055/health
```

`GET /api/ontology/readiness` must report `import_ready`, `ask_ready` and
`publication_ready` from the checks that belong to this profile.

### 3.2 Hosted-enabled profile

```bash
docker compose --env-file deploy/ontology/.env \
  --env-file deploy/ontology/.env.hosted \
  -f deploy/ontology/docker-compose.yml \
  -f deploy/ontology/docker-compose.hosted.yml up -d
python3 scripts/ontology/validate_compose.py --hosted \
  < <(docker compose --env-file deploy/ontology/.env \
      --env-file deploy/ontology/.env.hosted \
      -f deploy/ontology/docker-compose.yml \
      -f deploy/ontology/docker-compose.hosted.yml config --format json)
```

The hosted profile reaches the configured model endpoint and uses synthetic data
in repeatable tests. In both profiles, parsing and the Open Ontologies
verification run locally, including during replay — hosted models change who
answers a question, never who parses a document or reasons over the export.

## Part 4 — Offline replay

Run this on the machine that holds the archive and the pinned assets, with no
network.

```bash
python scripts/ontology/replay.py /secure/archives/2026-12-02-pilot \
  --verifier /opt/oo/open-ontologies-x86_64-unknown-linux-gnu \
  --verifier-sha256 "$VERIFIER_SHA256" \
  --checker /opt/oo/oo-cert-x86_64-unknown-linux-gnu \
  --scratch /tmp/replay-scratch \
  --output /secure/archives/2026-12-02-pilot-replay.json
```

The replay reports each step separately:

1. **Archive integrity.** Every member re-hashes against the manifest. A
   tampered archive stops before anything is replayed.
2. **The semantic checks.** A plan against the baseline, a SHACL validation, and
   both `owl-rl` closures, run from the archived documents, judged from the
   parsed records — a run that exits zero with `conforms: false` is a failure.
3. **The certificate.** `oo-cert` accepts the archived certificate, and then
   rejects a synthetically modified copy of it.

A check that could not be made — a missing checker, a platform with no pinned
asset — is reported `unsupported`, never `passed`. The report's `ok` is true
only when every check passed and the certificate verified.

### 4.1 When the release has no checker for your platform

The v2.1.0 release ships `oo-cert` only for Linux x86-64. On another platform,
build the checker from the archived upstream tag with its pinned Lean toolchain,
record the resulting checker digest and build provenance, and pass it with
`--checker`. Until a checker is available, the certificate is reported
`unsupported`: it is retained and unresolved, which is a different and honest
answer from "verified".

### 4.2 What the certificate proves, and what it does not

The certificate establishes a consequence of the exported assertions under its
stated reasoning profile. It does not establish that the assertions are the
right requirements. Engineering sign-off establishes that they represent the
source evidence for the specific application. Both are needed; neither
substitutes for the other.

## Part 5 — Release checklist

Copy this into the release record and initial every line.

### Before staging

- [ ] The deployment is built from the pinned images in `deploy/ontology/README.md`.
- [ ] `validate_compose.py` passes for the profile being deployed (`--hosted` when hosted).
- [ ] A backup written with `backup.py create` verifies with `backup.py verify` after a restore.
- [ ] The backup contains no secret value: the configuration entries are redacted, and the key is kept apart.
- [ ] The migration drill ran on a disposable restored copy, and every version matched.
- [ ] `recovery.py feature-off` was rehearsed; the operator knows it drops nothing.
- [ ] `recovery.py rollback` was rehearsed: stage from the earlier snapshot, review, publish.
- [ ] The verifier digest on the deployment matches `deploy/ontology/verifier.lock`.
- [ ] The model provider and model identifiers used for acceptance are recorded.

### Per stage

- [ ] `rollout.py` listed every held file, and every gap is explicit.
- [ ] Every manifest entry is `matched`, `unsupported`, `missing` or `unresolved` — none unexplained.
- [ ] Review coverage shows no outstanding assertion for this stage.
- [ ] Unsupported cases are recorded as unresolved, not folded into a total.
- [ ] For the pilot, an engineer approved the applicability matrix against the actual drawing.
- [ ] The pilot has zero governing-edition, condition and unit errors.
- [ ] The semantic review ran and every required check passed.
- [ ] The snapshot was published, and the review history shows the decision.
- [ ] The verification archive was written and `archive.py verify --preflight` passed.
- [ ] The replay ran offline: every check passed and the certificate verified.

### After release

- [ ] Search and Ask return evidence in the released scope only.
- [ ] Exact-target and top-k retrieval, false confident answers on unanswerable
      questions, and warm retrieval p95 are measured and recorded, separately
      from the reviewed scope.
- [ ] The benchmark is compared against the current application, and against the
      earlier passage experiment where the source sets match.
- [ ] Remaining manual review is visible in the rollout report.
- [ ] The CHANGELOG entry for anything user-visible is in `## [Unreleased]`.

## Keeping the records

The private benchmark, the evidence, the sign-off records and the verification
archives stay in the authorized local environment. Keep them under the same
access and retention controls as the source corpus, and keep the encryption key
apart from the backups.

## Troubleshooting

| Symptom | What it means |
|---|---|
| `backup.py create` reports a missing component | A required path was not supplied; the backup is incomplete and must not be relied on |
| `backup.py verify` names a damaged member | The file changed after the backup; restore that member from a pristine copy |
| `recovery.py migrations` refuses to start | The target equals the live URL; point it at a disposable restored copy |
| `archive.py archive` refuses a digest | The documents disagree with the export manifest; the export is not the one that was reviewed |
| `replay.py` reports `unsupported` | A check could not be made — a missing checker, verifier or platform build. It is not a pass |
| `replay.py` reports a failed `tampered` check | The checker did not reject a modified certificate, so it does not establish soundness for this bundle |
| `rollout.py` lists `held_not_in_manifest` | A file you hold is not in the manifest; add it, or record why it is excluded |
