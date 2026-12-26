import { useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ScatterRowsChart } from '@savytskyi/charts/views/ScatterRowsChart'
import { getJson } from '../../charts/data/adapters.ts'
import { seriesColor } from '@savytskyi/charts/core/theme'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { ContentPanel } from '../../components/ContentPanel.tsx'
import { StrikeChart } from '../../components/options/OptionsShared.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { utcMinute } from '../../lib/optionsFlow.ts'
import { todayIn } from '../../lib/optionsSync.ts'
import { requestCollectionUpdate, searchInstruments, type Listing } from './data.ts'
import { button, field } from './MarketCharts.tsx'
import { loadVolatility, valueText } from './marketData.ts'
import { localNumber, type Reading } from '../../lib/numbers.ts'

type Settings = { enabled: boolean; min_dte: number; max_dte: number; strike_pct: number; frequency_minutes: number }
type Attempt = { status: string; reason?: string; checked_at: string }
type Flow = { put: number | null; call: number | null; ratio: number | null; reported: number; sampled: number }
type Observation = {
  con_id: number; expiry: string; strike: number; right: 'C' | 'P'; local_symbol: string; exchange: string
  trading_class: string; multiplier: number | null; tick_at: string | null; market_data_type: number | null
  status: string; iv_source: string | null; errors: { code: number; message: string }[]
  bid: number | null; ask: number | null; last: number | null; underlying_price: number | null
  iv: number | null; delta: number | null; gamma: number | null; theta: number | null; vega: number | null
  volume: number | null; open_interest: number | null
}
type Expiry = { expiry: string; dte: number; atm_iv: number | null; atm_strike: number | null; risk_reversal: number | null
  volume: Flow; open_interest: Flow }
type Snapshot = {
  captured_at: string; session_date: string; underlying_con_id: number; underlying_price: number | null
  underlying_status: string; rows: Observation[]; term: Expiry[]; volume: Flow; open_interest: Flow
}
type Chain = {
  id: string; symbol: string; currency: string; stamps: string[]; current: Snapshot | null; comparison: Snapshot | null
  discovery: { expirations: string[]; strikes: number[] } | null; settings: Settings; attempt: Attempt | null
}
type Coverage = { id: string; symbol: string; settings: Settings; attempt: Attempt | null; count: number
  first: string | null; last: string | null }

function optionsUrl(params: Record<string, string> = {}) {
  return `/api/equities/options?${new URLSearchParams(params)}`
}

const getCoverage = (signal: AbortSignal) => getJson<{ instruments: Coverage[] }>(optionsUrl(), signal)

async function update(body: Record<string, unknown>) {
  const { ok, result } = await requestCollectionUpdate(body)
  if (!ok) throw new Error(result.reason ?? result.error ?? 'Options request failed')
  return result
}

export function OptionsCoverage() {
  const { data, loading, error } = useApi(getCoverage, [])
  return <ContentPanel title="Equity options collection" sources={['equity_options']}>
    <p className="text-sm text-muted">Open a listing to view coverage, change its regular-session schedule or request an IBKR snapshot.</p>
    {loading && <LoadingState compact label="Loading options coverage…" />}
    {error && <p className="text-sm text-negative" role="alert">{error}</p>}
    <ul className="space-y-2 text-sm text-muted">
      {data?.instruments.map(row => <li key={row.id}>
        <Link className="text-accent-text hover:underline" to={`/equities/instruments/${row.id}?tab=options`}>{row.symbol}</Link>
        {' · '}{row.settings.enabled ? `Due every ${row.settings.frequency_minutes} min` : 'On demand'}
        {' · '}{row.count.toLocaleString()} observed contracts
        {row.last && ` · latest ${utcMinute(row.last)}`}
        {row.attempt && ` · ${row.attempt.status} ${utcMinute(row.attempt.checked_at)}`}
        {row.attempt?.reason && ` · ${row.attempt.reason}`}
      </li>)}
    </ul>
  </ContentPanel>
}

