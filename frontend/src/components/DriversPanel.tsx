import { Fragment, useState } from 'react'
import { useApi } from '../hooks/useApi'
import { ErrorState, LoadingState } from './LoadingState'
import { fetchJson } from '../lib/http.ts'
import { rowAction } from '../lib/rowAction'
import { type Reading, share } from '../lib/numbers.ts'

// Market Intelligence -> Drivers. Registry drivers with Hermes news developments (python -m market_intelligence.hermes),
// Polymarket catalysts from approved mappings, and WTI moves read from the existing IBKR CL daily bars.
// Market probabilities are shown per contract only; a driver without a mapped market shows none.
// The row summary (market_intelligence/driver_summary.py) keeps observed evidence and manual assessments apart; the
// observed status never uses WTI moves, and "priced in" stays unknown unless a person entered it.

type Direction = 'bullish' | 'bearish' | 'mixed' | 'uncertain'
type DriverStatus = 'expected' | 'developing' | 'partially_realized' | 'realized' | 'failed' | 'reversed' | 'unknown'

interface WtiWindow { date: string; close: number; change: number; pct: number }
interface WtiMove { contract: string; base_date: string; base_close: number; session: string; '1d': WtiWindow | null; '3d': WtiWindow | null }
interface Evidence {
  id: number; summary: string; source_url: string | null; source_name: string | null; occurred_at: string
  last_reported_at: string | null; report_count: number | null; verification: string | null; physical: number | null
  physical_claimed?: number | null
  direction: Direction | null; event_type: string | null; origin: string | null; important: boolean; wti: WtiMove | null
}
interface Report { event_id: string; published_at: string; source_name: string | null; source_type: string | null; source_url: string | null; novelty: string }
interface TimelineItem extends Evidence { reports: Report[] }
interface MarketSnap {
  market_id: string; question: string; item: string | null; deadline: string | null; closed: boolean; resolved_outcome: string | null
  probability: number | null; probability_basis: string | null; change_1d: number | null; change_7d: number | null
  history_points: number; quality: string | null; quality_flags: string[]; rules: string; url: string
}
interface Catalyst {
  id: number;
  description: string;
  deadline: string | null;
  probability_pct: number | null;
  origin: string | null;
  market: MarketSnap | null
}
interface SummaryExpectation {
  market_id: string; question: string; url: string | null; probability: number; deadline: string | null
  change_7d: number | null; change_30d: number | null; quality: string | null; other_open: number
}
interface Physical { kind: string; text: string; short: string; warnings: string[]; confirmed: boolean | null; as_of: string | null }
interface ManualAssessment {
  status?: DriverStatus; expectation?: string; priced_in?: string; priced_in_note?: string; note?: string
  estimate?: { probability_pct: number | null; horizon_date: string | null; assumption: string | null; source: string; updated_at: string }
}
interface DriverSummary {
  expectation: SummaryExpectation | null
  contextual_markets?: number
  reality: {
    event: {
      id: number;
      summary: string;
      date: string | null;
      direction: Direction | null;
      origin: string | null;
      against: boolean;
      physical?: boolean;
      physical_claimed?: boolean
    } | null;
    physical: Physical | null
  }
  status: DriverStatus;
  status_basis: string;
  priced_in: string;
  priced_in_source: 'manual' | null
  manual: ManualAssessment | null;
  as_of: string | null;
  dates: { event: string | null; physical: string | null; expectation: string | null }
}
interface Driver {
  id: number; name: string; category: string; direction: Direction; status: DriverStatus; expectation: string; priced_in: string
  priced_in_note: string | null; latest_evidence: string | null; updated_at: string
  development_count: number; report_count: number; latest: Evidence | null; catalysts: Catalyst[]; markets: MarketSnap[]
  summary: DriverSummary
}
interface DriverDetail extends Driver { timeline: TimelineItem[]; timeline_truncated: boolean; prices_through: string | null }
interface HermesStatus {
  last_run_at: string | null;
  last_success_at: string | null;
  records: number;
  linked: number;
  latest_published: string | null;
  rejected_files: number
}
interface DriversResponse { drivers: Driver[]; count: number; prices_through: string | null; review_open: number; hermes: HermesStatus | null }
interface ReviewGroup {
  kind: string; item_key: string; status: string; events: number; latest_at: string; first_at: string; proposed_drivers: string[]
  examples: { event_id: string; published_at: string; summary: string; source_name: string | null; source_url: string | null }[]
}
interface ReviewResponse { groups: ReviewGroup[]; rejects: { file_name: string; errors: string[]; last_seen: string }[] }

