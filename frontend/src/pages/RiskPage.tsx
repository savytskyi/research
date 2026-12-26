import { riskRequest } from '../lib/riskIntel'
import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { useApi } from '../hooks/useApi'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { DataFreshness } from '../components/DataFreshness'

type Row = Record<string, unknown>
type Scenario = {
  id: string;
  label: string;
  pnl_usd: number | null;
  cl_delta_after: number | null;
  cl_gamma_after: number | null;
  coverage: {
    complete: boolean;
    priced: number;
    active: number
  };
  positions: Row[];
  rate?: { rate: number; fallback: boolean }
}
type Risk = {
  as_of: string;
  portfolio_error: string | null;
  has_positions: boolean;
  assumptions: string[];
  limits: { price: number; vol: number; days: number }
  portfolio: {
    source: string;
    model_totals: Row;
    totals: Row;
    quality: {
      complete: boolean;
      stale: Row[];
      unpriced: Row[]
    };
    positions: Row[];
    rate: Row
  } | null
  matrix: {
    price: number[];
    vol: number[];
    cells: (number | null)[][];
    days: number
  } | null;
  scenarios: Record<string, Scenario[]> | null;
  ladder: { points: Row[] } | null
  dashboard: Record<string, Row[]> | null
  intelligence: { items: Array<{ id: string; title: string; severity: string; exposure: string; market: Array<{ text: string }> }> }
  positioning: {
    status: string;
    date?: string;
    long?: number;
    short?: number;
    stale?: boolean;
    net?: number;
    crowding?: { text: string };
    history?: Row[];
    percentiles?: Record<string, Row[]>;
    changes?: unknown;
    divergence?: unknown;
    reason?: string
  }
  volatility: {
    status: string;
    stale?: boolean;
    trading_date?: string;
    reason?: string;
    contracts?: Row[];
    daily?: Row[];
    ovx?: Row;
    realized?: Row;
    gamma?: Row;
    iv_changes?: Row;
    iv_rv?: Row
  }
}
const text = (v: unknown): string => v == null ? '—' : typeof v === 'number' ? v.toLocaleString(
  'en-US',
  { maximumFractionDigits: 3 }
) : typeof v === 'object' ? JSON.stringify(v) : String(v)
function Panel({ title, children, sources }: { title: string; children: ReactNode; sources?: string[] }) {
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-3">
    <div>
      <h2 className="font-semibold text-white">
        {title}
      </h2>
      {sources?.length ? <DataFreshness
        sources={sources}
        className="mt-0.5"
      /> : null}
    </div>
    {children}
  </section>
}
function Table({ rows, columns }: { rows: Row[]; columns?: string[] }) {
  const keys = columns ?? [...new Set(rows.flatMap(r => Object.keys(r)))].filter(k => rows.some(r => r[k] == null || typeof r[k] !== 'object'))
  if (!rows.length) return <p className="text-muted">No available observations.</p>
  return <div className="overflow-x-auto">
    <table className="w-full text-left text-xs">
      <thead>
        <tr>
          {keys.map(k => <th
            className="p-2 text-muted"
            key={k}
          >
            {k.replaceAll(
              '_',
              ' '
            )}
          </th>)}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => <tr
          className="border-t border-edge"
          key={String(r.id ?? i)}
        >
          {keys.map(k => <td
            className="p-2"
            key={k}
          >
            {text(r[k])}
          </td>)}
        </tr>)}
      </tbody>
    </table>
  </div>
}
function Detail({ value }: { value: unknown }) {
  return <pre className="whitespace-pre-wrap break-words text-xs text-muted">
    {JSON.stringify(
      value,
      null,
      2
    )}
  </pre>
}
function Trend({ rows, x, lines }: { rows: Row[]; x: string; lines: string[] }) {
  if (!rows.length) return null
  return <RowsChart
           rows={rows}
           height={230}
           x={{ kind: 'category', value: x }}
           legend={false}
           series={[
             ...lines.map((line, i) => ({
               id: String(line),
               value: line,
               label: String(line),
               color: ['#22d3ee', '#fbbf24', '#a78bfa'][i % 3],
             })),
           ]}
         />
}
export function RiskPage() {
  const [source, setSource] = useState('latest')
  const [refresh, setRefresh] = useState(0)
  const [price, setPrice] = useState(0), [vol, setVol] = useState(0), [days, setDays] = useState(0)
  const [custom, setCustom] = useState<Scenario | null>(null), [error, setError] = useState<string | null>(null), [busy, setBusy] = useState(false)
  const result = useApi(signal => riskRequest<Risk>('overview', new URLSearchParams({ source }), signal), [source], { refreshKey: refresh })
  async function run() {
    setBusy(true)
    setError(null)
    setCustom(null)
    try {
      const r = await riskRequest<{ scenario: Scenario }>(
        'scenario',
        new URLSearchParams({
          source,
          price: String(price),
          vol: String(vol),
          days: String(days)
        })
      )
      setCustom(r.scenario)
    }
    catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  const data = result.data
  return <div className="space-y-4 text-sm">
    <h1 className="text-page font-semibold text-foreground">Positioning, Volatility & Portfolio Risk</h1>
    <p className="text-muted">Read-only · Existing manual portfolio with IBKR market data · 1 CL = 1,000 bbl; 1 MCL = 100 bbl = 0.1 CL. Scenario P/L is a model estimate.</p>
    <div className="flex gap-4">
      <label>Market data <select
        value={source}
        disabled={busy}
        onChange={e => {
          setSource(e.target.value)
          setCustom(null)
        }}
        className="bg-panel"
      >
        <option value="latest">Latest stored snapshots</option>
        <option value="live">Existing live quote cache</option>
      </select></label>
      <button
        disabled={busy}
        onClick={() => {
          setRefresh(v => v + 1)
          setCustom(null)
        }}
      >Refresh</button>
      <Link
        to="/options-flow/portfolio"
        className="text-accent-text"
      >Existing portfolio</Link>
    </div>
    {result.loading ? <LoadingState label="Loading portfolio and market context…" /> : result.error ? <ErrorState message={result.error} /> : data ? <>
      <p className="text-muted">As of {data.as_of}</p>
      <Panel
        sources={[
          'options',
          'ibkr_futures'
        ]}
        title="Portfolio Greeks and coverage"
      >
        {data.portfolio_error && <p role="alert">
          {data.portfolio_error}
        </p>}
        {data.portfolio ? <>
          <p>{data.portfolio.quality.complete ? 'All active positions priced.' : 'Incomplete coverage: totals include priced positions only.'} {data.portfolio.quality.stale.length} stale positions.</p>
          <p>Model delta/gamma: CL equivalents and CL equivalents per $1/bbl. Theta: USD/calendar day. Vega: USD/IV point.</p>
          <Table rows={[data.portfolio.model_totals]} />
          <details>
            <summary>IBKR totals, rate, stale and missing inputs</summary>
            <Detail value={{
              ibkr: data.portfolio.totals,
              rate: data.portfolio.rate,
              quality: data.portfolio.quality
            }} />
          </details>
          <Table
            rows={data.portfolio.positions.map(p => ({
              ...p,
              model_exposure: (p.model as { exposure?: unknown } | null)?.exposure
            }))}
            columns={[
              'label',
              'quantity',
              'multiplier',
              'expiry',
              'dte',
              'forward',
              'priced',
              'stale',
              'unpriced_reason',
              'model_exposure',
              'ibkr',
              'warnings'
            ]}
          />
        </> : <p>No portfolio available.</p>}
      </Panel>
      {data.scenarios && <Panel
        sources={[
          'options',
          'ibkr_futures'
        ]}
        title="Full revaluation scenarios"
      >
        {Object.entries(data.scenarios).map(([family, rows]) => <div key={family}>
          <h3>
            {family}
          </h3>
          <Table
            rows={rows as unknown as Row[]}
            columns={[
              'label',
              'pnl_usd',
              'cl_delta_after',
              'cl_gamma_after',
              'coverage'
            ]}
          />
        </div>)}
        <p>Price: USD/bbl · volatility: absolute IV points · horizon: calendar days.</p>
        <div className="flex flex-wrap gap-3">
          {([
            [
              'Price shock',
              price,
              setPrice,
              -data.limits.price,
              data.limits.price
            ],
            [
              'IV points',
              vol,
              setVol,
              -data.limits.vol,
              data.limits.vol
            ],
            [
              'Days',
              days,
              setDays,
              0,
              data.limits.days
            ]
          ] as const).map(([label, value, setter, min, max]) => <label key={label}>
            {label}
            <input
              className="ml-2 w-24 bg-panel border border-edge"
              type="number"
              min={min}
              max={max}
              step="any"
              value={value}
              onChange={e => setter(Number(e.target.value))}
            />
          </label>)}
          <button
            disabled={busy}
            onClick={run}
          >
            {busy ? 'Repricing…' : 'Run scenario'}
          </button>
        </div>
        {error && <p role="alert">
          {error}
        </p>}
        {custom && <>
          <p>{custom.label}: USD {text(custom.pnl_usd)} · {custom.coverage.priced}/{custom.coverage.active} positions priced</p>
          {custom.rate?.fallback && <p className="text-muted">Used the fallback interest rate of {text(custom.rate.rate * 100)}%.</p>}
          <Table rows={custom.positions} />
        </>}
      </Panel>}
      {data.matrix && <Panel
        sources={[
          'options',
          'ibkr_futures'
        ]}
        title="Price × volatility P/L matrix (USD)"
      >
        <p>{data.matrix.days} calendar days · columns: price shocks in USD/bbl · rows: IV point shocks</p>
        <Table rows={data.matrix.vol.map((v, i) => Object.fromEntries([
          [
            "IV points",
            v
          ],
          ...data.matrix!.price.map((p, j) => [
            `CL ${p >= 0 ? "+" : ""}${p}`,
            data.matrix!.cells[i][j]
          ])
        ]))} />
      </Panel>}
      {data.ladder && <Panel
        sources={[
          'options',
          'ibkr_futures'
        ]}
        title="Price shock P/L ladder (USD)"
      >
        <RowsChart
          rows={data.ladder.points}
          height={260}
          x={{ kind: 'category', value: 'shift' }}
          legend={false}
          series={[
            { id: String('pnl_0d'), value: 'pnl_0d', label: 'Today', color: '#22d3ee' },
            { id: String('pnl_7d'), value: 'pnl_7d', label: '7 days', color: '#fbbf24' },
          ]}
        />
      </Panel>}
      <Panel
        sources={[
          'options',
          'cftc_cot',
          'eia_weekly'
        ]}
        title="Exposure-aware intelligence"
      >
        {data.intelligence.items.length ? data.intelligence.items.map(i => <article key={i.id}>
          <h3 className="font-semibold">{i.severity}: {i.title}</h3>
          <p>
            {i.exposure}
          </p>
          {i.market.map((m, j) => <p
            className="text-muted"
            key={j}
          >
            {m.text}
          </p>)}
        </article>) : <p>No exposure-specific notes available.</p>}
      </Panel>
      {data.dashboard && Object.entries(data.dashboard).map(([key, rows]) => <Panel
        sources={[
          'options',
          'ibkr_futures'
        ]}
        key={key}
        title={key.replaceAll(
          '_',
          ' '
        )}
      >
        <Table rows={rows} />
      </Panel>)}
      <Panel
        sources={['cftc_cot']}
        title="CFTC managed money positioning"
      >
        <p>{data.positioning.status} · {data.positioning.date} · {data.positioning.stale ? 'STALE · ' : ''}Longs: {text(data.positioning.long)} · Shorts: {text(data.positioning.short)} · Net: {text(data.positioning.net)}</p>
        <p>
          {data.positioning.crowding?.text || data.positioning.reason}
        </p>
        <Table rows={Object.entries(data.positioning.percentiles ?? {}).flatMap(([metric, rows]) => rows.map(r => ({
          metric,
          ...r
        })))} />
        <Trend
          rows={data.positioning.history ?? []}
          x="date"
          lines={[
            "long",
            "short",
            "net"
          ]}
        />
        <Table rows={Object.entries((data.positioning.changes ?? {}) as Record<string, Row>).map(([metric, r]) => ({
          metric,
          ...r
        }))} />
        <details>
          <summary>Price divergence (EIA spot proxy, not futures)</summary>
          <Detail value={data.positioning} />
        </details>
      </Panel>
      <Panel
        sources={['options']}
        title="Options market"
      >
        <Link
          className="text-accent-text"
          to="/options-flow/volatility"
        >Open the existing strike smile and option analytics →</Link>
        <p>{data.volatility.status} · {data.volatility.trading_date} {data.volatility.stale ? '· STALE' : ''}</p>
        <p>
          {data.volatility.reason}
        </p>
        <p>IV figures: annualized percent. 25-delta skew compares put and call IV; OVX uses USO ETF options and is a proxy for CL volatility.</p>
        <Trend
          rows={data.volatility.contracts ?? []}
          x="contract"
          lines={[
            "atm_iv",
            "model_free_iv",
            "forward_iv"
          ]}
        />
        <Table
          rows={(data.volatility.contracts ?? []).map(c => ({
            ...c,
            ...(c.skew as Row ?? {})
          }))}
          columns={[
            "contract",
            "option_expiry",
            "dte",
            "atm_iv",
            "forward_iv",
            "put_iv",
            "call_iv",
            "risk_reversal",
            "butterfly",
            "quality",
            "flags"
          ]}
        />
        <Trend
          rows={data.volatility.daily ?? []}
          x="date"
          lines={[
            "atm30",
            "mfiv30",
            "rr"
          ]}
        />
        <p>OVX: {text(data.volatility.ovx?.value)} · {text(data.volatility.ovx?.date)}</p>
        <h3>Open interest and gamma context</h3>
        <p>Signed GEX assumes positioning; it is not observed dealer exposure. {text(data.volatility.gamma?.status)}</p>
        <Table rows={(data.volatility.gamma?.contracts as Row[] | undefined) ?? []} />
        <p>Freshness: {text(data.volatility.gamma?.freshness)} · Alerts: {text(data.volatility.gamma?.alerts)}</p>
        <details>
          <summary>Realized comparison, IV changes, OVX and OI/gamma methodology</summary>
          <Detail value={data.volatility} />
        </details>
      </Panel>
      <Panel title="Pricing assumptions and limitations">
        <ul className="list-disc pl-5 space-y-2">
          {data.assumptions.map(a => <li key={a}>
            {a}
          </li>)}
        </ul>
        <p>Futures reaching expiry within the horizon retain
          hypothetical linear exposure; delivery, cash settlement and subsequent exposure are not simulated.</p>
      </Panel>
    </> : null}
  </div>
}
