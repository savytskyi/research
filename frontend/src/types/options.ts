import type { VolatilityCompass } from './optionsCompass'
export type VolatilityQuality = 'good' | 'degraded' | 'invalid'

export type VolatilityContract = {
  contract: string
  conId: number
  rank: number
  expiry: string | null
  optionClass: string
  optionExpiry: string
  expiresAt: string
  timestamp: string
  dte: number | null
  futurePrice: number | null
  futureBid: number | null
  futureAsk: number | null
  futurePriceSource: string | null
  impliedVolatility: number | null
  atmVolatility: number | null
  variance: number | null
  forwardVolatility: number | null
  forwardVariance: number | null
  forwardFrom: string | null
  forwardStatus: string | null
  forwardQuality: VolatilityQuality | null
  k0: number | null
  strikesUsed: number
  strikesQuoted: number
  strikesRetrieved: number
  strikesListed: number | null
  putShare: number | null
  callShare: number | null
  rate: number | null
  rateSource: string | null
  quality: VolatilityQuality
  flags: string[]
  /** Trading metrics (schema 2); absent in older generations. */
  realized?: Record<string, RealizedVolatility>
  ivRvSpread?: number | null
  ivRvRatio?: number | null
  skew?: VolatilitySkew
}

/** A value exists only when status is "ok"; otherwise status says why (insufficient_history, gap, stale, …). */
export type RealizedVolatility = {
  value: number | null; status: string; window: number; observations: number; required: number
  start: string | null; end: string | null; expected?: string
  /** Settlements in the window filled from verified IBKR daily bars. */
  backfilled?: number
}

export type VolatilitySkew = {
  status: string; putStatus?: string | null; callStatus?: string | null
  putIv: number | null; callIv: number | null; atmIv: number | null; riskReversal: number | null; butterfly: number | null
  /** Grade of the contract's IV point: skew from a degraded curve is shown but flagged. */
  quality?: string | null
  targetDelta?: number; brackets?: { put: [number, number, number][] | null; call: [number, number, number][] | null }
}

export type IvRankWindow = {
  id: string; label: string; days: number | null; status: string; observations: number; required: number
  start: string | null; end: string; current: number | null; rank: number | null; percentile: number | null; min: number | null; max: number | null
}

export type ConstantMaturityIv = { days: number; value: number | null; status: string; legs: number[]; flags: string[] }

export type VolatilityDailyRow = {
  tradingDate: string; timestamp: string; runId: number; contract: string | null
  atmIv: number | null; vixStyleIv: number | null; rv: number | null; rvStatus: string; ivRvSpread: number | null
  atmIv30d: number | null; vixStyle30d: number | null; riskReversal: number | null; butterfly: number | null; ovx: number | null
}

export type VolatilityOverview = {
  contract: string; conId: number; optionExpiry: string; dte: number; quality: VolatilityQuality
  atmIv: number | null; vixStyleIv: number | null; rvReference: number
  realized: Record<string, RealizedVolatility>; ivRvSpread: number | null; ivRvRatio: number | null; skew: VolatilitySkew
}

export type VolOfVol = {
  series: string;
  window: number;
  value: number | null;
  points: number | null;
  status: string;
  observations: number;
  required: number;
  start: string | null;
  end: string | null
}

export type VolatilityMetrics = {
  methodVersion: string;
  skewMethodVersion?: string;
  status: 'ok' | 'no_data';
  tradingDate?: string;
  focusRule?: string
  overview?: VolatilityOverview | null
  constantMaturity?: { days: number; atmIv: ConstantMaturityIv; vixStyleIv: ConstantMaturityIv }
  ivRank?: { series: string; windows: IvRankWindow[] }
  volOfVol?: VolOfVol & { vixStyle?: VolOfVol }
  settlements?: {
    product: string; contracts: number; latestDate: string | null
    /** Sessions filled from verified IBKR daily bars (RV only; canonical settlements always win). */
    backfilledSessions?: number
    backfill?: { attemptedAt: string; status: string; basis: string | null; written: number
      verification: { basis: string; status: string; overlap: number; maxDifference: number | null } | null } | null
  }
  /** External benchmark (USO options). `ranks` are OVX's own rank/percentile, never a substitute for ours. */
  ovx: {
    status: 'available' | 'unavailable' | 'disabled';
    detail?: string;
    date?: string;
    value?: number;
    series?: string;
    source?: string;
    ranks?: IvRankWindow[]
  }
  conventions?: Record<string, string>
  daily: VolatilityDailyRow[]
  /** IV rank × 25-delta risk-reversal percentile quadrant (options/volatility/compass.py). */
  compass?: VolatilityCompass
}

export type VolatilityCurveResponse = {
  status: 'available'
  id: string
  name: string
  underlying: string
  methodVersion: string
  generatedAt: string
  freshness: 'current' | 'stale' | 'none'
  freshnessRule: string
  ageMinutes: number | null
  /** Collection schedule: the newest window that has ended and the next window a calculation is expected in. */
  lastDueWindow: { name: string; start: string; end: string } | null
  nextExpected: { name: string; start: string; end: string } | null
  lastCollectionAt: string | null
  lastObservationAt: string | null
  lastFailure: { at: string; error: string | null } | null
  historyPoints: number
  lastAttempt: { runId: number; status: string; calculatedAt: string; error: string | null } | null
  latest: {
    runId: number;
    snapshotRunId: number;
    timestamp: string;
    tradingDate: string;
    calculatedAt: string;
    status: string;
    contracts: VolatilityContract[]
  } | null
  metrics?: VolatilityMetrics
} | { status: 'unavailable'; detail: string }

export type VolatilityHistoryContract = Pick<VolatilityContract, 'contract' | 'rank' | 'dte' | 'futurePrice' | 'impliedVolatility' | 'atmVolatility' | 'forwardVolatility' | 'forwardFrom' | 'quality'>

export type VolatilityHistoryRun = {
  runId: number;
  timestamp: string;
  tradingDate: string;
  granularity: 'intraday' | 'daily';
  contracts: VolatilityHistoryContract[]
}

export type VolatilityHistoryResponse = { status: 'available' | 'unavailable'; detail?: string; history: VolatilityHistoryRun[] }
