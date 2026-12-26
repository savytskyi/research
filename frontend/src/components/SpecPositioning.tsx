import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate, formatOrdinal as ordinal } from '../../shared/lib/format'
import {
  alignedDomains, axisDomain, BARRELS_COLOR, basketFreshness, basketName, buildPositioning, chartRows, LEGS, legCotId, legReport, legSource, MAX_PRICE_LAG_DAYS, NOTIONAL_COLOR,
  combinedIceUpdated, COVERAGE_OPTIONS, COVERAGES, POSITIONING_ANCHOR, readPanelState, REPORT_OPTIONS, REPORTS, START_DATE, VIEWS, writePanelState,
  type CotReport, type LegId, type LegInput, type PanelState, type Positioning, type PositioningRow, type PositioningView, type ViewStats
} from '../lib/specPositioning'
import { ErrorState, LoadingState } from './LoadingState'
import { PositioningCategories } from './PositioningCategories'
import { ManagedVsBroad } from './ManagedVsBroad'
import { WeeklyPositionChange } from './WeeklyPositionChange'
import { sharedContractSize } from '../lib/positioningFlows'
import { netDirection } from '../../shared/lib/positioningTerms'
import type { CotPoint, SeriesResponse } from '../../shared/types/data'
import { DataFreshness } from './DataFreshness'
import { useSourceFreshness, useSourceFreshnessValue } from '../hooks/useSourceFreshness'
import type { SourceFreshnessResponse } from '../../shared/types/dataSources'
import { releaseCalendars } from '../../shared/lib/releaseSchedule'
import { percent } from '../lib/numbers'

// Speculative Oil Positioning (Market Pulse and the COT overview, one component).
// Managed-money net length in million barrels (left) and mark-to-market USD billions (right), from the existing COT
// endpoints and EIA spot prices. Arithmetic: lib/specPositioning.ts. Below it, MM vs MM + OTH and the four trader categories.

const LEG_IDS: LegId[] = ['nymex_wti', 'ice_wti', 'ice_brent']

type LegSet = {
  report: CotReport
  legs: Partial<Record<LegId, SeriesResponse<CotPoint>>>
  failed: Array<{ id: LegId; message: string }>
}
type Prices = { wti: SeriesResponse; brent: SeriesResponse }
type Loaded = LegSet & { prices: Prices }

/** One report's legs. Futures-only and combined come from separate files and are never mixed within a set. */
async function fetchLegs(report: CotReport, signal: AbortSignal): Promise<LegSet> {
  const cot = await Promise.allSettled(LEG_IDS.map(id => api.cot(legCotId(id, report), signal)))
  const legs: LegSet['legs'] = {}
  const failed: LegSet['failed'] = []
  cot.forEach((result, i) => {
    if (result.status === 'fulfilled') legs[LEG_IDS[i]] = result.value
    else failed.push({ id: LEG_IDS[i], message: String(result.reason?.message ?? result.reason) })
  })
  // The benchmark basket needs NYMEX WTI and ICE Brent; ICE WTI is optional.
  const required = failed.filter(f => f.id !== 'ice_wti')
  if (required.length) throw new Error(`${REPORTS[report].label}: ${required.map(f => `${LEGS[f.id].label}: ${f.message}`).join('; ')}`)
  return { report, legs, failed }
}

// Keep assembled legs for the page session. The underlying per-series API cache shares pending reads.
const loadedLegs: Partial<Record<CotReport, LegSet>> = {}
async function loadLegs(report: CotReport, signal: AbortSignal): Promise<LegSet> {
  const cached = loadedLegs[report]
  if (cached) return cached
  const set = await fetchLegs(report, signal)
  signal.throwIfAborted()
  if (set.failed.length) return set
  loadedLegs[report] ??= set
  return loadedLegs[report]
}

async function loadPrices(signal: AbortSignal): Promise<Prices> {
  const [wti, brent] = await Promise.all([api.fred('wti_daily', signal), api.fred('brent_daily', signal)])
  return { wti, brent }
}

