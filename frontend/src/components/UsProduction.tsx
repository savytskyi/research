import { CompactSegmented } from './Controls'
import { useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { useChartSyncPreset } from '@savytskyi/charts/sync'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate, monthLabel } from '../../shared/lib/format'
import { FLOW_RANGES, weeklyRows, windowStart, wpsrRelease, type FlowRange } from '../lib/usPhysicalFlows'
import { latestWeek, monthlyProduction, MONTHLY_ID, SOURCE_UNIT, weeklyProduction, WEEKLY_ID, withMonths, type Month } from '../lib/usProduction'
import { ErrorState, LoadingState } from './LoadingState'
import type { SeriesResponse } from '../../shared/types/data'
import { DataFreshness } from './DataFreshness'
import { grouped, signedGrouped } from '../lib/numbers'

// US Production & Growth on Market Pulse: EIA weekly field production (WPSR estimate) with its 4-week
// average, and the monthly EIA-914-based series, which are drawn together but never spliced or averaged into each other.
// Collapsed and loaded only when opened. Arithmetic: lib/usProduction.ts. Descriptive; no signal or score.

const WEEKLY_LINE = '#3987e5', AVERAGE_LINE = '#9ec5ff', MONTHLY_LINE = '#d95926'


type MonthlyResponse = Awaited<ReturnType<typeof api.eiaPetroleumSeries>>
type Loaded = { weekly: SeriesResponse | null; monthly: MonthlyResponse | null; errors: string[] }

async function load(signal: AbortSignal): Promise<Loaded> {
  const [weekly, monthly] = await Promise.allSettled([api.eia(WEEKLY_ID, signal), api.eiaPetroleumSeries(MONTHLY_ID, signal)])
  const errors: string[] = []
  const take = <T,>(r: PromiseSettledResult<T>, id: string, unit: (v: T) => string | undefined) => {
    if (r.status === 'rejected') {
      errors.push(`${id}: ${r.reason?.message ?? 'not loaded'}`)
      return null
    }
    // Both series must be EIA's domestic MBBL/D (thousand b/d); anything else is not plotted rather than rescaled.
    if (unit(r.value) !== SOURCE_UNIT) {
      errors.push(`${id}: unit ${unit(r.value) ?? 'unknown'}, expected ${SOURCE_UNIT}; not shown`)
      return null
    }
    return r.value
  }
  return {
    weekly: take(weekly, 'WCRFPUS2', v => v.meta.unit),
    monthly: take(monthly, MONTHLY_ID, v => v.meta.unit),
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

function Swatch({ color, dashed, label, width = 2 }: { color: string; dashed?: boolean; label: string; width?: number }) {
  return <span>
    <i
      className="mr-1 inline-block h-0 w-4 align-middle"
      style={{ borderTop: `${width}px ${dashed ? 'dashed' : 'solid'} ${color}` }}
    />
    {label}
  </span>
}

function Box({ children }: { children: ReactNode }) {
  return <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">{children}</div>
}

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
  kind: 'time' as const, value: 'date',
  ticks: range === '1Y' ? undefined : yearTicks(rows, range === 'All' ? 5 : range === '10Y' ? 2 : 1).map(date => Date.parse(date)),
  tick: (value: number) => {
    const date = new Date(value).toISOString()
    return range === '1Y' ? `${date.slice(5, 7)}/${date.slice(2, 4)}` : date.slice(0, 4)
  },
})

type Row = { date: string; weekly?: number | null; average?: number | null; monthly?: number | null }
type TipLine = { key: keyof Row; label: string; digits: number; unit: string; signed?: boolean }

function Tip({ active, payload, lines, monthNote }: { active?: boolean; payload?: Array<{ payload: Row }>; lines: TipLine[]; monthNote: string }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row || lines.every(l => row[l.key] == null)) return null
  return (
    <Box>
      <p className="font-semibold text-foreground">Week ending {formatDate(row.date)}</p>
      {lines.map(l => <p key={l.key}>{l.label}: <b className="font-mono">
        {row[l.key] == null ? 'not available' : (l.signed ? signedGrouped : grouped)(
          row[l.key] as number,
          l.digits,
          l.unit
        )}
      </b></p>)}
      <p className="text-muted">Weekly released {wpsrRelease(row.date)} (WPSR rule) · monthly = {monthLabel(row.date)} {monthNote}</p>
    </Box>
  )
}

