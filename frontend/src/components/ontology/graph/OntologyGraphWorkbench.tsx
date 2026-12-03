'use client'

/**
 * The graph workbench: the corpus a reader's notebooks reach, drawn (#40).
 *
 * It is one opt-in tab of the Search/Ask page, shown only with the ontology
 * mode on and a corpus named, and it reads the server's scoped projection so
 * the browser never re-implements scope, review or supersession. What the
 * workbench owns is the drawing and the interaction:
 *
 * * three arrangements — a radial focus view grouped by relation, a layered
 *   hierarchy for `mode=schema`, and a kind-clustered overview — chosen by
 *   the server's own mode and the reader's focus;
 * * keyboard navigation over the drawn nodes (arrows move, Enter focuses,
 *   Escape clears) and an `aria-live` announcement of what was selected;
 * * candidate, superseded and truncated states drawn, not merely implied: a
 *   candidate is hollow, a superseded node is dashed, and a capped view says
 *   what the server dropped and by which kind;
 * * the recorded application outcome painted per requirement from the
 *   matrix the reader selected, labelled stale when its snapshot is no
 *   longer in force;
 * * the publication lineage, with what changed between consecutive snapshots.
 *
 * Every string goes through `t('graph.…')`; colours come from design tokens.
 */

import { FormEvent, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  ChevronRight,
  GitBranch,
  Layers,
  ListTree,
  Loader2,
  Orbit,
  Search,
} from 'lucide-react'
import { useTranslation } from '@/lib/hooks/use-translation'
import { ontologyApi, OntologyApiError } from '@/lib/api/ontology'
import type {
  GraphApplicabilityView,
  GraphEdge,
  GraphLineage,
  GraphMode,
  GraphNode,
  GraphProjection,
} from '@/lib/types/ontology-graph'
import { GRAPH_MODES } from '@/lib/types/ontology-graph'
import type { ApplicabilityOutcome, MatrixSummary } from '@/lib/types/ontology'
import { OUTCOME_ORDER } from '@/lib/utils/ontology'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { layoutFor, type GraphLayout } from '@/components/ontology/graph/graph-layout'

/** The query parameters the workbench keeps in the URL. */
export interface GraphViewParams {
  mode: GraphMode
  focus: string | null
  depth: 1 | 2
  query: string
}

export const DEFAULT_GRAPH_PARAMS: GraphViewParams = { mode: 'all', focus: null, depth: 1, query: '' }

/** A mode the server answers, or `all` for what this client does not know. */
export function modeFromParam(value: string | null): GraphMode {
  return (GRAPH_MODES as readonly string[]).includes(value ?? '') ? (value as GraphMode) : 'all'
}

/**
 * Whether the Graph tab may be reached: the ontology mode is on and a corpus
 * is named. Without either the page holds no graph to draw, and the server
 * refuses a request that names no scope.
 */
export function graphAvailable(requirementsEnabled: boolean, corpusId: string): boolean {
  return requirementsEnabled && Boolean(corpusId.trim())
}

/** The arrangement a view is drawn with, named for the reader and the tests. */
export function viewName(projection: GraphProjection | undefined, focus: string | null): 'focus' | 'schema' | 'overview' {
  if (projection?.mode === 'schema') return 'schema'
  return focus ? 'focus' : 'overview'
}

/**
 * The translation key of each node kind and relation, named one by one.
 *
 * The keys are written out rather than composed from the identifier: the
 * repository's i18n check reads the source for literal keys, so a composed
 * key would look unused and a missing translation would go unnoticed. A kind
 * or relation this table does not name falls back to its own identifier, so an
 * edge kind the server adds later still renders.
 */
const KIND_KEYS: Record<string, string> = {
  requirement: 'graph.kinds.requirement',
  specification: 'graph.kinds.specification',
  method: 'graph.kinds.method',
  part: 'graph.kinds.part',
  component: 'graph.kinds.component',
  material: 'graph.kinds.material',
  property: 'graph.kinds.property',
  fluid: 'graph.kinds.fluid',
  system: 'graph.kinds.system',
  external_standard: 'graph.kinds.external_standard',
  class: 'graph.kinds.class',
  other: 'graph.kinds.other',
}

