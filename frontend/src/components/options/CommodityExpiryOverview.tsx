import { useMemo } from 'react'
import { ScatterRowsChart } from '@savytskyi/charts/views/ScatterRowsChart'
import { MatrixChart } from '@savytskyi/charts/views/MatrixChart'
import type { MatrixDataset } from '@savytskyi/charts/engine/controller/matrix-heatmap'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { fmtCount, fmtIv, fmtQuote, fmtRatio, fmtVolPoints, isoDay, utcMinute } from '../../lib/optionsFlow'
import type { CapturedExpiry } from '../../../shared/types/optionsAnalytics'
import { ErrorState, LoadingState } from '../LoadingState'
import { useOptionsFlow } from './OptionsFlowContext'
import { Panel } from './OptionsShared'

const label = (row: CapturedExpiry) => `${isoDay(row.expiry)} · ${row.future} · ${row.trading_class}`
const pct = (value: number) => `${value}%`
const dte = (row: CapturedExpiry) => Math.round((Date.parse(isoDay(row.expiry)) - Date.parse(row.trading_date)) / 86_400_000)

function surface(rows: CapturedExpiry[]): MatrixDataset {
  const binned = rows.map(row => {
    const cells = new Map<number, CapturedExpiry['iv_points'][number]>()
    for (const point of row.iv_points) {
      const bucket = Math.round(point.moneyness_pct * 2) / 2
      const previous = cells.get(bucket)
      if (!previous || Math.abs(point.moneyness_pct - bucket) < Math.abs(previous.moneyness_pct - bucket)) {
        cells.set(bucket, point)
      }
    }
    return cells
  })
  const bins = [...new Set(binned.flatMap(cells => [...cells.keys()]))].sort((a, b) => a - b)
  return {
    x: { kind: 'numeric', label: 'Strike relative to its underlying future', entries: bins.map(key => ({ key, label: pct(key) })) },
    y: { kind: 'category', label: 'Option expiry', entries: rows.map(row => ({ key: String(row.expiry_id), label: label(row) })) },
    cells: binned.flatMap((cells, index) => bins.map(bucket => {
      const p = cells.get(bucket)
      const id = `${rows[index].expiry_id}:${bucket}`
      return p ? { id, status: 'complete' as const, value: p.iv * 100,
        detail: `Strike ${fmtQuote(p.strike)} · ${p.moneyness_pct.toFixed(2)}% moneyness` }
        : { id, status: 'missing' as const, value: null }
    }))
  }
}

function ExpiryVolatility({ rows }: { rows: CapturedExpiry[] }) {
  const matrix = useMemo(() => surface(rows), [rows])
  const term = rows.filter(row => row.atm_iv != null).map(row => ({
    name: label(row), days: dte(row), iv: (row.atm_iv ?? 0) * 100, strike: row.atm_strike
  }))
  return <>
    <Panel title="Near-ATM IV Term Structure" subtitle="Nearest usable strike to each future. Points use IBKR IV, with calls and puts blended near the money.">
      {term.length ? <div className="h-64" role="img" aria-label="Near-the-money implied volatility by days to expiry">
        <ScatterRowsChart
          title="Near-ATM implied volatility"
          height={256}
          legend={false}
          x={{ value: 'days', label: 'Days to expiry' }}
          y={{ value: 'iv', label: 'Near-ATM IV', format: pct }}
          series={[{ label: 'Near-ATM IV', color: '#62d5ed', rows: term }]}
          tooltip={point => (
            <div className="rounded border border-edge bg-panel p-2 text-xs">
              {point.name} · {point.iv.toFixed(2)}% IV · strike {fmtQuote(point.strike)}
            </div>
          )}
        />
      </div> : <p className="text-sm text-muted">No usable near-the-money IV in this capture.</p>}
    </Panel>
    <Panel
      title="Implied Volatility Surface"
      subtitle="Out-of-the-money IBKR IV and the near-ATM blend, grouped into 0.5 percentage-point moneyness bins. Empty cells indicate missing coverage."
    >
      {matrix.cells.length ? <MatrixChart engineData={matrix} title="Implied volatility by expiry and moneyness" unit="%" />
        : <p className="text-sm text-muted">No usable IV points in this capture.</p>}
    </Panel>
  </>
}

export function CommodityExpiryOverview({ view }: { view: 'positioning' | 'volatility' }) {
  const { symbol, filters } = useOptionsFlow()
  const query = useOptions('expiry-overview', { symbol, as_of: filters.asOf })
  if (query.error) return <ErrorState message={query.error} />
  if (query.loading && !query.data) return <LoadingState label="Loading expiry analytics…" />
  const rows = query.data && !isUnavailable(query.data) ? query.data.expiries : []
  if (!rows.length) return <p className="text-sm text-muted">No usable expiry snapshots for this selection.</p>
  const volatility = view === 'volatility'
  const headers = volatility ? ['Near-ATM IV', 'ATM strike', '25Δ risk reversal']
    : ['Call OI', 'Put OI', 'Put/call OI', 'Call volume', 'Put volume', 'Put/call volume', 'Call volume / OI', 'Put volume / OI']
  return <div className="space-y-4">
    {volatility ? <ExpiryVolatility rows={rows} /> : null}
    <Panel title={volatility ? 'Volatility by Expiry' : 'Open Interest and Volume by Expiry'}
      subtitle={volatility
        ? '25Δ risk reversal is call IV minus put IV, interpolated from IBKR deltas when both wings bracket 25Δ. Negative means puts carry higher IV. Positive means calls do.'
        : 'Volume / OI uses contracts with both values in the same capture. Hover a cell for coverage.'}>
      <div className="overflow-auto">
        <table className="w-full whitespace-nowrap text-left text-xs">
          <thead><tr className="border-b border-edge text-muted">
            <th scope="col" className="p-2">Expiry · Future · Class</th>
            <th scope="col" className="p-2">Captured</th>
            {headers.map(header => <th key={header} scope="col" className="p-2 text-right">{header}</th>)}
          </tr></thead>
          <tbody>{rows.map(row => {
            const values: [string, number?][] = volatility ? [[fmtIv(row.atm_iv)], [fmtQuote(row.atm_strike)], [fmtVolPoints(row.risk_reversal)]] : [
              [fmtCount(row.call_open_interest), row.call_open_interest_count], [fmtCount(row.put_open_interest), row.put_open_interest_count],
              [fmtRatio(row.put_call_oi_ratio)], [fmtCount(row.call_volume), row.call_volume_count],
              [fmtCount(row.put_volume), row.put_volume_count], [fmtRatio(row.put_call_volume_ratio)],
              [fmtRatio(row.call_volume_oi ?? null), row.call_paired_count], [fmtRatio(row.put_volume_oi ?? null), row.put_paired_count]
            ]
            return <tr key={row.expiry_id} className="border-b border-edge/60">
              <th scope="row" className="p-2 font-medium">{label(row)}</th>
              <td className="p-2 text-muted">{utcMinute(row.captured_at)}</td>
              {values.map(([value, count], index) => <td key={headers[index]} className="p-2 text-right font-mono"
                title={count == null ? undefined : `${count} observations across ${row.contracts} captured calls and puts`}>{value}</td>)}
            </tr>
          })}</tbody>
        </table>
      </div>
    </Panel>
  </div>
}
