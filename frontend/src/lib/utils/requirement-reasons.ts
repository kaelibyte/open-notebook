export const REQUIREMENT_REASON_KEYS = {
  candidate_assertion: { code: "requirements.reasons.candidate_assertion", en: "The requirement is still a candidate and governs nothing yet." },
  candidate_revision: { code: "requirements.reasons.candidate_revision", en: "The revision citing the evidence is still a candidate." },
  conditions_incomplete: { code: "requirements.reasons.conditions_incomplete", en: "A condition the requirement states could not be read completely." },
  edition_ambiguous: { code: "requirements.reasons.edition_ambiguous", en: "More than one held edition matches the one the requirement names." },
  evidence_missing: { code: "requirements.reasons.evidence_missing", en: "The evidence the requirement was read from is missing." },
  evidence_unreadable: { code: "requirements.reasons.evidence_unreadable", en: "The evidence no longer resolves, so the requirement cannot be confirmed." },
  locator_missing: { code: "requirements.reasons.locator_missing", en: "The evidence states no place a reader could open." },
  method_edition_missing: { code: "requirements.reasons.method_edition_missing", en: "The verification method names no edition." },
  method_edition_not_held: { code: "requirements.reasons.method_edition_not_held", en: "The verification method's edition is not held or not invoked." },
  method_edition_not_invoked: { code: "requirements.reasons.method_edition_not_invoked", en: "The verification method's edition is deliberately not invoked." },
  no_revision: { code: "requirements.reasons.no_revision", en: "The requirement has no revision to read." },
  precedence_unresolved: { code: "requirements.reasons.precedence_unresolved", en: "Two requirements conflict and no reviewed decision settles which wins." },
  profile_range_unsettled: { code: "requirements.reasons.profile_range_unsettled", en: "The part's operating range is not settled yet." },
  profile_undetermined: { code: "requirements.reasons.profile_undetermined", en: "The profile records this parameter as undetermined." },
  profile_unknown: { code: "requirements.reasons.profile_unknown", en: "The profile records no value for this parameter." },
  referenced_edition_missing: { code: "requirements.reasons.referenced_edition_missing", en: "A document the requirement depends on is not held." },
  referenced_edition_not_invoked: { code: "requirements.reasons.referenced_edition_not_invoked", en: "A document the requirement depends on is deliberately not invoked." },
  requirement_edition_ambiguous: { code: "requirements.reasons.requirement_edition_ambiguous", en: "More than one edition matches the requirement's own document." },
  requirement_edition_not_invoked: { code: "requirements.reasons.requirement_edition_not_invoked", en: "The requirement's own edition is deliberately not invoked." },
  revision_superseded: { code: "requirements.reasons.revision_superseded", en: "The revision was superseded by a newer one." },
} as const

/** Every reason code the applicability API and the evidence viewer can return. */
export type RequirementReasonKey = keyof typeof REQUIREMENT_REASON_KEYS

/** The API's reason codes, as the applicability payload states them. */
export type ReasonCode = (typeof REQUIREMENT_REASON_KEYS)[RequirementReasonKey]['code']

