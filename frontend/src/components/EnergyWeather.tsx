import { Link } from 'react-router-dom'
import { useMemo, useState } from 'react'
import type { EnergyCatalog, EnergySeries } from '../../shared/types/energy'
import type { WeatherCatalog, WeatherHistory, WeatherWindow, StormHistory, StormPoint } from '../../shared/types/weather'
import { useApi } from '../hooks/useApi'
import { weatherApi, weatherRanges, comparisonCandidates, comparisonChartPoints, stormCategory } from '../lib/weather'
import { energyApi, rangePoints, withGaps } from '../lib/energy'
import { LoadingState, ErrorState } from './LoadingState'
import { SegmentedControl } from './Controls'
import { TimeSeriesChart } from './TimeSeriesChart'
import { GfsForecastPanel } from './GfsForecast'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers'

const number = (value: Reading) => localNumber(value, 1)
const options = weatherRanges.map(value => ({ value, label: value }))

function DegreeSummary({ metric, values }: { metric: string; values: Record<string, WeatherWindow> }) {
  return <div className="overflow-x-auto">
    <h3 className="font-semibold">{metric} · °C days</h3>
    <table className="w-full text-left text-sm">
      <thead>
        <tr>
          {[
            'Period',
            'Actual',
            'Normal',
            'Deviation',
            'Coverage'
          ].map(label => <th
            className="py-2 pr-4"
            key={label}
          >
            {label}
          </th>)}
        </tr>
      </thead>
      <tbody>
        {Object.entries(values).map(([key, v]) => <tr
          key={key}
          className="border-t border-edge"
        >
          <th
            className="py-2 pr-4 font-normal"
            title={`${v.start} through ${v.end}`}
          >
            {key === 'season' ? 'Season to date' : key === 'current' ? 'Current day' : `${key} total`}
          </th>
          <td>
            {number(v.value)}
            {v.value == null ? <span className="text-amber-300"> · incomplete</span> : null}
          </td>
          <td>
            {number(v.normal)}
          </td>
          <td>
            {number(v.deviation)}
          </td>
          <td className="text-muted">Actual {v.complete_days}/{v.expected_days} · normal {v.normal_complete_days}/{v.expected_days} days{v.minimum_station_count ? ` · min ${v.minimum_station_count} stations / ${number((v.minimum_coverage || 0)*100)}%` : ''}</td>
        </tr>)}
      </tbody>
    </table>
  </div>
}

function Comparison({ series, start, end }: { series: EnergySeries; start: string; end: string }) {
  const { data, loading, error } = useApi(signal => energyApi.history(series.id, signal), [series.id])
  if (loading) return <LoadingState label="Loading comparison…" />
  if (error || !data) return <ErrorState message={error || 'Comparison unavailable'} />
  const points = comparisonChartPoints(withGaps(data.points, series.frequency), start, end, series.frequency)
  return <div className="space-y-2">
    <h3>
      {series.title}
    </h3>
    <p className="text-xs text-muted">{series.country || series.region} · {series.source} · {series.frequency} · {series.unit} · {start}–{end}</p>
    {data.meta.freshness_status !== 'fresh' || data.meta.sync_status !== 'ok' ? <p className="text-xs text-amber-300">Comparison may be stale or its latest refresh failed.</p> : null}
    <TimeSeriesChart
      data={points.map(({ date, value }) => ({
        date,
        value
      }))}
      series={[{
        key: 'value',
        name: series.title,
        color: '#f59e0b'
      }]}
      unit={series.unit}
      height={260}
      numericTimeAxis
      lineType="linear"
      showDots
    />
    <p className="text-xs text-muted">Annual comparisons include only fully enclosed calendar years. Comparison uses the same calendar range at its original
      frequency, without interpolation or conversion into daily demand. Product supplied is a demand proxy. Total
      distillate includes diesel and is not heating-oil-only demand. Geography may differ from the selected weather region.</p>
  </div>
}

