import { cachedJson } from '../lib/http.ts'
import { withGaps } from '../lib/energy'
import { Methodology } from './EnergyExplorer'
import type { EnergyFrequency } from '../../shared/types/energy'
import { useMemo, useState } from 'react'
import { useApi } from '../hooks/useApi'
import { TimeSeriesChart } from './TimeSeriesChart'
import { RangeControl } from './Controls'
import { filterRange, type RangeKey } from '../../shared/lib/stats'
import type { TimePoint } from '../../shared/types/data'
import { DataFreshness } from './DataFreshness'
import { localNumber } from '../lib/numbers.ts'

type PetroleumPoint = TimePoint & {
  value: number | null;
  change?: number | null;
  yoy?: number | null;
  average4?: number | null;
  average3m?: number | null;
  origin_share_pct?: number | null;
  share_change_pp?: number | null;
  seasonal_deviation?: number | null
}
type Meta = {
  id: string;
  dimension_key?: string;
  generation?: string;
  latest_observed?: PetroleumPoint;
  title: string;
  dataset: string;
  dimension?: string;
  frequency: string;
  unit: string;
  publication_status: string;
  note: string;
  source_url: string;
  sections: string[];
  history_start: string;
  latest_period: string;
  latest_value: number | null;
  latest_indicators: PetroleumPoint;
  observations: number;
  summary: { percentile_5y: number | null } | null
}
type Catalog = { series: Meta[]; generated_at: string | null; methodology: string; health: Record<string, unknown> }
// Several sections on one page share the 1.3 MB catalog.
const get = cachedJson({
  ttlMs: 60_000,
  maxEntries: 256,
  cache: 'no-store',
  failure: 'EIA petroleum data could not be loaded'
})

function fetchData<T>(id?: string, generation?: string, signal?: AbortSignal): Promise<T> {
  const url = `/api/eia-petroleum${id ? `?id=${encodeURIComponent(id)}${generation ? `&generation=${generation}` : ''}` : ''}`
  return get<T>(url, signal)
}

const number = (value: unknown) => localNumber(typeof value === 'number' ? value : null, 3, 'Unavailable')

function PetroleumHistory({ meta }: { meta: Meta }) {
  const { data, error, loading } = useApi(signal => fetchData<{ points: PetroleumPoint[] }>(meta.id, meta.generation, signal), [meta.id, meta.generation])
  const [range, setRange] = useState<RangeKey>('5Y')
  const [mode, setMode] = useState('value')
  const options = [
    {
      key: 'value',
      label: 'Level'
    },
    {
      key: 'change',
      label: meta.frequency === 'weekly' ? 'WoW change' : 'MoM change'
    },
    {
      key: 'change_pct',
      label: meta.frequency === 'weekly' ? 'WoW change (%)' : 'MoM change (%)'
    },
    {
      key: 'yoy_pct',
      label: 'YoY change (%)'
    },
    {
      key: 'percentile5y',
      label: '5-year historical percentile'
    },
    {
      key: 'yoy',
      label: meta.frequency === 'weekly' ? 'YoY change (52 weeks)' : 'YoY change'
    },
    {
      key: meta.frequency === 'weekly' ? 'average4' : 'average3m',
      label: meta.frequency === 'weekly' ? '4-week average' : '3-month trend'
    },
    ...(meta.dataset === 'origins' ? [
      {
        key: 'origin_share_pct',
        label: 'Share of U.S. imports (%)'
      },
      {
        key: 'share_change_pp',
        label: 'Share change (pp)'
      }
    ] : []),
    ...(meta.dataset === 'stocks' ? [
      {
        key: 'seasonal_deviation',
        label: 'Deviation from prior 5-year seasonal mean'
      },
      {
        key: 'seasonal_deviation_pct',
        label: 'Seasonal stock deviation (%)'
      }
    ] : [])
  ]
  const chart = useMemo(
    () => filterRange(
      withGaps(
        (data?.points || []).map(p => ({
          date: p.date,
          value: typeof p[mode] === 'number' ? p[mode] as number : null
        })),
        meta.frequency as EnergyFrequency
      ) as TimePoint[],
      range
    ),
    [
      data,
      mode,
      range,
      meta.frequency
    ]
  )
  if (loading) return <p className="text-sm text-muted">Loading petroleum history…</p>
  if (error) return <p role="alert" className="text-sm text-amber-300">{error}</p>
  return <>
    <div className="flex flex-wrap gap-3 justify-between">
      <select
        aria-label="Petroleum indicator"
        className="rounded border border-edge bg-ink p-2 text-sm"
        value={mode}
        onChange={e => setMode(e.target.value)}
      >
        {options.map(o => <option
          key={o.key}
          value={o.key}
        >
          {o.label}
        </option>)}
      </select>
      <RangeControl
        value={range}
        onChange={setRange}
      />
    </div>
    <TimeSeriesChart
      data={chart}
      series={[{
        key: 'value',
        name: options.find(o => o.key === mode)?.label || 'Level',
        color: '#4cc9f0'
      }]}
      unit={[
        'origin_share_pct',
        'change_pct',
        'yoy_pct',
        'seasonal_deviation_pct',
        'percentile5y'
      ].includes(mode) ? '%' : mode === 'share_change_pp' ? 'pp' : meta.unit}
      zeroLine={[
        'change',
        'yoy',
        'seasonal_deviation',
        'share_change_pp',
        'change_pct',
        'yoy_pct',
        'seasonal_deviation_pct'
      ].includes(mode)}
    />
  </>
}

