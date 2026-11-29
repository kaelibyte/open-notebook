'use client'

import { AppShell } from '@/components/layout/AppShell'
import { SettingsForm } from './components/SettingsForm'
import { useSettings } from '@/lib/hooks/use-settings'
import { Button } from '@/components/ui/button'
import { RefreshCw } from 'lucide-react'
import { useTranslation } from '@/lib/hooks/use-translation'

export default function SettingsPage() {
  const { t } = useTranslation()
  const { refetch } = useSettings()

  return (
    <AppShell>
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-4xl px-6 py-7 lg:px-8">
          <div className="mb-7 flex items-center gap-3">
            <h1 className="font-display text-[2rem] font-bold leading-tight tracking-[-0.03em]">{t('navigation.settings')}</h1>
            <Button variant="ghost" size="icon" onClick={() => refetch()} aria-label={t('common.refresh')} title={t('common.refresh')} className="text-ink-faint hover:text-foreground">
              <RefreshCw className="h-4 w-4" />
            </Button>
          </div>

          <SettingsForm />
        </div>
      </div>
    </AppShell>
  )
}
