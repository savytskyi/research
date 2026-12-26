export type StatItem = { label: string; value: string; detail?: string; tone?: 'positive' | 'negative' | 'neutral' }

/** `columns`: grid classes for the cell layout; the default fits a full-width page header. */
export function StatsStrip({ items, columns = 'grid-cols-2 sm:grid-cols-3 lg:grid-cols-6' }: { items: StatItem[]; columns?: string }) {
  // Cells draw their own right/bottom rules; the negative margin tucks the outer ones under
  // the rounded frame, so any column count (2 on phones, up to 6) gets clean dividers.
  return (
    <div className="overflow-hidden rounded-panel border border-edge bg-panel">
      <dl className={`-mb-px -mr-px grid ${columns}`}>
        {items.map((item) => (
          <div key={item.label} className="min-w-0 border-b border-r border-edge p-panel">
            <dt className="text-label font-medium text-muted">{item.label}</dt>
            <dd className={`mt-0.5 break-words text-section font-semibold tabular-nums ${item.tone === 'positive' ? 'text-positive' : item.tone === 'negative' ? 'text-negative' : 'text-foreground'}`}>
              {item.value}
            </dd>
            {item.detail ? <dd className="mt-0.5 break-words text-label text-muted">{item.detail}</dd> : null}
          </div>
        ))}
      </dl>
    </div>
  )
}
