'use client'

import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { AlertTriangle as CitationWarning, CheckCircle, Sparkles, Lightbulb, ChevronDown, FileSearch } from 'lucide-react'
import { useState } from 'react'
import { MarkdownRenderer } from '@/components/ui/markdown-renderer'
import { convertReferencesToMarkdownLinks, createEvidenceAwareLinkComponent } from '@/lib/utils/source-references'
import { useModalManager } from '@/lib/hooks/use-modal-manager'
import { useTranslation } from '@/lib/hooks/use-translation'
import { locatorText } from '@/lib/utils/ontology'
import { OntologyScope } from '@/lib/types/ontology'
import { OntologyAnswer } from '@/lib/hooks/use-ask'
import { EvidenceViewer, useLocatorLabels } from '@/components/ontology/EvidenceViewer'
import { Button } from '@/components/ui/button'
import { toast } from 'sonner'

interface StrategyData {
  reasoning: string
  searches: Array<{ term: string; instructions: string }>
}

interface StreamingResponseProps {
  isStreaming: boolean
  strategy: StrategyData | null
  answers: string[]
  finalAnswer: string | null
  /**
   * Ontology mode: the corpus the answer was retrieved from, so an evidence
   * citation opens under the scope that answer was given, and the evidence
   * report both ontology Ask routes return.
   */
  ontology?: { corpusId: string; notebookIds: string[] } | null
  ontologyAnswer?: OntologyAnswer | null
}

