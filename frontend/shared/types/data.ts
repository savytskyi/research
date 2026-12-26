import type { ReleaseScheduleId } from '../lib/releaseSchedule'

export type Frequency = 'hourly' | 'daily' | 'weekly' | 'monthly'

export type SeriesMeta = {
  id: string
  source: string
  sourceShort?: string
  sourceCode?: string
  nativeDescription?: string
  name?: string
  marketName?: string
  frequency: Frequency
  unit: string
  contractUnit?: string | null
  availableDate?: string | null
  reportFirstSeenDate?: string | null
  releaseDate?: string | null
  estimatedReleaseDate?: string | null
  availabilityQuality?: string | null
  licenseNote?: string
  releaseSchedule?: ReleaseScheduleId | null
  checkedAt?: string | null
  status?: string
  detail?: string | null
  selectedCountry?: string | null
  minimumCoverage?: number
  minimumVolumeCoverage?: number
  formula?: string
  generatedAt?: string | null
  failedCollectionSteps?: string[] | null
  inputs?: ModelInput[] | null
  /** Model column -> its source's month-complete flag column. */
  completeness?: Record<string, string> | null
}

export type ModelInput = {
  dataset: string
  latest_observation: string | null
  release_state: 'current' | 'awaiting' | 'overdue' | null
  collector_failed_this_run: boolean
}

export type TimePoint = {
  date: string
  value?: number | null
  [key: string]: string | number | boolean | null | [number, number] | undefined
}

export type SeriesResponse<T extends TimePoint = TimePoint> = {
  meta: SeriesMeta
  points: T[]
}

export type CotPoint = TimePoint & {
  scheduledReleaseAt?: string
  releaseDate?: string | null
  estimatedReleaseDate?: string | null
  managedNetReportChange?: number | null
  openInterest: number | null
  producerLong: number | null
  producerShort: number | null
  producerNet: number | null
  swapLong: number | null
  swapShort: number | null
  swapNet: number | null
  managedLong: number | null
  managedShort: number | null
  managedNet: number | null
  managedNetPctOi: number | null
  /** Older normalized files can omit the change column. Null marks a published unavailable change. */
  managedNetChange?: number | null
  managedNetZ3y: number | null
  /** Collected since the four-category positioning panel; null in a derived file written before it. */
  otherLong?: number | null
  otherShort?: number | null
  otherNet?: number | null
  swapSpread?: number | null
  managedSpread?: number | null
  otherSpread?: number | null
  nonreportableLong?: number | null
  nonreportableShort?: number | null
}

export type JodiPoint = TimePoint & {
  period: string
  rawGlobalValue: number
  gatedValue: number | null
  reportingCount: number
  referenceCount: number
  coverageRatio: number | null
  /** Typical volume of this month's reporters / that of the 12-month reference set. */
  volumeCoverageRatio: number | null
  complete: boolean
  /** Last known typical volume of countries silent for over 12 months: not in the sum. */
  nonreportingVolume: number
  /** Comma-separated ISO2 codes (largest first); empty when none. */
  nonreportingCountries: string
  commonCountryChange: number | null
  commonCountryCount: number
  assessmentCode1Share: number | null
  unassessedShare: number | null
}

export type RigPoint = TimePoint & {
  total: number | null
  oil: number | null
  gas: number | null
  misc: number | null
  residual: number | null
  releaseDate: string | null
  availableDate: string | null
  downloadedAt: string | null
}

export type CountryOption = { code: string; name: string }

export type JodiResponse = SeriesResponse<JodiPoint> & {
  countries: CountryOption[]
}

export type CotInstrument = {
  id: string
  source: 'CFTC' | 'ICE'
  code: string
  name: string
  latestDate: string
}

/** Descriptive movement only. Bullish/bearish market-state labels come from the oil-market assessment. */
export type SeriesDescription = {
  movement: 'rising' | 'falling' | 'unchanged' | 'unavailable'
  extreme: 'none' | 'high' | 'very_high'
  reasons: string[]
}

export type InventoryMetrics = {
  date: string
  current: number
  wow_change: number | null
  wow_pct: number | null
  change_4w_pct: number | null
  yoy_pct: number | null
  historical_percentile: number | null
  percentile_5y: number | null
  percentile_10y: number | null
  zscore: number | null
  seasonal_average: number | null
  seasonal_deviation: number | null
  seasonal_deviation_pct: number | null
  seasonal_years: number
  observations: number
  earliest: string
}

export type ChinaProductsResponse = SeriesResponse & {
  status: string
  checkedAt: string | null
  metrics: ({ gasoline: InventoryMetrics | null; diesel: InventoryMetrics | null;
    combined: InventoryMetrics | null; interpretation: string }) | null
}

export type TradeMetrics = {
  date: string; current: number; previous: number | null; mom_pct: number | null;
  yoy_pct: number | null; change_3m: number | null; change_3m_pct: number | null;
  average_3m: number | null; average_6m: number | null; average_12m: number | null;
  historical_percentile: number | null; seasonal_percentile: number | null;
  seasonal_average: number | null; zscore: number | null; observations: number; earliest: string; missing_months: string[];
}
export type TradeObservation = {
  period: string; series: string; product: string; direction: string;
  value: number | null; source_url: string; original_value: string; original_unit: string;
  original_ytd_value?: string; previous_ytd_tonnes?: string;
  previous_ytd_source_url?: string; import_source_url?: string;
  import_value?: string; export_value?: string; available_date?: string;
  derivation: string; published_at: string; official_commodity: string;
}
export type ChinaTradeResponse = SeriesResponse & {
  status: string; checkedAt: string | null; errors: string[];
  metrics: Record<string, TradeMetrics> | null;
  inventories: ChinaProductsResponse;
  observations: TradeObservation[];
  netObservations: TradeObservation[];
}
