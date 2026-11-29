'use client'

import { useState } from 'react'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { DefaultPromptEditor } from './components/DefaultPromptEditor'
import { TransformationsList } from './components/TransformationsList'
import { TransformationPlayground } from './components/TransformationPlayground'
import { useTransformations } from '@/lib/hooks/use-transformations'
import { Transformation } from '@/lib/types/transformations'
import { Wand2, Play, RefreshCw } from 'lucide-react'
import { useTranslation } from '@/lib/hooks/use-translation'

export default function TransformationsPage() {
  const { t } = useTranslation()
  const [activeTab, setActiveTab] = useState('transformations')
  const [selectedTransformation, setSelectedTransformation] = useState<Transformation | undefined>()
  const { data: transformations, isLoading, refetch } = useTransformations()

  const handlePlayground = (transformation: Transformation) => {
    setSelectedTransformation(transformation)
    setActiveTab('playground')
  }

  return (
    <AppShell>
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-[1280px] space-y-6 px-6 py-7 lg:px-8">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <h1 className="font-display text-[2rem] font-bold leading-tight tracking-[-0.03em]">{t('transformations.title')}</h1>
              <Button variant="ghost" size="icon" onClick={() => refetch()} aria-label={t('common.refresh')} title={t('common.refresh')} className="text-ink-faint hover:text-foreground">
                <RefreshCw className="h-4 w-4" />
            </Button>
          </div>
        </div>

        <div className="max-w-3xl">
          <p className="text-sm text-ink-soft">
            {t('transformations.desc')}
          </p>
        </div>

        <Tabs value={activeTab} onValueChange={setActiveTab} className="space-y-6">
          <TabsList aria-label={t('common.accessibility.transformationViews')} className="grid w-full max-w-lg grid-cols-2 gap-1 rounded-full border border-line bg-surface-recessed p-1">
            <TabsTrigger value="transformations" className="rounded-full border-0 data-[state=active]:bg-surface data-[state=active]:shadow-soft">
              <Wand2 className="h-4 w-4" />
              {t('transformations.title')}
            </TabsTrigger>
            <TabsTrigger value="playground" className="rounded-full border-0 data-[state=active]:bg-surface data-[state=active]:shadow-soft">
              <Play className="h-4 w-4" />
              {t('transformations.playground')}
            </TabsTrigger>
          </TabsList>
          
          <TabsContent value="transformations" className="space-y-6">
            <DefaultPromptEditor />
            <TransformationsList 
              transformations={transformations} 
              isLoading={isLoading}
              onPlayground={handlePlayground}
            />
          </TabsContent>
          
          <TabsContent value="playground">
            <TransformationPlayground 
              transformations={transformations}
              selectedTransformation={selectedTransformation}
            />
          </TabsContent>
        </Tabs>
        </div>
      </div>
    </AppShell>
  )
}
