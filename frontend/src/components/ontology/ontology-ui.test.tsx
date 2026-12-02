import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { OntologyApiError, ontologyApi } from '@/lib/api/ontology'
import { ApplicabilityMatrix, EvidenceView } from '@/lib/types/ontology'
import { RequirementsWorkspace } from '@/components/ontology/RequirementsWorkspace'
import { ReviewQueue } from '@/components/ontology/ReviewQueue'
import { EvidenceViewer } from '@/components/ontology/EvidenceViewer'
import SearchPage from '@/app/(dashboard)/search/page'

vi.mock('@/lib/config', () => ({
  getApiUrl: async () => 'http://127.0.0.1:5055',
  getConfig: async () => ({ apiUrl: 'http://127.0.0.1:5055' }),
  resetConfig: () => {},
}))

vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() },
}))

vi.mock('@/lib/api/ontology', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api/ontology')>('@/lib/api/ontology')
  return {
    ...actual,
    ontologyApi: {
      evaluate: vi.fn(),
      matrix: vi.fn(),
      matrices: vi.fn(),
      gaps: vi.fn(),
      snapshot: vi.fn(),
      preflight: vi.fn(),
      review: vi.fn(),
      evidenceView: vi.fn(),
    },
  }
})

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => '/search',
  useSearchParams: vi.fn(() => new URLSearchParams('')),
}))

vi.mock('@/components/layout/AppShell', () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}))
vi.mock('@/components/search/NotebookScopeSelector', () => ({
  NotebookScopeSelector: () => null,
}))
vi.mock('@/components/search/StreamingResponse', () => ({
  StreamingResponse: () => null,
}))
vi.mock('@/components/search/AdvancedModelsDialog', () => ({ AdvancedModelsDialog: () => null }))
vi.mock('@/components/search/SaveToNotebooksDialog', () => ({ SaveToNotebooksDialog: () => null }))
vi.mock('@/lib/hooks/use-search', () => ({
  useSearch: () => ({ isPending: false, mutate: vi.fn(), data: undefined }),
}))
vi.mock('@/lib/hooks/use-ask', () => ({
  useAsk: () => ({
    sendAsk: vi.fn(),
    isStreaming: false,
    strategy: null,
    answers: [],
    finalAnswer: null,
    error: null,
    evidence: [],
    ontology: null,
    reset: vi.fn(),
  }),
}))
vi.mock('@/lib/hooks/use-models', () => ({
  useModelDefaults: () => ({ data: { default_embedding_model: 'model:e', default_chat_model: 'model:c' }, isLoading: false }),
  useModels: () => ({ data: [], isLoading: false }),
}))
vi.mock('@/lib/hooks/use-modal-manager', () => ({ useModalManager: () => ({ openModal: vi.fn() }) }))

const mockEvaluate = vi.mocked(ontologyApi.evaluate)
const mockReview = vi.mocked(ontologyApi.review)
const mockSnapshot = vi.mocked(ontologyApi.snapshot)
const mockGaps = vi.mocked(ontologyApi.gaps)
const mockEvidenceView = vi.mocked(ontologyApi.evidenceView)

function matrix(rows: ApplicabilityMatrix['rows']): ApplicabilityMatrix {
  return {
    format: 'racn-applicability-matrix/1',
    matrix_id: 'ontology_applicability_matrix:abc',
    corpus_id: 'ontology_corpus:coolant-hose',
    snapshot_id: 'ontology_snapshot:published-1',
    scope: ['notebook:a'],
    scope_sha256: 's',
    profile: { drawing: 'D-4711', revision: 'C' },
    profile_sha256: 'p',
    result_sha256: 'r',
    snapshot_review: { review_version: 2, review_state: 'approved', published_at: null },
    session: {},
    outcome_counts: { Applies: 1, Conditional: 1, Excluded: 1, Undetermined: 1 },
    rows,
    evidence_registry: [],
    editions: [],
    gaps: [],
    conflicts: [],
  }
}

