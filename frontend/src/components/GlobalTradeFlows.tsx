import { CompactSegmented } from './Controls'
import { useMemo, useState, type ReactNode } from 'react'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import {
  counterpartHistory, identifiedTotal, inRange, suspectZero, LARGE_CHANGE_PERCENTILE, mirrorCoverage, netSeries, pairRows, RANGES, reportingStatus, seasonalYears, yoySeries,
  type BasisMode, type FlowDirection, type HistoryRange, type ReportingStatus
} from '../../shared/lib/globalTrade'
import { ASSESSMENT_LABELS } from '../lib/jodiProductTrade'
import type { GlobalTradeBilateral, GlobalTradeCountry, GlobalTradeOverview, MetricOverview, RankRow, RelevanceGroup, TradeMetricKey } from '../../shared/types/globalTrade'
import { ErrorState } from './LoadingState'
import { DataFreshness } from './DataFreshness'
import { grouped, signedGrouped } from '../lib/numbers'
import { monthLabel } from '../../shared/lib/format'

// Global Oil Trade Flows on Market Pulse. Four collapsible sections, each loading its own
// /api/global-trade/* view on first open: JODI rankings and baskets, a country drill-down, customs bilateral flows
// (importer- and exporter-reported side by side) and descriptive highlights. Reporting countries only; no forecast.

const YEAR_COLORS = ['#f2f4f7', '#3987e5', '#2ea043', '#d9a426', '#9085e9']
const GROWTH = '#37d39a', DECLINE = '#ff6b6b'
// Validated categorical order (dataviz palette, dark surface #10161f). Each flow keeps its colour in every chart.
const CATEGORICAL = ['#3987e5', '#d95926', '#199e70', '#c98500', '#d55181', '#9085e9']
const METRIC_COLORS: Record<TradeMetricKey | 'net_crude' | 'net_products', string> = {
  crude_production: '#3987e5', crude_imports: '#d95926', crude_exports: '#199e70', refinery_intake: '#c98500',
  product_imports: '#d95926', product_exports: '#199e70', net_crude: '#9085e9', net_products: '#d55181'
}

const kt = (tonnes: number | null | undefined) => tonnes == null ? '—' : grouped(tonnes / 1000, tonnes < 10_000 ? 1 : 0)
const tone = (value: number | null | undefined) => value == null || value === 0 ? 'text-subtle' : value > 0 ? 'text-positive' : 'text-negative'
const STATUS_TONE: Record<ReportingStatus, string> = { current: 'text-positive', lagging: 'text-amber', stale: 'text-negative', none: 'text-muted' }


const RANGE_OPTIONS = RANGES.map(r => ({ value: r, label: r }))

function Box({ children }: { children: ReactNode }) {
  return <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">{children}</div>
}

function Loading({ label }: { label: string }) {
  return <p
    role="status"
    className="flex items-center gap-2 px-1 py-6 text-xs text-muted"
  >
    <span
      className="h-2 w-2 animate-pulse rounded-full bg-accent"
      aria-hidden="true"
    />
    {label}
  </p>
}

function Empty({ label }: { label: string }) {
  return <p className="rounded-lg border border-dashed border-edge px-3 py-6 text-center text-xs text-muted">{label}</p>
}

function Legend({ items }: { items: Array<{ label: string; color: string; dashed?: boolean }> }) {
  return (
    <ul className="flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-subtle" aria-label="Legend">
      {items.map(item => <li key={item.label} className="flex items-center gap-1">
        <span
          aria-hidden="true"
          className="inline-block w-3 border-t-2"
          style={{
            borderColor: item.color,
            borderStyle: item.dashed ? 'dashed' : 'solid'
          }}
        />
        {item.label}
      </li>)}
    </ul>
  )
}

/** Collapsible sub-section; children render only once opened, so each section loads on demand. */
function Section({ id, title, aside, open, onToggle, children }: {
  id: string;
  title: string;
  aside?: string;
  open: boolean;
  onToggle: (open: boolean) => void;
  children: ReactNode
}) {
  return (
    <details id={id} open={open} className="group/section min-w-0 rounded-lg border border-edge/70"
      onToggle={event => onToggle((event.currentTarget as HTMLDetailsElement).open)}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-3 py-2">
        <h3 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-foreground">
          <span className="mr-1 inline-block transition group-open/section:rotate-90">▸</span>
          {title}
        </h3>
        {aside ? <span className="text-[10px] text-muted">{aside}</span> : null}
      </summary>
      {open ? <div className="border-t border-edge/70 px-3 py-3">{children}</div> : null}
    </details>
  )
}

// Section 1 — Global overview ----------------------------------------------------------------------------------------

type OverviewKey = keyof GlobalTradeOverview['metrics']
const OVERVIEW_TABS: Array<{ value: OverviewKey; label: string }> = [
  { value: 'crude_imports', label: 'Crude importers' }, { value: 'crude_exports', label: 'Crude exporters' },
  { value: 'product_imports', label: 'Product importers' }, { value: 'product_exports', label: 'Product exporters' }
]
type Horizon = 'd1' | 'd3' | 'd12'
const HORIZONS: Array<{ value: Horizon; label: string; title: string }> = [
  { value: 'd1', label: '1M', title: 'Month on previous month' },
  { value: 'd3', label: '3M', title: 'Three-month average against the three months before' },
  { value: 'd12', label: '12M', title: 'Month on the same month a year earlier' }
]

function AssessmentMark({ code }: { code: number | null }) {
  if (code == null || code === 1) return null
  return <span title={`JODI assessment ${code}: ${ASSESSMENT_LABELS[code] ?? 'unknown'}`} className="ml-1 text-[9px] text-amber">A{code}</span>
}

