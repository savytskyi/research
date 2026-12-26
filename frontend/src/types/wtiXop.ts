/** /api/pricing/wti-xop (pricing/wti_xop.py). Returns are percent; relative performance is percentage points. */
export type WtiXopKey = '1W' | '1M' | '3M' | '6M' | '1Y'

export type WtiXopRoll = { date: string; from: string | null; to: string | null }

export type WtiXopSide = {
  reason?: string
  start?: string
  end?: string
  return_pct?: number
  sessions?: number
  // WTI only
  contract_start?: string | null
  contract_end?: string | null
  rolls?: WtiXopRoll[]
  cl1_start?: number | null
  cl1_end?: number | null
  unadjusted_return_pct?: number | null
}

export type WtiXopPoint = { date: string; wti: number | null; xop: number | null }

export type WtiXopPeriod = {
  key: WtiXopKey
  anchor: string
  end: string
  wti: WtiXopSide
  xop: WtiXopSide
  relative_pp: number | null
  reading: string | null
  points: WtiXopPoint[]
}

export type WtiXopSeriesMeta = {
  label: string
  basis: string
  source: string
  fetched_at: string | null
  last_session: string | null
}

export type WtiXop = {
  generated_at: string
  available: boolean
  reason?: string
  end: string | null
  wti: WtiXopSeriesMeta & { latest: { date: string; contract: string | null; price: number | null; cl1: number | null } | null }
  xop: WtiXopSeriesMeta & {
    latest: { date: string; close: number } | null
    collection: { status: string | null; checked_at: string | null; last_ok_at: string | null; error: string | null }
  }
  periods: WtiXopPeriod[]
}
