'use client'

import { useState, useCallback, useRef, useEffect } from 'react'
import { toast } from 'sonner'
import { useTranslation } from '@/lib/hooks/use-translation'
import { getApiErrorMessage } from '@/lib/utils/error-handler'
import { searchApi } from '@/lib/api/search'
import { API_TIMEOUT_MS } from '@/lib/api/client'
import { AskStreamEvent } from '@/lib/types/search'
import { EvidenceView } from '@/lib/types/ontology'

interface AskModels {
  strategy: string
  answer: string
  finalAnswer: string
}

/**
 * Ask over the engineering ontology (`retrieval_mode: "ontology"`). The corpus
 * and the notebooks are mandatory: an empty scope is refused by the API rather
 * than read as the whole knowledge base, so this hook never widens one.
 */
export interface OntologyAskOptions {
  corpusId: string
  /** The pinned snapshot; omitted means the corpus' active one. */
  snapshotId?: string | null
  vector?: boolean
  limit?: number
}

interface AskOptions {
  /** Notebook ids to scope the search to; empty = whole knowledge base. */
  notebookIds?: string[]
  /** Ask the ontology instead of the knowledge base. */
  ontology?: OntologyAskOptions
}

interface StrategyData {
  reasoning: string
  searches: Array<{ term: string; instructions: string }>
}

interface AskState {
  isStreaming: boolean
  strategy: StrategyData | null
  answers: string[]
  finalAnswer: string | null
  error: string | null
  /** Ontology mode only: the evidence records the checked answer cites. */
  evidence: EvidenceView[]
  /** Ontology mode only: snapshot, scope and the citation check's rejections. */
  ontology: OntologyAnswer | null
}

/** The scope one ontology answer was read under, kept with the answer. */
export interface OntologyAnswerScope {
  corpusId: string
  notebookIds: string[]
  snapshotId: string
}

/**
 * An evidence record as an Ask answer lists it.
 *
 * The API sends the record itself (`EvidenceRow.as_dict()`), whose page,
 * clause, table cell and figure are separate fields; the viewer's normalized
 * `locator` is this module's own. A record that arrives without a locator gets
 * one from those fields, so nothing the API stated is dropped on the way in.
 */
function evidenceRecord(record: Record<string, unknown>): EvidenceView {
  const field = (name: string) => record[name]
  const locator =
    (record.locator as Record<string, unknown> | undefined) ??
    Object.fromEntries(
      ['page', 'printed_label', 'clause', 'table', 'row', 'row_label', 'column', 'figure', 'bbox'].filter(
        (name) => field(name) !== undefined && field(name) !== null,
      ).map((name) => [name, field(name)]),
    )
  return { ...(record as unknown as EvidenceView), locator, live: true }
}

/** The evidence report both ontology Ask routes return (issue #23). */
export interface OntologyAnswer {
  snapshotId: string
  scope: string[]
  evidence: EvidenceView[]
  rejected: Array<{ key: string; reason: string }>
  target: unknown
  warnings: string[]
  /**
   * The corpus, notebooks and snapshot this answer was read under. It is
   * fixed when the answer completes: a reader who then changes the controls
   * is still looking at this answer, and its citations still open under it.
   */
  answerScope: OntologyAnswerScope | null
}

// Idle watchdog for the SSE stream: if no bytes arrive for this long, treat the
// connection as dangling (e.g. a Docker/standalone proxy that doesn't propagate
// the "done" signal), abort the socket and end the loading state.
//
// This is an *idle* timeout — it is re-armed on every received chunk — not a
// wall-clock cap, so a slow-but-healthy stream never trips it. The window is
// aligned to the same budget as the API client (NEXT_PUBLIC_API_TIMEOUT_MS,
// default 10 min; 0 disables the timeout) so slow local models (Ollama, LM
// Studio) that legitimately take a while between events aren't cut off mid-stream.
const STREAM_IDLE_TIMEOUT_MS = API_TIMEOUT_MS

/** The evidence shape an ontology answer's `complete` event carries. */
interface OntologyEvidencePayload {
  corpus?: string
  snapshot_id?: string
  scope?: { notebooks?: string[] }
  evidence?: Array<Record<string, unknown>>
  rejected_citations?: Array<{ key?: string; reason?: string }>
  target?: unknown
  diagnostics?: { warnings?: string[] }
}

