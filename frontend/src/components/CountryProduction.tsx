import { CompactSegmented } from './Controls'
import { useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import {
  commonMonth, COUNTRIES, DEFINITION, definitionProblem, monthReading, overlayYears, reported, seasonalRows, seriesId, windowStartMonth, yoyRows,
  type IntlSeries
} from '../lib/countryProduction'
import { ErrorState, LoadingState } from './LoadingState'
import { DataFreshness } from './DataFreshness'
import { grouped, signedGrouped } from '../lib/numbers'
import { monthLabel } from '../../shared/lib/format'

// Global Country Production Growth on Market Pulse: eight countries from one source and one definition,
// EIA International crude oil including lease condensate (monthly, kb/d), via the existing checksum-verified
// /api/eia-international histories. Calendar-year overlays and published YoY; arithmetic: lib/countryProduction.ts.
// Collapsed and loaded only when opened. Descriptive; no signal or score.

// Newest year strongest; older years fade (same idea as the per-year seasonal inventory lines).
const YEAR_COLORS = ['#f2f4f7', '#3987e5', '#2ea043', '#d9a426', '#9085e9']
const GROWTH = '#37d39a', DECLINE = '#ff6b6b'


type Country = typeof COUNTRIES[number]
type Loaded = { series: Array<{ country: Country; data: IntlSeries }>; errors: string[] }

async function load(signal: AbortSignal): Promise<Loaded> {
  const results = await Promise.allSettled(COUNTRIES.map(c => api.eiaInternationalSeries(seriesId(c.iso3), signal)))
  const errors: string[] = []
  const series = results.flatMap((r, i) => {
    const country = COUNTRIES[i]
    if (r.status === 'rejected') {
      errors.push(`${country.name}: ${r.reason?.message ?? 'not loaded'}`)
      return []
    }
    // A series with another product, unit or frequency is left out with its reason, never shown beside the others.
    const problem = definitionProblem(r.value, country.iso3)
    if (problem) {
      errors.push(`${country.name}: ${problem}; not shown`)
      return []
    }
    if (!reported(r.value.points).length) {
      errors.push(`${country.name}: no numeric observations`)
      return []
    }
    return [{ country, data: r.value }]
  })
  return { series, errors }
}


function Box({ children }: { children: ReactNode }) {
  return <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">{children}</div>
}

type View = 'seasonal' | 'yoy'
type GrowthUnit = 'kbd' | 'pct'
type YoyRange = '5Y' | '10Y'

function SeasonalTip({ active, payload, years }: { active?: boolean; payload?: Array<{ payload: Record<string, number | string | null> }>; years: number[] }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <Box>
      <p className="font-semibold text-foreground">{row.month}</p>
      {years.map((y, i) => <p
        key={y}
        style={{ color: YEAR_COLORS[i] }}
      >{y}: <b className="font-mono">
          {row[String(y)] == null ? 'not reported' : `${grouped(row[String(y)] as number)} kb/d`}
        </b></p>)}
    </Box>
  )
}

function YoyTip({ active, payload, unit }: {
  active?: boolean;
  payload?: Array<{ payload: {
      month: string;
      kbd: number | null;
      pct: number | null;
      value: number
    } }>;
  unit: GrowthUnit
}) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <Box>
      <p className="font-semibold text-foreground">{monthLabel(row.month)}</p>
      <p>Production <b className="font-mono">{grouped(row.value)} kb/d</b></p>
      <p>YoY <b className="font-mono">{signedGrouped(row.kbd, 0, ' kb/d')}</b> ({signedGrouped(row.pct, 1, '%')})</p>
      {row[unit] == null ? <p className="text-amber">No same month a year earlier (or a zero base for %)</p> : null}
    </Box>
  )
}

