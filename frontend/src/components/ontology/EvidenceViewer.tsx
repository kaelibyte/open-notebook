'use client'

import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Download, ExternalLink, FileText, Loader2 } from 'lucide-react'
import { useTranslation } from '@/lib/hooks/use-translation'
import { apiFileUrl, ontologyApi } from '@/lib/api/ontology'
import { bboxPoints, locatorText, LocatorLabels } from '@/lib/utils/ontology'
import { locatorTranslation } from '@/components/ontology/RequirementsWorkspace'
import { EvidenceScopeQuery, EvidenceView } from '@/lib/types/ontology'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'

/**
 * The kind of place a citation names, in this reader's language. Each kind has
 * its own key so the translation never falls back to an English word.
 */
export function useTargetKindTranslation(target: Pick<EvidenceView['target'], 'kind'> | null | undefined): string {
  const { t } = useTranslation()
  switch (target?.kind) {
    case 'table_cell':
      return t('requirements.viewer.targetKinds.cell')
    case 'clause':
      return t('requirements.viewer.targetKinds.clause')
    case 'figure':
      return t('requirements.viewer.targetKinds.figure')
    case 'table':
      return t('requirements.viewer.targetKinds.table')
    case 'page':
      return t('requirements.viewer.targetKinds.page')
    default:
      return t('requirements.viewer.targetKinds.record')
  }
}

/** The locator part names, translated for this reader. */
export function useLocatorLabels(): LocatorLabels {
  const { t } = useTranslation()
  return {
    page: t('requirements.locator.page'),
    clause: t('requirements.locator.clause'),
    table: t('requirements.locator.table'),
    row: t('requirements.locator.row'),
    column: t('requirements.locator.column'),
    figure: t('requirements.locator.figure'),
  }
}

