import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { OntologyApiError, ontologyApi } from '@/lib/api/ontology'
import type { GraphProjection } from '@/lib/types/ontology-graph'
import {
  DEFAULT_GRAPH_PARAMS,
  graphAvailable,
  modeFromParam,
  OntologyGraphWorkbench,
  viewName,
} from '@/components/ontology/graph/OntologyGraphWorkbench'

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
      graph: vi.fn(),
      graphApplicability: vi.fn(),
      graphLineage: vi.fn(),
    },
  }
})

const mockGraph = vi.mocked(ontologyApi.graph)
const mockMatrices = vi.mocked(ontologyApi.matrices)

function node(id: string, kind: GraphProjection['nodes'][number]['kind'], label: string, extra: Partial<GraphProjection['nodes'][number]> = {}) {
  return {
    id,
    kind,
    label,
    detail: {},
    degree: 2,
    candidate: false,
    review_state: 'approved',
    editions: [],
    superseded: false,
    ref: {},
    ...extra,
  }
}

function graphFixture(overrides: Partial<GraphProjection> = {}): GraphProjection {
  return {
    format: 'racn-graph/1',
    corpus_id: 'ontology_corpus:hose',
    snapshot_id: 'ontology_snapshot:s1',
    snapshot_status: 'published',
    scope: { notebooks: ['notebook:a'], sources: 1, assets: 1, binding_generation: 3 },
    mode: 'all',
    focus: null,
    depth: null,
    query: null,
    matched: 0,
    nodes: [
      node('ontology_edition:iso', 'specification', 'ISO 1402:2019'),
      node('ontology_assertion:r1', 'requirement', 'Hose shall withstand 150 °C'),
      node('urn:racn:method:burst', 'method', 'burst-test'),
    ],
    edges: [
      {
        id: 'hasRequirement:ontology_edition:iso->ontology_assertion:r1',
        from: 'ontology_edition:iso',
        to: 'ontology_assertion:r1',
        rel: 'hasRequirement',
        label: 'Has requirement',
        group: 'evidence',
        candidate: false,
        review_state: 'approved',
        superseded: false,
        editions: [],
        evidence: ['ontology_evidence:e1'],
        locators: [{ page: 4, clause: '6.3' }],
        statement: null,
      },
      {
        id: 'verifiedBy:ontology_assertion:r1->urn:racn:method:burst',
        from: 'ontology_assertion:r1',
        to: 'urn:racn:method:burst',
        rel: 'verifiedBy',
        label: 'Verified by',
        group: 'evidence',
        candidate: false,
        review_state: 'approved',
        superseded: false,
        editions: [],
        evidence: [],
        locators: [],
        statement: null,
      },
    ],
    relations: { hasRequirement: { label: 'Has requirement', group: 'evidence' } },
    groups: ['evidence', 'statement'],
    class_hierarchy: { roots: [], orphans: [], max_depth: 0, multi_parent: [] },
    counts: { specification: 1, requirement: 1, method: 1 },
    truncated: false,
    truncation: null,
    limits: { nodes: 1200, depth: 2 },
    diagnostics: { excluded_axioms: 0 },
    ...overrides,
  }
}

