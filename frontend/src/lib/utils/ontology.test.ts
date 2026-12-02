import { describe, expect, it } from 'vitest'
import {
  APPLICABILITY_OUTCOMES,
  ApplicabilityMatrix,
} from '@/lib/types/ontology'
import {
  bboxPoints,
  citationInScope,
  citationScope,
  criteriaText,
  locatorText,
  methodText,
  rowsFor,
  triggerText,
  viewHolds,
  viewPageLink,
} from './ontology'
import { convertEvidenceCitationsToMarkdown, parseEvidenceReferences } from './source-references'
import { EvidenceView } from '@/lib/types/ontology'
import { profileBody, EMPTY_PROFILE, missingFields } from '@/components/ontology/RequirementsWorkspace'

const MATRIX: ApplicabilityMatrix = {
  format: 'racn-applicability-matrix/1',
  matrix_id: 'ontology_applicability_matrix:abc',
  corpus_id: 'ontology_corpus:coolant-hose',
  snapshot_id: 'ontology_snapshot:published-1',
  scope: ['notebook:a'],
  scope_sha256: 's',
  profile: { drawing: 'D-4711', revision: 'C' },
  profile_sha256: 'p',
  result_sha256: 'r',
  session: {},
  outcome_counts: { Applies: 1, Conditional: 0, Excluded: 0, Undetermined: 0 },
  rows: [],
  evidence_registry: [],
  editions: [],
  gaps: [],
  conflicts: [],
}

function row(outcome: ApplicabilityMatrix['rows'][number]['outcome']) {
  return {
    outcome,
    candidate: false,
    assertion: `ontology_assertion:${outcome}`,
    revision: null,
    subject: null,
    predicate: null,
    claim: { statement: `${outcome} requirement` },
    reasons: [{ code: 'profile_unknown', detail: 'the profile records no value' }],
    conditions: [],
    triggers: [],
    acceptance: {
      acceptance_method: 'burst test',
      method_edition: 'ISO 1402:2019',
      comparator: { kind: 'max', raw: 'shall not exceed' },
      criteria: { raw: '4 bar', number: 4, unit: 'bar' },
    },
    editions: [],
    evidence: [{ evidence_key: 'ontology_evidence:e1', locator: { page: 7 } }],
    citations: [],
    locators: [{ page: 7, clause: '4.3' }],
  }
}

function view(overrides: Partial<EvidenceView> = {}): EvidenceView {
  return {
    format: 'racn-evidence-view/1',
    evidence_id: 'ontology_evidence:e1',
    citation: '[ontology_evidence:e1]',
    corpus_id: 'ontology_corpus:coolant-hose',
    snapshot_id: 'ontology_snapshot:published-1',
    snapshot_key: 'ontology_snapshot:published-1',
    edition: 'ISO 1402:2019',
    revision_id: null,
    assertion_id: null,
    role: 'supports',
    live: true,
    statement: 'Hose shall withstand 150 degrees',
    source: { id: 'source:a', title: 'Coolant hose drawing' },
    asset: {
      id: 'ontology_source_asset:a',
      sha256: 'a'.repeat(64),
      media_type: 'application/pdf',
      available: true,
      url: '/api/ontology/evidence/x/asset',
      derivative_url: null,
    },
    locator: { page: 7, clause: '4.3' },
    target: {
      kind: 'clause',
      page: 7,
      bbox: null,
      clause: '4.3',
      table: null,
      row: null,
      row_label: null,
      column: null,
      figure: null,
      complete: true,
      missing: [],
    },
    render: {
      mode: 'pdf',
      format: null,
      unavailable_reason: null,
      url: '/api/ontology/evidence/x/asset',
      page: 7,
      page_count: 20,
      page_link: '/api/ontology/evidence/x/asset#page=7',
      derivative: false,
      structural: {
        kind: 'clause',
        clause: '4.3',
        table: null,
        row: null,
        row_label: null,
        column: null,
        figure: null,
        complete: true,
        missing: [],
      },
    },
    ...overrides,
  }
}

describe('rowsFor', () => {
  it('returns every row without a filter and exactly one outcome with it', () => {
    const matrix = { ...MATRIX, rows: APPLICABILITY_OUTCOMES.map(row) }
    expect(rowsFor(matrix, null)).toHaveLength(4)
    expect(rowsFor(matrix, 'Excluded').map((entry) => entry.outcome)).toEqual(['Excluded'])
    expect(rowsFor(matrix, 'Applies').map((entry) => entry.outcome)).toEqual(['Applies'])
  })

  it('reads a missing matrix as no rows rather than failing', () => {
    expect(rowsFor(null, null)).toEqual([])
    expect(rowsFor(undefined, 'Applies')).toEqual([])
  })
})

describe('citationScope', () => {
  it('takes the matrix’s own scope, so a citation cannot be widened', () => {
    expect(citationScope(MATRIX)).toEqual({
      corpusId: 'ontology_corpus:coolant-hose',
      notebookIds: ['notebook:a'],
      snapshotId: 'ontology_snapshot:published-1',
    })
  })

  it('refuses an evidence record from another corpus or outside the notebooks', () => {
    expect(citationInScope(MATRIX, { corpus: MATRIX.corpus_id, scope: ['notebook:a'] })).toBe(true)
    expect(citationInScope(MATRIX, { corpus: 'ontology_corpus:other', scope: ['notebook:a'] })).toBe(false)
    expect(citationInScope(MATRIX, { corpus: MATRIX.corpus_id, scope: ['notebook:b'] })).toBe(false)
    expect(citationInScope(MATRIX, null)).toBe(false)
  })
})

