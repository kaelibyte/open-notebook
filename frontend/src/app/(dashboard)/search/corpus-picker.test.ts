import { describe, expect, it } from 'vitest'
import { corpusLabel } from './page'

describe('corpusLabel', () => {
  it('names a corpus by its label', () => {
    expect(
      corpusLabel({
        corpusId: 'ontology_corpus:coolant-hose',
        label: 'Coolant hose',
        status: 'active',
        baselineKind: 'derived',
      }),
    ).toBe('Coolant hose')
  })

  it('falls back to the key when the corpus has no label', () => {
    // A corpus created without a label is still pickable, by the key a reader
    // can recognise; it is never blank in the list.
    expect(
      corpusLabel({
        corpusId: 'ontology_corpus:unlabelled',
        label: null,
        status: 'active',
        baselineKind: 'explicit_empty',
      }),
    ).toBe('ontology_corpus:unlabelled')
  })
})