/** After the first draw, fetch the other report's legs when the browser is idle, so the first report switch has no request. */
function usePrefetchOther(report: CotReport, enabled: boolean) {
  useEffect(() => {
    if (!enabled) return
    const other: CotReport = report === 'combined' ? 'futures' : 'combined'
    if (loadedLegs[other]) return
    const controller = new AbortController()
    const run = () => {
      loadLegs(other, controller.signal).catch(() => undefined)
    }
    const idle = (window as Window & { requestIdleCallback?: (cb: () => void, options?: { timeout: number }) => number }).requestIdleCallback
    if (idle) {
      const handle = idle(run, { timeout: 4000 })
      return () => {
        controller.abort()
        window.cancelIdleCallback?.(handle)
      }
    }
    const timer = window.setTimeout(run, 1500)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [report, enabled])
}

function legInput(id: LegId, response: SeriesResponse<CotPoint>): LegInput {
  return {
    id,
    contractUnit: typeof response.meta.contractUnit === 'string' ? response.meta.contractUnit : null,
    points: response.points.map(p => ({
      date: p.date, managedNet: p.managedNet, openInterest: p.openInterest,
      contractUnit: typeof p.contractUnit === 'string' ? p.contractUnit : null,
      estimatedReleaseDate: typeof p.estimatedReleaseDate === 'string' ? p.estimatedReleaseDate : null
    }))
  }
}

const mb = (value: number | null | undefined, signed = false) => value == null ? '—' : `${signed && value > 0 ? '+' : ''}${value.toFixed(0)} mb`
const bn = (value: number | null | undefined, signed = false) => value == null ? '—' : `${signed && value > 0 ? '+' : value < 0 ? '−' : ''}$${Math.abs(value).toFixed(1)} bn`

function Stat({ label, value, note }: { label: string; value: string; note?: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <p className="text-[10px] uppercase tracking-[0.12em] text-muted">{label}</p>
      <p className="font-mono text-sm text-foreground">{value}</p>
      {note ? <p className="text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

function RowTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: ReturnType<typeof chartRows>[number] }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">Positions {formatDate(row.date)}</p>
      {row.mb == null ? <p className="text-amber">Incomplete week: not every contract reported</p> : <>
        <p><span
          className="mr-1 inline-block h-2 w-2 rounded-full"
          style={{ background: BARRELS_COLOR }}
        />Net length <b className="font-mono">
            {mb(row.mb)}
          </b></p>
        <p><span
          className="mr-1 inline-block h-2 w-2 rounded-full"
          style={{ background: NOTIONAL_COLOR }}
        />Net notional <b className="font-mono">
            {bn(row.usdBn)}
          </b></p>
        <p className="text-muted">{percent(row.pctOi)} of open interest · est. published {row.release ? formatDate(row.release) : '—'}</p>
      </>}
    </div>
  )
}

const yearTicks = (rows: PositioningRow[]) => {
  const seen = new Set<string>()
  return rows.filter(r => {
    const y = r.week.slice(0, 4)
    if (seen.has(y)) return false
    seen.add(y)
    return true
  }).map(r => r.week)
}
const stepTicks = ([lo, hi]: [number, number], step: number) => {
  const out: number[] = []
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v || 0)
  return out
}

/** Memoized: redrawn only when the displayed rows change, not when another selector or section re-renders the panel. */
const Chart = memo(function Chart({ rows, stats }: { rows: PositioningRow[]; stats: ViewStats }) {
  const data = chartRows(rows)
  const left = axisDomain(data.map(r => r.mb), 100)
  const right = axisDomain(data.map(r => r.usdBn), 10)
  const domains = alignedDomains(left, right)
  const latest = stats.latest
  return (
    <div className="h-[22rem]">
      <RowsChart
        axisLabels={{ left: 'Managed-money net length (million bbl)', right: 'Net notional (USD billion)' }}
        rows={data}
        height="100%"
        x={{ kind: 'category', value: 'week', ticks: yearTicks(rows), tick: value => value.slice(0, 4) }}
        fixedAxis={domains}
        yTicks={{ left: stepTicks(domains.left, 200), right: stepTicks(domains.right, 20) }}
        formatAxis={{ left: v => v.toLocaleString('en-US'), right: v => `${v < 0 ? '−' : ''}$${Math.abs(v)}` }}
        references={[{ value: 0, label: '', color: 'rgb(var(--color-edge))' }]}
        points={[
          ...(latest?.mb != null
            ? [
                {
                  at: latest.week,
                  value: latest.mb,
                  label: '',
                  radius: 4,
                  fill: BARRELS_COLOR,
                  stroke: 'rgb(var(--color-panel))',
                  width: 2,
                },
              ]
            : []),
          ...(latest?.usdBn != null
            ? [
                {
                  at: latest.week,
                  value: latest.usdBn,
                  side: 'right' as const,
                  label: '',
                  radius: 4,
                  fill: NOTIONAL_COLOR,
                  stroke: 'rgb(var(--color-panel))',
                  width: 2,
                },
              ]
            : []),
        ]}
        series={[
          { id: 'mb', value: 'mb', label: 'Managed-money net length (million bbl, left)', color: BARRELS_COLOR },
          { id: 'usdBn', value: 'usdBn', label: 'Net notional value (USD bn, right)', color: NOTIONAL_COLOR, axis: 'right' },
        ]}
        tooltip={(row, _, entries) => <RowTooltip active payload={rowTooltipEntries(row, entries)} />}
      />
    </div>
  )
})

