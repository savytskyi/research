import { ordinalPercentile } from '../../shared/lib/format'

export function PercentileGauge({ label, value, zscore }: { label: string; value: number | null; zscore?: number | null }) {
  const clamped = Math.max(0, Math.min(100, value ?? 0))
  const extreme = value != null && (value <= 5 || value >= 95)
  const high = value != null && (value <= 10 || value >= 90)
  const color = extreme ? 'bg-negative' : high ? 'bg-amber' : 'bg-cyan'
  return (
    <div className="rounded-lg border border-edge bg-ink/40 p-4">
      <div className="mb-2 flex items-baseline justify-between gap-3">
        <span className="text-xs font-medium text-subtle">{label}</span>
        <span className="font-mono text-xs text-foreground">
          {ordinalPercentile(value)}
          {zscore != null ? ` · ${zscore >= 0 ? '+' : ''}${zscore.toFixed(2)}z` : ''}
        </span>
      </div>
      <div className="relative h-2 rounded-full bg-hover">
        <div className={`h-2 rounded-full ${color}`} style={{ width: `${clamped}%` }} />
        <span className="absolute left-[10%] top-[-3px] h-3.5 w-px bg-line" />
        <span className="absolute left-[90%] top-[-3px] h-3.5 w-px bg-line" />
      </div>
      <div className="mt-1.5 flex justify-between text-[9px] uppercase tracking-wide text-muted">
        <span>Extreme low</span>
        <span>Neutral range</span>
        <span>Extreme high</span>
      </div>
    </div>
  )
}
