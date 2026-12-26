import { Fragment, useState } from 'react'
import { RowsChart, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { useApi } from '../hooks/useApi'
import { ErrorState, LoadingState } from './LoadingState'
import { fetchJson } from '../lib/http.ts'
import { rowAction } from '../lib/rowAction'
import { type Reading, share } from '../lib/numbers.ts'

// Market Intelligence -> Polymarket. Data: python -m backend.analytics.market_intelligence.polymarket (isolated DB).
// Prices are trader-implied odds, shown per market. Markets in a group are never combined.

type Quality = 'good' | 'fair' | 'poor' | 'resolved'
type GroupKind = 'single' | 'deadline_ladder' | 'date_series' | 'exclusive' | 'thresholds'

interface Mapping {
  id: number;
  driver_id: number;
  driver: string | null;
  source: 'rules' | 'ai';
  status: 'suggested' | 'approved' | 'rejected';
  suggested_catalyst: string | null;
  scenario_reference: boolean
}
interface Classification {
  oil_relevance: string;
  mechanism: string | null;
  direction_if_yes: string | null;
  suggested_driver: string | null;
  suggested_catalyst: string | null;
  ambiguity: string | null;
  model: string;
  created_at: string
}
interface Market {
  id: string; event_id: string; question: string; item: string | null; outcome: string | null; deadline: string | null
  closed: boolean; resolved_outcome: string | null; probability: number | null; probability_basis: 'midpoint' | 'last_trade' | 'final' | null
  bid: number | null; ask: number | null; spread: number | null; quote_at: string | null; depth_usd: number | null
  volume: number | null; volume_24h: number | null; liquidity: number | null
  quality: Quality | null; quality_flags: string[]; category: string; relevance: number; url: string
  change_1d?: number | null; change_7d?: number | null; change_30d?: number | null; history_points: number
  mappings: Mapping[]; ai: Classification | null
}
interface Group { key: string; label: string; category: string; kind: GroupKind; volume: number; markets: Market[]; notes: string[] }
interface Coverage {
  markets: number; active: number; resolved: number; events: number; good: number; fair: number; poor: number
  history_tokens: number; history_points: number; history_from: number | null; history_to: number | null
  mappings: Record<string, number>; classified: number
}
interface Run {
  id: number;
  started_at: string;
  finished_at: string | null;
  status: string;
  requests: number;
  events_seen: number;
  markets_relevant: number;
  quotes: number;
  history_points: number;
  errors: string[]
}
type View = 'approved' | 'all' | 'review'
interface Counts { approved: number; all: number; review: number }
interface Overview {
  view: 'all' | 'review';
  groups: Group[];
  group_count: number;
  market_count: number;
  categories: {
    id: string;
    label: string
  }[];
  coverage: Coverage;
  last_run: Run | null;
  last_success_at: string | null;
  counts: Counts
}
interface Watchlist {
  view: 'approved';
  drivers: {
    driver_id: number;
    driver: string;
    markets: Market[]
  }[];
  market_count: number;
  coverage: Coverage;
  last_run: Run | null;
  last_success_at: string | null;
  counts: Counts
}
interface MarketDetail extends Market {
  rules: string; resolution_source: string | null; outcomes: string[]; token_ids: string[]; condition_id: string | null
  resolution_status: string | null; relevance_terms: string[]; history: [number, number][]
  event: { id: string; title: string; url: string; neg_risk: boolean; tags: string[]; discovered_via: string[] }
}

const btn = 'rounded border border-edge px-2.5 py-1 text-xs text-foreground hover:bg-hover'
const btnActive = 'rounded border border-accent/60 bg-accent/10 px-2.5 py-1 text-xs font-medium text-accent-text'
const chip = 'rounded border border-edge px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-muted'
const label = 'text-[10px] font-semibold uppercase tracking-widest text-muted'

const KIND_LABEL: Record<GroupKind, string> = {
  single: 'Single market', deadline_ladder: 'Deadline ladder', date_series: 'Date series', exclusive: 'Exclusive outcomes', thresholds: 'Thresholds',
}
const KIND_HELP: Record<GroupKind, string> = {
  single: '',
  deadline_ladder: 'Same event, different deadlines. Each price is "by this date"; later deadlines should price at least as high.',
  date_series: 'Same question for different dates ("on" / "through" a date). No ordering is implied between dates.',
  exclusive: 'Mutually exclusive buckets of one event. Prices are shown individually, not summed.',
  thresholds: 'Same question at different levels. Each price is independent.',
}
const QUALITY_CLASS: Record<Quality, string> = {
  good: 'border-emerald-700/50 bg-emerald-900/30 text-emerald-400',
  fair: 'border-amber/40 bg-amber/10 text-amber',
  poor: 'border-red-700/50 bg-red-900/30 text-red-400',
  resolved: 'border-edge text-muted',
}
const FLAG_LABEL: Record<string, string> = {
  stale: 'stale', illiquid: 'illiquid', wide_spread: 'wide spread', no_book: 'no order book', disputed: 'resolution disputed',
  past_deadline: 'past deadline', low_volume: 'low volume', ambiguous: 'ambiguous rules', tail_price: 'tail price', resolved: 'resolved',
}

const pct = (value: Reading, digits = 0) => share(value, digits, '–')
const pp = (d: number | null | undefined) => (d == null ? '–' : `${d > 0 ? '+' : ''}${(d * 100).toFixed(1)}`)
const usd = (v: number | null | undefined) => (v == null ? '–' : v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `$${(v / 1e3).toFixed(0)}k` : `$${v.toFixed(0)}`)
const day = (iso: string | null) => (iso ? iso.slice(0, 10) : '–')
const changeClass = (d: number | null | undefined) => (d == null || Math.abs(d) < 0.005 ? 'text-muted' : d > 0 ? 'text-emerald-400' : 'text-red-400')

async function getJson<T>(url: string, init?: RequestInit, signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(url, { signal, ...init, failure: status => `Request failed (${status})` })
}

// ------------------------------------------------------------------ panel
const VIEWS: { id: View; label: string; help: string }[] = [
  { id: 'approved', label: 'Approved', help: 'The approved watchlist: markets linked to a driver by an explicit approval.' },
  { id: 'all', label: 'All', help: 'Every active oil-relevant market found by discovery.' },
  { id: 'review', label: 'To review', help: 'Active markets with a suggested driver mapping waiting for approve / reject.' },
]

export function PolymarketPanel() {
  const [view, setView] = useState<View>('approved')
  const [category, setCategory] = useState('')
  const [quality, setQuality] = useState('')
  const [includeResolved, setIncludeResolved] = useState(false)
  const [reload, setReload] = useState(0)
  const qs = new URLSearchParams({ view })
  if (view !== 'approved') {
    if (category) qs.set('category', category)
    if (quality) qs.set('quality', quality)
    if (includeResolved) qs.set('all', '1')
  }
  const result = useApi(signal => getJson<Overview | Watchlist>(`/api/market-intelligence/polymarket?${qs}`, undefined, signal), [qs.toString()], { refreshKey: reload })
  const data = result.data
  const overview = data && data.view !== 'approved' && view !== 'approved' ? data : null
  const watch = data && data.view === 'approved' && view === 'approved' ? data : null
  const onChanged = () => setReload(r => r + 1)

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-edge bg-panel p-4">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">Polymarket</h2>
        <p className="mt-1 text-xs text-muted">
          Trader-implied odds for oil-relevant events. A price is not a real-world probability: check the quality flags
          (stale, illiquid, wide spread, ambiguous rules) before using one. Markets in a group are listed side by side and never combined.
        </p>
        {data && <CoverageStrip coverage={data.coverage} run={data.last_run} lastSuccess={data.last_success_at} />}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="inline-flex overflow-hidden rounded border border-edge" role="tablist">
          {VIEWS.map(v => (
            <button
              key={v.id}
              role="tab"
              aria-selected={view === v.id}
              title={v.help}
              onClick={() => setView(v.id)}
              className={`border-r border-edge px-3 py-1 text-xs last:border-r-0 ${view === v.id ? 'bg-accent/10 font-medium text-accent-text' : 'text-foreground hover:bg-hover'}`}
            >
              {v.label}{data?.counts && <span className="ml-1.5 tabular-nums text-muted">{data.counts[v.id]}</span>}
            </button>
          ))}
        </div>
        <span className="text-[11px] text-muted">{VIEWS.find(v => v.id === view)!.help}</span>
      </div>

      {view !== 'approved' && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <button className={category === '' ? btnActive : btn} onClick={() => setCategory('')}>All categories</button>
            {(overview?.categories ?? []).map(c => (
              <button key={c.id} className={category === c.id ? btnActive : btn} onClick={() => setCategory(c.id)}>{c.label}</button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-muted">
            <label className="flex items-center gap-1.5">
              Quality
              <select
                className="rounded border border-edge bg-panel px-1.5 py-1 text-xs text-foreground"
                value={quality}
                onChange={e => setQuality(e.target.value)}
              >
                <option value="">Any</option><option value="good">Good</option><option value="fair">Fair</option><option value="poor">Poor</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={includeResolved} onChange={e => setIncludeResolved(e.target.checked)} />
              Include recently resolved
            </label>
            {overview && <span className="ml-auto text-[11px]">{overview.market_count} markets in {overview.group_count} groups</span>}
          </div>
        </>
      )}

      {result.loading && <LoadingState />}
      {result.error && <ErrorState message={result.error} />}
      {watch && <WatchlistTable data={watch} onChanged={onChanged} />}
      {overview && overview.groups.length === 0 && (
        <p className="rounded-xl border border-edge p-6 text-center text-sm text-muted">
          {overview.coverage.markets === 0 ? 'No markets collected yet. Run python -m backend.analytics.market_intelligence.polymarket.'
            : view === 'review' ? 'Nothing to review for these filters.' : 'No markets match these filters.'}
        </p>
      )}
      {overview?.groups.map(g => (
        <GroupCard key={g.key} group={g} categories={overview.categories} onChanged={onChanged} />
      ))}
    </div>
  )
}

// ------------------------------------------------------------------ approved watchlist
function WatchlistTable({ data, onChanged }: { data: Watchlist; onChanged: () => void }) {
  const [open, setOpen] = useState<string | null>(null)
  if (data.drivers.length === 0) {
    return <p className="rounded-xl border border-edge p-6 text-center text-sm text-muted">No approved markets yet. Approve driver mappings under To review.</p>
  }
  return (
    <div className="overflow-x-auto rounded-xl border border-edge">
      <table className="w-full text-left text-xs">
        <thead>
          <tr className="text-[10px] font-semibold uppercase tracking-widest text-muted">
            <th className="px-3 py-1.5">Market</th>
            <th className="hidden px-3 py-1.5 sm:table-cell">Deadline</th>
            <th className="px-3 py-1.5 text-right">Prob.</th>
            <th className="px-3 py-1.5 text-right">24h</th>
            <th className="hidden px-3 py-1.5 text-right sm:table-cell">7d</th>
            <th className="hidden px-3 py-1.5 text-right md:table-cell">30d</th>
            <th className="px-3 py-1.5">Quality</th>
            <th className="px-3 py-1.5"><span className="sr-only">Link</span></th>
          </tr>
        </thead>
        <tbody>
          {data.drivers.map(g => (
            <Fragment key={g.driver_id}>
              <tr className="border-t border-edge bg-white/[0.03]">
                <td colSpan={8} className="px-3 py-1.5 text-[11px] font-semibold text-foreground">
                  {g.driver}<span className="ml-2 font-normal text-muted">{g.markets.length} market{g.markets.length === 1 ? '' : 's'}</span>
                </td>
              </tr>
              {g.markets.map(m => {
                const key = `${g.driver_id}:${m.id}`
                const mapping = m.mappings.find(x => x.driver_id === g.driver_id && x.status === 'approved')
                const excluded = mapping ? !mapping.scenario_reference : false
                return (
                  <Fragment key={key}>
                    <tr className="cursor-pointer border-t border-edge/50 hover:bg-white/[0.03]" {...rowAction(() => setOpen(o => (o === key ? null : key)), open === key)}>
                      <td className="px-3 py-2 text-subtle">
                        <span className="mr-1.5 text-muted">{open === key ? '▼' : '▶'}</span>
                        {m.question}
                        {excluded && <span
                          className="ml-2 rounded border border-amber/40 px-1 text-[10px] text-amber"
                          title="Contextual market: kept on the watchlist for context, excluded from Scenarios reference odds and driver headline probabilities. Its price is not a direct scenario probability."
                        >contextual · not a scenario probability</span>}
                        {!excluded && m.quality === 'poor' && <span
                          className="ml-2 rounded border border-amber/40 px-1 text-[10px] text-amber"
                          title="Poor-quality market: contextual only, never used as Scenarios reference odds or a driver headline probability"
                        >contextual · poor quality</span>}
                      </td>
                      <td className="hidden whitespace-nowrap px-3 py-2 text-muted sm:table-cell">{day(m.deadline)}</td>
                      <td className={`whitespace-nowrap px-3 py-2 text-right font-semibold tabular-nums ${m.quality === 'poor' || excluded ? 'text-muted' : 'text-foreground'}`}>
                        {m.closed ? (m.resolved_outcome ? `→ ${m.resolved_outcome}` : pct(m.probability)) : `${m.quality === 'poor' || excluded ? '~' : ''}${pct(m.probability)}`}
                      </td>
                      <td className={`px-3 py-2 text-right tabular-nums ${changeClass(m.change_1d)}`}>{pp(m.change_1d)}</td>
                      <td className={`hidden px-3 py-2 text-right tabular-nums sm:table-cell ${changeClass(m.change_7d)}`}>{pp(m.change_7d)}</td>
                      <td className={`hidden px-3 py-2 text-right tabular-nums md:table-cell ${changeClass(m.change_30d)}`}>{pp(m.change_30d)}</td>
                      <td className="px-3 py-2"><QualityBadge quality={m.quality} flags={m.quality_flags} /></td>
                      <td className="px-3 py-2">
                        <a
                          href={m.url}
                          target="_blank"
                          rel="noreferrer"
                          className="text-accent-text hover:underline"
                          onClick={e => e.stopPropagation()}
                        >↗</a>
                      </td>
                    </tr>
                    {open === key && (
                      <tr className="border-t border-edge/50 bg-white/[0.015]">
                        <td
                          colSpan={8}
                          className="px-4 py-3"
                        >
                          <MarketDetailView
                            id={m.id}
                            onChanged={onChanged}
                          />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                )
              })}
            </Fragment>
          ))}
        </tbody>
      </table>
      <p className="border-t border-edge px-3 py-1.5 text-[10px] text-muted">
        Changes are percentage points of the first outcome's price; – where stored history does not reach back that far.
        Markets marked contextual (excluded, or poor quality) are shown for context only (~ price) and are never used
        as Scenarios reference odds or driver headline probabilities.
      </p>
    </div>
  )
}

function CoverageStrip({ coverage, run, lastSuccess }: { coverage: Coverage; run: Run | null; lastSuccess: string | null }) {
  const span = coverage.history_from && coverage.history_to
    ? `${new Date(coverage.history_from * 1000).toISOString().slice(0, 10)} → ${new Date(coverage.history_to * 1000).toISOString().slice(0, 10)}` : '–'
  const items: [string, string][] = [
    ['Markets', `${coverage.active} active · ${coverage.resolved} resolved`],
    ['Events', String(coverage.events)],
    ['Quality', `${coverage.good} good · ${coverage.fair} fair · ${coverage.poor} poor`],
    ['History', `${coverage.history_points.toLocaleString()} pts · ${coverage.history_tokens} markets`],
    ['History span', span],
    ['Driver mappings', `${coverage.mappings.suggested ?? 0} suggested · ${coverage.mappings.approved ?? 0} approved`],
    [
      'Last run',
      run ? `${run.started_at.replace(
        'T',
        ' '
      ).slice(
        0,
        16
      )} UTC · ${run.status}${run.errors.length ? ` (${run.errors.length} errors)` : ''}` : 'never'
    ],
    ['Last successful collection', lastSuccess ? `${lastSuccess.replace('T', ' ').slice(0, 16)} UTC` : 'never'],
  ]
  return (
    <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-4 xl:grid-cols-8">
      {items.map(([k, v]) => (
        <div key={k}><dt className={label}>{k}</dt><dd className="mt-0.5 text-xs text-subtle">{v}</dd></div>
      ))}
    </dl>
  )
}

// ------------------------------------------------------------------ group
function GroupCard({ group, categories, onChanged }: { group: Group; categories: { id: string; label: string }[]; onChanged: () => void }) {
  const [open, setOpen] = useState<string | null>(null)
  const categoryLabel = categories.find(c => c.id === group.category)?.label ?? group.category
  return (
    <div className="rounded-xl border border-edge">
      <div className="flex flex-wrap items-baseline gap-2 border-b border-edge bg-white/[0.02] px-3 py-2">
        <h3 className="text-sm font-semibold text-foreground">{group.label}</h3>
        <span className={chip}>{categoryLabel}</span>
        <span className={chip} title={KIND_HELP[group.kind]}>{KIND_LABEL[group.kind]}</span>
        <span className="ml-auto text-[11px] text-muted">{usd(group.volume)} volume</span>
      </div>
      {group.notes.map(n => <p key={n} className="border-b border-edge/50 px-3 py-1.5 text-[11px] text-amber">⚠ {n}</p>)}
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr className="text-[10px] font-semibold uppercase tracking-widest text-muted">
              <th className="px-3 py-1.5">Market</th>
              <th className="hidden px-3 py-1.5 sm:table-cell">Deadline</th>
              <th className="px-3 py-1.5 text-right">Price</th>
              <th className="hidden px-3 py-1.5 text-right md:table-cell">Bid / ask</th>
              <th className="hidden px-3 py-1.5 text-right lg:table-cell">1d</th>
              <th className="hidden px-3 py-1.5 text-right md:table-cell">7d</th>
              <th className="hidden px-3 py-1.5 text-right lg:table-cell">30d</th>
              <th className="hidden px-3 py-1.5 text-right xl:table-cell">Vol 24h</th>
              <th className="px-3 py-1.5">Quality</th>
              <th className="px-3 py-1.5"><span className="sr-only">Link</span></th>
            </tr>
          </thead>
          <tbody>
            {group.markets.map(m => (
              <Fragment key={m.id}>
                <MarketRow market={m} single={group.markets.length === 1} open={open === m.id} onToggle={() => setOpen(o => (o === m.id ? null : m.id))} />
                {open === m.id && (
                  <tr className="border-t border-edge/50 bg-white/[0.015]">
                    <td
                      colSpan={10}
                      className="px-4 py-3"
                    >
                      <MarketDetailView
                        id={m.id}
                        onChanged={onChanged}
                      />
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function MarketRow({ market: m, single, open, onToggle }: { market: Market; single: boolean; open: boolean; onToggle: () => void }) {
  const unreliable = m.quality === 'poor'
  const pending = m.mappings.filter(x => x.status === 'suggested').length
  return (
    <tr className="cursor-pointer border-t border-edge/50 hover:bg-white/[0.03]" {...rowAction(onToggle, open)}>
      <td className="px-3 py-2 text-subtle">
        <span className="mr-1.5 text-muted">{open ? '▼' : '▶'}</span>
        {single ? m.question : (m.item || m.question)}
        {m.outcome && m.outcome !== 'Yes' && <span className="ml-1 text-muted">({m.outcome})</span>}
        {pending > 0 && <span
          className="ml-2 rounded bg-accent/10 px-1 text-[10px] text-accent-text"
          title="Suggested driver mappings to review"
        >{pending} to review</span>}
      </td>
      <td className="hidden whitespace-nowrap px-3 py-2 text-muted sm:table-cell">{day(m.deadline)}</td>
      <td
        className={`whitespace-nowrap px-3 py-2 text-right font-semibold tabular-nums ${unreliable ? 'text-muted' : 'text-foreground'}`}
        title={m.probability_basis === 'last_trade' ? 'Last trade (spread over 10c)' : m.probability_basis === 'final' ? 'Final resolution price' : 'Order-book midpoint'}
      >
        {m.closed ? (m.resolved_outcome ? `→ ${m.resolved_outcome}` : pct(m.probability)) : `${unreliable ? '~' : ''}${pct(m.probability)}`}
      </td>
      <td className="hidden whitespace-nowrap px-3 py-2 text-right tabular-nums text-muted md:table-cell">
        {m.bid == null ? '–' : `${pct(
          m.bid,
          1
        )} / ${pct(
          m.ask,
          1
        )}`}
      </td>
      <td className={`hidden px-3 py-2 text-right tabular-nums lg:table-cell ${changeClass(m.change_1d)}`}>{pp(m.change_1d)}</td>
      <td className={`hidden px-3 py-2 text-right tabular-nums md:table-cell ${changeClass(m.change_7d)}`}>{pp(m.change_7d)}</td>
      <td className={`hidden px-3 py-2 text-right tabular-nums lg:table-cell ${changeClass(m.change_30d)}`}>{pp(m.change_30d)}</td>
      <td className="hidden px-3 py-2 text-right tabular-nums text-muted xl:table-cell">{usd(m.volume_24h)}</td>
      <td className="px-3 py-2"><QualityBadge quality={m.quality} flags={m.quality_flags} /></td>
      <td className="px-3 py-2">
        <a
          href={m.url}
          target="_blank"
          rel="noreferrer"
          className="text-accent-text hover:underline"
          onClick={e => e.stopPropagation()}
        >↗</a>
      </td>
    </tr>
  )
}

function QualityBadge({ quality, flags }: { quality: Quality | null; flags: string[] }) {
  if (!quality) return <span className="text-muted">–</span>
  const shown = flags.filter(f => f !== 'resolved')
  return (
    <span className="inline-flex flex-wrap items-center gap-1" title={shown.map(f => FLAG_LABEL[f] ?? f).join(', ')}>
      <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${QUALITY_CLASS[quality]}`}>{quality}</span>
      <span className="hidden text-[10px] text-muted 2xl:inline">{shown.map(f => FLAG_LABEL[f] ?? f).join(' · ')}</span>
    </span>
  )
}

// ------------------------------------------------------------------ detail
function MarketDetailView({ id, onChanged }: { id: string; onChanged: () => void }) {
  const [version, setVersion] = useState(0)
  const result = useApi(signal => getJson<{ market: MarketDetail }>(`/api/market-intelligence/polymarket_market?id=${id}`, undefined, signal), [id], { refreshKey: version })
  const [busy, setBusy] = useState<number | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  if (result.loading && !result.data) return <LoadingState />
  if (result.error) return <ErrorState message={result.error} />
  const m = result.data!.market

  async function decide(mappingId: number, decision: 'approve' | 'reject' | 'reset' | 'exclude_reference' | 'include_reference') {
    setBusy(mappingId)
    setActionError(null)
    try {
      await getJson('/api/market-intelligence/polymarket_mapping', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: mappingId, decision }),
      })
      setVersion(v => v + 1)
      onChanged()
    } catch (e) {
      setActionError(e instanceof Error ? e.message : 'Could not save decision')
    } finally {
      setBusy(null)
    }
  }

  const chart = m.history.map(([t, p]) => ({ t: t * 1000, p: p * 100 }))
  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <div>
          <span className={label}>Price history · {m.outcome ?? 'first outcome'} · {m.history_points.toLocaleString()} points</span>
          {chart.length > 1 ? (
            <div className="mt-1 h-44">
              <RowsChart
                rows={chart}
                height={'100%'}
                x={{ kind: 'time', value: 't', tick: t => new Date(t).toISOString().slice(5, 10) }}
                formatAxis={{ left: v => `${v}%` }}
                domain={{ left: [0, 100] }}
                yTicks={{ left: [0, 25, 50, 75, 100] }}
                legend={false}
                series={[{ id: String('p'), value: 'p', label: String('p'), color: '#4cc9f0', width: 1.5 }]}
                tooltip={(row, label, entries) => (
                  <ChartRowTooltip
                    row={row}
                    label={label}
                    entries={entries}
                    format={v => [`${Number(v).toFixed(1)}%`, 'Price']}
                    formatLabel={t => new Date(t as number).toISOString().replace('T', ' ').slice(0, 16)}
                  />
                )}
              />
            </div>
          ) : <p className="mt-1 text-xs text-muted">No price history stored yet.</p>}
        </div>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 self-start text-xs">
          <Item k="Deadline" v={m.deadline?.replace('T', ' ').slice(0, 16) ?? '–'} />
          <Item k="Status" v={m.closed ? `Resolved${m.resolved_outcome ? ` → ${m.resolved_outcome}` : ''}` : m.resolution_status ?? 'Open'} />
          <Item k="Bid / ask" v={m.bid == null ? '–' : `${pct(m.bid, 1)} / ${pct(m.ask, 1)}`} />
          <Item k="Depth ±5c" v={usd(m.depth_usd)} />
          <Item k="Volume" v={`${usd(m.volume)} total · ${usd(m.volume_24h)} 24h`} />
          <Item k="Liquidity" v={usd(m.liquidity)} />
          <Item k="Quality flags" v={m.quality_flags.map(f => FLAG_LABEL[f] ?? f).join(', ') || 'none'} />
          <Item k="Relevance" v={`${m.relevance} · ${m.relevance_terms.join(', ')}`} />
        </dl>
      </div>

      <div>
        <span className={label}>Driver mappings</span>
        {m.mappings.length === 0 ? <p className="mt-0.5 text-xs text-muted">No suggested driver for this market.</p> : (
          <ul className="mt-1 space-y-1">
            {m.mappings.map(x => (
              <li key={x.id} className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-foreground">{x.driver ?? `Driver ${x.driver_id}`}</span>
                <span className={chip}>{x.source === 'ai' ? 'AI suggestion' : 'keyword suggestion'}</span>
                <span className={x.status === 'approved' ? 'text-emerald-400' : x.status === 'rejected' ? 'text-red-400' : 'text-amber'}>{x.status}</span>
                {x.suggested_catalyst && <span className="text-muted">— {x.suggested_catalyst}</span>}
                {x.status === 'approved' && (
                  <span
                    className="text-muted"
                    title="Whether this market may appear as Scenarios reference odds or a driver's headline expectation (poor-quality markets never do)"
                  >
                    {x.scenario_reference ? (m.quality === 'poor' ? '· Scenarios: no (poor quality)' : '· used in Scenarios') : '· excluded from Scenarios'}
                  </span>
                )}
                <span className="ml-auto flex gap-1.5">
                  {x.status === 'approved' && (x.scenario_reference
                    ? <button className={btn} disabled={busy === x.id} onClick={() => decide(x.id, 'exclude_reference')}>Exclude from Scenarios</button>
                    : <button className={btn} disabled={busy === x.id} onClick={() => decide(x.id, 'include_reference')}>Use in Scenarios</button>)}
                  {x.status !== 'approved' && <button className={btn} disabled={busy === x.id} onClick={() => decide(x.id, 'approve')}>Approve</button>}
                  {x.status !== 'rejected' && <button className={btn} disabled={busy === x.id} onClick={() => decide(x.id, 'reject')}>Reject</button>}
                  {x.status !== 'suggested' && <button className={btn} disabled={busy === x.id} onClick={() => decide(x.id, 'reset')}>Undo</button>}
                </span>
              </li>
            ))}
          </ul>
        )}
        {actionError && <p className="mt-1 text-xs text-red-400">{actionError}</p>}
      </div>

      {m.ai && (
        <div>
          <span className={label}>AI classification · {m.ai.model} · {day(m.ai.created_at)}</span>
          <p className="mt-0.5 text-xs text-subtle">
            Oil relevance <b>{m.ai.oil_relevance}</b>; if YES: <b>{m.ai.direction_if_yes}</b>. {m.ai.mechanism}
          </p>
          {m.ai.ambiguity && <p className="mt-0.5 text-xs text-amber">Ambiguity: {m.ai.ambiguity}</p>}
        </div>
      )}

      <details>
        <summary className={`${label} cursor-pointer`}>Resolution rules</summary>
        <p className="mt-1 whitespace-pre-wrap text-xs leading-relaxed text-subtle">{m.rules || 'No rules text published.'}</p>
        {m.resolution_source && <p className="mt-1 text-xs text-muted">Resolution source: {m.resolution_source}</p>}
      </details>
      <details>
        <summary className={`${label} cursor-pointer`}>Identifiers</summary>
        <dl className="mt-1 space-y-0.5 break-all font-mono text-[10px] text-muted">
          <div>market {m.id} · event {m.event.id} · condition {m.condition_id}</div>
          {m.outcomes.map((o, i) => <div key={o}>{o}: {m.token_ids[i]}</div>)}
          <div>discovered via {m.event.discovered_via.join(', ')}</div>
        </dl>
        <a href={m.event.url} target="_blank" rel="noreferrer" className="mt-1 inline-block text-xs text-accent-text hover:underline">Event on Polymarket ↗</a>
      </details>
    </div>
  )
}

function Item({ k, v }: { k: string; v: string }) {
  return <div><dt className={label}>{k}</dt><dd className="mt-0.5 text-subtle">{v}</dd></div>
}
