import { commodityRequest, loadOptionIv } from './screenerApi.ts'
import { useMemo, useState } from 'react'
import { ComparisonChart, type ComparisonSpec } from '@savytskyi/charts/views/ComparisonChart'
import { MatrixChart } from '@savytskyi/charts/views/MatrixChart'
import { seriesColor } from '@savytskyi/charts/core/theme'
import { formatTimeLabel } from '@savytskyi/charts/core/time'
import { LoadingState } from '../../components/LoadingState.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { compounded, dayBefore, daysBetween, markets, monthDifference, pct, periods, symbols,
  type Benchmark, type History, type MarketRow, type Point, type ReturnPoint, type Symbol } from '../../../shared/commodities/screenerData.ts'

const controls = 'rounded border border-edge bg-panel px-2 py-1 text-foreground'
const panel = 'space-y-3 rounded-lg border border-edge bg-panel p-3'
const kinds = {
  performance: ['Normalized performance', 'Cumulative roll-linked futures returns from the first shared session in the selected range.'],
  heatmap: ['Performance heatmap', 'Returns through each market’s latest completed session.'],
  vol: ['Volatility', 'Annualized 21-session realized volatility and published 30-day ATM implied volatility. Observation dates can differ.'],
  curves: [
    'Forward curves',
    'Same-session prices versus the nearest priced delivery. The horizontal axis measures months from that delivery, including gaps between listed months.'
  ],
  positioning: ['Managed money', 'Weekly futures-only net managed money as a share of market open interest. Brent uses ICE Brent positioning.'],
  rank: ['Positioning percentiles', 'Share of trailing 3-year observations strictly below the current net share, with at least 104 reports.'],
  seasonal: ['Seasonality', 'Average return by calendar month. Each month needs observations from at least two years.'],
  correlation: [
    'Rolling correlations',
    'Pearson correlation with the reference over matching daily return intervals. A rolling 30-calendar-day window needs at least 15 pairs.'
  ],
  relative: ['Relative strength', 'Ratio of cumulative futures performance to the reference, starting at their first shared session.'],
} as const
type Mode = keyof typeof kinds
type HistoryResponse = { markets: History[]; warnings: string[] }

const lines = (values: Array<number | null>) => ({
  value: Float64Array.from(values, value => value ?? NaN),
  present: Uint8Array.from(values, value => value == null ? 0 : 1),
})
const series = (id: string, label: string, index: number, unit: string, kind: 'line' | 'bar' = 'line') => ({
  id, label, axis: 'left' as const, kind, color: seriesColor(index), unit,
})
const dateLabel = (time: number) => formatTimeLabel(time, 'daily', 'period')
const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

function continuous(points: ReturnPoint[], start: string, end: string): Point[] {
  return cumulative(points.filter(([date]) => date > start && date <= end), start, 1)
}

function cumulative(points: ReturnPoint[], start: string, initial: number): Point[] {
  let index = initial
  let previous = start
  const out: Point[] = [[start, 100 * (initial - 1)]]
  for (const [date, change, from] of points) {
    if (from !== previous) break
    index *= 1 + change / 100
    out.push([date, 100 * (index - 1)])
    previous = date
  }
  return out
}

function rangeSelection(markets: History[], days: number) {
  const latest = markets.map(market => market.daily.at(-1)?.[0] ?? '').sort().at(-1)
  if (!latest) return []
  const from = dayBefore(latest, days)
  return markets.map(market => ({ ...market, daily: market.daily.filter(([day]) => day >= from) }))
}

function commonPerformance(history: History[]) {
  const active = history.filter(market => market.daily.length >= 2)
  if (!active.length) return new Map<Symbol, Point[]>()
  const dates = active.map(market => new Set(market.daily.map(point => point[2])))
  const start = active[0].daily.find(point => dates.every(set => set.has(point[2])))?.[2]
  const end = active.map(market => market.daily.at(-1)![0]).sort()[0]
  return new Map(active.flatMap(market => start && start < end ? [[market.symbol, continuous(market.daily, start, end)]] : []))
}

function paired(points: ReturnPoint[], reference: ReturnPoint[]) {
  const lookup = new Map(reference.map(([date, value, from]) => [date + '|' + from, value]))
  return points.flatMap(([date, value, from]) => {
    const other = lookup.get(date + '|' + from)
    return other == null ? [] : [{ date, value, from, other }]
  })
}

function relative(points: ReturnPoint[], reference: ReturnPoint[]): Point[] {
  const pairs = paired(points, reference)
  const start = pairs[0]?.from
  return start ? cumulative(pairs.map(({ date, from, value, other }) => [date,
    100 * ((1 + value / 100) / (1 + other / 100) - 1), from]), start, 1) : []
}