function Policies({ id, policy, onSave }: { id: string; policy: Settings; onSave: () => void }) {
  const [values, setValues] = useState(policy)
  const [status, setStatus] = useState('')
  const [saving, setSaving] = useState(false)
  const fields: { key: Exclude<keyof Settings, 'enabled'>; label: string; min: number; max: number }[] = [
    { key: 'min_dte', label: 'Min. days to expiry', min: 0, max: 730 },
    { key: 'max_dte', label: 'Max. days to expiry', min: 0, max: 730 },
    { key: 'strike_pct', label: 'Strike distance (%)', min: 1, max: 60 },
    { key: 'frequency_minutes', label: 'Interval (minutes)', min: 15, max: 1440 }
  ]

  async function save(event: FormEvent) {
    event.preventDefault()
    setSaving(true)
    setStatus('')
    try {
      await update({ id, action: 'options-settings', ...values })
      setStatus('Schedule saved.')
      onSave()
    } catch (error) {
      setStatus(error instanceof Error ? error.message : 'Settings update failed')
    } finally {
      setSaving(false)
    }
  }

  return <details className="border-t border-edge pt-3 text-sm text-muted">
    <summary className="cursor-pointer text-accent-text">Snapshot collection settings</summary>
    <p className="my-2 text-xs">The scheduler checks every 15 minutes during US regular hours and captures one due listing when the broker has
      capacity. Commodity captures take priority.</p>
    <form onSubmit={save} className="flex flex-wrap items-end gap-3">
      <label className="flex items-center gap-2 py-2"><input type="checkbox" checked={values.enabled}
        onChange={event => setValues({ ...values, enabled: event.target.checked })} /> Enable scheduled captures</label>
      {fields.map(({ key, label, min, max }) => <label key={key} className="grid gap-1 text-xs">{label}
        <input type="number" className={`${field} w-24`} min={min} max={max} required value={values[key]}
          onChange={event => setValues({ ...values, [key]: event.target.valueAsNumber })} />
      </label>)}
      <button className={button} disabled={saving}>{saving ? 'Saving…' : 'Save settings'}</button>
    </form>
    {status && <p className="mt-2 text-xs" role="status">{status}</p>}
  </details>
}

const decimal = (value: Reading) => localNumber(value, 4)
const ivText = (n: number | null) => n == null ? '—' : valueText(100 * n, 'level')
const rrText = (n: number | null) => n == null ? '—' : valueText(100 * n, 'points')
const ratio = (flow: Flow) => `${valueText(flow.ratio, 'ratio')} · ${flow.reported}/${flow.sampled} reported`

const columns: { key: keyof Observation; label: string }[] = [
  { key: 'strike', label: 'Strike' }, { key: 'right', label: 'Side' }, { key: 'bid', label: 'Bid' },
  { key: 'ask', label: 'Ask' }, { key: 'last', label: 'Last' }, { key: 'iv', label: 'IV' },
  { key: 'delta', label: 'Delta' }, { key: 'gamma', label: 'Gamma' }, { key: 'theta', label: 'Theta' },
  { key: 'vega', label: 'Vega' }, { key: 'volume', label: 'Volume' }, { key: 'open_interest', label: 'Open interest' },
  { key: 'underlying_price', label: 'Underlying' }, { key: 'status', label: 'Feed at capture' }, { key: 'con_id', label: 'Contract' },
  { key: 'tick_at', label: 'Tick received' }
]

function cell(row: Observation, key: keyof Observation) {
  const value = row[key]
  if (key === 'con_id') return <span title={`${row.trading_class} · ${row.exchange} · multiplier ${row.multiplier ?? '—'}`}>{row.local_symbol} · {row.con_id}</span>
  if (key === 'iv') return <span title={row.iv_source ?? undefined}>{ivText(row.iv)}</span>
  if (key === 'tick_at') return value ? new Date(String(value)).toISOString().slice(11, 23) + ' UTC' : '—'
  if (key === 'status') return <span title={row.errors.map(error => `${error.code} ${error.message}`).join('\n')}>{row.status}</span>
  return typeof value === 'number' ? decimal(value) : typeof value === 'string' ? value : '—'
}

