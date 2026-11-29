import { cn } from '@/lib/utils'

/**
 * The Stitch mark: a gradient tile holding one white four-point spark.
 * Purely decorative; the visible product name always carries the meaning.
 */
export function BrandMark({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        'grid size-8 shrink-0 place-items-center overflow-hidden rounded-[10px] bg-brand shadow-action',
        className
      )}
      aria-hidden="true"
    >
      <svg viewBox="0 0 24 24" className="size-[60%] text-white" fill="currentColor">
        <path d="M12 3.2l1.75 5.55L19.3 10.5l-5.55 1.75L12 17.8l-1.75-5.55L4.7 10.5l5.55-1.75L12 3.2z" />
        <circle cx="18.4" cy="18.4" r="1.35" opacity="0.85" />
      </svg>
    </span>
  )
}
