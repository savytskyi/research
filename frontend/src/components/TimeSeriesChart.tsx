import { useMemo } from 'react'
import type { TimePoint } from '../../shared/types/data'
import { compactNumber, formatDate, formatValue, percentileTick } from '../../shared/lib/format'
import { RowsChart, type RowAxis, type RowSeries } from '@savytskyi/charts/views/RowsChart'
import type { RowsChartProps } from '@savytskyi/charts/views/RowsChart'

export type ChartSeries = {
  key: string
  name: string
  color: string
  type?: 'line' | 'bar' | 'area'
  yAxisId?: 'left' | 'right'
  dashed?: boolean
  fillOpacity?: number
}

export function TimeSeriesChart({
  data,
  series,
  unit,
  rightUnit,
  height = 430,
  zeroLine = false,
  rightZero = false,
  showBrush = false,
  xLabelMode = 'date',
  lineType = 'monotone',
  numericTimeAxis = false,
  showDots = false,
  tickDigits = 1,
  yDomain
}: {
  data: TimePoint[]
  series: ChartSeries[]
  unit: string
  rightUnit?: string
  height?: number
  zeroLine?: boolean
  /** Right axis always includes 0, with its own zero line (e.g. signed spreads drawn as bars). */
  rightZero?: boolean
  showBrush?: boolean
  xLabelMode?: 'date' | 'category' | 'utc-hour'
  lineType?: 'linear' | 'monotone'
  numericTimeAxis?: boolean
  showDots?: boolean
  tickDigits?: number
  yDomain?: [number, number]
}) {
  const chartSeries = useMemo<RowSeries<TimePoint>[]>(() => series.map(item => ({
    id: item.key,
    label: item.name,
    value: item.key,
    axis: item.yAxisId,
    kind: item.type,
    color: item.color,
    width: item.key === 'value' || item.key === 'current' ? 1.9 : 1.6,
    dash: item.dashed ? [5, 5] : undefined,
    interpolation: lineType,
    dots: showDots && (!item.type || item.type === 'line'),
    fillOpacity: item.fillOpacity ?? 0.12,
    maxBarWidth: 18,
    opacity: item.type === 'bar' ? 0.8 : 1,
  })), [lineType, series, showDots])
  const x = useMemo<RowAxis<TimePoint>>(() => numericTimeAxis ? {
    kind: 'time', value: 'date',
    tick: value => {
      const iso = new Date(value).toISOString()
      return xLabelMode === 'utc-hour' ? iso.slice(5, 16).replace('T', ' ') : iso.slice(0, 10)
    },
  } : {
    kind: 'category', value: 'date',
    tick: value => xLabelMode === 'category' ? value : value.slice(0, 7),
  }, [numericTimeAxis, xLabelMode])
  const formatAxis = useMemo<RowsChartProps<TimePoint>['formatAxis']>(() => ({
    left: v => unit === 'percentile' ? percentileTick(v) : compactNumber(v, tickDigits),
    right: v => rightUnit === 'percentile' ? percentileTick(v) : compactNumber(v),
  }), [rightUnit, tickDigits, unit])
  const fixedAxis = useMemo(() => yDomain ? { left: yDomain } : undefined, [yDomain])
  const references = useMemo<RowsChartProps<TimePoint>['references']>(() => [
    ...(zeroLine ? [{ side: 'left' as const, value: 0, label: '', color: '#64748b' }] : []),
    ...(rightUnit && rightZero ? [{ side: 'right' as const, value: 0, label: '', color: '#f5b94280' }] : []),
  ], [rightUnit, rightZero, zeroLine])
  return <RowsChart
           rows={data}
           x={x}
           series={chartSeries}
           units={{ left: unit, right: rightUnit }}
           height={height}
           formatAxis={formatAxis}
           fixedAxis={fixedAxis}
           references={references}
           brush={showBrush}
           ariaLabel={`Time-series chart: ${series.map(item => item.name).join(', ')}`}
           tooltip={(row, label, entries) => {
             const observed = entries.filter(entry => typeof entry.value === 'number')
             if (!observed.length) return null
             const formatted =
               typeof label === 'number'
                 ? new Date(label).toISOString().slice(0, 16).replace('T', ' ')
                 : xLabelMode === 'category' || label.startsWith('W')
                   ? label
                   : formatDate(label)
             return (
               <div className="min-w-44 rounded-panel border border-edge bg-ink/95 p-2">
                 <p className="mb-2 text-xs font-medium text-subtle">{formatted}</p>
                 {typeof row.scheduledReleaseAt === 'string' && row.scheduledReleaseAt ? (
                   <p className="mb-2 text-xs text-muted">Scheduled {row.scheduledReleaseAt.slice(0, 16).replace('T', ' ')} UTC</p>
                 ) : null}
                 {observed.map(({ series: item, value }) => (
                   <div key={item.id} className="flex items-center justify-between gap-5 py-0.5 text-xs">
                     <span style={{ color: item.color }}>{item.label}</span>
                     <span className="font-mono text-foreground">
                       {formatValue(typeof value === 'number' ? value : null, item.axis === 'right' ? rightUnit || unit : unit)}
                     </span>
                   </div>
                 ))}
               </div>
             )
           }}
         />
}
