import { commodityRequest, loadOptionIv } from './screenerApi.ts'
import { lazy, Suspense, useState } from 'react'
import { Link } from 'react-router-dom'
import { SegmentedControl } from '../../components/Controls.tsx'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { api } from '../../lib/api.ts'
import { changeWithUnit } from '../../lib/whatChangedRows.ts'
import { markets, periods, type Development, type MarketRow, type Snapshot } from '../../../shared/commodities/screenerData.ts'

const Charts = lazy(() => import('./ScreenerCharts.tsx'))
const link = 'text-accent-text hover:underline'
const control = 'rounded border border-edge bg-panel px-2 py-1 text-foreground'
const prices = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 })
const counts = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 })
const unsigned = new Intl.NumberFormat('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })
const percent = new Intl.NumberFormat('en-US', { maximumFractionDigits: 1, minimumFractionDigits: 1, signDisplay: 'exceptZero' })
const categories = ['All', 'Energy', 'Metals', 'Agriculture'] as const
const print = (value: number | null, kind: 'pct' | 'volatility' | 'price' | 'count' | 'rank' = 'pct') => value == null ? '—'
  : kind === 'pct' ? percent.format(value) + '%' : kind === 'price' ? prices.format(value)
    : kind === 'volatility' ? unsigned.format(value) + '%' : kind === 'rank' ? value.toFixed(0) : counts.format(value)
const quoteKinds = {
  historical: 'Historical close',
  intraday: 'Historical 15m',
  settlement: 'Settlement',
  live: 'Captured live',
  delayed: 'Delayed',
  frozen: 'Frozen'
}

function stamp(value: string) {
  return value.includes('T') ? new Date(value).toISOString().slice(0, 16).replace('T', ' ') + ' UTC' : value
}

type Column = {
  key: string; label: string; value: (row: MarketRow) => number | string | null
  kind?: 'pct' | 'volatility' | 'count' | 'rank'; hint?: string
  dated?: (row: MarketRow) => string | null | undefined; directional?: boolean
}
const columns: Column[] = [
  { key: 'name', label: 'Commodity', value: row => markets[row.symbol].name },
  { key: 'price', label: 'Latest price', value: row => row.quote?.price ?? null },
  ...periods.map(period => ({ key: period, label: period, value: (row: MarketRow) => row.returns[period], directional: true })),
  { key: 'high', label: 'From 52W high', value: row => row.fromHigh },
  { key: 'low', label: 'From 52W low', value: row => row.fromLow },
  {
    key: 'rv',
    label: 'RV 21s',
    kind: 'volatility',
    value: row => row.rv,
    hint: 'Annualized realized volatility over 21 daily returns',
    dated: row => row.session
  },
  {
    key: 'iv',
    label: 'ATM IV 30D',
    kind: 'volatility',
    value: row => row.iv?.value ?? null,
    hint: 'Constant-maturity 30-day futures-options ATM IV',
    dated: row => row.iv?.at.slice(
      0,
      10
    )
  },
  {
    key: 'volume',
    label: 'Daily vol.',
    value: row => row.volume,
    hint: 'Front futures contract volume in contracts',
    kind: 'count',
    dated: row => row.session
  },
  {
    key: 'oi',
    label: 'Weekly OI',
    value: row => row.position?.oi ?? null,
    hint: 'All-maturity futures-only open interest in contracts, CFTC or ICE Brent',
    kind: 'count',
    dated: row => row.position?.date
  },
  { key: 'curve', label: 'Next vs front', value: row => row.curve?.spread ?? null, hint: 'Next priced delivery versus nearest priced delivery' },
  {
    key: 'net',
    label: 'MM net',
    value: row => row.position?.net ?? null,
    hint: 'Managed-money net futures contracts',
    kind: 'count',
    dated: row => row.position?.date
  },
  { key: 'share', label: 'MM / OI', value: row => row.position?.share ?? null },
  {
    key: 'rank',
    label: 'MM 3Y pctile',
    value: row => row.position?.rank ?? null,
    kind: 'rank',
    hint: 'Historical percentile of managed-money net share of open interest'
  },
]

function Cell({ column, row }: { column: Column; row: MarketRow }) {
  const market = markets[row.symbol]
  const value = column.value(row)
  if (column.key === 'name') return <>
    <Link className={`${link} font-semibold`} to={market.path}>{market.name}</Link>
    <div className="text-[10px] text-muted">{row.symbol} · {market.category}</div>
  </>
  if (column.key === 'price') return row.quote ? <div title={`${row.quote.contract} · ${row.quote.source} · ${stamp(row.quote.at)}`}>
    <div className="font-semibold text-white">{print(row.quote.price, 'price')} <span className="font-normal text-muted">{row.unit}</span></div>
    <div className="text-[10px] text-muted">{quoteKinds[row.quote.kind]} · {stamp(row.quote.at)}</div>
  </div> : <><span>—</span> <span className="text-muted">{row.unit}</span></>
  if (column.key === 'curve') {
    const curve = row.curve
    if (!curve || curve.spread == null) return '—'
    return <><div>{print(curve.spread)} <span className="text-[10px] text-muted">
      {curve.spread > 0 ? 'Contango' : curve.spread < 0 ? 'Backwardation' : 'Flat'}
    </span></div><div className="text-[10px] text-muted">{curve.date} · {curve.monthGap}m gap</div></>
  }
  if (typeof value !== 'number') return '—'
  const color = column.directional ? value > 0 ? 'text-positive' : value < 0 ? 'text-negative' : '' : ''
  const date = column.dated?.(row)
  return <><span className={color} title={column.key === 'iv' && row.iv ? `${row.iv.method} · ${stamp(row.iv.at)}` : undefined}>
    {print(value, column.kind)}
  </span>{date && <div className="text-[10px] text-muted">{date}</div>}</>
}

function ScreenerTable({ rows }: { rows: MarketRow[] }) {
  const [ivRequested, setIvRequested] = useState(false)
  const iv = useApi((signal) => ivRequested ? loadOptionIv(signal) : Promise.resolve(null), [ivRequested])
  const [sort, setSort] = useState({ key: 'name', descending: false })
  const column = columns.find(item => item.key === sort.key)!
  const sorted = rows.map(row => {
    const additional = iv.data?.values[row.symbol]
    const latest = additional && (!row.iv || Date.parse(additional.at) > Date.parse(row.iv.at)) ? additional : row.iv
    return { ...row, iv: latest }
  }).sort((a, b) => {
    const x = column.value(a), y = column.value(b)
    if (x == null || y == null) return Number(x == null) - Number(y == null)
    const result = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))
    return sort.descending ? -result : result
  })
  return <section aria-label="Commodity market screener" className="space-y-2">
    {ivRequested && iv.loading ? <p role="status" className="text-xs text-muted">Loading options snapshots…</p>
      : iv.error ? <p role="alert" className="text-xs text-amber">Additional options snapshots are temporarily unavailable.</p>
        : !ivRequested && <button type="button" className={`text-xs ${link}`} onClick={() => setIvRequested(true)}>
          Load additional options IV
        </button>}
    <div className="overflow-x-auto rounded-lg border border-edge bg-panel">
      <table className="w-full whitespace-nowrap text-right text-xs">
        <thead className="border-b border-edge bg-ink text-muted"><tr>
          {columns.map(col => <th key={col.key} scope="col" title={col.hint}
            className={`px-2.5 py-2 ${col.key === 'name' ? 'sticky left-0 z-10 bg-ink text-left' : ''}`}
            aria-sort={sort.key === col.key ? sort.descending ? 'descending' : 'ascending' : undefined}>
            <button type="button" className="hover:text-white" onClick={() => setSort({
              key: col.key, descending: sort.key === col.key ? !sort.descending : col.key !== 'name',
            })}>{col.label}{sort.key === col.key && <span aria-hidden="true"> {sort.descending ? '↓' : '↑'}</span>}</button>
          </th>)}
        </tr></thead>
        <tbody className="divide-y divide-edge">{sorted.map(row => <tr key={row.symbol} className="group hover:bg-accent/5">
          {columns.map(col => col.key === 'name'
            ? <th key={col.key} scope="row" className="sticky left-0 bg-panel px-2.5 py-2 text-left font-normal"><Cell column={col} row={row} /></th>
            : <td key={col.key} className="px-2.5 py-2 font-mono tabular-nums"><Cell column={col} row={row} /></td>)}
        </tr>)}</tbody>
      </table>
    </div>
    <p className="text-xs leading-relaxed text-muted">Returns and range use completed futures sessions through each row’s daily date.
      Weekly open interest and managed money are CFTC futures-only market totals across maturities. Brent uses ICE Brent positioning.
      All position metrics share the weekly OI report date. Dashes indicate missing or insufficient observations.</p>
    <details className="text-xs leading-relaxed text-muted">
      <summary className="cursor-pointer text-subtle">Calculation notes</summary>
      <p className="mt-1">Daily returns compare the same contract across each session pair and link those returns across rolls.
        For the first collected contract, the series can start up to 100 days before expiry for grains and 35 days for other markets.
        Period returns require uninterrupted coverage. Range uses reported front-contract highs and lows over 52 weeks.
        RV is the annualized sample standard deviation of 21 daily log returns. The curve shows the percent difference between
        the two nearest priced delivery months in the latest completed curve session. Prices use each instrument’s
        quoted unit. The historical 15-minute timestamp marks the end of the bar.
        Captured live marks were live at the timestamp shown. The screener refreshes when reopened.</p>
    </details>
  </section>
}

