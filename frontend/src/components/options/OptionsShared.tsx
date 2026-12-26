import { useMemo } from 'react'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { NoData } from '../LoadingState'
import { COMPARE_LABELS, fmtPct, fmtPrice, fmtShare, fmtStrike, NO_SNAPSHOT, resolutionSummary, utcMinute } from '../../lib/optionsFlow'
import type { OptionsCompleteness, OptionsResolution, OptionsSnapshot } from '../../../shared/types/optionsAnalytics'
import { ContentPanel } from '../ContentPanel'

export { Help } from '../ContentPanel'

// Options analytics use chain snapshot freshness unless a caller supplies its sources.
export function Panel({ sources = ['options'], ...props }: React.ComponentProps<typeof ContentPanel>) {
  return <ContentPanel {...props} sources={sources} />
}

/** Shown instead of a chart or series when the comparison period has no snapshot. */
export function MissingSnapshot({ label, resolution, compact = false }: {
  label: string;
  resolution: Pick<OptionsResolution, 'status' | 'snapshot' | 'requested_date' | 'requested_at' | 'reason'> | null | undefined;
  compact?: boolean
}) {
  const summary = resolutionSummary(resolution)
  if (compact) return <p className="text-xs text-amber"><span className="font-semibold">{label}:</span> {NO_SNAPSHOT}{summary.detail ? <span className="text-muted"> ({summary.detail})</span> : null}</p>
  return <div className="flex min-h-40 flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-amber/40 bg-amber/5 p-4 text-center text-sm">
    <p className="font-semibold text-amber">{label}: {NO_SNAPSHOT}</p>
    {summary.detail ? <p className="text-xs text-muted">{summary.detail}</p> : null}
    <p className="text-xs text-muted">History exists only from the day the options collector started.</p>
  </div>
}

/** "vs 1W · 2026-10-05 · 20:00 UTC" or the missing-snapshot message. */
export function ResolvedChip({ label, resolution }: { label: string; resolution: OptionsResolution | null | undefined }) {
  const summary = resolutionSummary(resolution)
  return <span
    className={`inline-flex max-w-full flex-wrap items-center gap-1 rounded border px-2 py-1 text-[11px] ${summary.ok ? 'border-edge text-subtle' : 'border-amber/40 text-amber'}`}
    title={summary.detail ?? undefined}
  >
    <span className="text-muted">
      {label}
    </span>
    <span className="font-mono">
      {summary.text}
    </span>
    {summary.detail && summary.ok ? <span className="text-amber">*</span> : null}
  </span>
}

export function compareLabel(key: string | undefined) {
  return key ? COMPARE_LABELS[key] ?? key : 'Comparison'
}

const COVERAGE_ROWS: Array<{ key: keyof OptionsCompleteness; label: string; count: 'with_oi' | 'with_volume' | 'with_iv' | 'with_gamma' }> = [
  { key: 'oi', label: 'OI coverage', count: 'with_oi' },
  { key: 'volume', label: 'Volume coverage', count: 'with_volume' },
  { key: 'iv', label: 'IV coverage', count: 'with_iv' },
  { key: 'gamma', label: 'Greeks coverage', count: 'with_gamma' }
]

/** Headline is the weakest of OI / volume / IV / Greeks coverage, so a gap in any field is never rounded away. */
export function completenessHeadline(completeness: OptionsCompleteness) {
  const values = COVERAGE_ROWS.map(row => completeness[row.key]).filter((v): v is number => v != null)
  return values.length ? Math.min(...values) : null
}

