import { useQuery } from '@tanstack/react-query'
import { ontologyApi } from '@/lib/api/ontology'

export const ONTOLOGY_CORPORA_QUERY_KEYS = {
  /** Every corpus the deployment holds, as the scope picker offers them. */
  corpora: ['ontology', 'corpora'] as const,
}

/**
 * The corpora a reader can choose to read.
 *
 * A corpus list changes when an administrator creates one, not while a reader
 * is on the page, so it is read once and kept for a minute. Every page is
 * read, so a deployment with more corpora than one page still offers all of
 * them.
 */
export function useOntologyCorpora() {
  return useQuery({
    queryKey: ONTOLOGY_CORPORA_QUERY_KEYS.corpora,
    queryFn: () => ontologyApi.everyCorpus(),
    staleTime: 60_000,
    retry: false,
  })
}
