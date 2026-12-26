import { useEffect, useState } from 'react'
import { useApi } from '../hooks/useApi'
import { LoadingState, ErrorState } from './LoadingState'
import { TimeSeriesChart } from './TimeSeriesChart'
import { VOLATILITY_CATEGORIES } from '../lib/optionsVolatility'
import type { ContractDashboard, ContractPrice, ContractSnapshot, ContractSpread } from '../types/pricing'
import { DataFreshness } from './DataFreshness'
import { contractFreshness } from '../../shared/lib/intelligence'
import { MATURITY_NOTATION } from '../lib/forwardCurve'
import { fetchJson } from '../lib/http.ts'
import { ordinal } from '../../shared/lib/format'
import { fixed, type Reading } from '../lib/numbers.ts'

const panel = 'rounded-xl border border-edge bg-panel p-5 space-y-4'
const selectStyle = 'min-w-0 max-w-full rounded border border-edge bg-ink p-2 text-sm'
const format = (value: Reading, digits = 3) => fixed(value, digits, 'Unavailable')
const signed = (value: number | null | undefined, digits = 2) => {
  if (value == null) return '—'
  const rounded = Number(value.toFixed(digits))
  return rounded === 0 ? (0).toFixed(digits) : `${rounded > 0 ? '+' : ''}${rounded.toFixed(digits)}`
}
const tone = (value: number | null | undefined) => value == null || Math.abs(value) < 1e-9 ? 'text-muted' : value > 0 ? 'text-emerald-300' : 'text-rose-300'
const digitsFor = (unit: string) => unit === 'USD/gallon' ? 4 : 2
const HORIZONS = ['1D', '5D', '20D', '60D']
const KEY_SPREADS = ['cl1_cl2', 'cl1_cl3', 'cl1_cl4', 'cl1_cl6', 'cl1_cl12', 'ho1_ho2', 'rb1_rb2', 'ho1_crack', 'rb1_crack', 'bz1_bz2', 'bz_wti']
const QUOTE_LABELS: Record<string, string> = {
  two_sided: 'Two-sided', last_only: 'Last trade', no_quote: 'No quote', wide: 'Spread too wide', crossed: 'Crossed quote',
  delayed: 'Delayed data rejected', frozen: 'Frozen data rejected', not_entitled: 'No market-data entitlement',
  competing_session: 'Competing IBKR session', error: 'IBKR error', settlement: 'Settlement'
}
// A spread is shown only if its products exist in the source (e.g. ICE Brent rows stay hidden for IBKR).
const present = (s: ContractSpread) => s.legs.every(Boolean) || s.history.some(p => p.value != null)

function percentileText(s: ContractSpread) {
  if (s.percentile5y != null) return `${ordinal(s.percentile5y)} pct (5Y, n=${s.sampleCount})`
  if (s.percentile1y != null) return `${ordinal(s.percentile1y)} pct (1Y, n=${s.sampleCount1y})`
  return `Percentile after 60 sessions (${s.sampleCount1y ?? 0} so far)`
}

