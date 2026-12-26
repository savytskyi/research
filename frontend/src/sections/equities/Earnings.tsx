import { dateInZone } from '../../../shared/lib/format.ts'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { histogram } from '@savytskyi/charts/core/statistics'
import { histogramDataset } from '@savytskyi/charts/views/datasets'
import { StatisticalChart } from '@savytskyi/charts/views/StatisticalChart'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import {
  horizons, loadCompanyEarnings, loadEarningsCalendar, refreshCompanyEarnings, timing, upcomingLabel,
  type EarningsData, type ExpectedMove, type IvPoint, type Release, type Returns, type Upcoming,
} from './earningsData.ts'
import { button, field, link, panel } from './MarketCharts.tsx'
import { valueText } from './marketData.ts'
import { useEquityPreferences } from '../../lib/equityPreferences.ts'
import { percent } from '../../lib/numbers.ts'

const cell = 'px-3 py-2 align-top'
const table = 'w-full whitespace-nowrap text-left text-xs'
const head = 'border-b border-edge text-muted'
const zone = 'America/New_York'
const day = 86_400_000
const statusText: Record<string, string> = {
  updated: 'Archived prices updated.', current: 'The available archive already covers this window.',
  deferred: 'The broker lane is busy. Try again shortly.',
  unavailable: 'Price history is unavailable from the active providers.',
  'recently checked': 'This window was checked recently. Try again later.',
}
const currencyAmount = (value: number | null, currency: string, compact = false) => value == null ? '—' :
  new Intl.NumberFormat('en-US', { style: 'currency', currency, maximumFractionDigits: 2,
    ...(compact ? { notation: 'compact' } : {}) }).format(value)
const pct = (value?: number | null) => valueText(value, 'percent')

function Source({ href, children }: { href?: string | null; children: string }) {
  return href ? <a className={link} href={href} target="_blank" rel="noreferrer">{children}</a> : <>{children}</>
}

function NextRelease({ event }: { event: Upcoming }) {
  return <>{upcomingLabel(event)} <span className="text-muted">
    {event.status === 'confirmed' ?
      <>· <Source href={event.source}>Issuer confirmed</Source>{event.session ? ` · ${timing[event.session]}` : ''}</> :
      '· Estimated window'}
  </span></>
}

function History({ rows, currency }: { rows: Release[]; currency: string }) {
  const [all, setAll] = useState(false)
  const displayed = rows.slice().reverse().slice(0, all ? rows.length : 12)
  return <section className={panel}>
    <h2 className="mb-3 font-semibold text-white">Quarterly earnings history</h2>
    {!rows.length ? <p className="text-sm text-muted">SEC financial statements are unavailable for this listing.</p> :
      <div className="overflow-x-auto"><table className={table}>
        <thead className={head}><tr>{['Fiscal period end', 'Release', 'Original SEC statement', 'Diluted EPS', 'EPS YoY', 'EPS QoQ',
          'Revenue', 'Revenue YoY', 'Revenue QoQ'].map(label => <th className={cell} scope="col" key={label}>{label}</th>)}</tr></thead>
        <tbody className="divide-y divide-edge">{displayed.map(row => <tr key={row.period_end}>
          <th className={cell} scope="row">{row.period_end}</th>
          <td className={cell}>{row.date ? <><Source href={row.source}>{row.date}</Source>
            <div className="text-muted">{row.evidence}{row.session && <> · <Source href={row.timing_source}>{timing[row.session]}</Source></>}</div></> :
            row.earnings_filed ? <Source href={row.earnings_filing}>{`8-K filed ${row.earnings_filed}`}</Source> : '—'}</td>
          <td className={cell}><Source href={row.filing}>{row.filed}</Source>
            <div className="text-muted">{row.values_available_on
              ? `SEC values as filed through ${row.values_available_on}` : 'Value availability unverified'}</div>
          </td>
          <td className={cell}>{currencyAmount(row.eps, currency)}{row.derived_eps && ' *'}</td>
          <td className={cell}>{pct(row.eps_yoy)}</td><td className={cell}>{pct(row.eps_qoq)}</td>
          <td className={cell}>{currencyAmount(row.revenue, currency, true)}</td>
          <td className={cell}>{pct(row.revenue_yoy)}</td><td className={cell}>{pct(row.revenue_qoq)}</td>
        </tr>)}</tbody>
      </table></div>}
    {rows.length > 12 && <button className={`${link} mt-3 text-xs`} type="button" onClick={() => setAll(!all)}>
      {all ? 'Show latest 12 quarters' : `Show all ${rows.length} quarters`}
    </button>}
    {rows.length > 0 && <p className="mt-3 text-xs text-muted">* Derived diluted EPS. Earnings figures show the latest SEC values, including revisions.
      Analyst consensus and surprises are currently unavailable.</p>}
  </section>
}

