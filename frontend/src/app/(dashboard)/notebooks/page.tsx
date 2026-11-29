'use client'

import { useMemo, useState } from 'react'

import { AppShell } from '@/components/layout/AppShell'
import { NotebookList } from './components/NotebookList'
import { RecentlyViewed } from './components/RecentlyViewed'
import { Button } from '@/components/ui/button'
import { Plus, RefreshCw, LayoutGrid, List, Search } from 'lucide-react'
import { useNotebooks } from '@/lib/hooks/use-notebooks'
import { CreateNotebookDialog } from '@/components/notebooks/CreateNotebookDialog'
import { Input } from '@/components/ui/input'
import { useTranslation } from '@/lib/hooks/use-translation'
import { useNotebookViewStore } from '@/lib/stores/notebook-view-store'

export default function NotebooksPage() {
  const { t } = useTranslation()
  const [createDialogOpen, setCreateDialogOpen] = useState(false)
  const [searchTerm, setSearchTerm] = useState('')
  const viewMode = useNotebookViewStore((state) => state.viewMode)
  const setViewMode = useNotebookViewStore((state) => state.setViewMode)
  const { data: notebooks, isLoading, refetch } = useNotebooks(false)
  const { data: archivedNotebooks } = useNotebooks(true)

  const normalizedQuery = searchTerm.trim().toLowerCase()

  const filteredActive = useMemo(() => {
    if (!notebooks) {
      return undefined
    }
    if (!normalizedQuery) {
      return notebooks
    }
    return notebooks.filter((notebook) =>
      notebook.name.toLowerCase().includes(normalizedQuery)
    )
  }, [notebooks, normalizedQuery])

  const filteredArchived = useMemo(() => {
    if (!archivedNotebooks) {
      return undefined
    }
    if (!normalizedQuery) {
      return archivedNotebooks
    }
    return archivedNotebooks.filter((notebook) =>
      notebook.name.toLowerCase().includes(normalizedQuery)
    )
  }, [archivedNotebooks, normalizedQuery])

  const hasArchived = (archivedNotebooks?.length ?? 0) > 0
  const isSearching = normalizedQuery.length > 0

  return (
    <AppShell>
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-[1440px] px-6 py-7 lg:px-8">
        <div className="relative mb-8 flex flex-col gap-5">
          <div aria-hidden className="pointer-events-none absolute -top-16 right-10 h-48 w-[28rem] rounded-full bg-brand opacity-[0.08] blur-3xl" />
          <div className="flex flex-col gap-4 md:flex-row md:items-start md:justify-between">
            <div className="flex items-center gap-3">
              <h1 className="font-display text-[2rem] font-bold leading-tight tracking-[-0.03em]">{t('notebooks.title')}</h1>
              <Button variant="ghost" size="icon" onClick={() => refetch()} aria-label={t('common.refresh')} title={t('common.refresh')} className="mt-1 text-ink-faint hover:text-foreground">
                <RefreshCw className="h-4 w-4" />
              </Button>
            </div>
            <div className="flex w-full flex-wrap items-center gap-2.5 md:w-auto md:justify-end">
              <div className="flex items-center gap-0.5 rounded-full border border-line bg-surface-recessed p-1">
                <Button
                  variant={viewMode === 'tile' ? 'secondary' : 'ghost'}
                  size="sm"
                  onClick={() => setViewMode('tile')}
                  aria-label={t('notebooks.tileView')}
                  aria-pressed={viewMode === 'tile'}
                  title={t('notebooks.tileView')}
                  className={viewMode === 'tile' ? 'bg-surface shadow-soft' : 'bg-transparent'}
                >
                  <LayoutGrid className="h-4 w-4" />
                </Button>
                <Button
                  variant={viewMode === 'list' ? 'secondary' : 'ghost'}
                  size="sm"
                  onClick={() => setViewMode('list')}
                  aria-label={t('notebooks.listView')}
                  aria-pressed={viewMode === 'list'}
                  title={t('notebooks.listView')}
                  className={viewMode === 'list' ? 'bg-surface shadow-soft' : 'bg-transparent'}
                >
                  <List className="h-4 w-4" />
                </Button>
              </div>
              <div className="relative w-full md:w-auto">
                <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-faint" />
                <Input
                  id="notebook-search"
                  name="notebook-search"
                  value={searchTerm}
                  onChange={(event) => setSearchTerm(event.target.value)}
                  placeholder={t('notebooks.searchPlaceholder')}
                  autoComplete="off"
                  aria-label={t('common.accessibility.searchNotebooks') || "Search notebooks"}
                  className="h-10 w-full rounded-full pl-10 pr-4 md:w-64"
                />
              </div>
              <Button onClick={() => setCreateDialogOpen(true)}>
                <Plus className="h-4 w-4 mr-2" />
                {t('notebooks.newNotebook')}
              </Button>
            </div>
          </div>
        </div>

        <div className="space-y-9">
          {!isSearching && <RecentlyViewed />}

          <NotebookList 
            notebooks={filteredActive} 
            isLoading={isLoading}
            title={t('notebooks.activeNotebooks')}
            emptyTitle={isSearching ? t('common.noMatches') : undefined}
            emptyDescription={isSearching ? t('common.tryDifferentSearch') : undefined}
            onAction={!isSearching ? () => setCreateDialogOpen(true) : undefined}
            actionLabel={!isSearching ? t('notebooks.newNotebook') : undefined}
          />
          
          {hasArchived && (
            <NotebookList 
              notebooks={filteredArchived} 
              isLoading={false}
              title={t('notebooks.archivedNotebooks')}
              collapsible
              emptyTitle={isSearching ? t('common.noMatches') : undefined}
              emptyDescription={isSearching ? t('common.tryDifferentSearch') : undefined}
            />
          )}
        </div>
        </div>
      </div>

      <CreateNotebookDialog
        open={createDialogOpen}
        onOpenChange={setCreateDialogOpen}
      />
    </AppShell>
  )
}
