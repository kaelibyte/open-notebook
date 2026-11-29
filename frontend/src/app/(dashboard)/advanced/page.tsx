'use client'

import { AppShell } from '@/components/layout/AppShell'
import { RebuildEmbeddings } from './components/RebuildEmbeddings'
import { SystemInfo } from './components/SystemInfo'
import { useTranslation } from '@/lib/hooks/use-translation'

export default function AdvancedPage() {
  const { t } = useTranslation()
  return (
    <AppShell>
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-4xl px-6 py-7 lg:px-8">
          <div className="space-y-6">
            <div>
              <h1 className="font-display text-[2rem] font-bold leading-tight tracking-[-0.03em]">{t('advanced.title')}</h1>
              <p className="mt-1.5 text-sm text-ink-soft">
                {t('advanced.desc')}
              </p>
            </div>

            <SystemInfo />
            <RebuildEmbeddings />
          </div>
        </div>
      </div>
    </AppShell>
  )
}
