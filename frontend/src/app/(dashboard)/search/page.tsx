'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { useTranslation } from '@/lib/hooks/use-translation'
import { AppShell } from '@/components/layout/AppShell'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Button } from '@/components/ui/button'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import { Label } from '@/components/ui/label'
import { Checkbox } from '@/components/ui/checkbox'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Search, ChevronDown, AlertCircle, Settings, Save, MessageCircleQuestion, ClipboardList, Loader2, Orbit } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { ontologyApi } from '@/lib/api/ontology'
import { OntologyCorpus } from '@/lib/types/ontology'
import { useSearch } from '@/lib/hooks/use-search'
import { useAsk } from '@/lib/hooks/use-ask'
import { useModelDefaults, useModels } from '@/lib/hooks/use-models'
import { useModalManager } from '@/lib/hooks/use-modal-manager'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { StreamingResponse } from '@/components/search/StreamingResponse'
import { AdvancedModelsDialog } from '@/components/search/AdvancedModelsDialog'
import { SaveToNotebooksDialog } from '@/components/search/SaveToNotebooksDialog'
import { NotebookScopeSelector } from '@/components/search/NotebookScopeSelector'
import { RequirementsWorkspace } from '@/components/ontology/RequirementsWorkspace'
import { ReviewQueue } from '@/components/ontology/ReviewQueue'
import {
  graphAvailable,
  modeFromParam,
  OntologyGraphWorkbench,
  type GraphViewParams,
} from '@/components/ontology/graph/OntologyGraphWorkbench'

type SearchTab = 'ask' | 'search' | 'requirements' | 'graph'

/**
 * The tab a URL names. Requirements mode is opt-in per visit: without the
 * parameter — or with the ontology feature off on the deployment — the page is
 * exactly the Ask and Search page it has always been.
 */
export function tabFromSearchParams(params: { get(name: string): string | null } | null): SearchTab {
  const rawMode = params?.get('mode')
  if (rawMode === 'requirements') return 'requirements'
  if (rawMode === 'graph') return 'graph'
  return rawMode === 'search' ? 'search' : 'ask'
}

/** The graph view a URL states: its mode, focus, depth and lens. */
export function graphParamsFromSearchParams(params: { get(name: string): string | null } | null): GraphViewParams {
  const rawDepth = params?.get('depth')
  return {
    mode: modeFromParam(params?.get('graph') ?? null),
    focus: params?.get('focus') ?? null,
    depth: rawDepth === '2' ? 2 : 1,
    query: params?.get('lens') ?? '',
  }
}

/**
 * Whether the Ask controls may run.
 *
 * Keyword and graph retrieval in ontology mode need no embedding model, so
 * Requirements mode with a named corpus can ask without one; the ordinary Ask
 * still requires an embedding model, and Requirements mode with no corpus
 * cannot ask at all (it would be sent as an ordinary question).
 */
/** How a corpus is named in the picker: its label, or its key when it has none. */
export function corpusLabel(corpus: OntologyCorpus): string {
  return corpus.label ?? corpus.corpusId
}

export function askAvailability(
  hasEmbeddingModel: boolean,
  requirementsEnabled: boolean,
  corpusId: string,
): boolean {
  const asksFromOntology = requirementsEnabled && Boolean(corpusId.trim())
  return hasEmbeddingModel || asksFromOntology
}