export function EiaPetroleum({ section, country }: { section: string; country?: string }) {
  const { data, error, loading } = useApi(signal => fetchData<Catalog>(undefined, undefined, signal), [])
  const [selected, setSelected] = useState('')
  const [dataset, setDataset] = useState('')
  const [search, setSearch] = useState('')
  const series = useMemo(
    () => data?.series.filter(s => s.sections.includes(section) && (!dataset || s.dataset === dataset) && `${s.title} ${s.dimension_key || ''}`.toLowerCase().includes(search.toLowerCase())) || [],
    [
      data,
      section,
      dataset,
      search
    ]
  )
  const active = series.find(s => s.id === selected) || series[0]
  if (country && country !== 'US') return null
  if (loading) return <p className="text-sm text-muted">Loading EIA petroleum coverage…</p>
  if (error) return <p role="alert" className="text-sm text-amber-300">{error}</p>
  const status = data?.health.eia_petroleum as Record<string, {
    status?: string;
    checked_at?: string;
    publication_event?: { release_date?: string | null }
  }> | undefined
  const company = data?.health.eia_company as { cached_files?: number } | undefined
  const latest = active?.latest_indicators
  return <section className="rounded-xl border border-edge bg-panel p-5 space-y-4">
    <h2 className="text-base font-semibold">U.S. EIA petroleum · weekly and monthly surveys</h2>
    <DataFreshness sources={['eia_petroleum', 'eia_weekly']} />
    <Methodology>
      <p>Weekly preliminary estimates and monthly revisable or final archive figures remain separate. Retail price weeks use Monday dates. {data?.methodology}</p>
    </Methodology>
    {status && Object.entries(status).some(([, v]) => v.status === 'error') ? <p
      role="status"
      className="text-sm text-amber-300"
    >Some EIA datasets failed to refresh; cached history is retained. {Object.entries(status).filter(([, v]) => v.status === 'error').map(([k]) => k).join(', ')}</p> : null}
    {company ? <p className="text-xs text-muted">Company-level imports: {company.cached_files ?? 0} workbooks imported. Newer workbooks are imported manually.</p> : null}
    <div className="flex flex-wrap gap-3">
      <label className="text-xs">Dataset<select
        className="ml-2 rounded border border-edge bg-ink p-2"
        value={dataset}
        onChange={e => setDataset(e.target.value)}
      >
        <option value="">All</option>
        {[...new Set(data?.series.filter(s => s.sections.includes(section)).map(s => s.dataset))].map(d => <option key={d}>
          {d}
        </option>)}
      </select></label>
      <input
        aria-label="Find EIA petroleum series"
        placeholder="Find state, country, company or port"
        className="rounded border border-edge bg-ink p-2 text-sm"
        value={search}
        onChange={e => setSearch(e.target.value)}
      />
    </div>
    {active ? <>
      <label className="block text-xs">{series.length} series<select
        aria-label="EIA petroleum series"
        className="mt-2 block w-full rounded border border-edge bg-ink p-2"
        value={active.id}
        onChange={e => setSelected(e.target.value)}
      >
        {series.map(s => <option
          key={s.id}
          value={s.id}
        >{s.title} · {s.frequency}</option>)}
      </select></label>
      <p className="text-xs text-muted">{active.publication_status} · {active.unit} · {active.history_start} to {active.latest_period} · {active.observations} reported periods</p>
      <div className="flex flex-wrap gap-5 text-sm">
        <span>Latest: {number(active.latest_value)}</span>
        <span>{active.frequency === 'weekly' ? 'WoW' : 'MoM'}: {number(latest?.change)}</span>
        <span>YoY: {number(latest?.yoy)}</span>
        {active.frequency === 'weekly' ? <span>4-week average: {number(latest?.average4)}</span> : <span>3-month trend: {number(latest?.average3m)}</span>}
        <span>5-year percentile: {number(active.summary?.percentile_5y)}</span>
        {active.dataset === 'origins' ? <span>National import share: {number(latest?.origin_share_pct)}%</span> : null}
      </div>
      <PetroleumHistory key={`${active.id}/${active.generation || ''}`}  meta={active} />
      {latest?.coverage_status === 'not_reported' ? <p
        role="status"
        className="text-sm text-amber-300"
      >No report for this selection in the latest dataset month. Last reported: {active.latest_observed?.date} · {number(active.latest_observed?.value)} {active.unit}.</p> : null}
      <p className="text-xs text-muted">
        {active.note}
      </p>
      <p className="text-xs text-muted">Latest observation release: {String(latest?.release_date || 'unknown')} · Latest table release: {status?.[active.dataset]?.publication_event?.release_date || 'unknown'} · <a
        className="text-accent-text"
        href={active.source_url}
        target="_blank"
        rel="noreferrer"
      >Official EIA source</a></p>
    </> : <p className="text-sm text-muted">No synchronized EIA petroleum series match this selection.</p>}
    <details className="text-xs text-muted">
      <summary>Synchronization and provenance</summary>
      <pre className="mt-2 overflow-auto">
        {JSON.stringify(
          data?.health,
          null,
          2
        )}
      </pre>
    </details>
  </section>
}