function RegionalHistory({ history, catalog }: { history: WeatherHistory; catalog: EnergyCatalog }) {
  const [range, setRange] = useState('1Y')
  const [metric, setMetric] = useState('hdd')
  const [category, setCategory] = useState('heating')
  const [comparisonId, setComparisonId] = useState('')
  const chart = useMemo(() => {
    const points = history.points.map(p => ({
      date: p.date,
      value: p[metric as 'hdd' | 'cdd' | 'temperature' | 'temperature_anomaly'],
      normal: metric === 'temperature_anomaly' ? 0 : p[`${metric}_normal` as 'hdd_normal' | 'cdd_normal' | 'temperature_normal']
    }))
    return rangePoints(points, range)
  }, [history.points, metric, range])
  const candidates = useMemo(() => comparisonCandidates(catalog.series, category), [catalog.series, category])
  const selected = candidates.find(s => s.id === comparisonId)
  const latest = history.summary?.date
  const latestRow = history.points.find(p => p.date === latest)
  const stale = !latest || Date.now() - Date.parse(latest) > 7 * 86400000
  const unit = ['hdd', 'cdd'].includes(metric) ? '°C days' : '°C'
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-5">
    <h2 className="font-semibold">{history.region.name} · station sample</h2>
    <DataFreshness sources={['noaa_weather']} />
    <p className="text-xs text-muted">Latest valid day: {latest || 'unavailable'} · temperature {number(latestRow?.temperature)}°C · anomaly {number(latestRow?.temperature_anomaly)}°C · reporting stations {latestRow?.station_count || 0}/{history.stations.length} · station coverage {number((latestRow?.coverage || 0) * 100)}%</p>
    {stale ? <p className="text-amber-300 text-sm">Stale or missing observations: latest valid day is more than 7 days old.</p> : null}
    {history.health?.status !== 'ok' ? <p className="text-amber-300 text-sm">Refresh {history.health?.status || 'unknown'}: {history.health?.detail || 'showing the last stored snapshot'}</p> : null}
    {history.summary ? <div className="grid gap-6 xl:grid-cols-2">
      <DegreeSummary
        metric="HDD"
        values={history.summary.hdd}
      />
      <DegreeSummary
        metric="CDD"
        values={history.summary.cdd}
      />
    </div> : null}
    <p className="text-xs text-muted">Base {number(history.config.base_c)}°C / {number(history.config.base_c * 1.8 + 32)}°F. Normal: {history.config.normal_years.join('–')}, {history.methodology ? 'CPC station temperature reference; degree-day normals unavailable' : 'calculated from station observations'}. HDD season begins July 1; CDD season begins January 1. Totals require every calendar day; blanks indicate
      insufficient observation or baseline coverage. Summaries end on the latest valid observation, not today.</p>
    <div className="flex flex-wrap gap-3">
      <SegmentedControl
        label="Weather measure"
        value={metric}
        onChange={setMetric}
        options={[
          {
            value: 'hdd',
            label: 'HDD'
          },
          {
            value: 'cdd',
            label: 'CDD'
          },
          {
            value: 'temperature',
            label: 'Temperature'
          },
          {
            value: 'temperature_anomaly',
            label: 'Anomaly'
          }
        ]}
      />
      <SegmentedControl
        label="Weather history range"
        value={range}
        onChange={setRange}
        options={options}
      />
    </div>
    <TimeSeriesChart
      data={chart}
      series={[
        {
          key: 'value',
          name: metric.toUpperCase().replace(
            '_',
            ' '
          ),
          color: '#4cc9f0'
        },
        {
          key: 'normal',
          name: 'Normal',
          color: '#a78bfa',
          dashed: true
        }
      ]}
      unit={unit}
      height={340}
      numericTimeAxis
      lineType="linear"
    />
    <div className="flex flex-wrap gap-3">
      <label className="text-sm">Compare against<select
        className="ml-2 rounded bg-ink border border-edge p-2"
        value={category}
        onChange={e => {
          setCategory(e.target.value)
          setComparisonId('')
        }}
      >
        <option value="heating">Heating oil / total distillate proxy</option>
        <option value="gas">Natural gas demand / storage</option>
        <option value="distillate">Distillate inventories</option>
        <option value="gasoline">Gasoline demand</option>
      </select></label>
    <label className="text-sm">Series<select
        className="ml-2 max-w-full rounded bg-ink border border-edge p-2"
        value={selected?.id || ''}
        onChange={e => setComparisonId(e.target.value)}
      >
        <option value="">Choose an available series</option>
        {candidates.map(s => <option
          key={s.id}
          value={s.id}
        >{s.country || s.region} · {s.title} · {s.source}</option>)}
      </select></label>
    </div>
    {!candidates.length ? <p className="text-sm text-muted">No collected series is available for this comparison. Missing demand or storage is not inferred from weather.</p> : null}
    {selected && chart.length ? <Comparison key={selected.id} series={selected} start={chart[0].date} end={chart.at(-1)!.date} /> : null}
    <details className="text-xs text-muted">
      <summary className="cursor-pointer">Region methodology and station sample</summary>
      {history.methodology ? <p className="my-2">
        {history.methodology}
      </p> : null}
      <p className="my-2">Geographic boundaries: {history.region.bbox.join(', ')} (west, south, east, north). {history.methodology ? 'Fixed city sample with equal station weights.' : 'One frozen station per occupied grid cell, weighted by cosine latitude.'} This is a regional station sample, not an official population-weighted or energy-demand-weighted index. At least {history.config.minimum_stations || 1} stations and {history.config.minimum_coverage * 100}% of configured weight must report; remaining weights are renormalized. {history.methodology ? 'Temperature comparisons require a matched normal for every reporting station; degree-day normals remain blank.' : 'When stations with sufficient baseline history cover the threshold, actual and normal use that identical subset. Otherwise only observed weather is shown. Missing normals remain blank.'}</p>
      <p>HDD = max(base − station mean, 0); CDD = max(station mean − base, 0), then regionally weighted. Station mean = (daily
        minimum + maximum) / 2. A 1°C degree day equals 1.8°F degree days.</p>
      <ul className="mt-2">
        {history.stations.map(s => <li key={s.id}>{s.id} · {s.name} · {s.latitude}, {s.longitude} · weight {s.weight.toFixed(3)}</li>)}
      </ul>
      <p className="mt-2">Snapshot: {history.fetched_at} · Last successful check: {history.health?.last_success || 'unknown'} · <a
        className="text-accent-text"
        href={history.source_url || "https://www.ncei.noaa.gov/pub/data/ghcn/daily/"}
      >
        {history.methodology ? "NOAA CPC CADB" : "NOAA GHCN-Daily"}
      </a></p>
    </details>
  </section>
}

