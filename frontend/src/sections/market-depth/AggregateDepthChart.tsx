import { useEffect, useMemo, useRef } from 'react'
import { defaultLiquidityView, drawDepth, liquidityRaster, liquidityReference, type Cluster, type Display } from '@savytskyi/charts/market-depth'
import { intensity, plot, priceRange, type Heatmap } from './depthViewport'

export type Listing = {
  id: string; exchange: string; symbol: string; base: string; quote: string; market: string
  active: boolean; regular: boolean; incremental: boolean
}
export type Amount = [base: number, usd: number]
export type Cell = [side: number, bucket: number, base: number, usd: number, sources?: [index: number, base: number, usd: number][]]
export type Book = {
  id: string; status: string; age_ms?: number; event_age_ms?: number | null; source?: string
  levels?: [number, number]; distance_bps?: [number, number]; coverage?: [Amount, Amount]
  quote_usd?: number; fx_age_ms?: number | null; fx_instrument?: string | null; totals?: [Amount, Amount]
}
export type Frame = {
  at: number; reference: number | null; included: number; partial: boolean
  totals: [Amount, Amount]; cells: Cell[]; statuses: string[]; books: Book[] | null; references: Book[] | null
}
export type AggregateResponse = { listings: Listing[]; frames: Frame[] }
export type Hover = { column: number; bucket?: number }

const display: Display = { logarithmic: true, intensity: 1, contrast: 1, minimum: 0, overlay: 'last', bubbles: false }

export function locateCluster(frame: Frame, cell: Cell, size: number, unit: 2 | 3, threshold: number): Cluster | undefined {
  const levels = frame.cells.filter(row => row[0] === cell[0]).map(row => ({
    price: (row[1] + .5) * size, quantity: row[unit],
  }))
  const book = { columns: [levels], tickSize: size }
  const picked = levels.find(level => level.price === (cell[1] + .5) * size)
  if (picked) return liquidityRaster(book, [], { ...defaultLiquidityView, mode: 'cluster', percentile: 0, quantity: threshold },
    1, 1, () => 0, () => 1, [0]).clusters.get(picked)
}

export function useAggregateRaster(frames: (Frame | undefined)[], start: number, step: number,
  bucket: number, relative: boolean, unit: 2 | 3, clusters: boolean) {
  return useMemo(() => {
    const columns = frames.length
    const levels = Array.from({ length: columns * 4 }, () => [] as { price: number; quantity: number }[])
    const data: Heatmap = {
      start_ns: start * 1e6, end_ns: (start + columns * step) * 1e6,
      range_start_ns: start * 1e6, range_end_ns: (start + columns * step) * 1e6,
      bin_seconds: step / 1000, columns, progress: { ready: 0, preparing: 0, unavailable: 0 },
      coverage: { ready: [], preparing: [], unavailable: [] }, depth: [], channels: ['bid', 'ask'],
      last: [],
    }
    let low = Infinity, high = -Infinity
    frames.forEach((frame, column) => {
      const interval: [number, number] = [(start + column * step) * 1e6, (start + (column + 1) * step) * 1e6]
      data.last!.push(frame && (relative || frame.reference != null) ? [(frame.at - start) / 1000, relative ? 0 : frame.reference!] : null)
      if (!frame) {
        data.coverage.preparing.push(interval)
        return
      }
      if (!frame.cells.length) data.coverage.unavailable.push(interval)
      else data.depth!.push(interval)
      if (frame.partial && frame.cells.length) (data.partial_columns ??= []).push(interval)
      for (const cell of frame.cells) {
        low = Math.min(low, cell[1])
        high = Math.max(high, cell[1])
        levels[column * 4 + cell[0]].push({ price: (cell[1] + .5) * bucket, quantity: cell[unit] })
      }
    })
    if (!Number.isFinite(low)) return { data, threshold: 0, stride: 1, low: 0 }
    const stride = Math.max(1, Math.ceil((high - low + 1) / 320))
    const rows = Math.floor((high - low) / stride) + 1
    data.rows = rows
    data.low_price = (low + stride / 2) * bucket
    data.price_step = stride * bucket
    const book = { columns: levels, tickSize: bucket }
    const reference = liquidityReference(book)
    const raster = liquidityRaster(
      book, reference, { ...defaultLiquidityView, mode: clusters ? 'cluster' : 'raw', percentile: clusters ? 80 : 0 },
      columns, rows, price => Math.floor((Math.round(price / bucket - .5) - low) / stride),
      amount => intensity(amount, reference[99] || 1, display.logarithmic, 1), [0, 1],
    )
    return { data, values: raster.intensity, threshold: raster.threshold, stride, low }
  }, [frames, bucket, relative, start, step, unit, clusters])
}

export default function AggregateDepthChart({ raster, bucket, onInspect }: {
  raster: ReturnType<typeof useAggregateRaster>; bucket: number; onInspect: (hover: Hover) => void
}) {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const node = canvas.current
    if (!node) return
    const redraw = () => drawDepth(node, raster.data, raster.values, display, undefined, undefined, undefined, undefined, { precolored: true })
    const observer = new ResizeObserver(redraw)
    observer.observe(node)
    redraw()
    return () => observer.disconnect()
  }, [raster])
  return <canvas ref={canvas} role="img" aria-label="Aggregated bid and ask depth with reference price. Time in UTC."
    className="block h-[clamp(280px,42vw,520px)] w-full"
    onPointerMove={event => {
      const rect = event.currentTarget.getBoundingClientRect()
      const area = plot(rect.width, rect.height)
      const x = (event.clientX - rect.left - area.left) / area.width
      const y = (event.clientY - rect.top - area.top) / area.height
      if (x < 0 || x >= 1 || y < 0 || y >= 1) return
      const range = priceRange(raster.data)
      const price = range && range[1] - y * (range[1] - range[0])
      onInspect({ column: Math.floor(x * raster.data.columns), bucket: price == null ? undefined : Math.floor(price / bucket) })
    }} />
}
