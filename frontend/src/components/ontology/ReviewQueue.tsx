'use client'

import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, Clock, Loader2, RefreshCw, ShieldAlert } from 'lucide-react'
import { toast } from 'sonner'
import { useTranslation } from '@/lib/hooks/use-translation'
import { GAP_PAGE_SIZE, OntologyApiError, ontologyApi, openGaps } from '@/lib/api/ontology'
import { GapList, OntologyScope, ReviewGap, SnapshotState, StaleReview } from '@/lib/types/ontology'
import { Textarea } from '@/components/ui/textarea'
import { reviewStateTranslation } from '@/components/ontology/RequirementsWorkspace'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Label } from '@/components/ui/label'

/** Reads every page of an open-input list and keeps them as one list. */
export async function readEveryPage(scopeKey: string, status: string): Promise<GapList> {
  const [corpusId, notebookIds] = JSON.parse(scopeKey) as [string, string[], string | null]
  const scope: OntologyScope = { corpusId, notebookIds }
  const pages: GapList[] = []
  let offset = 0
  for (let page = 0; page < 20; page += 1) {
    const list = await ontologyApi.gaps(scope, status, GAP_PAGE_SIZE, offset)
    pages.push(list)
    if (!list.has_more || list.next_offset === null) break
    offset = list.next_offset
  }
  const first = pages[0]
  return {
    ...first,
    gaps: pages.flatMap((list) => list.gaps),
    total: pages.reduce((sum, list) => sum + list.gaps.length, 0),
    has_more: false,
    next_offset: null,
  }
}

export interface ReviewQueueProps {
  corpusId: string
  notebookIds: string[]
  /** The snapshot the queue is about; the corpus' active one when omitted. */
  snapshotId?: string | null
  /** Who the review is recorded against is the server's operator, not this. */
  onDecided?: () => void
}

/**
 * The authorized operator review queue.
 *
 * The queue is about one snapshot's *review version*, and the version is what
 * two operators race on: a decision is written with the version the reviewer
 * read. So the queue reads the snapshot first, shows the version it is
 * deciding about, and every decision carries that version back. When it moved
 * — another operator already decided — the API answers `409` and the queue
 * shows that as its own state: the newer version, who moved it and what to do,
 * never as a generic failure and never as if the decision had landed.
 *
 * Every control here is an authorized operator action; the API enforces the
 * operator credential, so the queue is the UI for a permission the server
 * holds, not the permission itself.
 */