describe('row text', () => {
  it('names the method with its edition only when they differ', () => {
    expect(methodText(row('Applies'))).toBe('burst test (ISO 1402:2019)')
    expect(methodText({ ...row('Applies'), acceptance: { acceptance_method: 'burst test' } })).toBe('burst test')
  })

  it('reads the acceptance criteria as a bound', () => {
    expect(criteriaText(row('Applies'))).toBe('≤ 4 bar')
  })

  it('formats a table cell without inventing a column the locator lacks', () => {
    expect(locatorText({ page: 3, table: '2', row_label: 'Rated', column: 'Temp' })).toEqual([
      'Page 3',
      'Table 2, Row Rated, Column Temp',
    ])
    expect(locatorText({ page: 3, table: '2', row: 4 })).toEqual(['Page 3', 'Table 2, Row 4'])
    expect(locatorText({})).toEqual([])
  })

  it('names the locator parts in the reader’s language', () => {
    const labels = {
      page: 'Seite',
      clause: 'Abschnitt',
      table: 'Tabelle',
      row: 'Zeile',
      column: 'Spalte',
      figure: 'Abbildung',
    }
    expect(
      locatorText({ page: 3, clause: '4.2', table: '2', row_label: 'Rated', column: 'Temp' }, labels),
    ).toEqual(['Seite 3', 'Abschnitt 4.2', 'Tabelle 2, Zeile Rated, Spalte Temp'])
  })

  it('reads a trigger from its detail or its parts', () => {
    expect(triggerText({ detail: 'once the pressure range is fixed' })).toBe('once the pressure range is fixed')
    expect(triggerText({ parameter: 'pressure', action: 'narrow the range' })).toBe('pressure — narrow the range')
  })
})

describe('bboxPoints', () => {
  it('keeps a box in the coordinates the document recorded it in', () => {
    // Page points, not a share of the page: 18.5 is a position on the page,
    // and nothing here treats it as 18.5 % of an image.
    expect(bboxPoints([18.5, 31, 62, 44.5])).toEqual([18.5, 31, 62, 44.5])
  })

  it('refuses a box that cannot be read', () => {
    expect(bboxPoints([Number.NaN, 0, 1, 1])).toBeNull()
    expect(bboxPoints([1, 2, 3])).toBeNull()
    expect(bboxPoints(null)).toBeNull()
  })
})

describe('evidence citations', () => {
  it('reads both the short and the long form', () => {
    const refs = parseEvidenceReferences(
      'See [evidence:ontology_evidence:abc] and [ontology_evidence:def] and ontology_evidence:ghi.',
    )
    expect(refs.map((item) => item.evidenceId)).toEqual([
      'ontology_evidence:abc',
      'ontology_evidence:def',
      'ontology_evidence:ghi',
    ])
  })

  it('turns a citation into its own link without touching record citations', () => {
    expect(convertEvidenceCitationsToMarkdown('[evidence:ontology_evidence:abc]')).toBe(
      '[abc](#ev-ontology_evidence:abc)',
    )
    expect(convertEvidenceCitationsToMarkdown('[source:abc]')).toBe('[source:abc]')
  })

  it('keeps an unresolved citation as the server left it', () => {
    expect(convertEvidenceCitationsToMarkdown('[evidence:unregistered]')).toBe('[evidence:unregistered]')
  })
})

describe('evidence view', () => {
  it('holds only while it is live and its file is available', () => {
    expect(viewHolds(view())).toBe(true)
    expect(viewHolds(view({ live: false }))).toBe(false)
    const unavailable = view({ render: { ...view().render, mode: 'unavailable', page_link: null } })
    expect(viewHolds(unavailable)).toBe(false)
    expect(viewPageLink(unavailable)).toBeNull()
  })

  it('opens the checked page and never an unchecked one', () => {
    expect(viewPageLink(view())).toBe('/api/ontology/evidence/x/asset#page=7')
  })
})

describe('profile body', () => {
  it('omits what the reader did not state', () => {
    expect(profileBody(EMPTY_PROFILE)).toEqual({})
    expect(profileBody({ ...EMPTY_PROFILE, drawing: 'D-1', revision: 'B' })).toEqual({
      drawing: 'D-1',
      revision: 'B',
    })
  })

  it('sends the parameters a reader states and the words unknown/undetermined as written', () => {
    expect(
      profileBody({
        ...EMPTY_PROFILE,
        pressure: 'undetermined',
        temperature: '120 °C',
        material: 'unknown',
        editions: 'ISO 1402:2019, ISO 1402:2009',
      }),
    ).toEqual({
      application: {
        pressure: 'undetermined',
        temperature: '120 °C',
        material: 'unknown',
      },
      editions: ['ISO 1402:2019', 'ISO 1402:2009'],
    })
  })

  it('names the mandatory scope before evaluating', () => {
    expect(missingFields({ ...EMPTY_PROFILE }, ['notebook:a'])).toEqual(['drawing', 'revision'])
    expect(missingFields({ ...EMPTY_PROFILE, drawing: 'D', revision: 'C' }, [])).toEqual(['notebooks'])
    expect(missingFields({ ...EMPTY_PROFILE, drawing: 'D', revision: 'C' }, ['notebook:a'])).toEqual([])
  })
})