/** "−$12.55 bn": two decimals, so the position and price effects visibly add up to the total. */
const bnFine = (value: number) => `${value > 0 ? '+' : value < 0 ? '−' : ''}$${Math.abs(value).toFixed(2)} bn`

/** Tooltip text of the notional figures: what is multiplied by what, with each leg's benchmark price and its date. */
function notionalTitle(stats: ViewStats): string {
  const l = stats.latest
  if (!l?.legs?.length) return ''
  const lines = ['Net notional = Σ legs: managed-money net barrels × that leg\'s benchmark spot (EIA Cushing WTI for WTI legs, EIA Europe Brent for Brent), on the position date or the latest session up to 5 days before.']
  for (const leg of l.legs) lines.push(`${LEGS[leg.id].label}: ${(leg.barrels / 1e6).toFixed(1)} mb × $${leg.price?.toFixed(2) ?? '—'} (${leg.priceDate ?? 'no price'}) = ${leg.price == null ? '—' : bn(leg.barrels * leg.price / 1e9)}`)
  const n = stats.notional
  if (n) {
    lines.push(`Weekly change in mark-to-market net notional ${bnFine(n.total)} = position effect ${bnFine(n.position)} (change in net barrels × previous week's prices) + price effect ${bnFine(n.price)} (this week's net barrels × change in price).`)
    for (const leg of n.legs) lines.push(`  ${LEGS[leg.id].label}: ${(leg.barrels[0] / 1e6).toFixed(1)} → ${(leg.barrels[1] / 1e6).toFixed(1)} mb; $${leg.price[0].toFixed(2)} (${leg.priceDate[0]}) → $${leg.price[1].toFixed(2)} (${leg.priceDate[1]})`)
  }
  lines.push('A revaluation of net exposure: not money withdrawn, capital flow, trading volume or the value of trades.')
  return lines.join('\n')
}

function Summary({ stats, view, contractSize }: { stats: ViewStats; view: PositioningView; contractSize: number | null }) {
  const l = stats.latest
  if (!l) return null
  // Contracts only when every leg shares one contract size (otherwise contracts of different sizes would be added).
  const changeContracts = stats.change != null && contractSize ? Math.round(stats.change * 1e6 / contractSize) : null
  const direction = l.mb == null ? null : netDirection(l.mb)
  const title = notionalTitle(stats)
  const n = stats.notional
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
      <Stat label={direction === 'net short' ? 'Managed-money net short' : 'Managed-money net length'} value={mb(l.mb)}
        note={<span title={title} className="cursor-help underline decoration-dotted underline-offset-2">{bn(l.usdBn)} mark-to-market notional</span>} />
      <Stat label="Weekly change in net exposure" value={mb(stats.change, true)} note={stats.change == null ? 'previous week incomplete or missing' : <>
        {changeContracts != null ? `${changeContracts > 0 ? '+' : changeContracts < 0 ? '−' : ''}${Math.abs(changeContracts).toLocaleString('en-US')} contracts` : 'contracts not summed (sizes differ)'}
        <span className="block cursor-help underline decoration-dotted underline-offset-2" title={title}>
          Δ mark-to-market notional {n ? `${bnFine(n.total)} (position ${bnFine(n.position)}, price ${bnFine(n.price)})` : bn(stats.changeUsd, true)}
        </span>
      </>} />
      <Stat
        label="Percentile since 2011"
        value={ordinal(stats.percentileAll)}
        note={`of ${stats.samples} weeks · 3M ${ordinal(stats.percentile3m)} · 1Y ${ordinal(stats.percentile1y)} · 5Y ${ordinal(stats.percentile5y)}`}
      />
      <Stat
        label="Net % open interest"
        value={percent(l.pctOi)}
        note={view === 'combined' ? 'of the summed open interest, in barrels' : 'managed-money net / open interest'}
      />
      <Stat label="Positions as of" value={formatDate(l.date)} note={<>est. published {l.release ? formatDate(l.release) : '—'}</>} />
    </div>
  )
}