const btn = 'rounded border border-edge px-2.5 py-1 text-xs text-foreground hover:bg-hover'
const btnActive = 'rounded border border-accent/60 bg-accent/10 px-2.5 py-1 text-xs font-medium text-accent-text'
const label = 'text-[10px] font-semibold uppercase tracking-widest text-muted'

const DIRECTION_CLASS: Record<Direction, string> = {
  bullish: 'border-emerald-700/50 bg-emerald-900/30 text-emerald-400',
  bearish: 'border-red-700/50 bg-red-900/30 text-red-400',
  mixed: 'border-amber/40 bg-amber/10 text-amber',
  uncertain: 'border-edge text-muted',
}
const DOT_CLASS: Record<Direction, string> = { bullish: 'bg-emerald-400', bearish: 'bg-red-400', mixed: 'bg-amber', uncertain: 'bg-line' }
const STATUS_LABEL: Record<DriverStatus, string> = {
  expected: 'Expected', developing: 'Developing', partially_realized: 'Partly realized', realized: 'Realized', failed: 'Failed', reversed: 'Reversed',
  unknown: 'Unknown',
}
const STATUS_CLASS: Record<DriverStatus, string> = {
  expected: 'text-muted', developing: 'text-cyan', partially_realized: 'text-amber',
  realized: 'text-emerald-400', failed: 'text-muted line-through', reversed: 'text-red-400', unknown: 'text-muted',
}

const pct = (value: Reading) => share(value, 0, '–')
const pp = (d: number | null | undefined) => (d == null ? '–' : `${d > 0 ? '+' : ''}${(d * 100).toFixed(1)}`)
const changeClass = (d: number | null | undefined, eps = 0.005) => (d == null || Math.abs(d) < eps ? 'text-muted' : d > 0 ? 'text-emerald-400' : 'text-red-400')
const day = (iso: string | null | undefined) => (iso ? iso.slice(0, 10) : '–')
const stamp = (iso: string | null | undefined) => (iso ? `${iso.slice(0, 10)} ${iso.slice(11, 16)}Z` : '–')
// Polymarket deadlines are UTC instants at the end of an ET day ("by November 30" = 2026-12-01T04:59Z).
const deadlineDay = (iso: string | null | undefined) => {
  if (!iso) return '–'
  if (iso.length <= 10) return iso
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10) : d.toLocaleDateString('en-CA', { timeZone: 'America/New_York' })
}
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

async function getJson<T>(url: string, init?: RequestInit, signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(url, { signal, ...init, failure: status => `Request failed (${status})` })
}

