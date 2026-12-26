import { fetchJson } from '../lib/http.ts'
import { comparisonGaps } from '../lib/eiaInternational'
import { rangePoints } from '../lib/energy'
import { periodLabel, windowChange } from '../lib/energyExplorer'
import { useMemo, useState } from 'react'
import { SegmentedControl } from './Controls'
import { Methodology, changeTone } from './EnergyExplorer'
import { useApi } from '../hooks/useApi'
import { LoadingState, ErrorState } from './LoadingState'
import { TimeSeriesChart } from './TimeSeriesChart'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers.ts'

type Point = { date: string; value: number | null; change_pct?: number | null; yoy_pct?: number | null }
type Meta = {
  id: string;
  country: string | null;
  name: string;
  title: string;
  metric: string;
  frequency: string;
  region: string | null;
  latest: Point | null;
  first_period: string;
  last_period: string;
  first_numeric_period: string | null;
  last_numeric_period: string | null;
  numeric_observations: number;
  null_observations: number;
  expected_periods: number;
  missing_periods: number;
  reporting_delay_days: number | null;
  freshness: string;
  sync_status: string
}
type Comparison = {
  id: string;
  country: string;
  source: string;
  definition: string;
  interpretation: string;
  observations: number;
  first_common: string;
  last_common: string;
  latest: {
    eia: number;
    other: number;
    difference: number;
    difference_pct: number | null;
    date: string
  }
}
type Catalog = {
  generation: string;
  series: Meta[];
  comparisons: Comparison[];
  methodology: string;
  aggregate_method: string;
  countries_with_numeric_data: number;
  retention_health?: {
    status: string;
    error?: string
  };
  comparison_health?: Record<string, {
    status: string;
    error?: string
  }>;
  health: Record<string, {
    status: string;
    error?: string;
    checked_at?: string
  }>
}
const number = (value: Reading) => localNumber(value, 2, 'N/A')
async function request<T>(id?: string, generation?: string, signal?: AbortSignal): Promise<T> {
  return fetchJson(`/api/eia-international${id ? `?id=${encodeURIComponent(id)}&generation=${encodeURIComponent(generation || '')}` : ''}`, { signal, failure: 'International data unavailable' })
}

