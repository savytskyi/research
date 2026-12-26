import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import type { EnergyCatalog, EnergyHistory, EnergySeries } from '../../shared/types/energy'
import { energyApi, rangePoints } from '../lib/energy'
import { aviationRangesFor, aviationChartRows, aviationComparison, aviationData, fuelCandidates, isAviation } from '../lib/aviation'
import { useApi } from '../hooks/useApi'
import { SegmentedControl } from './Controls'
import { ErrorState, LoadingState } from './LoadingState'
import { TimeSeriesChart } from './TimeSeriesChart'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers'

const activityUnit = (series: EnergySeries) => [
  'Statistics Canada',
  'Qatar CAA'
].includes(series.source) ? 'movements' : series.unit === 'departures' ? 'departures' : 'flights'

const number = (value: Reading) => localNumber(value, 1)

function Attribution({ series }: { series: EnergySeries }) {
  return <div className="space-y-1 text-xs text-muted">
    <p><a
      className="text-accent-text"
      href={String(series.metadata.source_url)}
      target="_blank"
      rel="noreferrer"
    >
      {String(series.metadata.attribution || series.source)}
    </a> · {String(series.metadata.licence || '')}</p>
    <p>{String(series.metadata.definition || '')}</p>
    <p>{String(series.metadata.coverage_note || '')}</p>
    <p>Source observations: {series.first_date} to {series.last_period}. Latest numeric: {series.summary?.latest_date || 'none'}. Last successful source check: {series.last_upstream_success_at || 'unknown'}.</p>
    <p><a
      className="text-accent-text"
      href={String(series.metadata.licence_url || series.metadata.source_url)}
      target="_blank"
      rel="noreferrer"
    >Reuse terms</a> · {series.facility ? `Airport ${series.facility}; not a national total.` : `Coverage: ${series.country || series.region}`}</p>
    {series.aviation_coverage ? <p>Reporting completeness: {series.aviation_coverage.numeric_observations} numeric periods / {series.aviation_coverage.expected_periods} expected in the observed range. Missing periods are not zero.</p> : null}
    {series.metadata.archival === true ? <p className="text-amber-300">Archived daily series — not current flight activity.</p> : null}
    {series.freshness_status === 'stale' ? <p className="text-amber-300">Stale: latest numeric observation exceeds the {series.stale_after_days}-day threshold.</p> : null}
    {series.aviation_coverage?.collection_status === 'disabled' ? <p className="text-amber-300">Collection disabled in configuration; displaying retained historical observations.</p> : series.sync_status !== 'ok' ? <p className="text-amber-300">Refresh failed; displaying the last successful snapshot.</p> : null}
  </div>
}

function FuelComparison({ activity, fuel }: { activity: EnergyHistory; fuel: EnergySeries }) {
  const { data, loading, error } = useApi(signal => energyApi.history(fuel.id, signal), [fuel.id])
  const [range, setRange] = useState('MAX')
  const [mode, setMode] = useState('native')
  const comparison = useMemo(() => data ? aviationComparison(activity, data) : null, [activity, data])
  if (loading) return <LoadingState label="Loading separate fuel-demand history…" />
  if (error || !data || !comparison) return <ErrorState message={error || 'Fuel history unavailable'} />
  const paired = comparison.points.filter(p => p.activity != null && p.fuel != null)
  if (paired.length < 2) return <p className="text-sm text-muted">Insufficient overlapping complete {comparison.frequency} observations for comparison. Annual data are never repeated into monthly or daily values.</p>
  // End the comparison at the last period where both series have data, so source lag cannot hide overlap.
  const overlap = comparison.points.filter(p => p.date >= paired[0].date && p.date <= paired.at(-1)!.date)
  const rangeOptions = aviationRangesFor(comparison.frequency)
  const effectiveRange = rangeOptions.includes(range) ? range : rangeOptions[0]
  const dates = new Set(rangePoints(overlap.map(p => ({ date: p.date, value: p.activity })), effectiveRange).map(p => p.date))
  const indexed = mode === 'index'
  return <section className="space-y-3" aria-label="Aviation versus jet fuel demand">
    <h3 className="font-semibold">Flight activity vs jet/kerosene demand</h3>
    <DataFreshness sources={['aviation_activity', 'jodi']} />
    <div className="flex flex-wrap gap-3">
      <SegmentedControl
        label="Comparison time range"
        value={effectiveRange}
        onChange={setRange}
        options={rangeOptions.map(value => ({
          value,
          label:value
        }))}
      />
      <SegmentedControl
        label="Comparison units"
        value={mode}
        onChange={setMode}
        options={[
          {
            value: 'native',
            label: 'Separate units'
          },
          {
            value: 'index',
            label: 'Indexed'
          }
        ]}
      />
    </div>
    <p className="text-xs text-muted">{comparison.frequency} comparison · cyan: departures ({activity.meta.source}); amber: {data.meta.title} ({data.meta.source}). {indexed ? `Both indexed to 100 at ${comparison.base}.` : `Left axis: departures. Right axis: ${data.meta.unit}. Independently scaled axes do not demonstrate correlation.`}</p>
    <TimeSeriesChart
      data={comparison.points.filter(p => dates.has(p.date))}
      unit={indexed ? 'index' : 'departures'}
      rightUnit={indexed ? undefined : data.meta.unit}
      series={[{ key: indexed ? 'activityIndex' : 'activity', name: 'Flight activity', color: '#4cc9f0' },
        { key: indexed ? 'fuelIndex' : 'fuel', name: `${data.meta.source} jet/kerosene demand`, color: '#f59e0b', yAxisId: indexed ? 'left' : 'right' }]}
      height={330}
      numericTimeAxis
      lineType="linear"
      showDots
    />
    <p className="text-xs text-muted">Daily counts require every calendar day before summing to a month. Annual comparisons require all 12 fuel months;
      daily-rate fuel series are weighted by calendar days, quantities are summed. Gaps stay blank. Definitions,
      flight length, fleet mix and bunkering can change the relationship. Flight counts are never converted to barrels.</p>
    <Attribution series={data.meta} />
  </section>
}