function RankTable({ metric, onCountry, horizon }: { metric: MetricOverview; onCountry: (code: string) => void; horizon: Horizon }) {
  const [all, setAll] = useState(false)
  const rows = all ? metric.rows : metric.rows.slice(0, 12)
  if (!metric.rows.length) return <Empty label={`No country reported ${monthLabel(metric.month)}.`} />
  return (
    <div className="min-w-0 overflow-x-auto">
      <table className="w-full text-[11px]">
        <caption className="sr-only">{metric.definition.label} by country, {monthLabel(metric.month)}, kb/d</caption>
        <thead className="text-[10px] uppercase tracking-wider text-muted">
          <tr>
            <th className="py-1 pr-2 text-left font-semibold">#</th>
            <th className="py-1 pr-2 text-left font-semibold">Country</th>
            <th className="py-1 pr-2 text-right font-semibold">kb/d</th>
            {HORIZONS.map(h => <th
              key={h.value}
              title={h.title}
              className={`py-1 pr-2 text-right font-semibold ${h.value === horizon ? 'text-accent-text' : ''}`}
            >Δ{h.label}</th>)}
            <th className="py-1 text-right font-semibold">YoY %</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => <tr key={row.code} className="border-t border-edge/50">
            <td className="py-1 pr-2 font-mono text-muted">{i + 1}</td>
            <td className="py-1 pr-2">
              <button
                type="button"
                onClick={() => onCountry(row.code)}
                className="text-left text-foreground hover:text-accent-text hover:underline"
                title={`Open ${row.name} in the country drill-down`}
              >
                {row.name}
              </button>
              {row.inScope ? null : <span className="ml-1 text-[9px] text-muted" title="Outside the core country list">·</span>}
              <AssessmentMark code={row.assessment} />
              {row.zeroFlag ? <span
                className="ml-1 text-[9px] text-amber"
                title="This month or a comparison month is a reported zero in a series that normally runs above 50 kb/d; possibly a placeholder"
              >0?</span> : null}
              {row.note ? <span
                className="ml-1 text-[9px] text-amber"
                title={row.note}
              >calc.</span> : null}
            </td>
            <td className="py-1 pr-2 text-right font-mono text-foreground">{grouped(row.value)}</td>
            {HORIZONS.map(h => <td key={h.value} className={`py-1 pr-2 text-right font-mono ${tone(row[h.value])}`}>{signedGrouped(row[h.value])}</td>)}
            <td className={`py-1 text-right font-mono ${tone(row.d12Pct)}`}>{signedGrouped(row.d12Pct, 1, '%')}</td>
          </tr>)}
        </tbody>
      </table>
      {metric.rows.length > 12 ? <button
        type="button"
        className="mt-1 text-[11px] text-accent-text hover:underline"
        onClick={() => setAll(!all)}
      >
        {all ? 'Show top 12' : `Show all ${metric.rows.length} reporting countries`}
      </button> : null}
    </div>
  )
}

function Movers({ metric, horizon }: { metric: MetricOverview; horizon: Horizon }) {
  const ranked = metric.rows.filter(row => row[horizon] != null && !row.zeroFlag)
  const flagged = metric.rows.filter(row => row.zeroFlag)
  const up = [...ranked].sort((a, b) => b[horizon]! - a[horizon]!).filter(row => row[horizon]! > 0).slice(0, 5)
  const down = [...ranked].sort((a, b) => a[horizon]! - b[horizon]!).filter(row => row[horizon]! < 0).slice(0, 5)
  const list = (rows: RankRow[], label: string) => (
    <div className="min-w-0">
      <h4 className="text-[10px] font-semibold uppercase tracking-wider text-muted">{label}</h4>
      {rows.length ? <ul className="mt-1 space-y-0.5 text-[11px]">{rows.map(row => <li key={row.code} className="flex justify-between gap-2">
        <span className="truncate text-subtle">{row.name}</span><span className={`font-mono ${tone(row[horizon])}`}>{signedGrouped(row[horizon])}</span></li>)}</ul>
        : <p className="mt-1 text-[11px] text-muted">None</p>}
    </div>
  )
  return (
    <div className="grid grid-cols-2 gap-3">
      {list(up, 'Largest increases')}
      {list(down, 'Largest decreases')}
      <p className="col-span-2 text-[10px] text-muted">{ranked.length} of {metric.rows.length} ranked countries have the months this change needs; kb/d.{flagged.length ? <span className="text-amber"> Not listed (suspect zero reports): {flagged.map(row => row.name).join(', ')}.</span> : null}</p>
    </div>
  )
}

function Coverage({ metric }: { metric: MetricOverview }) {
  const current = metric.monthCounts.find(item => item.period === metric.month)?.count ?? metric.rows.length
  return (
    <div className="space-y-1 text-[11px]">
      <p className="text-subtle">Reporting {monthLabel(metric.month)}: <b className="font-mono">
        {current}
      </b> of {metric.coverage.everReported} countries that have ever reported · lagging ≤3 months: {metric.coverage.lagging} · stale: {metric.coverage.stale}</p>
      <div className="flex items-end gap-0.5" aria-label="Reporting countries per month">
        {[...metric.monthCounts].reverse().map(item => {
          const max = Math.max(...metric.monthCounts.map(m => m.count), 1)
          return <span
            key={item.period}
            title={`${monthLabel(item.period)}: ${item.count} countries`}
            className={`inline-block w-3 rounded-sm ${item.period === metric.month ? 'bg-cyan' : 'bg-line/60'}`}
            style={{ height: `${Math.max(
                2,
                item.count / max * 24
              )}px` }}
          />
        })}
        <span className="ml-1 text-[9px] text-muted">reporters, last 13 months</span>
      </div>
      {metric.coverage.scopeMissing.length ? <p className="text-amber">Not in this ranking (core list): {metric.coverage.scopeMissing.map(item => `${item.name} (${item.lastPeriod ? `last ${item.lastPeriod}` : 'never reported'})`).join(' · ')}</p> : null}
    </div>
  )
}