function Reading({ stats }: { stats: ViewStats }) {
  const p = stats.percentileAll
  const net = stats.latest?.mb
  if (p == null || net == null) return null
  // Worded from the sign of net: a low percentile of a positive net is low net length, never a net short.
  const text = net < 0
    ? p <= 15
      ? 'Managed money is net short, and the net short is near its largest since 2011: short covering could amplify an upside move.'
      : 'Managed money is net short; the net position is inside its post-2011 range.'
    : p <= 15
      ? 'Managed money is net long, with net length near the bottom of its post-2011 range. Further long liquidation remains possible, while short covering or renewed buying could amplify an upside move.'
      : p >= 85
        ? 'Managed-money net length is near the top of its post-2011 range: the long side is crowded and liquidation can deepen a sell-off.'
        : 'Managed-money net length is inside its normal post-2011 range; positioning is not crowded in either direction.'
  return <p className="text-[11px] text-subtle">{text} Positioning describes exposure, not direction; it is context, not a signal.</p>
}

function Warnings({ positioning, stats, failed, includeIceWti }: {
  positioning: Positioning;
  stats: ViewStats;
  failed: Loaded['failed'];
  includeIceWti: boolean
}) {
  const notes: string[] = []
  for (const c of positioning.coverage) {
    if (c.status?.state === 'overdue') notes.push(`${LEGS[c.id].label}: positions of ${formatDate(c.last!)} are stale; the ${formatDate(c.status.nextObservation)} report is overdue.`)
    else if (c.status?.state === 'awaiting') notes.push(`${LEGS[c.id].label}: the ${formatDate(c.status.nextObservation)} report is due and not collected yet.`)
  }
  for (const a of stats.ahead) notes.push(`${LEGS[a.id].label} already reported ${formatDate(a.date)}; that week is shown once the other contracts report.`)
  if (stats.latest && stats.latest.usdBn == null) notes.push(`No spot price within ${MAX_PRICE_LAG_DAYS} days before the latest position date; its notional is left empty.`)
  if (includeIceWti && failed.some(f => f.id === 'ice_wti')) notes.push('ICE WTI could not be loaded; WTI is NYMEX only.')
  if (!notes.length) return null
  return <ul className="space-y-0.5 rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">{notes.map(n => <li key={n}>{n}</li>)}</ul>
}

const stamp = (value: string | null) => value ? `${value.slice(0, 16).replace('T', ' ')}${value.length > 10 ? ' UTC' : ''}` : 'unknown'

/** Per-leg freshness of the displayed basket: positions date, first collection, collector run and next release. */
function LegFreshnessTable({ ids, report, loaded }: { ids: LegId[]; report: CotReport; loaded: Loaded }) {
  const sources = useSourceFreshness()?.sources
  const { rows, notes } = basketFreshness(ids, report, loaded.legs, sources)
  return (
    <details className="text-[11px] leading-4 text-muted" data-testid="basket-freshness">
      <summary className="cursor-pointer hover:text-subtle">Basket freshness by leg ({rows.map(r => `${LEGS[r.id].label} ${r.positions ?? '—'}`).join(' · ')}){notes.length ? <span className="text-amber"> · {notes.length} note{notes.length > 1 ? 's' : ''}</span> : null}</summary>
      <div className="mt-1 overflow-x-auto">
        <table className="w-full min-w-[40rem] text-left">
          <thead className="text-muted"><tr>
            <th className="pr-3 font-normal">Leg</th>
            <th className="pr-3 font-normal">Data through (positions)</th>
            <th className="pr-3 font-normal">First collected</th>
            <th className="pr-3 font-normal">Downloaded</th>
            <th className="pr-3 font-normal">Collector last success</th>
            <th className="font-normal">Next expected</th>
          </tr></thead>
          <tbody className="font-mono">{rows.map(r => (
            <tr key={r.id}><td className="pr-3 font-sans text-subtle">{LEGS[r.id].label} <span className="text-muted">({r.source})</span></td>
              <td className="pr-3">{r.positions ?? '—'}</td><td className="pr-3">{r.firstCollected ?? '—'}</td><td className="pr-3">{stamp(r.downloadedAt)}</td>
              <td className="pr-3">{sources === undefined ? '…' : stamp(r.lastSuccess)}</td><td>{sources === undefined ? '…' : stamp(r.nextExpected)}</td></tr>
          ))}</tbody>
        </table>
        <p className="mt-1">Data through is the report's position date; first collected is when this system first stored that observation (a
          backfill can be later than publication); downloaded is the collector's time stored with the row; next
          expected follows the publisher's holiday-aware release calendar.</p>
        {notes.length ? <ul className="mt-1 text-amber">{notes.map(n => <li key={n}>{n}</li>)}</ul> : null}
      </div>
    </details>
  )
}

