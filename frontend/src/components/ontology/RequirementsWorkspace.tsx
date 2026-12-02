'use client'

import { FormEvent, useEffect, useId, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  FileSearch,
  Gavel,
  Loader2,
  Play,
} from 'lucide-react'
import { toast } from 'sonner'
import { useTranslation } from '@/lib/hooks/use-translation'
import { ontologyApi, OntologyApiError } from '@/lib/api/ontology'
import {
  APPLICABILITY_OUTCOMES,
  ApplicabilityMatrix,
  ApplicabilityRow,
  ApplicabilityOutcome,
  MatrixList,
  OntologyScope,
  OpenGap,
} from '@/lib/types/ontology'
import {
  citationScope,
  criteriaText,
  locatorText,
  methodText,
  OUTCOME_ORDER,
  isCandidate,
  rowEvidenceIds,
  rowsFor,
  triggerText,
} from '@/lib/utils/ontology'
import { ReasonText } from '@/components/ontology/ReasonText'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { EvidenceViewer } from '@/components/ontology/EvidenceViewer'

/** The application profile a reader states. Every field is optional but known. */
export interface ProfileDraft {
  drawing: string
  revision: string
  material: string
  pressure: string
  temperature: string
  nominalSize: string
  editions: string
}

export const EMPTY_PROFILE: ProfileDraft = {
  drawing: '',
  revision: '',
  material: '',
  pressure: '',
  temperature: '',
  nominalSize: '',
  editions: '',
}

/** The literals the profile vocabulary reads as "not recorded" and "unknown". */
export const PROFILE_UNKNOWN_VALUE = 'undetermined'
export const PROFILE_NOT_RECORDED = 'unknown'

/**
 * The request body for one evaluation, from what the reader stated.
 *
 * An empty field is omitted, not sent as an empty string: the API reads an
 * omitted parameter and an explicitly unknown one as two different absences,
 * and an empty string is neither. The words `unknown` and `undetermined` are
 * sent as written, because a reviewer typing one means it.
 */
export function profileBody(draft: ProfileDraft): Record<string, unknown> {
  const application: Record<string, string> = {}
  const fields: Array<[keyof ProfileDraft, string]> = [
    ['material', 'material'],
    ['pressure', 'pressure'],
    ['temperature', 'temperature'],
    ['nominalSize', 'nominal_size'],
  ]
  for (const [field, parameter] of fields) {
    const value = draft[field].trim()
    if (value) application[parameter] = value
  }
  const editions = draft.editions
    .split(',')
    .map((entry) => entry.trim())
    .filter(Boolean)
  const profile: Record<string, unknown> = {}
  if (draft.drawing.trim()) profile.drawing = draft.drawing.trim()
  if (draft.revision.trim()) profile.revision = draft.revision.trim()
  if (Object.keys(application).length > 0) profile.application = application
  if (editions.length > 0) profile.editions = editions
  return profile
}

/** Why a matrix cannot be evaluated yet, in the order the API requires. */
export function missingFields(draft: ProfileDraft, notebookIds: string[]): string[] {
  const missing: string[] = []
  if (!draft.drawing.trim()) missing.push('drawing')
  if (!draft.revision.trim()) missing.push('revision')
  if (notebookIds.length === 0) missing.push('notebooks')
  return missing
}

export interface RequirementsWorkspaceProps {
  corpusId: string
  notebookIds: string[]
  /**
   * The snapshot the shared scope names. An empty value evaluates the corpus'
   * active published snapshot; a named one must be that same snapshot, and the
   * API refuses one that is not, so a superseded pin is reported rather than
   * silently evaluated against what is in force now.
   */
  snapshotId?: string | null
  /** Who is asking, recorded with the matrix; the server never fills it. */
  reviewer?: string
  /** The matrix the page opened with, if any. */
  initialMatrixId?: string | null
  /** Called when a matrix is opened, so the page can keep it in the URL. */
  onMatrixChange?: (matrixId: string | null) => void
}

