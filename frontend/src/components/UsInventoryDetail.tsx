import { storePreference } from '../lib/browserPreferences.ts'
import { CompactSegmented } from './Controls'
import { useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import { ordinal } from '../lib/inventoryIntel'
import {
  AVERAGE_COLOR, CURRENT_COLOR, DEFAULT_HISTORY, HISTORY_PRESETS, MIDDLE_DISTILLATE_IDS, chartScale, comparisonRows, detailRows, equalSpanDomains,
  formatKb, formatMbFromKb, historySelection, isHistoryPreset, latestRow, latestStats, legendEntries, lineStyle, monthName, monthTicks, referenceLabel,
  totalPetroleumStats, weekAxis, withRange, type DetailRow, type HistoryPreset, type HistorySelection, type LineStyle
} from '../lib/usInventoryDetail'
import { ErrorState, LoadingState } from './LoadingState'
import type { UsDetailChart, UsInventoryDetail } from '../../shared/types/inventoryIntel'
import { DataFreshness } from './DataFreshness'
import { StatsStrip } from './StatsStrip'

// US Petroleum Inventory Detail on Market Pulse: seasonal charts of US crude and product stocks from
// stored EIA weekly stocks. Collapsed by default and loaded only when opened (/api/inventory-intel/us_detail).
// Total petroleum (EIA crude oil + all petroleum products, WTTSTUS1) is a separate group from Big Four and is labelled so
// in every title, legend and tooltip.

const TOTAL_SCOPE = 'Total petroleum: crude oil + all petroleum products (EIA total stocks).'
const TOTAL_SOURCES = ['eia_petroleum', 'eia_weekly']
// Distillate (WDISTUS1) is collected by eia_weekly, kerosene-type jet fuel (WKJSTUS1) by eia_petroleum.
const MIDDLE_SOURCES = ['eia_weekly', 'eia_petroleum']
type Scale = 'fit' | 'equal'

const WEEK_TICKS = [1, 5, 9, 13, 17, 21, 25, 29, 33, 37, 41, 45, 49, 53]

function DetailTooltip({ active, payload, chart, scale, sel }: {
  active?: boolean;
  payload?: Array<{ payload: DetailRow }>;
  chart: UsDetailChart;
  scale: number;
  sel: HistorySelection
}) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const fmt = (v: unknown) => typeof v !== 'number' ? '—' : chart.unit === 'kt' ? `${formatKb(v)} kt` : scale === 1 ? `${formatKb(v)} kb` : `${formatMbFromKb(v * scale)} mb`
  // Only the drawn years, newest first; with decades drawn the list wraps into three narrow columns.
  const years = [...sel.shown].reverse()
  const total = chart.group === 'total_petroleum'
  const ref = referenceLabel(chart)
  return (
    <div className={`${years.length > 16 ? 'max-w-xl text-[10px]' : 'max-w-sm text-[11px]'} rounded border border-edge bg-panel px-2.5 py-2 text-subtle shadow-panel`}>
      {total ? <p className="mb-0.5 text-[10px] text-amber">{chart.includes_spr ? 'Including SPR' : 'Excluding SPR'} · {TOTAL_SCOPE}</p> : null}
      <p className="font-semibold text-foreground">{row.edge ? `Week ${row.week} (${row.label})` : `Week ${row.week} · ${row.label}`}</p>
      <div className={`mt-1 grid gap-x-3 ${years.length > 16 ? 'grid-cols-3' : years.length > 8 ? 'grid-cols-2' : ''}`}>
        {years.map(y => (
          <p key={y} className={`flex justify-between gap-2 ${y === sel.current ? 'font-semibold text-foreground' : ''}`}>
            <span><span className="mr-1 inline-block h-2 w-2 rounded-sm align-middle" style={{ background: lineStyle(chart, y, sel).color }} />{y}
              {row.periods[String(y)] ? <span className="text-muted"> {row.periods[String(y)].slice(5)}</span> : null}</span>
            <b className="font-mono font-normal">{fmt(row[`y${y}`])}</b>
          </p>
        ))}
      </div>
      <p className="mt-1 text-muted">{ref} average: {fmt(row.average)}</p>
      {sel.band ? <p className="text-muted">{ref} range: {row.range ? `${fmt(row.range[0])} – ${fmt(row.range[1])}` : '—'}</p> : null}
    </div>
  )
}