function Methodology({ positioning, loaded, view, stats, basket }: {
  positioning: Positioning;
  loaded: Loaded;
  view: PositioningView;
  stats: ViewStats;
  basket: ReturnType<typeof basketName>
}) {
  const recent = positioning.rows[view].slice(-8).reverse()
  const combined = loaded.report === 'combined'
  const iceWti = positioning.legs.includes('ice_wti')
  return (
    <details className="text-[11px] leading-4 text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">Sources and conversion</summary>
      <div className="mt-2 space-y-1.5">
        <p><b className="text-subtle">Selected:</b> {REPORTS[loaded.report].label} · {basket.full}.</p>
        <table className="w-full max-w-3xl text-left">
          <thead className="text-muted">
            <tr>
              <th className="pr-3 font-normal">Contract</th>
              <th className="pr-3 font-normal">Report</th>
              <th className="pr-3 font-normal">Contract size</th>
              <th className="pr-3 font-normal">Weeks</th>
              <th className="font-normal">Coverage</th>
            </tr>
          </thead>
          <tbody>{positioning.coverage.map(c => (
            <tr key={c.id}>
              <td className="pr-3 text-subtle">{LEGS[c.id].label}</td>
              <td className="pr-3">{legReport(c.id, loaded.report)}</td>
              <td className="pr-3 font-mono">{c.barrelsPerContract?.toLocaleString('en-US') ?? '—'} bbl</td>
              <td className="pr-3 font-mono">{c.weeks}</td>
              <td>{c.first ? formatDate(c.first) : '—'} – {c.last ? formatDate(c.last) : '—'}{c.shifted.length ? ` · holiday-shifted: ${c.shifted.join(', ')}` : ''}</td>
            </tr>
          ))}</tbody>
        </table>
        <p><b className="text-subtle">Market coverage:</b> {COVERAGE_OPTIONS.map(o => `${o.label} = ${COVERAGES[o.value].text}`).join('; ')}. The same contracts in both report modes; only the report type changes. Defaults: Futures only opens on All Oil
          Markets, Futures + Options on WTI + Brent (Benchmark). WTI only / Brent only split the selected coverage ({basketName(
          'benchmark',
          'wti'
        ).legs} or {basketName(
          'all',
          'wti'
        ).legs} for WTI).</p>
        <p><b className="text-subtle">Report:</b> {combined
          ? <>the disaggregated <i>futures-and-options combined</i> reports: each trader's options are converted to futures-equivalent contracts by the exchange's delta and added to its
            futures by the CFTC / ICE before publication, so every combined row already contains the futures-only
            positions. The two reports are alternatives: switching to Futures only replaces these values, nothing is
            ever added across them. Delta-adjusted options move with the underlying price even when no trade happens,
            so combined weekly changes include option-delta drift.</>
          : <>the disaggregated <i>futures-only</i> reports; options are excluded. Choose Futures + Options for the combined reports, which many external positioning notes quote.</>}</p>
        <p><b className="text-subtle">Managed-money net length:</b> CFTC/ICE <i>managed money</i> long minus short, {REPORTS[loaded.report].text}{combined ? ' (futures-equivalent contracts)' : ' (futures contracts)'}. Other reportables, swap dealers and non-reportables are excluded (managed money + other reportables is compared in
          the next section). Net length in barrels = net contracts × contract size (parsed from each report's contract
          units); a multi-leg basket sums the legs within the same report week (Monday–Sunday), so a holiday-shifted
          Monday CFTC report meets the Tuesday ICE report. A week where any leg is missing stays empty ({stats.incompleteWeeks.length ? stats.incompleteWeeks.join(', ') : 'none since 2011'}).</p>
        <p><b className="text-subtle">Notional (mark-to-market):</b> each leg's net barrels × its own benchmark spot on the position date, or the latest session at most {MAX_PRICE_LAG_DAYS} days earlier: WTI legs use EIA Cushing WTI spot ({loaded.prices.wti.meta.sourceCode}, last {formatDate(loaded.prices.wti.points.at(-1)?.date ?? '')}), Brent uses EIA Europe Brent spot ({loaded.prices.brent.meta.sourceCode}, last {formatDate(loaded.prices.brent.points.at(-1)?.date ?? '')}). Spot stands in for futures settlements, which are not stored that far back. Its weekly change mixes two things: the
          change in net exposure and the change in price. It is split exactly as position effect = Σ (change in net
          barrels × previous week's price) plus price effect = Σ (this week's net barrels × change in price); the two
          add up to the total with no remainder. A fall in notional is not money withdrawn, a capital outflow, trading
          volume or the dollar value of liquidation. Weeks without a price: {stats.noPriceWeeks.length ? stats.noPriceWeeks.join(', ') : 'none'}.</p>
        <p><b className="text-subtle">Dates:</b> Weekly baskets use the final scheduled observation for each leg. CFTC publishes Wednesday and Friday at 15:30 ET, ICE on Friday at 18:30 London time, subject to exceptions. Historical release dates may be estimates. The percentile compares the latest week with all complete weeks since {START_DATE.slice(
          0,
          4
        )} up to and including it; nothing later is used.</p>
        <p><b className="text-subtle">WTI and micro WTI:</b> CL and MCL are the same WTI exposure per barrel; the CFTC file holds no separate micro WTI market, so the WTI legs are NYMEX WTI (067651){iceWti ? ' plus ICE Futures Europe WTI (067411)' : ''}.</p>
        <p><b className="text-subtle">This view:</b> managed money, {REPORTS[loaded.report].text}, {basket.legs} and EIA spot prices. Values are the current stored COT vintage.</p>
        <table className="w-full max-w-xl text-left">
          <caption className="pb-1 text-left text-muted">Latest weeks · {basket.full} · {REPORTS[loaded.report].label}</caption>
          <thead className="text-muted">
            <tr>
              <th className="pr-3 font-normal">Positions</th>
              <th className="pr-3 font-normal">Net length</th>
              <th className="pr-3 font-normal">Notional</th>
              <th className="font-normal">% OI</th>
            </tr>
          </thead>
          <tbody className="font-mono">
            {recent.map(r => <tr key={r.week}>
              <td className="pr-3">
                {r.date}
              </td>
              <td className="pr-3">
                {mb(r.mb)}
              </td>
              <td className="pr-3">
                {bn(r.usdBn)}
              </td>
              <td>
                {percent(r.pctOi)}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
    </details>
  )
}

function Segmented<T extends string>({ label, title, options, value, onChange, disabled }: {
  label: string;
  title?: string;
  options: Array<{
    value: T;
    label: string
  }>;
  value: T;
  onChange: (v: T) => void;
  disabled?: (v: T) => string | null
}) {
  return (
    <div role="radiogroup" aria-label={label} title={title} className="flex flex-wrap rounded-md border border-edge p-0.5 text-[11px]">
      {options.map(o => {
        const reason = disabled?.(o.value) ?? null
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={o.value === value}
            disabled={reason != null}
            title={reason ?? undefined}
            onClick={() => onChange(o.value)}
            className={`rounded px-2 py-1 disabled:opacity-40 ${o.value === value ? 'bg-edge text-foreground' : 'text-muted hover:text-foreground'}`}
          >
            {o.label}
          </button>
        )
      })}
    </div>
  )
}

const selectCalendars = (data: SourceFreshnessResponse | null | undefined) => releaseCalendars(data?.sources)

function Body({ prices, legSet }: { prices: Prices | null; legSet: { data: LegSet | null; error: string | null } }) {
  // Selectors live in the URL (?report=combined&coverage=all&market=wti&chart=change; defaults omitted), the convention
  // of the COT instrument pages, so a link opens the same selection on Market Pulse and on the COT overview.
  const [params, setParams] = useSearchParams()
  const state = readPanelState(params)
  const { report, coverage, view, mode } = state
  const update = (next: Partial<PanelState>) => setParams(
    previous => writePanelState(
      previous,
      readPanelState(previous),
      next
    ),
    {
      replace: true,
      preventScrollReset: true
    }
  )
  const includeIceWti = COVERAGES[coverage].legs.includes('ice_wti')
  usePrefetchOther(report, legSet.data != null)
  const loaded = useMemo<Loaded | null>(() => legSet.data && prices ? { ...legSet.data, prices } : null, [legSet.data, prices])
  // Holiday-aware COT release instants from the backend calendar (a Veterans Day report is expected on Monday). Only a
  // change of the calendars re-renders the panel, not the freshness report's one-minute refresh.
  const calendars = useSourceFreshnessValue(selectCalendars)
  const result = useMemo(() => {
    if (!loaded) return { positioning: null, error: null }
    try {
      const legs = LEG_IDS.filter(id => loaded.legs[id] && (id !== 'ice_wti' || includeIceWti)).map(id => legInput(id, loaded.legs[id]!))
      return { positioning: buildPositioning(legs, { wti: loaded.prices.wti.points, brent: loaded.prices.brent.points }, { calendars }), error: null }
    } catch (error) {
      return { positioning: null, error: (error as Error).message }
    }
  }, [loaded, includeIceWti, calendars])
  const reportPicker = <Segmented
    label="Report"
    value={report}
    options={REPORT_OPTIONS}
    onChange={value => update({ report: value })}
    title="Futures + Options is the separate combined report (delta-adjusted options already including futures); the two are never added together. Applies to every chart in this panel."
  />
  if (!loaded || !result.positioning) {
    const message = legSet.error
      ? report === 'combined' ? `Futures-and-options combined reports are not available: ${legSet.error}. They are collected by cftc/43_sync_combined.py and cftc/42_brent_ice.py.` : legSet.error
      : result.error
    return (
      <div className="space-y-3 px-4 py-3">
        <div className="flex justify-end">{reportPicker}</div>
        {message ? <ErrorState message={message} /> : <LoadingState label={report === 'combined' ? 'Loading futures-and-options combined COT reports…' : 'Loading futures-only COT reports…'} />}
      </div>
    )
  }
  const positioning = result.positioning
  const rows = positioning.rows[view]
  const stats = positioning.stats[view]
  const basket = basketName(coverage, view, positioning.legs)
  const wholeBasket = basketName(coverage, 'combined', positioning.legs)
  const contractSize = sharedContractSize(positioning.coverage.filter(c => basket.ids.includes(c.id)).map(c => c.barrelsPerContract ?? undefined))
  const unit = report === 'combined' ? 'futures-equivalent contracts (options delta-adjusted)' : 'futures contracts'
  return (
    <div className="space-y-3 px-4 py-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3
            className="text-sm font-semibold text-foreground"
            data-testid="positioning-title"
          >Managed-Money Net Length ({rows[0]?.week.slice(
            0,
            4
          ) ?? START_DATE.slice(
            0,
            4
          )}–Present) · {REPORTS[report].label} · {basket.label}</h3>
          <p data-testid="positioning-selection" className="text-[11px] text-muted">
            Report: <span className="text-subtle">
              {report === 'combined' ? 'disaggregated futures + options combined (options delta-adjusted)' : 'disaggregated futures only'}
            </span>
            {' '}· Markets: <span className="text-subtle">
              {basket.legs}
            </span> · Units: <span className="text-subtle">{unit}, shown in million barrels</span>
          </p>
          <DataFreshness sources={[...new Set(basket.ids.map(id => legSource(id, report)))]} updated={combinedIceUpdated(basket.ids, report, loaded.legs)} />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {reportPicker}
          <Segmented
            label="Chart"
            value={mode}
            options={[
              {
                value: 'level',
                label: 'Net level'
              },
              {
                value: 'change',
                label: 'Weekly change'
              }
            ]}
            onChange={value => update({ mode: value })}
          />
          <Segmented label="Market coverage" value={coverage} options={COVERAGE_OPTIONS} onChange={value => update({ coverage: value })}
            title="Which exchanges' oil contracts are summed. Applies to every chart in this panel."
            disabled={value => value === 'all' && !loaded.legs.ice_wti ? 'ICE WTI not available' : null} />
          <Segmented label="Market split" value={view} options={VIEWS} onChange={value => update({ view: value })}
            title="Whole basket, or only its WTI or Brent legs, within the selected coverage." />
        </div>
      </div>
      <LegFreshnessTable ids={basket.ids} report={report} loaded={loaded} />
      <Warnings positioning={positioning} stats={stats} failed={loaded.failed} includeIceWti={includeIceWti} />
      {stats.latest ? <>
        <Summary stats={stats} view={view} contractSize={contractSize} />
        {mode === 'change' ? <WeeklyPositionChange legs={loaded.legs} includeIceWti={includeIceWti} view={view} report={report} basket={basket.label} /> : <>
          <Chart rows={rows} stats={stats} />
          <Reading stats={stats} />
          <p className="text-[11px] text-muted">
            Peak {mb(stats.peak?.mb)} ({stats.peak ? formatDate(stats.peak.date) : '—'}), trough {mb(stats.trough?.mb)} ({stats.trough ? formatDate(stats.trough.date) : '—'}).
            Both lines are the same net managed-money exposure: barrels on the left, barrels × spot price
              (mark-to-market notional) on the right. They are not long and short positions.
          </p>
        </>}
      </> : <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">No complete week for this selection.</div>}
      <Methodology positioning={positioning} loaded={loaded} view={view} stats={stats} basket={basket} />
      <ManagedVsBroad legs={loaded.legs} includeIceWti={includeIceWti} report={report} basket={wholeBasket.full} />
      <PositioningCategories legs={loaded.legs} includeIceWti={includeIceWti} report={report} />
    </div>
  )
}

const SUMMARY = 'Managed-money net length and weekly change (new longs, long liquidation, short covering, new shorts), managed money vs managed money + other reportables, then PMPU, swap dealers, managed money and other reportables for WTI and Brent, futures only or futures + options combined, since 2011'

/**
 * Speculative Oil Positioning, one component for both places it appears:
 *  - variant 'pulse' (Market Pulse): collapsed, loaded on first open, as before; a link to #speculative-oil-positioning opens it.
 *  - variant 'cot' (COT overview, /cot): open and loaded at once, with a page-level heading.
 * Same data, selectors, calculations, freshness and methodology in both; the futures-only legs and spot prices go through
 * the api module's per-URL cache, so moving between the pages does not refetch them.
 */
export function SpecPositioningPanel({ variant = 'pulse' }: { variant?: 'pulse' | 'cot' }) {
  const location = useLocation()
  const targeted = location.hash === `#${POSITIONING_ANCHOR}`
  const [requested, setRequested] = useState(variant === 'cot' || targeted)
  const ref = useRef<HTMLDetailsElement>(null)
  const report = readPanelState(new URLSearchParams(location.search)).report
  const result = useApi(signal => requested ? loadPrices(signal) : Promise.resolve(null), [requested])
  const legs = useApi(signal => requested ? loadLegs(report, signal) : Promise.resolve(null), [requested, report])
  useEffect(() => {
    if (!targeted || !ref.current) return
    ref.current.open = true
    setRequested(true)
    ref.current.scrollIntoView({ block: 'start' })
  }, [targeted])
  const prominent = variant === 'cot'
  return (
    <details ref={ref} id={POSITIONING_ANCHOR} open={prominent || undefined} data-variant={variant}
      className={`group min-w-0 scroll-mt-4 rounded-xl border bg-panel ${prominent ? 'border-accent/30' : 'border-edge'}`}
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className={prominent ? 'text-base font-semibold text-white' : 'text-[11px] font-bold uppercase tracking-[0.18em] text-foreground'}>
          <span className="mr-1 inline-block transition group-open:rotate-90">▸</span>Speculative Oil Positioning
          <a
            href={`#${POSITIONING_ANCHOR}`}
            onClick={event => event.stopPropagation()}
            aria-label="Link to this section"
            className="ml-2 text-[11px] font-normal text-muted opacity-0 transition group-hover:opacity-100 hover:text-accent-text"
          >#</a>
        </h2>
        <span className="text-[11px] text-muted">{SUMMARY}</span>
      </summary>
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : <Body prices={result.data} legSet={legs} />}
      </div>
    </details>
  )
}