function Region({ id, catalog }: { id: string; catalog: EnergyCatalog }) {
  const { data, loading, error } = useApi((signal) => weatherApi.history(id, signal), [id])
  if (loading) return <LoadingState label="Loading daily weather…" />
  if (error) return <ErrorState message={error} />
  if (!data) return <p className="rounded-xl border border-edge p-5 text-muted">Daily observations are not yet available for this region. Run the weather sync to collect NOAA history.</p>
  return <RegionalHistory history={data} catalog={catalog} />
}

function StormMap({ points, regions }: { points: StormPoint[]; regions: StormHistory['regions'] }) {
  const x = (lon: number) => (lon + 105) * 16
  const y = (lat: number) => (40 - lat) * 16
  return <svg
    viewBox="0 0 720 400"
    role="img"
    aria-label="Storm track longitude and latitude plot with approximate Gulf production and refining regions"
    className="w-full max-h-96 rounded border border-edge bg-ink"
  >
    <defs><clipPath id="gulf-plot"><rect width="720" height="400" /></clipPath></defs>
    {[
      -100,
      -90,
      -80,
      -70
    ].map(lon => <g key={lon}>
      <line
        x1={x(lon)}
        x2={x(lon)}
        y1={0}
        y2={400}
        stroke="#334155"
      />
      <text
        x={x(lon)+4}
        y={390}
        fill="#94a3b8"
        fontSize="12"
      >{lon}°</text>
    </g>)}
    {[
      20,
      25,
      30,
      35
    ].map(lat => <g key={lat}>
      <line
        x1={0}
        x2={720}
        y1={y(lat)}
        y2={y(lat)}
        stroke="#334155"
      />
      <text
        x={4}
        y={y(lat)-4}
        fill="#94a3b8"
        fontSize="12"
      >{lat}°N</text>
    </g>)}
    <g clipPath="url(#gulf-plot)">
      {regions.map((r, i) => <g key={r.id}>
        <rect
          x={x(r.bbox[0])}
          y={y(r.bbox[3])}
          width={(r.bbox[2]-r.bbox[0])*16}
          height={(r.bbox[3]-r.bbox[1])*16}
          fill={r.kind === 'production' ? '#4cc9f0' : '#f59e0b'}
          fillOpacity={0.12}
          stroke={r.kind === 'production' ? '#4cc9f0' : '#f59e0b'}
        />
        <text
          x={x(r.bbox[0])+3}
          y={y(r.bbox[3])+13}
          fill="rgb(var(--color-foreground))"
          fontSize="12"
        >
          {i+1}
        </text>
        <title>
          {r.name}
        </title>
      </g>)}
    <polyline points={points.map(p => `${x(p.longitude)},${y(p.latitude)}`).join(' ')} fill="none" stroke="#f472b6" strokeWidth={2} />
    {points.map(p => <circle
        key={p.time}
        cx={x(p.longitude)}
        cy={y(p.latitude)}
        r={3}
        fill={p.status === 'HU' ? '#fb7185' : '#fbbf24'}
      >
        <title>{p.time} · {p.status} · {p.wind_kt ?? 'unknown'} kt</title>
      </circle>)}
    </g>
  </svg>
}

