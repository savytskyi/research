import { fetchJson } from '../lib/http.ts'
import { useMemo } from 'react'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { useApi } from '../hooks/useApi'
import { seasonalRows } from '../lib/countryProduction'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'
import { fixed } from '../lib/numbers.ts'
import { monthLabel } from '../../shared/lib/format.ts'

// OPEC and OPEC+ crude production by calendar year, from the prepared STEO index (`opec_crude_seasonal` /
// `opec_plus_crude_seasonal`, steo/build.py). One membership definition for every year: the newest STEO release's list.
// Both charts are EIA STEO only; OPEC MOMR figures are never mixed in.

export type OpecSeasonal = {
  series: string;
  label: string;
  table: string;
  unit: string;
  members: string[] | null;
  vintage: string;
  released: string;
  source: string
  first_month: string;
  latest_month: string;
  notes: string[];
  points: Array<{ period: string; value: number; vintage: string }>
  splice: null | {
    vintage: string;
    released: string;
    source: string;
    months: string[];
    removed_members: string[];
    verified_months: [string, string];
    verified_count: number;
    max_abs_difference: number
  }
}

// Newest year strongest (same scheme as Global Country Production Growth), one more colour for six years.
const YEAR_COLORS = ['#f2f4f7', '#3987e5', '#2ea043', '#d9a426', '#9085e9', '#e8737a']

/** Calendar years from the first served month to the latest, newest first. */
export function seasonalYears(data: OpecSeasonal) {
  const first = Number(data.first_month.slice(0, 4)), last = Number(data.latest_month.slice(0, 4))
  return Array.from({ length: last - first + 1 }, (_, i) => last - i)
}

function Tip({ active, payload, years }: { active?: boolean; payload?: Array<{ payload: Record<string, number | string | null> }>; years: number[] }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
    <p className="font-semibold text-foreground">{row.month}</p>
    {years.map((y, i) => row[String(y)] == null ? null : <p
      key={y}
      style={{ color: YEAR_COLORS[i] }}
    >{y}: <b className="font-mono">{fixed(row[String(y)] as number)} mb/d</b></p>)}
  </div>
}

type Variant = 'opec' | 'opecplus'
const VARIANTS: Record<Variant, {
  key: 'opec_crude_seasonal' | 'opec_plus_crude_seasonal';
  title: string;
  table: string;
  row: string;
  definition: (data: OpecSeasonal) => string
}> = {
  opec: {
    key: 'opec_crude_seasonal',
    title: 'OPEC Crude Production (OPEC only) — Seasonality · mb/d',
    table: '3a',
    row: 'OPEC crude oil production',
    definition: data => `OPEC only, not OPEC+. Every year uses the same ${data.members?.length ?? '?'} members, EIA's current list: ${data.members?.join(', ') ?? 'not published'}. EIA restates history to this list, so earlier members (Angola until 2023, the United Arab Emirates) are excluded from every year.`,
  },
  opecplus: {
    key: 'opec_plus_crude_seasonal',
    title: 'OPEC+ Crude Production — Seasonality · mb/d',
    table: '3d',
    row: 'OPEC+ total',
    definition: data => `EIA's OPEC+ total: OPEC members subject to the OPEC+ agreements plus the other participants (not Iran, Libya or Venezuela). Every year uses the same ${data.members?.length ?? '?'} countries, EIA's current list: ${data.members?.join(', ') ?? 'not published'}. EIA restates history to this list, so the United Arab Emirates is excluded from every year.`,
  },
}