function correlations(points: ReturnPoint[], reference: ReturnPoint[]): Point[] {
  const pairs = paired(points, reference)
  let start = 0
  return pairs.flatMap(({ date }, end) => {
    while (daysBetween(pairs[start].date, date) > 30) start++
    const count = end + 1 - start
    if (count < 15) return []
    const slice = pairs.slice(start, end + 1)
    const x = slice.reduce((sum, pair) => sum + pair.value, 0) / count
    const y = slice.reduce((sum, pair) => sum + pair.other, 0) / count
    const xx = slice.reduce((sum, pair) => sum + (pair.value - x) ** 2, 0)
    const yy = slice.reduce((sum, pair) => sum + (pair.other - y) ** 2, 0)
    const xy = slice.reduce((sum, pair) => sum + (pair.value - x) * (pair.other - y), 0)
    return xx > 0 && yy > 0 ? [[date, xy / Math.sqrt(xx * yy)]] : []
  })
}

export function seasonal(points: ReturnPoint[], years: number) {
  const end = points.at(-1)?.[0]
  const buckets: number[][] = months.map(() => [])
  if (!end) return buckets.map(() => null)
  const start = dayBefore(end, 365 * years).slice(0, 7)
  const grouped = new Map<string, ReturnPoint[]>()
  for (const point of points) {
    const month = point[0].slice(0, 7)
    if (month <= start || month >= end.slice(0, 7)) continue
    const values = grouped.get(month) ?? []
    values.push(point)
    grouped.set(month, values)
  }
  for (const [month, values] of grouped) {
    const [, , first] = values[0]
    const last = values.at(-1)![0]
    const lastCalendarDay = new Date(Date.UTC(Number(month.slice(0, 4)), Number(month.slice(5)), 0)).toISOString().slice(0, 10)
    if (values.length < 15 || first.slice(0, 7) === month || daysBetween(last, lastCalendarDay) > 4 ||
      values.some((value, i) => i > 0 && values[i - 1][0] !== value[2])) continue
    buckets[Number(month.slice(5)) - 1].push(compounded(values.map(point => point[1])))
  }
  return buckets.map(values => values.length >= 2 ? values.reduce((sum, value) => sum + value, 0) / values.length : null)
}

function benchmarkSeasonality(history: Benchmark[], chosen: Symbol[], years: number): ComparisonSpec {
  const cutoff = dayBefore(new Date().toISOString().slice(0, 10), 365 * years).slice(0, 7)
  return {
    axis: 'category', categories: months, series: history.flatMap(({ symbol, name, monthly }, index) => {
      if (!chosen.includes(symbol)) return []
      const buckets: number[][] = months.map(() => [])
      for (let i = 1; i < monthly.length; i++) {
        const [date, value] = monthly[i]
        if (date.slice(0, 7) < cutoff || monthDifference(monthly[i - 1][0], date) !== 1) continue
        const change = pct(value, monthly[i - 1][1])
        if (change != null) buckets[Number(date.slice(5, 7)) - 1].push(change)
      }
      const values = buckets.map(bucket => bucket.length >= 2 ? bucket.reduce((sum, value) => sum + value, 0) / bucket.length : null)
      return values.some(value => value != null)
        ? [{ ...series(symbol, name, index, '%', 'bar'), data: { ...lines(values), category: months } }] : []
    }),
  }
}

function BenchmarkChart({ chosen, years }: { chosen: Symbol[]; years: number }) {
  const { data, error, loading } = useApi((signal) => commodityRequest<{ benchmarks: Benchmark[] }>('seasonality', signal))
  const spec = useMemo(() => benchmarkSeasonality(data?.benchmarks ?? [], chosen, years), [data, chosen, years])
  if (loading) return <LoadingState compact label="Loading benchmark history…" />
  if (error) return <p role="alert" className="text-sm text-negative">{error}</p>
  return spec.series.length ? <ComparisonChart spec={spec} ariaLabel="Benchmark price seasonality" height={310} />
    : <p className="py-5 text-sm text-muted">Insufficient monthly benchmark observations for this selection.</p>
}

function volatility(rows: MarketRow[]): ComparisonSpec {
  return {
    axis: 'category', categories: rows.map(row => row.symbol), series: [
      { ...series('rv', 'Realized · 21 sessions', 0, '%', 'bar'), data: { ...lines(rows.map(row => row.rv)), category: rows.map(row => row.symbol) } },
      {
        ...series(
          'iv',
          'ATM implied · 30 days',
          1,
          '%',
          'bar'
        ),
        data: {
          ...lines(rows.map(row => row.iv?.value ?? null)),
          category: rows.map(row => row.symbol)
        }
      },
    ],
  }
}