function ActivityHistory({ id, fuels, initialRange = '5Y' }: { id: string; fuels: EnergySeries[]; initialRange?: string }) {
  const { data, loading, error } = useApi(signal => energyApi.history(id, signal), [id])
  const [range, setRange] = useState(initialRange)
  const [aggregation, setAggregation] = useState('weekly')
  const [fuelId, setFuelId] = useState('')
  const rows = useMemo(() => data ? aviationData(data) : [], [data])
  if (loading) return <LoadingState label="Loading aviation history…" />
  if (error || !data) return <ErrorState message={error || 'Aviation history unavailable'} />
  const { meta } = data
  const rangeOptions = aviationRangesFor(meta.frequency)
  const effectiveRange = rangeOptions.includes(range) ? range : rangeOptions[0]
  const latest = rows.filter(p => p.value != null).at(-1)
  const allowedFuels = meta.facility || meta.frequency === 'weekly' ? [] : fuels.filter(s => meta.frequency === 'annual' || s.frequency === 'monthly')
  const fuel = allowedFuels.find(s => s.id === fuelId) || allowedFuels[0]
  const available = data.points.filter(p => latest && p.date <= latest.date)
  const dates = new Set(rangePoints(available, effectiveRange).map(p => p.date))
  const chart = aviationChartRows(rows, meta.frequency).filter(p => latest && p.date >= (dates.values().next().value || '') && p.date <= latest.date)
  const daily = meta.frequency === 'daily'
  const unit = activityUnit(meta)
  const totals = data.aviation_indicators?.aggregates[aggregation] || []
  const aggregateDates = new Set(rangePoints(totals, effectiveRange).map(p => p.date))
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-4" aria-label={`${meta.title} aviation history`}>
    <div className="flex flex-wrap justify-between gap-3">
      <div>
        <h3 className="font-semibold">
          {meta.title}
        </h3>
        <p className="text-xs text-muted">{meta.source} · {meta.frequency} · {unit} per {daily ? 'day' : meta.frequency === 'annual' ? 'year' : meta.frequency === 'weekly' ? 'week' : 'month'}</p>
      </div>
      <SegmentedControl
        label="Aviation historical range"
        value={effectiveRange}
        onChange={setRange}
        options={rangeOptions.map(value => ({
          value,
          label:value
        }))}
      />
    </div>
    <div className="flex flex-wrap gap-x-7 gap-y-3 text-sm">
      <p>{daily ? 'Daily value' : meta.frequency === 'annual' ? 'Annual value' : meta.frequency === 'weekly' ? 'Weekly value' : 'Monthly value'} <strong>
        {number(latest?.value)}
      </strong><span className="block text-xs text-muted">
          {latest?.date}
        </span></p>
      <p>Previous {daily ? 'day' : 'period'} <strong>{number(latest?.change)}{latest?.change != null ? '%' : ''}</strong></p>
      {daily ? <p>7D vs prior 7D <strong>{number(latest?.weekly_change)}{latest?.weekly_change != null ? '%' : ''}</strong></p> : null}
      <p>7D average <strong>{daily ? number(latest?.average7) : 'N/A'}</strong></p>
      <p>30D average <strong>{daily ? number(latest?.average30) : 'N/A'}</strong></p>
      <p>YoY <strong>{number(latest?.yoy)}{latest?.yoy != null ? '%' : ''}</strong></p>
      <p>vs seasonal normal <strong>{number(latest?.versus_normal)}{latest?.versus_normal != null ? '%' : ''}</strong></p>
      <p>vs 2019 <strong>{number(latest?.versus2019)}{latest?.versus2019 != null ? '%' : ''}</strong></p>
      <p>Seasonal normal <strong>{meta.frequency === 'annual' ? 'N/A' : number(latest?.normal)}</strong></p>
    </div>
    <TimeSeriesChart data={chart} unit={unit} series={[
      { key: 'value', name: `${meta.frequency} ${unit}`, color: '#4cc9f0' },
      ...(daily ? [{ key: 'average7', name: '7D average', color: '#f59e0b' }, { key: 'average30', name: '30D average', color: '#a78bfa' }] : []),
      ...(meta.frequency !== 'annual' ? [{ key: 'normal', name: 'Prior 5-year seasonal normal', color: '#94a3b8', dashed: true }] : [])
    ]} height={340} numericTimeAxis lineType="linear" showDots={!daily} />
    <p className="text-xs text-muted">{daily ? 'Averages require all 7 or 30 calendar days.' : 'Daily value and 7D/30D averages are unavailable for this source frequency; no daily estimates are fabricated.'} YoY uses 52 weeks for weekly sources and the same calendar period for other frequencies (not weekday-adjusted); 2019
      uses the same ISO week and weekday for weekly sources, otherwise the same calendar date. Zero denominators,
      unmatched February 29 and unmatched ISO week 53 remain blank. Seasonal normal requires the same period in all
      five prior years, including pandemic years, and is unavailable for annual data. Values and ranges end at the
      latest numeric source observation; later missing periods are not carried forward.</p>
    {daily && totals.length ? <div className="space-y-3">
      <SegmentedControl
        label="Activity aggregation"
        value={aggregation}
        onChange={setAggregation}
        options={[
          {
            value:'weekly',
            label:'Weekly totals'
          },
          {
            value:'monthly',
            label:'Monthly totals'
          }
        ]}
      />
      <TimeSeriesChart
        data={totals.filter(p => aggregateDates.has(p.date))}
        unit={unit}
        series={[{
          key:'value',
          name:`${aggregation} ${unit}`,
          color:'#4cc9f0'
        }]}
        height={260}
        numericTimeAxis
        lineType="linear"
      />
      <p className="text-xs text-muted">Latest complete {aggregation} change: {number(totals.filter(p => p.value != null).at(-1)?.change)}%. Weekly totals use Monday–Sunday. Totals require every calendar day; partial weeks/months stay blank. All
        calculations are prepared during synchronization.</p>
    </div> : null}
    <Attribution series={meta} />
    {meta.country && !meta.facility && meta.frequency !== 'weekly' ? <div className="border-t border-edge pt-4 space-y-4">
      {fuel ? <>
        <label className="block text-sm">Separate fuel-demand series<select
          className="mt-2 w-full rounded border border-edge bg-ink p-2"
          value={fuel.id}
          onChange={e => setFuelId(e.target.value)}
        >
          {allowedFuels.map(s => <option
            key={s.id}
            value={s.id}
          >{s.title} · {s.source} · {s.frequency} · {s.unit}</option>)}
        </select></label>
        <FuelComparison
          key={`${id}:${fuel.id}`}
          activity={data}
          fuel={fuel}
        />
      </> : <p className="text-sm text-muted">No matching monthly/annual jet or kerosene demand series is available for this country. Activity remains a separate count series.</p>}
    </div> : null}
  </section>
}

