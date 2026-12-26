import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { type SeriesDataset } from '@savytskyi/charts/core/types'
import { getJson } from '../../charts/data/adapters.ts'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { ContentPanel } from '../../components/ContentPanel.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { ResearchChart } from '../../components/ResearchChart.tsx'

const path = '/equities/etfs'
const link = 'text-accent-text hover:underline'
const control = 'rounded-md border border-edge bg-panel px-2 py-1.5 text-sm text-white'
const provider = 'equity_etfs'
const num = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 })
const compact = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 2, style: 'currency', currency: 'USD' })
const decimal = (n: number | null | undefined) => n == null ? '—' : num.format(n)
const money = (n: number | null | undefined) => n == null ? '—' : compact.format(n)
const percent = (n: number | null | undefined) => n == null ? '—' : `${num.format(n)}%`
const fundPath = (symbol: string) => `${path}/${encodeURIComponent(symbol)}`

type Fund = {
  symbol: string; name: string; instrument_id: string | null; priority: boolean; issuer?: string; kind?: string
  inception?: string; benchmark?: string; objective?: string; expense?: number; aum?: number; aum_date?: string
  flow?: number; flow_start?: string; flow_end?: string; holdings_end?: string; snapshots?: number
}
type Observation = {
  date: string; source: string; cadence: string; nav: number | null; aum: number | null; shares: number | null
  net_flow: number | null; quantity: number | null; quantity_unit: string | null
}
type Position = {
  name: string; ticker: string | null; cusip: string | null; asset: string; country: string | null
  weight: number | null; quantity: number | null; unit: string | null; maturity: string | null
  sector: string | null; industry: string | null
}
type Snapshot = { date: string; filed: string; source: string }
type Detail = {
  fund: Fund; history: Observation[]; holdings: Position[]; snapshot: Snapshot | null; holding_dates: string[]
  concentration_history: { date: string; weight: number }[]
  price: { date: string; close: number; provider: string } | null; premium: number | null; concentration: number | null
  exposure: Record<string, [string, number][]>; prior: string | null; comparison_symbols: string[]
  changes: { name: string; weight: number | null; prior: number | null; change: number }[]
  comparison: { symbol: string; snapshot: Snapshot | null; weight: number | null; count: number
    left_covered: number; right_covered: number; positions: { name: string; left: number; right: number }[] } | null
}
type Cell = string | number | React.ReactNode

function load<T>(query: Record<string, string>, signal: AbortSignal) {
  return getJson<T>(`${import.meta.env.BASE_URL}api/equities/etfs?${new URLSearchParams(query)}`, signal)
}

function Table({ columns, rows }: { columns: string[]; rows: Cell[][] }) {
  return <div className="overflow-x-auto">
    <table className="w-full whitespace-nowrap text-left text-sm">
      <thead><tr className="border-b border-edge text-muted">
        {columns.map(label => <th key={label} scope="col" className="px-2 py-2 font-medium">{label}</th>)}
      </tr></thead>
      <tbody>{rows.map((row, i) => <tr key={i} className="border-b border-edge/60 last:border-0">
        {row.map((cell, j) => <td key={j} className="px-2 py-2">{cell}</td>)}
      </tr>)}</tbody>
    </table>
  </div>
}