export function StreamingResponse({
  isStreaming,
  strategy,
  answers,
  finalAnswer,
  ontology = null,
  ontologyAnswer = null
}: StreamingResponseProps) {
  const [strategyOpen, setStrategyOpen] = useState(false)
  const [answersOpen, setAnswersOpen] = useState(false)
  const [openEvidence, setOpenEvidence] = useState<string | null>(null)
  const { openModal } = useModalManager()
  const { t } = useTranslation()

  // The scope an ontology citation opens under is the answer's own: the
  // corpus asked and the notebooks selected, with the snapshot the API
  // pinned. It is never widened to every notebook.
  // The answer's own scope wins: once it has completed it stays on screen
  // while the reader may change the controls, and its citations must open the
  // snapshot and notebooks they were read under, not the new selection.
  const evidenceScope: OntologyScope | null = ontologyAnswer?.answerScope
    ? {
        corpusId: ontologyAnswer.answerScope.corpusId,
        notebookIds: ontologyAnswer.answerScope.notebookIds,
        snapshotId: ontologyAnswer.answerScope.snapshotId || null
      }
    : ontology
      ? {
          corpusId: ontology.corpusId,
          notebookIds: ontology.notebookIds,
          snapshotId: null
        }
      : null

  const handleReferenceClick = (type: string, id: string) => {
    const modalType = type === 'source_insight' ? 'insight' : type as 'source' | 'note' | 'insight'

    try {
      openModal(modalType, id)
      // Note: The modal system uses URL parameters and doesn't throw errors for missing items.
      // The modal component itself will handle displaying "not found" states.
      // This try-catch is here for future enhancements or unexpected errors.
    } catch {
      const typeLabel = type === 'source_insight' ? 'insight' : type
      toast.error(t('common.itemNotFound', { type: typeLabel }))
    }
  }

  if (!strategy && !answers.length && !finalAnswer && !isStreaming) {
    return null
  }

  return (
    <div
      className="space-y-4 mt-6"
      role="region"
      aria-label={t('common.accessibility.askResponse')}
      aria-live="polite"
      aria-busy={isStreaming}
    >
      {/* Strategy Section - Collapsible */}
      {strategy && (
        <Collapsible open={strategyOpen} onOpenChange={setStrategyOpen}>
          <Card>
            <CardHeader>
              <CollapsibleTrigger className="flex items-center justify-between w-full hover:opacity-80">
                <CardTitle className="text-base flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-ai" />
                  {t('common.strategy')}
                </CardTitle>
                <ChevronDown className={`h-4 w-4 transition-transform ${strategyOpen ? 'rotate-180' : ''}`} />
              </CollapsibleTrigger>
            </CardHeader>
            <CollapsibleContent>
              <CardContent className="space-y-3 pt-0">
                <div>
                  <p className="text-sm text-muted-foreground mb-2">{t('common.reasoning')}:</p>
                  <p className="text-sm">{strategy.reasoning}</p>
                </div>
                {strategy.searches.length > 0 && (
                  <div>
                    <p className="text-sm text-muted-foreground mb-2">{t('common.searchTerms')}:</p>
                    <div className="space-y-2">
                      {strategy.searches.map((search, i) => (
                        <div key={i} className="flex items-start gap-2">
                          <Badge variant="outline" className="mt-0.5 font-mono text-[11px]">{i + 1}</Badge>
                          <div className="flex-1">
                            <p className="text-sm font-medium">{search.term}</p>
                            <p className="text-xs text-muted-foreground">{search.instructions}</p>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </CardContent>
            </CollapsibleContent>
          </Card>
        </Collapsible>
      )}

      {/* Individual Answers Section - Collapsible */}
      {answers.length > 0 && (
        <Collapsible open={answersOpen} onOpenChange={setAnswersOpen}>
          <Card>
            <CardHeader>
              <CollapsibleTrigger className="flex items-center justify-between w-full hover:opacity-80">
                <CardTitle className="text-base flex items-center gap-2">
                  <Lightbulb className="h-4 w-4 text-ai" />
                  {t('common.individualAnswers', { count: answers.length })}
                </CardTitle>
                <ChevronDown className={`h-4 w-4 transition-transform ${answersOpen ? 'rotate-180' : ''}`} />
              </CollapsibleTrigger>
            </CardHeader>
            <CollapsibleContent>
              <CardContent className="space-y-2 pt-0">
                {answers.map((answer, i) => (
                  <div key={i} className="p-3 rounded-md bg-muted">
                    <p className="text-sm">{answer}</p>
                  </div>
                ))}
              </CardContent>
            </CollapsibleContent>
          </Card>
        </Collapsible>
      )}

      {/* Final Answer Section - Always Open */}
      {finalAnswer && (
        <Card className="border-ai">
          <CardHeader>
            <CardTitle className="text-base flex items-center gap-2">
              <CheckCircle className="h-4 w-4 text-ai" />
              {t('common.finalAnswer')}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <FinalAnswerContent
              content={finalAnswer}
              onReferenceClick={handleReferenceClick}
              onEvidenceClick={evidenceScope ? setOpenEvidence : undefined}
            />
          </CardContent>
        </Card>
      )}

      {ontologyAnswer && <OntologyEvidence report={ontologyAnswer} onOpenEvidence={setOpenEvidence} />}

      {evidenceScope && (
        <EvidenceViewer
          evidenceId={openEvidence}
          scope={evidenceScope}
          open={Boolean(openEvidence)}
          onOpenChange={(next) => {
            if (!next) setOpenEvidence(null)
          }}
        />
      )}

      {/* Loading Indicator */}
      {isStreaming && !finalAnswer && (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <LoadingSpinner size="sm" />
          <span>{t('searchPage.processingQuestion')}</span>
        </div>
      )}
    </div>
  )
}

// Helper component to render final answer with clickable references
function FinalAnswerContent({
  content,
  onReferenceClick,
  onEvidenceClick
}: {
  content: string
  onReferenceClick: (type: string, id: string) => void
  onEvidenceClick?: (evidenceId: string) => void
}) {
  // Structured ontology citations are converted before the record references:
  // convertReferencesToMarkdownLinks does that first internally, so the record
  // pass never reads an `ontology_evidence` key as a note or source id.
  const markdownWithLinks = convertReferencesToMarkdownLinks(content)

  const { t } = useTranslation()

  // Create custom link component
  const LinkComponent = createEvidenceAwareLinkComponent(
    onReferenceClick,
    onEvidenceClick ?? ((evidenceId: string) => toast.error(t('requirements.answer.evidenceUnavailable', { id: evidenceId })))
  )

  return (
    <MarkdownRenderer components={{
      a: LinkComponent
    }}>
      {markdownWithLinks}
    </MarkdownRenderer>
  )
}

/** The evidence report an ontology answer returns, with each citation openable. */
function OntologyEvidence({
  report,
  onOpenEvidence
}: {
  report: OntologyAnswer
  onOpenEvidence: (evidenceId: string) => void
}) {
  const { t } = useTranslation()
  const labels = useLocatorLabels()
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base flex items-center gap-2">
          <FileSearch className="h-4 w-4 text-ai" />
          {t('requirements.answer.evidenceTitle', { count: report.evidence.length })}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {report.evidence.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t('requirements.answer.noEvidence')}</p>
        ) : (
          <ol className="space-y-2">
            {report.evidence.map((item, index) => (
              <li key={item.evidence_id} className="rounded-md border border-line p-3">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 space-y-1">
                    <p className="text-sm font-medium">
                      <span className="mr-2 font-mono text-xs text-muted-foreground">[{index + 1}]</span>
                      {item.statement}
                    </p>
                    <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
                      {item.edition && <span>{item.edition}</span>}
                      <span>{locatorText(item.locator, labels).join(' · ')}</span>
                    </p>
                  </div>
                  <Button variant="outline" size="sm" onClick={() => onOpenEvidence(item.evidence_id)}>
                    <FileSearch className="h-3.5 w-3.5" aria-hidden="true" />
                    {t('requirements.answer.openEvidence')}
                  </Button>
                </div>
              </li>
            ))}
          </ol>
        )}
        {report.rejected.length > 0 && (
          <div role="status" className="rounded-md bg-warn-tint p-3 text-xs text-warn-deep">
            <p className="flex items-center gap-2 font-medium">
              <CitationWarning className="h-4 w-4" aria-hidden="true" />
              {t('requirements.answer.rejectedTitle', { count: report.rejected.length })}
            </p>
            <ul className="mt-1 space-y-0.5">
              {report.rejected.map((item) => (
                <li key={item.key} className="font-mono">
                  {item.key} — {item.reason}
                </li>
              ))}
            </ul>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
