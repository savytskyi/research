import { memo, useMemo, useState } from 'react'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { formatDate, ordinal as formatOrdinalNumber } from '../../shared/lib/format'
import { positioningFlows, type LegResponses } from '../lib/positioningData'
import {
  flowCommentary, FLOW_SERIES, FLOW_SERIES_IDS, UNUSUAL_HIGH, UNUSUAL_LOW, WINDOWS,
  type FlowSeriesId, type Flows, type FlowWeek, type SeriesWeek
} from '../lib/positioningFlows'
import { LEGS, legReport, REPORTS, type CotReport, type LegId, type PositioningView } from '../lib/specPositioning'
import { netPositionText, weeklyFlowLabel } from '../../shared/lib/positioningTerms'
import { DataFreshness } from './DataFreshness'
import { level, signed } from '../lib/numbers'

// "Weekly change" mode of the managed-money chart on the Speculative Oil Positioning panel: the week-on-week change in
// net positioning, split into new longs, long liquidation, short covering and new shorts from the reported gross
// positions. Arithmetic: lib/positioningFlows.ts (on top of lib/positioningCategories.ts). Descriptive, not a signal.

type Range = '1y' | '3y' | '5y'
const RANGES: Array<{
  value: Range;
  label: string;
  weeks: number
}> = [
    {
      value: '1y',
      label: '1Y',
      weeks: 52
    },
    {
      value: '3y',
      label: '3Y',
      weeks: 156
    },
    {
      value: '5y',
      label: '5Y',
      weeks: 260
    }
  ]
/** Long side blue, short side orange (validated pair on rgb(var(--color-panel))); sign (above/below zero) separates added from cut. */
const LONG = '#3987e5'
const SHORT = '#d95926'
const NET = '#e2e8f0'
const BAND = '#8b98a8'
const COMPONENTS = [
  { key: 'newLongs', label: 'New longs', color: LONG, opacity: 0.9, note: 'reported gross longs rose' },
  { key: 'shortCovering', label: 'Short covering', color: SHORT, opacity: 0.9, note: 'reported gross shorts fell' },
  { key: 'longLiquidation', label: 'Long liquidation', color: LONG, opacity: 0.45, note: 'reported gross longs fell' },
  { key: 'newShorts', label: 'New shorts', color: SHORT, opacity: 0.45, note: 'reported gross shorts rose' }
] as const

