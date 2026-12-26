import { useEffect, useMemo, useState } from 'react'
import { RowsChart, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { useApi } from '../hooks/useApi'
import { ErrorState, LoadingState } from './LoadingState'
import {
  midpoint, parseNumber, probabilityTotal, scenarioProblems, summarizeScenarios,
  type ScenarioDirection, type ScenarioInput, type ScenarioSummary,
} from '../lib/marketIntelScenarios'
import { fetchJson } from '../lib/http.ts'
import { rowAction } from '../lib/rowAction'
import { type Reading, share } from '../lib/numbers.ts'

// Market Intelligence -> Scenarios (python -m market_intelligence.api scenarios | expectations | scenario_chart).
// Manual scenario probabilities and WTI ranges per horizon; expectations vs reality vs pricing per driver; WTI against
// one Polymarket probability with Hermes event markers. Market data is read-only. Analytical only: no recommendations.

// ------------------------------------------------------------------ types
interface RefMarket {
  market_id: string;
  question: string;
  deadline: string | null;
  probability: number | null;
  change_7d: number | null;
  quality: string | null;
  url: string
}
interface ScenarioRow extends ScenarioInput { sort_order: number; drivers: string[]; markets: RefMarket[] }
interface Contract { contract: string; delivery_month: string; expiry: string; close: number; session?: string }
interface Change { contract: string; from: string; to: string; from_close: number; to_close: number; change: number; pct: number }
interface Curve {
  error?: string;
  session: string;
  front: Contract;
  contracts: Contract[];
  changes: Record<string, Change | null>;
  spreads: Record<string, number>
}
interface Skew {
  error?: string;
  trading_date: string;
  compare_date: string | null;
  note: string;
  contracts: {
    contract: string;
    risk_reversal: number | null;
    atm_iv: number | null;
    rr_change: number | null
  }[]
}
interface Weekly { error?: string; label: string; unit: string; period: string; value: number; change_1w: number; change_4w: number; vs_5y: number | null }
interface Steo {
  error?: string;
  vintage: string;
  released: string;
  month: string;
  value: number | null;
  previous_vintage: string | null;
  previous_value: number | null;
  revision: number | null
}
interface Hormuz {
  error?: string;
  date: string;
  provisional: boolean;
  note?: string;
  physical_flow?: string | null;
  tankers_7d: number;
  tankers_7d_prior_year: number;
  tankers_7d_yoy_pct: number | null;
  state: string | null;
  state_rule: string
}
interface Context { wti: Curve; reference: Contract | null; skew: Skew; inventories: Record<string, Weekly>; steo: Steo; hormuz: Hormuz }
interface Horizon { id: number; horizon_date: string; note: string | null; updated_at: string; revisions: number }
interface Revision { id: number; saved_at: string; reference_contract: string | null; reference_price: number | null; weighted_price: number | null }
interface ScenariosResponse {
  horizon: string; horizon_saved: boolean; horizon_past: boolean; horizon_note: string | null; saved_at: string | null
  horizons: Horizon[]; scenarios: ScenarioRow[]; summary: ScenarioSummary | null; context: Context; revisions: Revision[]
}

type Direction = 'bullish' | 'bearish' | 'mixed' | 'uncertain'
interface WtiWindow { date: string; close: number; change: number; pct: number }
interface ExpMarket {
  market_id: string; question: string; deadline: string | null; closed: boolean; resolved_outcome: string | null
  probability: number | null; change_7d: number | null; change_30d: number | null; quality: string | null; url: string
  headline_ok?: boolean   // false: poor quality or excluded from Scenarios, never the headline probability
  window: { from: string; to: string; wti: Change | null } | null
}
interface Manual { probability_pct: number | null; horizon_date: string | null; assumption: string | null; source: string; updated_at: string }
interface DriverRow {
  id: number; name: string; category: string; direction: Direction; status: string; has_evidence: boolean
  expectation: { markets: ExpMarket[]; manual: Manual | null }
  reality: {
    status: string;
    developments_90d: number;
    important_90d: number;
    physical_hermes: boolean
    latest_event: {
      summary: string;
      occurred_at: string;
      verification: string | null;
      physical: number | null;
      report_count: number | null;
      source_url: string | null
    } | null
    physical: { text: string; confirmed: boolean | null } | null
  }
  pricing: { event_move: { contract: string; base_date: string; '1d': WtiWindow | null; '3d': WtiWindow | null } | null }
  evidence: { dimension: 'expectation' | 'reality' | 'pricing'; text: string }[]
}
interface ExpectationsResponse { drivers: DriverRow[]; wti: Curve; prices_through: string | null; note: string }

interface ChartMarket { id: string; question: string; deadline: string | null; closed: boolean; category: string; volume: number | null; approved: boolean }
interface Marker {
  n: number;
  at: string;
  session: string;
  summary: string;
  driver: string;
  direction: Direction | null;
  linked: boolean;
  physical: boolean;
  corroborated: boolean;
  reports: number;
  source_url: string | null
}
interface ChartData {
  market: { id: string; question: string; deadline: string | null; closed: boolean; resolved_outcome: string | null; outcome: string | null; url: string }
  from: string; to: string; days: number; probability: { t: number; p: number }[]; wti: { date: string; close: number; contract: string; roll: boolean }[]
  markers: Marker[]; markers_total: number
}
interface ChartResponse { markets: ChartMarket[]; chart: ChartData | null }

// ------------------------------------------------------------------ helpers
const API = '/api/market-intelligence'
const card = 'rounded-xl border border-edge bg-panel p-4'
const h2 = 'text-[11px] font-bold uppercase tracking-[0.18em] text-foreground'
const label = 'text-[10px] font-semibold uppercase tracking-widest text-muted'
const btn = 'rounded border border-edge px-2.5 py-1 text-xs text-foreground hover:bg-hover disabled:opacity-40'
const btnActive = 'rounded border border-accent/60 bg-accent/10 px-2.5 py-1 text-xs font-medium text-accent-text'
const input = 'rounded border border-edge bg-transparent px-1.5 py-1 text-xs text-foreground tabular-nums focus:border-accent/60 focus:outline-none'
const DIR_CLASS: Record<string, string> = {
  bullish: 'border-emerald-700/50 bg-emerald-900/30 text-emerald-400', bearish: 'border-red-700/50 bg-red-900/30 text-red-400',
  mixed: 'border-amber/40 bg-amber/10 text-amber', neutral: 'border-edge text-muted', uncertain: 'border-edge text-muted',
}
const DIR_STROKE: Record<string, string> = { bullish: '#34d399', bearish: '#f87171', mixed: '#fbbf24', uncertain: '#94a3b8' }
const DIM_LABEL = { expectation: 'Expectation', reality: 'Reality', pricing: 'Pricing' } as const

const curveShape = (spread: number | null | undefined) =>
  spread == null ? 'shape unavailable' : spread > 0 ? 'backwardation' : spread < 0 ? 'contango' : 'flat'
const signed = (v: number | null | undefined, digits = 2, suffix = '') => (v == null ? '–' : `${v > 0 ? '+' : ''}${v.toFixed(digits)}${suffix}`)
const money = (v: number | null | undefined) => (v == null ? '–' : `$${v.toFixed(2)}`)
const pct = (value: Reading) => share(value, 0, '–')
const pp = (d: number | null | undefined) => (d == null ? '–' : `${d > 0 ? '+' : ''}${(d * 100).toFixed(0)} pp`)
const tone = (v: number | null | undefined, eps = 0.005) => (v == null || Math.abs(v) < eps ? 'text-muted' : v > 0 ? 'text-emerald-400' : 'text-red-400')
const etDay = (iso: string | null | undefined) => {
  if (!iso) return '–'
  if (iso.length <= 10) return iso
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10) : d.toLocaleDateString('en-CA', { timeZone: 'America/New_York' })
}