function withClient(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

beforeEach(() => {
  vi.clearAllMocks()
  mockMatrices.mockResolvedValue({ corpus_id: 'ontology_corpus:hose', snapshot_id: null, total: 0, matrices: [] })
})

describe('graph guards', () => {
  it('is reachable only with the ontology flag on and a corpus named', () => {
    expect(graphAvailable(false, 'ontology_corpus:hose')).toBe(false)
    expect(graphAvailable(true, '')).toBe(false)
    expect(graphAvailable(true, 'ontology_corpus:hose')).toBe(true)
  })

  it('reads a mode from the URL and falls back to everything', () => {
    expect(modeFromParam('schema')).toBe('schema')
    expect(modeFromParam('nonsense')).toBe('all')
    expect(modeFromParam(null)).toBe('all')
  })

  it('names the arrangement each view is drawn with', () => {
    expect(viewName(undefined, null)).toBe('overview')
    expect(viewName(graphFixture({ mode: 'schema' }), null)).toBe('schema')
    expect(viewName(graphFixture(), 'ontology_assertion:r1')).toBe('focus')
  })
})

describe('OntologyGraphWorkbench', () => {
  it('asks for a corpus before anything else', () => {
    withClient(
      <OntologyGraphWorkbench corpusId="" notebookIds={[]} params={DEFAULT_GRAPH_PARAMS} onParamsChange={vi.fn()} />,
    )

    expect(screen.getByText('graph.noCorpus')).toBeInTheDocument()
    expect(mockGraph).not.toHaveBeenCalled()
  })

  it('refuses to read with no notebook selected', () => {
    withClient(
      <OntologyGraphWorkbench corpusId="ontology_corpus:hose" notebookIds={[]} params={DEFAULT_GRAPH_PARAMS} onParamsChange={vi.fn()} />,
    )

    expect(screen.getByRole('alert')).toHaveTextContent('graph.mandatoryScope')
    expect(mockGraph).not.toHaveBeenCalled()
  })

  it('reads the graph under the corpus, notebooks and snapshot it was given', async () => {
    mockGraph.mockResolvedValue(graphFixture())

    withClient(
      <OntologyGraphWorkbench
        corpusId="ontology_corpus:hose"
        notebookIds={['notebook:a']}
        snapshotId="ontology_snapshot:s1"
        params={DEFAULT_GRAPH_PARAMS}
        onParamsChange={vi.fn()}
      />,
    )

    await waitFor(() => expect(screen.getByText('ISO 1402:2019')).toBeInTheDocument())
    expect(mockGraph).toHaveBeenCalledWith({
      corpusId: 'ontology_corpus:hose',
      notebookIds: ['notebook:a'],
      snapshotId: 'ontology_snapshot:s1',
      mode: 'all',
      focus: null,
      depth: 1,
      query: '',
    })
  })

  it('says what a capped view left out', async () => {
    mockGraph.mockResolvedValue(
      graphFixture({
        truncated: true,
        truncation: { reason: 'node_limit', focus: null, kept_degree: 3, dropped_nodes: 12, by_kind: { requirement: 10, method: 2 } },
      }),
    )

    withClient(
      <OntologyGraphWorkbench corpusId="ontology_corpus:hose" notebookIds={['notebook:a']} params={DEFAULT_GRAPH_PARAMS} onParamsChange={vi.fn()} />,
    )

    await waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent('graph.truncatedDetail'),
    )
  })

  it('says so when a search matched nothing', async () => {
    mockGraph.mockResolvedValue(graphFixture({ query: 'nothing', matched: 0, nodes: [], edges: [], counts: {} }))

    withClient(
      <OntologyGraphWorkbench
        corpusId="ontology_corpus:hose"
        notebookIds={['notebook:a']}
        params={{ ...DEFAULT_GRAPH_PARAMS, query: 'nothing' }}
        onParamsChange={vi.fn()}
      />,
    )

    await waitFor(() => expect(screen.getByText('graph.emptyLens')).toBeInTheDocument())
  })

  it('shows an honest empty schema rather than a blank drawing', async () => {
    mockGraph.mockResolvedValue(
      graphFixture({ mode: 'schema', nodes: [], edges: [], counts: {}, groups: ['schema'] }),
    )

    withClient(
      <OntologyGraphWorkbench
        corpusId="ontology_corpus:hose"
        notebookIds={['notebook:a']}
        params={{ ...DEFAULT_GRAPH_PARAMS, mode: 'schema' }}
        onParamsChange={vi.fn()}
      />,
    )

    await waitFor(() => expect(screen.getByText('graph.emptySchema')).toBeInTheDocument())
  })

  it('reports a refusal with the API’s own wording', async () => {
    mockGraph.mockRejectedValue(
      new OntologyApiError(400, 'none of the selected notebooks reaches a live ontology binding'),
    )

    withClient(
      <OntologyGraphWorkbench corpusId="ontology_corpus:hose" notebookIds={['notebook:a']} params={DEFAULT_GRAPH_PARAMS} onParamsChange={vi.fn()} />,
    )

    await waitFor(() =>
      expect(screen.getByText('none of the selected notebooks reaches a live ontology binding')).toBeInTheDocument(),
    )
  })

  it('moves between nodes with the arrow keys, focuses with Enter and announces it', async () => {
    mockGraph.mockResolvedValue(graphFixture())
    const onParamsChange = vi.fn()

    withClient(
      <OntologyGraphWorkbench
        corpusId="ontology_corpus:hose"
        notebookIds={['notebook:a']}
        params={DEFAULT_GRAPH_PARAMS}
        onParamsChange={onParamsChange}
      />,
    )

    await waitFor(() => expect(screen.getByText('ISO 1402:2019')).toBeInTheDocument())
    const canvas = screen.getByRole('group', { name: /graph.canvasLabel/ })

    fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    const buttons = screen.getAllByRole('button', { pressed: true })
    expect(buttons.length).toBeGreaterThan(0)
    const focused = buttons[buttons.length - 1]

    fireEvent.keyDown(canvas, { key: 'Enter' })

    expect(onParamsChange).toHaveBeenCalledWith({ ...DEFAULT_GRAPH_PARAMS, focus: focused.getAttribute('data-node') })
  })

  it('clears the focus with Escape', async () => {
    mockGraph.mockResolvedValue(graphFixture())
    const onParamsChange = vi.fn()

    withClient(
      <OntologyGraphWorkbench
        corpusId="ontology_corpus:hose"
        notebookIds={['notebook:a']}
        params={{ ...DEFAULT_GRAPH_PARAMS, focus: 'ontology_assertion:r1' }}
        onParamsChange={onParamsChange}
      />,
    )

    await waitFor(() => expect(screen.getByText('ISO 1402:2019')).toBeInTheDocument())
    fireEvent.keyDown(screen.getByRole('group', { name: /graph.canvasLabel/ }), { key: 'Escape' })

    expect(onParamsChange).toHaveBeenCalledWith({ ...DEFAULT_GRAPH_PARAMS, focus: null })
  })
})