function row(outcome: ApplicabilityMatrix['rows'][number]['outcome'], evidence = `e-${outcome}`) {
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
    triggers: outcome === 'Conditional' ? [{ detail: 'once the pressure range is fixed' }] : [],
    acceptance: {
      acceptance_method: 'burst test',
      method_edition: 'ISO 1402:2019',
      comparator: { kind: 'max', raw: 'shall not exceed' },
      criteria: { raw: '4 bar' },
    },
    editions: [],
    evidence: [{ evidence_key: `ontology_evidence:${evidence}`, locator: { page: 7 } }],
    citations: [],
    locators: [{ page: 7, clause: '4.3' }],
  }
}

const FOUR = matrix([row('Applies'), row('Conditional'), row('Excluded'), row('Undetermined')])

const evidence: EvidenceView = {
  format: 'racn-evidence-view/1',
  evidence_id: 'ontology_evidence:e-Applies',
  citation: '[ontology_evidence:e-Applies]',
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
    url: '/api/ontology/evidence/e-Applies/asset',
    derivative_url: null,
  },
  locator: { page: 7, clause: '4.3' },
  target: {
    kind: 'clause',
    page: 7,
    bbox: [10, 20, 60, 40],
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
    url: '/api/ontology/evidence/e-Applies/asset',
    page: 7,
    page_count: 20,
    page_link: '/api/ontology/evidence/e-Applies/asset#page=7',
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
}

