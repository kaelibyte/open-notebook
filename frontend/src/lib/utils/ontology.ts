import {
  ApplicabilityMatrix,
  ApplicabilityReason,
  ApplicabilityRow,
  EvidenceLocator,
  EvidenceTarget,
  EvidenceView,
  TypedValue,
} from '@/lib/types/ontology'

/**
 * Which four result states a matrix shows, in the order the API lists them.
 * The order is fixed so two renderings of one matrix always agree.
 */
export const OUTCOME_ORDER = ['Applies', 'Conditional', 'Excluded', 'Undetermined'] as const

/** A cited evidence id, in the form the Ask answer writes it. */
export const EVIDENCE_CITATION = /\[evidence:(ontology_evidence:[0-9a-z]+)\]/gi

/** The rows a reader asked to see: one outcome, or every outcome. */
export function rowsFor(matrix: ApplicabilityMatrix | null | undefined, outcome: string | null): ApplicabilityRow[] {
  const rows = matrix?.rows ?? []
  if (!outcome) return rows
  return rows.filter((row) => row.outcome === outcome)
}

/**
 * The scope a matrix's citations must stay inside.
 *
 * A citation is a link, and a link that carries a corpus or notebook the
 * matrix was not evaluated under would read evidence the reader was never
 * shown. The scope is therefore taken from the matrix itself, never from the
 * page's current selection: the matrix pins it.
 */
export function citationScope(matrix: Pick<ApplicabilityMatrix, 'corpus_id' | 'scope' | 'snapshot_id'>): {
  corpusId: string
  notebookIds: string[]
  snapshotId: string
} {
  return {
    corpusId: matrix.corpus_id,
    notebookIds: [...matrix.scope],
    snapshotId: matrix.snapshot_id,
  }
}

/** True when a citation belongs to the matrix the reader is looking at. */
export function citationInScope(matrix: Pick<ApplicabilityMatrix, 'corpus_id' | 'scope'>, evidence: { corpus?: string | null; scope?: string[] } | null | undefined): boolean {
  if (!evidence) return false
  if (evidence.corpus && evidence.corpus !== matrix.corpus_id) return false
  if (evidence.scope) {
    const allowed = new Set(matrix.scope)
    if (!evidence.scope.every((notebook) => allowed.has(notebook))) return false
  }
  return true
}

/** A typed value as a reader reads it: its number with its unit, else its words. */
export function valueText(value: TypedValue | null | undefined): string {
  if (!value) return ''
  const raw = value.raw?.trim()
  if (raw) return raw
  if (typeof value.number === 'number') {
    return value.unit ? `${value.number} ${value.unit}` : String(value.number)
  }
  return value.term?.trim() ?? ''
}

/** The acceptance criteria of a row: comparator and limit together. */
export function criteriaText(row: ApplicabilityRow): string {
  const comparator = row.acceptance?.comparator
  const criteria = row.acceptance?.criteria as TypedValue | undefined
  const limit = valueText(criteria)
  const kind = comparator?.kind
  if (!limit) return comparator?.raw?.trim() ?? ''
  return kind === 'max' ? `≤ ${limit}` : kind === 'min' ? `≥ ${limit}` : limit
}

/** The test method a row names, with its edition when it states one. */
export function methodText(row: ApplicabilityRow): string {
  const method = row.acceptance?.acceptance_method?.trim()
  const edition = row.acceptance?.method_edition?.trim()
  if (!method && !edition) return ''
  if (!method) return edition ?? ''
  if (!edition || method.includes(edition)) return method
  return `${method} (${edition})`
}

/**
 * Why a reason is not prose the reader can act on: the API's `detail` is the
 * sentence, and the code is only shown when there is no sentence.
 */
export function reasonText(reason: ApplicabilityReason): string {
  const detail = typeof reason.detail === 'string' ? reason.detail.trim() : ''
  return detail || reason.code
}

/** Whether a matrix row is a candidate rather than a governing requirement. */
export function isCandidate(row: ApplicabilityRow): boolean {
  return row.candidate || row.claim.review_state !== 'approved'
}

