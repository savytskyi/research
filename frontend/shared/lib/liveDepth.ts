export type LiveDepthPoint = {
  time_ms: number
  normalized_ofi: number | null
  realized_volatility_bps: number | null
  trades_per_second: number | null
  volume_per_second: number | null
  buy_volume: number | null
  sell_volume: number | null
  active_walls: number | null
  oldest_wall_seconds: number | null
  withdrawals: number | null
  reappearances: number | null
}

export type LiveDepthReading = LiveDepthPoint & {
  book_observed_seconds?: number
  book_longest_gap_seconds?: number
  book_window_complete?: boolean
  trade_window_complete?: boolean
  wall_changes: {
    time_ms: number; side: 'bid' | 'ask'; price: number; previous_size: number; size: number
    kind: 'withdrawal' | 'reappearance'
  }[]
  walls: { side: 'bid' | 'ask'; price: number; size: number; age_seconds: number }[]
}

export const LIVE_DEPTH_HISTORY_MS = 300_000
