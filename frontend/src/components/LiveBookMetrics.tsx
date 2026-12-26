export type BookMetrics = {
  time_ms: number
  microprice: number
  displacement_ticks: number | null
  ofi: number | null
  ofi_kind: 'event' | 'packet' | 'snapshot'
  cumulative_ofi: number | null
}

const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 9 })
const fmt = (value: number | null) => value === null ? '—' : number.format(value)

export function LiveBookMetrics({ data, priceUnit, sizeUnit }: {
  data?: BookMetrics | null; priceUnit: string; sizeUnit: string
}) {
  if (!data || Date.now() - data.time_ms >= 20_000) {
    return <p className="text-sm text-muted">Waiting for live book analytics.</p>
  }
  const timestamp = new Date(data.time_ms).toISOString().slice(11, 23)
  return <div className="space-y-1 py-2 text-body tabular-nums text-muted" aria-label="Live book analytics">
    <p><span className="font-mono">{timestamp} UTC</span> · Microprice <span className="font-mono">{fmt(data.microprice)}</span> {priceUnit} · Displacement {fmt(data.displacement_ticks)} ticks</p>
    {data.ofi_kind === 'snapshot' ? <p>OFI unavailable from snapshots</p> :
      <p>{data.ofi_kind === 'event' ? 'Event OFI' : 'Update-packet OFI'} {fmt(data.ofi)} {sizeUnit}
        {' · '}Since book reset {fmt(data.cumulative_ofi)} {sizeUnit}</p>}
  </div>
}