function CountryActivity({ catalog, country }: { catalog: EnergyCatalog; country: string }) {
  const [selected, setSelected] = useState('')
  const series = catalog.series.filter(s => s.country === country && !s.facility && isAviation(s)).sort((a, b) =>
    Number(a.metadata.archival === true) - Number(b.metadata.archival === true) || [
      'daily',
      'weekly',
      'monthly',
      'annual'
    ].indexOf(a.frequency) - [
      'daily',
      'weekly',
      'monthly',
      'annual'
    ].indexOf(b.frequency)
    || Number(b.source_series_id.endsWith('/us_origin')) - Number(a.source_series_id.endsWith('/us_origin')) || a.title.localeCompare(b.title))
  const active = series.find(s => s.id === selected) || series[0]
  return <div className="space-y-4">
    {active ? <>
      <label className="block text-sm">Activity series<select
        className="mt-2 block w-full rounded border border-edge bg-ink p-2"
        value={active.id}
        onChange={e => setSelected(e.target.value)}
      >
        {series.map(s => <option
          key={s.id}
          value={s.id}
        >{s.title} · {s.source} · {s.frequency}</option>)}
      </select></label>
      <ActivityHistory
        key={active.id}
        id={active.id}
        fuels={fuelCandidates(
          catalog.series,
          country
        )}
        initialRange={active.frequency === 'daily' ? '6M' : '5Y'}
      />
    </> : <p className="rounded-xl border border-edge p-4 text-muted">No licensed flight-activity observations available for this country. Missing coverage is not zero activity.</p>}
  </div>
}