function Developments({ category }: { category: typeof categories[number] }) {
  const market = useApi((signal) => commodityRequest<{ developments: Development[]; warnings: string[] }>('developments', signal))
  return <div className="space-y-3">
    {market.loading && <LoadingState compact label="Checking market developments…" />}
    {market.error && <p role="alert" className="text-sm text-negative">{market.error}</p>}
    {market.data?.warnings.map(warning => <p key={warning} className="text-xs text-amber">{warning}</p>)}
    {market.data && <DevelopmentList rows={market.data.developments.filter(item =>
      category === 'All' || markets[item.symbol].category === category)} />}
    <p className="text-xs text-muted">Daily moves and weekly positioning changes use a 2.5σ threshold against prior observations.
      Positioning extremes use the 5th and 95th percentiles. Curve flags require a reversal or a 2 percentage point
      change in the same delivery pair over a week.
      Realized volatility must exceed 1.5× each of the prior three windows. Gas storage uses a 2.5σ threshold against the same seasonal window.</p>
    {(category === 'All' || category === 'Energy') && <OilDevelopments />}
  </div>
}

function DevelopmentList({ rows }: { rows: Development[] }) {
  return rows.length ? <ul className="divide-y divide-edge rounded-lg border border-edge bg-panel">
    {rows.map(item => <li key={item.symbol + item.topic + item.date + item.detail} className="grid gap-1 px-3 py-2 text-xs sm:grid-cols-[5.5rem_4rem_9rem_1fr]">
      <time className="font-mono text-muted">{item.date}</time>
      <Link to={item.path ?? markets[item.symbol].path} className={link} title={markets[item.symbol].name}>{item.symbol}</Link>
      <span className="font-medium text-foreground">{item.topic}</span>
      <span className="text-subtle">{item.detail}</span>
    </li>)}
  </ul> : <p className="rounded-lg border border-edge bg-panel p-3 text-sm text-muted">No recent observations crossed the published thresholds for this selection.</p>
}

