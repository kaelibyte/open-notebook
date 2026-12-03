// Ontology mode types (#24). Every shape here mirrors an API response that
// #17–#23 already ship; nothing in this file is computed in the browser.

/** The four outcomes a recorded applicability matrix gives a requirement. */
export type ApplicabilityOutcome = 'Applies' | 'Conditional' | 'Excluded' | 'Undetermined'

export const APPLICABILITY_OUTCOMES: readonly ApplicabilityOutcome[] = [
  'Applies',
  'Conditional',
  'Excluded',
  'Undetermined',
]

/** One reason a row reached its outcome; `code` is stable, `detail` is prose. */
export interface ApplicabilityReason {
  code: string
  detail?: string
  [extra: string]: unknown
}

/** A typed value as the claim normalizer stored it. */
export interface TypedValue {
  kind?: string | null
  raw?: string | null
  number?: number | null
  unit?: string | null
  dimension?: string | null
  normalized?: number | null
  normalized_unit?: string | null
  term?: string | null
}

/** One condition checked against the profile, with both sides of the comparison. */
export interface MatrixCondition {
  parameter?: string | null
  operator?: string | null
  raw?: string | null
  value?: TypedValue
  source?: string | null
  outcome?: string | null
  [extra: string]: unknown
}

/** What verifies a requirement: the method, its conditions and the criteria. */
export interface MatrixAcceptance {
  acceptance_method?: string | null
  acceptance_methods?: string[]
  method_edition?: string | null
  comparator?: { kind?: string | null; raw?: string | null; known?: boolean }
  criteria?: Record<string, unknown>
  test_conditions?: Array<Record<string, unknown> | string>
  test_footnote?: string | null
}

export interface MatrixEdition {
  designation?: string | null
  edition?: string | null
  governing?: boolean
  held?: boolean
  state?: string | null
  [extra: string]: unknown
}

export interface MatrixTrigger {
  parameter?: string | null
  action?: string | null
  detail?: string | null
  [extra: string]: unknown
}

/** One evidence record as a matrix row cites it. */
export interface MatrixEvidence {
  evidence_key: string
  revision?: string | null
  source?: string | null
  asset?: string | null
  segment?: string | null
  passage?: string | null
  locator?: EvidenceLocator
  quote_sha256?: string | null
  role?: string | null
  status?: string | null
  method_edition?: string | null
}

export interface MatrixClaim {
  statement?: string | null
  edition?: string | null
  value?: TypedValue | null
  comparator?: { kind?: string | null; raw?: string | null; known?: boolean }
  kind?: string | null
  conditions_complete?: boolean | null
  notes?: string[]
  review_state?: string | null
  revision_review_state?: string | null
}

/** One reviewed requirement and the outcome of evaluating it. */
export interface ApplicabilityRow {
  outcome: ApplicabilityOutcome
  candidate: boolean
  assertion: string | null
  revision: string | null
  subject: string | null
  predicate: string | null
  claim: MatrixClaim
  reasons: ApplicabilityReason[]
  conditions: MatrixCondition[]
  triggers: MatrixTrigger[]
  acceptance: MatrixAcceptance
  editions: MatrixEdition[]
  evidence: MatrixEvidence[]
  citations: Array<Record<string, unknown>>
  locators: EvidenceLocator[]
}

export interface OpenGap {
  gap_key: string
  kind?: string | null
  statement?: string | null
  locator?: EvidenceLocator | null
}

export interface ProfileValues {
  drawing?: string | null
  revision?: string | null
  application?: Record<string, unknown>
  editions?: { invoked?: string[]; uninvoked?: string[] }
  engineering_note?: string | null
  sha256?: string
}

export interface SnapshotReviewState {
  review_version: number
  review_state: string
  published_at?: string | null
}

export interface ApplicabilityMatrix {
  format: string
  matrix_id: string
  corpus_id: string
  snapshot_id: string
  snapshot_binding_generation?: number | null
  scope: string[]
  scope_sha256: string
  profile: ProfileValues
  profile_sha256: string
  result_sha256: string
  snapshot_review?: SnapshotReviewState
  session: { reviewed_by?: string; requested_at?: string; note?: string }
  outcome_counts: Record<ApplicabilityOutcome, number>
  rows: ApplicabilityRow[]
  evidence_registry: Array<Record<string, unknown>>
  editions: MatrixEdition[]
  gaps: OpenGap[]
  conflicts: Array<Record<string, unknown>>
}

export interface ApplicabilityEvaluation {
  matrix_id: string
  corpus_id: string
  snapshot_id: string
  profile_sha256: string
  scope_sha256: string
  result_sha256: string
  matrix: ApplicabilityMatrix
}

export interface MatrixSummary {
  matrix_id: string
  snapshot_id: string
  profile_sha256: string
  profile: ProfileValues
  session: { reviewed_by?: string; requested_at?: string; note?: string }
  outcome_counts: Record<ApplicabilityOutcome, number>
  recorded_at: string | null
  actor: string | null
}

