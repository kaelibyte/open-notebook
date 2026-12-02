// Search types
export interface SearchRequest {
  query: string
  type: 'text' | 'vector'
  limit: number
  search_sources: boolean
  search_notes: boolean
  minimum_score: number
  /** Restrict results to these notebooks; omit or empty for the whole knowledge base (#574, #87). */
  notebook_ids?: string[]
  /** Ask the engineering ontology instead of the knowledge base (#23, #24). */
  retrieval_mode?: 'ontology'
  /** The ontology corpus; mandatory in ontology mode. */
  corpus_id?: string
  /** Pin a snapshot; it must be the corpus' active published one. */
  snapshot_id?: string
  /** Embedding discovery over scoped evidence; needs a usable embedding model. */
  vector_discovery?: boolean
}

export interface SearchResult {
  id: string
  title: string
  parent_id: string
  final_score: number
  matches?: string[]
  relevance?: number
  similarity?: number
  score?: number
  type?: string
  source_type?: string
  created: string
  updated: string
}

export interface SearchResponse {
  results: SearchResult[]
  total_count: number
  search_type: string
}

// Ask types
export interface AskRequest {
  question: string
  strategy_model: string
  answer_model: string
  final_answer_model: string
  /** Restrict every search of the strategy to these notebooks; omit or empty for all (#574, #87). */
  notebook_ids?: string[]
  /** Answer from the engineering ontology's published snapshot (#23, #24). */
  retrieval_mode?: 'ontology'
  /** The ontology corpus; mandatory in ontology mode. */
  corpus_id?: string
  /** Pin a snapshot; it must be the corpus' active published one. */
  snapshot_id?: string
  /**
   * Embedding discovery over scoped evidence. The Ask route names this
   * `vector`; `vector_discovery` is the Search route's name for the same
   * option (`POST /search`), so both are declared and each route reads its own.
   */
  vector?: boolean
  /** Search route only: embedding discovery over scoped evidence. */
  vector_discovery?: boolean
  /** How many evidence records the request reads. */
  limit?: number
}

export interface AskResponse {
  answer: string
  question: string
}

// SSE Streaming types
export interface StrategyData {
  reasoning: string
  searches: Array<{
    term: string
    instructions: string
  }>
}

export interface AskStreamEvent {
  type: 'strategy' | 'answer' | 'final_answer' | 'complete' | 'error'
  reasoning?: string
  searches?: Array<{ term: string; instructions: string }>
  content?: string
  final_answer?: string
  message?: string
  /** The ontology evidence report; only ontology answers carry it. */
  evidence?: Record<string, unknown>
}