function KeySpreads({ data }: { data: ContractDashboard }) {
  const spreads = KEY_SPREADS.map(id => data.spreads.find(s => s.id === id)).filter((s): s is ContractSpread => !!s && present(s))
  if (!spreads.length) return null
  return <section className={panel}>
    <h2 className="font-semibold">Key spreads and cracks</h2>
    <DataFreshness sources={['ibkr_futures', 'pricing']} />
    <div className="grid gap-3 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4">
      {spreads.map(s => <div
        key={s.id}
        className="rounded border border-edge p-3 space-y-1"
      >
      <p className="text-xs text-muted">{s.name}</p>
      <p className="text-xl font-semibold tabular-nums">{s.value == null ? 'Unavailable' : s.value.toFixed(digitsFor(s.unit))} <span className="text-xs font-normal text-muted">
          {s.unit}
        </span></p>
      <p className="text-xs">
          {s.value == null ? <span className="text-amber-300">
            {s.reason}
          </span> : s.regime ? <span className={s.regime === 'backwardation' ? 'text-emerald-300' : s.regime === 'contango' ? 'text-rose-300' : 'text-muted'}>
            {s.regime}
          </span> : s.sameDeliveryMonth === false ? <span className="text-amber-300">different delivery months: {s.legs.map(l => l?.contractId).join(' vs ')}</span> : null}
        </p>
      <p className="text-xs tabular-nums">
          {[
            '1D',
            '5D',
            '20D'
          ].map(h => <span
            key={h}
            className="mr-2"
          >{h} <span className={tone(s.changes[h]?.value)}>
              {signed(
                s.changes[h]?.value,
                digitsFor(s.unit)
              )}
            </span>{s.changes[h]?.roll ? '*' : ''}</span>)}
        </p>
      <p className="text-xs text-muted">{percentileText(s)}</p>
    </div>)}
    </div>
    <p className="text-xs text-muted">Changes compare with the 1st/5th/20th prior scheduled settlement session shared by the legs. * marks a rank roll between the two dates
      (different contracts). Positive calendar spread = backwardation.</p>
  </section>
}

function CurveAnalytics({ data }: { data: ContractDashboard }) {
  const curves = data.curves.filter(c => c.contracts.length)
  if (!curves.length) return null
  return <section className={panel}>
    <h2 className="font-semibold">Curve analytics</h2>
    <DataFreshness sources={['ibkr_futures', 'pricing']} />
    <div className="overflow-x-auto"><table className="w-full text-left text-xs tabular-nums"><thead><tr className="text-muted">
      <th className="py-1 pr-3">Product</th>
      <th className="pr-3">Priced</th>
      <th className="pr-3">Shape</th>
      <th className="pr-3">M1 − M2</th>
      <th className="pr-3">Slope / month</th>
      <th className="pr-3">Curvature</th>
      <th className="pr-3">M1 − 2·M2 + M3</th>
      <th className="pr-3">Roll yield (ann.)</th>
      <th>M1 1D change</th>
    </tr></thead>
      <tbody>{curves.map(c => {
        const d = digitsFor(c.unit)
        const front = c.changes['1D']?.values[0]
        return <tr key={c.product} className="border-t border-edge">
          <td className="py-2 pr-3">{c.product}<p className="text-muted">{c.unit}</p></td>
          <td className="pr-3">{c.available}/{c.contracts.length}{c.availability && c.availability.status !== 'ok' && <p className="text-amber-300">
            {c.availability.status.replace(
              '_',
              ' '
            )}
          </p>}</td>
          <td className="pr-3">{c.shape}</td>
          <td className={`pr-3 ${tone(c.frontSpread)}`}>{signed(c.frontSpread, d)}</td>
          <td className="pr-3">{signed(c.slope, d + 1)}</td>
          <td className="pr-3">{signed(c.curvature, d + 1)}</td>
          <td className="pr-3">{signed(c.butterfly, d)}</td>
          <td className={`pr-3 ${tone(c.rollYield)}`}>{c.rollYield == null ? '—' : `${(c.rollYield * 100).toFixed(1)}%`}</td>
          <td className={tone(front?.value)}>{signed(front?.value, d)}</td>
        </tr>
      })}</tbody></table></div>
    <p className="text-xs text-muted">Slope: least-squares change per delivery month (negative = backwardated). Curvature: second derivative of a quadratic
      fit per month². Roll yield: (M1 / M2 − 1) × 365 / days between expirations, Requires two strictly positive prices and assumes the curve stays unchanged. Notation: {MATURITY_NOTATION}; the forward-curve panel's M+k is the same contract as M(k+1).</p>
  </section>
}

