import { CompactSegmented } from './Controls'
import { loadStructure } from '../lib/loadWtiStructure'
import { useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { useChartSyncPreset } from '@savytskyi/charts/sync'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import {
  hasBars, LISTED_SOURCE_LABEL, preferredListedSource, rollTransitions, spreadGaps, structureRows,
  type ListedSource, type StructureInputs
} from '../lib/wtiStructure'
import {
  dayMs, difference, EIA_SERIES, FLOW_RANGES, latestChange, movingAverage, seasonalAverage, spreadRows, symlog, symlogTicks, syncAtOrBefore, syncReleasedBy,
  unsymlog, weeklyChanges, weeklyRows, weeks, windowStart, wpsrRelease, type FlowRange, type SpreadPoint, type Week
} from '../lib/usPhysicalFlows'
import { ErrorState, LoadingState } from './LoadingState'
import type { SeriesResponse } from '../../shared/types/data'
import type { SeasonalChart } from '../../shared/types/inventoryIntel'
import { DataFreshness } from './DataFreshness'
import { grouped, signedGrouped } from '../lib/numbers'

// US Physical Flows & SPR on Market Pulse: four charts from stored EIA weekly series (/api/eia/<id>),
// the CL1 − CL2 rows already loaded for the WTI structure chart and the five-year averages of the Inventory Intelligence
// seasonal endpoint. Collapsed and loaded only when opened. Arithmetic: lib/usPhysicalFlows.ts. No signal or score.

// Same families as the WTI structure chart: EIA blue, IBKR listed orange, roll violet; stocks follow Inventory Intelligence.
const EIA_LINE = '#3987e5', LISTED_LINE = '#d95926', ROLL_LINE = '#9085e9', GAP_FILL = '#8b98a8'
const STOCK_LINE = '#2a9fc9', NORM_LINE = '#8b98a8', EXPORT_LINE = '#d95926', NET_LINE = '#2ea043', BUILD = '#37d39a', DRAW = '#ff6b6b'


type StructureProp = { data: { inputs: StructureInputs } | null; loading: boolean }
type Loaded = {
  series: Partial<Record<keyof typeof EIA_SERIES, SeriesResponse>>
  seasonal: { cushing: SeasonalChart[]; utilization: SeasonalChart[] }
  errors: string[]
}

async function load(signal: AbortSignal): Promise<Loaded> {
  const keys = Object.keys(EIA_SERIES) as Array<keyof typeof EIA_SERIES>
  const year = new Date().getUTCFullYear()
  const seasonalCalls = [['cushing', null], ['cushing', year - 1], ['utilization', null], ['utilization', year - 1]] as const
  const [series, seasonal] = await Promise.all([
    Promise.allSettled(keys.map(k => api.eia(EIA_SERIES[k], signal))),
    Promise.allSettled(seasonalCalls.map(([metric, y]) => api.inventorySeasonal(metric, 5, y, null, undefined, signal)))
  ])
  const errors = [
    ...series.flatMap((r, i) => r.status === 'rejected' ? [`${EIA_SERIES[keys[i]]}: ${r.reason?.message ?? 'not loaded'}`] : []),
    ...seasonal.flatMap((r, i) => r.status === 'rejected' ? [`${seasonalCalls[i][0]} five-year average: ${r.reason?.message ?? 'not loaded'}`] : [])
  ]
  const ok = <T,>(r: PromiseSettledResult<T>) => r.status === 'fulfilled' ? [r.value] : []
  return {
    series: Object.fromEntries(keys.flatMap((k, i) => ok(series[i]).map(v => [k, v]))),
    seasonal: { cushing: [...ok(seasonal[0]), ...ok(seasonal[1])], utilization: [...ok(seasonal[2]), ...ok(seasonal[3])] },
    errors
  }
}


function Stat({ label, value, note }: { label: string; value: string; note?: ReactNode }) {
  return (
    <div className="min-w-0">
      <p className="text-[10px] uppercase tracking-[0.12em] text-muted">{label}</p>
      <p className="font-mono text-sm text-foreground">{value}</p>
      {note ? <p className="text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

function Swatch({ color, dashed, label, bar }: { color: string; dashed?: boolean; label: string; bar?: boolean }) {
  return <span>{bar ? <i className="mr-1 inline-block h-2 w-3 rounded-sm align-middle" style={{ background: color, opacity: 0.45 }} />
    : <i className="mr-1 inline-block h-0 w-4 align-middle" style={{ borderTop: `2px ${dashed ? 'dashed' : 'solid'} ${color}` }} />}{label}</span>
}

function Box({ children }: { children: ReactNode }) {
  return <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">{children}</div>
}

/** Source and latest observation line under each chart; the release date follows the WPSR rule. */
function Source({ children, latest }: { children: ReactNode; latest: string | null }) {
  return <p className="text-[10px] leading-4 text-muted">
    {children}
    {latest ? <> · latest week ending <b className="text-subtle">
      {latest}
    </b> (WPSR release {wpsrRelease(latest)} by rule)</> : null}
  </p>
}

function Section({ title, purpose, aside, children, sources }: { title: string; purpose: string; aside?: ReactNode; children: ReactNode; sources?: string[] }) {
  return (
    <section className="min-w-0 space-y-2 rounded-lg border border-edge/70 p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold text-foreground">{title}</h3>
        {aside ? <div className="flex flex-wrap gap-1.5">{aside}</div> : null}
      </div>
      {sources?.length ? <DataFreshness sources={sources} /> : null}
      <p className="text-[11px] text-muted">{purpose}</p>
      {children}
    </section>
  )
}

// Time ticks for the daily/weekly chart pair: years over long windows, quarters otherwise.
function timeTicks(start: number, end: number) {
  const years = (end - start) / (365.25 * 86_400_000)
  const step = years > 12 ? 24 : years > 6 ? 12 : years > 2 ? 6 : 3
  const first = new Date(start), ticks: number[] = []
  for (let d = new Date(Date.UTC(
    first.getUTCFullYear(),
    Math.ceil(first.getUTCMonth() / step) * step,
    1
  )); d.getTime() <= end; d.setUTCMonth(d.getUTCMonth() + step)) {
    if (d.getTime() >= start) ticks.push(d.getTime())
  }
  return {
    ticks,
    label: (t: number) => {
      const d = new Date(t)
      return step >= 12 ? String(d.getUTCFullYear()) : `${d.toLocaleString(
        'en-US',
        {
          month: 'short',
          timeZone: 'UTC'
        }
      )} ${String(d.getUTCFullYear()).slice(2)}`
    }
  }
}

// Chart A ---------------------------------------------------------------------------------------------------------------
const CUSHING_RANGES = ['1Y', '3Y', '5Y', '10Y'] as const satisfies readonly FlowRange[]
type CushingRow = { date: string; t: number; cushing?: number | null; average?: number | null }

function CushingTooltip({ active, payload, rows }: { active?: boolean; payload?: Array<{ payload: CushingRow }>; rows: CushingRow[] }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row || row.cushing == null) return null
  const i = rows.indexOf(row), prior = rows[i - 1]
  const change = prior?.cushing != null && row.t - prior.t === 7 * 86_400_000 ? row.cushing - prior.cushing : null
  return (
    <Box>
      <p className="font-semibold text-foreground">Week ending {formatDate(row.date)}</p>
      <p>Cushing crude: <b className="font-mono">{grouped(row.cushing, 1)} mb</b> <span className="text-muted">({signedGrouped(change, 1)} mb w/w)</span></p>
      {row.average != null ? <p className="text-muted">5-yr avg {grouped(row.average, 1)} mb · {signedGrouped(row.cushing - row.average, 1)} mb vs avg</p> : null}
      <p className="text-muted">Released {wpsrRelease(row.date)} (WPSR rule)</p>
    </Box>
  )
}

function SpreadTip({ active, payload }: { active?: boolean; payload?: Array<{ payload: SpreadPoint }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <Box>
      <p className="font-semibold text-foreground">{formatDate(row.date)}</p>
      {row.listedSpread != null ? <p>CL1 − CL2 ({row.listedSource ? LISTED_SOURCE_LABEL[row.listedSource] : 'listed'}): <b className="font-mono">{signedGrouped(
        row.listedSpread,
        2
      )} $/bbl</b></p> : null}
      {row.archivalSpread != null ? <p>EIA M1 − M2 (archival rank series): <b className="font-mono">{signedGrouped(row.archivalSpread, 2)} $/bbl</b></p> : null}
      {row.legs ? <p className="text-muted">Contracts <span className="font-mono">{row.legs[0] ?? '—'} − {row.legs[1] ?? '—'}</span></p> : null}
      {row.missing ? <p className="text-amber">No spread: {row.missing === 'unpriced' ? row.reason ?? 'a listed leg is unpriced' : 'no observation from either source'}</p> : null}
      {row.roll ? <p style={{ color: ROLL_LINE }}>Contract roll{row.rolledFrom ? ` (${row.rolledFrom} → ${row.cl1Contract ?? '—'})` : ''}</p> : null}
    </Box>
  )
}

function CushingSpread({ cushing, seasonal, structure }: { cushing: SeriesResponse | undefined; seasonal: SeasonalChart[]; structure: StructureProp }) {
  const [range, setRange, sync] = useChartSyncPreset<FlowRange>('3Y')
  const [withAverage, setWithAverage] = useState(true)
  const [chosen, setSource] = useState<ListedSource | null>(null)
  const [scale, setScale] = useState<'linear' | 'log'>('linear')
  const inputs = structure.data?.inputs ?? null
  const stocks = useMemo(() => weeks(cushing?.points ?? [], 1000), [cushing])
  const average = useMemo(() => seasonalAverage(seasonal, 1000), [seasonal])
  const source: ListedSource = !inputs ? 'settlement' : chosen === 'bars' && !hasBars(inputs) ? 'settlement' : chosen ?? preferredListedSource(inputs)
  const allSpread = useMemo(() => inputs ? structureRows(inputs, source) : [], [inputs, source])
  const latest = latestChange(stocks)
  if (!latest) return <Section sources={['eia_weekly', 'ibkr_futures_history', 'pricing']} title="Cushing inventories vs CL1 − CL2" purpose="">
    <p className="text-[11px] text-amber">No stored Cushing observations ({EIA_SERIES.cushing}).</p></Section>
  const end = [latest.date, allSpread.at(-1)?.date ?? ''].sort().at(-1)!
  const start = windowStart(end, range, stocks[0].date)
  const rows: CushingRow[] = weeklyRows({ cushing: stocks, average: withAverage ? [...average].map(([date, value]) => ({ date, value })) : [] }, start, end)
  const spread = spreadRows(allSpread, start, end)
  const gaps = spreadGaps(spread), rolls = rollTransitions(spread)
  const domain: [number, number] = [dayMs(start), dayMs(end)]
  const { ticks, label } = timeTicks(...domain)
  // Hovering Cushing shows the session of its week ending; hovering a session shows the latest week already released.
  const log = scale === 'log'
  const spreadValue = (key: 'archivalSpread' | 'listedSpread') => (r: SpreadPoint) => r[key] == null ? null : log ? symlog(r[key]!) : r[key]
  const logTicks = log ? symlogTicks(spread.flatMap(r => [r.archivalSpread, r.listedSpread].filter((v): v is number => v != null))) : undefined
  const x = { kind: 'time' as const, value: 't', domain, ticks, tick: label }
  function mapCrosshair<T extends { t: number }>(points: T[], read: typeof syncAtOrBefore) {
    const dates = points.map(row => ({ value: row.t }))
    return (at: number) => points[read(dates, { activeLabel: at })]?.t ?? null
  }
  const lastAverage = average.get(latest.date)
  const latestSpread = [...allSpread].reverse().find(r => r.listedSpread != null || r.archivalSpread != null)
  const bigGaps = gaps.filter(g => g.sessions >= 5)
  return (
    <Section
      sources={[
        'eia_weekly',
        'ibkr_futures_history',
        'pricing'
      ]}
      title="Cushing inventories vs CL1 − CL2"
      purpose="Is delivery-hub tightness at Cushing confirmed by the prompt WTI spread? Low or falling Cushing stocks with a widening backwardation agree; a divergence does not."
      aside={<>
        <CompactSegmented label="Date range" value={range} onChange={setRange} options={CUSHING_RANGES} />
        {inputs && hasBars(inputs) ? <CompactSegmented
          label="Listed CL1 / CL2 source"
          value={source}
          onChange={setSource}
          options={[
            {
              value: 'bars',
              label: 'Bar close'
            },
            {
              value: 'settlement',
              label: 'Settlement'
            }
          ]}
        /> : null}
        <CompactSegmented
          label="CL1 − CL2 scale"
          value={scale}
          onChange={setScale}
          options={[
            {
              value: 'linear',
              label: 'Linear'
            },
            {
              value: 'log',
              label: 'Log ±'
            }
          ]}
        />
        <CompactSegmented
          label="Five-year average"
          value={withAverage ? 'on' : 'off'}
          onChange={v => setWithAverage(v === 'on')}
          options={[
            {
              value: 'on',
              label: '5-yr avg'
            },
            {
              value: 'off',
              label: 'Off'
            }
          ]}
        />
      </>}
    >
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Cushing crude" value={`${grouped(latest.value, 1)} mb`} note={`w/e ${formatDate(latest.date)}`} />
        <Stat label="Week-on-week" value={signedGrouped(latest.change, 1, ' mb')} note={latest.prior ? `vs ${formatDate(latest.prior.date)}` : 'prior week missing'} />
        <Stat
          label="vs 5-yr average"
          value={lastAverage == null ? '—' : signedGrouped(
            latest.value - lastAverage,
            1,
            ' mb'
          )}
          note={lastAverage == null ? 'no full 5-year slot' : `avg ${grouped(
            lastAverage,
            1
          )} mb (${seasonal[0]?.years[0]}–${seasonal[0]?.years.at(-1)})`}
        />
        <Stat
          label="CL1 − CL2"
          value={latestSpread ? signedGrouped(latestSpread.listedSpread ?? latestSpread.archivalSpread, 2, ' $/bbl') : '—'}
          note={latestSpread ? `${formatDate(latestSpread.date)} · ${latestSpread.listedSpread != null ? LISTED_SOURCE_LABEL[source] : 'EIA archival rank'}` : structure.loading ? 'loading…' : 'not published'}
        />
      </div>
      <figure className="min-w-0">
        <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
          <span>Cushing, OK crude stocks excl. SPR · million bbl · week ending</span>
          <Swatch color={STOCK_LINE} label="EIA weekly" />{withAverage ? <Swatch color={NORM_LINE} dashed label="5-yr avg (this and last year)" /> : null}
        </figcaption>
        <div className="h-48 select-none">
          <RowsChart
            rows={rows}
            height="100%"
            x={x}
            legend={false}
            hideXTicks
            sync={sync}
            mapLinkedCrosshair={mapCrosshair(rows, syncReleasedBy)}
            formatAxis={{ left: value => grouped(value, 0) }}
            series={[
              { id: 'average', value: 'average', label: 'Five-year average', color: NORM_LINE, dash: [4, 3], width: 1.5 },
              { id: 'cushing', value: 'cushing', label: 'Cushing', color: STOCK_LINE },
            ]}
            tooltip={row => <CushingTooltip rows={rows} active payload={[{ payload: row }]} />}
          />
        </div>
      </figure>
      <figure className="min-w-0">
        <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
          <span>CL1 − CL2 · $/bbl{log ? ' · signed log scale' : ''} · + backwardation / − contango · session date</span>
          <Swatch color={LISTED_LINE} label={`Listed · ${LISTED_SOURCE_LABEL[source]}`} />
          <Swatch color={EIA_LINE} label="EIA M1 − M2 archival rank" />
          <Swatch color={GAP_FILL} bar label="No valid spread" /><Swatch color={ROLL_LINE} dashed label="Roll" />
        </figcaption>
        <div className="h-40 select-none">
          {structure.loading ? <p className="py-6 text-center text-[11px] text-muted">Loading CL1 − CL2…</p> : (
            <RowsChart
              rows={spread}
              height="100%"
              x={x}
              legend={false}
              sync={sync}
              mapLinkedCrosshair={mapCrosshair(spread, syncAtOrBefore)}
              fixedAxis={logTicks ? { left: [symlog(logTicks[0]), symlog(logTicks.at(-1)!)] } : undefined}
              yTicks={logTicks ? { left: logTicks.map(symlog) } : undefined}
              formatAxis={{ left: value => signedGrouped(log ? Math.round(unsymlog(value)) : value, 0) }}
              references={[{ value: 0, label: '', color: 'rgb(var(--color-muted))' }]}
              shading={gaps.map(gap => ({
                from: dayMs(gap.x1),
                to: dayMs(gap.x2),
                fill: GAP_FILL,
                opacity: gap.kind === 'unpriced' ? 0.28 : 0.18,
              }))}
              vertical={rolls.map(roll => ({ at: dayMs(roll.date), label: '', color: ROLL_LINE, opacity: 0.5, dash: [3, 3] }))}
              series={[
                {
                  id: 'archivalSpread',
                  value: spreadValue('archivalSpread'),
                  label: 'EIA M1 − M2 archival rank',
                  color: EIA_LINE,
                  width: 1.5,
                },
                { id: 'listedSpread', value: spreadValue('listedSpread'), label: 'CL1 − CL2', color: LISTED_LINE },
              ]}
              tooltip={row => <SpreadTip active payload={[{ payload: row }]} />}
            />
          )}
        </div>
      </figure>
      {bigGaps.length ? <p className="text-[11px] text-amber">Spread gaps (≥ 5 sessions, shaded, not bridged): {bigGaps.map(g => `${g.from} – ${g.to} (${g.sessions} sessions)`).join(' · ')}.
        {' '}The EIA archival rank series ends 2024-04-05 and IBKR bar-close history starts 2024-11-21; nothing fills the period between.</p> : null}
      <Source latest={latest.date}>
        Cushing: EIA WPSR {cushing?.meta.sourceCode ?? ''}, plotted on the week-ending date (observation), not the release date. Spread: the rows of the WTI structure chart —
        {' '}listed CL1 − CL2 with its actual contracts and roll flags ({source === 'bars' ? 'IBKR historical daily bar closes, not settlements' : 'IBKR final settlements'}; one source at a time, never mixed)
        {' '}and the EIA M1 − M2 archival rolling-rank series (no contract identity, ends 2024-04-05). Hovering a session shows the
          latest Cushing week already released (WPSR rule) on or before it, not a later unpublished week.
        {' '}Log ± spaces the spread axis by sign·ln(1 + |$|) so the 2020-04-20 settlement (−$58.06) and ordinary moves share one
          chart; the tooltip keeps actual values.
      </Source>
    </Section>
  )
}

// Weekly-only charts (B, C, D): one category axis of week endings, shared by the stacked charts so the crosshair syncs. ---
const yearTicks = (rows: Array<{ date: string }>, every: number) => {
  const seen = new Set<string>()
  return rows.filter(r => {
    const y = r.date.slice(0, 4)
    if (seen.has(y) || Number(y) % every) return false
    seen.add(y)
    return true
  }).map(r => r.date)
}
const xWeeks = (rows: Array<{ date: string }>, range: FlowRange) => ({
  kind: 'category' as const, value: 'date',
  ticks: range === '1Y' ? undefined : yearTicks(rows, range === 'All' ? 5 : range === '10Y' ? 2 : 1),
  tick: (date: string) => range === '1Y' ? `${date.slice(5, 7)}/${date.slice(2, 4)}` : date.slice(0, 4),
})

function WeekTip({ active, payload, lines }: {
  active?: boolean;
  payload?: Array<{ payload: Record<string, number | string | null> }>;
  lines: Array<{
    key: string;
    label: string;
    unit: string;
    digits: number;
    signed?: boolean
  }>
}) {
  const row = active ? payload?.[0]?.payload : null
  if (!row || lines.every(l => row[l.key] == null)) return null
  return (
    <Box>
      <p className="font-semibold text-foreground">Week ending {formatDate(String(row.date))}</p>
      {lines.map(l => <p key={l.key}>{l.label}: <b className="font-mono">
        {row[l.key] == null ? 'not reported' : (l.signed ? signedGrouped : grouped)(
          row[l.key] as number,
          l.digits,
          l.unit
        )}
      </b></p>)}
      <p className="text-muted">Released {wpsrRelease(String(row.date))} (WPSR rule)</p>
    </Box>
  )
}

function Refining({ utilization, inputs, seasonal }: {
  utilization: SeriesResponse | undefined;
  inputs: SeriesResponse | undefined;
  seasonal: SeasonalChart[]
}) {
  const [range, setRange, sync] = useChartSyncPreset<FlowRange>('3Y')
  const util = useMemo(() => weeks(utilization?.points ?? []), [utilization])
  const runs = useMemo(() => weeks(inputs?.points ?? [], 1000), [inputs])
  const average = useMemo(() => seasonalAverage(seasonal), [seasonal])
  const u = latestChange(util), r = latestChange(runs)
  if (!u || !r) return <Section
    sources={['eia_weekly']}
    title="US refinery utilization and crude inputs"
    purpose=""
  >
    <p className="text-[11px] text-amber">No stored refinery series.</p>
  </Section>
  const end = [u.date, r.date].sort().at(-1)!
  const rows = weeklyRows({ util, runs, average: [...average].map(([date, value]) => ({ date, value })) }, windowStart(end, range, runs[0].date), end)
  const avg = average.get(u.date)
  const tipLines = [
    {
      key: 'util',
      label: 'Utilization',
      unit: '%',
      digits: 1
    },
    {
      key: 'average',
      label: '5-yr avg',
      unit: '%',
      digits: 1
    },
    {
      key: 'runs',
      label: 'Crude inputs',
      unit: ' mb/d',
      digits: 2
    }
  ]
  return (
    <Section
      sources={['eia_weekly']}
      title="US refinery utilization and crude inputs"
      purpose="Are refineries taking more or less crude? Seasonal maintenance (spring, autumn) lowers runs and tends to build crude stocks."
      aside={<CompactSegmented label="Date range" value={range} onChange={setRange} options={FLOW_RANGES} />}
    >
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        <Stat label="Utilization" value={grouped(u.value, 1, '%')} note={`${signedGrouped(u.change, 1, ' pp')} w/w · w/e ${formatDate(u.date)}`} />
        <Stat
          label="vs 5-yr average"
          value={avg == null ? '—' : signedGrouped(
            u.value - avg,
            1,
            ' pp'
          )}
          note={avg == null ? 'no full 5-year slot' : `avg ${grouped(
            avg,
            1,
            '%'
          )} (${seasonal[0]?.years[0]}–${seasonal[0]?.years.at(-1)})`}
        />
        <Stat label="Crude inputs" value={grouped(r.value, 2, ' mb/d')} note={`${signedGrouped(r.change, 2, ' mb/d')} w/w`} />
      </div>
      <figure className="min-w-0">
        <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
          <span>Utilization · % of operable capacity</span>
          <Swatch
            color={EIA_LINE}
            label="Weekly"
          />
          <Swatch
            color={NORM_LINE}
            dashed
            label="5-yr avg (last 2 years)"
          />
        </figcaption>
        <div className="h-40"><RowsChart
                                rows={rows}
                                height="100%"
                                x={xWeeks(rows, range)}
                                legend={false}
                                hideXTicks
                                sync={sync}
                                formatAxis={{ left: value => `${value.toFixed(0)}%` }}
                                series={[
                                  {
                                    id: 'average',
                                    value: 'average',
                                    label: 'Five-year average',
                                    color: NORM_LINE,
                                    dash: [4, 3],
                                    width: 1.5,
                                  },
                                  { id: 'util', value: 'util', label: 'Weekly utilization', color: EIA_LINE },
                                ]}
                                tooltip={row => <WeekTip lines={tipLines} active payload={[{ payload: row }]} />}
                              /></div>
      </figure>
      <figure className="min-w-0">
        <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
          <span>Refiner net crude input · million b/d</span>
        </figcaption>
        <div className="h-32"><RowsChart
                                rows={rows}
                                height="100%"
                                x={xWeeks(rows, range)}
                                legend={false}
                                sync={sync}
                                formatAxis={{ left: value => value.toFixed(1) }}
                                series={[{ id: 'runs', value: 'runs', label: 'Refiner net crude input', color: STOCK_LINE }]}
                                tooltip={row => <WeekTip lines={tipLines} active payload={[{ payload: row }]} />}
                              /></div>
      </figure>
      <Source latest={u.date}>EIA WPSR {utilization?.meta.sourceCode} and {inputs?.meta.sourceCode}. 5-yr average: same aligned week in each of the prior five years (all five required; current year excluded)</Source>
    </Section>
  )
}

const SPR_RANGES = [{ value: '10Y', label: '10Y' }, { value: 'All', label: 'Since 1982' }] as Array<{ value: FlowRange; label: string }>

function Spr({ spr }: { spr: SeriesResponse | undefined }) {
  const [range, setRange, sync] = useChartSyncPreset<FlowRange>('10Y')
  const levels = useMemo(() => weeks(spr?.points ?? [], 1000), [spr])
  const changes = useMemo(() => weeklyChanges(levels), [levels])
  const latest = latestChange(levels)
  if (!latest) return <Section
    sources={['eia_weekly']}
    title="Strategic Petroleum Reserve"
    purpose=""
  >
    <p className="text-[11px] text-amber">No stored SPR observations.</p>
  </Section>
  const rows = weeklyRows({ spr: levels, change: changes }, windowStart(latest.date, range, levels[0].date), latest.date)
  const peak = levels.reduce((a, b) => b.value > a.value ? b : a)
  const yearAgo = levels.find(w => w.date === new Date(dayMs(latest.date) - 364 * 86_400_000).toISOString().slice(0, 10))
  const tipLines = [{ key: 'spr', label: 'SPR', unit: ' mb', digits: 1 }, { key: 'change', label: 'Weekly change', unit: ' mb', digits: 2, signed: true }]
  return (
    <Section
      sources={['eia_weekly']}
      title="Strategic Petroleum Reserve"
      purpose="How far the SPR has been drawn down and refilled; releases add barrels to the commercial system, purchases remove them."
      aside={<CompactSegmented label="Date range" value={range} onChange={setRange} options={SPR_RANGES} />}
    >
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        <Stat label="SPR crude" value={`${grouped(latest.value, 1)} mb`} note={`${signedGrouped(latest.change, 2, ' mb')} w/w · w/e ${formatDate(latest.date)}`} />
        <Stat
          label="52-week change"
          value={yearAgo ? signedGrouped(
            latest.value - yearAgo.value,
            1,
            ' mb'
          ) : '—'}
          note={yearAgo ? `vs ${formatDate(yearAgo.date)}` : 'week 52 weeks earlier missing'}
        />
        <Stat label="Stored peak" value={`${grouped(peak.value, 1)} mb`} note={`${formatDate(peak.date)} · now ${signedGrouped(latest.value - peak.value, 1, ' mb')}`} />
      </div>
      <figure className="min-w-0">
        <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
          <span>SPR crude stocks · million bbl</span>
        </figcaption>
        <div className="h-40"><RowsChart
                                rows={rows}
                                height="100%"
                                x={xWeeks(rows, range)}
                                legend={false}
                                hideXTicks
                                sync={sync}
                                domain={{ left: [0, 'auto'] }}
                                formatAxis={{ left: value => grouped(value, 0) }}
                                series={[{ id: 'spr', value: 'spr', label: 'SPR crude stocks', color: EIA_LINE }]}
                                tooltip={row => <WeekTip lines={tipLines} active payload={[{ payload: row }]} />}
                              /></div>
      </figure>
      <figure className="min-w-0">
        <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
          <span>Weekly change · million bbl</span><Swatch color={BUILD} bar label="Refill / exchange return" /><Swatch color={DRAW} bar label="Withdrawal" />
        </figcaption>
        <div className="h-24"><RowsChart
                                rows={rows}
                                height="100%"
                                x={xWeeks(rows, range)}
                                legend={false}
                                sync={sync}
                                references={[{ value: 0, label: '', color: 'rgb(var(--color-edge))' }]}
                                formatAxis={{ left: value => signedGrouped(value, 0) }}
                                series={[
                                  {
                                    id: 'change',
                                    value: 'change',
                                    label: 'Weekly change',
                                    kind: 'bar',
                                    bars: row => ({ fill: Number(row.change ?? 0) >= 0 ? BUILD : DRAW }),
                                  },
                                ]}
                                tooltip={row => <WeekTip lines={tipLines} active payload={[{ payload: row }]} />}
                              /></div>
      </figure>
      <Source latest={latest.date}>EIA WPSR {spr?.meta.sourceCode}, government-owned crude only. No minimum-level line is drawn: no verified statutory floor is stored</Source>
    </Section>
  )
}

function Trade({ imports, exports }: { imports: SeriesResponse | undefined; exports: SeriesResponse | undefined }) {
  const [range, setRange] = useState<FlowRange>('1Y')
  const [smooth, setSmooth] = useState<'weekly' | 'ma'>('weekly')
  const imp = useMemo(() => weeks(imports?.points ?? [], 1000), [imports])
  const exp = useMemo(() => weeks(exports?.points ?? [], 1000), [exports])
  const net = useMemo(() => difference(imp, exp), [imp, exp])
  const li = latestChange(imp), le = latestChange(exp), ln = latestChange(net)
  if (!li || !le || !ln) return <Section
    sources={['eia_weekly']}
    title="US crude imports, exports and net imports"
    purpose=""
  >
    <p className="text-[11px] text-amber">No stored crude trade series.</p>
  </Section>
  const pick = (s: Week[]) => smooth === 'ma' ? movingAverage(s, 4) : s
  const rows = weeklyRows(
    {
      imports: pick(imp),
      exports: pick(exp),
      net: pick(net)
    },
    windowStart(
      ln.date,
      range,
      net[0].date
    ),
    [
      li.date,
      le.date
    ].sort().at(-1)!
  )
  const unit = smooth === 'ma' ? ' mb/d (4-wk avg)' : ' mb/d'
  const tipLines = [
    {
      key: 'imports',
      label: 'Imports',
      unit,
      digits: 2
    },
    {
      key: 'exports',
      label: 'Exports',
      unit,
      digits: 2
    },
    {
      key: 'net',
      label: 'Net imports',
      unit,
      digits: 2,
      signed: true
    }
  ]
  return (
    <Section
      sources={['eia_weekly']}
      title="US crude imports, exports and net imports"
      purpose="Trade flows explain much of the weekly crude build or draw; positive net imports add barrels to US stocks."
      aside={<>
        <CompactSegmented label="Date range" value={range} onChange={setRange} options={FLOW_RANGES} />
        <CompactSegmented label="Smoothing" value={smooth} onChange={setSmooth} options={[{ value: 'weekly', label: 'Weekly' }, { value: 'ma', label: '4-wk avg' }]} />
      </>}
    >
      <div className="grid grid-cols-3 gap-3">
        <Stat label="Imports" value={grouped(li.value, 2, ' mb/d')} note={`${signedGrouped(li.change, 2)} w/w`} />
        <Stat label="Exports" value={grouped(le.value, 2, ' mb/d')} note={`${signedGrouped(le.change, 2)} w/w`} />
        <Stat label="Net imports" value={signedGrouped(ln.value, 2, ' mb/d')} note={`${signedGrouped(ln.change, 2)} w/w · w/e ${formatDate(ln.date)}`} />
      </div>
      <figure className="min-w-0">
        <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
          <span>Million b/d{smooth === 'ma' ? ' · trailing 4-week average' : ''}</span>
          <Swatch color={EIA_LINE} label="Imports" /><Swatch color={EXPORT_LINE} label="Exports" /><Swatch color={NET_LINE} label="Net imports" />
        </figcaption>
        <div className="h-56"><RowsChart
                                rows={rows}
                                height="100%"
                                x={xWeeks(rows, range)}
                                legend={false}
                                references={[{ value: 0, label: '', color: 'rgb(var(--color-edge))' }]}
                                formatAxis={{ left: value => signedGrouped(value, 0) }}
                                series={[
                                  { id: 'imports', value: 'imports', label: 'Imports', color: EIA_LINE, width: 1.5 },
                                  { id: 'exports', value: 'exports', label: 'Exports', color: EXPORT_LINE, width: 1.5 },
                                  { id: 'net', value: 'net', label: 'Net imports', color: NET_LINE },
                                ]}
                                tooltip={row => <WeekTip lines={tipLines} active payload={[{ payload: row }]} />}
                              /></div>
      </figure>
      <Source latest={ln.date}>EIA WPSR {imports?.meta.sourceCode} − {exports?.meta.sourceCode}; net = imports − exports for the same week only. Weekly trade is volatile with tanker timing</Source>
    </Section>
  )
}

function Body({ loaded, structure }: { loaded: Loaded; structure: StructureProp }) {
  const s = loaded.series
  return (
    <div className="space-y-3 px-4 py-3">
      {loaded.errors.map(e => <p key={e} className="text-[11px] text-amber">Not loaded: {e}</p>)}
      <CushingSpread cushing={s.cushing} seasonal={loaded.seasonal.cushing} structure={structure} />
      <div className="grid gap-3 xl:grid-cols-3">
        <Refining utilization={s.utilization} inputs={s.inputs} seasonal={loaded.seasonal.utilization} />
        <Spr spr={s.spr} />
        <Trade imports={s.imports} exports={s.exports} />
      </div>
      <p className="text-[11px] text-muted">Values are the current stored EIA vintage; weeks sit on their week-ending date, released the following Wednesday (Thursday after a holiday).
        {' '}Descriptive only; no signal. Full series: <Link
          className="text-accent-text"
          to="/eia/cushing"
        >Cushing</Link> · <Link
          className="text-accent-text"
          to="/eia/refinery-inputs"
        >Refinery</Link> · <Link
          className="text-accent-text"
          to="/eia/spr"
        >SPR</Link> · <Link
          className="text-accent-text"
          to="/eia/imports"
        >Imports</Link></p>
    </div>
  )
}

/** Collapsed by default; the first open loads the six EIA series and the five-year averages. */
export function UsPhysicalFlowsPanel({ structure }: { structure: StructureProp }) {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? load(signal) : Promise.resolve(null), [requested])
  return (
    <details id="us-physical-flows" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>US Physical Flows &amp; SPR</h2>
        <span className="text-[11px] text-muted">Cushing vs CL1 − CL2 · refinery runs · SPR · crude trade · EIA weekly</span>
      </summary>
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Loading EIA weekly series…" /> : <Body loaded={result.data} structure={structure} />}
      </div>
    </details>
  )
}

export function SubjectUsPhysicalFlowsPanel() {
  const structure = useApi(loadStructure, [])
  return <UsPhysicalFlowsPanel structure={structure} />
}
