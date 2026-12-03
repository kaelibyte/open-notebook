'use client'

import { useQuery } from '@tanstack/react-query'
import { ontologyApi } from '@/lib/api/ontology'
import type { GraphApplicabilityView, GraphLineage, GraphProjection, GraphQuery } from '@/lib/types/ontology-graph'

/**
 * The scoped graph projection for one request (#40).
 *
 * The key carries the whole request, so a change of corpus, notebooks,
 * snapshot, mode, focus, depth or lens is a different query rather than a
 * stale answer redrawn under a new question. Nothing retries by default: an
 * unscopeable corpus is a refusal a reader acts on, not a transient failure.
 */
export function useOntologyGraph(request: GraphQuery, enabled = true) {
  return useQuery<GraphProjection>({
    queryKey: ['ontology', 'graph', request] as const,
    queryFn: () => ontologyApi.graph(request),
    enabled: enabled && Boolean(request.corpusId) && request.notebookIds.length > 0,
    retry: false,
  })
}

/**
 * One recorded matrix's rows keyed by assertion, for the graph's outcome
 * overlay. It is read, never re-evaluated, so what it paints is what was
 * decided and when.
 */
export function useOntologyGraphApplicability(
  request: { corpusId: string; notebookIds: string[]; matrixId: string | null },
  enabled = true,
) {
  return useQuery<GraphApplicabilityView>({
    queryKey: ['ontology', 'graph', 'applicability', request] as const,
    queryFn: () =>
      ontologyApi.graphApplicability({
        corpus: request.corpusId,
        notebook_ids: request.notebookIds,
        matrix_id: request.matrixId as string,
      }),
    enabled: enabled && Boolean(request.corpusId) && request.notebookIds.length > 0 && Boolean(request.matrixId),
    retry: false,
  })
}

/** A snapshot's publication chain and the diff of each consecutive step. */
export function useOntologyLineage(
  request: { corpusId: string; notebookIds: string[]; snapshotId?: string | null },
  enabled = true,
) {
  return useQuery<GraphLineage>({
    queryKey: ['ontology', 'graph', 'lineage', request] as const,
    queryFn: () => ontologyApi.graphLineage(request),
    enabled: enabled && Boolean(request.corpusId) && request.notebookIds.length > 0,
    retry: false,
  })
}