function DirectionBadge({ direction }: { direction: Direction }) {
  return <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${DIRECTION_CLASS[direction]}`}>{direction}</span>
}

function WtiChange({ move, window = '1d' }: { move: WtiMove | null; window?: '1d' | '3d' }) {
  if (!move) return null
  const w = move[window]
  const title = w
    ? `${move.contract}: ${move.base_date} close ${move.base_close.toFixed(2)} → ${w.date} close ${w.close.toFixed(2)}. Price move over the window, not attribution.`
    : `${move.contract}: session ${move.session} not settled yet (last close ${move.base_date})`
  return (
    <span title={title} className={`whitespace-nowrap tabular-nums ${w ? changeClass(w.pct, 0.05) : 'text-muted'}`}>
      WTI {window} {w ? `${w.pct > 0 ? '+' : ''}${w.pct.toFixed(1)}%` : 'pending'}
    </span>
  )
}

function Sources({ ev }: { ev: Evidence }) {
  const n = ev.report_count ?? 1
  return (
    <span className="text-muted">
      {ev.source_name ?? 'source'}
      {n > 1 && <> · {n} reports</>}
      {ev.verification === 'corroborated' && <> · corroborated</>}
      {ev.physical ? <> · physical supply effect confirmed</> : null}
      {!ev.physical && ev.physical_claimed ? <span title="One unverified source claims a physical supply effect; a reported event, not a confirmed supply loss"> · supply effect claimed, unconfirmed</span> : null}
    </span>
  )
}

// ------------------------------------------------------------------ driver row
function ExpectationCell({ s }: { s: DriverSummary }) {
  const e = s.expectation
  const est = s.manual?.estimate
  return (
    <>
      {e ? (
        <div className="whitespace-nowrap tabular-nums" title={`${e.question}${e.quality ? `\nQuality: ${e.quality}` : ''}`}>
          <span className="font-semibold text-foreground">{pct(e.probability)}</span>
          <span className="text-muted"> · by {deadlineDay(e.deadline)}</span>
          {e.other_open > 0 && <span className="text-[10px] text-muted"> · +{e.other_open}</span>}
        </div>
      ) : s.contextual_markets ? (
        <span
          className="text-muted"
          title="Its approved markets are poor quality or excluded from Scenarios: shown on Polymarket for context, never a primary probability"
        >
          No primary market · {s.contextual_markets} contextual
        </span>
      ) : <span className="text-muted">No market</span>}
      {est && (est.probability_pct != null || est.horizon_date) && (
        <div
          className="whitespace-nowrap text-[10px] text-muted"
          title={`Manual ${est.source} estimate, not a market price${est.assumption ? `: ${est.assumption}` : ''}`}
        >
          Manual: {est.probability_pct != null ? `${est.probability_pct}%` : '–'}{est.horizon_date ? ` by ${est.horizon_date}` : ''}
        </div>
      )}
    </>
  )
}

function TrendCell({ e }: { e: SummaryExpectation | null }) {
  if (!e) return <span className="text-muted">–</span>
  return (
    <span className="whitespace-nowrap tabular-nums" title="Percentage-point change of the primary market over 7 and 30 days, from stored price history">
      <span className={changeClass(e.change_7d)}>{pp(e.change_7d)}</span>
      <span className="text-muted"> / </span>
      <span className={changeClass(e.change_30d)}>{pp(e.change_30d)}</span>
    </span>
  )
}

function RealityCell({ s }: { s: DriverSummary }) {
  const ev = s.reality.event
  const ph = s.reality.physical
  if (!ev && !ph) return <span className="text-muted">No development or physical series</span>
  return (
    <>
      {ev && (
        <div className="truncate text-subtle" title={ev.summary}>
          {ev.direction && <span className={`mr-1.5 inline-block h-1.5 w-1.5 rounded-full align-middle ${DOT_CLASS[ev.direction]}`} />}
          {ev.against && <span className="mr-1 text-[10px] uppercase text-muted" title="This development runs against the driver's direction">against ·</span>}
          {ev.origin === 'manual' && <span className="mr-1 text-[10px] uppercase text-muted">manual ·</span>}
          {!ev.physical && ev.physical_claimed && <span
            className="mr-1 text-[10px] uppercase text-muted"
            title="Reported event: a single unverified source claims a supply effect; not a confirmed supply loss"
          >reported, unconfirmed ·</span>}
          {ev.summary}
        </div>
      )}
      {ph && (
        <div className="truncate text-[10px] text-muted" title={[ph.text, ...ph.warnings].join('\n\n')}>
          {ph.warnings.length > 0 && <span className="mr-1 text-amber">⚠</span>}
          {ph.short}
        </div>
      )}
    </>
  )
}

function DriverRow({ driver }: { driver: Driver }) {
  const [open, setOpen] = useState(false)
  const s = driver.summary
  const manualStatus = s.manual?.status
  const d = s.dates
  const asOfTitle = [
    d.event && `Latest development ${d.event}`,
    d.physical && `Physical data ${d.physical}`,
    d.expectation && `Market history ${d.expectation}`
  ].filter(Boolean).join('\n')
  return (
    <>
      <tr className="cursor-pointer border-b border-edge/50 align-top transition-colors hover:bg-white/[0.03]" {...rowAction(() => setOpen(o => !o), open)}>
        <td className="px-3 py-2 text-xs text-subtle">
          <span className="mr-1.5 text-muted">{open ? '▼' : '▶'}</span>{driver.name}
          <div className="ml-4 text-[10px] capitalize text-muted">{driver.category}</div>
        </td>
        <td className="px-3 py-2"><DirectionBadge direction={driver.direction} /></td>
        <td className="px-3 py-2 text-xs"><ExpectationCell s={s} /></td>
        <td className="hidden px-3 py-2 text-xs lg:table-cell"><TrendCell e={s.expectation} /></td>
        <td className="hidden max-w-[26rem] px-3 py-2 text-xs md:table-cell"><RealityCell s={s} /></td>
        <td className="px-3 py-2 text-xs">
          <span className={STATUS_CLASS[s.status]} title={`Observed: ${s.status_basis}`}>{STATUS_LABEL[s.status]}</span>
          {manualStatus && <div className="whitespace-nowrap text-[10px] text-muted" title="Entered manually">Manual: {STATUS_LABEL[manualStatus]}</div>}
        </td>
        <td className="hidden whitespace-nowrap px-3 py-2 text-xs tabular-nums text-muted sm:table-cell" title={asOfTitle}>{day(s.as_of)}</td>
      </tr>
      {open && (
        <tr className="border-b border-edge/50 bg-white/[0.015]">
          <td colSpan={7} className="px-4 py-3"><DriverDetails driver={driver} /></td>
        </tr>
      )}
    </>
  )
}

// ------------------------------------------------------------------ details (lazy)
function DriverDetails({ driver }: { driver: Driver }) {
  const result = useApi(signal => getJson<{ driver: DriverDetail }>(`/api/market-intelligence/driver?id=${driver.id}`, undefined, signal), [driver.id])
  if (result.loading) return <LoadingState />
  if (result.error) return <ErrorState message={result.error} />
  const d = result.data!.driver
  const s = driver.summary
  const ph = s.reality.physical
  const m = s.manual
  return (
    <div className="space-y-3">
      <div className="space-y-1 text-xs">
        <div><span className={label}>Observed status</span> <span className={STATUS_CLASS[s.status]}>
          {STATUS_LABEL[s.status]}
        </span> <span className="text-muted">· {s.status_basis}</span></div>
        {ph && (
          <div>
            <span className={label}>Physical</span> <span className="text-subtle">{ph.text}</span>
            {ph.warnings.map(w => <div key={w} className="text-[11px] text-amber">⚠ {w}</div>)}
          </div>
        )}
        <div>
          <span className={label}>Manual assessment</span>{' '}
          {m ? (
            <span className="text-subtle">
              {[
                m.status && `status ${STATUS_LABEL[m.status]}`,
                m.expectation && `expectation ${m.expectation}`,
                m.estimate && `estimate ${m.estimate.probability_pct != null ? `${m.estimate.probability_pct}%` : '–'}${m.estimate.horizon_date ? ` by ${m.estimate.horizon_date}` : ''}${m.estimate.assumption ? ` (${m.estimate.assumption})` : ''}`,
                m.note && `note: ${m.note}`
              ].filter(Boolean).join(' · ') || 'priced-in only'}
            </span>
          ) : <span className="text-muted">None entered</span>}
        </div>
        <div>
          <span className={label}>Priced in</span> <span className="text-subtle">{cap(s.priced_in)}</span>
          <span className="text-muted">{s.priced_in_source === 'manual'
            ? <> (manual{m?.priced_in_note ? `: ${m.priced_in_note}` : ''})</>
            : ' · not inferred from WTI moves; needs a manual assessment'}</span>
        </div>
      </div>
      <CatalystTable catalysts={d.catalysts} />
      <Timeline items={d.timeline} truncated={d.timeline_truncated} pricesThrough={d.prices_through} />
    </div>
  )
}

function CatalystTable({ catalysts }: { catalysts: Catalyst[] }) {
  return (
    <div>
      <div className={label}>Catalysts ({catalysts.length})</div>
      {catalysts.length === 0 ? (
        <p className="mt-0.5 text-xs text-muted">None. Approve a Polymarket mapping to link a contract here.</p>
      ) : (
        <table className="mt-1 w-full text-left text-xs">
          <thead>
            <tr className="text-[10px] uppercase tracking-wide text-muted">
              <th className="py-1 pr-3 font-medium">Catalyst</th>
              <th className="py-1 pr-3 font-medium">Deadline</th>
              <th className="py-1 pr-3 text-right font-medium">Market</th>
              <th className="py-1 pr-3 text-right font-medium" title="Percentage-point change over 24 hours, from stored price history">24h</th>
              <th className="py-1 pr-3 text-right font-medium" title="Percentage-point change over 7 days, from stored price history">7d</th>
              <th className="hidden py-1 font-medium sm:table-cell">Quality</th>
            </tr>
          </thead>
          <tbody>
            {catalysts.map(c => {
              const m = c.market
              return (
                <tr key={c.id} className="border-t border-edge/40 align-top">
                  <td className="py-1 pr-3 text-subtle">
                    {m ? <a
                      href={m.url}
                      target="_blank"
                      rel="noreferrer"
                      className="hover:text-accent-text"
                      onClick={e => e.stopPropagation()}
                    >
                      {c.description}
                    </a> : c.description}
                    {m?.rules && <div className="line-clamp-2 text-[10px] text-muted" title={m.rules}>{m.rules}</div>}
                  </td>
                  <td className="whitespace-nowrap py-1 pr-3 tabular-nums text-muted">{deadlineDay(m?.deadline ?? c.deadline)}</td>
                  <td className="whitespace-nowrap py-1 pr-3 text-right tabular-nums">
                    {m ? (m.closed ? <span className="text-muted">Resolved {m.resolved_outcome ?? '?'}</span>
                      : <span className="font-semibold text-foreground">{pct(m.probability)}</span>)
                      : c.probability_pct != null ? <span className="text-muted" title="Manual estimate, not a market price">{c.probability_pct}% est.</span>
                      : <span className="text-muted">No market</span>}
                  </td>
                  <td className={`py-1 pr-3 text-right tabular-nums ${changeClass(m?.change_1d)}`}>{m && !m.closed ? pp(m.change_1d) : ''}</td>
                  <td className={`py-1 pr-3 text-right tabular-nums ${changeClass(m?.change_7d)}`}>{m && !m.closed ? pp(m.change_7d) : ''}</td>
                  <td className="hidden py-1 text-muted sm:table-cell" title={m?.quality_flags.join(', ')}>{m?.quality ?? ''}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </div>
  )
}

const TIMELINE_SHOWN = 12

function Timeline({ items, truncated, pricesThrough }: { items: TimelineItem[]; truncated: boolean; pricesThrough: string | null }) {
  const [openId, setOpenId] = useState<number | null>(null)
  const [all, setAll] = useState(false)
  const shown = all ? items : items.slice(-TIMELINE_SHOWN)
  return (
    <div>
      <div className={label}>
        Timeline ({items.length}{truncated ? ', latest only' : ''})
        <span className="ml-2 normal-case tracking-normal" title="CL front contract, same contract both ends; prior session close to the event session close">
          WTI from IBKR CL daily bars{pricesThrough ? ` through ${pricesThrough}` : ' (unavailable)'}; shown for corroborated or repeated developments
        </span>
      </div>
      {items.length > shown.length && (
        <button className="mt-1 text-[11px] text-accent-text hover:underline" onClick={() => setAll(true)}>
          Show {items.length - shown.length} earlier
        </button>
      )}
      {items.length === 0 ? <p className="mt-0.5 text-xs text-muted">No developments linked yet.</p> : (
        <ol className="mt-1 border-l border-edge/60 pl-3">
          {shown.map(t => (
            <Fragment key={t.id}>
              <li className="relative py-1 text-xs">
                <span className={`absolute -left-[17px] top-[9px] h-2 w-2 rounded-full ${t.direction ? DOT_CLASS[t.direction] : 'bg-muted'}`} />
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <span className="tabular-nums text-muted">{stamp(t.occurred_at)}</span>
                  {t.source_url
                    ? <a href={t.source_url} target="_blank" rel="noreferrer" className="text-subtle hover:text-accent-text">{t.summary.slice(0, 220)}</a>
                    : <span className="text-subtle">{t.summary.slice(0, 220)}</span>}
                </div>
                <div className="flex flex-wrap gap-x-2 text-[10px]">
                  {t.direction && <span className="capitalize text-muted">{t.direction}</span>}
                  <Sources ev={t} />
                  {t.reports.length > 1 && (
                    <button className="text-accent-text hover:underline" onClick={() => setOpenId(openId === t.id ? null : t.id)}>
                      {openId === t.id ? 'hide reports' : 'reports'}
                    </button>
                  )}
                  <WtiChange move={t.wti} />
                  <WtiChange move={t.wti} window="3d" />
                </div>
                {openId === t.id && (
                  <ul className="mt-0.5 space-y-0.5 text-[10px] text-muted">
                    {t.reports.map(r => (
                      <li key={r.event_id}>
                        {stamp(r.published_at)} · {r.source_url ? <a
                          href={r.source_url}
                          target="_blank"
                          rel="noreferrer"
                          className="hover:text-accent-text"
                        >
                          {r.source_name ?? r.source_url}
                        </a> : r.source_name}
                        {r.novelty !== 'new' && <> · {r.novelty}</>}
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            </Fragment>
          ))}
        </ol>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ review queue
function ReviewQueue({ count, onChanged }: { count: number; onChanged: () => void }) {
  const [open, setOpen] = useState(false)
  const [version, setVersion] = useState(0)
  const [busy, setBusy] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const result = useApi(signal => (open ? getJson<ReviewResponse>('/api/market-intelligence/review', undefined, signal) : Promise.resolve(null)), [open], { refreshKey: version })

  async function dismiss(g: ReviewGroup) {
    setBusy(g.item_key)
    setActionError(null)
    try {
      await getJson('/api/market-intelligence/review_decision', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: g.kind, key: g.item_key, decision: 'dismiss' }),
      })
      setVersion(v => v + 1)
      onChanged()
    } catch (e) {
      setActionError(e instanceof Error ? e.message : 'Could not save decision')
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="rounded-xl border border-edge">
      <button className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs text-subtle hover:bg-white/[0.03]" onClick={() => setOpen(o => !o)}>
        <span className="text-muted">{open ? '▼' : '▶'}</span>
        Review queue <span className="text-muted">({count} open group{count !== 1 ? 's' : ''}: Hermes news no driver matched)</span>
      </button>
      {open && (
        <div className="border-t border-edge/60 px-3 py-2">
          {actionError && <p className="mb-1 text-xs text-red-400">{actionError}</p>}
          {result.loading ? <LoadingState /> : result.error ? <ErrorState message={result.error} /> : (
            <>
              {(result.data?.groups.length ?? 0) === 0 && <p className="text-xs text-muted">Nothing to review.</p>}
              <ul className="divide-y divide-edge/40">
                {result.data?.groups.map(g => (
                  <li key={`${g.kind}|${g.item_key}`} className="flex gap-3 py-1.5 text-xs">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap gap-x-2">
                        <span className="font-mono text-[11px] text-subtle">{g.item_key}</span>
                        <span className="text-muted">{g.events} event{g.events !== 1 ? 's' : ''} · latest {day(g.latest_at)}</span>
                      </div>
                      {g.proposed_drivers.length > 0 && (
                        <div className="text-[10px] text-muted">Hermes proposed: {g.proposed_drivers.join(', ')}</div>
                      )}
                      <div className="truncate text-[11px] text-muted" title={g.examples[0]?.summary}>{g.examples[0]?.summary}</div>
                    </div>
                    <button className={btn} disabled={busy === g.item_key} onClick={() => dismiss(g)}>Dismiss</button>
                  </li>
                ))}
              </ul>
              {(result.data?.rejects.length ?? 0) > 0 && (
                <details className="mt-2 text-[11px] text-muted">
                  <summary className="cursor-pointer">{result.data!.rejects.length} invalid Hermes file(s), not imported</summary>
                  <ul className="mt-1 space-y-0.5">
                    {result.data!.rejects.map(r => <li key={r.file_name + r.last_seen}><span className="font-mono">
                      {r.file_name}
                    </span>: {r.errors.join('; ')}</li>)}
                  </ul>
                </details>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ panel
type DirectionFilter = Direction | 'all'
const FILTERS: DirectionFilter[] = ['all', 'bullish', 'bearish', 'mixed', 'uncertain']

export function DriversPanel() {
  const [filter, setFilter] = useState<DirectionFilter>('all')
  const [version, setVersion] = useState(0)
  const qs = filter !== 'all' ? `?direction=${filter}` : ''
  const result = useApi(signal => getJson<DriversResponse>(`/api/market-intelligence/drivers${qs}`, undefined, signal), [filter], { refreshKey: version })
  if (result.loading && !result.data) return <LoadingState />
  if (result.error) return <ErrorState message={result.error} />
  const data = result.data!
  const h = data.hermes

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        {FILTERS.map(f => (
          <button key={f} className={filter === f ? btnActive : btn} onClick={() => setFilter(f)}>{cap(f)}</button>
        ))}
        <span className="ml-auto text-[11px] text-muted">
          {h && h.records > 0
            ? <>Hermes: {h.records} reports, {h.linked} linked · latest {day(h.latest_published)}</>
            : <>No Hermes reports imported yet</>}
          {' · '}last successful import {stamp(h?.last_success_at)}
          {data.prices_through && <> · WTI through {data.prices_through}</>}
        </span>
      </div>

      <div className="overflow-x-auto rounded-xl border border-edge">
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-edge bg-white/[0.02] text-[10px] font-semibold uppercase tracking-widest text-muted">
              <th className="px-3 py-2">Driver</th>
              <th className="px-3 py-2">Direction</th>
              <th
                className="px-3 py-2"
                title="Primary approved Polymarket contract (open, not poor quality, nearest deadline): probability · deadline. Manual estimates are labelled."
              >Expectation</th>
              <th className="hidden px-3 py-2 lg:table-cell" title="Primary market probability change, percentage points">7d / 30d</th>
              <th className="hidden px-3 py-2 md:table-cell" title="Latest meaningful development (Hermes) and the driver's physical data">Reality</th>
              <th
                className="px-3 py-2"
                title="Observed from market resolution, developments in the driver's direction and physical data; never from WTI moves"
              >Status</th>
              <th className="hidden px-3 py-2 sm:table-cell" title="Newest development or physical observation date">As of</th>
            </tr>
          </thead>
          <tbody>
            {data.drivers.length === 0
              ? <tr><td colSpan={7} className="px-4 py-6 text-center text-sm text-muted">No drivers match the selected filter.</td></tr>
              : data.drivers.map(d => <DriverRow key={d.id} driver={d} />)}
          </tbody>
        </table>
      </div>

      {(data.review_open > 0 || (h?.rejected_files ?? 0) > 0) && (
        <ReviewQueue count={data.review_open} onChanged={() => setVersion(v => v + 1)} />
      )}
    </div>
  )
}
