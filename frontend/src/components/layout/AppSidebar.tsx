'use client'

import { useState, useEffect } from 'react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'

import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { useAuth } from '@/lib/hooks/use-auth'
import { useSidebarStore } from '@/lib/stores/sidebar-store'
import { useCreateDialogs } from '@/lib/hooks/use-create-dialogs'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ThemeToggle } from '@/components/common/ThemeToggle'
import { BrandMark } from '@/components/common/BrandMark'
import { LanguageToggle } from '@/components/common/LanguageToggle'
import type { TFunction } from 'i18next'
import { useTranslation } from '@/lib/hooks/use-translation'
import {
  Book,
  Search,
  Mic,
  Bot,
  Shuffle,
  Settings,
  LogOut,
  ChevronLeft,
  Menu,
  X,
  FileText,
  Plus,
  Wrench,
  Command,
} from 'lucide-react'

const getNavigation = (t: TFunction) => [
  {
    title: t('navigation.collect'),
    items: [
      { name: t('navigation.sources'), href: '/sources', icon: FileText, iconClass: 'text-web' },
    ],
  },
  {
    title: t('navigation.process'),
    items: [
      { name: t('navigation.notebooks'), href: '/notebooks', icon: Book, iconClass: 'text-ai' },
      { name: t('navigation.askAndSearch'), href: '/search', icon: Search, iconClass: undefined },
    ],
  },
  {
    title: t('navigation.create'),
    items: [
      { name: t('navigation.podcasts'), href: '/podcasts', icon: Mic, iconClass: 'text-video' },
    ],
  },
  {
    title: t('navigation.manage'),
    items: [
      { name: t('navigation.models'), href: '/settings/models', icon: Bot, iconClass: undefined },
      { name: t('navigation.transformations'), href: '/transformations', icon: Shuffle, iconClass: undefined },
      { name: t('navigation.settings'), href: '/settings', icon: Settings, iconClass: undefined },
      { name: t('navigation.advanced'), href: '/advanced', icon: Wrench, iconClass: undefined },
    ],
  },
] as const

type CreateTarget = 'source' | 'notebook' | 'podcast'