function OilDevelopments() {
  const feed = useApi(signal => api.whatChanged('latest', signal))
  const items = feed.data?.items.filter(item => ['inventories', 'supply', 'demand', 'physical'].includes(item.category) &&
    !item.stale && (item.significance === 'high' || item.significance === 'medium')).slice(0, 6)
  return <section className="space-y-2 rounded-lg border border-edge bg-panel p-3">
    <div className="flex items-center justify-between gap-2">
      <h2 className="text-sm font-semibold">Oil inventory and fundamentals</h2>
      <Link to="/what-changed" className={`text-xs ${link}`}>Oil change feed ↗</Link>
    </div>
    {feed.loading ? <LoadingState compact label="Loading the oil change feed…" /> : feed.error
      ? <p className="text-xs text-amber">Oil change feed is temporarily unavailable.</p>
      : items?.length ? <ul className="divide-y divide-edge">
        {items.map(item => <li key={item.id} className="flex flex-wrap gap-x-3 gap-y-1 py-2 text-xs" title={item.explanation}>
          <time className="font-mono text-muted">{item.currentDate ?? '—'}</time>
          <Link className={link} to={item.link}>{item.title}</Link>
          <span>{changeWithUnit(item.changeLabel, item.unit)}</span>
          <span className="text-muted">{item.source}</span>
        </li>)}
      </ul> : <p className="text-xs text-muted">No fresh medium- or high-significance oil fundamentals in the latest feed.</p>}
  </section>
}

type View = 'screener' | 'compare' | 'developments'

export default function MarketScreener() {
  const [view, setView] = useState<View>('screener')
  const [category, setCategory] = useState<typeof categories[number]>('All')
  const { data, error, loading } = useApi((signal) => commodityRequest<Snapshot>('snapshot', signal))
  const filtered = data?.rows.filter(row => category === 'All' || markets[row.symbol].category === category) ?? []
  return <>
    <PageHeader
      eyebrow="Commodities"
      title="Commodity markets"
      subtitle="Monitor futures, volatility, curve structure and positioning across supported markets."
    />
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl label="Commodities overview view" value={view} onChange={setView} options={[
          { value: 'screener', label: 'Screener' }, { value: 'compare', label: 'Compare' }, { value: 'developments', label: 'Developments' },
        ]} />
        {view !== 'compare' && <label className="flex items-center gap-2 text-xs text-muted">Category
          <select className={control} value={category} onChange={event => setCategory(event.target.value as typeof category)}>
            {categories.map(value => <option key={value} value={value}>{value}</option>)}
          </select>
        </label>}
      </div>
      {view === 'developments' ? <Developments category={category} /> : <>
        {loading && <LoadingState compact label="Loading commodity markets…" />}
        {error && <p role="alert" className="text-sm text-negative">{error}</p>}
        {data?.warnings.map(warning => <p key={warning} role="status" className="text-xs text-amber">{warning}</p>)}
        {data && (view === 'screener' ? <ScreenerTable rows={filtered} /> :
          <Suspense fallback={<LoadingState compact label="Loading comparison tools…" />}><Charts rows={data.rows} /></Suspense>)}
      </>}
    </div>
  </>
}