async function getJson<T>(url: string, init?: RequestInit, signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(url, { signal, ...init, failure: status => `Request failed (${status})` })
}
const post = <T,>(endpoint: string, body: unknown) =>
  getJson<T>(`${API}/${endpoint}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

function Badge({ direction }: { direction: string }) {
  return <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${DIR_CLASS[direction] ?? DIR_CLASS.neutral}`}>
    {direction}
  </span>
}

// ------------------------------------------------------------------ market context strip
function Stat({ k, v, sub, title }: { k: string; v: React.ReactNode; sub?: React.ReactNode; title?: string }) {
  return (
    <div className="min-w-0" title={title}>
      <div className={label}>{k}</div>
      <div className="text-sm font-semibold tabular-nums text-foreground">{v}</div>
      {sub && <div className="text-[10px] tabular-nums text-muted">{sub}</div>}
    </div>
  )
}

function ContextStrip({ ctx }: { ctx: Context }) {
  const { wti, reference, skew, inventories, steo, hormuz } = ctx
  const rr = skew.error ? null : skew.contracts.find(c => c.contract === reference?.contract) ?? skew.contracts[0]
  const crude = inventories.commercial_crude
  return (
    <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-6">
      {wti.error ? <Stat k="WTI front" v="–" sub={wti.error} /> : (
        <Stat k={`WTI ${wti.front.contract}`} v={money(wti.front.close)}
          sub={<><span className={tone(wti.changes['1m']?.pct)}>{signed(wti.changes['1m']?.pct, 1, '%')}</span> 1m · settle {wti.session}</>}
          title="Front-month CL daily close (IBKR). 1m change uses one contract over the window." />
      )}
      {wti.error ? null : (
        <Stat
          k="Curve M1–M6"
          v={signed(wti.spreads.m1_m6)}
          sub={`M1–M2 ${signed(wti.spreads.m1_m2)} · ${curveShape(wti.spreads.m1_m6)}`}
        />
      )}
      {rr ? (
        <Stat
          k={`25Δ RR ${rr.contract}`}
          v={signed(rr.risk_reversal, 2, ' v')}
          sub={<>ATM IV {rr.atm_iv?.toFixed(1) ?? '–'}% · <span className={tone(
            rr.rr_change,
            0.05
          )}>
            {signed(
              rr.rr_change,
              2
            )}
          </span> vs {skew.compare_date ?? '–'}</>}
          title={skew.note}
        />
      ) : <Stat k="25Δ risk reversal" v="–" sub={skew.error} />}
      {crude && !crude.error ? (
        <Stat
          k="US commercial crude"
          v={`${crude.value} mb`}
          sub={`${signed(
            crude.vs_5y,
            1
          )} vs 5-yr · ${signed(
            crude.change_4w,
            1
          )} 4 wk · ${crude.period}`}
        />
      ) : <Stat k="US commercial crude" v="–" sub={crude?.error} />}
      {hormuz.error ? <Stat k="Hormuz tanker transits" v="–" sub={hormuz.error} /> : (
        <Stat
          k="Hormuz tanker transits (7d)"
          v={`${hormuz.tankers_7d.toFixed(1)} vessels/day`}
          sub={<><span className={hormuz.state === 'near_normal' ? 'text-muted' : 'text-amber'}>{signed(
            hormuz.tankers_7d_yoy_pct,
            0,
            '%'
          )} y/y</span> · {hormuz.date}{hormuz.provisional ? ' prov.' : ''}{hormuz.physical_flow === 'unknown' ? <> · physical flow: unknown / insufficient evidence</> : null}</>}
          title={`PortWatch chokepoint transits (AIS). ${hormuz.note ?? ''} ${hormuz.state_rule}`}
        />
      )}
      {steo.error ? <Stat k="STEO WTI" v="–" sub={steo.error} /> : (
        <Stat k={`STEO WTI ${steo.month}`} v={money(steo.value)}
          sub={`${steo.vintage} vintage · ${steo.revision == null ? 'no prior' : `${signed(steo.revision)} vs ${steo.previous_vintage}`}`}
          title="EIA Short-Term Energy Outlook monthly average WTI spot for the horizon month. A published forecast, shown for reference." />
      )}
    </div>
  )
}

