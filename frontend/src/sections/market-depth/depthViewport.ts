import { milliseconds } from '@savytskyi/charts/market-depth'
import type { DepthOverlay, Heatmap as PreparedHeatmap, Interval, WallMarker } from '@savytskyi/charts/market-depth'
export { clampTime, decodeQuantities, intensity, milliseconds, plot, priceRange, transform } from '@savytskyi/charts/market-depth'
export type { LiveDepth, PlotPoint, Profile, Range } from '@savytskyi/charts/market-depth'
import type { LiquidityPayload } from './liquidityPayload'

type BookCoverage = {
  sampled_minutes: Interval[]; observed_minutes: number | null; total_minutes: number
  verified: Interval[]; unchanged: Interval[]; observed_columns: number; unchanged_columns: number
}
type SideDistances = [bid: number, ask: number]
export type Heatmap = PreparedHeatmap & {
  recorded_depth?: { samples: number; price: SideDistances; bps: SideDistances; max_bps: SideDistances } | null
  /** Recorded price extent of each observed column. */
  column_reach?: [column: number, low: number, high: number][]
  quantities?: string
  liquidity?: LiquidityPayload
  liquidity_status?: 'legacy' | 'zoom' | 'aggregation'
  book_coverage?: BookCoverage
  /** Snapshots of this view whose age when saved is unknown. Shown as recorded and used by no analysis. */
  undated?: { state: string; before_ms: number } | null
}
export type { WallMarker }
export function viewportLiquidity(
  reading: Pick<ReturnType<typeof import('@savytskyi/charts/market-depth').inspect>, 'covered' | 'gap' | 'liquidity'>,
  outsideReach: boolean,
  unit?: string | null,
) {
  if (!reading.covered) return reading.gap ?? 'No depth observation'
  const levels = reading.liquidity?.filter(([, value]) => value > 0)
    .map(([side, value]) => [side, number.format(value), unit].filter(Boolean).join(' ')).join(' / ')
  return levels || (outsideReach ? 'Outside recorded depth' : 'No displayed level in this price bin')
}
export const day = 86_400_000
export const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 9 })
export const iso = (stamp: number) => new Date(Math.round(stamp)).toISOString()

export async function decodeGzip(encoded: string) {
  const buffer = Uint8Array.from(atob(encoded), character => character.charCodeAt(0)).buffer
  const stream = new Blob([buffer]).stream().pipeThrough(new DecompressionStream('gzip'))
  return new Response(stream).arrayBuffer()
}

export function liquidityRow(data: Heatmap, price: number) {
  const low = data.low_price ?? (data.low_tick ?? 0) * (data.tick_size ?? 0)
  const step = data.price_step ?? (data.tick_stride ?? 1) * (data.tick_size ?? 0)
  return Math.min((data.rows ?? 1) - 1, Math.max(0, Math.round((price - low) / step)))
}

/** Shade prices that the retained books never reached, apart from observed empty prices. */
export function unrecordedDepth(data: Heatmap): DepthOverlay | undefined {
  const reach = data.column_reach
  if (!reach?.length) return
  const start = milliseconds(data.start_ns)
  const step = data.bin_seconds * 1000
  const half = (data.price_step ?? 0) / 2
  return (context, { x, y, area, color }) => {
    context.fillStyle = color('ink', .35)
    const bottom = area.top + area.height
    for (const [column, low, high] of reach) {
      const left = x(start + column * step)
      const width = x(start + (column + 1) * step) - left
      const upper = Math.max(area.top, Math.min(bottom, y(high + half)))
      const lower = Math.max(area.top, Math.min(bottom, y(low - half)))
      context.fillRect(left, area.top, width, upper - area.top)
      context.fillRect(left, lower, width, bottom - lower)
    }
  }
}