function Storms() {
  const { data, loading, error } = useApi(weatherApi.storms)
  const [range, setRange] = useState('1Y')
  const [selected, setSelected] = useState('')
  const grouped = useMemo(() => {
    if (!data) return []
    const today = new Date().toISOString().slice(0, 10)
    const within = new Set(rangePoints(
      [
        ...data.points.map(p => ({
          date: p.time.slice(
            0,
            10
          ),
          value: 1
        })).sort((a, b) => a.date.localeCompare(b.date)),
        {
          date: today,
          value: 0
        }
      ],
      range
    ).map(p => p.date))
    const relevant = new Set(data.points.filter(p => within.has(p.time.slice(
      0,
      10
    )) && p.longitude >= -100 && p.longitude <= -80 && p.latitude >= 15 && p.latitude <= 33).map(p => p.id))
    const groups = new Map<string, StormPoint[]>()
    data.points.forEach(p => {
      if (relevant.has(p.id)) {
        if (!groups.has(p.id)) groups.set(p.id, [])
        groups.get(p.id)!.push(p)
      }
    })
    return [...groups.entries()].map(([id, points]) => ({
      id,
      points: points.sort((a, b) => a.time.localeCompare(b.time))
    })).sort((a, b) => b.points.at(-1)!.time.localeCompare(a.points.at(-1)!.time))
  }, [data, range])
  if (loading) return <LoadingState label="Loading NHC storm history…" />
  if (error || !data) return <ErrorState message={error || 'Storm data unavailable'} />
  const active = grouped.find(g => g.id === selected) || grouped[0]
  const latest = active?.points.at(-1)
  const stale = !data.fetched_at || Date.now()-Date.parse(data.fetched_at) > 24*3600000
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-4">
    <h2 className="font-semibold">Gulf of Mexico · storms and hurricanes</h2>
    <DataFreshness sources={['gulf_disruptions']} />
    <p className="text-sm text-muted">NHC observed best tracks and intensity. Boxes show approximate production and refining context, not asset boundaries,
      wind swaths, forecasts, or confirmed outages. No disruption is inferred from proximity.</p>
    <p className="text-xs text-muted">Last successful NHC check: {data.health?.last_success || 'never'} · <a
      className="text-accent-text"
      href="https://www.nhc.noaa.gov/"
    >Live NHC advisories and forecasts</a></p>
    {stale || data.health?.status !== 'ok' ? <p className="text-sm text-amber-300">Storm feed is stale, unavailable, or failed its last refresh. Absence of a track does not mean no active storm.</p> : null}
    <SegmentedControl label="Storm history range" value={range} onChange={setRange} options={options} />
    {active && latest ? <>
      <label className="block text-sm">Gulf storm<select
        className="ml-2 rounded bg-ink border border-edge p-2"
        value={active.id}
        onChange={e => setSelected(e.target.value)}
      >
        {grouped.map(g => <option
          key={g.id}
          value={g.id}
        >{g.id} · {g.points.at(-1)?.name}</option>)}
      </select></label>
      <p className="text-sm">Last track point: {latest.time} · {latest.status} · {number(latest.wind_kt)} kt · {number(latest.pressure_mb)} mb · {stormCategory(latest.wind_kt)}</p>
      <StormMap points={active.points} regions={data.regions} />
      <p className="text-xs text-muted">Full selected storm track is shown, including points outside the selected date range. Plot clipped to 105°W–60°W,
        15°N–40°N; pink line connects reported positions. Track status HU = hurricane, TS = tropical storm, TD =
        tropical depression; other statuses retain the NHC code.</p>
      <details>
        <summary className="cursor-pointer text-sm">Track, intensity and regional intersections</summary>
        <div className="max-h-80 overflow-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr>
                {[
                  'Time UTC',
                  'Position',
                  'Status',
                  'Wind kt',
                  'Pressure mb',
                  'Regional context',
                  'Record'
                ].map(s => <th
                  className="p-2"
                  key={s}
                >
                  {s}
                </th>)}
              </tr>
            </thead>
            <tbody>
              {active.points.map(p => <tr
                key={p.time}
                className="border-t border-edge"
              >
                <td className="p-2">
                  {p.time}
                </td>
                <td>{p.latitude}, {p.longitude}</td>
                <td>
                  {p.status}
                </td>
                <td>
                  {number(p.wind_kt)}
                </td>
                <td>
                  {number(p.pressure_mb)}
                </td>
                <td>
                  {p.regions.map(id => data.regions.find(r => r.id === id)?.name || id).join('; ') || 'No box intersection'}
                </td>
                <td>
                  {p.kind.replaceAll(
                    '_',
                    ' '
                  )}
                </td>
              </tr>)}
            </tbody>
          </table>
        </div>
      </details>
    </> : <p className="text-muted">No collected Gulf track intersects this period. This is not a live all-clear.</p>}
    <ol className="list-decimal pl-5 text-xs text-muted">{data.regions.map(r => <li key={r.id}>{r.name} · {r.kind}</li>)}</ol>
    <p className="text-xs text-muted">Source: <a
      className="text-accent-text"
      href="https://www.nhc.noaa.gov/data/"
    >NOAA/NHC HURDAT2</a> and <a
      className="text-accent-text"
      href="https://ftp.nhc.noaa.gov/atcf/btk/"
    >preliminary ATCF best tracks</a>. Official offshore shutdown estimates are available in Gulf Supply Disruptions.</p>
  </section>
}

