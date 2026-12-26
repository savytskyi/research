import { LIVE_DEPTH_HISTORY_MS, type LiveDepthPoint, type LiveDepthReading } from '../../shared/lib/liveDepth.ts'

// The worker sends one current reading per listing. Retain the chart points here so
// its stdout and live-poll response for each listing stay independent of watchlist size.
export class LiveDepthHistory {
  private series = new Map<string, LiveDepthPoint[]>()

  record(flow: Record<string, { diagnostics?: LiveDepthReading | null }>) {
    for (const id of this.series.keys()) {
      if (!flow[id]?.diagnostics) this.series.delete(id)
    }
    for (const [id, { diagnostics }] of Object.entries(flow)) {
      if (!diagnostics) continue
      const { walls: _walls, wall_changes: _changes, ...point } = diagnostics
      let points = this.series.get(id)
      if (!points || point.time_ms < (points.at(-1)?.time_ms ?? 0)) {
        points = []
        this.series.set(id, points)
      }
      if (points.at(-1)?.time_ms === point.time_ms) points.pop()
      points.push(point)
      const cutoff = point.time_ms - LIVE_DEPTH_HISTORY_MS
      while (points[0].time_ms < cutoff) points.shift()
    }
  }

  get(id: string) {
    return this.series.get(id) ?? []
  }

  clear() {
    this.series.clear()
  }
}