function ETFOverview() {
  const [query, setQuery] = useSearchParams()
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState('')
  const { data, error, loading } = useApi(signal => load<{ funds: Fund[] }>({}, signal), [])
  const monitor = query.get('view') === 'flows'
  const funds = (data?.funds ?? []).filter(fund => (!kind || fund.kind === kind)
    && `${fund.symbol} ${fund.name} ${fund.issuer ?? ''}`.toLowerCase().includes(search.trim().toLowerCase()))
  const kinds = [...new Set(data?.funds.flatMap(fund => fund.kind ? [fund.kind] : []) ?? [])].sort()
  const visible = monitor ? funds.filter(fund => fund.flow_end)
    .sort((a, b) => (b.flow_end ?? '').localeCompare(a.flow_end ?? '') || Math.abs(b.flow ?? 0) - Math.abs(a.flow ?? 0)) : funds
  return <>
    <PageHeader eyebrow="Equities" title="ETFs" subtitle="Fund profiles, portfolio disclosures and net fund flows."
      actions={<Link className={link} to="/equities/instruments?kind=etf">Instrument catalog</Link>} />
    <nav aria-label="ETF views" className="mb-4 flex gap-3 text-sm">
      <button className={control} aria-pressed={!monitor} onClick={() => setQuery({})}>Fund overview</button>
      <button className={control} aria-pressed={monitor} onClick={() => setQuery({ view: 'flows' })}>Fund flows monitor</button>
    </nav>
    {loading && <LoadingState label="Loading ETF coverage…" />}
    {error && <p role="alert" className="text-negative">{error}</p>}
    {data && <ContentPanel title={monitor ? 'Reported monthly flows' : 'ETF coverage'} sources={[provider]}
      subtitle={monitor ? 'Net shares sold minus shares redeemed in SEC filings. The latest available month may differ by fund.' : undefined}
      actions={<div className="flex flex-wrap gap-2">
        <input aria-label="Search funds" placeholder="Search symbol, fund or issuer" value={search}
          onChange={event => setSearch(event.target.value)} className={control} />
        <select aria-label="Fund type" className={control} value={kind} onChange={event => setKind(event.target.value)}>
          <option value="">All fund types</option>
          {kinds.map(value => <option key={value}>{value}</option>)}
        </select>
      </div>}>
      {visible.length ? <Table columns={monitor
        ? ['Fund', 'Issuer', 'Net flow', 'Month ending', 'History starts']
        : ['Fund', 'Issuer', 'Type', 'Net assets', 'Assets as of', 'Holdings as of', 'Monthly flow as of']}
      rows={visible.map(fund => [
        <Link key={fund.symbol} className={link} to={fundPath(fund.symbol)}>{fund.symbol} · {fund.name}</Link>,
        fund.issuer ?? '—', ...(monitor
          ? [money(fund.flow), fund.flow_end, fund.flow_start]
          : [fund.kind ?? '—', money(fund.aum), fund.aum_date ?? '—', fund.holdings_end ?? '—', fund.flow_end ?? '—'])
      ])} /> : <p className="py-2 text-sm text-muted">No funds match this view.</p>}
    </ContentPanel>}
  </>
}

function series(history: Observation[], key: 'aum' | 'shares' | 'net_flow' | 'quantity', title: string, unit: string): SeriesDataset[] {
  const byDate = new Map<string, number>()
  for (const row of history) {
    const value = row[key]
    if (value != null) byDate.set(row.date, value)
  }
  const time = [...byDate.keys()].map(date => Date.parse(date))
  return [{
    kind: 'series', meta: { id: key, title, source: 'SEC EDGAR', unit,
      frequency: key === 'net_flow' ? 'monthly' : 'irregular', timeBasis: 'period' },
    time, value: [...byDate.values()],
  }]
}

function Profile({ data }: { data: Detail }) {
  const { fund, history, price, premium } = data
  const last = (key: 'nav' | 'aum' | 'shares') => [...history].reverse().find(row => row[key] != null)
  const metric = (key: 'nav' | 'aum' | 'shares', format: (value: number | null | undefined) => string) => {
    const row = last(key)
    return row ? `${format(row[key])} · ${row.date}` : '—'
  }
  const fields = [
    ['Issuer', fund.issuer ?? '—'], ['Fund type', fund.kind ?? '—'], ['Inception', fund.inception ?? '—'],
    ['Benchmark', fund.benchmark ?? '—'], ['Expense ratio / sponsor fee', percent(fund.expense)],
    ['Net assets', metric('aum', money)], ['NAV per share', metric('nav', value => value == null ? '—' : `$${decimal(value)}`)],
    ['Shares outstanding', metric('shares', decimal)],
    ['Market close', price ? `$${decimal(price.close)} · ${price.date}` : '—'],
    ['Premium / discount at NAV date', premium == null ? '—' : `${percent(premium)} · ${last('nav')?.date}`],
  ]
  return <ContentPanel title="Fund profile" sources={[provider]} subtitle={fund.objective}>
    <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {fields.map(([label, value]) => <div key={label}><dt className="text-xs text-muted">{label}</dt>
        <dd className="mt-1 text-sm">{value}</dd></div>)}
    </dl>
  </ContentPanel>
}

const assetName: Record<string, string> = {
  EC: 'Common equity', EP: 'Preferred equity', DBT: 'Debt', STIV: 'Short-term investment vehicle',
  DFE: 'Foreign exchange derivative', DIR: 'Interest rate derivative', DE: 'Equity derivative',
}