export default function SearchPage() {
  const { t } = useTranslation()
  // URL params
  const searchParams = useSearchParams()
  const urlQuery = searchParams?.get('q') || ''
  const rawMode = searchParams?.get('mode')
  const urlMode = rawMode === 'search' ? 'search' : 'ask'

  // Ontology mode (#24) is an explicit opt-in on the page: the corpus it reads
  // is stated, never inferred from the notebooks, and the feature is on only
  // when the deployment registered the routes.
  // A URL that opens the Requirements or Graph view is already a statement
  // that ontology mode is wanted; without this the graph view would open with
  // its tab hidden and nothing rendered.
  const [requirementsEnabled, setRequirementsEnabled] = useState(
    rawMode === 'requirements' || rawMode === 'graph',
  )
  const [corpusId, setCorpusId] = useState(searchParams?.get('corpus') ?? '')
  const [reviewSnapshot, setReviewSnapshot] = useState(searchParams?.get('snapshot') ?? '')
  const [matrixId, setMatrixId] = useState<string | null>(searchParams?.get('matrix'))

  // Tab state (controlled)
  const [activeTab, setActiveTab] = useState<SearchTab>(() => tabFromSearchParams(searchParams))
  // The graph view's own controls, kept in state so a reader can move between
  // the tab and the other tabs without losing what they were looking at.
  const [graphParams, setGraphParams] = useState<GraphViewParams>(() => graphParamsFromSearchParams(searchParams))

  // Search state
  const [searchQuery, setSearchQuery] = useState(urlMode === 'search' ? urlQuery : '')
  const [searchType, setSearchType] = useState<'text' | 'vector'>('text')
  const [searchSources, setSearchSources] = useState(true)
  const [searchNotes, setSearchNotes] = useState(true)

  // Notebook scope shared by Ask and Search; empty = whole knowledge base (#574, #87)
  const [scopeNotebookIds, setScopeNotebookIds] = useState<string[]>([])

  // Ask state
  const [askQuestion, setAskQuestion] = useState(urlMode === 'ask' ? urlQuery : '')

  // Advanced models dialog
  const [showAdvancedModels, setShowAdvancedModels] = useState(false)
  const [customModels, setCustomModels] = useState<{
    strategy: string
    answer: string
    finalAnswer: string
  } | null>(null)

  // Save to notebooks dialog
  const [showSaveDialog, setShowSaveDialog] = useState(false)

  // Hooks
  const searchMutation = useSearch()
  const ask = useAsk()
  const { data: modelDefaults, isLoading: modelsLoading } = useModelDefaults()
  const { data: availableModels } = useModels()
  const { openModal } = useModalManager()

  const modelNameById = useMemo(() => {
    if (!availableModels) {
      return new Map<string, string>()
    }
    return new Map(availableModels.map((model) => [model.id, model.name]))
  }, [availableModels])

  const resolveModelName = (id?: string | null) => {
    if (!id) return t('searchPage.notSet')
    return modelNameById.get(id) ?? id
  }

  const hasEmbeddingModel = !!modelDefaults?.default_embedding_model
  // The graph tab exists only with the ontology mode on and a corpus named:
  // the corpus is what an ontology read is scoped to, and an unnamed one is
  // a refusal from the API rather than an empty picture.
  const showGraphTab = graphAvailable(requirementsEnabled, corpusId)
  const canAsk = askAvailability(hasEmbeddingModel, requirementsEnabled, corpusId)

  // Ask runs on the tools model; like the backend, fall back to the chat model when none is set
  const defaultAskModel = modelDefaults?.default_tools_model || modelDefaults?.default_chat_model || ''

  // Track if we've already auto-triggered from URL params
  const hasAutoTriggeredRef = useRef(false)
  const lastUrlParamsRef = useRef({ q: '', mode: '' })

  const handleSearch = useCallback(() => {
    if (!searchQuery.trim()) return

    searchMutation.mutate({
      query: searchQuery,
      type: searchType,
      limit: 100,
      search_sources: searchSources,
      search_notes: searchNotes,
      minimum_score: 0.2,
      ...(scopeNotebookIds.length > 0 ? { notebook_ids: scopeNotebookIds } : {})
    })
  }, [searchQuery, searchType, searchSources, searchNotes, scopeNotebookIds, searchMutation])

  const handleKeyPress = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter') {
      handleSearch()
    }
  }

  const handleAsk = useCallback(() => {
    if (!askQuestion.trim() || !defaultAskModel) return
    // Requirements mode answers from the ontology, which a corpus names. With
    // the field empty the question would otherwise become an ordinary search
    // over the whole knowledge base, so it is refused instead.
    if (requirementsEnabled && !corpusId.trim()) {
      toast.error(t('requirements.scope.mandatory'))
      return
    }

    const models = customModels || {
      strategy: defaultAskModel,
      answer: defaultAskModel,
      finalAnswer: defaultAskModel
    }

    ask.sendAsk(askQuestion, models, {
      notebookIds: scopeNotebookIds,
      // Requirements mode answers from the ontology: the corpus is named
      // explicitly, and the notebooks stay exactly what was selected (an
      // empty selection is refused by the API, never widened).
      ...(requirementsEnabled && corpusId.trim()
        ? {
            ontology: {
              corpusId: corpusId.trim(),
              snapshotId: reviewSnapshot.trim() || null,
            },
          }
        : {}),
    })
  }, [askQuestion, defaultAskModel, customModels, scopeNotebookIds, requirementsEnabled, corpusId, reviewSnapshot, ask])

  // Auto-trigger search/ask when arriving with URL params
  useEffect(() => {
    // Skip if already triggered or no query, and in requirements mode there
    // is no query to run.
    if (hasAutoTriggeredRef.current || !urlQuery) return

    // Wait for models to load before triggering ask
    if (urlMode === 'ask' && modelsLoading) return

    if (urlMode === 'search') {
      handleSearch()
      hasAutoTriggeredRef.current = true
    } else if (urlMode === 'ask' && defaultAskModel) {
      handleAsk()
      hasAutoTriggeredRef.current = true
    }
  }, [urlQuery, urlMode, modelsLoading, defaultAskModel, handleSearch, handleAsk])

  // Handle URL param changes while on page (e.g., from command palette again)
  useEffect(() => {
    const currentQ = searchParams?.get('q') || ''
    const currentMode = tabFromSearchParams(searchParams)

    // Check if URL params have changed
    if (currentQ !== lastUrlParamsRef.current.q || currentMode !== lastUrlParamsRef.current.mode) {
      lastUrlParamsRef.current = { q: currentQ, mode: currentMode }

      if (currentQ) {
        // Update state based on mode
        if (currentMode === 'search') {
          setSearchQuery(currentQ)
          setActiveTab('search')
          // Reset trigger flag so we auto-trigger with new params
          hasAutoTriggeredRef.current = false
        } else {
          setAskQuestion(currentQ)
          setActiveTab('ask')
          hasAutoTriggeredRef.current = false
        }
      }
    }
  }, [searchParams])

  return (
    <AppShell>
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-4xl px-6 py-7 lg:px-8">
        <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
          <h1 className="font-display text-[2rem] font-bold leading-tight tracking-[-0.03em]">{t('searchPage.askAndSearch')}</h1>
          <label htmlFor="ontology-mode" className="flex items-center gap-2 rounded-full border border-line px-3 py-1.5 text-xs">
            <Checkbox
              id="ontology-mode"
              checked={requirementsEnabled}
              onCheckedChange={(checked) => {
                const next = checked === true
                setRequirementsEnabled(next)
                setActiveTab(next ? 'requirements' : 'ask')
              }}
            />
            <span>{t('requirements.enable')}</span>
          </label>
        </div>

        {requirementsEnabled && (
          <div className="mb-4">
            <OntologyScopeControls
              corpusId={corpusId}
              onCorpusChange={setCorpusId}
              snapshot={reviewSnapshot}
              onSnapshotChange={setReviewSnapshot}
              notebookIds={scopeNotebookIds}
              onNotebookIdsChange={setScopeNotebookIds}
              disabled={ask.isStreaming}
            />
          </div>
        )}

        <Tabs value={activeTab} onValueChange={(v) => setActiveTab(v as SearchTab)} className="w-full space-y-6">
          <TabsList aria-label={t('common.accessibility.searchKB')} className={`grid w-full gap-1 rounded-full border border-line bg-surface-recessed p-1 ${showGraphTab ? 'max-w-3xl grid-cols-4' : requirementsEnabled ? 'max-w-2xl grid-cols-3' : 'max-w-md grid-cols-2'}`}>
            <TabsTrigger value="ask" className="rounded-full border-0 data-[state=active]:bg-surface data-[state=active]:shadow-soft">
              <MessageCircleQuestion className="h-4 w-4" />
              {t('searchPage.askBeta')}
            </TabsTrigger>
            <TabsTrigger value="search" className="rounded-full border-0 data-[state=active]:bg-surface data-[state=active]:shadow-soft">
              <Search className="h-4 w-4" />
              {t('searchPage.search')}
            </TabsTrigger>
            {requirementsEnabled && (
              <TabsTrigger value="requirements" className="rounded-full border-0 data-[state=active]:bg-surface data-[state=active]:shadow-soft">
                <ClipboardList className="h-4 w-4" />
                {t('requirements.tab')}
              </TabsTrigger>
            )}
            {showGraphTab && (
              <TabsTrigger value="graph" className="rounded-full border-0 data-[state=active]:bg-surface data-[state=active]:shadow-soft">
                <Orbit className="h-4 w-4" />
                {t('graph.tab')}
              </TabsTrigger>
            )}
          </TabsList>

          <TabsContent value="ask" className="mt-6">
            <Card className="relative overflow-hidden">
              <CardHeader>
                <CardTitle className="text-lg">{t('searchPage.askYourKb')}</CardTitle>
                <p className="text-sm text-muted-foreground">
                  {t('searchPage.askYourKbDesc')}
                </p>
              </CardHeader>
              <CardContent className="space-y-4">
                {/* Question Input */}
                <div className="space-y-2">
                  <Label htmlFor="ask-question">{t('searchPage.question')}</Label>
                  <Textarea
                    id="ask-question"
                    name="ask-question"
                    placeholder={t('searchPage.enterQuestionPlaceholder')}
                    value={askQuestion}
                    onChange={(e) => setAskQuestion(e.target.value)}
                    onKeyDown={(e) => {
                      // Submit on Cmd/Ctrl+Enter
                      if (
                        canAsk &&
                        (e.metaKey || e.ctrlKey) &&
                        e.key === 'Enter' &&
                        !ask.isStreaming &&
                        askQuestion.trim()
                      ) {
                        e.preventDefault()
                        handleAsk()
                      }
                    }}
                    disabled={ask.isStreaming}
                    rows={3}
                    aria-label={t('common.accessibility.enterQuestion')}
                  />
                  {canAsk && (
                    <p className="text-xs text-muted-foreground">{t('searchPage.pressToSubmit')}</p>
                  )}
                </div>

                {/* Notebook scope — the ontology scope is stated above the tabs */}
                <NotebookScopeSelector
                  selectedIds={scopeNotebookIds}
                  onChange={setScopeNotebookIds}
                  disabled={ask.isStreaming}
                />

                {/* Models Display */}
                {!canAsk ? (
                  <div className="flex items-center gap-2 p-3 text-sm text-warn bg-warn-tint rounded-md">
                    <AlertCircle className="h-4 w-4" />
                    <span>{t('searchPage.noEmbeddingModel')}</span>
                  </div>
                ) : (
                  <>
                    <div className="space-y-2">
                      <div className="flex items-center justify-between">
                        <Label className="text-xs text-muted-foreground">
                          {customModels ? t('searchPage.usingCustomModels') : t('searchPage.usingDefaultModels')}
                        </Label>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => setShowAdvancedModels(true)}
                          disabled={ask.isStreaming}
                          className="h-auto py-1 px-2"
                        >
                          <Settings className="h-3 w-3 mr-1" />
                          {t('searchPage.advanced')}
                        </Button>
                      </div>
                      <div className="flex gap-2 text-xs flex-wrap">
                        <Badge variant="secondary" className="font-mono text-[11px]">
                          {t('searchPage.strategy')}: {resolveModelName(customModels?.strategy || defaultAskModel)}
                        </Badge>
                        <Badge variant="secondary" className="font-mono text-[11px]">
                          {t('searchPage.answer')}: {resolveModelName(customModels?.answer || defaultAskModel)}
                        </Badge>
                        <Badge variant="secondary" className="font-mono text-[11px]">
                          {t('searchPage.final')}: {resolveModelName(customModels?.finalAnswer || defaultAskModel)}
                        </Badge>
                      </div>
                    </div>

                    <div className="flex flex-col justify-end gap-2 sm:flex-row">
                      <Button
                        onClick={handleAsk}
                        disabled={ask.isStreaming || !askQuestion.trim()}
                        className="w-full sm:w-auto sm:min-w-40"
                      >
                        {ask.isStreaming ? (
                          <>
                            <LoadingSpinner size="sm" className="mr-2" />
                            {t('searchPage.processing')}
                          </>
                        ) : (
                          t('searchPage.ask')
                        )}
                      </Button>

                      {ask.finalAnswer && (
                        <Button
                          variant="outline"
                          onClick={() => setShowSaveDialog(true)}
                          className="w-full"
                        >
                          <Save className="h-4 w-4 mr-2" />
                          {t('searchPage.saveToNotebooks')}
                        </Button>
                      )}
                    </div>
                  </>
                )}

                {/* Streaming Response */}
                <StreamingResponse
                  isStreaming={ask.isStreaming}
                  strategy={ask.strategy}
                  answers={ask.answers}
                  finalAnswer={ask.finalAnswer}
                  ontology={requirementsEnabled && corpusId.trim() ? { corpusId: corpusId.trim(), notebookIds: scopeNotebookIds } : null}
                  ontologyAnswer={ask.ontology}
                />

                {/* Advanced Models Dialog */}
                <AdvancedModelsDialog
                  open={showAdvancedModels}
                  onOpenChange={setShowAdvancedModels}
                  defaultModels={{
                    strategy: customModels?.strategy || defaultAskModel,
                    answer: customModels?.answer || defaultAskModel,
                    finalAnswer: customModels?.finalAnswer || defaultAskModel
                  }}
                  onSave={setCustomModels}
                />

                {/* Save to Notebooks Dialog */}
                {ask.finalAnswer && (
                  <SaveToNotebooksDialog
                    open={showSaveDialog}
                    onOpenChange={setShowSaveDialog}
                    question={askQuestion}
                    answer={ask.finalAnswer}
                  />
                )}
              </CardContent>
            </Card>
          </TabsContent>

          <TabsContent value="search" className="mt-6">
            <Card>
              <CardHeader>
                <CardTitle className="text-lg">{t('searchPage.search')}</CardTitle>
                <p className="text-sm text-muted-foreground">
                  {t('searchPage.searchDesc')}
                </p>
              </CardHeader>
              <CardContent className="space-y-4">
                {/* Search Input */}
                <div className="space-y-2">
                  <Label htmlFor="search-query" className="sr-only">
                    {t('searchPage.search')}
                  </Label>
                  <div className="flex flex-col sm:flex-row gap-2">
                    <Input
                      id="search-query"
                      name="search-query"
                      placeholder={t('searchPage.enterSearchPlaceholder')}
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      onKeyPress={handleKeyPress}
                      disabled={searchMutation.isPending}
                      className="flex-1"
                      aria-label={t('common.accessibility.enterSearch')}
                      autoComplete="off"
                    />
                    <Button
                      onClick={handleSearch}
                      disabled={searchMutation.isPending || !searchQuery.trim()}
                      aria-label={t('common.accessibility.searchKBBtn')}
                      className="w-full sm:w-auto"
                    >
                      {searchMutation.isPending ? (
                        <LoadingSpinner size="sm" />
                      ) : (
                        <Search className="h-4 w-4 mr-2" />
                      )}
                      {t('searchPage.search')}
                    </Button>
                  </div>
                  <p className="text-xs text-muted-foreground">{t('searchPage.pressToSearch')}</p>
                  {searchType === 'vector' ? (
                    <p className="text-xs text-muted-foreground">{t('searchPage.searchCoverageVector')}</p>
                  ) : (
                    <p className="text-xs text-muted-foreground">{t('searchPage.searchCoverageText')}</p>
                  )}
                </div>

                {/* Search Options */}
                <div className="space-y-4">
                  {/* Notebook scope */}
                  <NotebookScopeSelector
                    selectedIds={scopeNotebookIds}
                    onChange={setScopeNotebookIds}
                    disabled={searchMutation.isPending}
                  />

                  {/* Search Type */}
                  <div className="space-y-2" role="group" aria-labelledby="search-type-label">
                    <span id="search-type-label" className="text-sm font-medium leading-none">{t('searchPage.searchType')}</span>
                    {!hasEmbeddingModel && (
                      <div className="flex items-center gap-2 text-sm text-warn">
                        <AlertCircle className="h-4 w-4" />
                        <span>{t('searchPage.vectorSearchWarning')}</span>
                      </div>
                    )}
                    <RadioGroup
                      name="search-type"
                      value={searchType}
                      onValueChange={(value: 'text' | 'vector') => setSearchType(value)}
                      disabled={modelsLoading || searchMutation.isPending}
                    >
                      <div className="flex items-center space-x-2">
                        <RadioGroupItem value="text" id="text" />
                        <Label htmlFor="text" className="font-normal cursor-pointer">
                          {t('searchPage.textSearch')}
                        </Label>
                      </div>
                      <div className="flex items-center space-x-2">
                        <RadioGroupItem
                          value="vector"
                          id="vector"
                          disabled={!hasEmbeddingModel || searchMutation.isPending}
                        />
                        <Label
                          htmlFor="vector"
                          className={`font-normal ${!hasEmbeddingModel ? 'text-muted-foreground cursor-not-allowed' : 'cursor-pointer'}`}
                        >
                          {t('searchPage.vectorSearch')}
                        </Label>
                      </div>
                    </RadioGroup>
                  </div>

                  {/* Search Locations */}
                  <div className="space-y-2" role="group" aria-labelledby="search-in-label">
                    <span id="search-in-label" className="text-sm font-medium leading-none">{t('searchPage.searchIn')}</span>
                    <div className="space-y-2">
                      <div className="flex items-center space-x-2">
                        <Checkbox
                          id="sources"
                          name="sources"
                          checked={searchSources}
                          onCheckedChange={(checked) => setSearchSources(checked as boolean)}
                          disabled={searchMutation.isPending}
                        />
                        <Label htmlFor="sources" className="font-normal cursor-pointer">
                          {t('searchPage.searchSources')}
                        </Label>
                      </div>
                      <div className="flex items-center space-x-2">
                        <Checkbox
                          id="notes"
                          name="notes"
                          checked={searchNotes}
                          onCheckedChange={(checked) => setSearchNotes(checked as boolean)}
                          disabled={searchMutation.isPending}
                        />
                        <Label htmlFor="notes" className="font-normal cursor-pointer">
                          {t('searchPage.searchNotes')}
                        </Label>
                      </div>
                    </div>
                  </div>
                </div>

                {/* Search Results */}
                {searchMutation.data && (
                  <div className="mt-6 space-y-3">
                    <div className="flex items-center justify-between">
                      <h3 className="text-sm font-medium">
                        {t('searchPage.resultsFound', { count: searchMutation.data.total_count })}
                      </h3>
                      <Badge variant="outline">{searchMutation.data.search_type === 'text' ? t('searchPage.textSearch') : t('searchPage.vectorSearch')}</Badge>
                    </div>

                    {searchMutation.data.results.length === 0 ? (
                      <Card>
                        <CardContent className="pt-6 text-center text-muted-foreground">
                          {t('searchPage.noResultsFor', { query: searchQuery })}
                        </CardContent>
                      </Card>
                    ) : (
                      <div className="space-y-2">
                        {searchMutation.data.results.map((result, index) => {
                          const [type, id] = result.id.split(':')
                          const modalType = type === 'source_insight' ? 'insight' : type as 'source' | 'note' | 'insight'

                          return (
                          <Card key={index} className="transition-shadow hover:shadow-lift">
                            <CardContent className="pt-4">
                              <div className="flex items-start justify-between gap-4">
                                <div className="flex-1">
                                  <button
                                    onClick={() => openModal(modalType, id)}
                                    className="text-primary hover:underline font-medium"
                                  >
                                    {result.title || t(type === 'note' ? 'sources.untitledNote' : 'sources.untitledSource')}
                                  </button>
                                  {/* Text search returns a raw BM25 score (it can be
                                      negative), which is not a relevance users can read. */}
                                  {(searchMutation.data.search_type !== 'text' || typeof result.similarity === 'number') && (
                                    <Badge variant="secondary" className="ml-2 font-mono text-[11px]">
                                      {result.final_score.toFixed(2)}
                                    </Badge>
                                  )}
                                </div>
                              </div>

                              {result.matches && result.matches.length > 0 && (
                                <Collapsible className="mt-3">
                                  <CollapsibleTrigger className="flex items-center gap-2 text-sm text-muted-foreground hover:text-foreground">
                                    <ChevronDown className="h-4 w-4" />
                                    {t('searchPage.matches', { count: result.matches.length })}
                                  </CollapsibleTrigger>
                                  <CollapsibleContent className="mt-2 space-y-1">
                                    {result.matches.map((match, i) => (
                                      <div key={i} className="text-sm pl-6 py-1 border-l-2 border-muted">
                                        {match}
                                      </div>
                                    ))}
                                  </CollapsibleContent>
                                </Collapsible>
                              )}
                            </CardContent>
                          </Card>
                        )})}
                      </div>
                    )}
                  </div>
                )}
              </CardContent>
            </Card>
          </TabsContent>

          {requirementsEnabled && (
            <TabsContent value="requirements" className="mt-6 space-y-6">
              <RequirementsWorkspace
                corpusId={corpusId.trim()}
                notebookIds={scopeNotebookIds}
                snapshotId={reviewSnapshot.trim() || null}
                initialMatrixId={matrixId}
                onMatrixChange={setMatrixId}
              />
              <ReviewQueue
                corpusId={corpusId.trim()}
                notebookIds={scopeNotebookIds}
                snapshotId={reviewSnapshot.trim() || null}
                onDecided={() => setReviewSnapshot(reviewSnapshot.trim())}
              />
            </TabsContent>
          )}

          {showGraphTab && (
            <TabsContent value="graph" className="mt-6">
              <OntologyGraphWorkbench
                corpusId={corpusId.trim()}
                notebookIds={scopeNotebookIds}
                snapshotId={reviewSnapshot.trim() || null}
                params={graphParams}
                onParamsChange={setGraphParams}
              />
            </TabsContent>
          )}
        </Tabs>
        </div>
      </div>
    </AppShell>
  )
}