function TradingContext({ chart }: { chart: UsDetailChart }) {
  const l = chart.latest
  if (!l) return null
  // Same unit as the chart's axis: thousand barrels for Big Four, million barrels for the month charts.
  const kb = chart.group === 'big_four'
  const fmt = (v: number, signed = false) => kb ? `${formatKb(v, signed)} kb` : `${formatMbFromKb(v, signed)} mb`
  return (
    <p className="text-[10px] leading-4 text-muted">
      Week ending <b className="font-mono text-subtle">{l.period}</b>{l.released_at ? <> (released {formatDate(l.released_at.slice(0, 10))})</> : null}:{' '}
      <b className="font-mono text-subtle">{fmt(l.value)}</b>
      {' · '}w/w {l.change == null ? <span title="No observation for the exact prior week">—</span> : <span className="font-mono">{fmt(l.change, true)}</span>}
      {' · '}vs {chart.average_years?.length}y avg {l.deviation == null ? <span title={l.average_reason ?? ''}>—</span>
        : <span className="font-mono">
          {fmt(
            l.deviation,
            true
          )}
          {l.deviation_pct != null ? ` (${l.deviation_pct > 0 ? '+' : ''}${l.deviation_pct.toFixed(1)}%)` : ''}
        </span>}
      {' · '}seasonal pct {l.percentile == null ? <span title={l.percentile_reason ?? ''}>—</span> : <span
        className="font-mono"
        title={l.percentile_basis ?? ''}
      >
        {ordinal(l.percentile)}
      </span>}
    </p>
  )
}

type ChartProps = { chart: UsDetailChart; height: string; axis?: { domain: [number, number]; ticks: number[] }; history: HistoryPreset }

/** One seasonal chart (also used by the regional product inventories panel). */
export function SeasonalChart(props: ChartProps) {
  const { chart } = props
  if (!chart.available) return <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
    <p className="font-semibold">
      {chart.title}
    </p>
    <p>Unavailable: {chart.reason}</p>
  </div>
  return <AvailableChart {...props} />
}

function AvailableChart({ chart, height, axis, history }: ChartProps) {
  const bigFour = chart.group === 'big_four'
  const total = chart.group === 'total_petroleum'
  const middle = chart.group === 'middle_distillates'
  const week = weekAxis(chart)
  const scale = chartScale(chart)
  // Rows carry every stored year; the preset only picks which keys become lines, so the x slots (and week 53) never move.
  const rows = useMemo(() => detailRows(chart, scale), [chart, scale])
  const sel = historySelection(chart, history)
  const current = sel.current
  const here = latestRow(rows, current)
  const xKey = week ? 'week' : 'slot'
  return (
    <figure className="min-w-0 space-y-1">
      <figcaption className="text-[11px] font-semibold leading-4 text-foreground">
        {chart.title}
        {middle ? <span className="block font-normal text-muted">EIA {chart.formula} · million barrels</span> : null}
        {total ? <span className="block font-normal text-muted">{chart.includes_spr ? 'EIA WTTSTUS1, SPR included once' : 'EIA WTTSTUS1 − WCSSTUS1 (= EIA WTESTUS1), SPR excluded'} · million barrels · week of year</span> : null}
      </figcaption>
      {total ? <StatsStrip items={totalPetroleumStats(chart)} columns="grid-cols-2 sm:grid-cols-4" /> : null}
      {/* Big Four: the latest observation leads (level, w/w, vs five-year average, percentile vs the prior five years). */}
      {bigFour ? <StatsStrip items={latestStats(chart)} columns="grid-cols-2 xl:grid-cols-4" /> : null}
      <div className={height}>
        <RowsChart
          rows={rows}
          height="100%"
          legend={false}
          x={
            week
              ? { kind: 'numeric', value: 'week', ticks: WEEK_TICKS }
              : { kind: 'category', value: 'slot', ticks: monthTicks(rows), tick: monthName }
          }
          domain={{ left: axis?.domain }}
          yTicks={{ left: axis?.ticks }}
          formatAxis={{
            left: value => (bigFour ? formatKb(value) : value.toLocaleString('en-US', { maximumFractionDigits: 0 })),
          }}
          series={[
            ...(sel.band
              ? [
                  {
                    id: 'range',
                    value: 'range',
                    label: '5-year range',
                    kind: 'area' as const,
                    fill: AVERAGE_COLOR,
                    fillOpacity: 0.12,
                  },
                ]
              : []),
            ...sel.prior.map(y => {
              const { color, width, dash, opacity } = lineStyle(chart, y, sel)
              return { id: `y${y}`, value: `y${y}`, label: String(y), color, width, dash: parseChartDash(dash), opacity }
            }),
            {
              id: 'average',
              value: 'average',
              label: `${chart.average_years?.length}-year average`,
              color: AVERAGE_COLOR,
              width: bigFour || sel.band ? 2 : 1.5,
              dash: bigFour || sel.band ? undefined : [2, 3],
            },
            {
              id: `y${current}`,
              value: `y${current}`,
              label: String(current),
              color: CURRENT_COLOR,
              width: lineStyle(chart, current, sel).width,
            },
          ]}
          points={
            here
              ? [
                  {
                    at: here[xKey] as string | number,
                    value: here[`y${current}`] as number,
                    label: '',
                    radius: 4,
                    fill: CURRENT_COLOR,
                    stroke: 'rgb(var(--color-panel))',
                    width: 2,
                  },
                ]
              : []
          }
          tooltip={(row, _, entries) => (
            <DetailTooltip chart={chart} scale={scale} sel={sel} active payload={rowTooltipEntries(row, entries)} />
          )}
        />
      </div>
      <Legend chart={chart} sel={sel} />
      {/* Big Four and the range groups carry their latest week in a strip or table above the chart. */}
      {withRange(chart) || bigFour ? null : <TradingContext chart={chart} />}
    </figure>
  )
}

