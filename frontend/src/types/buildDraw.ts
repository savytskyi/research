// /api/inventory-intel/build_draw (inventory_intel/build_draw.py). Every number is computed in Python.

export type BuildDrawSource = 'EIA' | 'Eurostat' | 'JODI'
export type BuildDrawFrequency = 'weekly' | 'monthly'
export type GeographyGroup = 'region' | 'us_region' | 'aggregate' | 'country'

export type BuildDrawDescriptor = {
  id: string
  source: BuildDrawSource
  geography: string
  geography_label: string
  geography_group: GeographyGroup
  within: string | null
  product: string
  frequency: BuildDrawFrequency
  unit: 'mb' | 'kt'
  unit_label: string
  label: string
  scope: string
  source_url: string | null
  freshness: string
  first: string | null
  last: string | null
  observations: number
}

export type BuildDrawIndex = {
  datasets: BuildDrawDescriptor[]
  products: Array<{ id: string; label: string; definition: string }>
  geographies: Array<{ id: string; label: string; group: GeographyGroup; within?: string }>
  windows: string[]
  default_window: string
  gaps: Array<{ scope: string; reason: string }>
  jodi_unlisted: Array<{ country: string | null; name: string; product: string; reason: string }>
  rules: {
    min_year_share: number;
    band_percentiles: [number, number];
    band_min_years: number;
    percentile_min_years: number;
    pattern_window: number;
    pattern_share: number
  }
  as_of: string
}

export type SlotStats = { mean: Array<number | null>; lo: Array<number | null>; hi: Array<number | null>; n: number[] }

export type BuildDrawWindow = {
  key: string
  size: number
  first: number
  last: number
  years_used: number[]
  years_missing: number[]
  min_years: number
  available: boolean
  reason: string | null
  change?: SlotStats
  level?: SlotStats
  ytd?: { mean: Array<number | null>; n: number[] }
  deviation?: Array<number | null>
  ytd_deviation?: Array<number | null>
}

export type BuildDrawYear = {
  year: number
  level: Array<number | null>
  change: Array<number | null>
  ytd: Array<number | null>
  coverage: number
  periods: number
}

export type LatestWindow = {
  available: boolean
  reason?: string | null
  mean?: number | null
  n?: number
  mean_reason?: string | null
  difference?: number | null
  percentile?: number | null
  percentile_reason?: string | null
  ytd_mean?: number | null
  ytd_difference?: number | null
}

export type PatternMonth = {
  month: number
  label: string
  mean: number | null
  median: number | null
  build_share: number | null
  n: number
  current: number | null
  class: 'build' | 'draw' | 'mixed' | null
}

export type MonthRange = { start: number; end: number; months: number }

export type CellStatus = 'complete' | 'provisional' | null
export type Extreme = { year: number; value: number } | null
/** One entry per column: weeks 1-53 (or months 1-12), then the year total. */
export type ColumnStats = {
  mean: Array<number | null>; median: Array<number | null>; build_share: Array<number | null>; draw_share: Array<number | null>
  largest_build: Extreme[]; largest_draw: Extreme[]; n: number[]
}
export type MonthRow = {
  year: number;
  values: Array<number | null>;
  weeks: Array<number | null>;
  status: CellStatus[];
  total: number | null;
  total_status: CellStatus
}
export type HeatTable = {
  months: MonthRow[]
  stats: { weekly: Record<string, ColumnStats>; monthly: Record<string, ColumnStats> }
  deviation: { weekly: Record<string, Array<number | null>>; monthly: Record<string, Array<number | null>> }
  month_basis: string
}

export type BuildDrawDataset = BuildDrawDescriptor & {
  notes: string[]
  change_unit: string
  slots: number
  current_year: number
  slot_dates: string[]
  years: BuildDrawYear[]
  windows: BuildDrawWindow[]
  latest: {
    period: string
    slot: number
    level: number
    change: number | null
    ytd: number | null
    change_reason: string | null
    windows: Record<string, LatestWindow>
  }
  pattern: {
    available: boolean
    declared: boolean
    reason: string | null
    window?: string
    years?: number[]
    unit_basis?: string
    share?: number
    months: PatternMonth[]
    builds: MonthRange[]
    draws: MonthRange[]
  }
  table: HeatTable
  gaps: { count: number; recent: string[]; in_windows: number }
  freshness: { age_days: number; stale_after_days: number; stale: boolean }
  band_percentiles: [number, number]
  default_window: string
  as_of: string
}
