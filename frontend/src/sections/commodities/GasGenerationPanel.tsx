import { useState } from 'react'
import { ErrorState } from '../../components/LoadingState.tsx'
import { TimeSeriesChart } from '../../components/TimeSeriesChart.tsx'
import { filterRange, type RangeKey } from '../../../shared/lib/stats.ts'
import type { NaturalGasBalance } from '../../../shared/types/naturalGas.ts'

const windows = ['24h', '7d', '30d'] as const
const labels = { '24h': '24-hour average', '7d': '7-day average', '30d': '30-day average' }
const format = (value: number | null, digits = 0, signed = false) => value == null ? '—' :
  value.toLocaleString('en-US', { maximumFractionDigits: digits, signDisplay: signed ? 'exceptZero' : 'auto' })

export function GasGenerationPanel({ data, range }: { data: NaturalGasBalance; range: RangeKey }) {
  const [frequency, setFrequency] = useState<'hourly' | 'daily'>('daily')
  const latest = data.generationLatest
  const latestDay = data.generation.at(-1)
  const daily = filterRange(data.generation, range)
  return <section className="space-y-3 rounded-xl border border-edge bg-panel p-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">Lower 48 gas-fired net electricity generation</h2>
      <div role="group" aria-label="Generation chart frequency" className="flex gap-2">
        {(['daily', 'hourly'] as const).map(mode => <button
          key={mode}
          type="button"
          className={`rounded px-2 py-1 text-sm capitalize ${frequency === mode ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
          aria-pressed={frequency === mode}
          onClick={() => setFrequency(mode)}
        >{mode}</button>)}
      </div>
    </div>
    {data.errors.generation && <ErrorState message={data.errors.generation} />}
    {latest && <p className="text-sm text-muted">
      Latest hour ending {latest.date.slice(0, 16).replace('T', ' ')} UTC · {format(latest.value)} MWh · {format(latest.ageHours, 1)} hours old
    </p>}
    {latestDay && <p className="text-sm text-muted">
      {latestDay.date} UTC · {latestDay.observedHours}/24 hours reported · {latestDay.value == null ? 'Daily total unavailable' : `${format(latestDay.value)} MWh`}
    </p>}
    {!data.errors.generation && frequency === 'hourly' && (data.generationHourly.length ?
      <TimeSeriesChart data={data.generationHourly} unit="MWh" height={300} numericTimeAxis xLabelMode="utc-hour" lineType="linear"
        series={[
          { key: 'value', name: 'Hour ending UTC', color: '#4cc9f0' },
          { key: 'average7d', name: '7-day average hour', color: '#f5b942' },
          { key: 'average30d', name: '30-day average hour', color: '#a78bfa' },
          { key: 'seasonalBaseline', name: 'Seasonal median hour', color: '#43c59e', dashed: true },
        ]} /> : <p className="text-sm text-muted">No hourly generation observations available.</p>)}
    {!data.errors.generation && frequency === 'daily' && (daily.some(point => point.value != null || point.priorYear != null) ?
      <TimeSeriesChart data={daily} unit="MWh" height={300} lineType="linear" series={[
        { key: 'value', name: 'UTC daily total', color: '#4cc9f0' },
        { key: 'priorYear', name: '364 days earlier', color: '#f5b942', dashed: true },
      ]} /> : <p className="text-sm text-muted">No complete UTC days available in this range.</p>)}
    {latest && <dl className="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-3">
      {windows.map(key => {
        const { average, observedHours, expectedHours } = latest.windows[key]
        return <div key={key}>
          <dt className="text-muted">{labels[key]}</dt>
          <dd className="tabular-nums">{average == null ? '—' : `${format(average)} MWh/hour`}</dd>
          <dd className="text-xs text-muted">{observedHours}/{expectedHours} hours reported</dd>
        </div>
      })}
      <div>
        <dt className="text-muted">7-day average YoY</dt>
        <dd className="tabular-nums">{latest.yoy == null ? '—' : `${format(latest.yoy, 1, true)}%`}</dd>
        <dd className="text-xs text-muted">364 days earlier · {latest.priorYearWindow.observedHours}/{latest.priorYearWindow.expectedHours} hours</dd>
      </div>
      <div>
        <dt className="text-muted">Seasonal median for latest hour</dt>
        <dd className="tabular-nums">{latest.seasonal.baseline == null ? '—' : `${format(latest.seasonal.baseline)} MWh`}</dd>
        <dd className="text-xs text-muted">{latest.seasonal.observedHours} comparable historical hours</dd>
      </div>
      <div>
        <dt className="text-muted">Latest hour anomaly</dt>
        <dd className="tabular-nums">{latest.seasonal.anomaly == null ? '—' : `${format(latest.seasonal.anomaly, 2, true)} robust z-score`}</dd>
      </div>
    </dl>}
    <p className="text-xs text-muted">
      A UTC daily total requires all 24 hours, from 01:00 through the following midnight. Rolling averages require 90% coverage.
      Seasonal comparisons use the same weekday and UTC hour within three weeks of the seasonal date in up to five prior years.
      The anomaly scales the departure from the seasonal median by the historical median absolute deviation.
    </p>
    <p className="text-xs text-muted">
      Daily polls revisit the previous 14 days for revisions. Coverage counts reported Lower 48 hours. Freshness uses the hour ending UTC.
      EIA-930 measures electricity output in MWh. Reported monthly power-sector gas consumption appears in the balance table in Bcf/d.
      {' '}<a className="text-accent-text" href="https://www.eia.gov/electricity/930-content/about.html">EIA-930 methodology</a>
    </p>
  </section>
}