function ContractTable({ contracts, unit, changes }: { contracts: ContractPrice[]; unit: string; changes?: Record<string, number | null> }) {
  const d = digitsFor(unit)
  const quoted = contracts.some(c => c.bid !== undefined)
  return <div className="overflow-x-auto"><table className="w-full text-left text-xs tabular-nums"><thead><tr className="text-muted">
    <th className="py-1 pr-3">Rank</th><th className="pr-3">Contract</th><th className="pr-3">Expiry</th>
    {quoted && <><th className="pr-3">Bid</th><th className="pr-3">Ask</th></>}<th className="pr-3">Price</th>
    {quoted && <><th className="pr-3">Last</th><th className="pr-3">Prior settle</th></>}<th className="pr-3">Change</th>
    {quoted && <><th className="pr-3">Volume</th><th className="pr-3">Open int.</th></>}<th className="pr-3">Status</th><th>Timestamp</th></tr></thead>
    <tbody>{contracts.map((c, i) => <tr key={c.contract_id} className="border-t border-edge" title={c.identity_source}>
      <td className="py-1 pr-3">{c.product}{c.rank ?? i + 1}</td>
      <td className="pr-3">{c.contract_id}{c.local_symbol && <span className="text-muted"> · {c.local_symbol}</span>}</td>
      <td className="pr-3">{c.expiration_date}</td>
      {quoted && <><td className="pr-3">{fixed(c.bid, d)}</td><td className="pr-3">{fixed(c.ask, d)}</td></>}
      <td className="pr-3 font-medium">{fixed(c.price, d)}{c.price_source === 'last' && <span className="text-muted"> (last)</span>}</td>
      {quoted && <><td className="pr-3">{fixed(c.last, d)}</td><td className="pr-3">{fixed(c.close, d)}</td></>}
      <td className={`pr-3 ${tone(changes?.[c.contract_id])}`}>{signed(changes?.[c.contract_id], d)}</td>
      {quoted && <>
        <td className="pr-3">
          {c.volume == null ? '—' : c.volume.toLocaleString()}
        </td>
        <td className="pr-3">
          {c.open_interest == null ? '—' : c.open_interest.toLocaleString()}
        </td>
      </>}
      <td className={`pr-3 ${c.price == null ? 'text-amber-300' : ''}`}>
        {QUOTE_LABELS[c.quote_status || ''] || (c.price == null ? 'Missing' : 'Priced')}
        {c.origin === 'ibkr_options_underlying' && <span className="text-muted"> · options feed</span>}
      </td>
      <td className="text-muted">{c.price_at}</td>
    </tr>)}</tbody></table></div>
}