function Body({ loaded }: { loaded: Loaded }) {
  const [range, setRange, sync] = useChartSyncPreset<FlowRange>('3Y')
  const [growthUnit, setGrowthUnit] = useState<'kbd' | 'pct'>('kbd')
  const { weekly, average, growth } = useMemo(() => weeklyProduction(loaded.weekly?.points ?? []), [loaded.weekly])
  const months = useMemo(() => monthlyProduction(loaded.monthly?.points ?? []), [loaded.monthly])
  const lw = latestWeek(weekly), la = average.at(-1), lg = growth.at(-1), lm: Month | undefined = months.at(-1)
  const end = [lw?.date, lm ? `${lm.date.slice(0, 7)}-31` : undefined].filter(Boolean).sort().at(-1)
  const first = weekly[0]?.date
  if (!end || !first) return <p className="px-4 py-3 text-[11px] text-amber">No stored US production series.</p>
  const start = windowStart(lw?.date ?? end, range, first)

  const levelRows = withMonths(weeklyRows({ weekly, average }, start, end) as Row[], months, m => m.value)
  const growthRows = withMonths(weeklyRows(
    { average: growth.map(g => ({
        date: g.date,
        value: growthUnit === 'kbd' ? g.abs : g.pct ?? NaN
      })).filter(g => Number.isFinite(g.value)) },
    start,
    end
  ) as Row[],
    months, m => growthUnit === 'kbd' ? m.yoy : m.yoyPct)
  const gUnit = growthUnit === 'kbd' ? ' kb/d' : '%', gDigits = growthUnit === 'kbd' ? 0 : 1
  const monthNote = 'EIA monthly (no per-month release date stored)'

  return (
    <div className="space-y-3 px-4 py-3">
      {loaded.errors.map(e => <p key={e} className="text-[11px] text-amber">Not loaded: {e}</p>)}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat
          label="Weekly estimate"
          value={grouped(
            lw?.value,
            0,
            ' kb/d'
          )}
          note={lw ? <>{signedGrouped(
            lw.change,
            0,
            ' kb/d'
          )} w/w · w/e {formatDate(lw.date)} · released {wpsrRelease(lw.date)} (rule)</> : 'not loaded'}
        />
        <Stat
          label="4-week average"
          value={grouped(
            la?.value,
            0,
            ' kb/d'
          )}
          note={la ? `four consecutive weeks to ${formatDate(la.date)}` : 'needs four consecutive weeks'}
        />
        <Stat
          label="4-wk avg vs 52 weeks earlier"
          value={lg && lg.date === la?.date ? signedGrouped(lg.abs, 0, ' kb/d') : '—'}
          note={lg && lg.date === la?.date ? `${signedGrouped(
            lg.pct,
            1,
            '%'
          )} · base ${grouped(
            lg.base,
            0
          )} kb/d (w/e ${formatDate(new Date(Date.parse(`${lg.date}T00:00:00Z`) - 364 * 86_400_000).toISOString().slice(
            0,
            10
          ))})` : 'no year-ago 4-week average'}
        />
        <Stat
          label={`Monthly (EIA-914 / PSM) · ${lm ? monthLabel(lm.date) : '—'}`}
          value={grouped(lm?.value, 0, ' kb/d')}
          note={lm ? <>YoY {signedGrouped(
            lm.yoy,
            0,
            ' kb/d'
          )} ({signedGrouped(
            lm.yoyPct,
            1,
            '%'
          )}) · first collected here {lm.firstSeen ? formatDate(lm.firstSeen.slice(
            0,
            10
          )) : 'unknown'}</> : 'not loaded'}
        />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CompactSegmented label="Date range" value={range} onChange={setRange} options={FLOW_RANGES} />
        <CompactSegmented
          label="Growth unit"
          value={growthUnit}
          onChange={setGrowthUnit}
          options={[
            {
              value: 'kbd',
              label: 'YoY kb/d'
            },
            {
              value: 'pct',
              label: 'YoY %'
            }
          ]}
        />
      </div>
      <div className="grid gap-3 xl:grid-cols-2">
        <figure className="min-w-0">
          <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
            <span>Production · kb/d</span>
            <Swatch
              color={WEEKLY_LINE}
              label="Weekly (WCRFPUS2)"
              width={1}
            />
            <Swatch
              color={AVERAGE_LINE}
              label="4-week average"
            />
            <Swatch
              color={MONTHLY_LINE}
              label="Monthly (MCRFPUS2)"
            />
          </figcaption>
          <div className="h-60"><RowsChart
                                  rows={levelRows}
                                  height="100%"
                                  legend={false}
                                  x={xWeeks(levelRows, range)}
                                  sync={sync}
                                  formatAxis={{ left: grouped }}
                                  series={[
                                    {
                                      id: 'weekly',
                                      value: 'weekly',
                                      label: 'Weekly',
                                      color: WEEKLY_LINE,
                                      width: 1,
                                      opacity: 0.7,
                                    },
                                    { id: 'average', value: 'average', label: '4-week average', color: AVERAGE_LINE },
                                    {
                                      id: 'monthly',
                                      value: 'monthly',
                                      label: 'Monthly',
                                      color: MONTHLY_LINE,
                                      interpolation: 'step-after',
                                    },
                                  ]}
                                  tooltip={row => (
                                    <Tip
                                      monthNote={monthNote}
                                      active
                                      payload={[{ payload: row }]}
                                      lines={[
                                        {
                                          key: 'weekly',
                                          label: 'Weekly',
                                          digits: 0,
                                          unit: ' kb/d',
                                        },
                                        {
                                          key: 'average',
                                          label: '4-week average',
                                          digits: 0,
                                          unit: ' kb/d',
                                        },
                                        {
                                          key: 'monthly',
                                          label: 'Monthly',
                                          digits: 0,
                                          unit: ' kb/d',
                                        },
                                      ]}
                                    />
                                  )}
                                /></div>
        </figure>
        <figure className="min-w-0">
          <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
            <span>Year-on-year growth · {growthUnit === 'kbd' ? 'kb/d' : '%'}</span>
            <Swatch color={AVERAGE_LINE} label="4-wk avg vs 52 weeks earlier" /><Swatch color={MONTHLY_LINE} label="Monthly vs same month last year" />
          </figcaption>
          <div className="h-60"><RowsChart
                                  rows={growthRows}
                                  height="100%"
                                  legend={false}
                                  x={xWeeks(growthRows, range)}
                                  sync={sync}
                                  formatAxis={{ left: value => signedGrouped(value) }}
                                  references={[{ value: 0, label: '', color: 'rgb(var(--color-edge))' }]}
                                  series={[
                                    { id: 'average', value: 'average', label: '4-week average YoY', color: AVERAGE_LINE },
                                    {
                                      id: 'monthly',
                                      value: 'monthly',
                                      label: 'Monthly YoY',
                                      color: MONTHLY_LINE,
                                      interpolation: 'step-after',
                                    },
                                  ]}
                                  tooltip={row => (
                                    <Tip
                                      monthNote={monthNote}
                                      active
                                      payload={[{ payload: row }]}
                                      lines={[
                                        {
                                          key: 'average',
                                          label: '4-wk avg YoY',
                                          digits: gDigits,
                                          unit: gUnit,
                                          signed: true,
                                        },
                                        {
                                          key: 'monthly',
                                          label: 'Monthly YoY',
                                          digits: gDigits,
                                          unit: gUnit,
                                          signed: true,
                                        },
                                      ]}
                                    />
                                  )}
                                /></div>
        </figure>
      </div>
      <p className="text-[10px] leading-4 text-muted">
        Both series are EIA US field production of crude oil including lease condensate, in thousand b/d (EIA's MBBL/D).
        {' '}<b className="text-subtle">Weekly</b> (WPSR, {loaded.weekly ? `${weekly[0].date} – ${lw?.date}` : 'not loaded'}) is EIA's model-based estimate; weeks sit on their week ending and are released the following Wednesday (Thursday after a holiday).
        {' '}<b className="text-subtle">Monthly</b> (Petroleum Supply Monthly, built from the EIA-914 survey (crude since 2015) and other sources, as not every state is surveyed directly; {months.length ? `${months[0].date.slice(
          0,
          7
        )} – ${lm?.date.slice(
          0,
          7
        )}` : 'not loaded'}) is drawn as a step across the weeks ending in that month and is revised; EIA publishes it about two months after the
          month, and no release date per month is stored, so only the date it was first collected here is shown.
        {' '}They are never spliced or averaged together. Monthly YoY is the published change from the same month a year earlier;
          weekly YoY compares the 4-week average with the one 52 weeks (364 days) earlier, the repository's weekly
          year-ago rule. Missing weeks or months break the lines; nothing is filled.
        {' '}Current stored vintage; no signal. Full series: <Link
          className="text-accent-text"
          to="/eia/production"
        >Weekly production</Link> (level, change, seasonality) · state detail in its EIA petroleum section · <Link
          className="text-accent-text"
          to="/rigs/oil"
        >Oil rigs</Link>
      </p>
    </div>
  )
}

/** Collapsed by default; the first open loads the weekly and monthly EIA production series. */
export function UsProductionPanel() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? load(signal) : Promise.resolve(null), [requested])
  return (
    <details id="us-production" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>US Production &amp; Growth</h2>
        <span className="text-[11px] text-muted">Weekly estimate · 4-week average · monthly EIA-914 · YoY kb/d and % · EIA</span>
      </summary>
      <DataFreshness sources={['eia_weekly', 'eia_petroleum']} className="px-4 pt-2" />
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Loading EIA production series…" /> : <Body loaded={result.data} />}
      </div>
    </details>
  )
}

