'use client'

import { useRouter } from 'next/navigation'
import { NotebookResponse } from '@/lib/types/api'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { MoreHorizontal, Archive, ArchiveRestore, Trash2, FileText, StickyNote } from 'lucide-react'
import { formatDistanceToNow } from 'date-fns'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useUpdateNotebook } from '@/lib/hooks/use-notebooks'
import { NotebookDeleteDialog } from './NotebookDeleteDialog'
import { useState } from 'react'
import { useTranslation } from '@/lib/hooks/use-translation'
import { getDateLocale } from '@/lib/utils/date-locale'
interface NotebookCardProps {
  notebook: NotebookResponse
}

// Deterministic cover atmosphere: a small, stable signal of identity, not a
// content surface. Text always sits on a solid chip, never on the gradient.
const COVERS = [
  'linear-gradient(135deg, rgba(47,111,237,0.42), rgba(124,58,237,0.32) 55%, rgba(255,107,154,0.22))',
  'linear-gradient(135deg, rgba(124,58,237,0.38), rgba(255,107,154,0.26) 55%, rgba(245,196,81,0.22))',
  'linear-gradient(135deg, rgba(255,107,154,0.28), rgba(124,58,237,0.32) 55%, rgba(77,144,254,0.26))',
  'linear-gradient(135deg, rgba(245,196,81,0.24), rgba(255,107,154,0.24) 55%, rgba(124,58,237,0.3))',
]

export function NotebookCard({ notebook }: NotebookCardProps) {
  const { t, language } = useTranslation()
  const [showDeleteDialog, setShowDeleteDialog] = useState(false)
  const router = useRouter()
  const updateNotebook = useUpdateNotebook()

  const handleArchiveToggle = (e: React.MouseEvent) => {
    e.stopPropagation()
    updateNotebook.mutate({
      id: notebook.id,
      data: { archived: !notebook.archived }
    })
  }

  const handleCardClick = () => {
    router.push(`/notebooks/${encodeURIComponent(notebook.id)}`)
  }

  return (
    <>
      <Card
        className="group card-hover gap-0 overflow-hidden py-0"
        onClick={handleCardClick}
        style={{ cursor: 'pointer' }}
      >
          <div
            aria-hidden
            className="relative flex h-[72px] items-end justify-between border-b border-line/70 px-4 pb-2.5"
            style={{ backgroundImage: COVERS[(notebook.source_count + notebook.name.length) % COVERS.length] }}
          >
            <span className="grid size-8 place-items-center rounded-xl border border-line bg-surface/90 text-[13px] font-bold text-ink shadow-soft">
              {notebook.name.trim().charAt(0).toUpperCase() || '·'}
            </span>
            {notebook.archived && (
              <span className="rounded-full border border-white/20 bg-black/20 px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.12em] text-white/90 backdrop-blur-sm">
                {t('notebooks.archived')}
              </span>
            )}
          </div>
          <CardHeader className="px-4 pb-2 pt-4">
            <div className="flex items-start justify-between">
              <div className="flex-1 min-w-0">
                <CardTitle className="truncate text-[15px]">
                  {/* The card is mouse-clickable; this link is what keyboard and
                      screen-reader users open (same pattern as NotebookRow). */}
                  <Link
                    href={`/notebooks/${encodeURIComponent(notebook.id)}`}
                    onClick={(e) => e.stopPropagation()}
                    className="rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {notebook.name}
                  </Link>
                </CardTitle>
                {notebook.archived && (
                  <Badge variant="secondary" className="mt-1">
                    {t('notebooks.archived')}
                  </Badge>
                )}
              </div>
              
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="opacity-0 group-hover:opacity-100 transition-opacity"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <MoreHorizontal className="h-4 w-4" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
                  <DropdownMenuItem onClick={handleArchiveToggle}>
                    {notebook.archived ? (
                      <>
                        <ArchiveRestore className="h-4 w-4 mr-2" />
                        {t('notebooks.unarchive')}
                      </>
                    ) : (
                      <>
                        <Archive className="h-4 w-4 mr-2" />
                        {t('notebooks.archive')}
                      </>
                    )}
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onClick={(e) => {
                      e.stopPropagation()
                      setShowDeleteDialog(true)
                    }}
                    className="text-destructive"
                  >
                    <Trash2 className="h-4 w-4 mr-2" />
                    {t('common.delete')}
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          </CardHeader>
          
          <CardContent className="px-4 pb-4">
            <CardDescription className="line-clamp-2 min-h-10 text-[13px] leading-relaxed">
              {notebook.description || t('chat.noDescription')}
            </CardDescription>

            <div className="mt-3 flex items-center justify-between gap-3 border-t border-line/70 pt-3">
              <span className="flex items-center gap-3 text-xs text-ink-faint">
                <span className="flex items-center gap-1.5">
                  <FileText className="h-3.5 w-3.5 text-web" />
                  <span className="font-mono">{notebook.source_count}</span>
                </span>
                <span className="flex items-center gap-1.5">
                  <StickyNote className="h-3.5 w-3.5 text-note" />
                  <span className="font-mono">{notebook.note_count}</span>
                </span>
              </span>
              <span className="truncate text-[11px] text-ink-faint">
                {t('common.updated', { time: formatDistanceToNow(new Date(notebook.updated), {
                  addSuffix: true,
                  locale: getDateLocale(language)
                }) })}
              </span>
            </div>
          </CardContent>
      </Card>

      <NotebookDeleteDialog
        open={showDeleteDialog}
        onOpenChange={setShowDeleteDialog}
        notebookId={notebook.id}
        notebookName={notebook.name}
      />
    </>
  )
}