function Expected({ value }: { value?: ExpectedMove | null }) {
  return value ? <span title={`Snapshot ${value.snapshot} · strike ${value.strike} · expiry ${value.expiry}`}>
    {percent(value.percent)} <span className="text-muted">· expires {value.expiry}</span>
  </span> : <>—</>
}

function ivLabel(point?: IvPoint | null) {
  return point ? `${percent(point.iv)} · ${point.date}` : '—'
}

function returnCells(values?: Returns | null) {
  return (['previous', ...horizons] as const).map(horizon => <td className={cell} key={horizon}>{pct(values?.[horizon])}</td>)
}

export function CompanyEarnings({ id, standalone = false }: { id: string; standalone?: boolean }) {
  const { data: loaded, loading, error } = useApi(signal => loadCompanyEarnings(id, signal), [id])
  const [updated, setUpdated] = useState<EarningsData>()
  const [pending, setPending] = useState('')
  const [notice, setNotice] = useState('')
  const data = updated?.id === id ? updated : loaded

  async function fill(row: Release) {
    setPending(row.period_end)
    setNotice('')
    try {
      const result = await refreshCompanyEarnings(id, row.period_end)
      setUpdated(result)
      setNotice(statusText[result.price_status ?? ''] ?? 'No completed session to retrieve yet.')
    } catch (reason) {
      setNotice(reason instanceof Error ? reason.message : 'Price refresh failed.')
    } finally {
      setPending('')
    }
  }

  if (loading) return <LoadingState label="Loading earnings research…" />
  if (error || !data) return <p role="alert" className="text-sm text-muted">{error ?? 'Earnings are unavailable.'}</p>
  const rows = data.rows.filter(row => row.analysis).reverse()
  const values = rows.flatMap(row => row.analysis?.stock?.['1'] ?? [])
  const distribution = values.length >= 2 ? histogram(values, Math.min(12, Math.max(4, Math.ceil(Math.sqrt(values.length))))) : null

  return <div className="space-y-4">
    <section className={panel}>
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold text-white">{data.symbol} · Next earnings</h2>
        {standalone && <Link className={`${link} text-xs`} to={`/equities/companies/${id}?tab=earnings`}>Company research</Link>}
      </div>
      <p className="text-sm">{data.upcoming ? <NextRelease event={data.upcoming} /> : 'No upcoming date is available.'}</p>
      {data.expected && <p className="mt-2 text-xs">Options-implied move <Expected value={data.expected} /></p>}
    </section>
    <History rows={data.rows} currency={data.currency} />
    <section className={panel}>
      <h2 className="mb-2 font-semibold text-white">Earnings price reactions</h2>
      <p className="mb-2 text-xs text-muted">The first post-release close is session 1. Returns are measured from the preceding close
        on split-adjusted prices. The prior-session return ends at that preceding close. The stock and benchmarks use the same session dates.</p>
      <p className="mb-3 text-sm">Average absolute first-session move <strong>{percent(data.summary.average_absolute)}</strong>
        <span className="text-muted"> · {data.summary.n} observed releases</span></p>
      {distribution && <StatisticalChart title="First-session reaction distribution" height={220} dataset={histogramDataset({
        ...distribution, kind: 'histogram', n: values.length, label: 'First-session return', unit: '%',
        percentiles: [], latest: null, notes: [],
      })} />}
      {!rows.length ? <p className="text-sm text-muted">Verified release timing is unavailable for trading-session alignment.</p> :
        <div className="overflow-x-auto"><table className={table}>
          <thead className={head}><tr>{['Release', 'First session', 'Instrument', 'Prior session', '1 session', '3 sessions', '5 sessions',
            '10 sessions', '20 sessions', 'Archive'].map(label => <th className={cell} scope="col" key={label}>{label}</th>)}</tr></thead>
          {rows.map(row => {
            const study = row.analysis!
            return <tbody className="border-b border-edge" key={row.period_end}>
              <tr><th className={cell} scope="row"><Source href={row.source}>{row.date!}</Source></th><td className={cell}>{study.first}</td>
                <td className={cell}>{data.symbol}</td>{returnCells(study.stock)}
                <td className={cell}><button className={link} type="button" disabled={Boolean(pending)}
                  onClick={() => void fill(row)}>{pending === row.period_end ? 'Loading…' : 'Fill prices'}</button>
                  {study.stock && <div className="text-muted">{study.stock.provider.toUpperCase()}</div>}</td></tr>
              {Object.entries(study.benchmarks).map(([symbol, returns]) => <tr className="text-muted" key={symbol}>
                <td /><td /><th scope="row" className={cell}>{symbol}</th>{returnCells(returns)}
                <td className={cell}>{returns?.provider.toUpperCase()}</td>
              </tr>)}
            </tbody>
          })}
        </table></div>}
      {notice && <p className="mt-2 text-xs text-muted" role="status">{notice}</p>}
    </section>
    <section className={panel}>
      <h2 className="mb-2 font-semibold text-white">Earnings volatility</h2>
      <p className="mb-3 text-xs text-muted">IV uses the last pre-release and first post-release session closes. Rank and percentile use
        252 complete trading sessions. Expected moves use observed near-ATM straddle mids divided by the underlying price, from a
        pre-release snapshot and an expiry covering the first reaction session.</p>
      {rows.length ? <div className="overflow-x-auto"><table className={table}>
        <thead className={head}><tr>{['Release', 'IV before', 'IV after', 'IV change', 'Percentile pre → post', 'Rank pre → post',
          'Expected move', 'Actual absolute move'].map(label => <th className={cell} scope="col" key={label}>{label}</th>)}</tr></thead>
        <tbody className="divide-y divide-edge">{rows.map(row => {
          const { volatility, expected, stock } = row.analysis!
          const reaction = stock?.['1']
          return <tr key={row.period_end}>
            <th className={cell} scope="row">{row.date}</th>
            <td className={cell}>{ivLabel(volatility.before)}</td><td className={cell}>{ivLabel(volatility.after)}</td>
            <td className={cell}>{valueText(volatility.change, 'points')}</td>
            <td className={cell}>{percent(volatility.before?.iv_percentile)} → {percent(volatility.after?.iv_percentile)}</td>
            <td className={cell}>{percent(volatility.before?.iv_rank)} → {percent(volatility.after?.iv_rank)}</td>
            <td className={cell}><Expected value={expected} /></td>
            <td className={cell}>{reaction == null ? '—' : percent(Math.abs(reaction))}</td>
          </tr>
        })}</tbody>
      </table></div> : <p className="text-sm text-muted">No session-aligned earnings releases are available for this company.</p>}
    </section>
  </div>
}