export interface MatrixList {
  corpus_id: string
  snapshot_id: string | null
  total: number
  matrices: MatrixSummary[]
}

/** A gap in the unresolved-inputs queue, with its live disposition. */
export interface ReviewGap {
  gap_key: string
  kind?: string | null
  statement?: string | null
  assertion?: string | null
  status: string
  snapshot?: string | null
  review?: string | null
  disposition?: string | null
  actor?: string | null
  reason?: string | null
  metadata?: Record<string, unknown>
}

export interface GapList {
  corpus_id: string
  scope_sha256: string
  status: string | null
  limit: number
  offset: number
  total: number
  has_more: boolean
  next_offset: number | null
  gaps: ReviewGap[]
}

/** One snapshot's review and publication state. */
export interface SnapshotState {
  snapshot_id: string
  corpus_id: string
  status: string | null
  review_state: string
  review_version: number
  current_review_id: string | null
  published_review_id: string | null
  export_digests: Record<string, unknown>
  staged_item_count: number
  published_at: string | null
  lifecycle_reason?: string | null
}

/**
 * What the operator queue may do with this snapshot right now. The two
 * answer kinds are the queue's two result states: it may be reviewed, or the
 * review version already moved (`stale`) and it must be reloaded.
 */
export interface ReviewPreflight extends SnapshotState {
  expected_review_version: number
  can_review: boolean
  gates: string[]
}

export interface StaleReview {
  kind: 'review_stale'
  detail: string
  /** The snapshot as it reads now, when it can still be read. */
  current?: SnapshotState | null
  /** Whether that state is a different version from the one this queue read. */
  moved?: boolean
}

export interface ReviewDecision {
  snapshot: SnapshotState
  review?: Record<string, unknown>
  [extra: string]: unknown
}

/** The fields a citation can carry; absent means the extraction never read it. */
export interface EvidenceLocator {
  page?: number | null
  printed_label?: string | null
  clause?: string | null
  table?: string | null
  row?: string | number | null
  row_label?: string | null
  column?: string | null
  figure?: string | null
  bbox?: [number, number, number, number] | number[] | null
  [extra: string]: unknown
}

export type EvidenceTargetKind =
  | 'table_cell'
  | 'clause'
  | 'figure'
  | 'table'
  | 'page'
  | 'record'

export interface EvidenceTarget {
  kind: EvidenceTargetKind
  page: number | null
  bbox: number[] | null
  clause: string | null
  table: string | null
  row: string | null
  row_label: string | null
  column: string | null
  figure: string | null
  complete: boolean
  missing: string[]
}

export type EvidenceRenderMode = 'pdf' | 'office' | 'text' | 'download' | 'unavailable'

export interface EvidenceStructural {
  kind: EvidenceTargetKind
  clause: string | null
  table: string | null
  row: string | null
  row_label: string | null
  column: string | null
  figure: string | null
  complete: boolean
  missing: string[]
}

export interface EvidenceRender {
  mode: EvidenceRenderMode
  format: string | null
  unavailable_reason: string | null
  url: string | null
  page: number | null
  page_count: number | null
  page_link: string | null
  derivative: boolean
  structural: EvidenceStructural
}

/** One citation's exact evidence, as `GET /ontology/evidence/{id}/view` returns it. */
export interface EvidenceView {
  format: string
  evidence_id: string
  citation: string | null
  corpus_id: string
  snapshot_id: string
  snapshot_key: string
  edition: string | null
  revision_id: string | null
  assertion_id: string | null
  role: string | null
  live: boolean
  statement: string | null
  source: { id: string | null; title: string | null }
  asset: {
    id: string | null
    sha256: string | null
    media_type: string | null
    available: boolean
    url: string | null
    derivative_url: string | null
  }
  locator: EvidenceLocator
  target: EvidenceTarget
  render: EvidenceRender
}

/** The corpus, notebook and snapshot an ontology read is scoped to. */
export interface OntologyScope {
  corpusId: string
  notebookIds: string[]
  snapshotId?: string | null
}

/** One corpus the deployment holds, as the picker offers it. */
export interface OntologyCorpus {
  corpusId: string
  label: string | null
  status: string
  baselineKind: string
}

/** One page of the corpora a deployment holds. */
export interface OntologyCorpusPage {
  corpora: OntologyCorpus[]
  total: number
  hasMore: boolean
  nextOffset: number | null
}

/** What a citation reader names to open one evidence record. */
export interface EvidenceScopeQuery {
  corpusId: string
  notebookIds: string[]
  snapshotId?: string | null
}

/** A matrix a reviewer opened (or that is still being evaluated). */
export interface RequirementsQuery {
  corpusId: string
  notebookIds: string[]
  matrixId?: string | null
}

export interface AskProfileResult {
  ok: boolean
  /** Which mandatory field is missing, when `ok` is false. */
  missing?: 'drawing' | 'revision' | 'notebooks'
}
