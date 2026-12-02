import { describe, expect, it } from 'vitest'
import { askAvailability } from './page'

describe('askAvailability', () => {
  it('asks through the ordinary path when an embedding model is set', () => {
    expect(askAvailability(true, false, '')).toBe(true)
    expect(askAvailability(true, true, '')).toBe(true)
  })

  it('asks the ontology without an embedding model when the corpus is named', () => {
    // Keyword and graph retrieval in ontology mode need no embedding model.
    expect(askAvailability(false, true, 'ontology_corpus:pilot')).toBe(true)
  })

  it('refuses when there is neither an embedding model nor an ontology corpus', () => {
    expect(askAvailability(false, false, 'ontology_corpus:pilot')).toBe(false)
    expect(askAvailability(false, true, '   ')).toBe(false)
  })
})