// ------------------------------------------------------------------ scenario table
interface Draft extends Omit<ScenarioRow, 'probability_pct' | 'wti_low' | 'wti_high'> { key: string; p: string; lo: string; hi: string }

const toDraft = (r: ScenarioRow, i: number): Draft => ({
  ...r,
  key: r.id != null ? `id${r.id}` : r.slug ?? `new${i}`,
  p: r.probability_pct == null ? '' : String(r.probability_pct),
  lo: r.wti_low == null ? '' : String(r.wti_low),
  hi: r.wti_high == null ? '' : String(r.wti_high),
})
const toInput = (d: Draft): ScenarioInput => ({
  id: d.id, slug: d.slug, title: d.title, description: d.description, direction: d.direction, exclusive: d.exclusive, active: d.active,
  probability_pct: parseNumber(d.p), wti_low: parseNumber(d.lo), wti_high: parseNumber(d.hi), note: d.note,
})

function SummaryBlock({ s, reference }: { s: ScenarioSummary | null; reference: Contract | null }) {
  if (!s) return <p className="text-xs text-muted">Weighted price appears once mutually exclusive probabilities sum to 100% and each weighted scenario has a WTI range.</p>
  return (
    <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
      <Stat k="Probability-weighted WTI" v={money(s.weighted_price)} sub={`weighted range ${money(s.weighted_low)}–${money(s.weighted_high)}`}
        title="Sum of probability × range midpoint over mutually exclusive scenarios." />
      <Stat k={reference ? `vs ${reference.contract} ${money(reference.close)}` : 'vs futures'}
        v={<span className={tone(s.expected_change, 0.01)}>{signed(s.expected_change)} ({signed(s.expected_change_pct, 1, '%')})</span>}
        sub={reference ? `settle ${reference.session} · expires ${reference.expiry}` : 'No contract covers this horizon'}
        title="Weighted price minus the CL contract still trading on the horizon date (latest daily close)." />
      <Stat
        k="Weighted upside / downside"
        v={<><span className="text-emerald-400">
          {signed(s.weighted_upside)}
        </span> / <span className="text-red-400">
            {signed(s.weighted_downside)}
          </span></>}
        sub={`P(mid above) ${s.probability_above ?? '–'}% · below ${s.probability_below ?? '–'}%`}
        title="Upside: Σ p × max(midpoint − futures, 0). Downside: Σ p × min(midpoint − futures, 0). They add up to the expected change."
      />
      <Stat k="Scenario extremes" v={`${money(s.range_low)}–${money(s.range_high)}`} sub={`${signed(s.max_downside)} / ${signed(s.max_upside)} vs futures`} />
    </div>
  )
}

