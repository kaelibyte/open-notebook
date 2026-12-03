import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { OntologyScopeControls } from './page'
import { ontologyApi } from '@/lib/api/ontology'

vi.mock('@/lib/api/ontology', () => ({
  ontologyApi: { corpora: vi.fn(), everyCorpus: vi.fn() },
}))

// The picker reads through the registered hook, which owns the query key.
vi.mock('@/lib/hooks/use-ontology-corpora', async () => {
  const actual = await vi.importActual<typeof import('@/lib/hooks/use-ontology-corpora')>(
    '@/lib/hooks/use-ontology-corpora',
  )
  return { ...actual }
})

vi.mock('@/components/search/NotebookScopeSelector', () => ({
  NotebookScopeSelector: () => <div data-testid="notebook-scope" />,
}))

const mockCorpora = vi.mocked(ontologyApi.everyCorpus)

// jsdom has no layout, and the select scrolls the active option into view when
// the list opens; without this stub every open throws.
Element.prototype.scrollIntoView = vi.fn()

function renderControls(onCorpusChange = vi.fn(), corpusId = '') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <OntologyScopeControls
        corpusId={corpusId}
        onCorpusChange={onCorpusChange}
        snapshot=""
        onSnapshotChange={vi.fn()}
        notebookIds={['notebook:a']}
        onNotebookIdsChange={vi.fn()}
        disabled={false}
      />
    </QueryClientProvider>,
  )
  return onCorpusChange
}

describe('OntologyScopeControls corpus picker', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('offers the corpora the deployment holds instead of asking for a key', async () => {
    mockCorpora.mockResolvedValue([
      { corpusId: 'ontology_corpus:coolant-hose', label: 'Coolant hose', status: 'active', baselineKind: 'derived' },
      { corpusId: 'ontology_corpus:unlabelled', label: null, status: 'active', baselineKind: 'explicit_empty' },
    ])
    const onCorpusChange = renderControls()

    fireEvent.click(await screen.findByRole('combobox', { name: 'requirements.scope.corpus' }))

    expect(await screen.findByRole('option', { name: /Coolant hose/ })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: /ontology_corpus:unlabelled/ })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('option', { name: /Coolant hose/ }))
    await waitFor(() => expect(onCorpusChange).toHaveBeenCalledWith('ontology_corpus:coolant-hose'))
    // A corpus is chosen from the list; the reader is never asked to type one.
    expect(screen.queryByRole('textbox', { name: /corpus/i })).not.toBeInTheDocument()
  })

  it('says there is no corpus yet and what has to happen first', async () => {
    mockCorpora.mockResolvedValue([])
    renderControls()

    expect(await screen.findByTestId('corpora-empty')).toHaveTextContent('requirements.scope.corporaEmpty')
    expect(screen.queryByRole('combobox', { name: 'requirements.scope.corpus' })).not.toBeInTheDocument()
  })

  it('reports a list it could not read, and still shows the corpus in use', async () => {
    mockCorpora.mockRejectedValue(new Error('the ontology is not enabled'))
    renderControls(vi.fn(), 'ontology_corpus:coolant-hose')

    // The failure is stated where the list would be; the corpus-required
    // warning below it is a separate message and stays.
    expect(await screen.findByText(/requirements\.scope\.corporaFailed/)).toBeInTheDocument()
    expect(screen.queryByTestId('corpora-empty')).not.toBeInTheDocument()
    // Every request still reads this corpus, so the scope keeps naming it
    // instead of going blank when the list cannot be read.
    expect(screen.getByTestId('corpus-current')).toHaveTextContent('ontology_corpus:coolant-hose')
  })

  it('offers every corpus, not just the first page', async () => {
    // The API pages a long list; the picker offers all of it, so a corpus past
    // the first page is still reachable now that the field is gone.
    mockCorpora.mockResolvedValue([
      { corpusId: 'ontology_corpus:coolant-hose', label: 'Coolant hose', status: 'active', baselineKind: 'derived' },
      { corpusId: 'ontology_corpus:page-two', label: 'Second page corpus', status: 'active', baselineKind: 'derived' },
    ])
    renderControls()

    fireEvent.click(await screen.findByRole('combobox', { name: 'requirements.scope.corpus' }))

    expect(await screen.findByRole('option', { name: /Second page corpus/ })).toBeInTheDocument()
  })

  it('keeps a scope named in the URL even when the list does not include it', async () => {
    mockCorpora.mockResolvedValue([
      { corpusId: 'ontology_corpus:coolant-hose', label: 'Coolant hose', status: 'active', baselineKind: 'derived' },
    ])
    renderControls(vi.fn(), 'ontology_corpus:from-a-link')

    fireEvent.click(await screen.findByRole('combobox', { name: 'requirements.scope.corpus' }))

    expect(await screen.findByRole('option', { name: /ontology_corpus:from-a-link/ })).toBeInTheDocument()
  })
})
