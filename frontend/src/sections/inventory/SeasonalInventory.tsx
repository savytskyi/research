import { STOCK_CURRENT, STOCK_PREVIOUS, STOCK_NORM } from '../../lib/researchChartStyle'
import { Panel } from '../../components/ResearchPanel'
import { useState } from 'react'
import { RowsChart, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../../lib/api'
import { useApi } from '../../hooks/useApi'
import { chartRows, formatStock, INVENTORY_WINDOWS } from '../../lib/inventoryIntel'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import type { InventoryMetric } from '../../../shared/types/inventoryIntel'

export function SeasonalPanel({ metricId, setMetric, window, setWindow, asOf, provenance, metrics }: {
  metricId: string; setMetric: (id: string) => void; window: number; setWindow: (w: number) => void; asOf: string | null; provenance: string; metrics: InventoryMetric[]
}) {
  const [selection, setSelection] = useState<{ metric: string; asOf: string | null; year: number } | null>(null)
  const year = selection?.metric === metricId && selection.asOf === asOf ? selection.year : null
  const chart = useApi(signal => api.inventorySeasonal(metricId, window, year, asOf, provenance, signal), [metricId, window, year, asOf, provenance])
  const [table, setTable] = useState(false)
  const data = chart.data
  const rows = data ? chartRows(data.rows, data.quantiles) : []
  const unit = data?.unit ?? 'kb'
  const tick = (v: number) => formatStock(v, unit)
  return (
    <Panel
      sources={[
        'eia_weekly',
        'jodi'
      ]}
      title="Seasonal chart"
      aside={data ? `${data.label} · ${data.year} vs ${data.years[0]}–${data.years.at(-1)}` : null}
    >
      <div id="seasonal" className="space-y-3 p-4">
        {asOf && data?.vintage ? <p className="text-xs text-muted">
          {data.vintage.available != null ? `${data.vintage.available} observations available. ` : ''}
          {data.vintage.publisher_editions ? `${data.vintage.publisher_editions} publisher editions used. ` : ''}
          {data.vintage.excluded ? `${data.vintage.excluded} observations excluded. ` : ''}
          {data.vintage.later_vintage ? `${data.vintage.later_vintage} observations may carry later revisions.` : ''}
        </p> : null}
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="Metric" className="inline-flex flex-wrap rounded-lg border border-edge p-0.5">
            {metrics.filter(m => m.available).map(m => <button
              key={m.id}
              type="button"
              aria-pressed={metricId === m.id}
              onClick={() => {
                setMetric(m.id)
                setSelection(null)
              }}
              className={`rounded-md px-2.5 py-1 text-[11px] font-semibold ${metricId === m.id ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
            >
              {m.group === 'cover' ? `${m.label} cover` : m.label.replace(
                /^US /,
                ''
              )}
            </button>)}
          </div>
          <WindowPicker window={window} setWindow={setWindow} />
          {data ? (
            <label className="text-[11px] text-muted">Year{' '}
              <select
                value={data.year}
                onChange={e => setSelection({
                  metric: metricId,
                  asOf,
                  year: Number(e.target.value)
                })}
                className="rounded border border-edge bg-ink px-1.5 py-1 text-xs text-foreground"
              >
                {[...data.years_available].reverse().map(y => <option key={y} value={y}>{y}</option>)}
              </select>
            </label>
          ) : null}
          <button
            type="button"
            onClick={() => setTable(v => !v)}
            className="text-[11px] font-semibold text-accent-text hover:underline"
          >
            {table ? 'Show chart' : 'Show table'}
          </button>
        </div>
        {chart.loading && !data ? <LoadingState label="Aligning same-season history…" /> : chart.error ? <ErrorState message={chart.error} /> : !data || !rows.length ? <NoData /> : table ? (
          <div className="max-h-[420px] overflow-auto">
            <table className="w-full text-left text-[11px]">
              <thead className="sticky top-0 bg-panel text-muted">
                <tr>
                  {[
                    'Week',
                    String(data.year),
                    String(data.year - 1),
                    'Mean',
                    'Min',
                    'Max',
                    ...(data.quantiles ? [
                      'P10',
                      'P90'
                    ] : []),
                    'Years'
                  ].map(h => <th
                    key={h}
                    className="px-2 py-1 font-semibold"
                  >
                    {h}
                  </th>)}
                </tr>
              </thead>
              <tbody>{data.rows.map(r => <tr key={r.slot} className="border-t border-edge/50 text-subtle">
                <td className="px-2 py-1">
                  {r.label}
                </td>
                <td className="px-2 py-1">
                  {formatStock(
                    r.current,
                    unit
                  )}
                </td>
                <td className="px-2 py-1">
                  {formatStock(
                    r.previous_year,
                    unit
                  )}
                </td>
                <td className="px-2 py-1">
                  {formatStock(
                    r.mean,
                    unit
                  )}
                </td>
                <td className="px-2 py-1">
                  {formatStock(
                    r.min,
                    unit
                  )}
                </td>
                <td className="px-2 py-1">
                  {formatStock(
                    r.max,
                    unit
                  )}
                </td>
                {data.quantiles ? <>
                  <td className="px-2 py-1">
                    {formatStock(
                      r.p10,
                      unit
                    )}
                  </td>
                  <td className="px-2 py-1">
                    {formatStock(
                      r.p90,
                      unit
                    )}
                  </td>
                </> : null}
                <td className="px-2 py-1">{r.n}</td>
              </tr>)}</tbody>
            </table>
          </div>
        ) : (
          <div className="h-[380px]">
            <RowsChart
              rows={rows}
              height={'100%'}
              x={{ kind: 'category', value: 'label' }}
              formatAxis={{ left: tick }}
              domain={{ left: ['auto', 'auto'] }}
              legend={true}
              series={[
                {
                  id: 'range',
                  value: 'range',
                  label: `${data.window}y min–max`,
                  kind: 'area' as const,
                  fill: '#64748b',
                  fillOpacity: 0.18,
                },
                ...(data.quantiles
                  ? [{ id: 'outer', value: 'outer', label: 'P10–P90', kind: 'area' as const, fill: '#64748b', fillOpacity: 0.2 }]
                  : []),
                ...(data.quantiles
                  ? [{ id: 'inner', value: 'inner', label: 'P25–P75', kind: 'area' as const, fill: '#64748b', fillOpacity: 0.25 }]
                  : []),
                {
                  id: 'mean',
                  value: 'mean',
                  label: `${data.window}y average`,
                  color: STOCK_NORM,
                  width: 1.5,
                  dash: parseChartDash('2 3'),
                },
                {
                  id: 'previous_year',
                  value: 'previous_year',
                  label: String(data.year - 1),
                  color: STOCK_PREVIOUS,
                  width: 2,
                  dash: parseChartDash('6 3'),
                },
                { id: 'current', value: 'current', label: String(data.year), color: STOCK_CURRENT, width: 2 },
              ]}
              tooltip={(row, label, entries) => (
                <ChartRowTooltip
                  row={row}
                  label={label}
                  entries={entries}
                  format={(value, name) => [
                    Array.isArray(value) ? `${tick(Number(value[0]))} – ${tick(Number(value[1]))}` : tick(Number(value)),
                    name,
                  ]}
                />
              )}
            />
          </div>
        )}
        {data ? <p className="text-[10px] leading-4 text-muted">{data.alignment} {data.bands} Window years: {data.years.join(', ')}.{data.slots_without_full_history ? ` ${data.slots_without_full_history} slots lack full history.` : ''}{data.excluded_before ? ` History before ${data.excluded_before} excluded (definition break).` : ''} {data.quantiles ? '' : 'Percentile bands need at least 8 years; choose a 10- or 15-year window.'}</p> : null}
      </div>
    </Panel>
  )
}

export function WindowPicker({ window, setWindow }: { window: number; setWindow: (w: number) => void }) {
  return (
    <div role="group" aria-label="Historical window" className="inline-flex rounded-lg border border-edge p-0.5">
      {INVENTORY_WINDOWS.map(w => <button
        key={w}
        type="button"
        aria-pressed={window === w}
        onClick={() => setWindow(w)}
        className={`rounded-md px-2.5 py-1 text-[11px] font-semibold ${window === w ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
      >{w}y</button>)}
    </div>
  )
}
