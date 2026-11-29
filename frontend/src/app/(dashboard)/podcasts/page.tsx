'use client'

import { useMemo, useState } from 'react'
import { AlertTriangle } from 'lucide-react'

import { AppShell } from '@/components/layout/AppShell'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { EpisodesTab } from '@/components/podcasts/EpisodesTab'
import { TemplatesTab } from '@/components/podcasts/TemplatesTab'
import { Mic, LayoutTemplate } from 'lucide-react'
import { useTranslation } from '@/lib/hooks/use-translation'
import { useEpisodeProfiles, useSpeakerProfiles } from '@/lib/hooks/use-podcasts'
import { needsModelSetup } from '@/lib/types/podcasts'

export default function PodcastsPage() {
  const { t } = useTranslation()
  const [activeTab, setActiveTab] = useState<'episodes' | 'templates'>('episodes')

  const { episodeProfiles } = useEpisodeProfiles()
  const { speakerProfiles } = useSpeakerProfiles(episodeProfiles)

  const hasUnconfiguredProfiles = useMemo(() => {
    return episodeProfiles.some(needsModelSetup) || speakerProfiles.some(needsModelSetup)
  }, [episodeProfiles, speakerProfiles])

  return (
    <AppShell>
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-[1280px] space-y-6 px-6 py-7 lg:px-8">
          <header className="space-y-1.5">
            <h1 className="font-display text-[2rem] font-bold leading-tight tracking-[-0.03em]">{t('podcasts.listTitle')}</h1>
            <p className="max-w-2xl text-sm text-ink-soft">
              {t('podcasts.listDesc')}
            </p>
          </header>

          {hasUnconfiguredProfiles ? (
            <Alert className="bg-warn-tint text-warn border-warn/30">
              <AlertTriangle className="h-4 w-4" />
              <AlertTitle>{t('podcasts.setupRequired')}</AlertTitle>
              <AlertDescription>
                {t('podcasts.setupRequiredDesc')}
              </AlertDescription>
            </Alert>
          ) : null}

          <Tabs
            value={activeTab}
            onValueChange={(value) => setActiveTab(value as 'episodes' | 'templates')}
            className="space-y-6"
          >
            <TabsList aria-label={t('common.accessibility.podcastViews')} className="grid w-full max-w-md grid-cols-2 gap-1 rounded-full border border-line bg-surface-recessed p-1">
              <TabsTrigger value="episodes" className="rounded-full border-0 data-[state=active]:bg-surface data-[state=active]:shadow-soft">
                <Mic className="h-4 w-4" />
                {t('podcasts.episodesTab')}
              </TabsTrigger>
              <TabsTrigger value="templates" className="rounded-full border-0 data-[state=active]:bg-surface data-[state=active]:shadow-soft">
                <LayoutTemplate className="h-4 w-4" />
                {t('podcasts.templatesTab')}
              </TabsTrigger>
            </TabsList>

            <TabsContent value="episodes">
              <EpisodesTab />
            </TabsContent>

            <TabsContent value="templates">
              <TemplatesTab />
            </TabsContent>
          </Tabs>
        </div>
      </div>
    </AppShell>
  )
}