const RELATION_KEYS: Record<string, string> = {
  hasRequirement: 'graph.relations.hasRequirement',
  verifiedBy: 'graph.relations.verifiedBy',
  appliesToComponent: 'graph.relations.appliesToComponent',
  appliesToMaterial: 'graph.relations.appliesToMaterial',
  concernsPart: 'graph.relations.concernsPart',
  constrainsProperty: 'graph.relations.constrainsProperty',
  concernsFluid: 'graph.relations.concernsFluid',
  addressesSystem: 'graph.relations.addressesSystem',
  referencesSpecification: 'graph.relations.referencesSpecification',
  referencesExternalStandard: 'graph.relations.referencesExternalStandard',
  supersession: 'graph.relations.supersession',
  hasRelatedEdition: 'graph.relations.hasRelatedEdition',
  asExtracted: 'graph.relations.asExtracted',
  subClassOf: 'graph.relations.subClassOf',
}

const GROUP_KEYS: Record<string, string> = {
  evidence: 'graph.groups.evidence',
  scope: 'graph.groups.scope',
  references: 'graph.groups.references',
  statement: 'graph.groups.statement',
  schema: 'graph.groups.schema',
}

/** A node's kind label, translated by its own key. */
export function nodeKindTranslation(kind: string): { key: string; defaultValue: string } {
  return { key: KIND_KEYS[kind] ?? kind, defaultValue: kind }
}

/** A relation's label, translated by its own key. */
export function relationTranslation(rel: string): { key: string; defaultValue: string } {
  return { key: RELATION_KEYS[rel] ?? rel, defaultValue: rel }
}

/** A group's name, translated by its own key. */
export function groupTranslation(group: string): { key: string; defaultValue: string } {
  return { key: GROUP_KEYS[group] ?? group, defaultValue: group }
}

/** The mode names, in the order the server answers them. */
export function modeTranslation(mode: GraphMode): string {
  switch (mode) {
    case 'evidence':
      return 'graph.modes.evidence'
    case 'references':
      return 'graph.modes.references'
    case 'scope':
      return 'graph.modes.scope'
    case 'schema':
      return 'graph.modes.schema'
    default:
      return 'graph.modes.all'
  }
}

/** The name of the arrangement a view is drawn with. */
export function viewTranslation(view: 'focus' | 'schema' | 'overview'): string {
  switch (view) {
    case 'focus':
      return 'graph.views.focus'
    case 'schema':
      return 'graph.views.schema'
    default:
      return 'graph.views.overview'
  }
}

/** A truncation report as a sentence a reader can act on. */
/**
 * The translation function these helpers take. It is the i18next `t` with its
 * options optional, so the same function serves a call with a count and a
 * call with a default value, which is the shape both signatures describe.
 */
export interface GraphTranslate {
  (key: string, options: Record<string, unknown>): string
  (key: string): string
}

export function truncationSummary(
  t: GraphTranslate,
  truncation: NonNullable<GraphProjection['truncation']>,
): string {
  const kinds = Object.entries(truncation.by_kind)
    .map(([kind, count]) => `${t(nodeKindTranslation(kind).key, { defaultValue: kind })} ${count}`)
    .join(', ')
  return t('graph.truncatedDetail', {
    dropped: truncation.dropped_nodes,
    degree: truncation.kept_degree,
    kinds,
  })
}

export interface OntologyGraphWorkbenchProps {
  corpusId: string
  notebookIds: string[]
  snapshotId?: string | null
  params: GraphViewParams
  onParamsChange: (params: GraphViewParams) => void
}