export function CompletenessBadge({ snapshot }: { snapshot: OptionsSnapshot | null | undefined }) {
  if (!snapshot) return null
  const headline = completenessHeadline(snapshot.completeness)
  const full = headline != null && headline >= 0.9995
  const detail = COVERAGE_ROWS.map(row => `${row.label}: ${fmtShare(snapshot.completeness[row.key])} (${snapshot[row.count]} of ${snapshot.contracts})`).join('\n')
  return <details className="group relative" data-print-closed>
    <summary
      title={detail}
      className={`flex cursor-pointer list-none items-center gap-1.5 rounded border px-2 py-1 text-[11px] ${full ? 'border-edge text-muted' : 'border-amber/40 text-amber'}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${full ? 'bg-positive' : 'bg-amber'}`} aria-hidden="true" />
      Data completeness {headline == null ? '—' : `${(Math.floor(headline * 1000) / 10).toFixed(1)}%`}
    </summary>
    <div className="absolute right-0 z-20 mt-1 w-64 rounded-lg border border-edge bg-ink p-3 text-xs shadow-2xl">
      <p className="mb-2 text-muted">Snapshot {utcMinute(snapshot.captured_at)} · {snapshot.contracts} contracts. Headline = lowest field coverage.</p>
      {COVERAGE_ROWS.map(row => {
        const value = snapshot.completeness[row.key]
        return <div key={row.key} className="flex justify-between py-0.5">
          <span>{row.label}</span>
          <span className={`font-mono ${value != null && value < 0.9995 ? 'text-amber' : 'text-foreground'}`}>{fmtShare(value)} <span className="text-muted">({snapshot[row.count]}/{snapshot.contracts})</span></span>
        </div>
      })}
      <p className="mt-2 text-muted">Missing values stay blank in charts and tables; totals sum only the contracts that have a value.</p>
    </div>
  </details>
}

export function SignedGexNote({ definition }: { definition?: string }) {
  return <p className="text-[11px] text-muted"><span className="font-semibold text-subtle">Signed GEX Proxy</span>: {definition
    || '+gross gamma for calls, −gross gamma for puts. A sign convention, not a measure of dealer positioning, which open interest cannot reveal.'}</p>
}

export function UpdatingTag({ loading }: { loading: boolean }) {
  return loading ? <span className="text-[11px] text-muted"><span className="mr-1 inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />Updating…</span> : null
}

// Strike bar chart -----------------------------------------------------------------------------

export type StrikeSeries = {
  key: string
  name: string
  color: string
  /** Contract side a click on this mark opens in the strike detail. */
  right?: 'C' | 'P'
  /** Plot below zero (puts in mirrored charts); the tooltip keeps the real value. */
  mirror?: boolean
  kind?: 'bar' | 'line'
  dashed?: boolean
  stack?: string
  format: (value: number | null) => string
}

export type StrikeChartRow = { strike: number; moneyness_pct?: number | null } & Record<string, unknown>
type Row = StrikeChartRow
/** Values listed in the tooltip only (no mark), e.g. the volume and trailing average behind a spike ratio. */
export type TooltipExtra = { key: string; name: string; format: (value: number | null) => string }
type TooltipProps = { active?: boolean; payload?: Array<{ payload: Row }>; series: StrikeSeries[]; extras?: TooltipExtra[]; selectable: boolean }

function StrikeTooltip({ active, payload, series, extras = [], selectable }: TooltipProps) {
  const row = active && payload?.[0]?.payload
  if (!row) return null
  return <div className="min-w-48 rounded-lg border border-edge bg-ink/95 p-3 text-xs shadow-2xl backdrop-blur">
    <p className="mb-1.5 font-medium text-foreground">Strike {fmtStrike(row.strike)}{row.moneyness_pct != null ? <span className="text-muted"> · {fmtPct(row.moneyness_pct as number)} vs F</span> : null}</p>
    {series.map(item => {
      const value = row[item.key] as number | null | undefined
      return <div key={item.key} className="flex items-center justify-between gap-5 py-0.5">
        <span className="flex items-center gap-1.5 text-subtle"><span className="h-2 w-2 rounded-sm" style={{ background: item.color }} />{item.name}</span>
        <span className="font-mono text-foreground">{item.format(value ?? null)}</span>
      </div>
    })}
    {extras.length ? <div className="mt-1 border-t border-edge pt-1">{extras.map(item => <div key={item.key} className="flex justify-between gap-5 py-0.5">
      <span className="text-muted">
        {item.name}
      </span>
      <span className="font-mono text-foreground">
        {item.format((row[item.key] as number | null | undefined) ?? null)}
      </span>
    </div>)}</div> : null}
    {selectable ? <p className="mt-1.5 text-[10px] text-muted">Click for strike history</p> : null}
  </div>
}