function VolatilityChart({ rows }: { rows: MarketRow[] }) {
  const { data, error, loading } = useApi(loadOptionIv)
  const selected = useMemo(() => rows.map(row => ({ ...row, iv: row.iv ?? data?.values[row.symbol] ?? null })), [rows, data])
  const spec = useMemo(() => volatility(selected), [selected])
  return <>
    {loading && <LoadingState compact label="Loading commodity options snapshots…" />}
    {error && <p className="text-xs text-amber">Additional options snapshots are temporarily unavailable.</p>}
    {selected.some(row => row.rv != null || row.iv != null) ? <>
      <ComparisonChart spec={spec} ariaLabel={kinds.vol[0]} height={280} />
      <p className="text-xs text-muted">{selected.flatMap(row => row.rv != null || row.iv != null ? [
        `${row.symbol} ${[row.rv != null ? 'RV ' + row.session : '', row.iv ? 'IV ' + row.iv.at.slice(0, 10) : ''].filter(Boolean).join(' / ')}`,
      ] : []).join(' · ')}</p>
    </> : !loading && <p className="py-5 text-sm text-muted">No usable volatility observations for this selection.</p>}
  </>
}

function historySpec(mode: Mode, history: History[], reference: ReturnPoint[], days: number, years: number): ComparisonSpec {
  if (mode === 'curves') return {
    axis: 'numeric', formatX: value => `${value}m`, series: history.flatMap(({ symbol, curve }, i) => {
      if (!curve || curve.points.length < 2 || curve.points[0].close <= 0) return []
      const front = curve.points[0]
      return [{ ...series(symbol, `${symbol} · ${curve.date}`, i, '%'), data: {
        x: BigInt64Array.from(curve.points.map(point => BigInt(monthDifference(front.month, point.month)))),
        ...lines(curve.points.map(point => pct(point.close, front.close))),
      } }]
    }),
  }
  if (mode === 'seasonal') return {
    axis: 'category', categories: months, series: history.flatMap(({ symbol, daily }, i) => {
      const values = seasonal(daily, years)
      return values.some(value => value != null)
        ? [{ ...series(symbol, symbol, i, '%', 'bar'), data: { ...lines(values), category: months } }] : []
    }),
  }
  const clipped = rangeSelection(history, days)
  const common = mode === 'performance' ? commonPerformance(clipped) : null
  const latestWeekly = history.map(market => market.positions.at(-1)?.date ?? '').sort().at(-1)
  const firstWeek = latestWeekly ? dayBefore(latestWeekly, days) : ''
  return {
    axis: 'time', formatTime: dateLabel, series: clipped.flatMap(({ symbol, daily, positions }, index) => {
      let points: Point[]
      if (mode === 'positioning' || mode === 'rank') {
        points = positions.flatMap(point => {
          const value = mode === 'rank' ? point.rank : point.share
          return value != null && point.date >= firstWeek ? [[point.date, value]] : []
        })
      } else if (mode === 'correlation') points = correlations(daily, reference)
      else if (mode === 'relative') points = relative(daily, reference)
      else points = common?.get(symbol) ?? []
      if (points.length < 2) return []
      return [{ ...series(symbol, symbol, index, mode === 'correlation' ? '' : '%'), data: {
        time: BigInt64Array.from(points.map(point => BigInt(Date.parse(point[0])))),
        ...lines(points.map(point => point[1])),
      } }]
    }),
  }
}

function HistoricalChart({ mode, chosen, days, years, reference }: {
  mode: Mode; chosen: Symbol[]; days: number; years: number; reference: Symbol
}) {
  const { data, error, loading } = useApi((signal) => commodityRequest<HistoryResponse>('history', signal))
  const spec = useMemo(() => historySpec(mode, (data?.markets ?? []).filter(market => chosen.includes(market.symbol) &&
    (!(mode === 'relative' || mode === 'correlation') || market.symbol !== reference)),
  data?.markets.find(market => market.symbol === reference)?.daily ?? [], days, years), [data, mode, chosen, days, years, reference])
  if (loading) return <LoadingState compact label="Loading market histories…" />
  if (error) return <p role="alert" className="text-sm text-negative">{error}</p>
  return <>
    {data?.warnings.map(warning => <p key={warning} className="text-xs text-amber">{warning}</p>)}
    {spec.series.length ? <ComparisonChart spec={spec} ariaLabel={kinds[mode][0]} height={310} />
      : <p className="py-5 text-sm text-muted">Insufficient comparable observations for this selection.</p>}
    {spec.series.length > 0 && chosen.some(symbol => !spec.series.some(line => line.id === symbol) &&
      !((mode === 'relative' || mode === 'correlation') && symbol === reference)) &&
      <p className="text-xs text-muted">Insufficient coverage for {chosen.filter(symbol => !spec.series.some(line => line.id === symbol) &&
        !((mode === 'relative' || mode === 'correlation') && symbol === reference)).join(', ')}.</p>}
  </>
}

