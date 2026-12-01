# ADR-0XX: A snapshot is published only from an approval bound to exact bytes

- **Status**: Accepted
- **Date**: 2026-12
- **Related**: #16, #18, #20, #21, #22, #25

## Context

An import stages a snapshot privately; nothing governs a part until that
snapshot becomes the corpus' active snapshot. Between the two there is a
person who has to accept a change to an engineering corpus, and afterwards an
auditor who has to reproduce that acceptance. Three things make a naive
"approve then publish" unsafe:

- The tool that produces the semantic review calls itself per batch and
  records its findings in NDJSON. The pinned Open Ontologies v2.1.0 exits zero
  while reporting `conforms: false`, so an exit status proves nothing. It also
  writes its closures as Turtle with prefixes, so a comparison that silently
  fails to parse a line would hide exactly the lost conclusion the comparison
  exists to find.
- The inputs move. A second publish from another operator can change the
  active snapshot while a reviewer is reading a candidate; the candidate's own
  records can change before it is published; the verifier binary can be
  replaced in place.
- The history has to survive its own writes. A decision that is rewritten in
  place cannot answer "who approved this, against what" later, and a snapshot
  that has been superseded must not keep governing a matrix.

SurrealDB v2 offers no application-level locking we would trust for this, and
the build in use reports some filtered writes inside a transaction in ways
that make "did my compare-and-set win" ambiguous.

## Decision

- **Two documents, two questions.** The export separates the snapshot's
  records (`candidate.ttl`) from the ontology axioms it asserts (`schema.ttl`).
  SHACL is validated against the candidate records, because the shapes are
  about records (a quote digest, a review state); the reasoning profile
  (`owl-rl`) is run over the axioms, so a changed `rdfs:domain` changes
  conclusions about instance records that did not change, and the review says
  so.
- **Verdicts come from the report, not the exit code.** Every review command
  is checked for its parsed record: `plan` for a risk score, `shacl` for
  `conforms === true`, both reasoning runs for a fixpoint, and both saved
  closures for a readable N-Triples document. A missing record is an
  incomplete required check, not a pass. The closure comparison parses only
  N-Triples and reports "undecidable" for anything else.
- **The comparison runs both ways, and one-tenth of it is not RDF.** Added and
  removed closure triples are reported separately. Independently, the
  assertion revisions of the active and candidate snapshots are compared by
  claim (subject and predicate): a claim the candidate no longer states is a
  lost requirement, and a claim whose revision content moved is a changed
  claim. A lost conclusion or a lost assertion is never a silent pass.
- **Approval is bound, and the binding is checked at publication.** A review
  records the snapshot ids, every export digest, the shapes and mapping
  versions, the corpus scope, and the exact tool version, SHA-256 and rule
  profile. Publication recomputes that binding from the inputs as they are and
  refuses when it differs — an active snapshot that moved, a candidate export
  that changed, a verifier upgraded in place.
- **Every decision is append-only.** Review, publication, supersession, gap and
  evidence-bundle rows carry a key built from (corpus, kind, snapshot,
  expected version, input digests, decision, actor). Replaying a decision
  upserts its own row; a second decision on the same version gets a different
  key and loses the compare-and-set; nothing is overwritten in place. The
  history endpoint rebuilds the pointer, the supersessions and the gap
  placements from these rows alone.
- **The compare-and-set is a filtered write on the version the reviewer read**,
  and its outcome is judged by the row it writes. Where the build reports the
  write in a shape that carries no row, the state is read back and compared
  with the decision's own key, so a replay is refused rather than accepted.
- **Snapshot lifecycle is explicit.** A staged snapshot whose review was
  approved and whose sibling was published becomes `review_state:
  superseded` and is reviewed again before it can be published; a rejected or
  superseded revision never governs.
- **Evidence stays scoped.** Historical evidence is readable only while the
  snapshot that published it is still active, the revision is not superseded,
  the binding generation still matches the publication, and the caller's
  notebooks still reach the cited source.

## Consequences

- A reviewer cannot approve a snapshot that dropped a requirement without
  saying so, and an approval does not survive a changed input.
- The review costs two reasoning runs, a plan and a SHACL validation per
  approval and again per publication. That is the price of not trusting a
  cached report; a future step may cache by binding digest instead of
  re-running.
- The certificate is produced and retained for a supported inference, but this
  step does not run the Lean checker: the deployment has no Lean toolchain.
  The review records `checker: null`, and #25 owns offline replay and checker
  verification with the pinned `oo-cert` for a compatible platform.
- Previewing a review runs the verifier directly in the API request. A review
  of a large corpus belongs behind the worker; the publication path already
  does its work inside the request that publishes.