function BasketChart({ metric }: { metric: MetricOverview }) {
  const [range, setRange] = useState<HistoryRange>('10Y')
  const rows = inRange(metric.basket.history, range)
  const gaps = rows.filter(row => row.value == null).length
  return (
    <div className="min-w-0 space-y-1">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-subtle">Consistent basket: <b>
          {metric.basket.members.length}
        </b> countries reporting all {metric.basket.months} months to {monthLabel(metric.basket.endMonth)} · Δ1M <b className={`font-mono ${tone(metric.basket.changes.d1)}`}>
            {signedGrouped(metric.basket.changes.d1)}
          </b> · Δ3M <b className={`font-mono ${tone(metric.basket.changes.d3)}`}>
            {signedGrouped(metric.basket.changes.d3)}
          </b> · Δ12M <b className={`font-mono ${tone(metric.basket.changes.d12)}`}>
            {signedGrouped(metric.basket.changes.d12)}
          </b> kb/d</p>
        <CompactSegmented wrap label="Basket history range" value={range} onChange={setRange} options={RANGE_OPTIONS} />
      </div>
      {rows.length ? <div className="h-44"><RowsChart
                                             rows={rows}
                                             height={'100%'}
                                             x={{ kind: 'category', value: 'period', tick: v => String(v).slice(0, 4) }}
                                             formatAxis={{ left: v => grouped(Number(v)) }}
                                             domain={{ left: ['auto', 'auto'] }}
                                             legend={false}
                                             series={[
                                               { id: 'value', value: 'value', label: 'value', color: '#4cc9f0', width: 2 },
                                             ]}
                                             tooltip={(point, _label, entries) => {
                                               const active = true
                                               const payload = rowTooltipEntries(point, entries)
                                               const row = active
                                                 ? (payload?.[0]?.payload as { period: string; value: number | null } | undefined)
                                                 : undefined
                                               return row ? (
                                                 <Box>
                                                   <p className="font-semibold text-foreground">{monthLabel(row.period)}</p>
                                                   <p>
                                                     {row.value == null ? (
                                                       'A basket member did not report; not summed'
                                                     ) : (
                                                       <>
                                                         Basket <b className="font-mono">{grouped(row.value)} kb/d</b>
                                                       </>
                                                     )}
                                                   </p>
                                                 </Box>
                                               ) : null
                                             }}
                                           /></div> : <Empty label="No month in which every basket member reported." />}
      <details className="text-[10px] text-muted">
        <summary className="cursor-pointer">Basket members{gaps ? ` · ${gaps} month(s) in this range not summed because a member is missing` : ''}</summary>
        <p className="mt-1">{metric.basket.members.map(m => m.name).join(', ')}. Sum of these reporters only — not a world total. Earlier history starts when every member reported.</p>
      </details>
    </div>
  )
}

function OverviewSection({ onCountry }: { onCountry: (code: string) => void }) {
  const [month, setMonth] = useState('')
  const [tab, setTab] = useState<OverviewKey>('crude_imports')
  const [horizon, setHorizon] = useState<Horizon>('d12')
  const result = useApi(signal => api.globalTradeOverview(month || undefined, signal), [month])
  const data = result.data
  if (result.error) return <ErrorState message={result.error} />
  if (!data) return <Loading label="Loading JODI crude and product trade for every reporting country…" />
  const metric = data.metrics[tab]
  const shownMonth = metric.monthCounts.find(item => item.period === metric.month)
  const before = metric.monthCounts[metric.monthCounts.findIndex(item => item.period === metric.month) + 1]
  const partial = shownMonth && before && shownMonth.count < before.count * 0.9
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CompactSegmented wrap label="Ranking" value={tab} onChange={setTab} options={OVERVIEW_TABS} />
        <div className="flex flex-wrap items-center gap-1.5">
          <label className="text-[11px] text-muted">Month{' '}
            <select
              value={month}
              onChange={event => setMonth(event.target.value)}
              className="rounded border border-edge bg-ink px-1.5 py-0.5 text-[11px] text-foreground"
            >
              <option value="">Ranking month per series</option>
              {metric.monthCounts.map(item => <option key={item.period} value={item.period}>{monthLabel(item.period)} · {item.count} reporters</option>)}
            </select>
          </label>
          <CompactSegmented wrap label="Change horizon" value={horizon} onChange={setHorizon} options={HORIZONS} />
          {result.loading ? <span role="status" className="text-[11px] text-muted">Updating…</span> : null}
        </div>
      </div>
      {partial ? <p
        role="note"
        className="rounded border border-amber/40 bg-amber/10 px-2 py-1 text-[11px] text-amber"
      >Partial month: only {shownMonth.count} countries have reported {monthLabel(metric.month)} ({before.count} reported the month before). Rankings cover early reporters only.</p> : null}
      <p className="text-[11px] text-muted">{metric.definition.label} · {monthLabel(metric.month)}{metric.month === metric.referenceMonth ? ' (ranking month)' : ''} · {metric.definition.definition} Newest month in the file: {monthLabel(metric.datasetLastPeriod)}.</p>
      <div className="grid gap-4 lg:grid-cols-12">
        <div className="min-w-0 lg:col-span-7"><RankTable key={`${tab}-${metric.month}`} metric={metric} onCountry={onCountry} horizon={horizon} /></div>
        <div className="min-w-0 space-y-3 lg:col-span-5"><Movers metric={metric} horizon={horizon} /><Coverage metric={metric} /></div>
      </div>
      <BasketChart metric={metric} />
      <p className="text-[10px] leading-4 text-muted">
        Source: {data.meta.source}; {data.meta.unit}. Primary file checked {data.meta.primary.checkedAt?.slice(
          0,
          10
        ) ?? 'unknown'} (JODI modified {data.meta.primary.lastModified ?? 'unknown'}), secondary checked {data.meta.secondary.checkedAt?.slice(
          0,
          10
        ) ?? 'unknown'}.
        {' '}{data.meta.notes.join(' ')} Δ3M compares three-month averages and needs all six months. A2/A3: JODI assessment “consult metadata” / “not
          assessed”; “·” marks countries outside the core list.
      </p>
    </div>
  )
}

// Section 2 — Country drill-down ---------------------------------------------------------------------------------------

type CountryView = 'history' | 'seasonal' | 'yoy'
const SERIES_ORDER: Array<TradeMetricKey | 'net_crude' | 'net_products'> = [
  'crude_production',
  'refinery_intake',
  'crude_imports',
  'crude_exports',
  'net_crude',
  'product_imports',
  'product_exports',
  'net_products'
]
const NET_LABELS = { net_crude: 'Net crude imports', net_products: 'Net product imports' }

type Point = { period: string; value: number | null }

function useCountrySeries(data: GlobalTradeCountry) {
  return useMemo(() => {
    const s = data.series
    const pts = (key: TradeMetricKey): Point[] => s[key].points.map(p => ({ period: p.period, value: p.value }))
    return {
      ...Object.fromEntries((Object.keys(s) as TradeMetricKey[]).map(key => [key, pts(key)])),
      net_crude: netSeries(pts('crude_imports'), pts('crude_exports')),
      net_products: netSeries(pts('product_imports'), pts('product_exports'))
    } as Record<typeof SERIES_ORDER[number], Point[]>
  }, [data])
}