export function EnergyWeather({ catalog, country }: { catalog: EnergyCatalog; country?: string }) {
  const { data, loading, error } = useApi(weatherApi.catalog)
  const [region, setRegion] = useState('us-northeast')
  if (loading) return <LoadingState label="Loading energy weather…" />
  if (error || !data) return <ErrorState message={error || 'Weather configuration unavailable'} />
  const regions = data.regions.filter(r => !country || r.country === country)
  const active = regions.find(r => r.id === region) || regions[0]
  return <div className="space-y-5">
    <Link
      className="text-accent-text text-sm"
      to="/energy/gulf-supply-disruptions"
    >Gulf Supply Disruptions · offshore shutdowns and hurricane recovery →</Link>
    <p className="text-sm text-muted">Weather conditions can help explain heating and cooling needs. Fuel mix, efficiency, prices, industrial activity and
      outages also affect energy demand; weather does not measure demand.</p>
    {data.status === 'running' ? <p className="text-sm text-amber-300">Weather sync is running or was interrupted; showing stored snapshots.</p> : null}
    {!regions.length ? <p className="text-sm text-muted">No weather region is configured for this country.</p> : null}
    {!country || country === 'US' ? <><GfsForecastPanel /><WeightedWeather catalog={data} /></> : null}
    <label className="block text-sm">Station sample region<select
      className="ml-3 rounded border border-edge bg-ink p-2"
      value={active?.id || ''}
      onChange={e => setRegion(e.target.value)}
    >
      {regions.map(r => <option
        key={r.id}
        value={r.id}
      >
        {r.name}
        {r.id.endsWith('-cadb') ? '' : ' · GHCN station sample'}
      </option>)}
    </select></label>
    {active && data.health[active.id]?.status === 'error' ? <p className="text-sm text-amber-300">{data.health[active.id].detail}</p> : null}
    {active ? <Region key={active.id} id={active.id} catalog={catalog} /> : null}
    {!country || country === 'US' ? <Storms /> : null}
  </div>
}

