# ADR-0XX: A release is replayable offline from a content-addressed archive

- **Status**: Accepted
- **Date**: 2026-12
- **Related**: #16, #21, #24, #25

## Context

Approving a snapshot ties a decision to exact bytes: the export digests, the
snapshot IDs, the scope, the shapes and mapping versions, and the exact tool
build and reasoning profile. That binding lives in the database. It does not,
by itself, let anyone reproduce the approval later:

- the live export is computed from the database, and a later publish changes
  what the database holds, so re-exporting an old snapshot is not the same
  operation as reading the bytes that were reviewed;
- the certificate a reasoning run emits proves a consequence of the exported
  assertions, but only if the reviewer can show *which* assertions and *which*
  profile the certificate was produced under;
- the operator who has to check a release months later may be on a machine with
  no database, no import collection and no network.

Issue #25 asks for both: a release that an operator can replay offline, and an
honest answer when a check cannot be made.

## Decision

A release writes one **verification archive**: an immutable directory of the
exact Turtle documents, plus a canonical manifest that records their digests,
the snapshot IDs and export scope, the shapes and mapping versions, the pinned
tool build and reasoning profile, the identity of the certificate checker, the
review reports, the reviewer decisions and the derivation certificate.

Three rules follow, and they are what the archive module enforces:

1. **The archive is written once.** A second write refuses to replace an
   existing archive. Two operators who archive the same release get the same
   `archive_sha256`, so comparing releases is a comparison of one value.
2. **The manifest is tamper-evident.** It carries a digest of its own contents.
   Reading it re-computes that digest, and an archive whose manifest changed
   after it was written is refused rather than interpreted.
3. **A check that could not be made is `unsupported`, never `passed`.** A
   missing checker, a platform the release has no asset for, or an unconfigured
   verifier all report `unsupported`. Only a check that ran and held reports
   `passed`, so an unresolved certificate stays visible as a gap.

The offline replay re-runs the same verifier batches the review ran, judges
them from the parsed records exactly as the review does, and then verifies the
archived certificate with the independent `oo-cert` checker — including proving
that a synthetically modified certificate is rejected. A checker that accepts a
modified certificate is reported as a failed probe: it would not establish
soundness for the bundle.

## Consequences

- A released archive can be replayed on an air-gapped machine with only the
  pinned assets. The exit code distinguishes "the release still checks out"
  from "a check failed" from "a check could not be made".
- The archive deliberately carries locators and digests, never cited text. The
  cited passages stay in the live database under the release's notebook scope;
  the archive is not a second copy of the corpus and cannot become one by
  accident.
- The manifest's canonical form is part of the release contract. Adding a field
  changes every `archive_sha256` and so requires a format bump, which is why
  the format is versioned.
- Supporting a platform without a pinned `oo-cert` means building the checker
  from the archived upstream tag and recording its digest and build provenance.
  Until then that certificate is `unsupported`, and the release record says so.
- The certificate proves a consequence of the exported assertions under its
  stated profile. It does not prove the assertions are the right requirements;
  engineering sign-off does that for the specific application. The runbook
  states both, so neither is mistaken for the other.

## Alternatives considered

- **Re-export from the database at replay time.** Rejected: a later publish
  changes what the database holds, so the re-export is not the reviewed bytes,
  and nothing would detect the difference.
- **Archive only the digests.** Rejected: a digest with no document can be
  checked but not replayed, so the offline check the issue asks for would be
  impossible.
- **Report a missing checker as a pass.** Rejected: it is the failure mode that
  makes every later signature meaningless. `unsupported` is a distinct,
  visible answer.