function SmallChart({ title, color, points, view, range }: { title: string; color: string; points: Point[]; view: CountryView; range: HistoryRange }) {
  const visible = inRange(points, range)
  const seasonal = useMemo(() => seasonalYears(points, 5), [points])
  const yoy = useMemo(() => inRange(yoySeries(points), range), [points, range])
  if (!points.some(p => p.value != null)) return <section className="min-w-0 rounded-lg border border-edge/70 p-2">
    <h4 className="text-[11px] font-semibold text-foreground">
      {title}
    </h4>
    <Empty label="Not reported" />
  </section>
  return (
    <section className="min-w-0 rounded-lg border border-edge/70 p-2" aria-label={title}>
      <h4 className="text-[11px] font-semibold text-foreground">{title}</h4>
      <div className="mt-1 h-32"><>{view === 'seasonal' ? (
          <RowsChart
            rows={seasonal.rows}
            height={'100%'}
            x={{ kind: 'category', value: 'month' }}
            formatAxis={{ left: v => grouped(Number(v)) }}
            domain={{ left: ['auto', 'auto'] }}
            legend={false}
            series={[
              ...[...seasonal.years].reverse().map(y => {
                const i = seasonal.years.indexOf(y)
                return { id: String(y), value: String(y), label: String(y), color: YEAR_COLORS[i], width: i === 0 ? 2.25 : 1.25 }
              }),
            ]}
            tooltip={(point, _label, entries) => {
              const active = true
              const payload = rowTooltipEntries(point, entries)
              const row = active ? (payload?.[0]?.payload as Record<string, number | string | null> | undefined) : undefined
              return row ? (
                <Box>
                  <p className="font-semibold text-foreground">{row.month}</p>
                  {seasonal.years.map((y, i) => (
                    <p key={y} style={{ color: YEAR_COLORS[i] }}>
                      {y}:{' '}
                      <b className="font-mono">
                        {row[String(y)] == null ? 'not reported' : `${grouped(row[String(y)] as number)} kb/d`}
                      </b>
                    </p>
                  ))}
                </Box>
              ) : null
            }}
          />
        ) : view === 'yoy' ? (
          <RowsChart
            rows={yoy}
            height={'100%'}
            x={{ kind: 'category', value: 'period', tick: v => `'${String(v).slice(2, 4)}` }}
            formatAxis={{ left: v => signedGrouped(Number(v)) }}
            legend={false}
            references={[{ value: 0, color: 'rgb(var(--color-edge))', label: '' }]}
            series={[
              {
                id: 'yoy',
                value: 'yoy',
                label: 'yoy',
                kind: 'bar',
                bars: r => ({ fill: (r.yoy ?? 0) >= 0 ? GROWTH : DECLINE, opacity: 0.75 }),
              },
            ]}
            tooltip={(point, _label, entries) => {
              const active = true
              const payload = rowTooltipEntries(point, entries)
              const row = active
                ? (payload?.[0]?.payload as { period: string; value: number | null; yoy: number | null } | undefined)
                : undefined
              return row ? (
                <Box>
                  <p className="font-semibold text-foreground">{monthLabel(row.period)}</p>
                  <p>
                    Value <b className="font-mono">{grouped(row.value)} kb/d</b>
                  </p>
                  <p>
                    YoY <b className="font-mono">{row.yoy == null ? 'needs both months' : signedGrouped(row.yoy, 0, ' kb/d')}</b>
                  </p>
                </Box>
              ) : null
            }}
          />
        ) : (
          <RowsChart
            rows={visible}
            height={'100%'}
            x={{
              kind: 'category',
              value: 'period',
              tick: v => (range === '1Y' ? String(v).slice(2) : `'${String(v).slice(2, 4)}`),
            }}
            formatAxis={{ left: v => grouped(Number(v)) }}
            domain={{ left: ['auto', 'auto'] }}
            legend={false}
            references={[...(title.startsWith('Net') ? [{ value: 0, color: 'rgb(var(--color-edge))', label: '' }] : [])]}
            series={[{ id: 'value', value: 'value', label: 'value', color: color, width: 2 }]}
            tooltip={(point, _label, entries) => {
              const active = true
              const payload = rowTooltipEntries(point, entries)
              const row = active ? (payload?.[0]?.payload as Point | undefined) : undefined
              return row ? (
                <Box>
                  <p className="font-semibold text-foreground">{monthLabel(row.period)}</p>
                  <p>{row.value == null ? 'Not reported (gap kept)' : <b className="font-mono">{grouped(row.value)} kb/d</b>}</p>
                </Box>
              ) : null
            }}
          />
        )}</></div>
      {view === 'seasonal' ? <p className="text-[9px] text-muted">
        {seasonal.years.map((y, i) => <span
          key={y}
          className="mr-1.5"
          style={{ color: YEAR_COLORS[i] }}
        >
          {y}
        </span>)}
      </p> : null}
    </section>
  )
}