export function EiaInternational({ country }: { country?: string }) {
  const result = useApi(signal => request<Catalog>(undefined, undefined, signal), [])
  const [selected, setSelected] = useState('')
  if (result.loading) return <LoadingState />
  if (result.error || !result.data) return <ErrorState message={result.error || 'International data unavailable'} />
  const data = result.data
  const series = data.series.filter(s => country ? s.country === country : !!s.region)
  const active = series.find(s => s.id === selected) || series.find(s => s.frequency === 'monthly' && s.title.startsWith('Crude') && (country || s.name === 'World')) || series[0]
  const comparisons = data.comparisons.filter(c => !country || c.country === country)
  return <section className="rounded-xl border border-edge bg-panel p-3 lg:p-4 space-y-3" aria-label="EIA International Energy Statistics">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 className="text-sm font-semibold">EIA International Energy Statistics</h2>
      <DataFreshness sources={['eia_international']} />
      <span className="text-[11px] text-muted">{data.countries_with_numeric_data} countries with numeric history{active ? ` · latest ${active.last_numeric_period?.slice(
        0,
        7
      ) || 'N/A'} · ${active.freshness} · sync ${active.sync_status}` : ''}</span>
    </div>
    <Methodology>
      <p>
        {data.methodology}
      </p>
      <p>{data.aggregate_method} Country rankings are in the rankings panel (choose an EIA International definition).</p>
    </Methodology>
    {Object.entries(data.health).filter(([, h]) => h.status !== 'ok').map(([key, h]) => <p
      className="text-xs text-amber-300"
      key={key}
    >{key}: {h.status} · {h.error} · retained last successful history</p>)}
    {Object.entries(data.comparison_health || {}).filter(([, h]) => h.status !== 'ok').map(([key, h]) => <p
      className="text-xs text-amber-300"
      key={key}
    >Comparison {key}: {h.status} · {h.error}</p>)}
    {data.retention_health?.status === 'error' ? <p className="text-xs text-amber-300">Presentation retention failed: {data.retention_health.error}</p> : null}
     {active ? <>
      <label className="block text-[11px] text-muted">Series<select
        className="mt-0.5 block w-full rounded-md border border-edge bg-ink px-2 py-1.5 text-sm text-foreground"
        value={active.id}
        onChange={e => setSelected(e.target.value)}
      >
        {series.map(s => <option
          key={s.id}
          value={s.id}
        >{s.name} · {s.title} · {s.metric} · {s.frequency}</option>)}
      </select></label>
      <p className="text-sm">Latest numeric <strong>{number(active.latest?.value)} kb/d</strong> · observation {active.last_numeric_period?.slice(
        0,
        7
      ) || 'N/A'}{active.frequency === 'monthly' ? <> · MoM <span className={changeTone(active.latest?.change_pct)}>{number(active.latest?.change_pct)}%</span></> : ''} · YoY <span className={changeTone(active.latest?.yoy_pct)}>{number(active.latest?.yoy_pct)}%</span></p>
      <p className="text-[11px] text-muted">Reporting delay: {number(active.reporting_delay_days)} days since latest numeric period end · {active.freshness}. Publication lag: unknown. Source rows {active.first_period}–{active.last_period}; numeric history {active.first_numeric_period?.slice(
        0,
        7
      ) || 'N/A'}–{active.last_numeric_period?.slice(
        0,
        7
      ) || 'N/A'} · {active.numeric_observations}/{active.expected_periods} numeric observations · {active.null_observations} reported nulls · {active.missing_periods} absent periods.</p>
      <History key={active.id} id={active.id} generation={data.generation} title={active.title} frequency={active.frequency} />
    </> : <p>No retained international history for this selection.</p>}
    {country ? <details className="text-xs">
      <summary className="cursor-pointer text-[11px] font-medium text-muted hover:text-foreground">Historical coverage by definition ({series.length})</summary>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full min-w-[560px] text-left text-xs tabular-nums">
          <thead className="text-muted">
            <tr>
              {[
                'Series',
                'Frequency',
                'Numeric history',
                'Numeric / expected',
                'Delay days'
              ].map(x => <th
                className="py-1 pr-3 font-medium"
                key={x}
              >
                {x}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {series.map(s => <tr
              className="border-t border-edge/60"
              key={s.id}
            >
              <td className="py-1 pr-3">{s.title} · {s.metric}</td>
              <td>
                {s.frequency}
              </td>
              <td>{s.first_numeric_period?.slice(
                0,
                7
              ) || 'N/A'} – {s.last_numeric_period?.slice(
                0,
                7
              ) || 'N/A'}</td>
              <td>{s.numeric_observations} / {s.expected_periods}</td>
              <td>
                {number(s.reporting_delay_days)}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
    </details> : null}
    <details className="text-xs">
      <summary className="cursor-pointer text-[11px] font-medium text-muted hover:text-foreground">Same-month EIA / JODI / OPEC source comparisons ({comparisons.length})</summary>
      <p className="text-xs text-muted">Differences preserve each source definition and vintage. OPEC crude excludes condensate. These differences cannot be
        used to estimate condensate or identify an error. Missing source overlap remains unavailable.</p>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              {[
                'Country / source',
                'Definition',
                'Common month',
                'EIA kb/d',
                'Other kb/d',
                'Difference kb/d',
                'Difference %',
                'Common history'
              ].map(x => <th key={x}>
                {x}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {comparisons.map(c => <tr key={c.id}>
              <td>{c.country} · {c.source}</td>
              <td>
                {c.definition}
              </td>
              <td>
                {c.latest.date.slice(
                  0,
                  7
                )}
              </td>
              <td>
                {number(c.latest.eia)}
              </td>
              <td>
                {number(c.latest.other)}
              </td>
              <td>
                {number(c.latest.difference)}
              </td>
              <td>
                {number(c.latest.difference_pct)}
              </td>
              <td>{c.first_common.slice(
                0,
                7
              )}–{c.last_common.slice(
                0,
                7
              )} ({c.observations})</td>
            </tr>)}
          </tbody>
        </table>
      </div>
      {country ? comparisons.map(c => <details key={c.id}>
        <summary>{c.source} comparison trend</summary>
        <ComparisonHistory
          id={c.id}
          generation={data.generation}
        />
      </details>) : null}
    </details>
  </section>
}
const historyRanges = ['1Y', '5Y', '10Y', '20Y', 'MAX']
function History({ id, generation, title, frequency }: { id: string; generation: string; title: string; frequency: string }) {
  const result = useApi(signal => request<{ points: Point[] }>(id, generation, signal), [id, generation])
  const [range, setRange] = useState(frequency === 'annual' ? '20Y' : '10Y')
  const windowed = useMemo(() => rangePoints(result.data?.points || [], range), [result.data, range])
  if (result.loading) return <LoadingState />
  if (result.error || !result.data) return <ErrorState message={result.error || 'History unavailable'} />
  // Insert missing calendar periods to prevent a line connecting across absent reports.
  const points: Point[] = []
  const annual = id.startsWith('annual')
  for (const p of windowed) {
    if (points.length) {
      const date = new Date(points.at(-1)!.date)
      if (annual) date.setUTCFullYear(date.getUTCFullYear() + 1)
      else date.setUTCMonth(date.getUTCMonth() + 1)
      while (date.toISOString().slice(0, 10) < p.date) {
        points.push({ date: date.toISOString().slice(0, 10), value: null })
        if (annual) date.setUTCFullYear(date.getUTCFullYear() + 1)
        else date.setUTCMonth(date.getUTCMonth() + 1)
      }
    }
    points.push(p)
  }
  const change = windowChange(points)
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
      <p>Change · {range === 'MAX' ? 'all' : range} <strong className={changeTone(change?.abs)}>
        {change ? `${change.abs > 0 ? '+' : ''}${number(change.abs)} kb/d` : '—'}
      </strong>{change?.pct != null ? <strong className={`ml-1 ${changeTone(change.pct)}`}>({change.pct > 0 ? '+' : ''}{change.pct.toFixed(1)}%)</strong> : null}
        <span className="ml-2 text-xs text-muted">
          {change ? `${periodLabel(
            change.startDate,
            frequency
          )} → ${periodLabel(
            change.endDate,
            frequency
          )}` : ''}
        </span></p>
      <SegmentedControl
        label="EIA International time range"
        value={range}
        onChange={setRange}
        options={historyRanges.filter(r => frequency !== 'annual' || r !== '1Y').map(value => ({
          value,
          label: value === 'MAX' ? 'All' : value
        }))}
      />
    </div>
    <TimeSeriesChart
      data={points.map(p => ({
        date: p.date,
        value: p.value
      }))}
      series={[{
        key: 'value',
        name: title,
        color: '#4cc9f0'
      }]}
      unit="kb/d"
      lineType="linear"
      height={300}
    />
  </div>
}
function ComparisonHistory({ id, generation }: { id: string; generation: string }) {
  const result = useApi(signal => request<{ points: Array<{ date: string; eia: number; other: number }> }>(id, generation, signal), [id, generation])
  if (result.loading) return <LoadingState />
  if (result.error || !result.data) return <ErrorState message={result.error || 'Comparison unavailable'} />
  return <TimeSeriesChart
    data={comparisonGaps(result.data.points)}
    series={[
      {
        key: 'eia',
        name: 'EIA crude including lease condensate',
        color: '#4cc9f0'
      },
      {
        key: 'other',
        name: 'Comparison source · separate definition',
        color: '#f59e0b'
      }
    ]}
    unit="kb/d"
    lineType="linear"
    showBrush
  />
}