function Legend({ chart, sel }: { chart: UsDetailChart; sel: HistorySelection }) {
  const bigFour = chart.group === 'big_four'
  const swatch = (s: Pick<LineStyle, 'color' | 'width' | 'dash'> & { opacity?: number }) =>
    <svg
      width="16"
      height="6"
      aria-hidden
      className="mr-1 inline-block align-middle"
    >
      <line
        x1="0"
        y1="3"
        x2="16"
        y2="3"
        stroke={s.color}
        strokeOpacity={s.opacity ?? 1}
        strokeWidth={Math.max(
          s.width,
          1.25
        )}
        strokeDasharray={s.dash ? '4 2' : undefined}
      />
    </svg>
  return (
    <ul className={`flex flex-wrap gap-x-2.5 gap-y-0.5 ${bigFour ? 'text-[11px]' : 'text-[9px]'} text-muted`}>
      {legendEntries(chart, sel).map(e => {
        if (e.kind === 'year') return <li key={e.year} className={e.current ? 'font-semibold text-foreground' : ''}>{swatch(e.style)}{e.year}</li>
        if (e.kind === 'ramp') return <li key="ramp" title={`${e.count} years, one thin line each; older years darker`}>
          <span
            aria-hidden
            className="mr-1 inline-block h-1.5 w-6 rounded-sm align-middle"
            style={{ background: `linear-gradient(90deg, ${e.colors[0]}, ${e.colors[1]})` }}
          />{e.from}–{e.to} ({e.count} yrs)</li>
        if (e.kind === 'average') return <li key="avg">{swatch({
          color: AVERAGE_COLOR,
          width: 2,
          dash: bigFour || sel.band ? undefined : '2 3'
        })}{e.years.length}-yr avg ({e.years[0]}–{e.years.at(-1)})</li>
        if (e.kind === 'no_reference') return <li
          key="noref"
          className="text-amber/80"
          title="Every reference year must hold the aligned week; the stored history is shorter"
        >no {e.years.length}-yr avg or range ({e.years[0]}–{e.years.at(-1)}): history too short</li>
        if (e.kind === 'range') return <li key="range"><span
          aria-hidden
          className="mr-1 inline-block h-2 w-4 rounded-sm align-middle"
          style={{
            background: AVERAGE_COLOR,
            opacity: 0.25
          }}
        />{e.years.length}-yr range</li>
        return <li
          key="missing"
          className="text-amber/80"
          title="Calendar years in the selected window with no stored week: left out, not replaced"
        >no data: {e.years.join(', ')}</li>
      })}
    </ul>
  )
}

/** History overlay picker shared by every section. States the fixed reference window so it is clear the overlay does not
 * move averages, ranges or percentiles. */