function CountryBody({ data, onCountry }: { data: GlobalTradeCountry; onCountry: (code: string) => void }) {
  const [view, setView] = useState<CountryView>('history')
  const [range, setRange] = useState<HistoryRange>('5Y')
  const series = useCountrySeries(data)
  const scope = data.countries.filter(c => c.inScope), others = data.countries.filter(c => !c.inScope)
  const tiles = SERIES_ORDER.map(key => {
    const points = series[key]
    const last = [...points].reverse().find(p => p.value != null) ?? null
    const base = last ? points.find(p => p.period === `${Number(last.period.slice(0, 4)) - 1}${last.period.slice(4)}`)?.value ?? null : null
    const meta = key === 'net_crude' || key === 'net_products' ? null : data.series[key]
    const reference = meta?.referenceMonth ?? data.series[key === 'net_crude' ? 'crude_imports' : 'product_imports'].referenceMonth
    const status = reportingStatus(last?.period ?? null, reference ?? data.meta.datasetLastPeriod ?? '')
    const assessment = meta && last ? meta.points.find(p => p.period === last.period)?.assessment ?? null : null
    const lookup = new Map(points.map(p => [p.period, p.value]))
    const zero = meta != null && last != null && suspectZero(period => lookup.get(period) ?? null, last.period)
    return {
      zero,
      key,
      label: meta?.definition.label ?? NET_LABELS[key as 'net_crude'],
      last,
      yoy: last?.value != null && base != null ? last.value - base : null,
      status,
      reference,
      meta,
      assessment
    }
  })
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label className="text-[11px] text-muted">Country{' '}
          <select
            value={data.country.code}
            onChange={event => onCountry(event.target.value)}
            className="rounded border border-edge bg-ink px-1.5 py-0.5 text-[11px] text-foreground"
          >
            <optgroup label="Core countries">{scope.map(c => <option key={c.code} value={c.code}>{c.name}</option>)}</optgroup>
            <optgroup label="Other reporting countries">{others.map(c => <option key={c.code} value={c.code}>{c.name}</option>)}</optgroup>
          </select>
        </label>
        <div className="flex flex-wrap gap-1.5">
          <CompactSegmented wrap
            label="View"
            value={view}
            onChange={setView}
            options={[
              {
                value: 'history',
                label: 'Monthly'
              },
              {
                value: 'seasonal',
                label: 'Seasonal'
              },
              {
                value: 'yoy',
                label: 'YoY'
              }
            ]}
          />
          {view !== 'seasonal' ? <CompactSegmented wrap label="Range" value={range} onChange={setRange} options={RANGE_OPTIONS} /> : null}
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:grid-cols-8">
        {tiles.map(tile => <div key={tile.key} className="min-w-0 rounded-lg border border-edge/70 p-2">
          <p
            className="truncate text-[10px] font-semibold uppercase tracking-wider text-muted"
            title={tile.meta?.definition.definition ?? 'Imports − exports, only for months with both flows reported'}
          >
            {tile.label}
          </p>
          <p className="font-mono text-sm text-foreground">{grouped(tile.last?.value)}<span className="ml-1 text-[10px] text-muted">kb/d</span></p>
          <p className="text-[10px] text-muted">YoY <b className={`font-mono ${tone(tile.yoy)}`}>{signedGrouped(tile.yoy)}</b></p>
          <p
            className={`text-[10px] ${STATUS_TONE[tile.status]}`}
            title={`Judged against the ranking month ${tile.reference ?? '—'}`}
          >{tile.last ? monthLabel(tile.last.period) : 'never reported'} · {tile.status}</p>
          {tile.meta ? <p
            className="text-[9px] text-muted"
            title="Months without an observation in the last five years (from the first report)"
          >
            {tile.meta.missingLast5y ? `${tile.meta.missingLast5y} gap month(s) in 5Y` : 'no gaps in 5Y'}
            {tile.assessment && tile.assessment !== 1 ? ` · A${tile.assessment}` : ''}
          </p> : null}
          {tile.meta?.note ? <p className="text-[9px] text-amber" title={tile.meta.note}>calculated, not measured</p> : null}
          {tile.zero ? <p
            className="text-[9px] text-amber"
            title="A reported zero in a series that normally runs above 50 kb/d; possibly a placeholder, not a measured zero"
          >reported 0, possibly a placeholder</p> : null}
        </div>)}
      </div>
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        {SERIES_ORDER.map(key => <SmallChart
          key={key}
          title={key === 'net_crude' || key === 'net_products' ? NET_LABELS[key] : data.series[key].definition.label}
          color={METRIC_COLORS[key]}
          points={series[key]}
          view={view}
          range={range}
        />)}
      </div>
      <p className="text-[10px] leading-4 text-muted">
        {data.country.name} · {data.meta.source}, kb/d. Net = imports − exports, only in months reporting both. Gaps stay gaps (never interpolated). Seasonal: the
          newest five calendar years; YoY: same month a year earlier.
        {' '}Status compares each series' latest month with the ranking month across all countries. Each chart has its own scale.
        {' '}{(Object.values(data.series)).filter(s => s.note).map(s => `${s.definition.label}: ${s.note}`).join(' ')}
        {' '}JODI publishes no historical release dates; values are the current stored vintage (primary checked {data.meta.primary.checkedAt?.slice(
          0,
          10
        ) ?? 'unknown'}).
      </p>
    </div>
  )
}

function CountrySection({ country, onCountry }: { country: string; onCountry: (code: string) => void }) {
  const result = useApi(signal => api.globalTradeCountry(country, signal), [country])
  if (result.error) return <ErrorState message={result.error} />
  if (!result.data || (result.loading && result.data.country.code !== country)) return <Loading label={`Loading ${country} crude, refinery and product series…`} />
  return <CountryBody data={result.data} onCountry={onCountry} />
}

// Section 3 — Bilateral trade ------------------------------------------------------------------------------------------

const BASIS_OPTIONS: Array<{ value: BasisMode; label: string; title: string }> = [
  { value: 'preferred', label: 'Importer, mirror fill', title: 'Importer-reported; the exporter report only where the importer report is missing' },
  { value: 'importer', label: 'Importer-reported', title: 'Only the importing country’s own customs figures' },
  { value: 'exporter', label: 'Exporter-reported', title: 'Only the exporting country’s own customs figures' }
]