const contracts = (v: number | null | undefined) => v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toLocaleString('en-US')}`
const ordinal = (v: number | null | undefined) => {
  if (v == null) return '—'
  // A value below 100 never rounds up to "100th" (the top of the window is (n − 1)/n).
  return formatOrdinalNumber(Math.min(Math.round(v), v < 100 ? 99 : 100))
}

function Radio<T extends string>({ label, options, value, onChange }: {
  label: string;
  options: Array<{
    value: T;
    label: string
  }>;
  value: T;
  onChange: (v: T) => void
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex rounded-md border border-edge p-0.5 text-[11px]">
      {options.map(o => (
        <button key={o.value} role="radio" aria-checked={o.value === value} onClick={() => onChange(o.value)}
          className={`rounded px-2 py-1 ${o.value === value ? 'bg-edge text-foreground' : 'text-muted hover:text-foreground'}`}>{o.label}</button>
      ))}
    </div>
  )
}

type Point = {
  week: string; date: string | null; index: number | null
  newLongs: number | null; shortCovering: number | null; longLiquidation: number | null; newShorts: number | null
  net: number | null; netContracts: number | null; low: number | null; high: number | null; unusual: number | null; flag: SeriesWeek['unusual']
  release: string | null
}

function chartPoints(flows: Flows, id: FlowSeriesId, weeks: number): Point[] {
  const rows = flows.rows
  if (!rows.length) return []
  const last = rows.at(-1)!.week
  const first = new Date(Date.parse(`${last}T00:00:00Z`) - (weeks - 1) * 7 * 86_400_000).toISOString().slice(0, 10)
  const byWeek = new Map(rows.map((r, i) => [r.week, i]))
  const out: Point[] = []
  // Every calendar report week, so a missing week is an empty slot rather than a bar moved next to its neighbour.
  for (let t = Date.parse(`${first}T00:00:00Z`); t <= Date.parse(`${last}T00:00:00Z`); t += 7 * 86_400_000) {
    const week = new Date(t).toISOString().slice(0, 10)
    const index = byWeek.get(week) ?? null
    const s = index == null ? null : rows[index].series[id]
    const c = s?.components
    out.push({
      week, date: index == null ? null : rows[index].date, index,
      newLongs: c?.newLongs ?? null, shortCovering: c?.shortCovering ?? null, longLiquidation: c?.longLiquidation ?? null, newShorts: c?.newShorts ?? null,
      net: s?.change?.net ?? null, netContracts: s?.change?.netContracts ?? null,
      low: s?.band?.low ?? null, high: s?.band?.high ?? null,
      unusual: s?.unusual ? s.change!.net : null, flag: s?.unusual ?? null,
      release: index == null ? null : rows[index].release
    })
  }
  return out
}

function PointTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: Point }> }) {
  const p = active ? payload?.[0]?.payload : null
  if (!p) return null
  if (p.index == null) return <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-amber shadow-panel">Week of {formatDate(p.week)}: no complete report for this view</div>
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="mb-1 font-semibold text-foreground">Week to {formatDate(p.date!)} <span className="font-normal text-muted">· est. published {p.release ? formatDate(p.release) : '—'}</span></p>
      {p.net == null ? <p className="text-muted">No complete report one week earlier: change not computed.</p> : <>
        <p><span
          className="mr-1 inline-block h-0.5 w-3 align-middle"
          style={{ background: NET }}
        />Net change <b className="font-mono">{signed(p.net, 1)} mb</b> <span className="font-mono text-muted">({contracts(p.netContracts)} contracts)</span></p>
        {COMPONENTS.map(c => <p key={c.key}><span
          className="mr-1 inline-block h-2 w-2 rounded-sm"
          style={{
            background: c.color,
            opacity: c.opacity
          }}
        />{c.label} <b className="font-mono">{signed(p[c.key], 1)} mb</b></p>)}
        {p.low != null ? <p className="text-muted">Unusual-move band {signed(p.low, 1)} / {signed(p.high, 1)} mb</p> : null}
        {p.flag ? <p className="font-semibold text-foreground">▲ Unusually large {p.flag}</p> : null}
      </>}
    </div>
  )
}

/** Ring marker for an unusually large week, drawn around the net-change point. */
function FlowChart({ points, selected, onSelect }: { points: Point[]; selected: number; onSelect: (week: string) => void }) {
  const values = points.flatMap(p => [
    (p.newLongs ?? 0) + (p.shortCovering ?? 0),
    (p.longLiquidation ?? 0) + (p.newShorts ?? 0),
    p.low,
    p.high
  ]).filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
  const extent = Math.max(10, ...values.map(Math.abs))
  const step = extent > 150 ? 50 : extent > 60 ? 25 : extent > 25 ? 10 : 5
  const lim = Math.ceil(extent / step) * step
  const sel = points.find(p => p.index === selected)
  const yearTicks = points.filter((p, i) => i === 0 || p.week.slice(0, 4) !== points[i - 1].week.slice(0, 4)).map(p => p.week)
  const monthly = points.length <= 60
  const ticks = monthly ? points.filter((p, i) => i === 0 || p.week.slice(0, 7) !== points[i - 1].week.slice(0, 7)).map(p => p.week) : yearTicks
  return (
    <div className="h-80">
      <RowsChart
        axisLabels={{ left: 'Weekly change, million bbl' }}
        rows={points}
        height="100%"
        legend={false}
        x={{ kind: 'category', value: 'week', ticks, tick: value => (monthly ? formatDate(value).slice(3) : value.slice(0, 4)) }}
        fixedAxis={{ left: [-lim, lim] }}
        formatAxis={{ left: v => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v)}` }}
        references={[{ value: 0, label: '', color: 'rgb(var(--color-edge))' }]}
        vertical={sel ? [{ at: sel.week, label: '', opacity: 0.5, dash: [2, 3] }] : []}
        series={[
          ...COMPONENTS.map(c => ({
            id: c.key,
            value: c.key,
            label: c.label,
            kind: 'bar' as const,
            stack: 'flow',
            color: c.color,
            opacity: c.opacity,
          })),
          {
            id: 'low',
            value: 'low',
            label: `${UNUSUAL_LOW}th percentile`,
            interpolation: 'step-after',
            color: BAND,
            dash: [4, 3],
            width: 1,
          },
          {
            id: 'high',
            value: 'high',
            label: `${UNUSUAL_HIGH}th percentile`,
            interpolation: 'step-after',
            color: BAND,
            dash: [4, 3],
            width: 1,
          },
          { id: 'net', value: 'net', label: 'Net change', kind: 'scatter', color: NET, dots: { shape: 'dash', radius: 4 } },
          {
            id: 'unusual',
            value: 'unusual',
            label: 'Unusually large',
            kind: 'scatter',
            color: NET,
            dots: { radius: 7, fill: 'none', stroke: NET, width: 2 },
          },
        ]}
        onSelect={point => onSelect(point.week)}
        tooltip={(row, _, entries) => <PointTooltip active payload={rowTooltipEntries(row, entries)} />}
      />
    </div>
  )
}