/**
 * Read one ontology answer's evidence report into the shape the viewer uses.
 *
 * The API already did the scope, the checks and the citation filtering; this
 * only names the fields the UI shows and keeps every rejection, so a citation
 * the server refused is visible instead of silently missing.
 */
export function ontologyReport(
  payload: OntologyEvidencePayload | undefined,
  options: AskOptions
): OntologyAnswer | null {
  if (!payload) return null
  const records = Array.isArray(payload.evidence) ? payload.evidence : []
  const evidence: EvidenceView[] = records.map(evidenceRecord)
  const snapshotId = payload.snapshot_id ?? options.ontology?.snapshotId ?? ''
  const notebooks = payload.scope?.notebooks ?? options.notebookIds ?? []
  const corpusId = payload.corpus ?? options.ontology?.corpusId ?? ''
  return {
    snapshotId,
    scope: notebooks,
    evidence,
    rejected: (payload.rejected_citations ?? [])
      .filter((item) => typeof item.key === 'string')
      .map((item) => ({ key: item.key as string, reason: item.reason ?? 'rejected' })),
    target: payload.target ?? null,
    warnings: payload.diagnostics?.warnings ?? [],
    answerScope: corpusId ? { corpusId, notebookIds: notebooks, snapshotId } : null,
  }
}

