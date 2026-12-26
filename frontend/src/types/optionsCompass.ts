// metrics.compass in /api/options/volatility (options/volatility/compass.py).
// IVs are annualized percent; RR and changes are vol points; ranks/percentiles are 0..100.

export type CompassQuadrant = 'top_left' | 'top_right' | 'bottom_left' | 'bottom_right'

/** [futures contract, option expiry YYYYMMDD, DTE, total-variance weight] */
export type CompassLegCompact = [string, string, number, number]
export type CompassLeg = {
  contract: string;
  optionExpiry: string;
  optionClass: string;
  dte: number;
  weight: number;
  futurePrice: number | null;
  quality: string
}

export type CompassSeriesRow = {
  date: string; runId: number; timestamp: string
  atmIv: number | null; atmStatus: string; putIv: number | null; callIv: number | null
  rr: number | null; rrStatus: string; quality: 'good' | 'degraded' | null; flags: string[]
  atmLegs: CompassLegCompact[]; rrLegs: CompassLegCompact[]
}

export type CompassRank = {
  id: string; label: string; status: string; rank: number | null; percentile: number | null; min: number | null; max: number | null
  current: number | null; observations: number; required: number; windowStart: string | null; start: string | null; end: string
  sessions: number | null; sessionsSpanned: number; coverage: number | null; provisional: boolean
  /** Maturity of this rank (compass.TIERS); absent in payloads published before the tier was added. */
  tier?: CompassRankTier
}
export type CompassRankTier = 'unavailable' | 'insufficient' | 'provisional' | 'all_history' | 'standard' | 'extended'

export type CompassAxes = {
  ivRank: number | null;
  ivPercentile: number | null;
  rrPercentile: number | null;
  rrRank: number | null;
  quadrant: CompassQuadrant | null
}
export type CompassTrailPoint = CompassAxes & { date: string }
export type CompassWindow = { id: string; label: string; iv: CompassRank; rr: CompassRank; current: CompassAxes }
export type CompassChange = { sessions: number; base: string; value: number | null; baseValue?: number; status: string }

export type CompassTenor = {
  days: number; minDte: number; maxFlatDays: number
  latest: (Omit<CompassSeriesRow, 'atmLegs' | 'rrLegs'> & { atmLegs: CompassLeg[]; rrLegs: CompassLeg[] }) | null
  windows: CompassWindow[]
  trails: Record<string, CompassTrailPoint[]>
  changes: { atmIv: CompassChange[]; rr: CompassChange[] } | null
  history: { observations: number; ivObservations: number; rrObservations: number; start: string | null; end: string | null }
  series: CompassSeriesRow[]
}

export type CompassWindowSpec = {
  id: string;
  label: string;
  sessions: number | null;
  min_observations: number;
  provisional_below?: number;
  tier?: CompassRankTier
}

export type VolatilityCompass = {
  methodVersion: string; status: 'ok' | 'no_data'
  tradingDate: string | null; timestamp: string | null; runId: number | null; snapshotRunId: number | null
  defaultTenor: number; defaultWindow: string; midline: number; trailSessions: number[]
  windows: CompassWindowSpec[]; quadrants: Record<CompassQuadrant, string>
  instruments: { symbol: string; label: string }[]
  sampling: string; conventions: Record<string, string>
  tenors: CompassTenor[]
}