function CurveView({ data }: { data: ContractDashboard }) {
  const [product, setProduct] = useState('CL')
  const [selected, setSelected] = useState('')
  const [comparison, setComparison] = useState('')
  const [horizon, setHorizon] = useState('1D')
  const [basis, setBasis] = useState('')
  const curves = data.curves.filter(c => c.contracts.length || data.snapshots.some(s => s.contracts.some(r => r.product === c.product)))
  const curve = curves.find(c => c.product === product) || curves[0]
  if (!curve) return null
  const bases = [...new Set(data.snapshots.map(s => `${s.price_type}:${s.price_field}`))]
  const activeBasis = basis || (data.latest ? `${data.latest.price_type}:${data.latest.price_field}` : '')
  const snapshots = data.snapshots.filter(s => `${s.price_type}:${s.price_field}` === activeBasis && s.contracts.some(c => c.product === curve.product))
  const comparisons = data.snapshots.filter(s => s.contracts.some(c => c.product === curve.product))
  const key = (s: ContractSnapshot) => `${s.observed_at}:${s.price_type}:${s.price_field}`
  const chosen = snapshots.find(s => key(s) === selected) || snapshots.at(-1)
  const previous = comparisons.find(s => key(s) === comparison)
  const isLatest = !!chosen && !!data.latest && key(chosen) === key(data.latest)
  const contracts = isLatest ? curve.contracts : chosen?.contracts.filter(c => c.product === curve.product) || []
  const before = previous?.contracts.filter(c => c.product === curve.product) || []
  const months = [...new Set([...contracts, ...before].map(c => c.delivery_month))].sort()
  const points = months.map(month => ({
    date: month,
    selected: contracts.find(c => c.delivery_month === month)?.chart_price ?? contracts.find(c => c.delivery_month === month && !chosen?.curve_warnings?.[curve.product])?.price ?? null,
    comparison: before.find(c => c.delivery_month === month)?.chart_price ?? null
  }))
  const change = curve.changes[horizon]
  const changes = isLatest && change ? Object.fromEntries(change.values.map(v => [v.contractId, v.value])) : undefined
  const label = (s: ContractSnapshot) => `${s.price_type === 'settlement' ? 'Settlement' : 'Live'} · ${s.trading_date} · ${s.observed_at.slice(11, 19)}Z`
  return <section className={panel}>
    <h2 className="font-semibold">Listed-contract curve</h2>
    <DataFreshness sources={['ibkr_futures', 'pricing']} />
    <div className="flex flex-wrap gap-3">
      <select
        aria-label="Contract product"
        className={selectStyle}
        value={curve.product}
        onChange={e => {
          setProduct(e.target.value)
          setSelected('')
          setComparison('')
        }}
      >
        {curves.map(c => <option key={c.product} value={c.product}>{c.name}</option>)}
      </select>
      <select
        aria-label="Contract price basis"
        className={selectStyle}
        value={activeBasis}
        onChange={e => {
          setBasis(e.target.value)
          setSelected('')
          setComparison('')
        }}
      >
        {!bases.length && <option value="">No price basis</option>}
        {bases.map(b => <option
          key={b}
          value={b}
        >
          {b === 'live:mark' ? 'Live · mid' : b.replace(
            ':',
            ' · '
          )}
        </option>)}
      </select>
      <select aria-label="Contract curve observation" className={selectStyle} value={chosen ? key(chosen) : ''} onChange={e => setSelected(e.target.value)}>
        {!snapshots.length && <option value="">No observations</option>}
        {[...snapshots].reverse().map(s => <option
          key={key(s)}
          value={key(s)}
        >
          {label(s)}
        </option>)}
      </select>
      <select aria-label="Compare contract curve" className={selectStyle} value={comparison} onChange={e => setComparison(e.target.value)}>
        <option value="">Compare with…</option>{[...comparisons].reverse().map(s => <option key={key(s)} value={key(s)}>{label(s)}</option>)}
      </select>
    </div>
    <p className="text-sm text-muted">{curve.available}/{curve.contracts.length} contracts priced · Shape: {curve.shape} · Front pair: {curve.frontRegime || 'unavailable'}{curve.product === 'CL' ? ` · First 12: ${curve.complete12 ? 'complete' : 'incomplete'}` : ''}</p>
    {curve.availability && curve.availability.status !== 'ok' && <p className="text-sm text-amber-300">{curve.product}: {curve.availability.status.replace(
      '_',
      ' '
    )}{curve.availability.reason ? ` · ${curve.availability.reason}` : ''}. Other products are unaffected.</p>}
    {chosen?.curve_warnings?.[curve.product] && <p className="text-sm text-amber-300">Selected curve chart unavailable: {chosen.curve_warnings[curve.product]}. Original prices and timestamps appear below.</p>}
    {previous?.curve_warnings?.[curve.product] && <p className="text-sm text-amber-300">Comparison curve chart unavailable: {previous.curve_warnings[curve.product]}.</p>}
    <TimeSeriesChart data={points} unit={curve.unit} lineType="linear" xLabelMode="category" showDots series={[
      { key: 'selected', name: chosen ? label(chosen) : 'Selected curve', color: '#4cc9f0' },
      { key: 'comparison', name: previous ? label(previous) : 'Comparison', color: '#fbbf24', dashed: true }
    ]} />
    <div className="flex flex-wrap items-center gap-3">
      <span className="text-sm">Change vs</span>
      <select
        aria-label="Curve change horizon"
        className={selectStyle}
        value={horizon}
        onChange={e => setHorizon(e.target.value)}
      >
        {HORIZONS.map(h => <option
          key={h}
          value={h}
        >{h} ({curve.changes[h]?.baselineDate || 'no history yet'})</option>)}
      </select>
      {!isLatest && <span className="text-xs text-muted">Changes are shown for the latest curve only.</span>}
    </div>
    <ContractTable contracts={contracts} unit={curve.unit} changes={changes} />
    <p className="text-xs text-muted">Prices align by actual delivery month; contracts leave the curve at their IBKR last-trade time. Live price = midpoint
      of a current two-sided quote; prior settle is IBKR's close field. Changes compare identical contracts with the {change?.sessions ?? 1}{change?.sessions === 1 ? 'st' : 'th'} prior scheduled settlement session for this product.</p>
  </section>
}