function ChainTable({ rows }: { rows: Observation[] }) {
  const [side, setSide] = useState('')
  const [sort, setSort] = useState<{ key: keyof Observation; ascending: boolean }>({ key: 'strike', ascending: true })
  const coverage = [
    ['Two-sided quotes', rows.filter(row => row.bid != null && row.ask != null).length],
    ['IV', rows.filter(row => row.iv != null).length],
    ['Greeks', rows.filter(row => [row.delta, row.gamma, row.theta, row.vega].every(value => value != null)).length],
    ['Volume', rows.filter(row => row.volume != null).length],
    ['Open interest', rows.filter(row => row.open_interest != null).length]
  ]
  const filtered = rows.filter(row => !side || row.right === side).sort((a, b) => {
    const left = a[sort.key], right = b[sort.key]
    if (left == null || right == null) return Number(left == null) - Number(right == null)
    const result = typeof left === 'number' && typeof right === 'number' ? left - right : String(left).localeCompare(String(right))
    return sort.ascending ? result : -result
  })
  return <ContentPanel
    title="Options chain"
    sources={[]}
    subtitle={coverage.map(([label, count]) => `${label} ${count}/${rows.length}`).join(' · ')}
    actions={<label className="flex items-center gap-2 text-xs text-muted">Side
    <select className={field} value={side} onChange={event => setSide(event.target.value)}>
      <option value="">All</option><option value="C">Calls</option><option value="P">Puts</option>
    </select>
  </label>}
  >
    <div className="overflow-x-auto">
      <table className="min-w-full whitespace-nowrap text-right text-xs">
        <thead className="text-muted"><tr>{columns.map(({ key, label }) => <th key={key} className="p-2"
          aria-sort={sort.key === key ? (sort.ascending ? 'ascending' : 'descending') : undefined}>
          <button type="button" className="hover:text-white" onClick={() => setSort({ key, ascending: sort.key !== key || !sort.ascending })}>{label}</button>
        </th>)}</tr></thead>
        <tbody className="font-mono">{filtered.map(row => <tr key={row.con_id} className="border-t border-edge">
          {columns.map(({ key }) => <td className="p-2" key={key}>{cell(row, key)}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
  </ContentPanel>
}

type Point = { x: number; y: number; expiry: string }
type Line = { name: string; points: Point[] }
function Curve({ lines, xLabel, yLabel }: { lines: Line[]; xLabel: string; yLabel: string }) {
  if (!lines.some(line => line.points.length)) return <p className="py-6 text-sm text-muted">Insufficient observations for this chart.</p>
  return <div className="h-[280px] w-full" role="img" aria-label={`${yLabel} by ${xLabel}`}>
    <ScatterRowsChart
      title={`${yLabel} by ${xLabel}`}
      height={258}
      x={{ value: 'x', label: xLabel }}
      y={{ value: 'y', label: yLabel, format: value => (yLabel === 'IV difference' ? `${value} pp` : `${value}%`) }}
      series={lines.map(({ name, points }, index) => ({ label: name, rows: points, color: seriesColor(index), path: {} }))}
      tooltip={point => (
        <div className="rounded border border-edge bg-panel p-2 text-xs">
          {point.expiry} · {xLabel} {decimal(point.x)} · {yLabel}{' '}
          {valueText(point.y, yLabel === 'IV difference' ? 'points' : 'level')}
        </div>
      )}
    />
  </div>
}

function StrikeFlow({ rows, metric }: { rows: Observation[]; metric: 'volume' | 'open_interest' }) {
  const strikes = [...new Set(rows.map(row => row.strike))]
  const data = strikes.map(strike => {
    const calls = rows.find(row => row.strike === strike && row.right === 'C')
    const puts = rows.find(row => row.strike === strike && row.right === 'P')
    return { strike, calls: calls?.[metric] ?? null, puts: puts?.[metric] ?? null }
  })
  return <StrikeChart rows={data} futurePrice={null} height={240} yFormat={decimal}
    series={[{ key: 'calls', name: 'Calls', color: seriesColor(0), format: decimal },
      { key: 'puts', name: 'Puts', color: seriesColor(1), format: decimal }]}
    tooltip={row => <div className="rounded border border-edge bg-panel p-2 text-xs">
      Strike {decimal(row.strike)} · Calls {decimal(row.calls as number | null)} · Puts {decimal(row.puts as number | null)}
    </div>} />
}

function UnderlyingVolatility({ id, date }: { id: string; date?: string }) {
  const { data, loading, error } = useApi((signal) => loadVolatility([id], undefined, undefined, signal), [id])
  const point = date ? data?.history[id]?.slice().reverse().find(point => point.date < date)
    : data?.instruments.find(row => row.id === id)?.volatility
  return <ContentPanel
    title="Underlying volatility"
    sources={[]}
    subtitle={point ? `Daily history through ${point.date} · 252-session percentile and rank` : undefined}
  >
    {point ? <p className="text-sm text-muted">
      IV {valueText(point.iv, 'level')} · IV percentile {valueText(point.iv_percentile, 'level')} · IV rank {valueText(point.iv_rank, 'level')}
      {' · '}20-day RV {valueText(point.rv20, 'level')} · 30-day RV {valueText(point.rv30, 'level')}
    </p> : <p className="text-sm text-muted">{loading ? 'Loading underlying volatility…' : error ?? 'No underlying IV history for this observation.'}</p>}
    <Link className="text-sm text-accent-text hover:underline" to="/equities/volatility">Underlying volatility monitor</Link>
  </ContentPanel>
}

function OptionAnalytics({ current, baseline }: { current: Snapshot; baseline: Snapshot | null }) {
  const [expiry, setExpiry] = useState('')
  const [compareExpiry, setCompareExpiry] = useState('')
  const term = current.term.find(row => row.expiry === expiry) ?? current.term[0]
  const priorExpiry = baseline?.term.find(row => row.expiry === compareExpiry)?.expiry ??
    baseline?.term.find(row => row.expiry === term?.expiry)?.expiry ?? baseline?.term[0]?.expiry
  const rows = current.rows.filter(row => row.expiry === term?.expiry)
  const snapshots = baseline ? [current, baseline] : [current]
  const relative = Boolean(baseline && snapshots.every(snapshot => snapshot.underlying_price))
  const termLines = (metric: 'atm_iv' | 'risk_reversal') => snapshots.map(snapshot => ({
    name: utcMinute(snapshot.captured_at),
    points: snapshot.term.flatMap(row => row[metric] == null ? [] : [{ x: row.dte, y: 100 * row[metric], expiry: row.expiry }])
  }))
  const smile = snapshots.flatMap((snapshot, index) => (['C', 'P'] as const).map(right => ({
    name: `${utcMinute(snapshot.captured_at)} ${right === 'C' ? 'calls' : 'puts'}`,
    points: snapshot.rows.flatMap(row => {
      if (row.expiry !== (index ? priorExpiry : term?.expiry) || row.iv == null || row.right !== right) return []
      const x = relative && snapshot.underlying_price ? (row.strike / snapshot.underlying_price - 1) * 100 : row.strike
      return [{ x, y: 100 * row.iv, expiry: row.expiry }]
    })
  })))
  return <>
    <ContentPanel title="IV term structure" sources={[]} subtitle="ATM IV is the mean of available call and put IV at the closest observed strike to spot.">
      <Curve lines={termLines('atm_iv')} xLabel="Days to expiration" yLabel="ATM IV" />
    </ContentPanel>
    <ContentPanel title="25-delta risk reversals" sources={[]} subtitle="Call IV minus put IV in volatility points, when both OTM wings bracket 25 delta.">
      <Curve lines={termLines('risk_reversal')} xLabel="Days to expiration" yLabel="IV difference" />
    </ContentPanel>
    <ContentPanel title="IV skew and smile" sources={[]} actions={<>
      <label className="flex items-center gap-2 text-xs text-muted">Expiration
        <select className={field} value={term?.expiry ?? ''} onChange={event => setExpiry(event.target.value)}>
          {current.term.map(row => <option key={row.expiry}>{row.expiry}</option>)}
        </select>
      </label>
      {baseline && <label className="flex items-center gap-2 text-xs text-muted">Comparison expiration
        <select className={field} value={priorExpiry ?? ''} onChange={event => setCompareExpiry(event.target.value)}>
          {baseline.term.map(row => <option key={row.expiry}>{row.expiry}</option>)}
        </select>
      </label>}
    </>}>
      <Curve lines={smile} xLabel={relative ? 'Strike vs spot (%)' : 'Strike'} yLabel="Contract IV" />
    </ContentPanel>
    <ChainTable rows={rows} />
    <ContentPanel title="Volume and open interest by expiration" sources={[]}
      subtitle="Ratios and totals cover the sampled contracts with a reported value.">
      <p className="text-sm text-muted">All expirations · Put/call volume {ratio(current.volume)} · Put/call open interest {ratio(current.open_interest)}</p>
      <div className="overflow-x-auto">
        <table className="w-full whitespace-nowrap text-right text-xs">
          <thead className="text-muted">
            <tr>
              {[
                'Expiration',
                'ATM strike',
                'ATM IV',
                '25Δ RR',
                'Put volume',
                'Call volume',
                'P/C volume',
                'Put OI',
                'Call OI',
                'P/C OI'
              ]
            .map(label => <th key={label} className="p-2">{label}</th>)}
            </tr>
          </thead>
          <tbody className="font-mono">{current.term.map(row => <tr key={row.expiry} className="border-t border-edge">
            <th
              scope="row"
              className="p-2"
            >
              <button
                type="button"
                className="text-accent-text hover:underline"
                onClick={() => setExpiry(row.expiry)}
              >
                {row.expiry}
              </button>
            </th>
            {[decimal(row.atm_strike), ivText(row.atm_iv), rrText(row.risk_reversal), decimal(row.volume.put), decimal(row.volume.call),
              ratio(row.volume), decimal(row.open_interest.put), decimal(row.open_interest.call), ratio(row.open_interest)]
              .map((value, index) => <td className="p-2" key={index}>{value}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
    </ContentPanel>
    <div className="grid gap-4 xl:grid-cols-2">
      <ContentPanel title={`Volume by strike · ${term?.expiry ?? ''}`} sources={[]}><StrikeFlow rows={rows} metric="volume" /></ContentPanel>
      <ContentPanel title={`Open interest by strike · ${term?.expiry ?? ''}`} sources={[]}><StrikeFlow rows={rows} metric="open_interest" /></ContentPanel>
    </div>
  </>
}

export function InstrumentOptions({ id }: { id: string }) {
  const [at, setAt] = useState('')
  const [compare, setCompare] = useState('')
  const [revision, setRevision] = useState(0)
  const [captureExpiry, setCaptureExpiry] = useState('')
  const [collecting, setCollecting] = useState(false)
  const [message, setMessage] = useState('')
  const reload = () => setRevision(value => value + 1)
  const { data, loading, error } = useApi(signal => getJson<Chain>(optionsUrl({
    id, ...(at ? { at } : {}), ...(compare ? { compare } : {})
  }), signal), [id, at, compare], { refreshKey: revision })
  const current = data?.current
  const today = todayIn('America/New_York')

  async function capture() {
    setCollecting(true)
    setMessage('')
    try {
      const result = await update({ id, action: 'options-capture', ...(captureExpiry ? { expiry: captureExpiry } : {}) })
      setMessage(result.reason ?? `Capture ${result.status} · ${Object.entries(result.counts ?? {}).map(([status, count]) => `${count} ${status}`).join(', ')}`)
      setAt('')
      reload()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'IBKR options request failed')
    } finally {
      setCollecting(false)
    }
  }

  return <div className="space-y-4">
    <ContentPanel title={`${data?.symbol ?? 'Equity'} options snapshots`} sources={['equity_options']} actions={<>
      <label className="flex items-center gap-2 text-xs text-muted">Capture expiry
        <select className={field} value={captureExpiry} onChange={event => setCaptureExpiry(event.target.value)} disabled={collecting}>
          <option value="">Sample the surface</option>
          {data?.discovery?.expirations.filter(expiry => expiry >= today)
            .map(expiry => <option key={expiry}>{expiry}</option>)}
        </select>
      </label>
      <button
        className={button}
        onClick={() => void capture()}
        disabled={collecting || !data}
      >
        {collecting ? 'Collecting from IBKR…' : 'Discover and capture'}
      </button>
    </>}>
      {loading && !data && <LoadingState compact label="Loading options archive…" />}
      {error && <p className="text-sm text-negative" role="alert">{error}</p>}
      {message && <p className="text-sm text-muted" role="status">{message}</p>}
      {data && <>
        <p className="text-sm text-muted">
          {data.discovery ? `${data.discovery.expirations.length} expirations · ${data.discovery.strikes.length} discovered strikes · ` : ''}
          {data.stamps.length} captured snapshots
          {data.attempt && ` · last attempt ${utcMinute(data.attempt.checked_at)} (${data.attempt.status})`}
          {data.attempt?.reason && ` · ${data.attempt.reason}`}
        </p>
        <Policies key={JSON.stringify(data.settings)} id={id} policy={data.settings} onSave={reload} />
      </>}
      {current ? <>
        <div className="flex flex-wrap gap-3">
          <label className="flex items-center gap-2 text-xs text-muted">Observation date
            <select className={field} value={at} onChange={event => setAt(event.target.value)}>
              <option value="">Latest</option>
              {data?.stamps.map(stamp => <option key={stamp} value={stamp}>{utcMinute(stamp)}</option>)}
            </select>
          </label>
          <label className="flex items-center gap-2 text-xs text-muted">Compare with
            <select className={field} value={compare} onChange={event => setCompare(event.target.value)}>
              <option value="">None</option>
              {data?.stamps.map(stamp => <option key={stamp} value={stamp}>{utcMinute(stamp)}</option>)}
            </select>
          </label>
        </div>
        <p className="text-sm text-muted">Captured {utcMinute(current.captured_at)} · Underlying {decimal(current.underlying_price)} {data?.currency}
          {' · '}{current.underlying_status} at capture · {current.rows.length} sampled contracts</p>
      </> : data && <p className="text-sm text-muted">No contracts have been captured for this listing.</p>}
    </ContentPanel>
    <UnderlyingVolatility id={id} date={current?.session_date} />
    {current && <OptionAnalytics current={current} baseline={data?.comparison?.captured_at !== current.captured_at ? data?.comparison ?? null : null} />}
  </div>
}

export default function Options() {
  const [query, setQuery] = useSearchParams()
  const id = query.get('id') ?? ''
  const [search, setSearch] = useState('')
  const [submitted, setSubmitted] = useState('')
  const { data, error: coverageError } = useApi(getCoverage, [])
  const { data: results, error } = useApi(signal => submitted ? searchInstruments(submitted, '', 1, false, signal) : Promise.resolve(null), [submitted])
  const matches = (results?.instruments ?? []).filter((row: Listing) => row.kind !== 'index' && row.references.ibkr)
  const selected = id || data?.instruments[0]?.id || ''
  return <>
    <PageHeader eyebrow="Equities" title="Options" subtitle="IBKR option chains and historical snapshots for stocks and ETFs." />
    <div className="space-y-4">
      <ContentPanel title="Instrument" sources={[]}>
        <div className="flex flex-wrap items-center gap-3">
          <select aria-label="Instrument" className={field} value={selected} onChange={event => setQuery({ id: event.target.value })}>
            {!selected && <option value="">Choose an instrument</option>}
            {data?.instruments.map(row => <option key={row.id} value={row.id}>{row.symbol}</option>)}
            {selected && !data?.instruments.some(row => row.id === selected) &&
              <option value={selected}>{matches.find(row => row.id === selected)?.symbol ?? selected}</option>}
          </select>
          <form className="flex gap-2" onSubmit={event => {
            event.preventDefault()
            setSubmitted(search.trim())
          }}>
            <input aria-label="Find a stock or ETF" placeholder="Find a stock or ETF" className={field} value={search}
              onChange={event => setSearch(event.target.value)} />
            <button type="submit" className={button}>Search</button>
          </form>
        </div>
        {(error || coverageError) && <p role="alert" className="text-sm text-negative">{error ?? coverageError}</p>}
        {submitted && results && <div className="flex flex-wrap gap-2">
          {matches.length ? matches.map(row => <button key={row.id} type="button" className={button}
            onClick={() => {
              setQuery({ id: row.id })
              setSubmitted('')
            }}>{row.symbol} · {row.name}</button>) :
            <p className="text-sm text-muted">No IBKR-mapped stocks or ETFs found.</p>}
        </div>}
      </ContentPanel>
      {selected && <InstrumentOptions key={selected} id={selected} />}
    </div>
  </>
}
