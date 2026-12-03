import { AxiosError } from 'axios'
import apiClient from './client'
import { getApiUrl } from '@/lib/config'
import {
  ApplicabilityEvaluation,
  EvidenceScopeQuery,
  EvidenceView,
  GapList,
  MatrixList,
  OntologyCorpus,
  OntologyCorpusPage,
  OntologyScope,
  ReviewDecision,
  ReviewGap,
  ReviewPreflight,
  SnapshotState,
  StaleReview,
} from '@/lib/types/ontology'
import type {
  GraphApplicabilityView,
  GraphLineage,
  GraphProjection,
  GraphQuery,
} from '@/lib/types/ontology-graph'

/**
 * A remote failure carries the API's own wording. Ontology refusals are
 * typed: a `409` names what moved, a `404` what is no longer there, and a
 * `409` from a review is a stale review the queue must show as such. Every
 * caller needs that detail, not a generic network message.
 */
export class OntologyApiError extends Error {
  readonly status: number
  readonly kind?: string
  readonly body?: Record<string, unknown>

  constructor(status: number, message: string, kind?: string, body?: Record<string, unknown>) {
    super(message)
    this.name = 'OntologyApiError'
    this.status = status
    this.kind = kind
    this.body = body
  }

  /** The review version moved under the reader; reload before deciding. */
  get staleReview(): boolean {
    return this.status === 409 && this.kind === 'review_stale'
  }
}

function toOntologyError(error: unknown): OntologyApiError {
  if (error instanceof AxiosError) {
    const status = error.response?.status ?? 0
    const payload = error.response?.data
    const body = payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : undefined
    const detail =
      typeof body?.detail === 'string' ? body.detail : error.message || 'The request failed'
    return new OntologyApiError(status, detail, typeof body?.kind === 'string' ? body.kind : undefined, body)
  }
  return new OntologyApiError(0, error instanceof Error ? error.message : 'The request failed')
}

/**
 * An API path as an absolute URL, so the browser's own PDF viewer opens it.
 *
 * The path already names the viewer's route and its scope. It carries no
 * credential: the reader's session stays in the request header the API client
 * sends, and nothing puts a reusable password in a URL, a log or a history
 * entry.
 */
export async function apiFileUrl(path: string): Promise<string> {
  const apiUrl = await getApiUrl()
  return apiUrl ? `${apiUrl.replace(/\/$/, '')}${path}` : path
}

/** The notebook scope is sent as the API's comma-separated string. */
export function scopeParams(scope: EvidenceScopeQuery): Record<string, string> {
  const params: Record<string, string> = {
    corpus: scope.corpusId,
    notebook_ids: scope.notebookIds.join(','),
  }
  if (scope.snapshotId) params.snapshot_id = scope.snapshotId
  return params
}

