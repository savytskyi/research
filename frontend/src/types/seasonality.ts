// /api/pricing/seasonality (pricing/seasonality.py). Returns are percentages; null is "no value" (never zero-filled).
export type WindowKey = '5Y' | '10Y' | '15Y' | '30Y' | 'ALL'
export type CellStatus = 'complete' | 'provisional' | 'missing'

export type MonthCell = {
  year: number
  month: number
  status: CellStatus
  value: number | null
  reason?: string
  start?: string
  end?: string
  sessions?: number
  start_contract?: string | null
  start_price?: number | null
  end_contract?: string | null
  end_price?: number | null
  start_adjusted?: number | null
  end_adjusted?: number | null
  source?: Array<'eia' | 'ibkr'>
  rolls?: Array<{ date: string; from: string; to: string }>
  front_nonpositive?: Array<{ date: string; price: number }>
  end_note?: string
}

export type YearCell = {
  year: number
  status: CellStatus
  value: number | null
  reason?: string
  through?: string
  start?: string
  end?: string
  start_price?: number | null
  end_price?: number | null
  start_contract?: string | null
  end_contract?: string | null
}

export type YearRow = {
  year: number
  months: Array<MonthCell | null>
  annual: YearCell
  path: Array<number | null> | null
  path_complete: boolean
  path_reason: string | null
}

export type Stat = {
  n: number
  mean: number | null
  median: number | null
  positive_pct: number | null
  negative_pct: number | null
  best: { year: number; value: number } | null
  worst: { year: number; value: number } | null
  missing_years: number[]
}
export type MonthStat = Stat & { month: number }
export type RankedMonth = { month: number; mean: number; median: number; positive_pct: number; negative_pct: number; n: number }

export type WindowStats = {
  months: MonthStat[]
  annual: Stat
  ranking: { strongest: RankedMonth; weakest: RankedMonth; most_positive: RankedMonth; most_negative: RankedMonth } | null
  path: {
    years: number[]
    excluded: Array<{ year: number; reason: string | null }>
    n: number
    mean: number[] | null
    p25: number[] | null
    p75: number[] | null
  }
}

export type SeasonalWindow = {
  key: WindowKey
  label: string
  size: number | null
  available: boolean
  reason?: string
  first?: number
  last?: number
  years?: number
} & Partial<WindowStats>

export type SeasonalityComparison = {
  exclude: number
  windows: Array<{ key: WindowKey; applies: boolean; first?: number; last?: number } & Partial<WindowStats>>
}

export type Seasonality = {
  generated_at: string
  today: string
  today_slot: string
  current_year: number
  current_month: number
  data_through: string
  first_year: number
  slots: string[]
  windows: SeasonalWindow[]
  rows: YearRow[]
  series: {
    label: string
    roll_days: number
    segments: Array<{ source: 'eia' | 'ibkr'; label: string; first?: string; last?: string; sessions?: number }>
    gaps: Array<{ start: string; end: string; sessions: number; reason: string }>
    latest: { date: string; contract: string | null; price: number | null; front: number | null }
    held_min: { price: number; date: string } | null
    front_nonpositive: Array<{ date: string; front: number; held: string | null; held_price: number | null }>
    calendar_check: {
      spread_rule?: { checked: number; matched: number; rate: number | null }
      spread_shifted_earlier?: { checked: number; matched: number; rate: number | null }
      spread_shifted_later?: { checked: number; matched: number; rate: number | null }
    }
    fetched_at: string | null
  }
}