function SpreadTable({ spreads, name }: { spreads: ContractSpread[]; name: string }) {
  if (!spreads.length) return null
  return <section className={panel}>
    <h2 className="font-semibold">{name}</h2>
    <DataFreshness sources={['ibkr_futures', 'pricing']} />
    <div className="overflow-auto">
      <table className="w-full text-left text-xs">
        <thead>
          <tr>
            <th>Spread</th>
            <th>Value / unit</th>
            <th>1D / 5D / 20D</th>
            <th>Percentile</th>
            <th>Actual legs and timestamps</th>
          </tr>
        </thead>
      <tbody>
          {spreads.map(s => <tr
            key={s.id}
            className="border-t border-edge align-top"
          >
            <td className="py-3">
              {s.name}
              <p className="text-muted">
                {s.regime || s.reason}
              </p>
            </td>
        <td>{format(s.value, digitsFor(s.unit))}<p className="text-muted">{s.unit}</p></td>
        <td className="tabular-nums">
              {[
                '1D',
                '5D',
                '20D'
              ].map(h => <p key={h}>{h}: {signed(
                s.changes?.[h]?.value,
                digitsFor(s.unit)
              )}{s.changes?.[h]?.roll ? ' (roll)' : ''}</p>)}
            </td>
        <td>{percentileText(s)}</td>
        <td>
              {s.legs.map((leg, i) => <p key={i}>
                {leg ? `${leg.multiplier} × ${leg.contractId} (${leg.deliveryMonth}): ${format(
                  leg.price,
                  4
                )} · ${leg.priceAt}` : 'Missing contract'}
              </p>)}
            </td>
          </tr>)}
        </tbody>
      </table>
    </div>
  </section>
}