export function OntologyGraphWorkbench({
  corpusId,
  notebookIds,
  snapshotId = null,
  params,
  onParamsChange,
}: OntologyGraphWorkbenchProps) {
  const { t } = useTranslation()
  const [lensDraft, setLensDraft] = useState(params.query)
  const [selected, setSelected] = useState<string | null>(params.focus)
  const [matrixId, setMatrixId] = useState<string | null>(null)
  const liveRef = useRef<HTMLDivElement>(null)

  const scopeKey = JSON.stringify([corpusId, notebookIds, snapshotId])
  const ready = Boolean(corpusId) && notebookIds.length > 0

  const graph = useQuery({
    queryKey: ['ontology', 'graph', scopeKey, params.mode, params.focus, params.depth, params.query],
    queryFn: () =>
      ontologyApi.graph({
        corpusId,
        notebookIds,
        snapshotId,
        mode: params.mode,
        focus: params.focus,
        depth: params.depth,
        query: params.query,
      }),
    enabled: ready,
    retry: false,
  })

  const matrices = useQuery({
    queryKey: ['ontology', 'matrices', corpusId, notebookIds],
    queryFn: () => ontologyApi.matrices({ corpusId, notebookIds }),
    enabled: ready,
    retry: false,
  })

  const overlay = useQuery({
    queryKey: ['ontology', 'graph', 'applicability', matrixId],
    queryFn: () =>
      ontologyApi.graphApplicability({ corpus: corpusId, notebook_ids: notebookIds, matrix_id: matrixId as string }),
    enabled: ready && Boolean(matrixId),
    retry: false,
  })

  // The lineage is read on request: it is a second history read, and a
  // reader who is drawing the graph is not necessarily comparing snapshots.
  const [showLineage, setShowLineage] = useState(false)
  const lineage = useQuery({
    queryKey: ['ontology', 'graph', 'lineage', scopeKey],
    queryFn: () => ontologyApi.graphLineage({ corpusId, notebookIds, snapshotId }),
    enabled: ready && showLineage,
    retry: false,
  })

  // A new scope is a new graph: the selection and the overlay belong to the
  // old one and are dropped rather than shown against records they never saw.
  const shownScope = useRef<string | null>(null)
  useEffect(() => {
    if (shownScope.current !== null && shownScope.current !== scopeKey) {
      setSelected(null)
      setMatrixId(null)
      setLensDraft('')
    }
    shownScope.current = scopeKey
  }, [scopeKey])

  const projection = graph.data
  const layout = useMemo<GraphLayout | null>(
    () => (projection ? layoutFor(projection, params.focus) : null),
    [projection, params.focus],
  )

  const announce = useCallback((message: string) => {
    if (liveRef.current) liveRef.current.textContent = message
  }, [])

  const focusNode = useCallback(
    (nodeId: string | null) => {
      onParamsChange({ ...params, focus: nodeId })
      setSelected(nodeId)
      if (nodeId) {
        const node = projection?.nodes.find((item) => item.id === nodeId)
        announce(node ? t('graph.announceFocused', { label: node.label, kind: t(nodeKindTranslation(node.kind).key, nodeKindTranslation(node.kind)) }) : '')
      } else {
        announce(t('graph.announceCleared'))
      }
    },
    [announce, onParamsChange, params, projection, t],
  )

  if (!corpusId) {
    return (
      <Card>
        <CardContent className="pt-6 text-sm text-muted-foreground">{t('graph.noCorpus')}</CardContent>
      </Card>
    )
  }
  if (notebookIds.length === 0) {
    return (
      <Card>
        <CardContent className="pt-6">
          <p role="alert" className="flex items-center gap-2 text-sm text-warn-deep">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            {t('graph.mandatoryScope')}
          </p>
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="space-y-4">
      <GraphControls
        params={params}
        onParamsChange={onParamsChange}
        lensDraft={lensDraft}
        onLensDraft={setLensDraft}
        loading={graph.isPending}
      />
      <div ref={liveRef} aria-live="polite" className="sr-only" />

      {graph.error && (
        <Card>
          <CardContent className="pt-6 text-sm text-warn-deep" role="alert">
            <p>{t('graph.unavailable')}</p>
            <p className="mt-1 text-xs">{(graph.error as Error).message}</p>
          </CardContent>
        </Card>
      )}

      {graph.isPending && (
        <Card>
          <CardContent className="flex items-center gap-2 pt-6 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            {t('graph.loading')}
          </CardContent>
        </Card>
      )}

      {projection && !graph.isPending && (
        <>
          {projection.truncated && projection.truncation && (
            <p role="status" className="rounded-md bg-warn-tint p-3 text-sm text-warn-deep">
              {truncationSummary(t, projection.truncation)}
            </p>
          )}
          {projection.query && projection.matched === 0 && (
            <Card>
              <CardContent className="pt-6 text-sm text-muted-foreground">{t('graph.emptyLens')}</CardContent>
            </Card>
          )}
          {projection.nodes.length === 0 && !projection.query ? (
            <Card>
              <CardContent className="pt-6 text-sm text-muted-foreground">
                {projection.mode === 'schema' ? t('graph.emptySchema') : t('graph.empty')}
              </CardContent>
            </Card>
          ) : (
            projection.nodes.length > 0 && (
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
                <GraphCanvas
                  projection={projection}
                  layout={layout}
                  focus={params.focus}
                  selected={selected}
                  overlay={overlay.data ?? null}
                  onSelect={setSelected}
                  onFocus={focusNode}
                  announce={announce}
                />
                <div className="space-y-4">
                  <Legend projection={projection} />
                  <NodeDetails
                    projection={projection}
                    selected={selected}
                    overlay={overlay.data ?? null}
                    onFocus={focusNode}
                  />
                  <OutcomeOverlay
                    matrices={matrices.data?.matrices ?? []}
                    matrixId={matrixId}
                    onMatrixChange={(id) => setMatrixId(id)}
                    overlay={overlay.data ?? null}
                    error={overlay.error as Error | null}
                  />
                </div>
              </div>
            )
          )}
          {params.mode === 'schema' && projection.class_hierarchy.max_depth > 0 && (
            <p className="text-xs text-muted-foreground">
              {t('graph.schemaDepth', { depth: projection.class_hierarchy.max_depth })}
              {projection.class_hierarchy.multi_parent.length > 0 &&
                ` · ${t('graph.schemaMultiParent', { count: projection.class_hierarchy.multi_parent.length })}`}
            </p>
          )}
        </>
      )}

      <Card>
        <CardContent className="flex flex-wrap items-center gap-2 pt-6">
          <Button variant="outline" size="sm" onClick={() => setShowLineage((value) => !value)} aria-expanded={showLineage}>
            <GitBranch className="h-3.5 w-3.5" aria-hidden="true" />
            {showLineage ? t('graph.lineage.hide') : t('graph.lineage.show')}
          </Button>
          {showLineage && lineage.isPending && (
            <span className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
              {t('graph.lineage.loading')}
            </span>
          )}
          {showLineage && lineage.error && (
            <span role="alert" className="text-xs text-warn-deep">
              {(lineage.error as Error).message}
            </span>
          )}
        </CardContent>
      </Card>
      {showLineage && lineage.data && <LineagePanel lineage={lineage.data} />}
    </div>
  )
}

/** The mode, the lens and the hierarchy controls. */
function GraphControls({
  params,
  onParamsChange,
  lensDraft,
  onLensDraft,
  loading,
}: {
  params: GraphViewParams
  onParamsChange: (params: GraphViewParams) => void
  lensDraft: string
  onLensDraft: (value: string) => void
  loading: boolean
}) {
  const { t } = useTranslation()
  const lensId = useId()
  const submit = (event: FormEvent) => {
    event.preventDefault()
    onParamsChange({ ...params, query: lensDraft.trim() })
  }
  // A focus names a node of one view: the schema view's classes exist in no
  // instance mode and an instance node exists in no schema. Keeping the focus
  // across a mode change would ask the server for a node the new view cannot
  // hold, so the mode change clears it instead.
  const onModeChange = (mode: GraphMode) => {
    onParamsChange({ ...params, mode, focus: null })
  }
  return (
    <Card>
      <CardHeader className="gap-2">
        <CardTitle className="flex items-center gap-2 text-lg">
          <Orbit className="h-4 w-4 text-action" aria-hidden="true" />
          {t('graph.title')}
        </CardTitle>
        <p className="text-sm text-muted-foreground">{t('graph.desc')}</p>
      </CardHeader>
      <CardContent className="space-y-3">
        <div role="group" aria-label={t('graph.mode')} className="flex flex-wrap gap-2">
          {GRAPH_MODES.map((mode) => (
            <button
              key={mode}
              type="button"
              aria-pressed={params.mode === mode}
              data-active={params.mode === mode}
              onClick={() => onModeChange(mode)}
              className="rounded-full border border-line px-3 py-1 text-xs font-medium transition-colors data-[active=true]:border-action data-[active=true]:bg-action-tint"
            >
              {t(modeTranslation(mode))}
            </button>
          ))}
        </div>
        <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
          <div className="flex-1 space-y-1">
            <Label htmlFor={lensId} className="text-sm">
              {t('graph.lens')}
            </Label>
            <form onSubmit={submit} className="flex gap-2">
              <Input
                id={lensId}
                value={lensDraft}
                onChange={(event) => onLensDraft(event.target.value)}
                placeholder={t('graph.lensPlaceholder')}
                autoComplete="off"
              />
              <Button type="submit" variant="outline" disabled={loading} aria-label={t('graph.applyLens')}>
                <Search className="h-4 w-4" aria-hidden="true" />
              </Button>
            </form>
          </div>
          {params.focus && (
            <div className="space-y-1">
              <Label className="text-sm">{t('graph.depth')}</Label>
              <div className="flex gap-2">
                {([1, 2] as const).map((depth) => (
                  <button
                    key={depth}
                    type="button"
                    aria-pressed={params.depth === depth}
                    data-active={params.depth === depth}
                    onClick={() => onParamsChange({ ...params, depth })}
                    className="rounded-full border border-line px-3 py-1 text-xs data-[active=true]:border-action data-[active=true]:bg-action-tint"
                  >
                    {depth}
                  </button>
                ))}
              </div>
            </div>
          )}
          {params.focus && (
            <Button variant="ghost" size="sm" onClick={() => onParamsChange({ ...params, focus: null })}>
              {t('graph.clearFocus')}
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  )
}

/**
 * The drawing itself: every node is a real button with an accessible name,
 * arrows move the selection, Enter re-focuses the selected node and Escape
 * clears the focus. The wires are decorative and hidden from assistive
 * technology; the neighbour list in the details states the same relations.
 */
export function GraphCanvas({
  projection,
  layout,
  focus,
  selected,
  overlay,
  onSelect,
  onFocus,
  announce,
}: {
  projection: GraphProjection
  layout: GraphLayout | null
  focus: string | null
  selected: string | null
  overlay: GraphApplicabilityView | null
  onSelect: (nodeId: string) => void
  onFocus: (nodeId: string | null) => void
  announce: (message: string) => void
}) {
  const { t } = useTranslation()
  const [active, setActive] = useState<string | null>(selected)
  // The node the Tab key lands on. Without a selection the first node is the
  // entry point, so a keyboard reader can reach the canvas at all; once a
  // node is selected, that node is the entry point. A stale id (a node the
  // new projection no longer holds) falls back the same way.
  const firstNode = layout?.nodes[0]?.node.id ?? null
  const entry = active && layout?.nodes.some((item) => item.node.id === active) ? active : firstNode
  // The parent's selection changes when a node is re-focused from elsewhere:
  // the keyboard position follows it, adjusted during the render that sees the
  // new value rather than in a second render triggered by an effect.
  const [lastSelected, setLastSelected] = useState(selected)
  if (selected !== lastSelected) {
    setLastSelected(selected)
    setActive(selected)
  }
  const view = viewName(projection, focus)
  const viewLabel = t(viewTranslation(view))

  const move = useCallback(
    (delta: number) => {
      if (!layout || layout.nodes.length === 0) return
      const index = layout.nodes.findIndex((item) => item.node.id === active)
      const next = (index + delta + layout.nodes.length) % layout.nodes.length
      const item = layout.nodes[next]
      setActive(item.node.id)
      onSelect(item.node.id)
      announce(
        t('graph.announceSelected', {
          index: next + 1,
          total: layout.nodes.length,
          label: item.node.label,
        }),
      )
    },
    [active, announce, layout, onSelect, t],
  )

  if (!layout) return null

  return (
    <Card>
      <CardContent className="pt-4">
        <p className="mb-2 text-xs text-muted-foreground">{viewLabel}</p>
        <div
          role="group"
          aria-label={t('graph.canvasLabel', { view: viewLabel })}
          className="relative overflow-auto rounded-md border border-line-soft bg-surface-recessed"
          onKeyDown={(event) => {
            if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
              event.preventDefault()
              move(1)
            } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
              event.preventDefault()
              move(-1)
            } else if (event.key === 'Enter' && active) {
              event.preventDefault()
              onFocus(active)
            } else if (event.key === 'Escape') {
              event.preventDefault()
              onFocus(null)
            }
          }}
        >
          <svg
            viewBox={`0 0 ${layout.width} ${layout.height}`}
            className="h-auto w-full min-w-[36rem]"
            role="img"
            aria-label={t('graph.canvasLabel', { view: viewLabel })}
            data-reduced={layout.reduced ? 'true' : 'false'}
          >
            <g aria-hidden="true">
              {layout.edges.map(({ edge, path }) => (
                <path
                  key={edge.id}
                  d={path}
                  fill="none"
                  strokeWidth={edge.rel === 'subClassOf' ? 1.5 : 1}
                  strokeDasharray={edge.rel === 'asExtracted' ? '2 4' : edge.superseded ? '6 4' : undefined}
                  className={edge.group === 'schema' ? 'stroke-ai' : 'stroke-line-strong'}
                />
              ))}
            </g>
            {layout.nodes.map((item) => {
              // The click target is the dot itself: a wider band would cover a
              // neighbour's centre in a dense cluster and take its clicks.
              const hitRadius = Math.max(item.radius + 6, 12)
              return (
              <g key={item.node.id} transform={`translate(${item.x} ${item.y})`}>
                <circle
                  r={item.radius + (item.node.id === focus ? 4 : 0)}
                  aria-hidden="true"
                  fill={item.node.candidate ? 'transparent' : undefined}
                  strokeWidth={item.node.id === focus ? 2.5 : 1.5}
                  strokeDasharray={item.node.superseded ? '4 3' : undefined}
                  className={[
                    item.node.kind === 'requirement' ? 'stroke-action' : 'stroke-ai',
                    item.node.candidate ? '' : item.node.kind === 'requirement' ? 'fill-action-tint' : 'fill-ai-tint',
                    item.node.id === active ? 'stroke-[3]' : '',
                  ].join(' ')}
                />
                {!(layout.reduced && item.node.id !== active) && (
                  <text
                    y={item.radius + 12}
                    textAnchor="middle"
                    className="fill-foreground text-[10px]"
                  >
                    {shortLabel(item.node.label)}
                  </text>
                )}
                {outcomeOf(overlay, item.node) && (
                  <text
                    y={-item.radius - 4}
                    textAnchor="middle"
                    className="fill-foreground text-[9px] font-medium"
                    aria-hidden="true"
                  >
                    {outcomeBadge(outcomeOf(overlay, item.node) as ApplicabilityOutcome)}
                  </text>
                )}
                <circle r={Math.max(item.radius + 10, 18)} fill="transparent" className="pointer-events-none" />
                <foreignObject x={-hitRadius} y={-hitRadius} width={hitRadius * 2} height={hitRadius * 2}>
                  <button
                    type="button"
                    tabIndex={item.node.id === entry ? 0 : -1}
                    aria-label={accessibleName(t, item.node, outcomeOf(overlay, item.node))}
                    aria-pressed={item.node.id === active}
                    data-node={item.node.id}
                    onClick={() => {
                      setActive(item.node.id)
                      onSelect(item.node.id)
                    }}
                    onDoubleClick={() => onFocus(item.node.id)}
                    className="h-full w-full cursor-pointer rounded-full border-0 bg-transparent p-0"
                  />
                </foreignObject>
              </g>
              )
            })}
          </svg>
        </div>
        <p className="mt-2 text-xs text-muted-foreground">{t('graph.keyboardHint')}</p>
      </CardContent>
    </Card>
  )
}

/** A node's accessible name: its kind, its label and its outcome, when it has one. */
export function accessibleName(
  t: GraphTranslate,
  node: GraphNode,
  outcome: ApplicabilityOutcome | null,
): string {
  const kind = t(nodeKindTranslation(node.kind).key, nodeKindTranslation(node.kind))
  const parts = [kind, node.label]
  if (outcome) parts.push(t(`requirements.outcomes.${outcome}`))
  if (node.candidate) parts.push(t('graph.candidate'))
  if (node.superseded) parts.push(t('graph.superseded'))
  return parts.join(' · ')
}

/** The short marker an outcome is painted with on the canvas. */
export function outcomeBadge(outcome: ApplicabilityOutcome): string {
  switch (outcome) {
    case 'Applies':
      return '\u2713'
    case 'Conditional':
      return '?'
    case 'Excluded':
      return '\u00d7'
    default:
      return '\u2013'
  }
}

function shortLabel(label: string): string {
  return label.length > 28 ? `${label.slice(0, 27)}…` : label
}

function outcomeOf(overlay: GraphApplicabilityView | null, node: GraphNode): ApplicabilityOutcome | null {
  if (!overlay || node.kind !== 'requirement') return null
  return overlay.rows[node.ref.assertion ?? node.id]?.outcome ?? null
}

/** The kinds the view actually holds, so the legend is not a list of zeros. */
function Legend({ projection }: { projection: GraphProjection }) {
  const { t } = useTranslation()
  const kinds = Object.entries(projection.counts).filter(([, count]) => (count ?? 0) > 0)
  return (
    <Card>
      <CardHeader className="py-3">
        <CardTitle className="text-sm">{t('graph.legend')}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-wrap gap-2 pt-0">
        {kinds.map(([kind, count]) => (
          <Badge key={kind} variant="outline">
            {t(nodeKindTranslation(kind).key, nodeKindTranslation(kind))} · {count}
          </Badge>
        ))}
        <p className="w-full text-xs text-muted-foreground">{t('graph.legendStates')}</p>
      </CardContent>
    </Card>
  )
}

/** The selected node: its provenance and the relations it is drawn through. */
function NodeDetails({
  projection,
  selected,
  overlay,
  onFocus,
}: {
  projection: GraphProjection
  selected: string | null
  overlay: GraphApplicabilityView | null
  onFocus: (nodeId: string) => void
}) {
  const { t } = useTranslation()
  const node = projection.nodes.find((item) => item.id === selected) ?? null
  if (!node) {
    return (
      <Card>
        <CardContent className="pt-6 text-sm text-muted-foreground">{t('graph.selectHint')}</CardContent>
      </Card>
    )
  }
  const edges = projection.edges
    .filter((edge) => edge.from === node.id || edge.to === node.id)
    .sort((a, b) => a.rel.localeCompare(b.rel) || a.id.localeCompare(b.id))
  const evidence = [...new Set(edges.flatMap((edge) => edge.evidence))]
  return (
    <Card>
      <CardHeader className="gap-1 py-3">
        <CardTitle className="text-sm">{t('graph.details')}</CardTitle>
        <p className="text-sm font-medium">{node.label}</p>
        <div className="flex flex-wrap gap-1">
          <Badge variant="outline">{t(nodeKindTranslation(node.kind).key, nodeKindTranslation(node.kind))}</Badge>
          {node.candidate && <Badge variant="outline" className="border-ai text-ai">{t('graph.candidate')}</Badge>}
          {node.superseded && <Badge variant="outline" className="border-warn text-warn-deep">{t('graph.superseded')}</Badge>}
          {node.editions.map((edition) => (
            <Badge key={edition} variant="secondary">{edition}</Badge>
          ))}
          {outcomeOf(overlay, node) && (
            <Badge variant="outline" className="border-action text-action">
              {t(`requirements.outcomes.${outcomeOf(overlay, node)}`)}
            </Badge>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3 pt-0">
        {edges.length === 0 ? (
          <p className="text-xs text-muted-foreground">{t('graph.noRelations')}</p>
        ) : (
          <ul className="space-y-1">
            {edges.map((edge) => (
              <li key={edge.id}>
                <NeighbourButton edge={edge} node={node} onSelect={onFocus} />
              </li>
            ))}
          </ul>
        )}
        {evidence.length > 0 && (
          <div className="space-y-1">
            <h4 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
              {t('graph.evidence')}
            </h4>
            <ul className="flex flex-wrap gap-1">
              {evidence.map((evidenceId) => (
                <li key={evidenceId} className="rounded-full border border-line px-2 py-0.5 font-mono text-[11px]">
                  {evidenceId}
                </li>
              ))}
            </ul>
          </div>
        )}
        <Button variant="outline" size="sm" onClick={() => onFocus(node.id)}>
          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
          {t('graph.focusOn')}
        </Button>
      </CardContent>
    </Card>
  )
}

function NeighbourButton({
  edge,
  node,
  onSelect,
}: {
  edge: GraphEdge
  node: GraphNode
  onSelect: (nodeId: string) => void
}) {
  const { t } = useTranslation()
  const other = edge.from === node.id ? edge.to : edge.from
  return (
    <button
      type="button"
      onClick={() => onSelect(other)}
      className="flex w-full flex-wrap items-center gap-2 rounded-md px-2 py-1 text-left text-xs hover:bg-accent"
    >
      <span className="font-medium">{t(relationTranslation(edge.rel).key, relationTranslation(edge.rel))}</span>
      <span className="truncate font-mono text-[11px] text-muted-foreground">{other}</span>
      {edge.candidate && <span className="text-ai">{t('graph.candidate')}</span>}
      {edge.superseded && <span className="text-warn-deep">{t('graph.superseded')}</span>}
    </button>
  )
}

/** Paint the outcomes a recorded matrix decided, and say when they are stale. */
function OutcomeOverlay({
  matrices,
  matrixId,
  onMatrixChange,
  overlay,
  error,
}: {
  matrices: MatrixSummary[]
  matrixId: string | null
  onMatrixChange: (matrixId: string | null) => void
  overlay: GraphApplicabilityView | null
  error: Error | null
}) {
  const { t } = useTranslation()
  const id = useId()
  return (
    <Card>
      <CardHeader className="py-3">
        <CardTitle className="flex items-center gap-2 text-sm">
          <Layers className="h-3.5 w-3.5 text-action" aria-hidden="true" />
          {t('graph.outcomes.title')}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 pt-0">
        {matrices.length === 0 ? (
          <p className="text-xs text-muted-foreground">{t('graph.outcomes.none')}</p>
        ) : (
          <>
            <Label htmlFor={id} className="text-xs">
              {t('graph.outcomes.matrix')}
            </Label>
            <select
              id={id}
              value={matrixId ?? ''}
              onChange={(event) => onMatrixChange(event.target.value || null)}
              className="w-full rounded-md border border-line bg-surface px-2 py-1 text-xs"
            >
              <option value="">{t('graph.outcomes.choose')}</option>
              {matrices.map((matrix) => (
                <option key={matrix.matrix_id} value={matrix.matrix_id}>
                  {[String(matrix.profile?.drawing ?? ''), matrix.profile?.revision ?? '']
                    .filter(Boolean)
                    .join(' · ') || matrix.matrix_id}
                </option>
              ))}
            </select>
          </>
        )}
        {overlay?.stale && (
          <p role="status" className="rounded-md bg-warn-tint p-2 text-xs text-warn-deep">
            {t('graph.outcomes.stale')}
          </p>
        )}
        {overlay && (
          <ul className="space-y-1">
            {OUTCOME_ORDER.map((outcome) => (
              <li key={outcome} className="flex items-center justify-between text-xs">
                <span>{t(`requirements.outcomes.${outcome}`)}</span>
                <Badge variant="outline">{overlay.outcome_counts[outcome] ?? 0}</Badge>
              </li>
            ))}
          </ul>
        )}
        {error && <p className="text-xs text-warn-deep">{error.message}</p>}
      </CardContent>
    </Card>
  )
}

/** The publication chain, and what each step changed. */
export function LineagePanel({ lineage }: { lineage: GraphLineage }) {
  const { t } = useTranslation()
  return (
    <Card>
      <CardHeader className="gap-1">
        <CardTitle className="flex items-center gap-2 text-lg">
          <GitBranch className="h-4 w-4 text-action" aria-hidden="true" />
          {t('graph.lineage.title')}
        </CardTitle>
        <p className="text-sm text-muted-foreground">{t('graph.lineage.desc')}</p>
      </CardHeader>
      <CardContent className="space-y-3">
        {lineage.chain.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t('graph.lineage.empty')}</p>
        ) : (
          <ol className="flex flex-wrap items-center gap-1 text-xs" aria-label={t('graph.lineage.chain')}>
            {lineage.chain.map((snapshotId, index) => (
              <li key={snapshotId} className="flex items-center gap-1">
                {index > 0 && <ChevronRight className="h-3 w-3 text-muted-foreground" aria-hidden="true" />}
                <span className={`rounded-full border border-line px-2 py-0.5 font-mono text-[11px] ${snapshotId === lineage.snapshot_id ? 'border-action bg-action-tint' : ''}`}>
                  {snapshotId.split(':').pop()?.slice(0, 7) ?? snapshotId}
                </span>
              </li>
            ))}
          </ol>
        )}
        {lineage.diffs.map((step) => (
          <section key={`${step.from_snapshot}-${step.to_snapshot}`} className="rounded-md border border-line p-3">
            <h4 className="flex items-center gap-2 text-xs font-medium">
              <ListTree className="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
              {t('graph.lineage.step', {
                from: step.from_snapshot.split(':').pop()?.slice(0, 7) ?? step.from_snapshot,
                to: step.to_snapshot.split(':').pop()?.slice(0, 7) ?? step.to_snapshot,
              })}
            </h4>
            <p className="mt-1 text-xs text-muted-foreground">
              {t('graph.lineage.counts', {
                added: step.added.length,
                removed: step.removed.length,
                changed: step.changed_total,
                unchanged: step.unchanged,
              })}
            </p>
            {step.truncated && <p className="text-xs text-warn-deep">{t('graph.lineage.truncated')}</p>}
            {step.changed.length > 0 && (
              <ul className="mt-2 space-y-1">
                {step.changed.map((change) => (
                  <li key={change.assertion} className="text-xs">
                    <span className="font-medium">{change.label || change.assertion}</span>
                    {change.edition_before !== change.edition_after && (
                      <span className="ml-2 text-muted-foreground">
                        {t('graph.lineage.editionChanged', {
                          before: change.edition_before ?? t('graph.lineage.none'),
                          after: change.edition_after ?? t('graph.lineage.none'),
                        })}
                      </span>
                    )}
                    {!change.comparable && (
                      <span className="ml-2 text-warn-deep">{t('graph.lineage.incomparable')}</span>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>
        ))}
      </CardContent>
    </Card>
  )
}

/** The API's own wording for a refusal, for a caller that wants it as one string. */
export function graphErrorMessage(error: Error | null): string | null {
  if (!error) return null
  return error instanceof OntologyApiError ? error.message : error.message
}