/**
 * The corpus, notebooks and pinned snapshot an ontology read names.
 *
 * All three live here, above the tabs, because every tab that reads the
 * ontology needs the same scope and a reader must be able to state it without
 * first finding a control on another tab. The corpus is mandatory and never
 * inferred: the notebooks belong to any number of corpora, so a request names
 * the one it means. At least one notebook is mandatory too — the workspace
 * never reads every notebook by default. A pinned snapshot is optional — the
 * corpus' active published one is read when none is given — and a snapshot
 * that is not the active one is refused by the API rather than read as a
 * stale view.
 */
export function OntologyScopeControls({
  corpusId,
  onCorpusChange,
  snapshot,
  onSnapshotChange,
  notebookIds,
  onNotebookIdsChange,
  disabled,
}: {
  corpusId: string
  onCorpusChange: (value: string) => void
  snapshot: string
  onSnapshotChange: (value: string) => void
  notebookIds: string[]
  onNotebookIdsChange: (ids: string[]) => void
  disabled: boolean
}) {
  const { t } = useTranslation()
  // The corpora this deployment holds are what a reader chooses from; the
  // picker never asks them to remember a key. Every page is read, so a
  // deployment with more corpora than one page still offers all of them.
  const corpora = useQuery({
    queryKey: ['ontology', 'corpora'],
    queryFn: () => ontologyApi.everyCorpus(),
    staleTime: 60_000,
    retry: false,
  })
  const listed = corpora.data ?? []
  const selectedIsListed = listed.some((item) => item.corpusId === corpusId)

  return (
    <div className="grid grid-cols-1 gap-3 rounded-md border border-line p-3 sm:grid-cols-2" role="group" aria-label={t('requirements.scope.title')}>
      <div className="space-y-1">
        <Label htmlFor="ontology-corpus" className="text-sm">
          {t('requirements.scope.corpus')}
          <span className="ml-1 text-warn-deep" aria-hidden="true">*</span>
        </Label>
        {corpora.isLoading ? (
          <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            {t('requirements.scope.corporaLoading')}
          </p>
        ) : corpora.error ? (
          // The scope still applies to every request; a list that could not be
          // read must not make the reader lose sight of the corpus it names.
          <div className="space-y-1">
            <p role="alert" className="text-xs text-warn-deep">
              {t('requirements.scope.corporaFailed', { detail: (corpora.error as Error).message })}
            </p>
            {corpusId && (
              <p className="rounded-md border border-line bg-surface-recessed p-2 text-xs" data-testid="corpus-current">
                <span className="text-muted-foreground">{t('requirements.scope.corpusCurrent')} </span>
                <span className="font-mono">{corpusId}</span>
              </p>
            )}
          </div>
        ) : listed.length === 0 ? (
          <p data-testid="corpora-empty" className="rounded-md border border-line bg-surface-recessed p-2 text-xs text-muted-foreground">
            {t('requirements.scope.corporaEmpty')}
          </p>
        ) : (
          <Select value={corpusId} onValueChange={onCorpusChange} disabled={disabled}>
            <SelectTrigger id="ontology-corpus" aria-label={t('requirements.scope.corpus')}>
              <SelectValue placeholder={t('requirements.scope.corpusChoose')} />
            </SelectTrigger>
            <SelectContent>
              {listed.map((corpus) => (
                <SelectItem key={corpus.corpusId} value={corpus.corpusId}>
                  {corpusLabel(corpus)}
                  {/* A labelled corpus also shows its key, so the two never
                      look alike; an unlabelled one already is its key. */}
                  {corpus.label && (
                    <span className="ml-2 font-mono text-xs text-muted-foreground">{corpus.corpusId}</span>
                  )}
                </SelectItem>
              ))}
              {/* A key from the URL or an earlier session that is not in the
                  list is still shown and still read: the scope is never
                  silently changed to something else. */}
              {corpusId && !selectedIsListed && (
                <SelectItem value={corpusId}>
                  <span className="font-mono text-xs">{corpusId}</span>
                </SelectItem>
              )}
            </SelectContent>
          </Select>
        )}
      </div>
      <div className="space-y-1">
        <Label htmlFor="ontology-snapshot" className="text-sm">{t('requirements.scope.snapshot')}</Label>
        <Input
          id="ontology-snapshot"
          value={snapshot}
          onChange={(event) => onSnapshotChange(event.target.value)}
          placeholder={t('requirements.scope.snapshotPlaceholder')}
          disabled={disabled}
          autoComplete="off"
        />
        <p className="text-xs text-muted-foreground">{t('requirements.scope.hint')}</p>
      </div>
      <div className="space-y-1 sm:col-span-2">
        <NotebookScopeSelector
          selectedIds={notebookIds}
          onChange={onNotebookIdsChange}
          disabled={disabled}
        />
        <p className="text-xs text-muted-foreground">{t('requirements.scope.notebooksHint')}</p>
      </div>
      {!corpusId.trim() && (
        <p role="alert" className="sm:col-span-2 flex items-center gap-2 text-xs text-warn-deep">
          <AlertCircle className="h-3.5 w-3.5" aria-hidden="true" />
          {t('requirements.scope.mandatory')}
        </p>
      )}
      {corpusId.trim() && notebookIds.length === 0 && (
        <p role="alert" className="sm:col-span-2 flex items-center gap-2 text-xs text-warn-deep">
          <AlertCircle className="h-3.5 w-3.5" aria-hidden="true" />
          {t('requirements.mandatoryScope')}
        </p>
      )}
    </div>
  )
}