export interface EvidenceViewerProps {
  evidenceId: string | null
  scope: EvidenceScopeQuery
  /** A record the answer already returned, shown while the live read runs. */
  fallback?: EvidenceView | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

/**
 * Open one citation at the exact place it was read from.
 *
 * The viewer reads the evidence under the scope the citation was given in —
 * the matrix's or the answer's own — so it can never show a place the reader
 * was not shown. What it shows is what the extraction recorded: a bounded
 * locator, never an inferred one, and the page it names is the page the
 * document really has. A citation whose source was deleted, unlinked or whose
 * file changed is reported, not replaced by something else.
 */
export function EvidenceViewer({ evidenceId, scope, fallback, open, onOpenChange }: EvidenceViewerProps) {
  const { t } = useTranslation()
  const query = useQuery({
    queryKey: ['ontology', 'evidence-view', evidenceId, scope.corpusId, scope.notebookIds, scope.snapshotId],
    queryFn: () => ontologyApi.evidenceView(evidenceId as string, scope),
    enabled: open && !!evidenceId,
    // An evidence view is a live read of an append-only snapshot; the app's
    // policy is no automatic retry, and a deleted source must stay reported.
    retry: false,
    staleTime: 30_000,
  })

  const view = query.data ?? fallback ?? null
  const failure = query.error as Error | null
  const kind = useTargetKindTranslation(view?.target)
  const labels = useLocatorLabels()

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[92vh] w-full max-w-5xl flex-col gap-3 p-0 sm:max-w-5xl">
        <DialogHeader className="border-b border-line px-6 pb-4 pt-6 pr-12 text-left">
          <DialogTitle className="flex flex-wrap items-center gap-2 text-base">
            <FileText className="h-4 w-4 text-ai" aria-hidden="true" />
            {t('requirements.viewer.title')}
            {view && (
              <span className="font-mono text-xs text-muted-foreground">
                {kind} · {locatorText(view.locator, labels).join(' · ')}
              </span>
            )}
          </DialogTitle>
          <DialogDescription className="truncate">
            {view?.source.title ?? view?.source.id ?? evidenceId ?? ''}
          </DialogDescription>
        </DialogHeader>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-6 pb-6">
          {query.isLoading && !view && (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              {t('requirements.viewer.loading')}
            </div>
          )}

          {failure && (
            <div role="alert" className="flex items-start gap-2 rounded-md bg-warn-tint p-3 text-sm text-warn-deep">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
              <div className="space-y-1">
                <p>{t('requirements.viewer.unavailable')}</p>
                <p className="text-xs">{failure.message}</p>
              </div>
            </div>
          )}

          {view && (
            <>
              <LocatorSummary view={view} />

              {view.render.mode === 'unavailable' && (
                <div role="status" className="flex items-start gap-2 rounded-md bg-warn-tint p-3 text-sm text-warn-deep">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                  <div className="space-y-1">
                    <p>{t('requirements.viewer.fileUnavailable')}</p>
                    {view.render.unavailable_reason && (
                      <p className="text-xs">
                        {t(viewerReasonTranslation(view.render.unavailable_reason).key, viewerReasonTranslation(view.render.unavailable_reason))}
                      </p>
                    )}
                  </div>
                </div>
              )}

              {view.render.mode === 'pdf' && (
                <EvidenceFrame view={view} />
              )}

              {view.render.mode === 'office' && (
                <div className="space-y-2 rounded-md border border-line p-3 text-sm">
                  <p className="font-medium">{t('requirements.viewer.officeTitle', { format: view.render.format ?? '' })}</p>
                  <p className="text-muted-foreground">{t('requirements.viewer.officeDesc')}</p>
                  <OpenFileButton view={view} />
                </div>
              )}

              {view.render.mode === 'text' && <TextEvidence view={view} />}

              {view.render.mode === 'download' && <OpenFileButton view={view} />}

              {view.statement && (
                <blockquote className="border-l-2 border-ai pl-3 text-sm text-ink-soft">{view.statement}</blockquote>
              )}

              <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-muted-foreground sm:grid-cols-3">
                <Meta label={t('requirements.viewer.assetDigest')} value={view.asset.sha256?.slice(0, 16) ?? '—'} />
                <Meta label={t('requirements.viewer.edition')} value={view.edition ?? '—'} />
                <Meta label={t('requirements.viewer.snapshot')} value={view.snapshot_id} />
              </dl>
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}

/**
 * Why the original cannot be shown, in words.
 *
 * The API states the reason as a sentence; the known ones are translated and
 * an unknown one keeps the API's own wording.
 */
export function viewerReasonTranslation(reason: string): { key: string; defaultValue: string } {
  switch (reason) {
    case 'no import root is configured':
      return { key: 'requirements.reasons.no import root is configured', defaultValue: reason }
    case 'the import recorded no asset for this evidence':
      return { key: 'requirements.reasons.the import recorded no asset for this evidence', defaultValue: reason }
    case 'the original file is no longer in the import root':
      return { key: 'requirements.reasons.the original file is no longer in the import root', defaultValue: reason }
    case 'the file changed since the evidence was read':
      return { key: 'requirements.reasons.the file changed since the evidence was read', defaultValue: reason }
    case 'no local PDF of this document has been generated':
      return { key: 'requirements.reasons.no local PDF of this document has been generated', defaultValue: reason }
    default:
      return { key: 'requirements.viewer.unknownReason', defaultValue: reason }
  }
}

/** The structured locator, field by field, with what it does not say. */
function LocatorSummary({ view }: { view: EvidenceView }) {
  const { t } = useTranslation()
  const rows = useMemo(() => {
    const target = view.target
    const entries: Array<[string, string]> = []
    if (target.page !== null) entries.push(['page', String(target.page)])
    if (target.clause) entries.push(['clause', target.clause])
    if (target.table) entries.push(['table', target.table])
    if (target.row) entries.push(['row', target.row])
    if (target.column) entries.push(['column', target.column])
    if (target.figure) entries.push(['figure', target.figure])
    return entries
  }, [view.target])

  const missing = view.target.missing ?? []

  return (
    <section className="space-y-2" aria-label={t('requirements.viewer.locator')}>
      <ul className="flex flex-wrap gap-2 text-xs">
        {rows.map(([name, value]) => (
          <li key={name} className="rounded-full border border-line px-2.5 py-1">
            <span className="text-muted-foreground">{t(locatorTranslation(name))}</span>{' '}
            <span className="font-mono">{value}</span>
          </li>
        ))}
      </ul>
      {(missing.length > 0 || view.target.kind === 'record') && (
        <p className="text-xs text-warn-deep">
          {t('requirements.viewer.incomplete', {
            fields: (missing.length ? missing : ['page']).join(', '),
          })}
        </p>
      )}
      {view.render.page_count !== null && (
        <p className="text-xs text-muted-foreground">
          {t('requirements.viewer.pageCount', { count: view.render.page_count })}
        </p>
      )}
    </section>
  )
}

/**
 * The original page, drawn by the browser's own viewer.
 *
 * The frame is a plain navigation, so its source is the session-attached URL
 * of the file with the checked page fragment: the reader lands on the cited
 * page, and the route applies the same scope the citation was read under. The
 * recorded box is shown as its page coordinates — its page size is not
 * recorded, so nothing is drawn over the page.
 */
function EvidenceFrame({ view }: { view: EvidenceView }) {
  const { t } = useTranslation()
  const box = bboxPoints(view.target.bbox)
  const pageUrl = useEvidenceFileUrl(view)

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {pageUrl && (
          <a
            className="inline-flex items-center gap-1 text-primary underline-offset-2 hover:underline"
            href={pageUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
            {view.render.page !== null
              ? t('requirements.viewer.openPage', { page: view.render.page })
              : t('requirements.viewer.openFile')}
          </a>
        )}
        {box && view.render.page !== null && (
          <span className="text-muted-foreground" data-testid="evidence-bbox">
            {t('requirements.viewer.recordedArea', {
              top: box[1],
              left: box[0],
              bottom: box[3],
              right: box[2],
            })}
          </span>
        )}
      </div>
      <div className="overflow-hidden rounded-md border border-line bg-surface-recessed">
        {pageUrl ? (
          <iframe
            key={pageUrl}
            title={t('requirements.viewer.frameTitle', { page: view.render.page ?? 1 })}
            src={pageUrl}
            className="h-[58vh] min-h-80 w-full bg-surface"
          />
        ) : (
          <p className="p-4 text-sm text-muted-foreground">{t('requirements.viewer.loading')}</p>
        )}
      </div>
      {view.render.page === null && (
        <p className="text-xs text-muted-foreground">{t('requirements.viewer.noPage')}</p>
      )}
      {view.render.derivative && (
        <p className="text-xs text-muted-foreground">{t('requirements.viewer.derivativePage')}</p>
      )}
    </div>
  )
}

/** A plain-text file, opened from its session-attached URL. */
function TextEvidence({ view }: { view: EvidenceView }) {
  const { t } = useTranslation()
  const url = useEvidenceFileUrl(view)
  if (!url) return null
  return (
    <iframe
      title={t('requirements.viewer.frameTitle', { page: view.render.page ?? 1 })}
      src={url}
      className="h-[50vh] min-h-64 w-full rounded-md border border-line bg-surface"
    />
  )
}

/** The original file, opened in a new tab from its session-attached URL. */
function OpenFileButton({ view }: { view: EvidenceView }) {
  const { t } = useTranslation()
  const url = useEvidenceFileUrl(view)
  return (
    <Button asChild variant="outline" size="sm" disabled={!url}>
      <a href={url ?? '#'} target="_blank" rel="noopener noreferrer">
        <Download className="h-4 w-4" aria-hidden="true" />
        {t('requirements.viewer.openFile')}
      </a>
    </Button>
  )
}

/**
 * The absolute URL of the file a view opens.
 *
 * The page fragment is the server's own page link: the view checks the
 * recorded page against the document's page count and returns no link when it
 * cannot be trusted, so the number the record names is never turned into a
 * link here.
 */
function useEvidenceFileUrl(view: EvidenceView | null): string | null {
  const [url, setUrl] = useState<string | null>(null)
  const path = view?.render.url
  const pageLink = view?.render.page_link ?? null
  useEffect(() => {
    let cancelled = false
    if (!path) {
      setUrl(null)
      return
    }
    // The fragment is the server's checked page link when there is one: an
    // Office document without a derivative, a text file and a download-only
    // asset have no page to open, but they still have a file to open.
    const fragment = pageLink && pageLink.includes('#') ? pageLink.slice(pageLink.indexOf('#')) : ''
    void apiFileUrl(path).then((value) => {
      if (!cancelled) setUrl(`${value}${fragment}`)
    })
    return () => {
      cancelled = true
    }
  }, [path, pageLink])
  return url
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="uppercase tracking-wide">{label}</dt>
      <dd className="truncate font-mono text-[11px] text-ink">{value}</dd>
    </div>
  )
}