function Legend({ bandWindow }: { bandWindow: string | null }) {
  return (
    <ul className="flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-subtle" aria-label="Legend">
      {COMPONENTS.map(c => <li key={c.key}><span
        className="mr-1 inline-block h-2.5 w-2.5 rounded-sm align-middle"
        style={{
          background: c.color,
          opacity: c.opacity
        }}
      />{c.label} <span className="text-muted">({c.note})</span></li>)}
      <li><span className="mr-1 inline-block h-0.5 w-3 align-middle" style={{ background: NET }} />Net change (long Δ − short Δ)</li>
      <li><span
        className="mr-1 inline-block h-0 w-3 border-t border-dashed align-middle"
        style={{ borderColor: BAND }}
      />{UNUSUAL_LOW}th / {UNUSUAL_HIGH}th percentile of weekly changes{bandWindow ? ` (trailing ${bandWindow})` : ''}</li>
      <li><span
        className="mr-1 inline-block h-2.5 w-2.5 rounded-full border-2 align-middle"
        style={{ borderColor: NET }}
      />Unusually large week (outside the band)</li>
    </ul>
  )
}

function DecompositionTable({ row, flows, contractSize, report, basket }: {
  row: FlowWeek;
  flows: Flows;
  contractSize: number | null;
  report: CotReport;
  basket: string
}) {
  const line = (id: FlowSeriesId) => {
    const s = row.series[id]
    const c = s.components
    return (
      <tr key={id} className={`border-b border-edge/50 ${id === 'mm_oth' ? 'text-muted' : ''}`}>
        <th
          scope="row"
          className="py-1 pr-2 text-left font-normal"
        >
          {FLOW_SERIES[id].short}
          <span className="block text-[10px] text-muted">
            {FLOW_SERIES[id].official ? 'official category' : 'analyst sum, not official'}
          </span>
        </th>
        <td className="px-1.5 py-1 text-right font-mono">{level(s.long)}<span className="block text-[10px] text-muted">{signed(s.change?.long, 1)}</span></td>
        <td className="px-1.5 py-1 text-right font-mono">{level(s.short)}<span className="block text-[10px] text-muted">{signed(s.change?.short, 1)}</span></td>
        <td className="px-1.5 py-1 text-right font-mono text-foreground">{signed(s.net, 1)}</td>
        <td className="px-1.5 py-1 text-right font-mono text-foreground">
          {signed(s.change?.net, 1)}
          <span className="block text-[10px] text-muted">{contracts(s.change?.netContracts)} ct</span>
        </td>
        <td className="px-1.5 py-1 text-right font-mono">{signed(c?.newLongs, 1)}</td>
        <td className="px-1.5 py-1 text-right font-mono">{signed(c?.longLiquidation, 1)}</td>
        <td className="px-1.5 py-1 text-right font-mono">{signed(c?.shortCovering, 1)}</td>
        <td className="px-1.5 py-1 text-right font-mono">{signed(c?.newShorts, 1)}</td>
        <td className="px-1.5 py-1 text-left">
          {weeklyFlowLabel(
            s.change?.long,
            s.change?.short,
            s.change?.net
          )}
          {s.unusual ? <span className="block text-[10px] font-semibold text-foreground">▲ unusually large {s.unusual}</span> : null}
        </td>
      </tr>
    )
  }
  const spread = (k: 'mm' | 'oth' | 'sd', label: string) => (
    <tr key={k} className="border-b border-edge/50 text-muted">
      <th scope="row" className="py-1 pr-2 text-left font-normal">{label}</th>
      <td
        colSpan={2}
        className="px-1.5 py-1 text-right font-mono"
      >{level(row.spreads[k].level)} each side<span className="block text-[10px]">
          {signed(row.spreads[k].change, 1)}
        </span></td>
      <td className="px-1.5 py-1 text-right font-mono">0.0</td>
      <td className="px-1.5 py-1 text-right font-mono">0.0</td>
      <td colSpan={5} className="px-1.5 py-1 text-left">equal long and short by construction: no effect on net; not in any series above</td>
    </tr>
  )
  const nr = row.nonreportable
  const markets = flows.view === 'combined' ? (['wti', 'brent'] as const).filter(m => row.markets[m]) : []
  return (
    <div className="min-w-0 overflow-x-auto">
      <table className="w-full min-w-[58rem] text-[11px] text-subtle">
        <caption className="pb-1 text-left text-muted">
          {basket} · week to {formatDate(row.date)}{Object.keys(row.legDates).length > 1 ? ` (${Object.entries(row.legDates).map(([id, d]) => `${LEGS[id as LegId].label} ${formatDate(d!)}`).join(', ')})` : ''} · est. published {formatDate(row.release)}{row.available ? ` · first collected ${formatDate(row.available)}` : ''} · million bbl{contractSize ? ` (1 contract = ${contractSize.toLocaleString('en-US')} bbl)` : ''} · {REPORTS[report].text}
        </caption>
        <thead className="text-muted">
          <tr className="border-b border-edge">
            <th scope="col" className="py-1 pr-2 text-left font-normal">Series</th>
            {[
              'Long (Δ)',
              'Short (Δ)',
              'Net',
              'Δ net',
              'New longs',
              'Long liquidation',
              'Short covering',
              'New shorts'
            ].map(h => <th
              key={h}
              scope="col"
              className="px-1.5 py-1 text-right font-normal"
            >
              {h}
            </th>)}
            <th scope="col" className="px-1.5 py-1 text-left font-normal">Position change</th>
          </tr>
        </thead>
        <tbody>
          {FLOW_SERIES_IDS.map(line)}
          {spread('mm', 'MM spreading')}
          {spread('oth', 'OTH spreading')}
          {spread('sd', 'Swap dealer spreading')}
          <tr className="text-muted">
            <th scope="row" className="py-1 pr-2 text-left font-normal">Non-reportables</th>
            <td className="px-1.5 py-1 text-right font-mono">{level(nr.long)}<span className="block text-[10px]">{signed(nr.change?.long, 1)}</span></td>
            <td className="px-1.5 py-1 text-right font-mono">{level(nr.short)}<span className="block text-[10px]">{signed(nr.change?.short, 1)}</span></td>
            <td className="px-1.5 py-1 text-right font-mono">{signed(nr.net, 1)}</td>
            <td className="px-1.5 py-1 text-right font-mono">{signed(nr.change?.net, 1)}</td>
            <td colSpan={5} className="px-1.5 py-1 text-left">below reporting thresholds, never classified by trader type; not in any series above</td>
          </tr>
        </tbody>
      </table>
      {markets.length ? <p className="mt-1 text-[10px] leading-4 text-muted">
        By market, Δ net: {markets.map(m => `${m === 'wti' ? 'WTI' : 'Brent'} ${FLOW_SERIES_IDS.map(id => `${FLOW_SERIES[id].short} ${signed(row.markets[m]![id].change, 1)}`).join(', ')}`).join(' · ')} mb.
        In a WTI + Brent basket the components come from the summed long and short, so a long added in one market and
          cut in the other nets out here; the per-market views show each market's own split.
      </p> : null}
    </div>
  )
}

