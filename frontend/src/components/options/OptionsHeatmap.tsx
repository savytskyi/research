import { MatrixChart } from '@savytskyi/charts/views/MatrixChart'
import type { MatrixDataset } from '@savytskyi/charts/engine/controller/matrix-heatmap'
import { useMemo, useState } from 'react'
import { SegmentedControl } from '../Controls'
import { ErrorState, LoadingState, NoData } from '../LoadingState'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { fmtHeatmapExact, fmtHeatmapValue, fmtPrice, fmtShare, fmtStrike, HEATMAP_METRICS, strikeBounds, utcMinute } from '../../lib/optionsFlow'
import type { OptionsHeatmapMetric, OptionsHeatmapResponse, OptionsSide } from '../../../shared/types/optionsAnalytics'
import { useOptionsFlow } from './OptionsFlowContext'
import { completenessHeadline, Panel, SignedGexNote, UpdatingTag } from './OptionsShared'

function matrixData(data: OptionsHeatmapResponse, bounds: { min: number; max: number } | null): MatrixDataset {
  const rows = data.strikes.map((strike, index) => ({ strike, values: data.values[index] ?? [] }))
    .filter(row => !bounds || (row.strike >= bounds.min && row.strike <= bounds.max))
    .sort((a, b) => b.strike - a.strike)
  return {
    x: { kind: 'category', label: data.granularity === 'daily' ? 'Trading date' : 'Snapshot', entries: data.dates.map((date, index) => ({
      key: String(index), label: data.granularity === 'daily' ? date.slice(5) : utcMinute(date).slice(5, 16),
    })) },
    y: { kind: 'numeric', label: 'Strike', entries: rows.map(row => ({ key: row.strike, label: fmtStrike(row.strike) })) },
    cells: rows.flatMap(row => data.dates.map((_, column) => {
      const value = row.values[column]
      const id = `${row.strike}:${column}`
      return value == null ? { id, status: 'missing' as const, value: null } : { id, status: 'complete' as const, value }
    })),
    price: { label: 'Futures price', unit: '', values: data.dates.map((_, index) => data.columns[index]?.future_price ?? null), format: fmtPrice },
  }
}

/** Historical strike × date heatmap; loads only while expanded. */
export function OptionsHeatmap({ defaultOpen = true }: { defaultOpen?: boolean }) {
  const { future, expiry, filters, openStrike, symbol } = useOptionsFlow()
  const [open, setOpen] = useState(defaultOpen)
  const [metric, setMetric] = useState<OptionsHeatmapMetric>('oi')
  const [side, setSide] = useState<OptionsSide>('combined')
  const [granularity, setGranularity] = useState<'daily' | 'snapshot'>('daily')
  const end = filters.asOf ? filters.asOf.slice(0, 10) : null
  const query = useOptions('heatmap', open && future && expiry
    ? { future: future.local_symbol, expiry: expiry.expiry, class: expiry.trading_class, metric, side, granularity, end } : null)
  const data = query.data && !isUnavailable(query.data) ? query.data : null
  const latestPrice = data?.columns.at(-1)?.future_price ?? null
  const matrix = useMemo(() => data ? matrixData(data, strikeBounds(latestPrice, filters.window)) : null, [data, latestPrice, filters.window])
  const spec = HEATMAP_METRICS.find(item => item.value === metric)!

  return <Panel
    title={<button type="button" onClick={() => setOpen(value => !value)} aria-expanded={open} className="flex items-center gap-2">
      <span className={`inline-block text-muted transition ${open ? 'rotate-90' : ''}`}>▸</span>Historical heatmap
    </button>}
    subtitle={open ? `${spec.label} by strike and ${granularity === 'daily' ? 'trading date (last snapshot per day)' : 'snapshot'} · strikes within the selected range of the latest F` : 'Strike × date history of OI, volume, IV and gamma'}
    actions={open ? <>
      <UpdatingTag loading={query.loading && data != null} />
      <select
        aria-label="Heatmap metric"
        className="rounded border border-edge bg-ink px-2 py-1.5 text-xs"
        value={metric}
        onChange={event => setMetric(event.target.value as OptionsHeatmapMetric)}
      >
        {HEATMAP_METRICS.filter(item => symbol === 'CL' || !item.value.includes('gamma') && item.value !== 'signed_gex_proxy').map(item => <option
          key={item.value}
          value={item.value}
        >
          {item.label}
        </option>)}
      </select>
      <SegmentedControl
        label="Heatmap side"
        value={side}
        onChange={setSide}
        options={[
          {
            value: 'calls',
            label: 'Calls'
          },
          {
            value: 'puts',
            label: 'Puts'
          },
          {
            value: 'combined',
            label: 'Combined'
          }
        ]}
      />
      <SegmentedControl
        label="Heatmap granularity"
        value={granularity}
        onChange={setGranularity}
        options={[
          {
            value: 'daily',
            label: 'Daily'
          },
          {
            value: 'snapshot',
            label: 'Every snapshot'
          }
        ]}
      />
    </> : null}
  >
    {!open ? null : query.error ? <ErrorState message={query.error} /> : !data ? <LoadingState label="Loading heatmap…" /> :
      !matrix?.cells.length ? <NoData label="No snapshots in this range yet." /> : <>
        {data.dates.length < 3 ? <p className="text-[11px] text-amber">Only {data.dates.length} {granularity === 'daily' ? 'trading date' : 'snapshot'}{data.dates.length === 1 ? '' : 's'} collected so far ({data.dates[0].slice(
          0,
          10
        )} onward): history starts when the collector started.</p> : null}
        <MatrixChart engineData={matrix} title={`Heatmap of ${spec.label} by strike and snapshot date`}
          height={Math.min(552, Math.max(100, matrix.y.entries.length * 16 + 32))}
          scale={spec.diverging ? { kind: 'diverging', palette: 'market' } : { kind: 'sequential', palette: 'market' }}
          labels={false} formatLegend={value => fmtHeatmapValue(value, data.metric, data.unit)}
          tooltip={selection => {
            const col = Number(selection.x)
            const column = data.columns[col]
            const date = data.dates[col]
            return <div className="min-w-52 text-xs">
              <p className="mb-1 font-medium text-foreground">Strike {fmtStrike(Number(selection.y))} · {data.granularity === 'daily' ? date : utcMinute(date)}</p>
              <dl className="grid grid-cols-[1fr_auto] gap-x-6 text-muted">
                <dt>{spec.label} ({data.side})</dt><dd className="font-mono text-foreground">{fmtHeatmapExact(selection.cell.value, data.metric, data.unit)}</dd>
                <dt>Future price</dt><dd className="font-mono">{fmtPrice(column.future_price)}</dd>
                <dt>Snapshot</dt><dd className="font-mono">{utcMinute(column.captured_at)}</dd>
                <dt>Data completeness</dt><dd className="font-mono">{fmtShare(completenessHeadline(column.completeness))}</dd>
              </dl>
            </div>
          }}
          onSelect={selection => {
            const strike = Number(selection.y)
            openStrike(strike, side === 'calls' ? 'C' : side === 'puts' ? 'P' : latestPrice != null && strike < latestPrice ? 'P' : 'C')
          }}
        />
        {metric === 'signed_gex_proxy' ? <SignedGexNote definition={data.definitions?.signed_gex_proxy} /> : null}
        {(metric === 'oi_change' || metric === 'iv_change') ? <p className="text-[11px] text-muted">Change versus the preceding snapshot of the series (for the first column, the last snapshot before the range). Blank
          where there is no earlier snapshot.</p> : null}
      </>}
  </Panel>
}