export function EnergyAviation({ catalog, country }: { catalog: EnergyCatalog; country?: string }) {
  const [airportId, setAirportId] = useState('')
  const regions = catalog.series.filter(s => isAviation(s) && !s.country && s.region !== 'World')
  const airports = catalog.series.filter(s => isAviation(s) && s.facility && (!country || s.country === country))
  const airport = airports.find(s => s.id === airportId) || airports[0]
  const health = catalog.source_health?.['Aviation activity']
  const [selectedCountry, setSelectedCountry] = useState('US')
  const global = catalog.series.find(s => isAviation(s) && !s.country && s.region === 'World')
  const covered = new Set(catalog.series.filter(isAviation).map(s => s.country))
  const countries = catalog.countries.filter(c => covered.has(c.iso2))
  const code = countries.some(c => c.iso2 === selectedCountry) ? selectedCountry : countries[0]?.iso2
  return <div className="space-y-5">
    <div className="rounded-xl border border-edge bg-panel p-4 space-y-2">
      <h2 className="text-lg font-semibold">Aviation activity / jet-demand proxy</h2>
      <DataFreshness sources={[
        'aviation_activity',
        'bts'
      ]} />
      <p className="text-sm text-muted">Flight operations are the preferred activity proxy here. Departures, flights and airport movements have different
        definitions; none measures jet-fuel consumption. Passenger throughput can rise through higher occupancy
        without a corresponding rise in fuel use. Global coverage remains annual. Daily U.S. departures remain archival; monthly U.S. activity is separate.</p>
    </div>
    {country ? <CountryActivity key={country} catalog={catalog} country={country} /> : <>
      <h2 className="text-lg font-semibold">Regional activity</h2>
      <DataFreshness sources={['aviation_activity']} />
      {regions.map(s => <ActivityHistory key={s.id} id={s.id} fuels={[]} initialRange="6M" />)}
      {health?.eurocontrol ? <p className="text-sm text-amber-300">EUROCONTROL: {health.eurocontrol.status}. {health.eurocontrol.detail} <a
        className="text-accent-text"
        href="https://data-app.eurocontrol.int/api"
        target="_blank"
        rel="noreferrer"
      >Official API</a></p> : null}
      <p className="text-sm text-muted">Regional totals are never labeled or summed as global. No reliable free, reusable global daily flight series is connected.</p>
      <h2 className="text-lg font-semibold">Global activity</h2>
      <DataFreshness sources={['aviation_activity']} />
      {global ? <ActivityHistory
        key={global.id}
        id={global.id}
        fuels={[]}
      /> : <p className="text-sm text-muted">Global annual departures have not been synchronized. No acceptable free global daily series is connected.</p>}
      <section className="space-y-4">
        <h2 className="text-lg font-semibold">Country activity</h2>
        <DataFreshness sources={['aviation_activity']} />
        {code ? <>
          <label className="block text-sm">Country<select
            className="ml-3 rounded border border-edge bg-ink p-2"
            value={code}
            onChange={e => setSelectedCountry(e.target.value)}
          >
            {countries.map(c => <option
              key={c.iso2}
              value={c.iso2}
            >
              {c.display_name}
            </option>)}
          </select></label>
          <Link className="text-sm text-accent-text" to={`/energy/countries/${code}/aviation`}>Open country Aviation Activity →</Link>
          <CountryActivity
            key={code}
            catalog={catalog}
            country={code}
          />
        </> : <p className="text-muted">Country coverage will appear after synchronization.</p>}
      </section>
    </>}
    <section className="space-y-4">
      <h2 className="text-lg font-semibold">Monitored airports</h2>
      <DataFreshness sources={['aviation_activity']} />
      {airport ? <>
        <label className="block text-sm">Airport activity<select
          aria-label="Airport activity"
          className="mt-2 w-full rounded border border-edge bg-ink p-2"
          value={airport.id}
          onChange={e => setAirportId(e.target.value)}
        >
          {airports.map(s => <option
            key={s.id}
            value={s.id}
          >{s.facility} · {s.title} · {s.source} · {s.frequency}</option>)}
        </select></label>
        <ActivityHistory
          key={airport.id}
          id={airport.id}
          fuels={[]}
        />
      </> : <p className="text-sm text-muted">No configured airport observations are available for this geography.</p>}
      <p className="text-xs text-muted">Selected airports only, with source-specific scope. Airport counts are not added to country or regional totals.</p>
      {!country && health?.unavailable_hubs ? <details className="text-xs text-muted">
        <summary>Uncovered major hubs</summary>
        {Object.entries(health.unavailable_hubs).map(([code,note]) => <p key={code}>{code}: {note}</p>)}
      </details> : null}
    </section>
  </div>
}
