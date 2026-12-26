import { useMemo, useState } from 'react'
import { api } from '../lib/api'
import { drillingComparison, rigChange, rigChartPoints, weeklyMonths, monthlyChange } from '../lib/drilling'
import { rangePoints } from '../lib/energy'
import { useApi } from '../hooks/useApi'
import { SegmentedControl } from './Controls'
import { TimeSeriesChart } from './TimeSeriesChart'
import { StatsStrip } from './StatsStrip'
import { LoadingState, ErrorState } from './LoadingState'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers'

const ranges = ['3M', '6M', '1Y', '3Y', '5Y', '10Y', 'MAX'].map(value => ({ value, label: value }))
const number = (value: Reading) => localNumber(value, 2, 'Unavailable')

export function EnergyDrilling({ country }: { country?: string }) {
  if (country && country !== 'US') return <p className="text-sm text-muted">No synchronized Baker Hughes rig history is available for this country.</p>
  return <USDrilling />
}

function USDrilling() {
  const rigs = useApi(api.rigs)
  const production = useApi(signal => api.eia('us_crude_production_weekly', signal))
  const wti = useApi(signal => api.fred('wti_daily', signal))
  const [kind, setKind] = useState<'oil' | 'gas' | 'total'>('oil')
  const [range, setRange] = useState('5Y')
  const [lag, setLag] = useState('0')
  const [comparison, setComparison] = useState<'production' | 'wti'>('production')
  const points = useMemo(() => (rigs.data?.points || []).map(p => ({ date: p.date, value: p[kind] })), [rigs.data, kind])
  const oil = useMemo(() => (rigs.data?.points || []).map(p => ({ date: p.date, value: p.oil })), [rigs.data])
  const indicators = useMemo(() => drillingComparison(oil, production.data?.points || [], [], 0), [oil, production.data])
  const comparisons = useMemo(
    () => drillingComparison(
      points,
      production.data?.points || [],
      wti.data?.points || [],
      Number(lag)
    ),
    [
      points,
      production.data,
      wti.data,
      lag
    ]
  )
  if (rigs.loading) return <LoadingState label="Loading Baker Hughes history…" />
  if (rigs.error || !rigs.data) return <ErrorState message={rigs.error || 'Rig history unavailable'} />
  if (!points.length) return <ErrorState message="No synchronized rig observations are available." />
  const comparisonData = comparison === 'wti' ? wti : production
  const latest = points.at(-1)
  const months = weeklyMonths(points), latestMonth = months.at(-1), mom = monthlyChange(months)
  const ratio = indicators.filter(p => p.ratio != null).at(-1)
  const productionLatest = production.data?.points.filter(p => p.value != null).at(-1)
  const stale = latest && Date.now() - Date.parse(latest.date) > 14 * 86400000
  const visible = rangePoints(points, range)
  const from = visible[0]?.date.slice(0, 7) || ''
  const chart = comparisons.filter(p => p.date.slice(0, 7) >= from)
  const derived = indicators.filter(p => p.date.slice(0, 7) >= from)
  return <section className="space-y-5 rounded-xl border border-edge bg-panel p-5">
    <h2 className="text-lg font-semibold">U.S. drilling history</h2>
    <DataFreshness sources={['baker_hughes', 'eia_petroleum']} />
    <p className="text-sm text-muted">Baker Hughes via <a
      className="text-accent-text"
      href="https://www.aogr.com/web-exclusives/us-rig-count"
    >AOGR</a> · Weekly · {points[0]?.date || 'No history'} – {latest?.date || 'unavailable'}{stale ? ' · Stale: latest report is over 14 days old' : ''}</p>
    <p className="text-xs text-muted">Only U.S. national history is currently synchronized. Baker Hughes also publishes Canada, international country counts
      and U.S. basins; integration of those workbooks is still pending. Missing coverage is not zero.</p>
    <div className="flex flex-wrap gap-3">
      <SegmentedControl
        label="Rig type"
        value={kind}
        onChange={setKind}
        options={[
          {
            value: 'oil',
            label: 'US oil'
          },
          {
            value: 'gas',
            label: 'US gas'
          },
          {
            value: 'total',
            label: 'US total'
          }
        ]}
      />
      <SegmentedControl label="Drilling history range" value={range} onChange={setRange} options={ranges} />
    </div>
    <StatsStrip items={[
      { label: `Current ${kind} rigs · ${latest?.date || '—'}`, value: number(latest?.value) },
      { label: 'WoW change · rigs', value: number(rigChange(points, 'week')) },
      { label: 'YoY change · rigs', value: number(rigChange(points, 12)) },
      { label: `Monthly mean MoM · ${mom?.basis || 'unavailable'}${mom?.reports ? ` (${mom.reports} weeks)` : ''}`, value: number(mom?.change) },
      { label: '3M change · rigs', value: number(rigChange(points, 3)) },
      { label: '6M change · rigs', value: number(rigChange(points, 6)) },
    ]} />
    <p className="text-xs text-muted">Reporting month {latestMonth?.date.slice(
      0,
      7
    )}: {latestMonth?.status} · {latestMonth?.reported}/{latestMonth?.expected} weekly reports. Monthly mean: {number(latestMonth?.value)} rigs.</p>
    <TimeSeriesChart
      data={rigChartPoints(visible)}
      unit="rigs"
      series={[{
        key: 'value',
        name: `U.S. ${kind} rigs`,
        color: '#4cc9f0'
      }]}
      showBrush={range === 'MAX'}
    />
    {production.error ? <ErrorState message={`Production unavailable: ${production.error}`} /> : production.loading ? <LoadingState label="Loading production…" /> : <>
      <StatsStrip items={[
        { label: `EIA oil production · ${productionLatest?.date || '—'} · ${production.data?.meta.unit || ''}`, value: number(productionLatest?.value) },
        { label: `Production / oil rig · ${ratio?.date.slice(0, 7) || '—'} · ${production.data?.meta.unit || ''}/rig`, value: number(ratio?.ratio) },
      ]} />
      <h3 className="font-semibold">Production per oil rig</h3>
      <TimeSeriesChart
        data={derived}
        unit={`${production.data?.meta.unit || ''}/rig`}
        series={[{
          key: 'ratio',
          name: 'Production / oil rig',
          color: '#a78bfa'
        }]}
        height={280}
      />
      <h3 className="font-semibold">Production growth vs oil rig growth · YoY</h3>
      <TimeSeriesChart
        data={derived}
        unit="%"
        series={[
          {
            key: 'productionGrowth',
            name: 'EIA crude production growth',
            color: '#f5b942'
          },
          {
            key: 'rigGrowth',
            name: 'Oil rig growth',
            color: '#4cc9f0'
          }
        ]}
        height={280}
        zeroLine
      />
    </>}
    <h3 className="font-semibold">Lag comparison · {kind} rigs</h3>
    <div className="flex flex-wrap gap-3">
      <SegmentedControl
        label="Compare rigs with"
        value={comparison}
        onChange={setComparison}
        options={[
          {
            value: 'production',
            label: 'Oil production'
          },
          {
            value: 'wti',
            label: 'WTI'
          }
        ]}
      />
      <SegmentedControl
        label="Rig lead in calendar months"
        value={lag}
        onChange={setLag}
        options={[
          '0',
          '3',
          '6',
          '12'
        ].map(value => ({
          value,
          label: `${value}M`
        }))}
      />
    </div>
    <p className="text-xs text-muted">At month t, compare rigs from t − {lag} months with {comparison === 'wti' ? 'WTI' : 'oil production'} at t. Positive lag means rigs lead. Relationships do not establish causation.</p>
    {comparisonData.error ? <ErrorState message={`Comparison unavailable: ${comparisonData.error}`} /> : comparisonData.loading ? <LoadingState label="Loading comparison…" /> : !comparisonData.data?.points.some(p => p.value != null) ? <p className="text-sm text-muted">No comparison observations available.</p> : <TimeSeriesChart
      data={chart}
      unit="rigs"
      rightUnit={comparison === 'wti' ? wti.data?.meta.unit : production.data?.meta.unit}
      series={[
        {
          key: 'value',
          name: `${kind} rigs (${lag}M earlier)`,
          color: '#4cc9f0'
        },
        {
          key: comparison,
          name: comparison === 'wti' ? 'WTI · EIA' : 'Oil production · EIA',
          color: '#f5b942',
          yAxisId: 'right'
        }
      ]}
    />}
    <p className="text-xs text-muted">Comparisons and derived indicators use complete months only. Weekly reports are assigned to the Friday of their
      reporting week for arithmetic monthly means; charts retain actual dates. Complete months require every weekly
      reporting slot and an ended month. Partial-month MoM matches leading reporting-week counts; interior gaps make
      the change unavailable. WTI uses observed business days in closed months with boundary and gap checks; missing
      market days are never filled. Missing months are left blank. Production per rig divides aggregate EIA crude
      production by active oil rigs in the same month; it is not well productivity. Existing wells, completions, basin
      mix and technology affect production. YoY growth compares the same calendar month one year earlier. WoW compares
      consecutive reports 4–10 days apart, including holiday shifts. Other summary changes use the last report on or
      before the calendar target within nine days, allowing holiday shifts. Published Baker Hughes/AOGR component discrepancies are retained.</p>
  </section>
}