export function ReviewQueue({ corpusId, notebookIds, snapshotId, onDecided }: ReviewQueueProps) {
  const { t } = useTranslation()
  const scope: OntologyScope = { corpusId, notebookIds }
  const [stale, setStale] = useState<StaleReview | null>(null)
  const [rationale, setRationale] = useState('')
  const [pending, setPending] = useState<'approve' | 'reject' | null>(null)

  const state = useQuery({
    queryKey: ['ontology', 'review-state', corpusId, notebookIds, snapshotId],
    queryFn: () => ontologyApi.snapshot(snapshotId as string, scope),
    enabled: Boolean(corpusId) && Boolean(snapshotId) && notebookIds.length > 0,
    retry: false,
  })
  // One stable key for the scope the queue reads: a new corpus or notebook
  // selection changes it, and nothing else does.
  const scopeKey = JSON.stringify([corpusId, notebookIds, snapshotId])
  // The queue says how many inputs are open, so it reads every page instead of
  // reporting the first page as the whole queue.
  const gapPages = useQuery({
    queryKey: ['ontology', 'open-gaps', scopeKey],
    queryFn: () => readEveryPage(scopeKey, 'open'),
    enabled: Boolean(corpusId) && notebookIds.length > 0,
    retry: false,
  })

  const current: SnapshotState | null = state.data ?? null
  const open = useMemo(() => openGaps(gapPages.data), [gapPages.data])
  const openCount = open.length

  async function decide(decision: 'approve' | 'reject') {
    if (!snapshotId || !current) return
    setPending(decision)
    setStale(null)
    try {
      await ontologyApi.review({
        snapshot_id: snapshotId,
        notebook_ids: notebookIds,
        decision,
        ...(rationale.trim() ? { rationale: rationale.trim() } : {}),
        expected_version: current.review_version,
      })
      toast.success(decision === 'approve' ? t('requirements.queue.approved') : t('requirements.queue.rejected'))
      setRationale('')
      await state.refetch()
      await gapPages.refetch()
      onDecided?.()
    } catch (error) {
      if (error instanceof OntologyApiError && error.staleReview) {
        // The version moved while this queue was open. The newer state is what
        // the reviewer has to read before deciding anything: ask for it, and
        // when the snapshot can no longer be read, say so instead of repeating
        // a state that is already out of date.
        const newer = await state.refetch()
        const reloaded = (newer.data as SnapshotState | undefined) ?? null
        const moved = reloaded !== null && reloaded.review_version !== current.review_version
        setStale({
          kind: 'review_stale',
          detail: error.message,
          current: reloaded,
          moved,
        })
      } else {
        toast.error(t('requirements.queue.failed'), {
          description: error instanceof Error ? error.message : undefined,
        })
      }
    } finally {
      setPending(null)
    }
  }

  if (!snapshotId) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t('requirements.queue.title')}</CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-muted-foreground">{t('requirements.queue.noSnapshot')}</CardContent>
      </Card>
    )
  }

  return (
    <Card>
      <CardHeader className="gap-1">
        <CardTitle className="text-base">{t('requirements.queue.title')}</CardTitle>
        <p className="text-sm text-muted-foreground">{t('requirements.queue.desc')}</p>
      </CardHeader>
      <CardContent className="space-y-4">
        {state.isLoading && (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            {t('common.loading')}
          </p>
        )}

        {state.error && (
          <p role="alert" className="rounded-md bg-warn-tint p-3 text-sm text-warn-deep">
            {(state.error as Error).message}
          </p>
        )}

        {stale && (
          <div role="alert" data-testid="stale-review" className="space-y-2 rounded-md border border-warn bg-warn-tint p-3 text-sm text-warn-deep">
            <p className="flex items-center gap-2 font-medium">
              <ShieldAlert className="h-4 w-4" aria-hidden="true" />
              {t('requirements.queue.staleTitle')}
            </p>
            <p className="text-xs">{stale.detail}</p>
            {stale.current && stale.moved && (
              <p className="text-xs" data-testid="stale-review-current">
                {t('requirements.queue.staleNow', {
                  version: stale.current.review_version,
                  state: reviewStateTranslation(stale.current.review_state).key,
                })}
              </p>
            )}
            {stale.current && !stale.moved && (
              <p className="text-xs" data-testid="stale-review-current">
                {t('requirements.queue.staleUnchanged', { version: stale.current.review_version })}
              </p>
            )}
            <Button variant="outline" size="sm" onClick={() => { setStale(null); state.refetch() }}>
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              {t('requirements.queue.reload')}
            </Button>
          </div>
        )}

        {current && (
          <>
            <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
              <StateCell label={t('requirements.queue.status')} value={current.status ?? '—'} />
              <StateCell
                label={t('requirements.queue.reviewState')}
                value={t(reviewStateTranslation(current.review_state).key, reviewStateTranslation(current.review_state))}
              />
              <StateCell label={t('requirements.queue.version')} value={String(current.review_version)} />
              <StateCell label={t('requirements.queue.items')} value={String(current.staged_item_count)} />
            </dl>

            <section className="space-y-2" aria-label={t('requirements.queue.gaps')}>
              <h4 className="flex items-center gap-2 text-sm font-medium">
                <Clock className="h-4 w-4 text-warn" aria-hidden="true" />
                {t('requirements.queue.gapsCount', { count: openCount })}
              </h4>
              {gapPages.error && (
                <p role="alert" className="text-xs text-warn-deep">
                  {(gapPages.error as Error).message}
                </p>
              )}
              {gapPages.isLoading ? (
                <p className="text-xs text-muted-foreground">{t('requirements.queue.gapsLoading')}</p>
              ) : open.length === 0 ? (
                <p className="text-xs text-muted-foreground">{t('requirements.queue.noGaps')}</p>
              ) : (
                <ul className="space-y-1">
                  {open.map((gap) => (
                    <GapItem key={gap.gap_key} gap={gap} />
                  ))}
                </ul>
              )}
            </section>

            <div className="space-y-1">
              <Label htmlFor="review-rationale" className="text-sm">{t('requirements.queue.rationale')}</Label>
              <Textarea
                id="review-rationale"
                value={rationale}
                onChange={(event) => setRationale(event.target.value)}
                rows={2}
                placeholder={t('requirements.queue.rationalePlaceholder')}
              />
            </div>

            {/*
              A review is an operator mutation: the API authenticates it with the
              separate operator credential, which is configured on the server and
              never entered in this browser. Without it the controls would only
              earn a 403, so they are stated as unavailable instead.
            */}
            <p role="note" className="rounded-md border border-line bg-surface-recessed p-3 text-xs text-muted-foreground">
              {t('requirements.queue.operatorRequired')}
            </p>

            <div className="flex flex-col gap-2 sm:flex-row">
              <Button
                onClick={() => decide('approve')}
                disabled
                aria-label={t('requirements.queue.approve')}
              >
                {pending === 'approve' ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <CheckCircle2 className="h-4 w-4" aria-hidden="true" />}
                {t('requirements.queue.approve')}
              </Button>
              <Button
                variant="outline"
                onClick={() => decide('reject')}
                disabled
                aria-label={t('requirements.queue.reject')}
              >
                {pending === 'reject' ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <AlertTriangle className="h-4 w-4" aria-hidden="true" />}
                {t('requirements.queue.reject')}
              </Button>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}

function StateCell({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className="font-mono text-sm">{value}</dd>
    </div>
  )
}

function GapItem({ gap }: { gap: ReviewGap }) {
  return (
    <li className="flex flex-wrap items-center gap-2 rounded-md border border-line px-3 py-2 text-sm">
      <Badge variant="outline" className="border-warn text-warn-deep">{gap.kind ?? 'gap'}</Badge>
      <span className="min-w-0 flex-1">{gap.statement ?? gap.gap_key}</span>
      <span className="font-mono text-[11px] text-muted-foreground">{gap.status}</span>
    </li>
  )
}

