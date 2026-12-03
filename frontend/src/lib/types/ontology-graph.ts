// The scoped graph workbench's types (#40). Every shape mirrors the
// `GET /api/ontology/graph`, `POST /api/ontology/graph/applicability` and
// `GET /api/ontology/graph/lineage` responses; nothing here is derived in the
// browser from records the server did not send.
//
// `format` is the projection's version (`racn-graph/1`): an edge kind or a
// field added later is a bump, so a client can refuse a shape it does not know
// instead of drawing it wrong.

import type { ApplicabilityOutcome, EvidenceLocator, SnapshotReviewState } from '@/lib/types/ontology'

export const GRAPH_FORMAT = 'racn-graph/1'

/** The node kinds the workbench draws. `other` is an identifier whose prefix names no kind. */
export type GraphNodeKind =
  | 'requirement'
  | 'specification'
  | 'method'
  | 'part'
  | 'component'
  | 'material'
  | 'property'
  | 'fluid'
  | 'system'
  | 'external_standard'
  | 'class'
  | 'other'

export const GRAPH_NODE_KINDS: readonly GraphNodeKind[] = [
  'requirement',
  'specification',
  'method',
  'part',
  'component',
  'material',
  'property',
  'fluid',
  'system',
  'external_standard',
  'class',
  'other',
]

/** The relation groups, in the order the server lists them. */
export type GraphGroup = 'evidence' | 'scope' | 'references' | 'statement' | 'schema'

/** The views the server answers. The schema is its own view and never mixes. */
export type GraphMode = 'all' | 'evidence' | 'references' | 'scope' | 'schema'

export const GRAPH_MODES: readonly GraphMode[] = ['all', 'evidence', 'references', 'scope', 'schema']

/**
 * The relation vocabulary the server states. `rel` is stable and translated
 * by `graph.relations.<rel>`; a relation this client does not know still
 * renders from its own `label` and `group`, so adding a kind needs no client
 * change beyond a translation.
 */
export interface GraphRelation {
  label: string
  group: GraphGroup
}

/** Where a node came from: the records a reader can open. */
export interface GraphNodeRef {
  assertion?: string | null
  revision?: string | null
  evidence?: string[]
  edition?: GraphEdition | null
  axiom?: string | null
  [extra: string]: unknown
}

export interface GraphEdition {
  designation?: string | null
  edition_key?: string | null
  family?: string | null
  date?: string | null
  state?: string | null
}

export interface GraphNode {
  id: string
  kind: GraphNodeKind
  label: string
  detail: {
    statement?: string | null
    edition?: string | null
    knowledge_type?: string | null
    assertion_kind?: string | null
    identifier?: string | null
    axiom?: boolean
    [extra: string]: unknown
  }
  degree: number
  candidate: boolean
  review_state: string
  editions: string[]
  superseded: boolean
  ref: GraphNodeRef
}

export interface GraphEdge {
  id: string
  from: string
  to: string
  rel: string
  label: string
  group: GraphGroup
  candidate: boolean
  review_state: string
  superseded: boolean
  editions: string[]
  evidence: string[]
  locators: EvidenceLocator[]
  statement: string | null
}

/** What bounding dropped, and why. Never silent. */
export interface GraphTruncation {
  reason: 'node_limit'
  focus: string | null
  kept_degree: number
  dropped_nodes: number
  by_kind: Partial<Record<GraphNodeKind, number>>
}

export interface GraphHierarchy {
  roots: string[]
  orphans: string[]
  max_depth: number
  multi_parent: string[]
}

export interface GraphProjection {
  format: string
  corpus_id: string
  snapshot_id: string
  snapshot_status: string
  scope: {
    notebooks: string[]
    sources: number
    assets: number
    binding_generation: number
  }
  mode: GraphMode
  focus: string | null
  depth: number | null
  query: string | null
  matched: number
  nodes: GraphNode[]
  edges: GraphEdge[]
  relations: Record<string, GraphRelation>
  groups: GraphGroup[]
  class_hierarchy: GraphHierarchy
  counts: Partial<Record<GraphNodeKind, number>>
  truncated: boolean
  truncation: GraphTruncation | null
  limits: { nodes: number; depth: number }
  diagnostics: Record<string, number>
}

/** One requirement's outcome as a recorded matrix decided it. */
export interface GraphApplicabilityRow {
  outcome: ApplicabilityOutcome
  candidate: boolean
  reasons: Array<{ code: string; detail?: string; [extra: string]: unknown }>
  triggers: Array<Record<string, unknown>>
  acceptance: Record<string, unknown>
  claim: Record<string, unknown>
  revision?: string | null
}

export interface GraphApplicabilityView {
  matrix_id: string
  corpus_id: string
  snapshot_id: string
  active_snapshot_id: string | null
  /** The matrix was recorded against a snapshot that is no longer in force. */
  stale: boolean
  profile: Record<string, unknown>
  snapshot_review: SnapshotReviewState | Record<string, unknown>
  outcome_counts: Record<string, number>
  rows: Record<string, GraphApplicabilityRow>
}

/** One changed requirement between two published snapshots. */
export interface GraphLineageChange {
  assertion: string
  label: string
  revision_before: string | null
  revision_after: string | null
  edition_before: string | null
  edition_after: string | null
  comparable: boolean
  reason: string | null
  comparison: Record<string, unknown> | null
}

export interface GraphLineageStep {
  from_snapshot: string
  to_snapshot: string
  added: string[]
  removed: string[]
  changed: GraphLineageChange[]
  changed_total: number
  unchanged: number
  incomparable: string[]
  truncated: boolean
}

export interface GraphSupersession {
  assertion: string
  superseded_revision: string | null
  replacement_revision: string | null
  snapshot_id: string | null
}

export interface GraphLineage {
  format: string
  corpus_id: string
  snapshot_id: string
  active_snapshot_id: string | null
  reproduced_active_snapshot: string | null
  chain: string[]
  supersessions: GraphSupersession[]
  diffs: GraphLineageStep[]
  limits: { diffs_per_step: number }
}

/** The query one graph request states. */
export interface GraphQuery {
  corpusId: string
  notebookIds: string[]
  snapshotId?: string | null
  mode?: GraphMode
  focus?: string | null
  depth?: 1 | 2
  query?: string | null
}
