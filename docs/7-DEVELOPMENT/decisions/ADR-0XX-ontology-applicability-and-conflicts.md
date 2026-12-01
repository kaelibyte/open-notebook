# ADR-0XX: Applicability is decided from what is known, and never by a candidate

- **Status**: Accepted
- **Date**: 2026-12
- **Related**: #16, #20, #21, #22

## Context

An applicability matrix answers one question per reviewed requirement: does it
govern this part? Four outcomes are useful and everything else is not. An
engineer needs **Applies** (an obligation), **Excluded** (a decision the
drawing or the application makes), **Conditional** (an obligation that waits
for a known open point) and **Undetermined** (nothing to decide yet), each with
the reason, the evidence, the acceptance criteria and the exact locators a
reviewer can open. Two temptations ruin that matrix: filling an unknown in so
the row looks decided, and letting a candidate record produce an obligation.

## Decision

- **The profile is explicit about absence.** `unknown` (nobody recorded it)
  and `undetermined` (nobody can tell yet) are different values, and a
  parameter the request omits is a third. None of the three is ever a
  satisfied condition.
- **A candidate never governs.** The review state is checked first, and a
  parsed or unreviewed assertion or revision gets **Undetermined** with the
  reason `candidate_assertion` or `candidate_revision`, whatever else holds.
- **Conditions are typed and come from what was read.** A requirement's scope
  conditions are the reviewer's `applies_to`; the claim parser's own
  `conditions` are the test conditions its value holds under, so "rated at
  150 °C, tested at 120 °C" never makes 120 °C the requirement's scope.
- **A number is compared only inside its dimension.** `120 °F` against `40 °C`
  compares; a DN size against a hose length does not, and the row says
  `not_comparable` instead of guessing, and a requirement whose conditions were
  not all printed stays **Undetermined** rather than being read as if it had
  none.
- **The part's unsettled range is the only known contingency.** A requirement
  whose conditions hold for the part as far as it is described, while the part's
  pressure or temperature range is stated as not settled, is
  **Conditional** on that range: the row names what it is, what is known of it
  and what each resolution would make of the requirement. A condition that is
  already false excludes even then, because nothing found later makes it true.
- **Governance is the material it cites.** A requirement is undetermined while
  the edition it was read from, or one it normatively cites, is missing,
  deliberately not invoked, or held in several editions of its family; the
  matrix never substitutes a held sibling for an edition the source names.
- **Conflicts are open unless a reviewer settles them.** Two assertions are
  compared only when their property, their scope and their test conditions are
  the same; a maximum and a minimum that share a value are one range, not a
  conflict, and a conflict is reported as open unless a reviewed decision the
  caller passes in names a side.

## Alternatives considered

- Treating a missing profile value as a satisfied condition, so more rows say
  Applies. That is the matrix an engineer cannot trust, and it hides exactly
  the drawings whose inputs were never collected.
- Treating a candidate as governed once an import produced it. The order of
  the pipeline would then decide what is an obligation.
- Reading the parser's printed conditions as scope. A hose rated at 150 °C at
  120 °C ambient would then govern only 120 °C parts.
- Substituting the newest held edition for a cited one and flagging the row.
  The flag disappears the moment the matrix quotes the row.
- Resolving conflicts by preference (tighter bound, newer edition). The losing
  source is the evidence a reviewer needs.

## Consequences

- More **Undetermined** and **Conditional** rows on first use, and each one is
  a question an engineer must answer rather than a silent substitution.
- The matrix is reproducible: it is recorded content-addressed by profile,
  snapshot and notebook scope, and read back only while its snapshot is in
  force and its scope still resolves.
- Later steps (retrieval and Ask in #23, the evidence viewer in #24) can rely
  on the distinction, because it is a property of how rows are produced.