export const ontologyApi = {
  /** Record one application profile's matrix against the corpus' active snapshot. */
  evaluate: async (body: {
    corpus: string
    notebook_ids: string[]
    profile: Record<string, unknown>
    session?: { reviewed_by?: string; note?: string }
    snapshot_id?: string
    compare?: string[][]
  }): Promise<ApplicabilityEvaluation> => {
    try {
      const response = await apiClient.post<ApplicabilityEvaluation>('/ontology/applicability', body)
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /** One recorded matrix, while its snapshot is active and its evidence resolves. */
  matrix: async (matrixId: string, scope: OntologyScope): Promise<{ matrix_id: string } & Record<string, unknown>> => {
    try {
      const response = await apiClient.get(`/ontology/applicability/${encodeURIComponent(matrixId)}`, {
        params: {
          corpus: scope.corpusId,
          notebook_ids: scope.notebookIds.join(','),
        },
      })
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /** The corpus' recorded matrices the reader's notebooks may see, newest first. */
  matrices: async (scope: OntologyScope): Promise<MatrixList> => {
    try {
      const response = await apiClient.get<MatrixList>('/ontology/applicability', {
        params: {
          corpus: scope.corpusId,
          notebook_ids: scope.notebookIds.join(','),
        },
      })
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /** The unresolved-inputs queue, one page at a time. */
  gaps: async (scope: OntologyScope, status?: string, limit = 100, offset = 0): Promise<GapList> => {
    try {
      const response = await apiClient.get<GapList>('/ontology/gaps', {
        params: {
          corpus: scope.corpusId,
          notebook_ids: scope.notebookIds.join(','),
          ...(status ? { status } : {}),
          limit,
          offset,
        },
      })
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /**
   * The corpora this deployment holds, so a reader can pick one by name.
   * Listing is a read of corpus keys and labels, not evidence: it needs no
   * notebook scope.
   */
  corpora: async (limit = 100, offset = 0): Promise<OntologyCorpusPage> => {
    try {
      const response = await apiClient.get<{
        corpora: Array<{
          corpus_id: string
          label: string | null
          status: string
          baseline_kind: string
        }>
        total: number
        has_more: boolean
        next_offset: number | null
      }>('/ontology/corpora', { params: { limit, offset } })
      return {
        corpora: (response.data.corpora ?? []).map((item) => ({
          corpusId: item.corpus_id,
          label: item.label,
          status: item.status,
          baselineKind: item.baseline_kind,
        })),
        total: response.data.total ?? 0,
        hasMore: Boolean(response.data.has_more),
        nextOffset: response.data.next_offset ?? null,
      }
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /**
   * Every corpus, page by page. The picker offers the whole list, so a
   * deployment with more corpora than one page never hides one from a reader.
   */
  everyCorpus: async (): Promise<OntologyCorpus[]> => {
    const all: OntologyCorpus[] = []
    let offset = 0
    for (let page = 0; page < 50; page += 1) {
      const result = await ontologyApi.corpora(200, offset)
      all.push(...result.corpora)
      if (!result.hasMore || result.nextOffset === null) break
      offset = result.nextOffset
    }
    return all
  },

  /** One snapshot's review and publication state. */
  snapshot: async (snapshotId: string, scope: OntologyScope): Promise<SnapshotState> => {
    try {
      const response = await apiClient.get<SnapshotState>(
        `/ontology/snapshots/${encodeURIComponent(snapshotId)}`,
        { params: { notebook_ids: scope.notebookIds.join(',') } },
      )
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /**
   * Whether this snapshot may be reviewed now. A moved review version is a
   * `409` the queue shows as a stale review, with the newer state when the
   * snapshot can still be read.
   */
  preflight: async (params: {
    snapshot_id: string
    notebook_ids: string[]
    expected_version?: number
  }): Promise<ReviewPreflight | StaleReview> => {
    try {
      const response = await apiClient.post<ReviewPreflight>('/ontology/reviews/preflight', params)
      return response.data
    } catch (error) {
      const failure = toOntologyError(error)
      if (!failure.staleReview) throw failure
      return { kind: 'review_stale', detail: failure.message }
    }
  },

  /** Approve or reject a staged snapshot, with the version the reviewer read. */
  review: async (params: {
    snapshot_id: string
    notebook_ids: string[]
    decision: 'approve' | 'reject'
    rationale?: string
    expected_version?: number
    acknowledgement?: Record<string, unknown> | null
    evidence?: Array<Record<string, unknown>>
  }): Promise<ReviewDecision> => {
    try {
      const response = await apiClient.post<ReviewDecision>('/ontology/reviews', params)
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /**
   * The corpus as one scoped projection: its statements, references and
   * schema, with the provenance of every node and edge.
   *
   * The request names the corpus and the notebooks, as every ontology read
   * does; a notebook the caller does not reach contributes nothing, and the
   * server refuses an unscopeable corpus instead of answering an empty graph.
   */
  graph: async (request: GraphQuery): Promise<GraphProjection> => {
    try {
      const response = await apiClient.get<GraphProjection>('/ontology/graph', {
        params: {
          corpus: request.corpusId,
          notebook_ids: request.notebookIds.join(','),
          ...(request.snapshotId ? { snapshot_id: request.snapshotId } : {}),
          ...(request.mode ? { mode: request.mode } : {}),
          ...(request.focus ? { focus: request.focus } : {}),
          ...(request.depth ? { depth: request.depth } : {}),
          ...(request.query && request.query.trim() ? { query: request.query.trim() } : {}),
        },
      })
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /** One recorded matrix's rows keyed by assertion, for the graph's overlay. */
  graphApplicability: async (params: {
    corpus: string
    notebook_ids: string[]
    matrix_id: string
  }): Promise<GraphApplicabilityView> => {
    try {
      const response = await apiClient.post<GraphApplicabilityView>(
        '/ontology/graph/applicability',
        params,
      )
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /** A snapshot's publication chain, with a diff per consecutive snapshot. */
  graphLineage: async (request: Omit<GraphQuery, 'mode' | 'focus' | 'depth' | 'query'>): Promise<GraphLineage> => {
    try {
      const response = await apiClient.get<GraphLineage>('/ontology/graph/lineage', {
        params: {
          corpus: request.corpusId,
          notebook_ids: request.notebookIds.join(','),
          ...(request.snapshotId ? { snapshot_id: request.snapshotId } : {}),
        },
      })
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },

  /** One citation's exact evidence: locator, record and how to open it. */
  evidenceView: async (evidenceId: string, scope: EvidenceScopeQuery): Promise<EvidenceView> => {
    try {
      const response = await apiClient.get<EvidenceView>(
        `/ontology/evidence/${encodeURIComponent(evidenceId)}/view`,
        { params: scopeParams(scope) },
      )
      return response.data
    } catch (error) {
      throw toOntologyError(error)
    }
  },
}

/** The queue's gap list, narrowed to the open items a review must answer. */
export function openGaps(list: GapList | undefined): ReviewGap[] {
  return (list?.gaps ?? []).filter((gap) => gap.status === 'open')
}

/** The page size a gap list is read with (the API accepts at most 200). */
export const GAP_PAGE_SIZE = 200