export default function ScreenerCharts({ rows }: { rows: MarketRow[] }) {
  const [mode, setMode] = useState<Mode>('performance')
  const [chosen, setChosen] = useState<Symbol[]>(symbols)
  const [reference, setReference] = useState<Symbol>('CL')
  const [days, setDays] = useState(90)
  const [years, setYears] = useState(5)
  const [seasonalBasis, setSeasonalBasis] = useState<'benchmark' | 'futures'>('benchmark')
  const selected = rows.filter(row => chosen.includes(row.symbol))
  const relativeMode = mode === 'relative' || mode === 'correlation'
  const usesRange = relativeMode || mode === 'performance' || mode === 'positioning' || mode === 'rank'
  return <section className={panel} aria-label="Compare commodities">
    <div className="flex flex-wrap items-end gap-3 text-xs">
      <label className="grid gap-1 text-muted">Chart
        <select className={controls} value={mode} onChange={event => setMode(event.target.value as Mode)}>
          {Object.entries(kinds).map(([key, [title]]) => <option key={key} value={key}>{title}</option>)}
        </select>
      </label>
      {usesRange && <label className="grid gap-1 text-muted">Range
        <select className={controls} value={days} onChange={event => setDays(Number(event.target.value))}>
          {[[30, '1 month'], [90, '3 months'], [180, '6 months'], [365, '1 year'], [1095, '3 years'], [1825, '5 years']]
            .map(([value, name]) => <option key={value} value={value}>{name}</option>)}
        </select>
      </label>}
      {mode === 'seasonal' && <label className="grid gap-1 text-muted">Price basis
        <select className={controls} value={seasonalBasis} onChange={event => setSeasonalBasis(event.target.value as typeof seasonalBasis)}>
          <option value="benchmark">Spot and benchmarks</option><option value="futures">Front futures</option>
        </select>
      </label>}
      {mode === 'seasonal' && <label className="grid gap-1 text-muted">History
        <select className={controls} value={years} onChange={event => setYears(Number(event.target.value))}>
          {[3, 5, 10].map(value => <option key={value} value={value}>{value} years</option>)}
        </select>
      </label>}
      {relativeMode && <label className="grid gap-1 text-muted">Reference
        <select className={controls} value={reference} onChange={event => setReference(event.target.value as Symbol)}>
          {symbols.map(symbol => <option key={symbol} value={symbol}>{markets[symbol].name}</option>)}
        </select>
      </label>}
    </div>
    <div role="group" aria-label="Commodities to compare" className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
      <button className="text-accent-text hover:underline" onClick={() => setChosen(chosen.length === symbols.length ? [] : symbols)}>
        {chosen.length === symbols.length ? 'Clear selection' : 'Select all'}
      </button>
      {symbols.map(symbol => <label key={symbol} title={markets[symbol].name} className="flex cursor-pointer items-center gap-1">
        <input type="checkbox" checked={chosen.includes(symbol)}
          onChange={event => setChosen(value => event.target.checked ? [...value, symbol] : value.filter(item => item !== symbol))} />{symbol}
      </label>)}
    </div>
    <p className="text-xs text-muted">{kinds[mode][1]}</p>
    {!chosen.length ? <p className="py-5 text-sm text-muted">Select a commodity to compare.</p>
      : mode === 'heatmap' ? <MatrixChart title={kinds.heatmap[0]} height={Math.max(180, selected.length * 25 + 55)}
        scale={{ kind: 'diverging', center: 0 }} data={{
          kind: 'matrix', meta: { id: 'commodity-returns', title: kinds.heatmap[0], unit: '%', source: 'IBKR daily futures',
            frequency: 'daily', timeBasis: 'period' },
          rowLabel: 'Commodity', columnLabel: 'Period', rows: selected.map(row => row.symbol), columns: [...periods],
          values: selected.map(row => periods.map(period => row.returns[period])),
        }} />
      : mode === 'vol' ? <VolatilityChart rows={selected} />
        : mode === 'seasonal' && seasonalBasis === 'benchmark' ? <>
          <p className="text-xs text-muted">Month-over-month changes of published monthly benchmark prices or monthly averages of daily spot prices. The gasoline
            benchmark is NY Harbor conventional gasoline.</p>
          <BenchmarkChart chosen={chosen} years={years} />
        </>
        : <HistoricalChart mode={mode} chosen={chosen} days={days} years={years} reference={reference} />}
  </section>
}