export function OpecCrudeSeasonalChart({ data, variant = 'opec' }: { data: OpecSeasonal; variant?: Variant }) {
  const meta = VARIANTS[variant]
  const years = useMemo(() => seasonalYears(data), [data])
  const rows = useMemo(() => seasonalRows(data.points.map(p => ({ date: p.period, value: p.value })), years), [data, years])
  const latest = data.points.at(-1)!
  const yearAgo = data.points.find(p => p.period === `${Number(latest.period.slice(0, 4)) - 1}${latest.period.slice(4)}`)
  const splice = data.splice
  return <>
    <p className="text-sm">Latest month <b>{monthLabel(data.latest_month)}</b>: <b className="font-mono">{fixed(latest.value)} mb/d</b>
      {yearAgo ? <span className="text-muted"> · a year earlier {fixed(yearAgo.value)} mb/d ({latest.value >= yearAgo.value ? '+' : '−'}{fixed(Math.abs(latest.value - yearAgo.value))})</span> : null}</p>
    <div className="h-72"><RowsChart
                            rows={rows}
                            height={'100%'}
                            x={{ kind: 'category', value: 'month' }}
                            formatAxis={{ left: v => Number(v).toFixed(0) }}
                            domain={{ left: ['auto', 'auto'] }}
                            legend={false}
                            series={[
                              ...[...years].reverse().map(y => {
                                const i = years.indexOf(y)
                                return {
                                  id: String(y),
                                  value: String(y),
                                  label: String(y),
                                  color: YEAR_COLORS[i % YEAR_COLORS.length],
                                  width: i === 0 ? 2.5 : 1.25,
                                  opacity: i === 0 ? 1 : 0.85,
                                }
                              }),
                            ]}
                            tooltip={(row, _label, entries) => (
                              <Tip years={years} active payload={rowTooltipEntries(row, entries)} />
                            )}
                          /></div>
    <p className="text-xs">
      {years.map((y, i) => <span
        key={y}
        className="mr-2 font-semibold"
        style={{ color: YEAR_COLORS[i % YEAR_COLORS.length] }}
      >
        {y}
      </span>)}
    </p>
    <p className="text-xs text-muted">
      Source: <a
        className="underline"
        href={data.source}
      >EIA Short-Term Energy Outlook {data.vintage}</a> (released {data.released}), table {meta.table}, {meta.row} (<code>
        {data.series}
      </code>), monthly average, mb/d, reported history only (no forecasts).
      {' '}Latest data month: <b className="text-subtle">{monthLabel(data.latest_month)}</b>.
      {' '}{meta.definition(data)}
      {splice ? <>{' '}{splice.months[0].slice(
        0,
        4
      )} comes from <a
        className="underline"
        href={splice.source}
      >STEO {splice.vintage}</a>, the last release with those months, minus its published {splice.removed_members.join(', ')} crude rows; that adjustment matches {data.vintage} within {fixed(splice.max_abs_difference)} mb/d over {splice.verified_count} settled months ({splice.verified_months[0]} to {splice.verified_months[1]}).</> : null}
      {' '}STEO history can include EIA estimates and is revised; OPEC's MOMR secondary-source totals use another definition and are not comparable.
    </p>
    {data.notes.map(n => <p key={n} className="text-xs text-amber-300">{n}</p>)}
  </>
}

export function OpecCrudeSeasonalPanel({ variant = 'opec' }: { variant?: Variant }) {
  const meta = VARIANTS[variant]
  const loaded = useApi(async signal => {
    const data = await fetchJson<Partial<Record<typeof meta.key, OpecSeasonal | null>>>('/api/steo', { signal, failure: 'EIA STEO prepared data unavailable' })
    return data[meta.key] ?? null
  }, [variant])
  return <section
    className="rounded-xl border border-edge bg-panel p-5 space-y-3"
    aria-label={`${variant === 'opec' ? 'OPEC' : 'OPEC+'} crude production seasonality`}
  >
    <h2 className="font-semibold">{meta.title}</h2><DataFreshness sources={['steo']} />
    {loaded.loading ? <LoadingState /> : loaded.error ? <ErrorState message={loaded.error} />
      : !loaded.data?.points.length ? <p className="text-sm text-muted">No prepared {variant === 'opec' ? 'OPEC' : 'OPEC+'} crude series. Run python steo/sync.py --rebuild.</p>
      : <OpecCrudeSeasonalChart data={loaded.data} variant={variant} />}
  </section>
}
