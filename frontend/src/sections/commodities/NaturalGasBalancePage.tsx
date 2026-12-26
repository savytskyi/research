import { GasGenerationPanel } from './GasGenerationPanel.tsx'
import { fetchJson } from '../../lib/http.ts'
import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { GfsForecastPanel } from '../../components/GfsForecast.tsx'
import { RangeControl } from '../../components/Controls.tsx'
import { ErrorState, LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { TimeSeriesChart } from '../../components/TimeSeriesChart.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { filterRange, type RangeKey } from '../../../shared/lib/stats.ts'
import type { NaturalGasBalance } from '../../../shared/types/naturalGas.ts'

import { retainGasBalance, type GasBalanceSnapshot } from './gasBalanceSnapshot.ts'

const cell = 'px-3 py-2 tabular-nums'
const number = (value: number | null | undefined, signed = false) => value == null ? '—' :
  value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: signed ? 'exceptZero' : 'auto' })

async function loadBalance(signal: AbortSignal): Promise<NaturalGasBalance> {
  return fetchJson('/api/commodities/natural-gas/balance', { signal , failure: 'Could not load natural gas fundamentals' })
}

function seasonalComparison(points: NaturalGasBalance['balance'][number]['points'], month: string | null) {
  const latest = month
    ? points.find(point => point.date === month) ?? { date: month, value: null }
    : points.filter(point => point.value != null).at(-1)
  if (!latest || latest.value == null) return { latest, yoy: null, seasonal: null }
  const byDate = new Map(points.map(point => [point.date, point.value]))
  const year = Number(latest.date.slice(0, 4))
  const prior = Array.from({ length: 5 }, (_, i) => byDate.get(`${year - i - 1}${latest.date.slice(4)}`))
  const seasonal = prior.every(value => value != null) ? prior.reduce((sum, value) => sum + value, 0) / 5 : null
  return { latest, yoy: prior[0] == null ? null : latest.value - prior[0], seasonal: seasonal == null ? null : latest.value - seasonal }
}