/** The triggers a Conditional row waits for, as one line each. */
export function triggerText(trigger: Record<string, unknown>): string {
  const detail = typeof trigger.detail === 'string' ? trigger.detail.trim() : ''
  if (detail) return detail
  const parameter = typeof trigger.parameter === 'string' ? trigger.parameter : ''
  const action = typeof trigger.action === 'string' ? trigger.action : ''
  return [parameter, action].filter(Boolean).join(' — ')
}

/** The evidence a row cites that can be opened, in the order it lists them. */
export function rowEvidenceIds(row: ApplicabilityRow): string[] {
  const ids: string[] = []
  for (const evidence of row.evidence ?? []) {
    if (evidence.evidence_key && !ids.includes(evidence.evidence_key)) {
      ids.push(evidence.evidence_key)
    }
  }
  return ids
}

/** The reader-facing names of the locator parts, already translated. */
export interface LocatorLabels {
  page: string
  clause: string
  table: string
  row: string
  column: string
  figure: string
}

const ENGLISH_LABELS: LocatorLabels = {
  page: 'Page',
  clause: 'Clause',
  table: 'Table',
  row: 'Row',
  column: 'Column',
  figure: 'Figure',
}

/**
 * Where a citation points, in words: page 12, clause 4.2, table 2 row and
 * column. Only what the locator states is named; nothing is filled in, and
 * every label is the one the reader's language uses.
 */
export function locatorText(
  locator: EvidenceLocator | null | undefined,
  labels: LocatorLabels = ENGLISH_LABELS,
): string[] {
  if (!locator) return []
  const parts: string[] = []
  const page = typeof locator.page === 'number' ? locator.page : null
  if (page !== null) parts.push(`${labels.page} ${page}`)
  const label = locator.printed_label?.trim()
  if (label) parts.push(label)
  const clause = locator.clause?.trim()
  if (clause) parts.push(`${labels.clause} ${clause}`)
  const table = locator.table?.trim()
  if (table) {
    const row =
      locator.row_label?.trim() ||
      (locator.row !== undefined && locator.row !== null ? String(locator.row) : '')
    const column = locator.column?.trim() || ''
    const cell = [row ? `${labels.row} ${row}` : '', column ? `${labels.column} ${column}` : '']
      .filter(Boolean)
      .join(', ')
    parts.push(cell ? `${labels.table} ${table}, ${cell}` : `${labels.table} ${table}`)
  }
  const figure = locator.figure?.trim()
  if (figure) parts.push(`${labels.figure} ${figure}`)
  return parts
}

/** The kind of place a citation names, as a short label for the viewer. */
export function targetKindLabel(target: Pick<EvidenceTarget, 'kind'> | null | undefined): string {
  switch (target?.kind) {
    case 'table_cell':
      return 'cell'
    case 'clause':
      return 'clause'
    case 'figure':
      return 'figure'
    case 'table':
      return 'table'
    case 'page':
      return 'page'
    default:
      return 'record'
  }
}

/**
 * A recorded bounding box, as the document measured it.
 *
 * The box is page coordinates on the page the record names, and the page's
 * own size is not recorded with it, so nothing here turns it into a share of
 * an image: an overlay computed that way lands somewhere the record never
 * pointed at. The numbers are shown to the reader instead, and the viewer
 * places nothing over the page.
 */
export function bboxPoints(box: number[] | null | undefined): number[] | null {
  if (!box || box.length !== 4) return null
  const numbers = box.map(Number)
  if (!numbers.every(Number.isFinite)) return null
  return numbers
}

/** Whether an evidence view still shows what the citation pointed at. */
export function viewHolds(view: EvidenceView | null | undefined): boolean {
  return Boolean(view?.live && view.asset.available && view.render.mode !== 'unavailable')
}

/** The URL of the exact page a view opens, when it has a checked one. */
export function viewPageLink(view: EvidenceView | null | undefined): string | null {
  if (!view || !viewHolds(view)) return null
  return view.render.page_link
}