function Holdings({ data, selectDate, compareTo }: { data: Detail; selectDate: (date: string) => void
  compareTo: (symbol: string) => void }) {
  const { snapshot, holdings, holding_dates, concentration, exposure, changes, comparison, prior, fund } = data
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)
  const pageSize = 50
  const matching = holdings.filter(row => `${row.name} ${row.ticker ?? ''} ${row.cusip ?? ''}`
    .toLowerCase().includes(search.trim().toLowerCase()))
  const positionName = (row: Position) => row.ticker ? `${row.name} · ${row.ticker}` : row.name
  return <>
    <ContentPanel title="Portfolio holdings" sources={[provider]}
      subtitle={snapshot ? `${snapshot.source} · Positions on ${snapshot.date} · Filed ${snapshot.filed}` : undefined}
      actions={holding_dates.length > 0 && <label className="text-sm text-muted">Snapshot{' '}
        <select aria-label="Holdings date" className={control} value={snapshot?.date ?? ''}
          onChange={event => {
            setPage(0)
            selectDate(event.target.value)
          }}>
          {holding_dates.map(date => <option key={date}>{date}</option>)}
        </select></label>}>
      {holdings.length ? <div className="space-y-3">
        <p className="text-sm text-muted">{holdings.length.toLocaleString()} positions
          {concentration != null && fund.kind !== 'Commodity futures' ? ` · Top 10 weight ${percent(concentration)}` : ''}</p>
        <input aria-label="Search holdings" placeholder="Search positions" className={control} value={search}
          onChange={event => {
            setPage(0)
            setSearch(event.target.value)
          }} />
        {matching.length ? <Table columns={['Position', 'Asset type', 'Weight', 'Quantity', 'Country', 'Sector', 'Maturity']}
          rows={matching.slice(page * pageSize, (page + 1) * pageSize).map(row => [
            positionName(row), assetName[row.asset] ?? row.asset, percent(row.weight),
            row.quantity == null ? '—' : `${decimal(row.quantity)} ${row.unit ?? ''}`,
            row.country ?? '—', row.sector ?? '—', row.maturity ?? '—',
          ])} /> : <p className="text-sm text-muted">No positions match.</p>}
        {matching.length > pageSize && <div className="flex items-center gap-3 text-sm">
          <button className={control} disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
          <span>{page + 1} of {Math.ceil(matching.length / pageSize)}</span>
          <button className={control} disabled={(page + 1) * pageSize >= matching.length} onClick={() => setPage(page + 1)}>Next</button>
        </div>}
      </div> : <p className="text-sm text-muted">No portfolio holdings are available for this fund and date.</p>}
    </ContentPanel>
    {Object.values(exposure).some(entries => entries.length) && <ContentPanel title="Portfolio exposure" sources={[provider]}
      subtitle="Percent of net assets. Sector and industry coverage depends on the existing security mappings.">
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {Object.entries(exposure).filter(([, entries]) => entries.some(([name]) => name !== 'Unclassified'))
          .map(([group, entries]) => <details key={group} open={group !== 'industry'}>
            <summary className="cursor-pointer capitalize text-sm">{group === 'maturity' ? 'Bond maturity' : group}</summary>
            <Table columns={['Group', 'Weight']} rows={entries.map(([name, weight]) => [name, percent(weight)])} />
          </details>)}
      </div>
    </ContentPanel>}
    {data.concentration_history.length > 1 && <ContentPanel title="Historical portfolio concentration" sources={[provider]}>
      <ResearchChart title="Top ten positions" datasets={[{
        kind: 'series', meta: { id: 'concentration', title: 'Top ten positions', source: 'SEC N-PORT',
          unit: '%', frequency: 'irregular', timeBasis: 'period' },
        time: data.concentration_history.map(row => Date.parse(row.date)),
        value: data.concentration_history.map(row => row.weight),
      }]} />
    </ContentPanel>}
    {prior && changes.length > 0 && <ContentPanel title="Largest changes in holdings weight" sources={[provider]}
      subtitle={`Compared with ${prior} using security identifiers. Changes are in percentage points.`}>
      <Table columns={['Position', 'Prior weight', 'Current weight', 'Change (pp)']}
        rows={changes.slice(0, 25).map(row => [row.name, percent(row.prior), percent(row.weight), decimal(row.change)])} />
    </ContentPanel>}
    {holdings.length > 0 && <ContentPanel title="Fund comparison and overlap" sources={[provider]}
      subtitle="Weighted overlap sums the smaller positive weight of each matched security.">
      <label className="text-sm text-muted">Compare with{' '}
        <select className={control} value={comparison?.symbol ?? ''} onChange={event => compareTo(event.target.value)}>
          <option value="">Select a fund</option>
          {data.comparison_symbols.map(symbol => <option key={symbol}>{symbol}</option>)}
        </select>
      </label>
      {comparison && <div className="mt-3 space-y-3">
        <p className="text-sm text-muted">{fund.symbol} {snapshot?.date} · {comparison.symbol} {comparison.snapshot?.date ?? '—'}
          {' · '}{comparison.count} shared positions · {percent(comparison.weight)} overlap
          {' · '}{percent(comparison.left_covered)} / {percent(comparison.right_covered)} of net assets mapped</p>
        {comparison.positions.length > 0 && <Table columns={['Shared position', fund.symbol, comparison.symbol]}
          rows={comparison.positions.slice(0, 30).map(row => [row.name, percent(row.left), percent(row.right)])} />}
      </div>}
    </ContentPanel>}
  </>
}