export default function Earnings() {
  const [params, setParams] = useSearchParams()
  const id = params.get('company') ?? ''
  const watch = params.get('watchlist') ?? ''
  const sector = params.get('sector') ?? ''
  const recent = params.get('view') === 'recent'
  const [clock] = useState(() => Date.now())
  const from = params.get('from') ?? dateInZone(new Date(clock - 45 * day), zone)
  const to = params.get('to') ?? dateInZone(new Date(clock + 75 * day), zone)
  const [query, setQuery] = useState('')
  const [limit, setLimit] = useState(50)
  const { value: { lists } } = useEquityPreferences('watchlists', { lists: [] as Array<{ name: string; instruments: string[] }> })
  const { data, error, loading } = useApi(signal => id ? Promise.resolve(null) : loadEarningsCalendar(from, to, signal), [id, from, to])
  const watchlist = lists.find(entry => entry.name === watch)
  const symbols = watchlist ? new Set(watchlist.instruments) : null
  const sectors = [...new Set([...(data?.upcoming ?? []), ...(data?.recent ?? [])].flatMap(row => row.sector ?? []))].sort()
  const filter = (row: { id: string; symbol: string; name: string; sector: string | null }) =>
    (!watch || Boolean(symbols?.has(row.id))) && (!sector || row.sector === sector) &&
    `${row.symbol} ${row.name}`.toLowerCase().includes(query.trim().toLowerCase())
  const upcoming = (data?.upcoming ?? []).filter(filter)
  const released = (data?.recent ?? []).filter(filter)
  const count = recent ? released.length : upcoming.length

  function update(key: string, value: string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setLimit(50)
    setParams(next)
  }

  return <>
    <PageHeader eyebrow="Equities" title="Earnings"
      subtitle="Track upcoming announcements and explore quarterly results, stock reactions and volatility around releases."
      actions={id && <button className={button} type="button" onClick={() => update('company', '')}>Back to earnings calendar</button>} />
    {id ? <CompanyEarnings key={id} id={id} standalone /> : <section className={panel}>
      <div className="mb-4 flex flex-wrap gap-2">
        <button className={button} type="button" aria-pressed={!recent} onClick={() => update('view', '')}>Upcoming earnings</button>
        <button className={button} type="button" aria-pressed={recent} onClick={() => update('view', 'recent')}>Recent results</button>
      </div>
      <div className="mb-4 flex flex-wrap gap-3">
        <label className="grid gap-1 text-xs text-muted">Company or ticker
          <input className={field} type="search" value={query} onChange={event => {
            setQuery(event.target.value)
            setLimit(50)
          }} />
        </label>
        <label className="grid gap-1 text-xs text-muted">Watchlist
          <select className={field} value={watch} onChange={event => update('watchlist', event.target.value)}>
            <option value="">All companies</option>{lists.map(entry => <option key={entry.name}>{entry.name}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-xs text-muted">Sector
          <select className={field} value={sector} onChange={event => update('sector', event.target.value)}>
            <option value="">All sectors</option>{[...new Set([...sectors, ...(sector ? [sector] : [])])].map(value =>
              <option key={value}>{value}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-xs text-muted">From
          <input className={field} type="date" value={from} onChange={event => update('from', event.target.value)} />
        </label>
        <label className="grid gap-1 text-xs text-muted">Through
          <input className={field} type="date" value={to} onChange={event => update('to', event.target.value)} />
        </label>
      </div>
      {loading ? <LoadingState label="Loading earnings calendar…" /> : error ? <p role="alert" className="text-sm text-negative">{error}</p> :
        <>
          <p className="mb-3 text-xs text-muted">{count} matching releases · {data?.companies ?? 0} companies with SEC financial history
            {' · Market cap uses the latest available price and filed shares.'}
            {recent ? ' Analyst consensus is unavailable.' : ' Estimated windows use prior reporting dates.'}</p>
          <div className="overflow-x-auto"><table className={table}>
            <thead className={head}><tr>{['Company', 'Sector', 'Market cap', recent ? 'Release date' : 'Scheduled window',
              ...(recent ? ['Diluted EPS', 'Revenue'] : [])].map(label => <th key={label} scope="col" className={cell}>{label}</th>)}</tr></thead>
            <tbody className="divide-y divide-edge">
              {(recent ? released : upcoming).slice(
                0,
                limit
              ).map(row => <tr key={`${row.id}:${'period_end' in row ? row.period_end : 'upcoming'}`}>
              <th scope="row" className={cell}>
                <Link className={link} to={`?${new URLSearchParams({ ...Object.fromEntries(params), company: row.id })}`}>{row.symbol}</Link>
                <span className="ml-2 font-normal text-muted">{row.name}</span>
              </th><td className={cell}>{row.sector ?? '—'}</td>
              <td className={cell} title={row.market_cap_as_of ?? undefined}>{currencyAmount(row.market_cap, row.currency, true)}</td>
              {'period_end' in row ? <>
                <td className={cell}><Source href={row.source}>{row.date ?? '—'}</Source>
                  <span className="ml-1 text-muted">{row.evidence}{row.session && ` · ${timing[row.session]}`}</span></td>
                <td className={cell}>{currencyAmount(row.eps, row.currency)}{row.derived_eps && ' *'}</td>
                <td className={cell}>{currencyAmount(row.revenue, row.currency, true)}</td>
              </> : <td className={cell}><NextRelease event={row} /></td>}
            </tr>)}
            </tbody>
          </table></div>
          {!count && <p className="mt-3 text-sm text-muted">No releases match these filters.</p>}
          {recent && released.slice(0, limit).some(row => row.derived_eps) && <p className="mt-3 text-xs text-muted">* Derived diluted EPS.</p>}
          {count > limit && <button className={`${link} mt-3 text-xs`} type="button" onClick={() => setLimit(limit + 50)}>Show more releases</button>}
        </>}
    </section>}
  </>
}