function BilateralBody({ data, country, onCountry, product, onProduct }: {
  data: GlobalTradeBilateral;
  country: string;
  onCountry: (code: string) => void;
  product: string;
  onProduct: (code: string) => void
}) {
  const [dir, setDir] = useState<FlowDirection>('out')
  const [mode, setMode] = useState<BasisMode>('preferred')
  const [range, setRange] = useState<HistoryRange>('ALL')
  const [picked, setPicked] = useState('')
  const name = (code: string) => data.names[code] ?? code
  const obs = data.pairs
  const periods = useMemo(() => [...new Set(obs.filter(o => o.dir === dir).map(o => o.period))].sort().reverse(), [obs, dir])
  const month = periods.includes(picked) ? picked : periods[0] ?? ''
  const rows = useMemo(() => month ? pairRows(obs, dir, month, mode) : [], [obs, dir, month, mode])
  const total = identifiedTotal(rows)
  // Counterparts and colours come from the preferred basis so a basis switch never repaints a line.
  const colours = useMemo(() => counterpartHistory(obs, dir, 'preferred').counterparts, [obs, dir])
  const history = useMemo(() => {
    const result = counterpartHistory(obs, dir, mode, 12)
    return { ...result, rows: inRange(result.rows as Array<{ period: string } & Record<string, number | string | null>>, range) }
  }, [obs, dir, mode, range])
  const shown = colours.filter(cp => history.counterparts.includes(cp))
  const coverage = useMemo(() => mirrorCoverage(obs, dir).slice(-12).reverse(), [obs, dir])
  const reported = data.reportedTotals.filter(item => item.dir === dir && item.period === month)
  const groups = { crude: data.products.filter(p => p.class === 'crude'), refined: data.products.filter(p => p.class === 'refined') }
  const flowWord = dir === 'out' ? 'Exports from' : 'Imports into'
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <label className="text-[11px] text-muted">Country{' '}
          <select
            value={country}
            onChange={event => onCountry(event.target.value)}
            className="max-w-[12rem] rounded border border-edge bg-ink px-1.5 py-0.5 text-[11px] text-foreground"
          >
            {data.countries.some(c => c.code === country) ? null : <option value={country}>{name(country)} (no customs data)</option>}
            {data.countries.map(c => <option key={c.code} value={c.code}>{c.name}</option>)}
          </select>
        </label>
        <label className="text-[11px] text-muted">Product{' '}
          <select
            value={product}
            onChange={event => onProduct(event.target.value)}
            className="max-w-[14rem] rounded border border-edge bg-ink px-1.5 py-0.5 text-[11px] text-foreground"
          >
            <optgroup label="Crude">{groups.crude.map(p => <option key={p.code} value={p.code}>{p.name}</option>)}</optgroup>
            <optgroup label="Refined products (native families)">
              {groups.refined.map(p => <option
                key={p.code}
                value={p.code}
              >{p.name} · {p.sources.join(', ')}</option>)}
            </optgroup>
          </select>
        </label>
        <CompactSegmented wrap
          label="Direction"
          value={dir}
          onChange={setDir}
          options={[
            {
              value: 'out',
              label: 'Exports / destinations'
            },
            {
              value: 'in',
              label: 'Imports / origins'
            }
          ]}
        />
        <CompactSegmented wrap label="Reporting basis" value={mode} onChange={setMode} options={BASIS_OPTIONS} />
      </div>
      <p className="text-[11px] text-muted">{data.meta.product.definition}</p>
      {data.meta.mirror ? <MirrorSummary entry={data.meta.mirror} name={name} /> : null}
      {!obs.filter(o => o.dir === dir).length ? <Empty label={`No customs observation of ${data.meta.product.name.toLowerCase()} ${dir === 'out' ? 'exports from' : 'imports into'} ${data.meta.countryName} in the prepared slices.`} /> : <>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-[11px] text-subtle">{flowWord} {data.meta.countryName}, {monthLabel(month)}: identified counterparts <b className="font-mono">{kt(total.value)} kt</b> across {total.counterparts} · <span className="text-amber">partial: only partners in the available reports, not a national total</span>
            {reported.map(item => <span key={item.source}> · {data.meta.countryName}'s own published total ({item.source}) <b className="font-mono">{kt(item.t)} kt</b>{total.value != null && item.t > 0 ? ` (identified = ${grouped(total.value / item.t * 100)}%)` : ''}</span>)}</p>
          <label className="text-[11px] text-muted">Month{' '}
            <select
              value={month}
              onChange={event => setPicked(event.target.value)}
              className="rounded border border-edge bg-ink px-1.5 py-0.5 text-[11px] text-foreground"
            >
              {periods.map(p => <option key={p} value={p}>{monthLabel(p)}</option>)}
            </select>
          </label>
        </div>
        <div className="grid gap-4 xl:grid-cols-12">
          <div className="min-w-0 overflow-x-auto xl:col-span-6">
            <table className="w-full text-[11px]">
              <caption className="sr-only">{flowWord} {data.meta.countryName} by counterpart, {monthLabel(month)}, thousand tonnes</caption>
              <thead className="text-[10px] uppercase tracking-wider text-muted"><tr>
                <th className="py-1 pr-2 text-left font-semibold">{dir === 'out' ? 'Destination' : 'Origin'}</th>
                <th className="py-1 pr-2 text-right font-semibold" title="Reported by the importing country">Importer kt</th>
                <th className="py-1 pr-2 text-right font-semibold" title="Reported by the exporting country">Exporter kt</th>
                <th className="py-1 pr-2 text-right font-semibold" title="(importer − exporter) / exporter">Gap</th>
                <th className="py-1 text-right font-semibold">Counted kt</th></tr></thead>
              <tbody>{rows.slice(0, 25).map(row => <tr key={row.cp} className={`border-t border-edge/50 ${row.withinAggregate ? 'opacity-60' : ''}`}>
                <td className="py-1 pr-2 text-foreground">
                  {name(row.cp)}
                  {row.withinAggregate ? <span
                    className="ml-1 text-[9px] text-muted"
                    title="Already inside the EU-27 aggregate row this month; not counted again"
                  >in EU-27</span> : null}
                </td>
                <td
                  className="py-1 pr-2 text-right font-mono"
                  title={row.importer ? `${row.importer.source} · reporter ${name(row.importer.reporter)}` : 'No importer report'}
                >
                  {kt(row.importer?.t)}
                  {row.importer?.estimated ? <span className="text-amber"> est</span> : null}
                </td>
                <td
                  className="py-1 pr-2 text-right font-mono"
                  title={row.exporter ? `${row.exporter.source} · reporter ${name(row.exporter.reporter)}` : 'No exporter report'}
                >
                  {kt(row.exporter?.t)}
                  {row.exporter?.estimated ? <span className="text-amber"> est</span> : null}
                </td>
                <td className="py-1 pr-2 text-right font-mono text-muted">{signedGrouped(row.gapPct, 0, '%')}</td>
                <td className="py-1 text-right font-mono text-foreground">
                  {row.withinAggregate ? '—' : kt(row.used)}
                  {row.usedBasis === 'exporter' && mode === 'preferred' && !row.withinAggregate ? <span
                    className="ml-1 text-[9px] text-amber"
                    title="Importer report missing; exporter-reported mirror used"
                  >mirror</span> : null}
                </td>
              </tr>)}</tbody>
            </table>
            {rows.length > 25 ? <p className="text-[10px] text-muted">{rows.length - 25} smaller counterparts not listed (included in the identified total).</p> : null}
          </div>
          <div className="min-w-0 space-y-2 xl:col-span-6">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h4 className="text-[10px] font-semibold uppercase tracking-wider text-muted">History by {dir === 'out' ? 'destination' : 'origin'} · kt/month</h4>
              <CompactSegmented wrap label="Bilateral history range" value={range} onChange={setRange} options={RANGE_OPTIONS} />
            </div>
            {shown.length ? <>
              <div className="h-48"><RowsChart
                                      rows={history.rows}
                                      height={'100%'}
                                      x={{ kind: 'category', value: 'period' }}
                                      formatAxis={{ left: v => kt(Number(v)) }}
                                      legend={false}
                                      series={[
                                        ...shown.map(cp => ({
                                          id: cp,
                                          value: cp,
                                          label: cp,
                                          color: CATEGORICAL[colours.indexOf(cp)],
                                          width: 2,
                                          dots: history.rows.length < 24 ? { radius: 2 } : undefined,
                                        })),
                                      ]}
                                      tooltip={(point, _label, entries) => {
                                        const active = true
                                        const payload = rowTooltipEntries(point, entries)
                                        const row = active
                                          ? (payload?.[0]?.payload as Record<string, number | string | null> | undefined)
                                          : undefined
                                        return row ? (
                                          <Box>
                                            <p className="font-semibold text-foreground">{monthLabel(String(row.period))}</p>
                                            {shown.map(cp => (
                                              <p key={cp}>
                                                <span style={{ color: CATEGORICAL[colours.indexOf(cp)] }}>■</span> {name(cp)}:{' '}
                                                <b className="font-mono">
                                                  {row[cp] == null ? 'no report' : `${kt(row[cp] as number)} kt`}
                                                </b>
                                                {row[`${cp}:basis`] === 'exporter' ? ' (exporter-reported)' : ''}
                                              </p>
                                            ))}
                                          </Box>
                                        ) : null
                                      }}
                                    /></div>
              <Legend items={shown.map(cp => ({ label: name(cp), color: CATEGORICAL[colours.indexOf(cp)] }))} />
            </> : <Empty label="No counterpart has observations under this basis." />}
            <table className="w-full text-[10px]">
              <caption className="text-left text-[10px] font-semibold uppercase tracking-wider text-muted">Mirror coverage (counterparts per month)</caption>
              <thead className="text-muted">
                <tr>
                  <th className="text-left font-normal">Month</th>
                  <th className="text-right font-normal">Both sides</th>
                  <th className="text-right font-normal">Importer only</th>
                  <th className="text-right font-normal">Exporter only</th>
                </tr>
              </thead>
              <tbody>
                {coverage.map(item => <tr
                  key={item.period}
                  className="border-t border-edge/40"
                >
                  <td>
                    {monthLabel(item.period)}
                  </td>
                  <td className="text-right font-mono">
                    {item.both}
                  </td>
                  <td className="text-right font-mono">
                    {item.importerOnly}
                  </td>
                  <td className="text-right font-mono">
                    {item.exporterOnly}
                  </td>
                </tr>)}
              </tbody>
            </table>
          </div>
        </div>
      </>}
      <div className="text-[10px] leading-4 text-muted">
        <p>Sources ({data.meta.product.name}, mass in tonnes, prepared {data.meta.publishedAt?.slice(
          0,
          10
        ) ?? 'unknown'}): {data.meta.sources.map(s => `${s.source} ${s.firstPeriod}–${s.lastPeriod}, ${s.reporters} reporter${s.reporters === 1 ? '' : 's'} (${s.basis})`).join(' · ')}.</p>
        {data.meta.duplicatesDropped.length ? <p>Equivalent observations dropped: {data.meta.duplicatesDropped.map(d => `${d.count} ${d.dropped} kept as ${d.kept}`).join(' · ')}.</p> : null}
        <p>{data.meta.notes.join(' ')}</p>
      </div>
    </div>
  )
}

/** The crude mirror layer's own coverage reading for a priority exporter: importer-reported markets only, a lower bound. */
function MirrorSummary({ entry, name }: { entry: NonNullable<GlobalTradeBilateral['meta']['mirror']>; name: (code: string) => string }) {
  const latest = entry.mirror.latest
  const blind = entry.blind_spots.unobserved_reference_importers.map(item => name(item.market))
  const stopped = entry.blind_spots.exporter_absent_from_publishing_markets
  return (
    <div className="rounded border border-edge/70 px-2.5 py-1.5 text-[11px] text-subtle" aria-label="Mirror-flow coverage">
      <p><span className="font-semibold text-foreground">Mirror coverage (importer-reported crude):</span>{' '}
        {latest ? `${monthLabel(latest.period)}: ${latest.indicator}.` : 'No importing market has recorded this exporter.'}
        {' '}JODI crude exports last numeric: <b className="font-mono">
          {entry.direct.jodi_last_numeric ? monthLabel(entry.direct.jodi_last_numeric) : 'never'}
        </b>
        {entry.direct.jodi_suspect_zero_months.length ? <span className="text-amber"> ({entry.direct.jodi_suspect_zero_months.length} suspect zero month{entry.direct.jodi_suspect_zero_months.length === 1 ? '' : 's'})</span> : null}.</p>
      {blind.length ? <p className="text-muted">Not observed at all: {blind.join(', ')}.</p> : null}
      {stopped.length ? <p className="text-muted">Stopped recording this exporter while still publishing: {stopped.map(item => `${name(item.market)} (last ${monthLabel(item.last_observed)})`).join(', ')}.</p> : null}
      <p className="text-muted">Observed-destination sums are lower bounds, not national exports; tonnes and barrels are kept apart (/api/energy/trade-mirror).</p>
    </div>
  )
}

function BilateralSection({ country, onCountry }: { country: string; onCountry: (code: string) => void }) {
  const [product, setProduct] = useState('crude')
  const result = useApi(signal => api.globalTradeBilateral(country, product, signal), [country, product])
  if (result.error) return <ErrorState message={result.error} />
  if (!result.data || (result.loading && (result.data.meta.country !== country || result.data.meta.product.code !== product))) return <Loading label={`Reading verified customs slices for ${product.replace(
    /_/g,
    ' '
  )} (large refined families can take several seconds the first time)…`} />
  return <BilateralBody data={result.data} country={country} onCountry={onCountry} product={product} onProduct={setProduct} />
}

// Section 4 — Market relevance -----------------------------------------------------------------------------------------

function RelevanceCard({ group, onCountry }: { group: RelevanceGroup; onCountry: (code: string) => void }) {
  return (
    <section className="min-w-0 rounded-lg border border-edge/70 p-2.5" aria-label={group.title}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h4 className="text-xs font-semibold text-foreground">{group.title}</h4>
        <span className="text-[10px] text-muted">{monthLabel(group.month)} · {group.rows.length} of {group.aggregate.of} reporting</span>
      </div>
      <p className="mt-1 text-[11px] text-subtle">Change among reporting members: m/m <b className={`font-mono ${tone(group.aggregate.d1)}`}>
        {signedGrouped(
          group.aggregate.d1,
          0,
          ' kb/d'
        )}
      </b> ({group.aggregate.d1Members} countries) · YoY <b className={`font-mono ${tone(group.aggregate.d12)}`}>
          {signedGrouped(
            group.aggregate.d12,
            0,
            ' kb/d'
          )}
        </b> ({group.aggregate.d12Members} countries)</p>
      {group.highlights.length ? <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-[11px] text-foreground">
        {group.highlights.map(h => <li key={h}>
          {h}
        </li>)}
      </ul>
        : <p className="mt-1.5 text-[11px] text-muted">No member's change exceeds the {LARGE_CHANGE_PERCENTILE}th percentile of its own history{group.key === 'atlantic_crude_exports' ? ' in the increasing direction' : ''}.</p>}
      <details className="mt-1.5 text-[11px]">
        <summary className="cursor-pointer text-muted">All {group.rows.length} reporting members</summary>
        <table className="mt-1 w-full">
          <thead className="text-[10px] text-muted">
            <tr>
              <th className="text-left font-normal">Country</th>
              <th className="text-right font-normal">kb/d</th>
              <th className="text-right font-normal">Δ1M</th>
              <th className="text-right font-normal">Δ3M</th>
              <th className="text-right font-normal">ΔYoY</th>
            </tr>
          </thead>
          <tbody>{group.rows.map(row => <tr key={row.code} className="border-t border-edge/40">
            <td>
              <button
                type="button"
                className="text-left text-foreground hover:text-accent-text hover:underline"
                onClick={() => onCountry(row.code)}
              >
                {row.name}
              </button>
              {row.large ? <span className="ml-1 text-[9px] text-accent-text">large</span> : null}
              {row.zeroFlag ? <span
                className="ml-1 text-[9px] text-amber"
                title="Suspect zero report"
              >0?</span> : null}
              {row.note ? <span
                className="ml-1 text-[9px] text-amber"
                title={row.note}
              >calc.</span> : null}
            </td>
            <td className="text-right font-mono">{grouped(row.value)}</td>
            <td
              className={`text-right font-mono ${tone(row.d1)}`}
              title={row.percentile1 == null ? 'Too little history for a percentile' : `Larger than ${Math.round(row.percentile1)}% of its monthly changes`}
            >
              {signedGrouped(row.d1)}
            </td>
            <td className={`text-right font-mono ${tone(row.d3)}`}>{signedGrouped(row.d3)}</td>
            <td
              className={`text-right font-mono ${tone(row.d12)}`}
              title={row.percentile12 == null ? 'Too little history for a percentile' : `Larger than ${Math.round(row.percentile12)}% of its YoY changes`}
            >
              {signedGrouped(row.d12)}
            </td>
          </tr>)}</tbody>
        </table>
      </details>
      {group.suspectZeros.length ? <p className="mt-1.5 text-[10px] text-amber">Reported zeros that look like placeholders (excluded from highlights and group changes): {group.suspectZeros.map(z => z.name).join(' · ')}</p> : null}
      {group.gaps.length ? <p className="mt-1.5 text-[10px] text-amber">Missing or stale for {monthLabel(group.month)} (excluded from every figure above): {group.gaps.map(g => `${g.name} (${g.lastPeriod ? `last ${g.lastPeriod}` : 'never reported'})`).join(' · ')}</p> : null}
    </section>
  )
}

function RelevanceSection({ onCountry }: { onCountry: (code: string) => void }) {
  const result = useApi(signal => api.globalTradeRelevance(signal), [])
  if (result.error) return <ErrorState message={result.error} />
  if (!result.data) return <Loading label="Ranking each country's change against its own history…" />
  const data = result.data
  return (
    <div className="space-y-3">
      <div className="grid gap-2 lg:grid-cols-2">{data.groups.map(group => <RelevanceCard key={group.key} group={group} onCountry={onCountry} />)}</div>
      <div className="text-[10px] leading-4 text-muted">
        <p>{data.meta.rule} {data.meta.notes.join(' ')}</p>
        <p className="mt-1">Bilateral coverage limits: {data.bilateralLimits.join(' ')}</p>
      </div>
    </div>
  )
}

// Panel ------------------------------------------------------------------------------------------------------------------

type SectionKey = 'overview' | 'country' | 'bilateral' | 'relevance'

/** Collapsed by default; opening it shows the overview, and each other section loads when first opened. */
export function GlobalTradeFlowsPanel() {
  const [open, setOpen] = useState<Record<SectionKey, boolean>>({ overview: true, country: false, bilateral: false, relevance: false })
  const [panelOpen, setPanelOpen] = useState(false)
  const [country, setCountry] = useState('US')
  const toggle = (key: SectionKey) => (value: boolean) => setOpen(previous => previous[key] === value ? previous : { ...previous, [key]: value })
  const drill = (code: string) => {
    setCountry(code)
    setOpen(previous => ({ ...previous, country: true }))
    requestAnimationFrame(() => document.getElementById('gtf-country')?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
  }
  return (
    <details
      id="global-trade-flows"
      className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => setPanelOpen((event.currentTarget as HTMLDetailsElement).open)}
    >
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>Global Oil Trade Flows</h2>
        <span className="text-[11px] text-muted">Crude & product importers/exporters · country drill-down · bilateral customs flows · JODI + customs · reporting countries only</span>
      </summary>
      <DataFreshness sources={['jodi', 'comtrade', 'eurostat', 'census_trade', 'petroleum_trade']} className="px-4 pt-2" />
      {panelOpen ? <div className="space-y-2 border-t border-edge px-4 py-3">
        <Section
          id="gtf-overview"
          title="Global overview"
          aside="Top importers & exporters · 1/3/12-month changes · coverage · consistent basket"
          open={open.overview}
          onToggle={toggle('overview')}
        >
          <OverviewSection onCountry={drill} />
        </Section>
        <Section
          id="gtf-country"
          title="Country drill-down"
          aside="Production, refinery intake, crude & product trade · seasonal · YoY"
          open={open.country}
          onToggle={toggle('country')}
        >
          <CountrySection
            country={country}
            onCountry={setCountry}
          />
        </Section>
        <Section
          id="gtf-bilateral"
          title="Bilateral trade"
          aside="Origin/destination · importer vs exporter reported · tonnes"
          open={open.bilateral}
          onToggle={toggle('bilateral')}
        >
          <BilateralSection
            country={country}
            onCountry={setCountry}
          />
        </Section>
        <Section
          id="gtf-relevance"
          title="Market relevance"
          aside="Asian crude imports · Atlantic Basin exports · refinery runs · product exports · gaps"
          open={open.relevance}
          onToggle={toggle('relevance')}
        >
          <RelevanceSection onCountry={drill} />
        </Section>
      </div> : null}
    </details>
  )
}