function withClient(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

beforeEach(() => {
  vi.clearAllMocks()
  mockGaps.mockResolvedValue({
    corpus_id: 'ontology_corpus:coolant-hose',
    scope_sha256: 's',
    status: 'open',
    limit: 50,
    offset: 0,
    total: 0,
    has_more: false,
    next_offset: null,
    gaps: [],
  })
  vi.mocked(ontologyApi.matrices).mockResolvedValue({
    corpus_id: 'ontology_corpus:coolant-hose',
    snapshot_id: null,
    total: 0,
    matrices: [],
  })
})

describe('Requirements mode is off by default', () => {
  it('renders the unchanged Ask and Search page without the requirements tab', () => {
    withClient(<SearchPage />)

    expect(screen.getByText('searchPage.askBeta')).toBeInTheDocument()
    expect(screen.getByText('searchPage.search')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'requirements.tab' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('requirements.enable')).not.toBeChecked()
  })

  it('turns requirements mode on from the page control', () => {
    withClient(<SearchPage />)

    fireEvent.click(screen.getByLabelText('requirements.enable'))

    expect(screen.getByRole('tab', { name: 'requirements.tab' })).toBeInTheDocument()
  })
})

describe('RequirementsWorkspace', () => {
  it('requires a notebook scope before it can evaluate anything (mandatory scope)', () => {
    withClient(<RequirementsWorkspace corpusId="ontology_corpus:coolant-hose" notebookIds={[]} />)

    expect(screen.getByRole('alert')).toHaveTextContent('requirements.mandatoryScope')
    expect(screen.getByRole('button', { name: 'requirements.evaluate' })).toBeDisabled()
    expect(mockEvaluate).not.toHaveBeenCalled()
  })

  it('evaluates the snapshot the scope names, not silently the active one', async () => {
    mockEvaluate.mockResolvedValue({
      matrix_id: FOUR.matrix_id,
      corpus_id: FOUR.corpus_id,
      snapshot_id: FOUR.snapshot_id,
      profile_sha256: 'p',
      scope_sha256: 's',
      result_sha256: 'r',
      matrix: FOUR,
    })
    withClient(
      <RequirementsWorkspace
        corpusId="ontology_corpus:coolant-hose"
        notebookIds={['notebook:a']}
        snapshotId="ontology_snapshot:3ed0c95ab41f"
      />,
    )

    fireEvent.change(screen.getByLabelText(/requirements\.profile\.drawing/), { target: { value: 'D-4711' } })
    fireEvent.change(screen.getByLabelText(/requirements\.profile\.revision/), { target: { value: 'C' } })
    fireEvent.click(screen.getByRole('button', { name: 'requirements.evaluate' }))

    await waitFor(() =>
      expect(mockEvaluate).toHaveBeenCalledWith(
        expect.objectContaining({ snapshot_id: 'ontology_snapshot:3ed0c95ab41f' }),
      ),
    )
  })

  it('requires the drawing and its revision', () => {
    withClient(<RequirementsWorkspace corpusId="ontology_corpus:coolant-hose" notebookIds={['notebook:a']} />)

    expect(screen.getByRole('button', { name: 'requirements.evaluate' })).toBeDisabled()
  })

  it('shows all four result states and filters the matrix by one', async () => {
    mockEvaluate.mockResolvedValue({
      matrix_id: FOUR.matrix_id,
      corpus_id: FOUR.corpus_id,
      snapshot_id: FOUR.snapshot_id,
      profile_sha256: 'p',
      scope_sha256: 's',
      result_sha256: 'r',
      matrix: FOUR,
    })
    withClient(<RequirementsWorkspace corpusId="ontology_corpus:coolant-hose" notebookIds={['notebook:a']} />)

    fireEvent.change(screen.getByLabelText(/requirements\.profile\.drawing/), { target: { value: 'D-4711' } })
    fireEvent.change(screen.getByLabelText(/requirements\.profile\.revision/), { target: { value: 'C' } })
    fireEvent.click(screen.getByRole('button', { name: 'requirements.evaluate' }))

    await screen.findByText('Applies requirement')
    for (const outcome of ['Applies', 'Conditional', 'Excluded', 'Undetermined']) {
      expect(screen.getAllByText(`requirements.outcomes.${outcome}`).length).toBeGreaterThan(0)
    }
    expect(mockEvaluate).toHaveBeenCalledWith({
      corpus: 'ontology_corpus:coolant-hose',
      notebook_ids: ['notebook:a'],
      profile: { drawing: 'D-4711', revision: 'C' },
    })

    const excluded = screen
      .getAllByRole('button')
      .find((chip) => chip.textContent === 'requirements.outcomes.Excluded 1')
    expect(excluded).toBeDefined()
    fireEvent.click(excluded as HTMLElement)
    expect(screen.getByText('Excluded requirement')).toBeInTheDocument()
    expect(screen.queryByText('Applies requirement')).not.toBeInTheDocument()

    // "All" is the outcome chip with the total (`requirements.matrix.all`).
    const chips = screen.getAllByRole('button', { pressed: false })
    const all = chips.find((chip) => chip.textContent?.startsWith('requirements.matrix.all'))
    expect(all).toBeDefined()
    fireEvent.click(all as HTMLElement)
    expect(screen.getByText('Applies requirement')).toBeInTheDocument()
  })

  it('states which edition reviewed the matrix', async () => {
    mockEvaluate.mockResolvedValue({
      matrix_id: FOUR.matrix_id,
      corpus_id: FOUR.corpus_id,
      snapshot_id: FOUR.snapshot_id,
      profile_sha256: 'p',
      scope_sha256: 's',
      result_sha256: 'r',
      matrix: FOUR,
    })
    withClient(<RequirementsWorkspace corpusId="ontology_corpus:coolant-hose" notebookIds={['notebook:a']} />)
    fireEvent.change(screen.getByLabelText(/requirements\.profile\.drawing/), { target: { value: 'D-4711' } })
    fireEvent.change(screen.getByLabelText(/requirements\.profile\.revision/), { target: { value: 'C' } })
    fireEvent.click(screen.getByRole('button', { name: 'requirements.evaluate' }))

    const state = await screen.findByTestId('matrix-review-state')
    // The review version, which is the edition of the corpus a row governs under.
    expect(state.textContent).toContain('requirements.matrix.reviewVersion')
    expect(state.textContent).toContain('requirements.reviewStates.approved')
  })

  it('shows why a matrix can no longer be opened', async () => {
    vi.mocked(ontologyApi.matrix).mockRejectedValue(
      new OntologyApiError(400, 'the matrix is no longer readable in this scope'),
    )
    withClient(
      <RequirementsWorkspace
        corpusId="ontology_corpus:coolant-hose"
        notebookIds={['notebook:a']}
        initialMatrixId="ontology_applicability_matrix:gone"
      />,
    )

    expect(await screen.findByText('requirements.matrixUnreadable')).toBeInTheDocument()
  })

  it('opens a row’s evidence at the matrix’s own scope', async () => {
    mockEvaluate.mockResolvedValue({
      matrix_id: FOUR.matrix_id,
      corpus_id: FOUR.corpus_id,
      snapshot_id: FOUR.snapshot_id,
      profile_sha256: 'p',
      scope_sha256: 's',
      result_sha256: 'r',
      matrix: matrix([row('Applies', 'hit')]),
    })
    mockEvidenceView.mockResolvedValue({ ...evidence, evidence_id: 'ontology_evidence:hit' })
    withClient(<RequirementsWorkspace corpusId="ontology_corpus:coolant-hose" notebookIds={['notebook:a']} />)
    fireEvent.change(screen.getByLabelText(/requirements\.profile\.drawing/), { target: { value: 'D-4711' } })
    fireEvent.change(screen.getByLabelText(/requirements\.profile\.revision/), { target: { value: 'C' } })
    fireEvent.click(screen.getByRole('button', { name: 'requirements.evaluate' }))
    await screen.findByText('Applies requirement')

    fireEvent.click(screen.getByRole('button', { name: 'requirements.row.showDetails' }))
    fireEvent.click(screen.getByRole('button', { name: /ontology_evidence:hit/ }))

    await waitFor(() =>
      expect(mockEvidenceView).toHaveBeenCalledWith('ontology_evidence:hit', {
        corpusId: 'ontology_corpus:coolant-hose',
        notebookIds: ['notebook:a'],
        snapshotId: 'ontology_snapshot:published-1',
      }),
    )
  })
})

describe('EvidenceViewer', () => {
  it('opens the exact page and offers the recorded area', async () => {
    mockEvidenceView.mockResolvedValue(evidence)
    withClient(
      <EvidenceViewer
        evidenceId="ontology_evidence:e-Applies"
        scope={{ corpusId: 'ontology_corpus:coolant-hose', notebookIds: ['notebook:a'] }}
        open
        onOpenChange={() => {}}
      />,
    )

    await waitFor(() => expect(mockEvidenceView).toHaveBeenCalled())
    const frame = await screen.findByTitle(/requirements\.viewer\.frameTitle/)
    // The frame is a plain navigation, so it opens the API's own URL for the
    // file (the deployment has no password in the test session) at the checked page.
    await waitFor(() =>
      expect(frame).toHaveAttribute('src', 'http://127.0.0.1:5055/api/ontology/evidence/e-Applies/asset#page=7'),
    )
    expect(screen.getByText('requirements.viewer.openPage')).toHaveAttribute(
      'href',
      'http://127.0.0.1:5055/api/ontology/evidence/e-Applies/asset#page=7',
    )
    expect(screen.getByText('4.3')).toBeInTheDocument()
    // The recorded box is page coordinates: it is stated, never drawn as if it
    // were a share of the page.
    expect(screen.getByTestId('evidence-bbox')).toHaveTextContent('requirements.viewer.recordedArea')
  })

  it('states that a source deleted since the answer is gone', async () => {
    mockEvidenceView.mockRejectedValue(
      new OntologyApiError(404, 'evidence ontology_evidence:x is no longer available: its source is outside the live scope'),
    )
    withClient(
      <EvidenceViewer
        evidenceId="ontology_evidence:x"
        scope={{ corpusId: 'ontology_corpus:coolant-hose', notebookIds: ['notebook:a'] }}
        open
        onOpenChange={() => {}}
      />,
    )

    expect(await screen.findByText('requirements.viewer.unavailable')).toBeInTheDocument()
    expect(screen.getByText(/its source is outside the live scope/)).toBeInTheDocument()
  })

  it('reports a citation whose file changed instead of showing another file', async () => {
    mockEvidenceView.mockResolvedValue({
      ...evidence,
      live: false,
      asset: { ...evidence.asset, available: false, url: null },
      render: {
        ...evidence.render,
        mode: 'unavailable',
        url: null,
        page_link: null,
        unavailable_reason: 'the file changed since the evidence was read',
      },
    })
    withClient(
      <EvidenceViewer
        evidenceId="ontology_evidence:e-Applies"
        scope={{ corpusId: 'ontology_corpus:coolant-hose', notebookIds: ['notebook:a'] }}
        open
        onOpenChange={() => {}}
      />,
    )

    expect(await screen.findByText('requirements.viewer.fileUnavailable')).toBeInTheDocument()
    expect(screen.getByText('requirements.reasons.the file changed since the evidence was read')).toBeInTheDocument()
    expect(screen.queryByTitle('requirements.viewer.frameTitle')).not.toBeInTheDocument()
  })
})

describe('ReviewQueue', () => {
  const snapshot = {
    snapshot_id: 'ontology_snapshot:staged-1',
    corpus_id: 'ontology_corpus:coolant-hose',
    status: 'staged',
    review_state: 'pending',
    review_version: 3,
    current_review_id: null,
    published_review_id: null,
    export_digests: {},
    staged_item_count: 12,
    published_at: null,
  }

  it('states that the operator credential is not available, and cannot decide', async () => {
    mockSnapshot.mockResolvedValue(snapshot)
    withClient(
      <ReviewQueue corpusId="ontology_corpus:coolant-hose" notebookIds={['notebook:a']} snapshotId="ontology_snapshot:staged-1" />,
    )

    await waitFor(() => expect(screen.getByText('3')).toBeInTheDocument())
    expect(screen.getByRole('note')).toHaveTextContent('requirements.queue.operatorRequired')
    expect(screen.getByRole('button', { name: 'requirements.queue.approve' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'requirements.queue.reject' })).toBeDisabled()
    expect(mockReview).not.toHaveBeenCalled()
  })

  it('reports a moved review version with the state it now sees', async () => {
    // A reviewer who may not decide (no operator credential) still has to be
    // able to see that someone else already moved the version: that comes from
    // the queue's state, not from a decision it could not make.
    const moved = { ...snapshot, review_version: 4, review_state: 'approved' }
    mockSnapshot.mockResolvedValue(moved)
    withClient(
      <ReviewQueue corpusId="ontology_corpus:coolant-hose" notebookIds={['notebook:a']} snapshotId="ontology_snapshot:staged-1" />,
    )

    await waitFor(() => expect(screen.getByText('4')).toBeInTheDocument())
    expect(screen.getByText('requirements.reviewStates.approved')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'requirements.queue.approve' })).toBeDisabled()
  })

  it('shows the open-input queue before a decision', async () => {
    mockSnapshot.mockResolvedValue(snapshot)
    mockGaps.mockResolvedValue({
      corpus_id: 'ontology_corpus:coolant-hose',
      scope_sha256: 's',
      status: 'open',
      limit: 50,
      offset: 0,
      total: 1,
      has_more: false,
      next_offset: null,
      gaps: [
        {
          gap_key: 'ontology_gap:x',
          kind: 'reference_missing',
          statement: 'ISO 1402:2009 is cited and not held',
          status: 'open',
        },
      ],
    })
    withClient(
      <ReviewQueue corpusId="ontology_corpus:coolant-hose" notebookIds={['notebook:a']} snapshotId="ontology_snapshot:staged-1" />,
    )

    expect(await screen.findByText('ISO 1402:2009 is cited and not held')).toBeInTheDocument()
  })
})