export default function NaturalGasBalancePage() {
  const previous = useRef<GasBalanceSnapshot | null>(null)
  const [attempt, setAttempt] = useState(0)
  const { data, error, loading } = useApi(async signal => {
    const next = await loadBalance(signal)
    const snapshot = retainGasBalance(next, previous.current)
    if (!signal.aborted) previous.current = snapshot
    return snapshot
  }, [attempt])
  const retry = error || (data && (data.stale.length > 0 || Object.values(data.errors).some(Boolean)))
  const [metric, setMetric] = useState('gas_dry_production')
  const [range, setRange] = useState<RangeKey>('5Y')
  const [showTerminals, setShowTerminals] = useState(false)
  const groups = data?.balance.filter(item => showTerminals ? item.group === 'terminal' : item.group == null) ?? []
  const series = data?.balance.find(item => item.id === metric)
  return <div className="space-y-4">
    <PageHeader eyebrow="Natural gas" title="U.S. supply and demand" subtitle="Monthly gas production, sector demand and cross-border trade." />
    <GfsForecastPanel />
    <button type="button" className="text-sm text-accent-text hover:underline" disabled={loading}
      onClick={() => setAttempt(value => value + 1)}>
      {loading ? 'Refreshing…' : retry ? 'Retry' : 'Refresh data'}
    </button>
    {loading && !data ? <LoadingState label="Loading natural gas fundamentals…" /> : !data ?
      <ErrorState message={error || 'No fundamentals returned'} /> : <>
        {error && <ErrorState message='Refresh failed. Showing the previous natural gas data.' />}
        <section className="space-y-4 rounded-xl border border-edge bg-panel p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="font-semibold">{showTerminals ? 'U.S. LNG exports by terminal' : 'U.S. natural gas balance indicators'}</h2>
            <button type="button" className="text-sm text-accent-text hover:underline" onClick={() => {
              setShowTerminals(!showTerminals)
              setMetric(showTerminals ? 'gas_lng_exports' : 'gas_lng_yspl')
            }}>{showTerminals ? 'Show U.S. balance' : 'Show LNG terminals'}</button>
          </div>
          {data.stale.includes('balance') && <p role="status" className="text-sm text-amber">Showing previous data after a failed refresh.</p>}
          {data.errors.balance && <ErrorState message={data.errors.balance} />}
          {!data.errors.balance && !showTerminals && !data.balanceMonth && <p className="text-sm text-muted">No monthly gas observations published yet.</p>}
          <div className="overflow-x-auto">
            <table className="w-full whitespace-nowrap text-left text-sm">
              <thead className="text-muted"><tr>{['Series', 'Latest month', 'Bcf/d', 'YoY Δ Bcf/d', 'Δ vs 5-year Bcf/d'].map(label =>
                <th scope="col" className={cell} key={label}>{label}</th>)}</tr></thead>
              <tbody>{groups.map(item => {
                const { latest, yoy, seasonal } = seasonalComparison(item.points, showTerminals ? null : data.balanceMonth)
                return <tr key={item.id} className={`border-t border-edge ${metric === item.id ? 'bg-accent/10' : ''}`}>
                  <th
                    scope="row"
                    className={`${cell} font-medium`}
                  >
                    <button
                      type="button"
                      className="text-accent-text hover:underline"
                      aria-pressed={metric === item.id}
                      onClick={() => setMetric(item.id)}
                    >
                      {item.label}
                    </button>
                  </th>
                  <td className={cell}>{latest?.date.slice(0, 7) ?? '—'}</td>
                  <td className={cell}>{item.unavailable ? <span className="text-amber">Unavailable</span> :
                    latest && latest.value == null ? <span className="text-amber">Pending</span> : number(latest?.value)}</td>
                  <td className={cell}>{number(yoy, true)}</td>
                  <td className={cell}>{number(seasonal, true)}</td>
                </tr>
              })}</tbody>
            </table>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-sm font-semibold">{series?.label} <span className="text-muted">
              {series?.code}
            </span></h3>
            <RangeControl value={range} onChange={setRange} />
          </div>
          {series?.points.some(point => point.value != null) ?
            <TimeSeriesChart
              data={filterRange(
                series.points,
                range
              )}
              series={[{
                key: 'value',
                name: series.label,
                color: '#4cc9f0'
              }]}
              unit="Bcf/d"
              height={300}
            /> :
            !data.errors.balance && <p className="text-sm text-muted">
              {series?.unavailable ? 'Published observations are unavailable.' : 'No observations collected for this series.'}
            </p>}
          <p className="text-xs text-muted">Monthly volumes are divided by calendar days. Five-year changes compare the same month in each of the five prior
            years. Releases usually lag by about two months and may be revised. Terminal volumes measure LNG shipped from each reported point of exit.
            {' '}<a className="text-accent-text" href="https://www.eia.gov/naturalgas/monthly/">EIA Natural Gas Monthly</a></p>
          <p className="text-sm"><Link
            className="text-accent-text"
            to="/eia/gas-storage"
          >U.S. storage</Link> · <Link
            className="text-accent-text"
            to="/energy/weather"
          >Weather and degree days</Link> · <Link
            className="text-accent-text"
            to="/energy/gas-lng"
          >European storage and LNG terminals</Link> · <Link
            className="text-accent-text" to="/eia/global-balance"
          >STEO forecast editions</Link></p>
        </section>
        <section className="space-y-3 rounded-xl border border-edge bg-panel p-4">
          <h2 className="font-semibold">Regional working gas in storage</h2>
          {data.stale.includes('regionalStorage') && <p role="status" className="text-sm text-amber">Showing previous data after a failed refresh.</p>}
          {data.regionalStorage.incomplete.length > 0 && <p className="text-sm text-muted">
            Weekly storage coverage is incomplete. Previous published readings remain where available for {data.regionalStorage.incomplete.join(', ')}.
          </p>}
          {data.errors.regionalStorage ? <ErrorState message={data.errors.regionalStorage} /> : data.regionalStorage.points.length ? <TimeSeriesChart
            data={filterRange(data.regionalStorage.points, range)}
            series={data.regionalStorage.series.map(({ id, label }, index) => ({
              key: id, name: label, color: ['#4cc9f0', '#f5b942', '#a78bfa', '#43c59e', '#f07c82'][index]
            }))}
            unit="Bcf" height={300}
          /> : <p className="text-sm text-muted">No regional storage history collected yet.</p>}
          <p className="text-xs text-muted">Source: U.S. Energy Information Administration, Weekly Natural Gas Storage Report. Chart dates identify the storage week ending.</p>
        </section>
        {data.stale.includes('generation') && <p role="status" className="text-sm text-amber">
          Showing previous gas-fired generation data after a failed refresh.
        </p>}
        <GasGenerationPanel data={data} range={range} />
        <section className="space-y-3 rounded-xl border border-edge bg-panel p-4">
          <h2 className="font-semibold">International gas prices</h2>
          {data.stale.includes('benchmarks') && <p role="status" className="text-sm text-amber">Showing previous data after a failed refresh.</p>}
          {data.errors.benchmarks ? <ErrorState message={data.errors.benchmarks} /> : data.benchmarks.length ? <TimeSeriesChart data={filterRange(data.benchmarks, range)} unit="USD/MMBtu" height={300} series={[
            { key: 'henry_hub', name: 'Henry Hub', color: '#4cc9f0' }, { key: 'europe', name: 'European gas', color: '#f5b942' },
            { key: 'japan_lng', name: 'Japan LNG imports', color: '#a78bfa' }
          ]} /> : <p className="text-sm text-muted">No benchmark history collected yet.</p>}
          <p className="text-xs text-muted">The World Bank publishes monthly prices in a common currency and unit. Its current European reference is Dutch TTF.
            Japan LNG is a landed import price with preliminary estimates for recent months. Definitions can change over the historical series.
            {' '}<a className="text-accent-text" href="https://www.worldbank.org/en/research/commodity-markets">World Bank Pink Sheet</a></p>
        </section>
      </>}
  </div>
}