/**
 * The Requirements workspace over the existing Search/Ask page.
 *
 * It evaluates one application profile and reads the result as a matrix with
 * four outcomes, never as prose. Every control names what the API needs:
 * the drawing and revision are mandatory, at least one notebook must scope the
 * read, and an empty scope is refused here as the API refuses it rather than
 * read as "everything". A matrix's own scope and snapshot are what its
 * citations open under, so a link can never reach outside the chosen scope.
 */
export function RequirementsWorkspace({
  corpusId,
  notebookIds,
  snapshotId = null,
  reviewer,
  initialMatrixId,
  onMatrixChange,
}: RequirementsWorkspaceProps) {
  const { t } = useTranslation()
  const formId = useId()
  const [draft, setDraft] = useState<ProfileDraft>(EMPTY_PROFILE)
  const [outcomeFilter, setOutcomeFilter] = useState<ApplicabilityOutcome | null>(null)
  const [matrix, setMatrix] = useState<ApplicabilityMatrix | null>(null)
  const [matrixId, setMatrixId] = useState<string | null>(initialMatrixId ?? null)
  const [evidence, setEvidence] = useState<string | null>(null)
  const missing = missingFields(draft, notebookIds)

  const scope: OntologyScope = { corpusId, notebookIds }
  const scopeKey = JSON.stringify([corpusId, notebookIds, snapshotId])

  // A matrix belongs to the corpus, notebooks and snapshot it was evaluated
  // under. When any of them changes, the result is no longer what this page is
  // showing, so it is cleared instead of presented under the new scope (and its
  // evidence links could only open under the old one).
  const shownScope = useRef<string | null>(null)
  useEffect(() => {
    if (shownScope.current !== null && shownScope.current !== scopeKey) {
      setMatrix(null)
      setMatrixId(null)
      setOutcomeFilter(null)
      onMatrixChange?.(null)
    }
    shownScope.current = scopeKey
  }, [scopeKey, onMatrixChange])
  const history = useQuery({
    queryKey: ['ontology', 'matrices', corpusId, notebookIds],
    queryFn: () => ontologyApi.matrices(scope),
    enabled: Boolean(corpusId) && notebookIds.length > 0,
    retry: false,
  })
  const opened = useQuery({
    queryKey: ['ontology', 'matrix', corpusId, notebookIds, matrixId],
    queryFn: () => ontologyApi.matrix(matrixId as string, scope),
    enabled: Boolean(corpusId) && notebookIds.length > 0 && Boolean(matrixId),
    retry: false,
  })
  const openedMatrix = (opened.data as unknown as ApplicabilityMatrix | undefined) ?? null

  const evaluate = useMutation({
    mutationFn: () =>
      ontologyApi.evaluate({
        corpus: corpusId,
        notebook_ids: notebookIds,
        profile: profileBody(draft),
        ...(reviewer ? { session: { reviewed_by: reviewer } } : {}),
        ...(snapshotId ? { snapshot_id: snapshotId } : {}),
      }),
    onSuccess: (result) => {
      setMatrix(result.matrix)
      setMatrixId(result.matrix_id)
      setOutcomeFilter(null)
      onMatrixChange?.(result.matrix_id)
      history.refetch()
    },
    onError: (error: Error) =>
      toast.error(t('requirements.evaluateFailed'), {
        description: error instanceof OntologyApiError ? error.message : error.message,
      }),
  })

  const shown = matrix ?? openedMatrix
  const rows = useMemo(() => rowsFor(shown, outcomeFilter), [shown, outcomeFilter])
  const gaps = shown?.gaps ?? []
  const viewerScope = shown ? citationScope(shown) : null

  if (!corpusId) {
    return (
      <Card>
        <CardContent className="pt-6 text-sm text-muted-foreground">{t('requirements.noCorpus')}</CardContent>
      </Card>
    )
  }

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle className="text-lg">{t('requirements.title')}</CardTitle>
          <p className="text-sm text-muted-foreground">{t('requirements.desc')}</p>
        </CardHeader>
        <CardContent className="space-y-4">
          {notebookIds.length === 0 && (
            <p role="alert" className="flex items-center gap-2 rounded-md bg-warn-tint p-3 text-sm text-warn-deep">
              <AlertTriangle className="h-4 w-4" aria-hidden="true" />
              {t('requirements.mandatoryScope')}
            </p>
          )}
          <form
            id={formId}
            className="grid grid-cols-1 gap-3 sm:grid-cols-2"
            onSubmit={(event: FormEvent) => {
              event.preventDefault()
              if (missing.length === 0) evaluate.mutate()
            }}
          >
            <Field id={`${formId}-drawing`} label={t('requirements.profile.drawing')} required>
              <Input
                id={`${formId}-drawing`}
                value={draft.drawing}
                onChange={(event) => setDraft({ ...draft, drawing: event.target.value })}
                placeholder="D-4711"
                autoComplete="off"
                required
                aria-invalid={!draft.drawing.trim()}
              />
            </Field>
            <Field id={`${formId}-revision`} label={t('requirements.profile.revision')} required>
              <Input
                id={`${formId}-revision`}
                value={draft.revision}
                onChange={(event) => setDraft({ ...draft, revision: event.target.value })}
                placeholder="C"
                autoComplete="off"
                required
                aria-invalid={!draft.revision.trim()}
              />
            </Field>
            <Field id={`${formId}-material`} label={t('requirements.profile.material')}>
              <Input
                id={`${formId}-material`}
                value={draft.material}
                onChange={(event) => setDraft({ ...draft, material: event.target.value })}
                placeholder="EPDM"
                autoComplete="off"
              />
            </Field>
            <Field id={`${formId}-pressure`} label={t('requirements.profile.pressure')}>
              <Input
                id={`${formId}-pressure`}
                value={draft.pressure}
                onChange={(event) => setDraft({ ...draft, pressure: event.target.value })}
                placeholder="2 bar"
                autoComplete="off"
              />
            </Field>
            <Field id={`${formId}-temperature`} label={t('requirements.profile.temperature')}>
              <Input
                id={`${formId}-temperature`}
                value={draft.temperature}
                onChange={(event) => setDraft({ ...draft, temperature: event.target.value })}
                placeholder="120 °C"
                autoComplete="off"
              />
            </Field>
            <Field id={`${formId}-nominal`} label={t('requirements.profile.nominalSize')}>
              <Input
                id={`${formId}-nominal`}
                value={draft.nominalSize}
                onChange={(event) => setDraft({ ...draft, nominalSize: event.target.value })}
                placeholder="16 mm"
                autoComplete="off"
              />
            </Field>
            <Field id={`${formId}-editions`} label={t('requirements.profile.editions')} hint={t('requirements.profile.editionsHint')}>
              <Input
                id={`${formId}-editions`}
                value={draft.editions}
                onChange={(event) => setDraft({ ...draft, editions: event.target.value })}
                placeholder="ISO 1402:2019"
                autoComplete="off"
              />
            </Field>
          </form>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" form={formId} disabled={evaluate.isPending || missing.length > 0}>
              {evaluate.isPending ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <Play className="h-4 w-4" aria-hidden="true" />}
              {t('requirements.evaluate')}
            </Button>
            {evaluate.isPending && <span className="text-xs text-muted-foreground">{t('requirements.evaluating')}</span>}
          </div>
        </CardContent>
      </Card>

      {opened.error && (
        <Card>
          <CardContent className="pt-6 text-sm text-warn-deep" role="alert">
            {t('requirements.matrixUnreadable')}
            <p className="mt-1 text-xs">{(opened.error as Error).message}</p>
          </CardContent>
        </Card>
      )}

      {shown && viewerScope && (
        <MatrixPanel
          matrix={shown}
          rows={rows}
          gaps={gaps}
          outcomeFilter={outcomeFilter}
          onOutcomeFilter={setOutcomeFilter}
          onOpenEvidence={setEvidence}
        />
      )}

      {history.data && history.data.matrices.length > 0 && (
        <MatrixHistory
          list={history.data}
          activeId={shown?.matrix_id ?? null}
          onOpen={(id) => {
            setMatrix(null)
            setMatrixId(id)
            onMatrixChange?.(id)
          }}
        />
      )}

      {evidence && viewerScope && (
        <EvidenceViewer
          evidenceId={evidence}
          scope={viewerScope}
          open={Boolean(evidence)}
          onOpenChange={(open) => {
            if (!open) setEvidence(null)
          }}
        />
      )}
    </div>
  )
}

