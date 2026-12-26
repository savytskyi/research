import { ordinal } from '../../../shared/lib/format'
import { formatKbd } from '../../lib/supplyDemand'


export function Stat({ label, value, note }: { label: string; value: React.ReactNode; note?: string }) {
  return <div><dt className="text-[10px] uppercase tracking-wider text-muted">{label}</dt><dd className="text-xs text-foreground" title={note}>{value}</dd></div>
}

export const pct = (p: number | null | undefined) => p == null || !Number.isFinite(p) ? '—' : `${ordinal(p)} pct`
export const signed = (x: number | null | undefined) => formatKbd(x, true)
