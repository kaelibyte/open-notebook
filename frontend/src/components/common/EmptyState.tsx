import { LucideIcon } from 'lucide-react'

interface EmptyStateProps {
  icon: LucideIcon
  title: string
  description: string
  action?: React.ReactNode
}

export function EmptyState({ icon: Icon, title, description, action }: EmptyStateProps) {
  return (
    <div className="flex flex-col items-center py-14 text-center">
      <div className="mb-5 grid size-14 place-items-center rounded-2xl border border-line bg-surface-recessed text-ink-faint shadow-soft">
        <Icon className="h-6 w-6" />
      </div>
      <h3 className="mb-1.5 font-display text-lg font-semibold text-foreground">{title}</h3>
      <p className="mb-4 max-w-sm text-sm text-ink-soft">{description}</p>
      {action}
    </div>
  )
}