function PercentileTable({ row }: { row: FlowWeek }) {
  const cells = (pct: Record<string, number | null>) => WINDOWS.map(w => <td key={w.id} className="px-1.5 py-1 text-right font-mono">{ordinal(pct[w.id])}</td>)
  return (
    <div className="min-w-0 overflow-x-auto">
      <table className="w-full min-w-[46rem] text-[11px] text-subtle">
        <caption className="pb-1 text-left text-muted">Point-in-time percentiles (share of weeks lower) over the trailing 3 months, 1 year and 5 years · "—" = not enough complete weeks</caption>
        <thead className="text-muted">
          <tr className="border-b border-edge">
            <th scope="col" className="py-1 pr-2 text-left font-normal">Series</th>
            <th scope="col" colSpan={3} className="px-1.5 py-1 text-center font-normal">Net level</th>
            <th scope="col" colSpan={3} className="px-1.5 py-1 text-center font-normal">Weekly net change</th>
            <th scope="col" colSpan={3} className="px-1.5 py-1 text-center font-normal">Gross shorts</th>
            <th scope="col" className="px-1.5 py-1 text-left font-normal">Direction</th>
          </tr>
          <tr className="border-b border-edge">
            <th />
            {[0, 1, 2].flatMap(g => WINDOWS.map(w => <th key={`${g}${w.id}`} scope="col" className="px-1.5 py-0.5 text-right font-normal">{w.label}</th>))}
            <th />
          </tr>
        </thead>
        <tbody>
          {FLOW_SERIES_IDS.map(id => {
            const s = row.series[id]
            return (
              <tr key={id} className="border-b border-edge/50">
                <th scope="row" className="py-1 pr-2 text-left font-normal">{FLOW_SERIES[id].short}</th>
                {cells(s.pct.net)}{cells(s.pct.change)}{cells(s.pct.short)}
                <td className="px-1.5 py-1 text-left">{netPositionText(s.net === 0 ? 0 : Math.round(s.net * 10) / 10, 'mb')}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="mt-1 text-[10px] leading-4 text-muted">
        A low net-level percentile says net exposure is low for this window; the direction column, from the sign of
        net, says whether it is net long or net short. Windows need {WINDOWS.map(w => `${w.min} of ${w.weeks}`).join(', ')} weeks.
      </p>
    </div>
  )
}

function Notes({ flows, contractSize, report, basket }: { flows: Flows; contractSize: number | null; report: CotReport; basket: string }) {
  return (
    <details className="text-[11px] leading-4 text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">Method, coverage and conversion</summary>
      <div className="mt-2 space-y-1.5">
        <p><b className="text-subtle">Coverage ({basket}):</b> {flows.legs.map(id => `${LEGS[id].label} (${legReport(
          id,
          report
        )})`).join(' + ')}; {report === 'combined'
          ? 'disaggregated futures-and-options combined reports: options enter as delta-adjusted futures equivalents and the futures positions are already inside, so nothing is added from the futures-only reports. A combined weekly change also moves when option deltas change with price, without any trade'
          : 'disaggregated futures-only reports; options excluded'}. Only like categories are added, within the same Monday–Sunday reporting week; a week any leg lacks is left out and no change is computed across it{flows.gaps.length ? ` (gaps: ${flows.gaps.slice(-6).join(', ')}${flows.gaps.length > 6 ? ', …' : ''})` : ''}.</p>
        <p><b className="text-subtle">Units:</b> million barrels = Σ contracts × each leg's contract size from its report's contract units / 10⁶. {contractSize ? `Every leg here is ${contractSize.toLocaleString('en-US')} bbl per contract, so contracts are added directly (1 mb = ${(1e6 / contractSize).toLocaleString('en-US')} contracts).` : 'The legs have different contract sizes, so contracts are not added; only barrels are shown.'}</p>
        <p><b className="text-subtle">Reported positions, not proven trades:</b> the bars split the net change by the change in the category's <i>reported</i> gross long and gross short. "New longs" / "long liquidation" name a rise / fall in reported gross longs; "new shorts"
          / "short covering" a rise / fall in reported gross shorts. Each trader's long and short are netted before
          reporting, traders can be reclassified, and one firm buying while another sells is invisible, so these are
          changes in reported positions, not observed trades.{report === 'combined' ? ' In the combined report an option position is counted as its delta-adjusted futures equivalent, so a move in price or volatility changes the reported long or short without any trade; the liquidation / covering reading is therefore an interpretation, not a measurement.' : ''} "Primarily" means one side explains at least two thirds of the gross movement in the direction of the net change.</p>
        <p><b className="text-subtle">Categories kept apart:</b> managed money (MM) and other reportables (OTH) are the official categories; MM + OTH is their sum, an analyst
          aggregate. Spread positions and non-reportables are shown on their own rows and never added to any of the three series.</p>
        <p><b className="text-subtle">Unusual weeks:</b> net change beyond the {UNUSUAL_LOW}th / {UNUSUAL_HIGH}th percentile value of weekly net changes over the trailing 5 years (1 year until 5 years exist), up to and including
          that week. This describes size relative to history; it is not a trading signal. The positioning research on
          this page found no robust predictive power for COT positioning.</p>
        <p><b className="text-subtle">Dates:</b> Weekly comparisons use final scheduled positions. CFTC normally releases Monday and Wednesday positions on Wednesday and Friday at 15:30 ET. ICE normally releases Tuesday positions on Friday at 18:30 London time. Holidays can change these dates. The estimated
          publication shown is the stored release estimate, and freshness / overdue state follows the shared COT release calendar shown above the chart.</p>
      </div>
    </details>
  )
}

/** Memoized: re-renders only when its legs, coverage, split, report or basket change (not on unrelated selectors). */
export const WeeklyPositionChange = memo(function WeeklyPositionChange({ legs, includeIceWti, view, report = 'futures', basket }: {
  legs: LegResponses;
  includeIceWti: boolean;
  view: PositioningView;
  report?: CotReport;
  basket: string
}) {
  const [series, setSeries] = useState<FlowSeriesId>('mm')
  const [range, setRange] = useState<Range>('1y')
  const [picked, setPicked] = useState<string | null>(null)
  // Built once per loaded report, coverage and split, and shared with both pages (lib/positioningData.ts).
  const built = positioningFlows(legs, includeIceWti, view)
  const flows = built.value
  const latest = flows?.rows.length ? flows.rows.length - 1 : -1
  const pickedIndex = flows && picked ? flows.rows.findIndex(r => r.week === picked) : -1
  const index = pickedIndex >= 0 ? pickedIndex : latest
  const weeks = RANGES.find(r => r.value === range)!.weeks
  const points = useMemo(() => flows && flows.rows.length ? chartPoints(flows, series, weeks) : [], [flows, series, weeks])
  if (!flows) return <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">Weekly position change unavailable: {built.error}</div>
  if (!flows.rows.length) return <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">No complete week with every category for this selection. Re-run {report === 'combined' ? 'cftc/43_sync_combined.py' : 'cftc/41_cl_nymex.py'} and cftc/42_brent_ice.py.</div>
  const row = flows.rows[index]
  const s = row.series[series]
  const commentary = flowCommentary(flows.rows, index, series, basket, formatDate, report)
  return (
    <section className="space-y-3" aria-label="Weekly change in net positioning">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">Weekly change in net positioning · {basket} · {REPORTS[report].label}</h3>
          <DataFreshness sources={REPORTS[report].sources} />
          <p className="text-[11px] text-muted">{FLOW_SERIES[series].label} ({FLOW_SERIES[series].note}) · week-on-week change split by the change in reported gross longs and shorts · {REPORTS[report].text}{report === 'combined' ? ' (futures-equivalent: options delta-adjusted)' : ''} · million barrels. Click a week to describe it.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Radio label="Category" options={FLOW_SERIES_IDS.map(id => ({ value: id, label: FLOW_SERIES[id].short }))} value={series} onChange={setSeries} />
          <Radio label="Range" options={RANGES} value={range} onChange={setRange} />
        </div>
      </div>
      {flows.ahead.length ? <p className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
        {flows.ahead.map(a => `${a.market === 'wti' ? 'WTI' : 'Brent'} already reported ${formatDate(a.date)}`).join('; ')}; the {basket} change for that week is shown once the other market reports.
      </p> : null}
      <div className="rounded-lg border border-edge bg-ink/40 px-3 py-2 text-[11px] leading-4 text-subtle">
        {pickedIndex >= 0 && index !== flows.rows.length - 1 ? <p className="mb-1 text-muted">Showing the selected week · <button
          className="text-accent-text hover:underline"
          onClick={() => setPicked(null)}
        >back to latest ({formatDate(flows.rows.at(-1)!.date)})</button></p> : null}
        {commentary.map(t => <p key={t}>{t}</p>)}
        <p className="mt-1 text-[10px] text-muted">Changes in reported gross longs and shorts, not proven trader transactions{report === 'combined' ? '; in the combined report option deltas can change the reported position without a trade' : ''}. Describes positioning; it is not a forecast or trading signal.</p>
      </div>
      <Legend bandWindow={s.band ? s.band.window.toUpperCase() : null} />
      <FlowChart points={points} selected={index} onSelect={week => { if (flows.rows.some(r => r.week === week)) setPicked(week) }} />
      <DecompositionTable row={row} flows={flows} contractSize={flows.barrelsPerContract} report={report} basket={basket} />
      <PercentileTable row={row} />
      <Notes flows={flows} contractSize={flows.barrelsPerContract} report={report} basket={basket} />
    </section>
  )
})