function ScenarioTable({ data, onHorizon, onSaved }: { data: ScenariosResponse; onHorizon: (h: string) => void; onSaved: () => void }) {
  const [drafts, setDrafts] = useState<Draft[]>(() => data.scenarios.map(toDraft))
  const [note, setNote] = useState(data.horizon_note ?? '')
  const [newHorizon, setNewHorizon] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    setDrafts(data.scenarios.map(toDraft))
    setNote(data.horizon_note ?? '')
    setError(null)
  }, [data])

  const inputs = drafts.map(toInput)
  const active = drafts.filter(d => d.active)
  const problems = scenarioProblems(inputs)
  const total = probabilityTotal(inputs)
  const reference = data.context.reference
  const summary = problems.length ? null : summarizeScenarios(inputs, reference?.close ?? null)
  const dirty = JSON.stringify(inputs) !== JSON.stringify(data.scenarios.map(toDraft).map(toInput)) || note !== (data.horizon_note ?? '')
  const readOnly = data.horizon_past
  const update = (key: string, patch: Partial<Draft>) => setDrafts(ds => ds.map(d => (d.key === key ? { ...d, ...patch } : d)))

  async function save() {
    setBusy(true)
    setError(null)
    try {
      await post('scenario_save', { horizon: data.horizon, note, items: inputs })
      onSaved()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
    } finally {
      setBusy(false)
    }
  }

  const options = [...new Set([...data.horizons.map(h => h.horizon_date), data.horizon])].sort()
  return (
    <div className={card}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className={h2}>Scenario table</h2>
          <p className="mt-1 max-w-3xl text-xs text-muted">
            Your own probabilities and WTI ranges at the horizon. Mutually exclusive scenarios must sum to 100%; the weighted price uses range midpoints and is
            compared with the CL contract still trading on the horizon date.
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-2 text-xs">
          <label className="flex flex-col gap-0.5">
            <span className={label}>Horizon</span>
            <select className={input} value={data.horizon} onChange={e => onHorizon(e.target.value)}>
              {options.map(h => <option key={h} value={h} className="bg-panel">{h}{data.horizons.some(x => x.horizon_date === h) ? '' : ' (new)'}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-0.5">
            <span className={label}>Other date</span>
            <input type="date" className={input} value={newHorizon} onChange={e => setNewHorizon(e.target.value)} />
          </label>
          <button className={btn} disabled={!newHorizon} onClick={() => {
            onHorizon(newHorizon)
            setNewHorizon('')
          }}>Open</button>
        </div>
      </div>
      <div className="mt-2 text-[11px] text-muted">
        {reference ? <>Reference contract <span className="text-subtle">
          {reference.contract}
        </span> {money(reference.close)} (settle {reference.session}, expires {reference.expiry})</> : 'No futures contract covers this horizon in the stored curve.'}
        {' · '}
        {data.horizon_saved ? `saved ${data.saved_at?.slice(0, 16).replace('T', ' ')}Z` : 'not saved yet'}
        {readOnly && <span className="ml-2 text-amber">Horizon has passed: read only.</span>}
      </div>

      <div className="mt-3 overflow-x-auto">
        <table className="w-full min-w-[860px] text-xs">
          <thead>
            <tr className="border-b border-edge text-left">
              {['Scenario', 'Excl.', 'Prob. %', 'WTI low', 'WTI high', 'Mid', 'Mid vs fut.', 'Related market odds (reference only)', ''].map(h => (
                <th key={h} className={`px-2 py-1.5 ${label}`}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {active.map(d => {
              const mid = midpoint(toInput(d))
              return (
                <tr key={d.key} className="border-b border-edge/40 align-top">
                  <td className="px-2 py-1.5">
                    <div className="flex items-center gap-1.5">
                      <select
                        className={`${input} w-[5.5rem]`}
                        value={d.direction}
                        disabled={readOnly}
                        onChange={e => update(
                          d.key,
                          { direction: e.target.value as ScenarioDirection }
                        )}
                      >
                        {['bearish', 'neutral', 'bullish'].map(x => <option key={x} value={x} className="bg-panel">{x}</option>)}
                      </select>
                      <input
                        className={`${input} w-full min-w-[16rem]`}
                        value={d.title}
                        disabled={readOnly}
                        maxLength={120}
                        onChange={e => update(
                          d.key,
                          { title: e.target.value }
                        )}
                      />
                    </div>
                    <input
                      className={`${input} mt-1 w-full border-transparent text-[11px] text-muted`}
                      value={d.description}
                      disabled={readOnly}
                      maxLength={500}
                      placeholder="Description"
                      onChange={e => update(d.key, { description: e.target.value })}
                    />
                  </td>
                  <td className="px-2 py-1.5 text-center">
                    <input type="checkbox" checked={d.exclusive} disabled={readOnly} title="Part of the mutually exclusive set that must sum to 100%"
                      onChange={e => update(d.key, { exclusive: e.target.checked })} />
                  </td>
                  {(['p', 'lo', 'hi'] as const).map(f => (
                    <td key={f} className="px-2 py-1.5">
                      <input className={`${input} w-16 text-right`} inputMode="decimal" value={d[f]} disabled={readOnly} placeholder="–"
                        onChange={e => update(d.key, { [f]: e.target.value })} />
                    </td>
                  ))}
                  <td className="px-2 py-1.5 tabular-nums text-subtle">{mid == null || Number.isNaN(mid) ? '–' : mid.toFixed(2)}</td>
                  <td className={`px-2 py-1.5 tabular-nums ${tone(mid != null && reference ? mid - reference.close : null, 0.01)}`}>
                    {mid == null || Number.isNaN(mid) || !reference ? '–' : signed(mid - reference.close)}
                  </td>
                  <td className="max-w-[20rem] px-2 py-1.5 text-[11px]">
                    {d.markets.length ? d.markets.map(m => (
                      <div key={m.market_id} className="truncate" title={`${m.question}\nQuality: ${m.quality ?? '–'}`}>
                        <a href={m.url} target="_blank" rel="noreferrer" className="font-semibold text-foreground hover:text-accent-text">{pct(m.probability)}</a>
                        <span className={`ml-1 ${tone(m.change_7d)}`}>{pp(m.change_7d)} 7d</span>
                        <span className="ml-1 text-muted">{m.question}</span>
                      </div>
                    )) : <span className="text-muted">{d.drivers.length ? 'No approved market for the related drivers' : '–'}</span>}
                  </td>
                  <td className="px-2 py-1.5 text-right">
                    {!readOnly && <button
                      className="text-muted hover:text-red-400"
                      title="Remove from the table (kept in history)"
                      onClick={() => update(
                        d.key,
                        { active: false }
                      )}
                    >✕</button>}
                  </td>
                </tr>
              )
            })}
          </tbody>
          <tfoot>
            <tr>
              <td className="px-2 py-1.5">
                {!readOnly && drafts.length < 12 && (
                  <button className={btn} onClick={() => setDrafts(ds => [...ds, {
                    id: null,
                    slug: null,
                    title: 'New scenario',
                    description: '',
                    direction: 'neutral',
                    exclusive: true,
                    active: true,
                    sort_order: ds.length + 1,
                    note: null,
                    drivers: [],
                    markets: [],
                    key: `new${Date.now()}`,
                    p: '',
                    lo: '',
                    hi: '',
                  }])}>+ Add scenario</button>
                )}
              </td>
              <td className={`px-2 py-1.5 text-right ${label}`}>Sum</td>
              <td className={`px-2 py-1.5 text-right font-semibold tabular-nums ${Math.abs(total - 100) <= 0.05 ? 'text-emerald-400' : 'text-amber'}`}>{total}%</td>
              <td colSpan={6} />
            </tr>
          </tfoot>
        </table>
      </div>

      {problems.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-[11px] text-amber">{problems.map(p => <li key={p}>{p}</li>)}</ul>
      )}
      <div className="mt-3 border-t border-edge/60 pt-3"><SummaryBlock s={summary} reference={reference} /></div>
      {!readOnly && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input
            className={`${input} min-w-[16rem] flex-1`}
            placeholder="Note for this horizon (optional)"
            maxLength={300}
            value={note}
            onChange={e => setNote(e.target.value)}
          />
          <button className={btnActive} disabled={busy || problems.length > 0 || !dirty} onClick={save}>{busy ? 'Saving…' : 'Save'}</button>
          <button
            className={btn}
            disabled={busy || !dirty}
            onClick={() => {
              setDrafts(data.scenarios.map(toDraft))
              setNote(data.horizon_note ?? '')
            }}
          >Reset</button>
          {error && <span className="text-xs text-red-400">{error}</span>}
        </div>
      )}
      {data.revisions.length > 0 && (
        <details className="mt-3 text-[11px] text-muted">
          <summary className="cursor-pointer">Save history ({data.revisions.length})</summary>
          <ul className="mt-1 space-y-0.5 tabular-nums">
            {data.revisions.map(r => (
              <li key={r.id}>{r.saved_at.slice(
                0,
                16
              ).replace(
                'T',
                ' '
              )}Z · weighted {money(r.weighted_price)} · {r.reference_contract ?? '–'} {money(r.reference_price)}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ expectations vs reality
function ManualEditor({ driver, onSaved }: { driver: DriverRow; onSaved: () => void }) {
  const m = driver.expectation.manual
  const [p, setP] = useState(m?.probability_pct == null ? '' : String(m.probability_pct))
  const [h, setH] = useState(m?.horizon_date ?? '')
  const [text, setText] = useState(m?.assumption ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  async function save(clear = false) {
    const prob = clear ? null : parseNumber(p)
    if (prob != null && (Number.isNaN(prob) || prob < 0 || prob > 100)) {
      setError('Probability must be 0–100')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await post(
        'driver_expectation',
        {
          driver_id: driver.id,
          probability_pct: prob,
          horizon_date: clear ? null : h || null,
          assumption: clear ? null : text || null
        }
      )
      onSaved()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="flex flex-wrap items-end gap-2 text-xs">
      <label className="flex flex-col gap-0.5"><span className={label}>Your prob. %</span>
        <input className={`${input} w-16 text-right`} inputMode="decimal" value={p} onChange={e => setP(e.target.value)} placeholder="–" /></label>
      <label className="flex flex-col gap-0.5"><span className={label}>By</span>
        <input type="date" className={input} value={h} onChange={e => setH(e.target.value)} /></label>
      <label className="flex min-w-[14rem] flex-1 flex-col gap-0.5"><span className={label}>Assumption</span>
        <input className={input} value={text} maxLength={500} onChange={e => setText(e.target.value)} placeholder="What you expect and why" /></label>
      <button className={btnActive} disabled={busy} onClick={() => save()}>Save</button>
      {m && <button className={btn} disabled={busy} onClick={() => save(true)}>Clear</button>}
      {error && <span className="text-red-400">{error}</span>}
    </div>
  )
}

function DriverExpRow({ d, onSaved }: { d: DriverRow; onSaved: () => void }) {
  const [open, setOpen] = useState(false)
  const [m] = d.expectation.markets.filter(x => !x.closed && (x.headline_ok ?? x.quality !== 'poor'))
  const resolved = d.expectation.markets.find(x => x.closed)
  const onlyUnused = !m && d.expectation.markets.some(x => !x.closed)
  const ev = d.reality.latest_event
  const move = d.pricing.event_move
  const wnd = m?.window?.wti
  return (
    <>
      <tr className="cursor-pointer border-b border-edge/40 align-top hover:bg-white/[0.03]" {...rowAction(() => setOpen(o => !o), open)}>
        <td className="px-2 py-2 text-subtle">
          <span className="mr-1 text-muted">{open ? '▼' : '▶'}</span>
          {d.name}
          <div className="ml-4 mt-0.5 flex gap-1.5">
            <Badge direction={d.direction} />
            <span className="text-[10px] capitalize text-muted">
              {d.status.replace(
                '_',
                ' '
              )}
            </span>
          </div>
        </td>
        <td className="px-2 py-2">
          {m ? (
            <div title={m.question}>
              <span className="font-semibold tabular-nums text-foreground">{pct(m.probability)}</span>
              <span className={`ml-1.5 tabular-nums ${tone(m.change_30d)}`}>{pp(m.change_30d)} 30d</span>
              <div className="truncate text-[10px] text-muted">{m.question} · {etDay(m.deadline)}</div>
            </div>
          ) : resolved ? <span className="text-subtle">Resolved {resolved.resolved_outcome}</span>
            : onlyUnused ? <span className="text-muted" title="Its approved markets are poor quality or excluded from Scenarios">No usable market</span>
            : <span className="text-muted">No market</span>}
          {d.expectation.manual && (
            <div className="mt-0.5 text-[10px] text-accent-text">You: {d.expectation.manual.probability_pct != null ? `${d.expectation.manual.probability_pct}%` : ''} {d.expectation.manual.assumption ?? ''}</div>
          )}
        </td>
        <td className="px-2 py-2">
          {ev ? (
            <div className="truncate text-subtle" title={ev.summary}>
              <span className="text-muted">{ev.occurred_at.slice(0, 10)}</span> {ev.summary}
            </div>
          ) : <span className="text-muted">No confirmed event (90 d)</span>}
          {d.reality.physical && (
            <div
              className={`truncate text-[10px] ${d.reality.physical.confirmed === false ? 'text-amber' : d.reality.physical.confirmed ? 'text-subtle' : 'text-muted'}`}
              title={d.reality.physical.text}
            >
              {d.reality.physical.text}
            </div>
          )}
        </td>
        <td className="px-2 py-2 tabular-nums">
          {move?.['1d'] ? (
            <div title={`${move.contract}, prior close ${move.base_date}. Price move over the window, not attribution.`}>
              Event <span className={tone(move['1d'].pct, 0.05)}>{signed(move['1d'].pct, 1, '%')}</span>
              {move['3d'] && <> · 3s <span className={tone(move['3d'].pct, 0.05)}>{signed(move['3d'].pct, 1, '%')}</span></>}
            </div>
          ) : null}
          {wnd && <div className="text-[10px] text-muted">WTI <span className={tone(
            wnd.pct,
            0.05
          )}>
            {signed(
              wnd.pct,
              1,
              '%'
            )}
          </span> while odds moved {pp(m?.change_30d)}</div>}
          {!move?.['1d'] && !wnd && <span className="text-muted">–</span>}
        </td>
      </tr>
      {open && (
        <tr className="border-b border-edge/40 bg-white/[0.015]">
          <td colSpan={4} className="px-4 py-3">
            <div className="grid gap-3 md:grid-cols-3">
              {(['expectation', 'reality', 'pricing'] as const).map(dim => (
                <div key={dim}>
                  <div className={label}>{DIM_LABEL[dim]}</div>
                  <ul className="mt-1 space-y-1 text-[11px] text-subtle">
                    {d.evidence.filter(e => e.dimension === dim).map((e, i) => <li key={i}>{e.text}</li>)}
                    {!d.evidence.some(e => e.dimension === dim) && <li className="text-muted">Nothing recorded</li>}
                  </ul>
                </div>
              ))}
            </div>
            <div className="mt-3 border-t border-edge/50 pt-2"><ManualEditor driver={d} onSaved={onSaved} /></div>
          </td>
        </tr>
      )}
    </>
  )
}

function ExpectationsTable({ version, onSaved }: { version: number; onSaved: () => void }) {
  const [showAll, setShowAll] = useState(false)
  const result = useApi(signal => getJson<ExpectationsResponse>(`${API}/expectations`, undefined, signal), [], { refreshKey: version })
  if (result.loading && !result.data) return <div className={card}><LoadingState /></div>
  if (result.error) return <ErrorState message={result.error} />
  const data = result.data
  if (!data) return null
  const withEvidence = data.drivers.filter(d => d.has_evidence)
  const rows = showAll ? data.drivers : withEvidence
  return (
    <div className={card}>
      <h2 className={h2}>Expectations vs reality</h2>
      <p className="mt-1 max-w-3xl text-xs text-muted">
        Three separate dimensions per driver. Whether a development is priced in is left to you: the evidence is
        listed (odds moves, reported events, physical data,
        WTI moves over the same windows), with no priced-in percentage. Click a row for the full evidence and to record your own expectation.
      </p>
      <div className="mt-3 overflow-x-auto">
        <table className="w-full min-w-[760px] table-fixed text-xs">
          <colgroup><col className="w-[22%]" /><col className="w-[26%]" /><col className="w-[32%]" /><col className="w-[20%]" /></colgroup>
          <thead>
            <tr className="border-b border-edge text-left">
              {['Driver', 'Expectation', 'Reality', 'Pricing (WTI)'].map(h => <th key={h} className={`px-2 py-1.5 ${label}`}>{h}</th>)}
            </tr>
          </thead>
          <tbody>{rows.map(d => <DriverExpRow key={d.id} d={d} onSaved={onSaved} />)}</tbody>
        </table>
      </div>
      {withEvidence.length < data.drivers.length && (
        <button className="mt-2 text-[11px] text-muted hover:text-subtle" onClick={() => setShowAll(s => !s)}>
          {showAll ? 'Hide drivers without evidence' : `Show ${data.drivers.length - withEvidence.length} drivers without markets, events or assumptions`}
        </button>
      )}
      <p className="mt-2 text-[10px] text-muted">WTI moves are CL daily closes of one contract over each window (prices through {data.prices_through ?? '–'}); they are moves, not attribution.</p>
    </div>
  )
}

// ------------------------------------------------------------------ chart
function ProbabilityChart() {
  const [market, setMarket] = useState<string | null>(null)
  const [days, setDays] = useState(90)
  const result = useApi(signal => getJson<ChartResponse>(`${API}/scenario_chart?days=${days}${market ? `&market=${market}` : ''}`, undefined, signal), [market, days])
  const data = result.data
  const chart = data?.chart
  const rows = useMemo(() => {
    if (!chart) return []
    const out: { t: number; p?: number; wti?: number; contract?: string }[] = chart.probability.map(x => ({ t: x.t * 1000, p: x.p * 100 }))
    // WTI daily close plotted at 14:30 New York (19:30 UTC in winter; close enough for a daily series).
    for (const w of chart.wti) out.push({ t: Date.parse(`${w.date}T19:30:00Z`), wti: w.close, contract: w.contract })
    return out.sort((a, b) => a.t - b.t)
  }, [chart])
  const rolls = chart?.wti.filter(w => w.roll) ?? []
  return (
    <div className={card}>
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 className={h2}>WTI vs market odds</h2>
          <p className="mt-1 text-xs text-muted">Front-month WTI close against one Polymarket probability, with important Hermes developments numbered.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {data && (
            <select className={`${input} max-w-[22rem]`} value={chart?.market.id ?? ''} onChange={e => setMarket(e.target.value)}>
              {data.markets.map(m => <option
                key={m.id}
                value={m.id}
                className="bg-panel"
              >
                {m.approved ? '★ ' : ''}
                {m.question}
                {m.closed ? ' (resolved)' : ''}
              </option>)}
            </select>
          )}
          {[30, 90, 180].map(n => <button key={n} className={days === n ? btnActive : btn} onClick={() => setDays(n)}>{n}d</button>)}
        </div>
      </div>
      {result.loading && !data ? <LoadingState /> : result.error ? <ErrorState message={result.error} /> : !chart ? (
        <p className="mt-3 text-xs text-muted">No Polymarket market with stored price history yet.</p>
      ) : (
        <>
          <div className="mt-2 h-64">
            <RowsChart
              rows={rows}
              height={'100%'}
              x={{ kind: 'time', value: 't', tick: t => new Date(t).toISOString().slice(5, 10) }}
              formatAxis={{ left: v => `$${v}`, right: v => `${v}%` }}
              domain={{ left: ['auto', 'auto'], right: [0, 100] }}
              yTicks={{ right: [0, 25, 50, 75, 100] }}
              legend={false}
              vertical={[
                ...rolls.map(r => ({
                  at: Date.parse(`${r.date}T19:30:00Z`),
                  color: 'rgb(var(--color-edge))',
                  dash: parseChartDash('1 3'),
                  label: '',
                })),
                ...chart.markers.map(mk => ({
                  at: Date.parse(mk.at),
                  color: DIR_STROKE[mk.direction ?? 'uncertain'],
                  opacity: 0.55,
                  side: 'right',
                  label: String(mk.n),
                })),
              ]}
              series={[
                { id: 'wti', value: 'wti', label: 'wti', color: '#e9c46a', width: 1.6, splitMissing: false },
                { id: 'p', value: 'p', label: 'p', axis: 'right' as const, color: '#4cc9f0', width: 1.4, splitMissing: false },
              ]}
              tooltip={(row, label, entries) => (
                <ChartRowTooltip
                  row={row}
                  label={label}
                  entries={entries}
                  format={(v, name) =>
                    name === 'wti' ? [`$${Number(v).toFixed(2)}`, 'WTI front'] : [`${Number(v).toFixed(1)}%`, 'Probability']
                  }
                  formatLabel={t => new Date(t as number).toISOString().replace('T', ' ').slice(0, 16) + 'Z'}
                />
              )}
            />
          </div>
          <div className="mt-1 flex flex-wrap gap-x-4 text-[10px] text-muted">
            <span><span className="text-[#e9c46a]">━</span> WTI front month (daily close; dotted lines = contract roll)</span>
            <span><span className="text-[#4cc9f0]">━</span> P({chart.market.outcome ?? 'Yes'}) · <a
              className="hover:text-accent-text"
              href={chart.market.url}
              target="_blank"
              rel="noreferrer"
            >
              {chart.market.question}
            </a>{chart.market.closed ? ` · resolved ${chart.market.resolved_outcome ?? '?'}` : ` · by ${etDay(chart.market.deadline)}`}</span>
          </div>
          {chart.markers.length > 0 ? (
            <ol className="mt-2 grid gap-x-4 gap-y-0.5 text-[11px] md:grid-cols-2">
              {chart.markers.map(mk => (
                <li key={mk.n} className="truncate" title={mk.summary}>
                  <span className="font-semibold" style={{ color: DIR_STROKE[mk.direction ?? 'uncertain'] }}>{mk.n}</span>
                  <span className="ml-1.5 text-muted">{mk.at.slice(
                    0,
                    10
                  )} · {mk.driver}{mk.linked ? ' ★' : ''}{mk.physical ? ' · physical' : ''}{mk.corroborated ? ' · corroborated' : ''}</span>
                  <span className="ml-1.5 text-subtle">
                    {mk.source_url ? <a
                      href={mk.source_url}
                      target="_blank"
                      rel="noreferrer"
                      className="hover:text-accent-text"
                    >
                      {mk.summary}
                    </a> : mk.summary}
                  </span>
                </li>
              ))}
            </ol>
          ) : <p className="mt-2 text-[11px] text-muted">No important Hermes developments in this window.</p>}
          {chart.markers_total > chart.markers.length && (
            <p className="mt-1 text-[10px] text-muted">{chart.markers.length} of {chart.markers_total} important developments shown (★ = driver linked to this market first, then physical, corroborated, most reported).</p>
          )}
        </>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ panel
export function ScenariosPanel() {
  const [horizon, setHorizon] = useState<string | null>(null)
  // Separate, because reloaded scenarios replace the unsaved edits in their table.
  const [version, setVersion] = useState(0)
  const [expectations, setExpectations] = useState(0)
  const result = useApi(signal => getJson<ScenariosResponse>(`${API}/scenarios${horizon ? `?horizon=${horizon}` : ''}`, undefined, signal), [horizon], { refreshKey: version, retainOnError: true })
  const data = result.data
  return (
    <div className="space-y-4">
      {result.loading && !data && <LoadingState />}
      {result.error && <ErrorState message={result.error} />}
      {data && (
        <>
          <div className={card}>
            <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
              <h2 className={h2}>Market context</h2>
              <span className="text-[10px] text-muted">Read-only from the dashboard's IBKR, EIA, STEO and PortWatch data · horizon {data.horizon}</span>
            </div>
            <ContextStrip ctx={data.context} />
          </div>
          <ScenarioTable data={data} onHorizon={setHorizon} onSaved={() => setVersion(v => v + 1)} />
        </>
      )}
      <ExpectationsTable version={expectations} onSaved={() => setExpectations(v => v + 1)} />
      <ProbabilityChart />
      <p className="text-[10px] text-muted">
        Analytical tool. Scenario probabilities and ranges are your inputs; market odds and prices are observations.
        Nothing here is a forecast or a trading recommendation.
      </p>
    </div>
  )
}