function WeightedHistory({ id }: { id: string }) {
  const { data, loading, error } = useApi((signal) => weatherApi.weighted(id, signal), [id])
  const [range, setRange] = useState('1Y')
  if (loading) return <LoadingState label="Loading weighted degree days…" />
  if (error || !data) return <ErrorState message={error || 'Weighted degree days unavailable'} />
  const chart = rangePoints(data.points, range)
  const stale = !data.latest || Date.now()-Date.parse(data.latest) > 7*86400000
  return <div className="space-y-4">
    <p className="text-sm">{data.name} · {data.metric.toUpperCase()} · {data.weighting} · latest observation {data.latest || 'unavailable'}</p>
    {stale || data.health?.status !== 'ok' ? <p className="text-amber-300 text-sm">Weighted feed is stale, incomplete, or its refresh failed. Showing retained observations.</p> : null}
    {data.summary ? <DegreeSummary metric={data.metric.toUpperCase()} values={data.summary} /> : null}
    <SegmentedControl label="Weighted degree day history" value={range} onChange={setRange} options={options} />
    <TimeSeriesChart
      data={chart}
      series={[
        {
          key:'value',
          name:'Observed weighted degree days',
          color:'#4cc9f0'
        },
        {
          key:'normal',
          name:'Derived 1991–2020 reference',
          color:'#a78bfa',
          dashed:true
        }
      ]}
      unit="°C days"
      height={300}
      numericTimeAxis
      lineType="linear"
    />
    <p className="text-xs text-muted">Base 65°F / 18.33°C. HDD season July 1; CDD season January 1. Complete calendar days required. {data.normal_method} <a
      className="text-accent-text"
      href="https://www.cpc.ncep.noaa.gov/products/analysis_monitoring/cdus/degree_days/index.shtml"
    >NOAA CPC methodology</a>. Census divisions remain separate; no invented division weights. Last check: {data.health?.checked_at || 'unknown'}.</p>
  </div>
}

