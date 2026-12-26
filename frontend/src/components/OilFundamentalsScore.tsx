import { useState } from 'react'
import { useApi } from '../hooks/useApi'
import { api } from '../lib/api'
import type { OilFundamentals } from '../types/oilFundamentals'
import { nextPeriod } from '../lib/energy'
import { compactNumber } from '../../shared/lib/format'
import { filterRange, type RangeKey } from '../../shared/lib/stats'
import { RangeControl } from './Controls'
import { ErrorState, LoadingState } from './LoadingState'
import { TimeSeriesChart } from './TimeSeriesChart'
import { FundamentalsIndicators } from './FundamentalsIndicators'

const numeric = (value: number | null) => value === null ? '—' : compactNumber(value, 1)
const percent = (value: number | null) => value === null ? '—' : `${compactNumber(100 * value, 1)}%`
const signed = (value: number | null) => value === null ? '—' : `${value > 0 ? '+' : ''}${numeric(value)}`
const inventoryColors = ['#4cc9f0', '#f59e0b', '#a78bfa']

function historyPoints(history: OilFundamentals['history']) {
  return history.flatMap((point, index) => {
    const contributions = point.contributions ?? {}
    const row = { ...contributions, date: point.date, score: point.score, coverage: 100 * point.coverage }
    const before = history[index - 1]
    if (!before) return [row]
    const next = nextPeriod(before.date, 'weekly')
    if (next >= point.date) return [row]
    return [{
      ...Object.fromEntries(Object.keys(contributions).map(code => [code, null])),
      date: next, score: null, coverage: null
    }, row]
  })
}

export function OilFundamentalsScore() {
  const { data, loading, error } = useApi(signal => api.oilFundamentals(signal))
  const [range, setRange] = useState<RangeKey>('3Y')
  const [showImpacts, setShowImpacts] = useState(false)
  const current = data?.current
  return (
    <section className="space-y-5 rounded-xl border border-edge bg-panel p-5 shadow-panel" aria-labelledby="oil-fundamentals-title">
      <div>
        <h2 id="oil-fundamentals-title" className="text-lg font-semibold text-foreground">Oil Fundamentals Score</h2>
        <p className="mt-1 text-sm text-muted">U.S. inventory tightness and independent oil market readings</p>
      </div>
      {loading ? <LoadingState label="Loading the oil fundamentals score…" /> : null}
      {error ? <ErrorState message={error} /> : null}
      {data && current ? <>
        <div className="flex flex-wrap items-end gap-x-10 gap-y-3">
          <div>
            <p className="text-xs text-muted">Inventory tightness</p>
            <p className="mt-1 text-2xl font-semibold tabular-nums text-foreground">{current.score === null ? 'Unavailable' : `${numeric(current.score)} / 100`}</p>
          </div>
          <div>
            <p className="text-xs text-muted">Weight covered</p>
            <p className="mt-1 font-semibold tabular-nums text-foreground">{percent(current.coverage)}</p>
          </div>
          <div className="text-sm text-muted">
            <p>{current.week ? `Week ended ${current.week}` : 'No eligible report week'}</p>
            {current.basis ? <p>{current.basis}{current.edition ? ` · ${current.edition}` : ''}</p> : null}
            {current.release_state === 'overdue' ? <p className="font-semibold text-amber-400">Newer weekly data overdue</p> : null}
            {current.release_state === 'awaiting' ? <p>Awaiting the next weekly update</p> : null}
          </div>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full whitespace-nowrap text-left text-xs tabular-nums">
            <thead className="border-b border-edge text-muted">
              <tr>
                <th scope="col" className="py-2 pr-4">Component</th>
                {['Stock (million bbl)', '5Y avg (million bbl)', 'Seasonal rank', 'Tightness / 100', 'Weight', 'Used weight', 'Impact (pts)'].map(heading => (
                  <th scope="col" key={heading} className="px-2 py-2 text-right">{heading}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {current.components.map(row => (
                <tr key={row.code} className="border-b border-edge text-foreground">
                  <th scope="row" className="py-3 pr-4 font-medium">
                    {row.label}
                    <span className="block font-normal text-muted">{row.code}{row.reason ? ` · ${row.reason}` : ` · ${row.sample_size} seasonal observations`}</span>
                  </th>
                  <td className="px-2 text-right">{numeric(row.value)}</td>
                  <td className="px-2 text-right">{numeric(row.seasonal_average)}</td>
                  <td className="px-2 text-right">{percent(row.seasonal_percentile === null ? null : row.seasonal_percentile / 100)}</td>
                  <td className="px-2 text-right">{numeric(row.normalized)}</td>
                  <td className="px-2 text-right">{percent(row.weight)}</td>
                  <td className="px-2 text-right">{percent(row.effective_weight)}</td>
                  <td className="px-2 text-right">{signed(row.contribution)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div>
          <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-foreground">Inventory tightness history</h3>
              <p className="text-xs text-muted">Original WPSR editions · by week ending</p>
            </div>
            {data.history.length ? <div className="flex items-center gap-3">
              <label className="flex items-center gap-2 text-xs text-muted">
                <input type="checkbox" checked={showImpacts} onChange={event => setShowImpacts(event.target.checked)} />
                Component impacts
              </label>
              <RangeControl value={range} onChange={setRange} />
            </div> : null}
          </div>
          {data.history.length ? <TimeSeriesChart
            data={filterRange(historyPoints(data.history), range)}
            series={showImpacts ? current.components.map((row, i) => ({
              key: row.code, name: row.label, color: inventoryColors[i],
            })) : [
              { key: 'score', name: 'Tightness', color: '#4cc9f0' },
              { key: 'coverage', name: 'Weight covered', color: '#94a3b8', yAxisId: 'right', dashed: true }
            ]}
            unit="points"
            rightUnit="%"
            height={280}
            numericTimeAxis
            lineType="linear"
            zeroLine={showImpacts}
          /> : <p className="mt-3 text-sm text-muted">Historical scores are unavailable until the archive has enough seasonal observations.</p>}
        </div>
        <details className="border-t border-edge pt-3 text-sm text-muted">
          <summary className="cursor-pointer font-semibold text-foreground">Methodology</summary>
          <div className="mt-2 max-w-4xl space-y-2">
            <p>Each component ranks the reported stock level against the same week ± two weeks in each of the previous five years. The calculation requires 20 of 25 possible observations and gives ties their midpoint rank. Tightness equals 100 minus the seasonal percentile. The 5-year average uses the five aligned weeks as a reference.</p>
            <p>Commercial crude carries half the weight. Gasoline and distillate share the other half. Cushing overlaps national crude, and the score uses stock levels as its single view of the physical balance. This score measures one part of oil fundamentals.</p>
            <p>At least {percent(data.minimum_coverage)} of configured weight must be available. The score is 50 plus the sum of each component’s distance from 50 multiplied by its used weight. Available weights are rescaled to total 100%. 50 is neutral. Higher scores indicate tighter inventories relative to their seasonal history.</p>
            <p>History uses the first retained WPSR Table 1 edition for each week, including only comparison values published by that edition. Date-only editions are treated as available after the publication day in New York. A newer EIA API week can appear in the snapshot while its original edition is pending in the archive.</p>
            <p>Method {data.methodology}. Inspired by Fundamental Lab’s CL physical tightness methodology.</p>
          </div>
        </details>
        {!!data.indicators?.length && <FundamentalsIndicators data={data} />}
      </> : null}
    </section>
  )
}