function CountryCard({ country, data, common, view, unit, range }: {
  country: Country;
  data: IntlSeries;
  common: string | null;
  view: View;
  unit: GrowthUnit;
  range: YoyRange
}) {
  const points = data.points
  const last = reported(points).at(-1)!
  const years = useMemo(() => overlayYears(points), [points])
  const seasonal = useMemo(() => seasonalRows(points, years), [points, years])
  const yoy = useMemo(() => yoyRows(points, windowStartMonth(last.date, range === '5Y' ? 5 : 10)), [points, last.date, range])
  const atCommon = monthReading(points, common), atLast = monthReading(points, last.date)
  const headline = atCommon ?? atLast
  const tone = headline?.yoy == null ? 'text-subtle' : headline.yoy > 0 ? 'text-positive' : headline.yoy < 0 ? 'text-negative' : 'text-subtle'
  const m = data.meta
  return (
    <section className="min-w-0 rounded-lg border border-edge/70 p-2.5" aria-label={`${country.name} crude production`}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-2">
        <h3 className="text-xs font-semibold text-foreground">
          {m.country ? <Link
            className="hover:text-accent-text hover:underline"
            to={`/energy/countries/${m.country}/production`}
          >
            {country.name}
          </Link> : country.name}
        </h3>
        <DataFreshness sources={[
          'official_production',
          'jodi',
          'eia_international'
        ]} />
        <span className="font-mono text-[11px] text-foreground">{grouped(headline?.value)} kb/d</span>
      </div>
      <p className="text-[10px] text-muted">
        {headline ? monthLabel(headline.month) : '—'} · YoY <b className={`font-mono ${tone}`}>
          {signedGrouped(
            headline?.yoy,
            0,
            ' kb/d'
          )}
        </b> ({signedGrouped(
          headline?.yoyPct,
          1,
          '%'
        )})
        {atCommon && last.date !== common ? <> · newer: {monthLabel(last.date)} {signedGrouped(atLast?.yoy, 0, ' kb/d')}</> : null}
        {!atCommon && common ? <span className="text-amber"> · no {monthLabel(common)} value</span> : null}
      </p>
      <div className="mt-1 h-36"><>{view === 'seasonal' ? (
          <RowsChart
            rows={seasonal}
            height={'100%'}
            x={{ kind: 'category', value: 'month' }}
            formatAxis={{ left: v => grouped(Number(v)) }}
            domain={{ left: ['auto', 'auto'] }}
            legend={false}
            series={[
              ...[...years].reverse().map(y => {
                const i = years.indexOf(y)
                return {
                  id: String(y),
                  value: String(y),
                  label: String(y),
                  color: YEAR_COLORS[i],
                  width: i === 0 ? 2.25 : 1.25,
                  opacity: i === 0 ? 1 : 0.8,
                }
              }),
            ]}
            tooltip={(row, _label, entries) => <SeasonalTip years={years} active payload={rowTooltipEntries(row, entries)} />}
          />
        ) : (
          <RowsChart
            rows={yoy}
            height={'100%'}
            x={{
              kind: 'category',
              value: 'month',
              tick: v => `'${String(v).slice(2, 4)}`,
              ticks: yoy
                .filter(r => r.month.endsWith('-01') && Number(r.month.slice(0, 4)) % (range === '5Y' ? 1 : 2) === 0)
                .map(r => r.month),
            }}
            formatAxis={{ left: v => signedGrouped(Number(v)) }}
            legend={false}
            references={[{ value: 0, color: 'rgb(var(--color-edge))', label: '' }]}
            series={[
              {
                id: unit,
                value: unit,
                label: unit,
                kind: 'bar' as const,
                bars: r => ({ fill: (r[unit] ?? 0) >= 0 ? GROWTH : DECLINE, opacity: 0.75 }),
              },
            ]}
            tooltip={(row, _label, entries) => <YoyTip unit={unit} active payload={rowTooltipEntries(row, entries)} />}
          />
        )}</></div>
      <p className="text-[9px] leading-3 text-muted">
        {view === 'seasonal' ? years.map((y, i) => <span key={y} className="mr-1.5" style={{ color: YEAR_COLORS[i] }}>{y}</span>) : null}
        {m.freshness ? `${m.freshness} · ` : ''}{m.reporting_delay_days != null ? `${m.reporting_delay_days} d since month end` : ''}
      </p>
    </section>
  )
}