function GasStorageComparison() {
  const { data, loading, error } = useApi(weatherApi.gasStorage)
  const [range, setRange] = useState('1Y')
  if (loading) return <LoadingState label="Loading weekly storage…" />
  if (error || !data) return <p className="text-amber-300 text-sm">Weekly EIA gas storage unavailable: {error || 'no collected snapshot'}.</p>
  const latest = data.points.at(-1)
  const points = rangePoints(data.points.map(p => ({...p,value:p.working_gas_bcf})), range)
  return <div className="space-y-4 border-t border-edge pt-4">
    <h3 className="font-semibold">Natural gas · Lower 48 weekly storage and weather</h3>
    <DataFreshness sources={[
      'eia_gas_weekly',
      'noaa_weather'
    ]} />
    <p className="text-sm">Week ending {latest?.date || 'unavailable'} · working gas {number(latest?.working_gas_bcf)} Bcf · implied build/draw {number(latest?.stock_change_bcf)} Bcf (five-year {number(latest?.five_year_stock_change_bcf)} Bcf) · trailing five-year reference {number(latest?.five_year_average_bcf)} Bcf · deviation {number(latest?.deviation_bcf)} Bcf</p>
    {!latest || Date.now()-Date.parse(latest.date)>14*86400000 || data.health?.status !== 'ok' ? <p className="text-sm text-amber-300">Storage is stale or its refresh failed.</p> : null}
    <p className="text-xs text-muted">Source checked {data.source_checked_at || 'unknown'} · <a
      className="text-accent-text"
      href={data.source_url}
    >EIA Weekly Natural Gas Storage</a></p>
    <SegmentedControl label="Storage comparison range" value={range} onChange={setRange} options={options} />
    <TimeSeriesChart
      data={points.map(p=>({
        date:p.date,
        working_gas_bcf:p.working_gas_bcf,
        five_year_average_bcf:p.five_year_average_bcf
      }))}
      series={[
        {
          key:'working_gas_bcf',
          name:'Working gas',
          color:'#f59e0b'
        },
        {
          key:'five_year_average_bcf',
          name:'Derived five-year reference',
          color:'#a78bfa',
          dashed:true
        }
      ]}
      unit="Bcf"
      height={280}
      numericTimeAxis
      lineType="linear"
    />
    <div className="max-h-72 overflow-auto">
      <table className="w-full text-xs text-left">
        <thead>
          <tr>
            {[
              'Week ending',
              'Implied build/draw Bcf',
              'Δ vs five-year Bcf',
              'Population HDD / Δ week',
              'Population CDD / Δ week',
              'Gas-customer HDD / Δ week'
            ].map(x=><th
              className="p-2"
              key={x}
            >
              {x}
            </th>)}
          </tr>
        </thead>
        <tbody>
          {[...points].reverse().map(p=><tr
            className="border-t border-edge"
            key={p.date}
          >
            <td className="p-2">
              {p.date}
            </td>
            <td>
              {number(p.stock_change_bcf)}
            </td>
            <td>
              {number(p.stock_change_deviation_bcf)}
            </td>
            {[
              'Population/CONUS/hdd',
              'Population/CONUS/cdd',
              'UtilityGas/CONUS/hdd'
            ].map(key=><td key={key}>{number(p.weather[key]?.value)} / {number(p.weather[key]?.change)} · {p.weather[key]?.complete_days || 0}/7 days</td>)}
          </tr>)}
        </tbody>
      </table>
    </div>
    <p className="text-xs text-muted">{data.methodology}</p>
  </div>
}

function WeightedWeather({ catalog }: { catalog: WeatherCatalog }) {
  const [selected, setSelected] = useState('Population/CONUS/hdd')
  const indices = catalog.weighted || []
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-4">
    <h2 className="font-semibold">Natural gas weather demand context · official weighted degree days</h2>
    <DataFreshness sources={[
      'noaa_weather',
      'market_context'
    ]} />
    <p className="text-sm text-muted">Population weighting gives more influence to weather where people live. Gas-customer HDD uses NOAA’s heating-fuel
      customer weights. These indices describe weather exposure, not measured gas consumption.</p>
    <label className="block text-sm">Weighted index<select
      className="ml-3 rounded border border-edge bg-ink p-2 max-w-full"
      value={selected}
      onChange={e=>setSelected(e.target.value)}
    >
      {indices.map(i=><option
        key={i.id}
        value={i.id}
      >{i.name} · {i.metric.toUpperCase()} · {i.weighting}</option>)}
    </select></label>
    {indices.length ? <WeightedHistory
      key={selected}
      id={selected}
    /> : <p className="text-amber-300 text-sm">Weighted degree days have not been collected.</p>}
    <GasStorageComparison />
  </section>
}