function HistoryControl({ value, onChange, reference }: { value: HistoryPreset; onChange: (value: HistoryPreset) => void; reference: string }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <div role="group" aria-label="Historical years drawn" className="inline-flex rounded-lg border border-edge bg-ink/40 p-0.5">
        {HISTORY_PRESETS.map(o => <button
          key={o.id}
          type="button"
          title={o.title}
          aria-pressed={value === o.id}
          onClick={() => onChange(o.id)}
          className={`rounded-md px-2 py-0.5 text-[11px] font-semibold transition ${value === o.id ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
        >
          {o.label}
        </button>)}
      </div>
      {reference ? <span
        className="text-[10px] text-muted"
        title="The average, range, deviation and percentile always use this window, whichever years are drawn"
      >avg · range · pct: {reference} (fixed)</span> : null}
    </div>
  )
}

const HISTORY_KEY = 'us-inventory-detail:history:'
/** Per-section preset, remembered in this browser only (a convenience; the page works without storage). */
function useHistoryPreset(section: string): [HistoryPreset, (value: HistoryPreset) => void] {
  const [value, setValue] = useState<HistoryPreset>(() => {
    try {
      const v = window.localStorage.getItem(HISTORY_KEY + section)
      return isHistoryPreset(v) ? v : DEFAULT_HISTORY
    } catch {
      return DEFAULT_HISTORY
    }
  })
  return [value, (next: HistoryPreset) => {
    setValue(next)
    try {
      storePreference(HISTORY_KEY + section, next)
    } catch { /* storage unavailable: keep the in-memory choice */ }
  }]
}

function SectionHead({ title, history, onHistory, reference, children }: {
  title: string;
  history: HistoryPreset;
  onHistory: (v: HistoryPreset) => void;
  reference: string;
  children?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="text-[10px] font-bold uppercase tracking-[0.16em] text-muted">{title}</h3>
      <div className="flex flex-wrap items-center gap-2"><HistoryControl value={history} onChange={onHistory} reference={reference} />{children}</div>
    </div>
  )
}

const scaleOptions: Array<{ value: Scale; label: string; title: string }> = [
    { value: 'fit', label: 'Fit each', title: 'Each chart scaled to its own data' },
    { value: 'equal', label: 'Same mb scale', title: 'Every chart spans the same number of million barrels, so equal moves have equal height' }]

/** Jet fuel, distillate and their sum: one comparison table (latest week, all in mb) above three charts on one month axis. */
function MiddleDistillates({ charts }: { charts: UsDetailChart[] }) {
  const [scale, setScale] = useState<Scale>('fit')
  const [history, setHistory] = useHistoryPreset('middle_distillates')
  const rows = comparisonRows(charts)
  const axes = useMemo(() => {
    const available = charts.filter(c => c.available)
    return equalSpanDomains(Object.fromEntries(available.map(c => [c.id, detailRows(c, chartScale(c))])), 10,
      Object.fromEntries(available.map(c => [c.id, historySelection(c, history).shown])))
  }, [charts, history])
  const avg = charts.find(c => c.available)?.average_years ?? []
  const latest = charts.find(c => c.latest)?.latest
  const span = avg.length ? `${avg[0]}–${avg.at(-1)}` : ''
  const head = ['', 'Stocks', 'w/w', 'y/y', `vs ${span} avg`, `${span} range`, '5-yr pct']
  return (
    <section className="space-y-2">
      <SectionHead title="U.S. jet fuel and distillate inventories · million barrels · month of year" history={history} onHistory={setHistory} reference={span}>
        <CompactSegmented label="Y-axis scale" options={scaleOptions} value={scale} onChange={setScale} />
      </SectionHead>
      <DataFreshness sources={MIDDLE_SOURCES} />
      {rows.length ? <div className="overflow-x-auto rounded-lg border border-edge">
        <table className="w-full min-w-[34rem] text-right text-[11px] tabular-nums">
          <caption className="px-2 pt-1.5 text-left text-[10px] text-muted">Week ending <b className="font-mono text-subtle">
            {latest?.period}
          </b>{latest?.released_at ? <> (released {formatDate(latest.released_at.slice(
            0,
            10
          ))})</> : null} · million barrels · year on year against the aligned week a year earlier; range and percentile over {span}</caption>
          <thead>
            <tr className="text-[10px] uppercase tracking-[0.08em] text-muted">
              {head.map((h, i) => <th
                key={i}
                className={`px-2 py-1 font-semibold ${i === 0 ? 'text-left' : ''}`}
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>{rows.map(r => (
            <tr key={r.id} className={`border-t border-edge ${r.id === 'distillate_jet' ? 'font-semibold text-foreground' : 'text-subtle'}`}>
              <th
                scope="row"
                className="px-2 py-1 text-left font-semibold"
                title={r.formula}
              >{r.label} <span className="font-mono text-[10px] font-normal text-muted">
                  {r.formula}
                </span></th>
              {[
                r.level,
                r.change,
                r.yearChange,
                r.deviation,
                r.range,
                r.percentile
              ].map((cell, i) => <td
                key={i}
                className="px-2 py-1 font-mono"
                title={cell.title}
              >
                {cell.value}
              </td>)}
            </tr>
          ))}</tbody>
        </table>
      </div> : null}
      <div className="grid gap-x-4 gap-y-5 lg:grid-cols-3">
        {charts.map(c => <SeasonalChart
          key={c.id}
          chart={c}
          height="h-60"
          axis={scale === 'equal' ? axes[c.id] : undefined}
          history={history}
        />)}
      </div>
      <p className="text-[10px] leading-4 text-muted">The current year is green and the previous year blue; the history picker adds the previous 5 or 10 calendar years or
        every stored year as thin muted lines (older years darker). The {span} average and min–max range of the aligned week stay fixed whichever years are drawn. Distillate + jet is WDISTUS1 +
        WKJSTUS1 for the same week: EIA publishes no combined series, and the two categories do not overlap
        (distillate is diesel and heating oil of every sulfur grade; kerosene-type jet fuel is reported separately;
        naphtha-type jet and non-jet kerosene are in neither). “Same mb scale” gives all three charts the same y-axis
        span, so a 1 mb move has the same height in each.</p>
    </section>
  )
}

function Body({ data }: { data: UsInventoryDetail }) {
  const bigFour = data.charts.filter(c => c.group === 'big_four')
  const seasonal = data.charts.filter(c => c.group === 'seasonal')
  const middle = MIDDLE_DISTILLATE_IDS.map(id => data.charts.find(c => c.id === id && c.group === 'middle_distillates')).filter(c => c != null)
  const total = ['petroleum_ex_spr', 'petroleum_incl_spr'].map(id => data.charts.find(c => c.id === id && c.group === 'total_petroleum')).filter(c => c != null)
  const [bigFourHistory, setBigFourHistory] = useHistoryPreset('big_four')
  const [totalHistory, setTotalHistory] = useHistoryPreset('total_petroleum')
  const [seasonalHistory, setSeasonalHistory] = useHistoryPreset('seasonal')
  const reference = referenceLabel(data.charts.find(c => c.available) ?? data.charts[0])
  const unplaced = [...new Set(data.charts.flatMap(c => c.unplaced ?? []))]
  const missing = [...new Set(data.charts.flatMap(c => c.missing_weeks ?? []))]
  return (
    <div className="space-y-5 px-4 py-3">
      <section className="space-y-2">
        <SectionHead
          title="Selected U.S. petroleum stocks · thousand barrels · week of year"
          history={bigFourHistory}
          onHistory={setBigFourHistory}
          reference={reference}
        />
        <DataFreshness sources={['eia_weekly']} />
        <div className="grid gap-5 lg:grid-cols-2">{bigFour.map(c => <SeasonalChart key={c.id} chart={c} height="h-80" history={bigFourHistory} />)}</div>
      </section>
      {total.length ? <section className="space-y-2">
        <SectionHead
          title="Total U.S. petroleum inventories · million barrels · week of year"
          history={totalHistory}
          onHistory={setTotalHistory}
          reference={reference}
        />
        <p className="text-[10px] leading-4 text-muted">EIA's crude oil and petroleum products total: crude plus <em>every</em> product, including fuel ethanol, residual fuel, propane/propylene, other oils and unfinished oils. The current year
          is green, the previous year blue, with the {data.average_years}-year average and range; history back to {total.find(c => c.available)?.years?.[0] ?? data.first_year} is available from the picker.</p>
        <DataFreshness sources={TOTAL_SOURCES} />
        <div className="grid gap-5 lg:grid-cols-2">{total.map(c => <SeasonalChart key={c.id} chart={c} height="h-80" history={totalHistory} />)}</div>
      </section> : null}
      {middle.length ? <MiddleDistillates charts={middle} /> : null}
      <section className="space-y-2">
        <SectionHead
          title="US inventories by year · million barrels · month of year"
          history={seasonalHistory}
          onHistory={setSeasonalHistory}
          reference={reference}
        />
        <DataFreshness sources={['eia_weekly']} />
        <div className="grid gap-x-4 gap-y-5 md:grid-cols-2 xl:grid-cols-3">
          {seasonal.map(c => <SeasonalChart
            key={c.id}
            chart={c}
            height="h-52"
            history={seasonalHistory}
          />)}
        </div>
      </section>
      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer font-semibold text-accent-text">Definitions, EIA series and coverage</summary>
        <table className="mt-2 w-full text-left">
          <thead>
            <tr>
              {[
                'Chart',
                'Definition (same week ending)',
                'SPR',
                'History'
              ].map(h => <th
                key={h}
                className="py-1 pr-3 font-semibold"
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>{data.charts.map(c => (
            <tr key={c.id} className="border-t border-edge align-top">
              <td className="py-1 pr-3 text-subtle">{c.title}</td>
              <td className="py-1 pr-3 font-mono">{c.formula}{c.note ? <p className="font-sans">{c.note}</p> : null}</td>
              <td className="py-1 pr-3">{c.includes_spr ? 'included once' : 'excluded'}</td>
              <td className="py-1 pr-3 font-mono">{c.available ? `${c.history_start} – ${c.latest?.period}` : c.reason}</td>
            </tr>
          ))}</tbody>
        </table>
        <ul className="mt-2 space-y-0.5">
          {data.sources.map(s => <li key={s.key}><a
            href={s.source_url ?? undefined}
            target="_blank"
            rel="noreferrer"
            className="font-mono text-accent-text hover:underline"
          >
            {s.series_id}
          </a> {s.title ?? s.label}{s.includes_spr ? ' (includes SPR)' : ''}: {s.start ?? '—'} – {s.end ?? '—'}</li>)}
        </ul>
      </details>
      <div className="space-y-1 text-[10px] leading-4 text-muted">
        <p>Each year's line uses its own EIA week endings, matched to the {data.charts.find(c => c.available)?.years?.at(-1)} week ending nearest the same calendar date (± 3 days), the Inventory Intelligence alignment; an older year's 53rd
          week is drawn at week 53 (the same slot in every history view, so switching the picker never shifts a week).
          The current year stops at the latest observation. The {data.average_years}-year average is the mean of the aligned week in each of the prior {data.average_years} years; a week without all of them has no average. Week endings are observation dates; release dates are the WPSR
          publication (Wednesday 10:30 ET, or the recorded holiday time).</p>
        <p>A week that any component lacks is left out and breaks the line; nothing is interpolated.
          {missing.length ? ` Missing weeks since ${data.first_year}: ${missing.join(', ')}.` : ` No component week is missing since ${data.first_year}.`}
          {' '}History picker: 5-yr range draws only the current year, the {data.average_years}-year average and its min–max band; Last 5 / Last 10 add each of the previous 5 or 10 calendar years (a year without
            data is listed, not replaced by an older one); All draws every stored year back to {data.first_year}. It changes only which lines are drawn: the average, range, deviation and percentile always use the {reference} reference window.
          {unplaced.length ? ` Not drawn (falls between two aligned weeks in a leap year): ${unplaced.join(', ')}.` : ''}</p>
        <p>Values are the currently stored EIA vintage (later revisions included), not first-release figures. Trading context (w/w change, deviation from the {data.average_years}-year average, same-season percentile: the latest week ranked against the aligned week ± 2 weeks in each of the {data.average_years} completed calendar years before it, nothing from its own year) uses the same alignment as <Link
          to="/inventories"
          className="text-accent-text hover:underline"
        >Inventory Intelligence</Link>.</p>
        <p>Total petroleum including SPR is EIA's own aggregate WTTSTUS1, never a sum of products. EIA also publishes the
          excluding-SPR total as WTESTUS1, which is not collected; it is derived as WTTSTUS1 − WCSSTUS1 for the same
          week, which equals WTESTUS1 in every week since 2000.</p>
      </div>
    </div>
  )
}

/** Collapsed by default; the first open loads the endpoint and later toggles keep the result. */
export function UsInventoryDetailPanel() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? api.usInventoryDetail(signal) : Promise.resolve(null), [requested])
  return (
    <details id="us-inventory-detail" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>US Petroleum Inventory Detail</h2>
        <span className="text-[11px] text-muted">Selected and total U.S. petroleum stocks, middle distillates and historical seasonality · weekly WPSR</span>
      </summary>
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Aligning EIA weekly stocks by season…" /> : <Body data={result.data} />}
      </div>
    </details>
  )
}
