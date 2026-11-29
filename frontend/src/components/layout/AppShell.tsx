'use client'

import { useEffect, useState } from 'react'
import { Menu } from 'lucide-react'

import { AppSidebar } from './AppSidebar'
import { SetupBanner } from './SetupBanner'
import { BrandMark } from '@/components/common/BrandMark'
import { Button } from '@/components/ui/button'
import { useTranslation } from '@/lib/hooks/use-translation'

interface AppShellProps {
  children: React.ReactNode
}

export function AppShell({ children }: AppShellProps) {
  const { t } = useTranslation()
  const [mobileOpen, setMobileOpen] = useState(false)

  useEffect(() => {
    if (!mobileOpen) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMobileOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [mobileOpen])

  return (
    <div className="flex h-screen overflow-hidden">
      <header className="fixed inset-x-0 top-0 z-40 flex h-14 items-center gap-2 border-b border-line bg-background/85 px-3 backdrop-blur md:hidden">
        <Button
          variant="ghost"
          size="icon"
          onClick={() => setMobileOpen(true)}
          aria-label={t('navigation.nav')}
          aria-expanded={mobileOpen}
        >
          <Menu className="h-5 w-5" />
        </Button>
        <BrandMark className="size-7 rounded-lg" />
        <span className="font-display text-sm font-bold tracking-tight">
          {t('common.appName')}
        </span>
      </header>

      <div className="hidden shrink-0 p-3 pr-0 md:flex">
        <AppSidebar />
      </div>

      {mobileOpen && (
        <div className="fixed inset-0 z-[60] md:hidden">
          <button
            type="button"
            className="absolute inset-0 bg-black/60 backdrop-blur-sm"
            onClick={() => setMobileOpen(false)}
            aria-label={t('common.close')}
          />
          <div className="absolute inset-y-0 left-0 flex p-2">
            <AppSidebar onClose={() => setMobileOpen(false)} onNavigate={() => setMobileOpen(false)} />
          </div>
        </div>
      )}

      <main className="flex min-h-0 flex-1 flex-col overflow-hidden pt-14 md:pt-0">
        <SetupBanner />
        {children}
      </main>
    </div>
  )
}