function SpreadHistory({ data }: { data: ContractDashboard }) {
  const options = data.spreads.filter(present)
  const [id, setId] = useState('cl1_cl2')
  const [mode, setMode] = useState('history')
  const spread = options.find(s => s.id === id) || options[0]
  if (!spread) return null
  const points = mode === 'seasonality' ? spread.seasonality.map(s => ({
    date: String(s.month).padStart(
      2,
      '0'
    ),
    value: s.mean
  })) : spread.history.map(p => ({
    date: p.date,
    value: mode === 'percentile' ? p.percentile5y : p.value
  }))
  return <section className={panel}>
    <h2 className="font-semibold">Contract spread history, seasonality and percentiles</h2>
    <DataFreshness sources={['ibkr_futures_history', 'pricing']} />
    <div className="flex flex-wrap gap-3">
      <select
        aria-label="Contract spread history"
        className={selectStyle}
        value={spread.id}
        onChange={e => setId(e.target.value)}
      >
        {options.map(s => <option
          key={s.id}
          value={s.id}
        >
          {s.name}
        </option>)}
      </select>
      <select
        aria-label="Contract spread view"
        className={selectStyle}
        value={mode}
        onChange={e => setMode(e.target.value)}
      >
        <option value="history">History</option>
        <option value="seasonality">Seasonality</option>
        <option value="percentile">Historical percentile</option>
      </select>
    </div>
    <TimeSeriesChart
      data={points}
      unit={mode === 'percentile' ? 'percentile' : spread.unit}
      lineType="linear"
      showDots={spread.history.length < 30}
      xLabelMode={mode === 'seasonality' ? 'category' : 'date'}
      series={[{
        key: 'value',
        name: spread.name,
        color: '#4cc9f0'
      }]}
    />
    {!points.some(p => p.value != null) && <p className="text-sm text-muted">No eligible observations for this view.{mode === 'percentile' ? ' 5Y percentiles require at least 252 retained daily settlements.' : ''}</p>}
    <p className="text-xs text-muted">{data.settlementSessions} retained settlement session{data.settlementSessions === 1 ? '' : 's'}. {data.historyNote}</p>
    {mode === 'seasonality' && <p className="text-xs text-muted">Samples: {spread.seasonality.map(s => `${s.month}: ${s.count}`).join(' · ') || 'Unavailable'}</p>}
    <details className="text-xs">
      <summary>Historical leg identities and roll transitions</summary>
      <div className="max-h-60 overflow-auto">
        <table className="w-full text-left">
          <thead>
            <tr>
              <th>Date</th>
              <th>Value</th>
              <th>Contracts</th>
              <th>Roll</th>
              <th>Availability</th>
            </tr>
          </thead>
          <tbody>
            {[...spread.history].reverse().map(p => <tr key={p.date}>
              <td>
                {p.date}
              </td>
              <td>
                {format(p.value)}
              </td>
              <td>
                {p.legs.join(' / ')}
              </td>
              <td>
                {p.roll ? 'Leg changed' : ''}
              </td>
              <td>
                {p.reason}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
    </details>
  </section>
}

export function ContractMarkets() {
  const [now, setNow] = useState(Date.now)
  const [reload, setReload] = useState(0)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30000)
    return () => window.clearInterval(timer)
  }, [])
  const loaded = useApi(async signal => {
    return fetchJson<ContractDashboard>('/api/pricing?curve=contracts', { signal, cache: 'no-store', failure: 'Contract prices unavailable' })
  }, [], { refreshKey: reload })
  const data = loaded.data
  if (loaded.loading) return <LoadingState label="Loading contract prices…" />
  if (loaded.error || !data) return <ErrorState message={loaded.error || 'Contract prices unavailable'} />
  const latest = data.latest
  // Re-judged every 30 s (five-minute live allowance on this page); 'closed' = last quote before a CME Globex close.
  const freshness = contractFreshness(latest, 300, data.marketClosed, now, data.settlementStaleAt)
  const stale = freshness === 'stale'
  const closed = freshness === 'closed' ? data.marketClosed : null
  const status = stale || closed ? freshness : data.status
  const age = latest ? Math.round((now - Date.parse(latest.observed_at)) / 60000) : null
  const sourceName = data.sourceType === 'ibkr' ? 'Interactive Brokers (listed futures)' : data.source
  return <>
    <section className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">Current futures curves · <span className={status === 'current' ? 'text-emerald-300' : status === 'closed' ? 'text-subtle' : 'text-amber-300'}>
          {status === 'closed' ? 'MARKET CLOSED' : status.toUpperCase()}
        </span></h2>
        <DataFreshness sources={[
          'ibkr_futures',
          'pricing'
        ]} />
        <button className={selectStyle} disabled={loaded.refreshing} onClick={() => {
          setNow(Date.now())
          setReload(r => r + 1)
        }}>{loaded.refreshing ? 'Refreshing…' : 'Refresh'}</button>
      </div>
      {data.limitation
        ? <p className="text-sm text-amber-300">{data.limitation}</p>
        : <p className="text-sm">Source: {sourceName} · {latest?.price_type === 'settlement' ? 'final daily settlement' : 'live quotes'} · observed {latest?.observed_at} ({age != null && age < 120 ? `${age} min ago` : `${Math.round((age || 0) / 60)} h ago`}) · trading date {latest?.trading_date}</p>}
      {latest?.products && <div className="flex flex-wrap gap-2 text-xs">{Object.entries(latest.products).map(([product, p]) =>
        <span
          key={product}
          className={`rounded border border-edge px-2 py-1 ${p.status === 'ok' ? '' : 'text-amber-300'}`}
        >{product} {p.priced}/{p.requested}{p.status !== 'ok' ? ` · ${p.status.replace(
          '_',
          ' '
        )}` : ''}</span>)}</div>}
      {closed && <p className="text-xs text-muted">CME Globex closed at {closed.closedAt} while these quotes were current: they are the last quotes of the {latest?.trading_date} session, not live prices. The final settlement or a new quote is due by {closed.until}; after that they are stale.</p>}
      {stale && <p className="text-xs text-amber-300">Quotes are older than five minutes: values remain at their original timestamps. Run the fast sync (or python
        sync_options.py --job futures) with TWS/IB Gateway open to refresh.</p>}
      {data.health.sources?.filter(s => s.error).map(s => <p
        key={s.source}
        className="text-sm text-amber-300"
      >{s.source}: {s.status} · {s.error}. Retained observations keep their original timestamps.</p>)}
      <details className="text-xs text-muted">
        <summary>Data basis</summary>
        <p>{latest?.quote_basis || 'Atomic contract snapshots from the configured source.'} Spread legs must be within {data.synchronizationSeconds} s of each other. Statistics use one final settlement curve per trading date (IBKR close field, attributed to the
          prior session); intraday quotes never enter percentiles.</p>
        <p>Freshness assessed {data.freshnessAsOf || data.generatedAt}. Last collector run: {data.health.finishedAt || 'not attempted'} · {data.health.status}.</p>
      </details>
    </section>
    <KeySpreads data={data} />
    <CurveAnalytics data={data} />
    <CurveView data={data} />
    <SpreadTable name="Calendar and inter-commodity spreads" spreads={data.spreads.filter(s => s.category !== 'crack' && present(s))} />
    <SpreadTable name="Crack spreads" spreads={data.spreads.filter(s => s.category === 'crack' && present(s))} />
    <SpreadHistory data={data} />
    <section className={panel}>
      <h2 className="font-semibold">Oil volatility indicators</h2>
      <DataFreshness sources={['options']} />
      <p className="text-xs text-muted">Realized volatility and available external benchmarks. CL options IV is under Options Flow → Volatility. Daily OVX is unavailable without an entitled feed.</p>
      <div className="overflow-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              <th>Indicator</th>
              <th>Kind</th>
              <th>Value (%)</th>
              <th>Timestamp / contract</th>
              <th>Definition</th>
            </tr>
          </thead>
          <tbody>
            {data.volatility.filter(v => v.current || v.value != null || v.contractId).map(v => <tr
              key={v.id}
              className="align-top"
            >
              <td className="py-2">
                {v.id}
              </td>
              <td>
                {v.category ? VOLATILITY_CATEGORIES[v.category] : '—'}
              </td>
              <td>
                {format(
                  v.current?.value ?? v.value,
                  2
                )}
              </td>
              <td>
                {v.current?.price_at || v.contractId || 'Unavailable'}
              </td>
              <td>
                {v.note}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      {data.volatility.filter(v => v.history?.length).map(v => <TimeSeriesChart
        key={v.id}
        data={v.history!}
        unit="%"
        series={[{
          key: 'value',
          name: v.id,
          color: '#a78bfa'
        }]}
      />)}
    </section>
  </>
}