/** Bars (and optional comparison lines) by strike with an F reference; puts can mirror below zero. */
export function StrikeChart({ rows, series, extras, tooltip, futurePrice, height = 320, zeroLine = true, referenceY, yFormat, onSelect, emptyLabel }: {
  rows: Row[]
  series: StrikeSeries[]
  extras?: TooltipExtra[]
  /** Replaces the default tooltip body (the hovered row is the original row plus plot_* values). */
  tooltip?: (row: Row) => React.ReactNode
  futurePrice: number | null
  height?: number
  zeroLine?: boolean
  referenceY?: { value: number; label: string }
  yFormat: (value: number) => string
  onSelect?: (strike: number, right: 'C' | 'P') => void
  emptyLabel?: string
}) {
  const data = useMemo(() => rows.map(row => {
    const out = { ...row, label: fmtStrike(row.strike) } as Row & { label: string }
    for (const item of series) {
      const value = row[item.key]
      out[`plot_${item.key}`] = typeof value === 'number' ? (item.mirror ? -Math.abs(value) : value) : null
    }
    return out
  }), [rows, series])
  const hasValues = data.some(row => series.some(item => row[`plot_${item.key}`] != null))
  if (!rows.length || !hasValues) return <NoData label={emptyLabel ?? 'No values for this expiry and strike range.'} />
  const atm = futurePrice == null ? null : rows.reduce(
    (best, row) => Math.abs(row.strike - futurePrice) < Math.abs(best.strike - futurePrice) ? row : best,
    rows[0]
  )
  const select = (row: Row | undefined, right?: 'C' | 'P') => {
    if (!row || !onSelect) return
    onSelect(row.strike, right ?? (futurePrice != null && row.strike < futurePrice ? 'P' : 'C'))
  }
  return <div style={{ height }} className="w-full" role="img" aria-label={`By-strike chart: ${series.map(item => item.name).join(', ')}`}>
    <RowsChart
      rows={data}
      height="100%"
      x={{ kind: 'category', value: 'label' }}
      formatAxis={{ left: yFormat }}
      references={[
        ...(zeroLine ? [{ value: 0, label: '', color: '#64748b' }] : []),
        ...(referenceY ? [{ value: referenceY.value, label: referenceY.label, color: '#64748b' }] : []),
      ]}
      vertical={
        atm
          ? [
              {
                at: fmtStrike(atm.strike),
                label: `F ${fmtPrice(futurePrice)}`,
                color: 'rgb(var(--color-foreground))',
                opacity: 0.45,
                dash: [3, 3],
              },
            ]
          : []
      }
      series={series.map(item => ({
        id: `plot_${item.key}`,
        value: `plot_${item.key}`,
        label: item.name,
        color: item.color,
        kind: item.kind === 'line' ? 'line' : 'bar',
        width: 1.6,
        dash: item.dashed ? [5, 4] : undefined,
        opacity: item.kind === 'line' ? 1 : 0.85,
        stack: item.stack,
        maxBarWidth: 14,
        barRadius: item.mirror ? [0, 0, 2, 2] : [2, 2, 0, 0],
      }))}
      onSelect={
        onSelect ? (_, index, id) => select(rows[index], series.find(item => `plot_${item.key}` === id)?.right) : undefined
      }
      tooltip={(row, _label, entries) =>
        tooltip ? (
          tooltip(row)
        ) : (
          <StrikeTooltip
            series={series}
            extras={extras}
            selectable={onSelect != null}
            active
            payload={rowTooltipEntries(row, entries)}
          />
        )
      }
    />
  </div>
}