export function AppSidebar({
  onClose,
  onNavigate,
}: {
  onClose?: () => void
  onNavigate?: () => void
} = {}) {
  const { t } = useTranslation()
  const navigation = getNavigation(t)
  const pathname = usePathname()
  const { logout } = useAuth()
  const { isCollapsed, toggleCollapse } = useSidebarStore()
  const { openSourceDialog, openNotebookDialog, openPodcastDialog } = useCreateDialogs()

  // The active item is the longest href that prefixes the current path.
  // Longest-wins keeps `/settings` from also highlighting on `/settings/models`
  // (the Models page is a URL child of the Settings page but a distinct item).
  const activeHref = navigation
    .map((section) => section.items)
    .flat()
    .filter((item) => pathname === item.href || pathname?.startsWith(`${item.href}/`))
    .sort((a, b) => b.href.length - a.href.length)[0]?.href

  const [createMenuOpen, setCreateMenuOpen] = useState(false)
  const [isMac, setIsMac] = useState(true) // Default to Mac for SSR

  // Detect platform for keyboard shortcut display
  useEffect(() => {
    setIsMac(navigator.platform.toLowerCase().includes('mac'))
  }, [])

  const handleCreateSelection = (target: CreateTarget) => {
    setCreateMenuOpen(false)

    if (target === 'source') {
      openSourceDialog()
    } else if (target === 'notebook') {
      openNotebookDialog()
    } else {
      openPodcastDialog()
    }
  }

  return (
    <TooltipProvider delayDuration={0}>
      <div
        className={cn(
          'app-sidebar flex h-full flex-col overflow-hidden rounded-2xl border border-line bg-sidebar shadow-soft transition-[width] duration-300 ease-[cubic-bezier(0.2,0,0.2,1)]',
          isCollapsed ? 'w-[72px]' : 'w-[260px]'
        )}
      >
        <div
          className={cn(
            'flex h-16 items-center group',
            isCollapsed ? 'justify-center px-2' : 'justify-between px-4'
          )}
        >
          {isCollapsed ? (
            <div className="relative flex w-full items-center justify-center">
              <BrandMark className="transition-opacity group-hover:opacity-0" />
              <Button
                variant="ghost"
                size="icon"
                onClick={toggleCollapse}
                className="absolute text-ink-soft opacity-0 transition-opacity group-hover:opacity-100"
                aria-label={t('common.expandSidebar')}
              >
                <Menu className="h-4 w-4" />
              </Button>
            </div>
          ) : (
            <>
              <div className="flex min-w-0 items-center gap-2.5">
                <BrandMark />
                <span className="truncate font-display text-[15px] font-bold tracking-tight text-foreground">
                  {t('common.appName')}
                </span>
              </div>
              {onClose ? (
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={onClose}
                  className="size-8 text-ink-faint hover:text-foreground"
                  aria-label={t('common.close')}
                >
                  <X className="h-4 w-4" />
                </Button>
              ) : (
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={toggleCollapse}
                  className="size-8 text-ink-faint hover:text-foreground"
                  data-testid="sidebar-toggle"
                  aria-label={t('common.collapseSidebar')}
                >
                  <ChevronLeft className="h-4 w-4" />
                </Button>
              )}
            </>
          )}
        </div>

        <nav
          className={cn(
            'flex-1 space-y-1 overflow-y-auto py-3',
            isCollapsed ? 'px-2' : 'px-3'
          )}
        >
          <div className={cn('mb-4', isCollapsed ? 'px-0' : 'px-1')}>
            <DropdownMenu open={createMenuOpen} onOpenChange={setCreateMenuOpen}>
              {isCollapsed ? (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <DropdownMenuTrigger asChild>
                      <Button
                        onClick={() => setCreateMenuOpen(true)}
                        variant="default"
                        size="icon"
                        className="w-full"
                        aria-label={t('common.create')}
                      >
                        <Plus className="h-4 w-4" />
                      </Button>
                    </DropdownMenuTrigger>
                  </TooltipTrigger>
                  <TooltipContent side="right">{t('common.create')}</TooltipContent>
                </Tooltip>
              ) : (
                <DropdownMenuTrigger asChild>
                  <Button
                    onClick={() => setCreateMenuOpen(true)}
                    variant="default"
                    className="h-10 w-full justify-start"
                  >
                    <Plus className="h-4 w-4" />
                    {t('common.create')}
                  </Button>
                </DropdownMenuTrigger>
              )}

              <DropdownMenuContent
                align={isCollapsed ? 'end' : 'start'}
                side={isCollapsed ? 'right' : 'bottom'}
                className="w-48"
              >
                <DropdownMenuItem
                  onSelect={(event) => {
                    event.preventDefault()
                    handleCreateSelection('source')
                  }}
                  className="gap-2"
                >
                  <FileText className="h-4 w-4 text-web" />
                  {t('common.source')}
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={(event) => {
                    event.preventDefault()
                    handleCreateSelection('notebook')
                  }}
                  className="gap-2"
                >
                  <Book className="h-4 w-4 text-ai" />
                  {t('common.notebook')}
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={(event) => {
                    event.preventDefault()
                    handleCreateSelection('podcast')
                  }}
                  className="gap-2"
                >
                  <Mic className="h-4 w-4 text-video" />
                  {t('common.podcast')}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>

          {navigation.map((section) => (
            <div key={section.title} className="mb-1 space-y-1">
              {!isCollapsed && (
                <h3 className="mb-1.5 px-3 text-[10px] font-semibold uppercase tracking-[0.16em] text-ink-faint">
                  {section.title}
                </h3>
              )}

              {section.items.map((item) => {
                const isActive = item.href === activeHref
                const button = (
                  <Button
                    variant="ghost"
                    className={cn(
                      'relative w-full gap-2.5 rounded-full text-[13px]',
                      isActive
                        ? 'bg-action-tint font-semibold text-foreground shadow-[inset_0_0_0_1px_var(--line)] hover:bg-action-tint'
                        : 'font-medium text-ink-soft hover:text-foreground',
                      isCollapsed ? 'justify-center px-2' : 'justify-start px-3'
                    )}
                  >
                    <item.icon
                      className={cn(
                        'h-4 w-4 shrink-0 transition-colors',
                        isActive ? 'text-action-bright' : cn('opacity-90', item.iconClass)
                      )}
                    />
                    {!isCollapsed && <span className="truncate">{item.name}</span>}
                  </Button>
                )

                if (isCollapsed) {
                  return (
                    <Tooltip key={item.name}>
                      <TooltipTrigger asChild>
                        <Link href={item.href} onClick={onNavigate} aria-current={isActive ? 'page' : undefined}>
                          {button}
                        </Link>
                      </TooltipTrigger>
                      <TooltipContent side="right">{item.name}</TooltipContent>
                    </Tooltip>
                  )
                }

                return (
                  <Link
                    key={item.name}
                    href={item.href}
                    onClick={onNavigate}
                    aria-current={isActive ? 'page' : undefined}
                  >
                    {button}
                  </Link>
                )
              })}
            </div>
          ))}
        </nav>

        <div
          className={cn(
            'border-t border-line/70 p-3',
            isCollapsed && 'px-2'
          )}
        >
          {!isCollapsed && (
            <div className="mb-2 flex items-center justify-between rounded-lg bg-surface/50 px-3 py-2 text-[11px] text-ink-faint">
              <span className="flex items-center gap-1.5">
                <Command className="h-3 w-3" />
                {t('common.quickActions')}
              </span>
              <kbd className="pointer-events-none inline-flex h-5 select-none items-center gap-1 rounded-md border border-line bg-surface-sunken px-1.5 font-mono text-[10px] font-medium text-ink-soft">
                {isMac ? <span className="text-xs">⌘</span> : <span>Ctrl+</span>}K
              </kbd>
            </div>
          )}

          <div
            className={cn(
              'flex flex-col gap-1.5',
              isCollapsed ? 'items-center' : 'items-stretch'
            )}
          >
            {isCollapsed ? (
              <>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <div>
                      <ThemeToggle iconOnly />
                    </div>
                  </TooltipTrigger>
                  <TooltipContent side="right">{t('common.theme')}</TooltipContent>
                </Tooltip>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <div>
                      <LanguageToggle iconOnly />
                    </div>
                  </TooltipTrigger>
                  <TooltipContent side="right">{t('common.language')}</TooltipContent>
                </Tooltip>
              </>
            ) : (
              <>
                <div className="flex items-stretch gap-1.5">
                  <div className="min-w-0 flex-1">
                    <ThemeToggle />
                  </div>
                  <div className="min-w-0 flex-1">
                    <LanguageToggle />
                  </div>
                </div>
              </>
            )}

            {isCollapsed ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon"
                    className="w-full text-ink-faint hover:text-destructive"
                    onClick={logout}
                    aria-label={t('common.signOut')}
                  >
                    <LogOut className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="right">{t('common.signOut')}</TooltipContent>
              </Tooltip>
            ) : (
              <Button
                variant="ghost"
                className="w-full justify-start gap-2 px-3 text-ink-faint hover:text-destructive"
                onClick={logout}
                aria-label={t('common.signOut')}
              >
                <LogOut className="h-4 w-4" />
                {t('common.signOut')}
              </Button>
            )}
          </div>
        </div>
      </div>
    </TooltipProvider>
  )
}
