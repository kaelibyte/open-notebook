import { beforeEach, describe, expect, it, vi } from 'vitest'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))

vi.mock('@/lib/api/client', () => ({ default: { get } }))

describe('ontologyApi.everyCorpus', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('walks the pages so no corpus is left out', async () => {
    // A deployment with more corpora than one page: the picker must offer the
    // second page too, because the editable field is gone.
    get
      .mockResolvedValueOnce({
        data: {
          corpora: [{ corpus_id: 'ontology_corpus:a', label: 'A', status: 'active', baseline_kind: 'derived' }],
          total: 2,
          has_more: true,
          next_offset: 1,
        },
      })
      .mockResolvedValueOnce({
        data: {
          corpora: [{ corpus_id: 'ontology_corpus:b', label: 'B', status: 'active', baseline_kind: 'derived' }],
          total: 2,
          has_more: false,
          next_offset: null,
        },
      })
    const { ontologyApi } = await import('@/lib/api/ontology')

    const corpora = await ontologyApi.everyCorpus()

    expect(corpora.map((item) => item.corpusId)).toEqual(['ontology_corpus:a', 'ontology_corpus:b'])
    expect(get).toHaveBeenNthCalledWith(1, '/ontology/corpora', { params: { limit: 200, offset: 0 } })
    expect(get).toHaveBeenNthCalledWith(2, '/ontology/corpora', { params: { limit: 200, offset: 1 } })
  })
})