export function useAsk() {
  const { t } = useTranslation()
  const [state, setState] = useState<AskState>({
    isStreaming: false,
    strategy: null,
    answers: [],
    finalAnswer: null,
    error: null,
    evidence: [],
    ontology: null
  })
  const streamTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const abortControllerRef = useRef<AbortController | null>(null)
  const mountedRef = useRef(true)

  useEffect(() => {
    // Must be re-set on every mount: React Strict Mode mounts, unmounts and
    // remounts in development, and the cleanup below would otherwise leave this
    // false forever, making every mountedRef guard dead code.
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (streamTimeoutRef.current) {
        clearTimeout(streamTimeoutRef.current)
      }
      if (abortControllerRef.current) {
        abortControllerRef.current.abort()
      }
    }
  }, [])

  const clearStreamTimeout = useCallback(() => {
    if (streamTimeoutRef.current) {
      clearTimeout(streamTimeoutRef.current)
      streamTimeoutRef.current = null
    }
  }, [])

  // (Re)arm the idle watchdog. Called at stream start and on every received
  // chunk, so the timer only fires when the connection goes genuinely silent.
  // On fire it aborts the in-flight request (freeing the socket/reader — the
  // `catch` swallows the resulting AbortError) and clears the loading state.
  const armStreamTimeout = useCallback(() => {
    clearStreamTimeout()
    if (STREAM_IDLE_TIMEOUT_MS <= 0) return // 0 = watchdog disabled
    streamTimeoutRef.current = setTimeout(() => {
      abortControllerRef.current?.abort()
      if (mountedRef.current) {
        setState(prev => (prev.isStreaming ? { ...prev, isStreaming: false } : prev))
      }
    }, STREAM_IDLE_TIMEOUT_MS)
  }, [clearStreamTimeout])

  const stopStreaming = useCallback((finalAnswer?: string | null) => {
    clearStreamTimeout()
    if (mountedRef.current) {
      setState(prev => ({
        ...prev,
        isStreaming: false,
        ...(finalAnswer !== undefined ? { finalAnswer } : {})
      }))
    }
  }, [clearStreamTimeout])

  const sendAsk = useCallback(async (question: string, models: AskModels, options: AskOptions = {}) => {
    // Validate inputs
    if (!question.trim()) {
      toast.error(t('apiErrors.pleaseEnterQuestion'))
      return
    }

    if (!models.strategy || !models.answer || !models.finalAnswer) {
      toast.error(t('apiErrors.pleaseConfigureModels'))
      return
    }

    // Abort any previous in-flight request
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
    }
    abortControllerRef.current = new AbortController()
    const signal = abortControllerRef.current.signal

    // Reset state
    setState({
      isStreaming: true,
      strategy: null,
      answers: [],
      finalAnswer: null,
      error: null,
      evidence: [],
      ontology: null
    })

    // Arm the idle watchdog; it is re-armed on every received chunk below.
    armStreamTimeout()

    try {
      const response = await searchApi.askKnowledgeBase({
        question,
        strategy_model: models.strategy,
        answer_model: models.answer,
        final_answer_model: models.finalAnswer,
        ...(options.notebookIds && options.notebookIds.length > 0
          ? { notebook_ids: options.notebookIds }
          : {}),
        // Ontology mode is a per-request opt-in. The scope it names is the
        // one the request asked for, never a default: an empty notebook list
        // stays empty so the API refuses it instead of reading everything.
        ...(options.ontology
          ? {
              retrieval_mode: 'ontology' as const,
              corpus_id: options.ontology.corpusId,
              notebook_ids: options.notebookIds ?? [],
              // The Ask route reads the ontology vector option as `vector`;
              // `vector_discovery` is the Search route's name for it.
              vector: options.ontology.vector ?? false,
              ...(options.ontology.snapshotId ? { snapshot_id: options.ontology.snapshotId } : {}),
              ...(options.ontology.limit ? { limit: options.ontology.limit } : {})
            }
          : {})
      }, signal)

      if (!response) {
        stopStreaming()
        throw new Error('No response body received from server')
      }

      const reader = response.getReader()
      const decoder = new TextDecoder()
      let buffer = ''

      while (true) {
        const { done, value } = await reader.read()

        if (done) {
          break
        }

        // Activity on the connection — reset the idle watchdog.
        armStreamTimeout()

        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')

        // Keep the last incomplete line in buffer
        buffer = lines.pop() || ''

        for (const line of lines) {
          if (line.startsWith('data: ')) {
            try {
              const jsonStr = line.slice(6).trim()
              if (!jsonStr) continue

              const data: AskStreamEvent = JSON.parse(jsonStr)

              if (data.type === 'strategy') {
                setState(prev => ({
                  ...prev,
                  strategy: {
                    reasoning: data.reasoning || '',
                    searches: data.searches || []
                  }
                }))
              } else if (data.type === 'answer') {
                setState(prev => ({
                  ...prev,
                  answers: [...prev.answers, data.content || '']
                }))
              } else if (data.type === 'final_answer') {
                stopStreaming(data.content || '')
              } else if (data.type === 'complete') {
                stopStreaming(data.final_answer ?? undefined)
                if (data.evidence) {
                  const report = ontologyReport(data.evidence, options)
                  if (report && mountedRef.current) {
                    setState(prev => ({ ...prev, evidence: report.evidence, ontology: report }))
                  }
                }
              } else if (data.type === 'error') {
                stopStreaming()
                throw new Error(data.message || 'Stream error occurred')
              }
            } catch (e) {
              if (e instanceof SyntaxError) {
                console.error('Error parsing SSE data:', e, 'Line:', line)
                // Don't throw - continue processing other lines
              } else {
                stopStreaming()
                throw e
              }
            }
          }
        }
      }

      // Stream ended normally — clear the safety timeout
      stopStreaming()

    } catch (error) {
      // If aborted by the safety timeout, don't show an error toast
      if (error instanceof DOMException && error.name === 'AbortError') {
        return
      }

      const err = error as { message?: string }
      const errorMessage = err.message || 'An unexpected error occurred'
      console.error('Ask error:', error)

      if (mountedRef.current) {
        setState(prev => ({
          ...prev,
          isStreaming: false,
          error: errorMessage
        }))
      }

      toast.error(t('apiErrors.askFailed'), {
        description: getApiErrorMessage(errorMessage, (key) => t(key))
      })
    }
  }, [t, stopStreaming, armStreamTimeout])

  const reset = useCallback(() => {
    clearStreamTimeout()
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
      abortControllerRef.current = null
    }
    setState({
      isStreaming: false,
      strategy: null,
      answers: [],
      finalAnswer: null,
      error: null,
      evidence: [],
      ontology: null
    })
  }, [clearStreamTimeout])

  return {
    ...state,
    sendAsk,
    reset
  }
}