function Field({
  id,
  label,
  hint,
  required,
  children,
}: {
  id: string
  label: string
  hint?: string
  required?: boolean
  children: React.ReactNode
}) {
  return (
    <div className="space-y-1">
      <Label htmlFor={id} className="text-sm">
        {label}
        {required && <span className="ml-1 text-warn-deep" aria-hidden="true">*</span>}
      </Label>
      {children}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  )
}

/** The matrix itself: outcome counts, the rows and the open inputs. */
function MatrixPanel({
  matrix,
  rows,
  gaps,
  outcomeFilter,
  onOutcomeFilter,
  onOpenEvidence,
}: {
  matrix: ApplicabilityMatrix
  rows: ApplicabilityRow[]
  gaps: OpenGap[]
  outcomeFilter: ApplicabilityOutcome | null
  onOutcomeFilter: (outcome: ApplicabilityOutcome | null) => void
  onOpenEvidence: (evidenceId: string) => void
}) {
  const { t } = useTranslation()
  const counts = matrix.outcome_counts
  const review = matrix.snapshot_review

  return (
    <Card>
      <CardHeader className="gap-1">
        <CardTitle className="flex flex-wrap items-center gap-2 text-lg">
          {t('requirements.matrix.title')}
          <span className="font-mono text-xs text-muted-foreground">{matrix.matrix_id}</span>
        </CardTitle>
        <p className="text-sm text-muted-foreground">
          {[matrix.profile?.drawing, matrix.profile?.revision && `Rev ${matrix.profile.revision}`]
            .filter(Boolean)
            .join(' · ')}
        </p>
        <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span>{t('requirements.matrix.snapshot', { snapshot: matrix.snapshot_id })}</span>
          {review && (
            <span data-testid="matrix-review-state">
              {t('requirements.matrix.reviewVersion', { version: review.review_version })} ·{' '}
              {t(reviewStateTranslation(review.review_state).key, reviewStateTranslation(review.review_state))}
            </span>
          )}
        </p>
      </CardHeader>
      <CardContent className="space-y-4">
        <div role="group" aria-label={t('requirements.matrix.filter')} className="flex flex-wrap gap-2">
          <FilterChip
            label={t('requirements.matrix.all', { count: matrix.rows.length })}
            active={outcomeFilter === null}
            onClick={() => onOutcomeFilter(null)}
          />
          {OUTCOME_ORDER.map((outcome) => (
            <FilterChip
              key={outcome}
              outcome={outcome}
              label={`${t(`requirements.outcomes.${outcome}`)} ${counts?.[outcome] ?? 0}`}
              active={outcomeFilter === outcome}
              onClick={() => onOutcomeFilter(outcome)}
            />
          ))}
        </div>

        {rows.length === 0 ? (
          <p className="rounded-md border border-line p-4 text-sm text-muted-foreground">{t('requirements.matrix.empty')}</p>
        ) : (
          <ul className="space-y-2">
            {rows.map((row) => (
              <MatrixRowItem key={row.assertion ?? row.revision} row={row} onOpenEvidence={onOpenEvidence} />
            ))}
          </ul>
        )}

        {gaps.length > 0 && (
          <section className="space-y-2" aria-label={t('requirements.gaps.title')}>
            <h4 className="text-sm font-medium">{t('requirements.gaps.title', { count: gaps.length })}</h4>
            <p className="text-xs text-muted-foreground">{t('requirements.gaps.desc')}</p>
            <ul className="space-y-1">
              {gaps.map((gap) => (
                <li key={gap.gap_key} className="rounded-md border border-line px-3 py-2 text-sm">
                  <span className="mr-2 font-mono text-[11px] text-muted-foreground">{gap.kind ?? 'gap'}</span>
                  {gap.statement ?? gap.gap_key}
                </li>
              ))}
            </ul>
          </section>
        )}
      </CardContent>
    </Card>
  )
}