function Body({ loaded }: { loaded: Loaded }) {
  const [view, setView] = useState<View>('seasonal')
  const [unit, setUnit] = useState<GrowthUnit>('kbd')
  const [range, setRange] = useState<YoyRange>('5Y')
  const common = useMemo(() => commonMonth(loaded.series.map(s => s.data)), [loaded.series])
  const checked = loaded.series.map(s => s.data.meta.checked_at).filter(Boolean).sort().at(-1)
  return (
    <div className="space-y-3 px-4 py-3">
      {loaded.errors.map(e => <p key={e} className="text-[11px] text-amber">Not loaded: {e}</p>)}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-muted">Headline month: <b className="text-subtle">
          {common ? monthLabel(common) : 'no month common to all countries'}
        </b>, the newest month every shown country reports · {loaded.series.length}/{COUNTRIES.length} countries</p>
        <div className="flex flex-wrap gap-1.5">
          <CompactSegmented
            label="View"
            value={view}
            onChange={setView}
            options={[
              {
                value: 'seasonal',
                label: 'Seasonal years'
              },
              {
                value: 'yoy',
                label: 'YoY growth'
              }
            ]}
          />
          {view === 'yoy' ? <>
            <CompactSegmented label="Growth unit" value={unit} onChange={setUnit} options={[{ value: 'kbd', label: 'kb/d' }, { value: 'pct', label: '%' }]} />
            <CompactSegmented label="Window" value={range} onChange={setRange} options={[{ value: '5Y', label: '5Y' }, { value: '10Y', label: '10Y' }]} />
          </> : null}
        </div>
      </div>
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        {loaded.series.map(s => <CountryCard key={s.country.iso3} country={s.country} data={s.data} common={common} view={view} unit={unit} range={range} />)}
      </div>
      <p className="text-[10px] leading-4 text-muted">
        Every country uses one definition: EIA International Energy Statistics, product 57, <b className="text-subtle">
          {DEFINITION.title}
        </b>, monthly average rate in kb/d
        {' '}(NGPL and other liquids excluded, so OPEC secondary-source crude, which excludes condensate, and national oil-plus-NGL totals are not comparable).
        {' '}Each chart has its own scale. <b className="text-subtle">Seasonal years</b>: one line per calendar year, the newest year bold; a month not reported is a break. <b className="text-subtle">YoY</b>: the published change from the same month a year earlier
        {' '}(eia/international_build.py, exact calendar lag); no base month or a zero base leaves the bar empty (Guyana's first positive month is December 2019).
        {' '}Russia has no values before January 1992 (EIA does not splice the former USSR). The United States here is the EIA
          International series, which can differ slightly from the domestic EIA monthly series in <a
          className="text-accent-text"
          href="#us-production"
        >US Production &amp; Growth</a>.
        {' '}The EIA API supplies no publication dates, so values are the current stored vintage{checked ? ` (checked ${checked.slice(
          0,
          10
        )})` : ''} placed on the month they describe, not when they became known; recent months can be revised.
        {' '}No signal. Single-country history, other definitions and source comparisons: each country's Production page (click its
          name) · official national series: <Link
          className="text-accent-text"
          to="/energy/production"
        >Production</Link>
      </p>
    </div>
  )
}

/** Collapsed by default; the first open loads the eight EIA International histories. */
export function CountryProductionPanel() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? load(signal) : Promise.resolve(null), [requested])
  return (
    <details id="country-production" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>Global Country Production Growth</h2>
        <span className="text-[11px] text-muted">US · Russia · Brazil · Canada · Guyana · Argentina · Colombia · Venezuela · crude + condensate · EIA International</span>
      </summary>
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Loading EIA International production…" /> : <Body loaded={result.data} />}
      </div>
    </details>
  )
}
