# ADR-0XX: Editions and claims are resolved as candidates, never by preference

- **Status**: Accepted
- **Date**: 2026-12
- **Related**: #16, #18, #20, #21

## Context

An engineering corpus names the same standard in many ways: a file name, a
title block and an operator's note can each state a different issue; a clause
can cite an edition the corpus does not hold; a table row's number means
nothing without its column, its test condition and its footnote. The ontology
has to turn that text into records an applicability matrix can use, without
ever presenting a guess as a reviewed obligation. A held newer copy is the
most tempting guess: it is often the only copy, and resolving an older
citation to it silently changes what governs a part.

## Decision

- A **family**, an **edition** and a **representation** are separate records.
  A family is an issuer and designation read as a whole series (a type suffix
  establishes one, and so does a document kind such as `/AMD 1`); an edition
  is an issue of that family with a date; a representation is one file's
  bytes.
- A **revision word alone** (`Rev 3`) names no dated edition and is never used
  as one. Only a printed issue marker or stated metadata dates an edition.
- Disagreement is **recorded, not resolved**. Every field whose sources
  disagree appears in an open `edition_check` gap with each source's value,
  and the edition record keeps what was read; a reviewer settles it.
- A **reference to an edition the corpus does not hold is a gap**, never the
  nearest copy. An undated reference resolves to the family, lists the held
  editions as candidates and binds none.
- **Relations are read from wording**, with a section's scope as the fallback:
  normative, informative, supersession, or `unclassified`. An unclassified
  mention is never governing.
- A parsed **claim is a candidate** (`review_state: unreviewed`). Its identity
  is the requirement text, so reformatting keeps it and a changed limit is a
  new revision of the same requirement; its revision identity covers the
  semantic content and the evidence, so an approval cannot carry over to
  changed content.
- **Absent stays absent**: a value with no printed test condition has none, a
  unit nobody declared is not converted, and a dash, an unknown, `TBD`, `N/A`
  and zero are five values.

## Alternatives considered

- Resolving an older citation to the newest held edition, flagged as
  approximate. It reads as governing when it is not, and the flag is lost as
  soon as the matrix quotes the row.
- Picking the majority value when a file name and its document disagree. The
  minority source is exactly the evidence a reviewer needs.
- Treating every mention of a designation as a citation. A background
  reference ("see … for guidance") would then govern a requirement.
- Deriving dates from a file's position in a numbered sequence. The corpus'
  numbering is not the standard's issue numbering.
- Treating a bare number without a comparator as a maximum. The real
  requirement may be a minimum, and the matrix would read it backwards.

## Consequences

- More gaps to clear on first import, and every one of them is a decision an
  engineer must make rather than a silent substitution. A corpus that names
  its issues consistently gets far fewer.
- The parser is deliberately closed: an issuer, unit or marker it does not
  know stays as written and unresolved instead of being guessed.
- Subsequent steps (applicability in #22, review and publication in #21) can
  rely on the distinction between candidate and reviewed records, because it
  is a property of how the records are produced, not a convention.