function History({ history }: { history: Observation[] }) {
  const quantity = history.filter(row => row.quantity != null)
  const flows = history.filter(row => row.net_flow != null)
  return <>
    <ContentPanel title="Reported net flows" sources={[provider]} subtitle="Monthly SEC N-PORT totals in USD.">
      <ResearchChart title="Reported monthly net flows" datasets={series(flows, 'net_flow', 'Reported net flow', 'USD')} />
      {flows.length > 0 && <Table columns={['Month ending', 'Reported net flow']}
        rows={flows.slice(-12).reverse().map(row => [row.date, money(row.net_flow)])} />}
    </ContentPanel>
    <ContentPanel title="Net assets and shares outstanding" sources={[provider]}>
      <ResearchChart title="Net assets" datasets={series(history, 'aum', 'Net assets', 'USD')} />
      {history.some(row => row.shares != null) && <ResearchChart title="Shares outstanding"
        datasets={series(history, 'shares', 'Shares outstanding', 'shares')} />}
    </ContentPanel>
    {quantity.length > 0 && <ContentPanel title="Physical holdings history" sources={[provider]}>
      <ResearchChart title="Physical holdings" datasets={series(quantity, 'quantity', 'Physical holdings', quantity.at(-1)?.quantity_unit ?? '')} />
    </ContentPanel>}
  </>
}

function FundPage({ symbol }: { symbol: string }) {
  const [query, setQuery] = useSearchParams()
  const requestedView = query.get('view')
  const view = requestedView === 'holdings' || requestedView === 'history' ? requestedView : 'profile'
  const date = view === 'holdings' ? query.get('date') ?? '' : ''
  const compare = view === 'holdings' ? query.get('compare') ?? '' : ''
  const { data: loaded, loading, error } = useApi(
    signal => load<Detail>({ symbol, view, date, compare }, signal).then(data => ({ view, data })),
    [symbol, view, date, compare]
  )
  const data = loaded?.view === view ? loaded.data : null
  const update = (key: string, value: string) => setQuery(current => {
    const next = new URLSearchParams(current)
    if (value) next.set(key, value)
    else next.delete(key)
    return next
  })
  const instrument = data?.fund.instrument_id
  return <>
    <PageHeader eyebrow="Equities / ETFs" title={data ? `${symbol} · ${data.fund.name}` : symbol}
      subtitle={data?.fund.kind ?? ''} actions={<>
        <Link className={link} to={path}>All ETFs</Link>
        {instrument && <>
          <Link className={link} to={`/equities/instruments/${instrument}`}>Price chart</Link>
          <Link className={link} to={`/equities/instruments/${instrument}?tab=options`}>Options</Link>
        </>}
      </>} />
    <nav aria-label="Fund research views" className="mb-4 flex flex-wrap gap-2">
      {Object.entries({ profile: 'Fund profile', holdings: 'Holdings & exposure', history: 'Flows & history' }).map(([key, label]) =>
        <button key={key} className={control} aria-pressed={key === view} onClick={() => update('view', key)}>{label}</button>)}
    </nav>
    {loading && <LoadingState label="Loading fund disclosures…" />}
    {error && <p role="alert" className="text-negative">{error}</p>}
    {data && <div className="space-y-4">
      {view === 'holdings' ? <Holdings key={`${symbol}:${date}`} data={data} selectDate={value => update('date', value)}
        compareTo={value => update('compare', value)} />
        : view === 'history' ? <History history={data.history} /> : <Profile data={data} />}
    </div>}
  </>
}

export default function ETFs() {
  const { symbol } = useParams()
  return symbol ? <FundPage key={symbol} symbol={symbol.toUpperCase()} /> : <ETFOverview />
}