/** One outcome, as an accessible toggle rather than a colour swatch. */
function FilterChip({
  label,
  active,
  outcome,
  onClick,
}: {
  label: string
  active: boolean
  outcome?: ApplicabilityOutcome
  onClick: () => void
}) {
  const tone =
    outcome === 'Applies'
      ? 'data-[active=true]:border-success data-[active=true]:bg-success-tint data-[active=true]:text-success'
      : outcome === 'Excluded'
        ? 'data-[active=true]:border-destructive data-[active=true]:bg-destructive/10 data-[active=true]:text-destructive'
        : outcome === 'Conditional'
          ? 'data-[active=true]:border-warn data-[active=true]:bg-warn-tint data-[active=true]:text-warn-deep'
          : outcome === 'Undetermined'
            ? 'data-[active=true]:border-ai data-[active=true]:bg-ai-tint data-[active=true]:text-ai'
            : 'data-[active=true]:border-action data-[active=true]:bg-action-tint'
  return (
    <button
      type="button"
      aria-pressed={active}
      data-active={active}
      onClick={onClick}
      className={`rounded-full border border-line px-3 py-1 text-xs font-medium transition-colors ${tone}`}
    >
      {label}
    </button>
  )
}

/** The outcome each row states, as a text label a reader and a test can read. */
export function outcomeLabel(outcome: ApplicabilityOutcome): string {
  switch (outcome) {
    case 'Applies':
      return 'requirements.outcomes.Applies'
    case 'Conditional':
      return 'requirements.outcomes.Conditional'
    case 'Excluded':
      return 'requirements.outcomes.Excluded'
    default:
      return 'requirements.outcomes.Undetermined'
  }
}

