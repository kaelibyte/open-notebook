import { useTranslation } from '@/lib/hooks/use-translation'
import {
  REQUIREMENT_REASON_KEYS,
  RequirementReasonKey,
} from '@/lib/utils/requirement-reasons'

/**
 * One reason a matrix row was decided as it was.
 *
 * The API states every reason with a code, the sentence it means, and — for
 * the reasons that name a value, an edition or an evidence record — the
 * specifics a reader has to act on ("the profile records no value for
 * `pressure`"). The translated sentence says what kind of obstacle it is; the
 * API's own sentence follows it, so that specificity is kept rather than
 * replaced by a generic line.
 */
export function ReasonText({
  reason,
}: {
  reason: { code: string; detail?: string }
}) {
  const { t } = useTranslation()
  const detail = typeof reason.detail === 'string' ? reason.detail.trim() : ''
  const known = reason.code in REQUIREMENT_REASON_KEYS
  if (!known) return <>{detail || reason.code}</>
  const summary = t(REQUIREMENT_REASON_KEYS[reason.code as RequirementReasonKey].code)
  if (!detail || detail === summary) return <>{summary}</>
  return (
    <>
      {summary}
      <span className="text-muted-foreground"> — {detail}</span>
    </>
  )
}
