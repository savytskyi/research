import { useMemo } from 'react'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { ComparisonChart } from '@savytskyi/charts/views/ComparisonChart'
import type { ComparisonSeries } from '@savytskyi/charts/engine/controller/line-chart'
import type { Point } from './marketData'
import { utcMinute } from '../../../shared/lib/format'
import { compactFormat } from '../../lib/numbers'

export type Line = {
  id: string; label: string; points: Point[]; color: string; unit: string
  axis?: 'right'; kind?: 'bar'; step?: number; factor?: number
}

const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 7 })
const signed = new Intl.NumberFormat(undefined, { maximumFractionDigits: 4, signDisplay: 'exceptZero' })
const usd = (value?: number | null) => value == null ? '—' : `$${compactFormat.format(value)}`
const pct = (value?: number | null) => value == null ? '—' : `${signed.format(value)}%`
const fmt = (value?: number | null) => value == null ? '—' : number.format(value)

function chartSeries(line: Line): ComparisonSeries {
  const x: number[] = []
  const y: number[] = []
  const present: number[] = []
  for (const [t, value] of line.points) {
    const previous = x.at(-1)
    if (line.step && previous !== undefined && t - previous > line.step) {
      x.push(previous + line.step)
      y.push(0)
      present.push(0)
    }
    x.push(t)
    y.push(value * (line.factor ?? 1))
    present.push(1)
  }
  return {
    id: line.id, label: line.label, color: line.color, unit: line.unit, axis: line.axis, kind: line.kind,
    formatValue: value => line.unit === 'USD' ? usd(value) : line.unit === '%' ? pct(value) : `${fmt(value)} ${line.unit}`,
    data: { time: BigInt64Array.from(x.map(value => BigInt(value))), value: Float64Array.from(y), present: Uint8Array.from(present) },
  }
}

export function ResearchChart({ title, note, lines, height = 300, formatTime = utcMinute }: {
  title: string; note?: string; lines: Line[]; height?: number; formatTime?: (value: number) => string
}) {
  const spec = useMemo(() => ({
    axis: 'time' as const, series: lines.filter(line => line.points.length).map(chartSeries), formatTime,
  }), [lines, formatTime])
  return <ChartFrame status="ready" title={title} subtitle={note} empty={!spec.series.length}
    emptyLabel="No observations in this range.">
    <ComparisonChart spec={spec} height={height} brush ariaLabel={title} />
  </ChartFrame>
}