/** A snapshot's review state, translated by its own key. */
export function reviewStateTranslation(state: string): { key: string; defaultValue: string } {
  switch (state) {
    case 'pending':
      return { key: 'requirements.reviewStates.pending', defaultValue: state }
    case 'in_review':
      return { key: 'requirements.reviewStates.in_review', defaultValue: state }
    case 'approved':
      return { key: 'requirements.reviewStates.approved', defaultValue: state }
    case 'rejected':
      return { key: 'requirements.reviewStates.rejected', defaultValue: state }
    case 'superseded':
      return { key: 'requirements.reviewStates.superseded', defaultValue: state }
    default:
      return { key: 'requirements.reviewStates.pending', defaultValue: state }
  }
}

/** A locator field's name, translated by its own key. */
export function locatorTranslation(field: string): string {
  switch (field) {
    case 'page':
      return 'requirements.locator.page'
    case 'clause':
      return 'requirements.locator.clause'
    case 'table':
      return 'requirements.locator.table'
    case 'row':
      return 'requirements.locator.row'
    case 'column':
      return 'requirements.locator.column'
    default:
      return 'requirements.locator.figure'
  }
}

/** One requirement: its outcome, reasons, method, criteria and evidence. */
function MatrixRowItem({
  row,
  onOpenEvidence,
}: {
  row: ApplicabilityRow
  onOpenEvidence: (evidenceId: string) => void
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  const evidenceIds = rowEvidenceIds(row)
  const statement = row.claim.statement ?? ''
  const method = methodText(row)
  const criteria = criteriaText(row)
  const locators = locatorText(row.locators[0]).join(' · ')

  return (
    <li className="rounded-md border border-line">
      <div className="flex flex-col gap-2 p-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-1">
          <p className="text-sm font-medium">{statement}</p>
          <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
            {row.claim.edition && <span>{t('requirements.row.edition')} {row.claim.edition}</span>}
            {method && <span>{t('requirements.row.method')} {method}</span>}
            {criteria && <span>{t('requirements.row.criteria')} {criteria}</span>}
            {locators && <span>{locators}</span>}
            {isCandidate(row) && <span className="text-warn-deep">{t('requirements.row.candidate')}</span>}
          </p>
          {row.outcome === 'Conditional' && row.triggers.length > 0 && (
            <p className="text-xs text-warn-deep">
              {t('requirements.row.trigger')} {row.triggers.map(triggerText).filter(Boolean).join('; ')}
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Badge
            variant="outline"
            data-outcome={row.outcome}
            className={outcomeBadgeClass(row.outcome)}
          >
            {t(outcomeLabel(row.outcome))}
          </Badge>
          <button
            type="button"
            aria-expanded={open}
            aria-controls={detailsId}
            onClick={() => setOpen((value) => !value)}
            className="rounded-sm p-1 text-muted-foreground hover:text-foreground"
            aria-label={open ? t('requirements.row.hideDetails') : t('requirements.row.showDetails')}
          >
            {open ? <ChevronDown className="h-4 w-4" aria-hidden="true" /> : <ChevronRight className="h-4 w-4" aria-hidden="true" />}
          </button>
        </div>
      </div>
      {open && (
        <div id={detailsId} className="space-y-3 border-t border-line-soft px-3 py-3">
          <section>
            <h5 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
              {t('requirements.row.reasons')}
            </h5>
            <ul className="mt-1 space-y-1 text-sm">
              {row.reasons.map((reason, index) => (
                <li key={`${reason.code}-${index}`}>
                  <ReasonText reason={reason} />
                </li>
              ))}
            </ul>
          </section>
          {row.acceptance.test_conditions && row.acceptance.test_conditions.length > 0 && (
            <section>
              <h5 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                {t('requirements.row.testConditions')}
              </h5>
              <ul className="mt-1 space-y-1 text-sm">
                {row.acceptance.test_conditions.map((condition, index) => (
                  <li key={index}>{typeof condition === 'string' ? condition : JSON.stringify(condition)}</li>
                ))}
              </ul>
            </section>
          )}
          {evidenceIds.length > 0 && (
            <section>
              <h5 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                {t('requirements.row.evidence')}
              </h5>
              <ul className="mt-1 flex flex-wrap gap-2">
                {evidenceIds.map((evidenceId) => (
                  <li key={evidenceId}>
                    <Button variant="outline" size="sm" onClick={() => onOpenEvidence(evidenceId)}>
                      <FileSearch className="h-3.5 w-3.5" aria-hidden="true" />
                      {evidenceId}
                    </Button>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </li>
  )
}

function outcomeBadgeClass(outcome: ApplicabilityOutcome): string {
  switch (outcome) {
    case 'Applies':
      return 'border-success text-success'
    case 'Excluded':
      return 'border-destructive text-destructive'
    case 'Conditional':
      return 'border-warn text-warn-deep'
    default:
      return 'border-ai text-ai'
  }
}

/** The corpus' recorded matrices, so an operator can return to one they read. */
function MatrixHistory({
  list,
  activeId,
  onOpen,
}: {
  list: MatrixList
  activeId: string | null
  onOpen: (matrixId: string) => void
}) {
  const { t } = useTranslation()
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Gavel className="h-4 w-4 text-ai" aria-hidden="true" />
          {t('requirements.history.title', { count: list.total })}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <ul className="space-y-1">
          {list.matrices.map((entry) => (
            <li key={entry.matrix_id}>
              <button
                type="button"
                onClick={() => onOpen(entry.matrix_id)}
                aria-current={entry.matrix_id === activeId ? 'true' : undefined}
                className="flex w-full flex-wrap items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-accent"
              >
                <span className="font-mono text-xs">{entry.matrix_id}</span>
                <span className="text-muted-foreground">
                  {[entry.profile?.drawing, entry.profile?.revision].filter(Boolean).join(' · ')}
                </span>
                <span className="ml-auto flex gap-1">
                  {APPLICABILITY_OUTCOMES.map((outcome) => (
                    <Badge key={outcome} variant="outline" className={outcomeBadgeClass(outcome)}>
                      {entry.outcome_counts?.[outcome] ?? 0}
                    </Badge>
                  ))}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  )
}
