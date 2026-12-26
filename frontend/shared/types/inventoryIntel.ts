/** Inventory Intelligence (inventory_intel/api.py via server/inventoryIntel.ts). */
import type { EngineMethodology } from './intelligence.ts'

export type BalanceDirection = 'tightening' | 'loosening' | 'neutral' | 'unknown'
export type TightnessOutcome = 'tightening' | 'loosening' | 'mixed' | 'neutral' | 'unknown'
export type MetricGroup = 'crude' | 'products' | 'strategic' | 'oecd' | 'cover'

type Unavailable = { available: false; reason?: string; years_found?: number }

export type SeasonalLevel = { available: true; years: number; periods: string[]; values: number[]; average: number; minimum: number; maximum: number
  std: number | null; deviation: number; deviation_pct: number | null; z: number | null } | (Unavailable & { years?: number })
export type SeasonalChange = { available: boolean; years?: number; periods?: number; norm?: number | null; norm_reason?: string; deviation?: number
  sample_n?: number; sample_mean?: number; sample_std?: number | null; z?: number | null; z_reason?: string; reason?: string }

export type Freshness = { status: 'current' | 'awaiting_release' | 'stale' | 'unavailable'; age_days?: number; next_period?: string
  next_release?: string; limit_days?: number; rule?: string }

export type MetricClassification = {
  change: 'draw' | 'build' | 'unchanged' | 'unknown'; change_z?: number | null; unusual?: boolean; extreme?: boolean; counter_seasonal?: boolean
  level_percentile: number | null; level: 'low_for_season' | 'high_for_season' | 'normal_for_season' | 'unknown'
  trend_z: number | null; trend: 'rising' | 'falling' | 'flat' | 'unknown'
}

type MetricBase = { id: string; label: string; group: MetricGroup; scope: string; why: string; link: string | null }

export type InventoryMetric = (MetricBase & { available: false; reason: string | null }) | (MetricBase & {
  available: true
  source: string;
  source_series_id: string;
  series_key: string;
  title: string;
  unit: string;
  frequency: 'weekly' | 'monthly'
  source_url: string | null
  vintage: {
    basis: string;
    later_vintage?: number;
    excluded?: number;
    publisher_editions?: number;
    available?: number;
    newest_release?: string;
    newest_released?: string;
    releases_used?: number;
    excluded_releases?: string[];
    note?: string
  }
  breaks: Array<{ period: string; reason: string }>
  history_start: string | null;
  excluded_before: string | null;
  window: number
  latest: { period: string; value: number; released_at: string | null }
  previous: { period: string; value: number } | null;
  previous_reason: string | null
  change: number | null;
  pct_change: number | null
  seasonal_level: SeasonalLevel
  range5: {
    available: true;
    years: number;
    minimum: number;
    maximum: number;
    position: number | null;
    below_range: boolean;
    above_range: boolean
  } | Unavailable
  percentile: { available: true; n: number; percentile: number; basis: string } | (Unavailable & { n?: number })
  seasonal_change: SeasonalChange
  trend: SeasonalChange & { change: number | null; direction: MetricClassification['trend'] }
  freshness: Freshness
  recent: Array<{ period: string; value: number; change: number | null }>
  classification: MetricClassification
})
export type AvailableMetric = Extract<InventoryMetric, { available: true }>

export type SurpriseRow = {
  period: string; released_at: string | null; level: number; actual: number; first_release: number | null; revised_since_release: boolean
  previous_change: number | null; change_vs_previous: number | null
  consensus: { value: number; source: string | null; quality: string | null; entered_at: string | null; surprise: number } | null
  consensus_reason: string | null
  model: { kind: 'seasonal_naive'; label: string; value: number | null; deviation: number | null; z: number | null; reason: string | null }
  basis: 'consensus' | 'model' | 'previous'
}
export type SurpriseTable = { metric: string; label: string; units: string; wpsr_metric: string; consensus_recorded: number; rows: SurpriseRow[] }

export type InterpretationNote = { kind: string; severity: 'high' | 'medium' | 'low'; text: string; metrics: string[]; detail: Record<string, unknown> | null }

export type TightnessSignal = { id: string; metric: string; kind?: 'level' | 'trend' | 'week'; label: string; direction: BalanceDirection
  weight: number; explanation: string; period?: string; link?: string | null }
export type Tightness = { outcome: TightnessOutcome; explanation: string; weights: { tightening: number; loosening: number }
  counts: Record<BalanceDirection, number>; signals: TightnessSignal[]; caveat: string; rule: string }

export type FlowSummary = { id: string; label: string; available: boolean; reason?: string; effect?: string; link?: string | null; unit?: string
  source_series_id?: string; source_url?: string | null; title?: string; period?: string; value?: number; change?: number | null
  avg4?: number | null; seasonal_avg4?: number | null; avg4_vs_season?: number | null; seasonal_average?: number | null
  percentile?: number | null; percentile_basis?: string | null; derived?: boolean; freshness?: Freshness }

export type CrudeBalanceRow = { period: string; actual: number; implied: number; residual: number; commercial_change: number | null
  spr_change: number | null; production: number; imports: number; exports: number; crude_inputs: number }
export type CrudeBalance = { available: false; reason: string } | { available: true; unit: string; latest: CrudeBalanceRow; recent: CrudeBalanceRow[]
  residual_mean_52w: number | null; residual_std_52w: number | null; residual_z: number | null; formula: string; note: string }

export type InventoryOverview = {
  generated_at: string; as_of: string; point_in_time: boolean; provenance?: string; window: number; windows: number[]
  metrics: InventoryMetric[]
  unavailable: Array<{ id: string; label: string; reason: string }>
  surprises: SurpriseTable[]
  interpretation: InterpretationNote[]
  tightness: Tightness
  flows: FlowSummary[]
  crude_balance: CrudeBalance
  quality: string[]
}

export type SeasonalRow = { slot: string; label: string; week: number; current: number | null; current_period: string | null
  previous_year: number | null; n: number; mean?: number; min?: number; max?: number; p10?: number; p25?: number; p50?: number; p75?: number; p90?: number }
export type SeasonalChart = {
  metric: string; label: string; scope: string; unit: string; frequency: 'weekly' | 'monthly'; year: number; window: number; windows: number[]
  years: number[]; years_available: number[]; quantiles: boolean; slots_without_full_history: number; excluded_before: string | null
  history_start: string; latest: string; alignment: string; bands: string; source_url: string | null; series_key: string; vintage?: Extract<InventoryMetric, { available: true }>['vintage']; rows: SeasonalRow[]
}

/** `signals` endpoint: the compact form Market Pulse consumes. */
export type InventorySignals = {
  as_of: string; latest_weekly_period: string | null; outcome: TightnessOutcome; explanation: string
  weights: Tightness['weights']; counts: Tightness['counts']; caveat: string; link: string
  signals: TightnessSignal[]; notes: InterpretationNote[]
  metrics: Array<{ id: string; label: string; period: string; change: number | null; unit: string; classification: MetricClassification; freshness: string }>
  /** How the tightness reading is built and calibrated (editorial weights). */
  methodology?: EngineMethodology
}

/** `jodi_basket`: fixed-country JODI closing-stock basket for Market Pulse (energy/inventories.py jodi_basket). */
export type JodiBasketProduct = 'crude' | 'products' | 'combined'
export type JodiBasket = {
  product: JodiBasketProduct; label: string; codes: string[]; window: number; windows: number[]; flow: string; unit: 'million bbl'
  products: Array<{ id: JodiBasketProduct; label: string }>
  available: boolean; warnings: string[]; scope: string; source_url: string
  /** Candidate end months (newest first) with the number of countries complete from their start to that end. */
  candidates: Array<{ end: string; start: string; countries: number }>
  default_end?: string | null; start?: string; end?: string
  countries: Array<{ country: string; name: string; latest?: number }>
  excluded: Array<{ country: string; name: string; reason: string; missing_months?: number; first_missing?: string; last_missing?: string }>
  totals: Array<{ period: string; value: number }>
  /** All countries reporting the end month (a varying set, for context only) and the basket's share of it. */
  end_reporting?: { countries: number; value: number; basket_share: number | null }
  year?: number; years?: number[]; quantiles?: boolean
  level: { rows: SeasonalRow[]; slots_without_full_history: number } | null
  change: { rows: SeasonalRow[]; slots_without_full_history: number } | null
  latest: { period: string; value: number; change: number; seasonal_average: number | null; deviation: number | null
    minimum: number | null; maximum: number | null; change_norm: number | null; change_deviation: number | null } | null
  /** Point-in-time baskets from captured releases (jodi/vintages.py); default crude basket only, else null. */
  vintages?: JodiVintages | null
}

/**
 * The fixed-country crude basket as published in one captured set of JODI annual files. `available_at` is the first
 * instant the files were proven public (web-archive or local capture), `available` the first trading date after it;
 * the server timestamp and scheduled release are labels and were never used to place it.
 */
export type JodiVintagePoint = {
  id: string; status: 'verified'; available_at: string; available: string
  evidence: 'web_archive' | 'local_capture'
  /** Older annual files accepted on a server timestamp at least a release cycle old, later captured unchanged. */
  server_dated_files: number[]
  release: { id: string; scheduled: string; time: string | null; timezone: string | null; calendar_status: string
    server_date: string; days_before_scheduled: number } | null
  server_last_modified: string | null
  /** Basket end (reference) month and its month-on-month change, million bbl, from this vintage only. */
  period: string; change: number; value: number; previous: number; start: string
  countries: string[]
  end_reporting?: { countries: number; value: number; basket_share: number | null }
  warnings: string[]
  revisions: { added: number; revised: number; withdrawn: number
    largest: Array<{ country: string; period: string; previous: number; value: number }> } | null
}

export type JodiVintages = {
  available: boolean; reason?: string; built_at?: string; earliest_verified: string | null
  vintages: JodiVintagePoint[]
  /** Scheduled releases (official calendar) with no captured snapshot: contents unknown, never plotted. */
  unverified_releases: Array<{ id: string; scheduled: string; status: 'estimated_unverified'; reason: string }>
}

/** `us_detail`: US petroleum inventory seasonal charts on Market Pulse (inventory_intel/us_detail.py). Values in kb. */
export type UsDetailChart = {
  id: string;
  group: 'big_four' | 'seasonal' | 'total_petroleum' | 'middle_distillates' | 'regional';
  title: string;
  unit: 'kb' | 'kt';
  formula: string;
  note: string | null;
  includes_spr: boolean
  components: Array<{ key: string; series_id: string; label: string; sign: 1 | -1 }>
  available: boolean;
  reason?: string
  years?: number[];
  missing_years?: number[]
  /** The latest year's week endings (plus edge slots for older 53rd weeks). values/periods are keyed by year; a year
   * without an aligned week is absent. average: five-year mean of the aligned week, null without all five years. */
  rows?: Array<{
    slot: string;
    week: number;
    label: string;
    edge: boolean;
    values: Record<string, number>;
    periods: Record<string, string>;
    average: number | null
    /** Five-year range (min and max of the same aligned weeks as the average); absent or null without all five. */
    average_min?: number | null;
    average_max?: number | null
  }>
  /** Observations since the first line year that match no slot of their own year (never moved to another week). */
  unplaced?: string[]
  average_years?: number[];
  average_weeks_unavailable?: number
  /** Fixed reference window for average, range, deviation and percentile (the five calendar years before the latest
   * week). Independent of which historical lines the page draws. */
  reference?: { years: number[]; percentile_basis: string | null; neighbour_weeks: number }
  history_start?: string;
  missing_weeks?: string[];
  breaks?: Array<{ period: string; reason: string }>
  latest?: { period: string; released_at: string | null; value: number; previous_period: string | null; change: number | null
    average: number | null; deviation: number | null; deviation_pct: number | null; average_reason: string | null
    percentile: number | null; percentile_basis: string | null; percentile_reason: string | null
    /** Calendar years of the percentile sample (the five completed years before the latest week's year). */
    percentile_years?: number[]; percentile_n?: number | null; percentile_min?: number | null; percentile_max?: number | null
    /** The aligned week ending a year earlier (nearest the same date, ± 3 days); null with a reason when absent. */
    year_ago_period?: string | null; year_ago_value?: number | null; year_change?: number | null; year_change_pct?: number | null
    year_change_reason?: string | null }
}
export type UsInventoryDetail = {
  as_of: string; point_in_time: boolean; first_year: number | null; average_years: number; charts: UsDetailChart[]
  sources: Array<{ key: string; series_id: string; label: string; includes_spr: boolean; title: string | null
    start: string | null; end: string | null; source_url: string | null }>
}

/** `regional_products`: US / Singapore / ARA weekly product inventories (inventory_intel/regional_products.py). A panel is
 * one native weekly series; its chart fields are the us_detail chart fields (group 'regional'), in the region's unit. */
export type RegionalProductPanel = UsDetailChart & {
  region: string; category: string; category_label: string; definition: string; series_id: string; sources: string[]
  unit_label: string; frequency: 'weekly'; source_url?: string | null
  /** Catalog source the series is read from (EIA, Mysteel). */
  catalog_source?: string
  /** Age of the latest week against the region's normal publication lag. */
  freshness?: { age_days: number | null; max_age_days: number | null; stale: boolean | null; stale_after?: string }
  /** Coverage warnings (no five-year range, stale, missing weeks); shown, never hidden. */
  warnings?: string[]
  seasonal?: {
    /** Five-year (reference window) min and max of the aligned week; null without all five years. */
    range_low: number | null; range_high: number | null; distance_to_low: number | null; distance_to_high: number | null
    range_position: 'below' | 'within' | 'above' | null
    /** 0 at the five-year low, 100 at the high; below 0 / above 100 outside the range. */
    range_position_pct: number | null
    /** The aligned week in each previous year, newest first; value null when that year has no aligned week. */
    same_week: Array<{ year: number; period: string | null; value: number | null; change: number | null; difference: number | null }>
    /** Rank of the latest week among the aligned week of every stored prior year since all_years_first. */
    all_years_percentile: number | null; all_years_n: number; all_years_first: number | null
  }
}
export type RegionalProductRegion = {
  id: string; name: string; status: 'collected' | 'not_collected'; frequency: 'weekly'; unit: 'kb' | 'kt'; unit_label: string; scope: string
  native_categories?: string[]; gap?: string
  /** What a reporting week means for this region (week ending Friday, survey date). */
  week_basis?: string; max_age_days?: number; overlaps?: string[]
  source: { publisher: string; product: string; url: string; release: string; licence: string; access: string }
  alternatives?: Array<{ name: string; frequency: string; note: string }>
  panels: RegionalProductPanel[]
}
export type RegionalComparisonCell = {
  region: string;
  status: 'available' | 'unavailable' | 'not_collected' | 'not_comparable' | 'not_reported';
  panel?: string;
  reason?: string
}
export type RegionalProducts = {
  as_of: string; point_in_time: boolean; average_years: number; same_week_years: number; units: Record<string, string>
  categories: Record<string, { label: string; definition: string; contains?: string[] }>
  regions: RegionalProductRegion[]
  comparison: Array<{ category: string; label: string; definition: string; cells: RegionalComparisonCell[] }>
  weekly_summary: RegionalWeeklySummary
  today: string
}

/** One collected region's latest week in the cross-region weekly summary, in its own unit and reporting week. */
export type RegionalSummaryMember = {
  region: string; name: string; panel: string; series_id: string; unit: 'kb' | 'kt'; week_basis?: string | null
  period: string; previous_period: string | null; released_at: string | null; level: number; change: number | null
  /** Change as % of the prior week's level: unit-free, so barrels and tonnes can sit on one axis without conversion. */
  change_pct: number | null; year_change: number | null; year_change_pct: number | null; year_ago_period: string | null
  percentile: number | null; percentile_reason: string | null; range_position: 'below' | 'within' | 'above' | null; range_position_pct: number | null
  stale: boolean | null; age_days: number | null; warnings: string[]
}
export type RegionalSummaryBasket = { available: false; reasons: string[] }
  | { available: true; unit: 'kb' | 'kt'; regions: string[]; level: number; change: number; label: string }
export type RegionalWeeklySummary = {
  /** Always a fixed basket of the collected hubs; never global inventories. */
  kind: 'tracked_hub_basket';
  note: string | null;
  week_tolerance_days: number
  collected: string[];
  not_collected: Array<{ region: string; name: string }>
  rows: Array<{
    category: string;
    label: string;
    members: RegionalSummaryMember[];
    missing: Array<{
      region: string;
      name: string;
      reason: string
    }>;
    basket: RegionalSummaryBasket
  }>
}

/** `wti_big_four`: WTI spot vs Big Four inventories scatter on Market Pulse (inventory_intel/wti_big_four.py). */
export type WtiBigFourPoint = {
  month: string; price_date: string; price: number; week_ending: string; released_at: string | null
  /** Billion barrels (stocks_kb / 1e6). */
  stocks: number; stocks_kb: number; lag_days: number
  /** Full-sample curve value: in-sample for monthly points (the fit used later months too). */
  model: number; residual: number
  /** Real-time (expanding-window) value: the fit on earlier months only; null before realtime_min_months. */
  rt_model?: number | null; rt_residual?: number | null; rt_residual_pct?: number | null
}
export type WtiBigFourPercentile = {
  /** Mid-rank of the latest residual % among the real-time residuals; null when withheld. */
  value: number | null; n: number; lag1_autocorrelation: number | null; effective_n: number | null
  min_effective_n?: number; meaningful: boolean; reason: string | null
}
export type WtiBigFourLatest = WtiBigFourPoint & {
  in_sample_range: boolean; residual_pct: number; percentile: WtiBigFourPercentile
  newer_week?: { week_ending: string; released_at: string | null; stocks: number }
}
export type WtiBigFourModel = {
  /** ln(price) = a + b × stocks (billion bbl), OLS on months with a positive price. */
  a: number; b: number; b_se: number; n: number; r2: number | null; r2_log: number | null; log_residual_sd: number
  pct_per_100mb: number; x_min: number; x_max: number
  outliers: Array<{ month: string; price: number; stocks: number; z: number }>
  excluded: Array<{ month: string; price: number; reason: string }>
}
export type WtiBigFourVariant = {
  id: string; title: string; formula: string; includes_spr: boolean; available: boolean; reason?: string
  model?: WtiBigFourModel; monthly?: WtiBigFourPoint[]
  latest?: WtiBigFourLatest | null
  realtime?: { min_months: number; n: number; start: string; end: string; b_min: number; b_max: number } | null
  curve?: Array<{ stocks: number; price: number }>
  start?: string | null; end?: string | null; lag_days?: { min: number; max: number } | null
  missing_weeks?: string[]; release_basis?: { recorded: number; rule: number }
}
export type WtiBigFour = {
  as_of: string; start_month: string; outlier_z: number; variants: WtiBigFourVariant[]
  /** The fit describes past co-movement; it is not a fair value, forecast or signal. */
  descriptive: boolean; realtime_min_months: number; percentile_min_effective_n: number
  price: { series_id: string; label: string; unit: string; start: string | null; end: string | null; sessions: number
    missing_sessions: number; non_positive: Array<{ date: string; price: number }>; source_url: string }
}

/** `china_balance` (inventory_intel/china_balance.py): GACC imports, NBS production and processing, JODI exports and the
 * implied stock change they leave. The residual is a model, not a reported inventory change. Flows in mb/d. */
export type ChinaBalanceFlow = 'imports' | 'production' | 'throughput' | 'exports'
export type ChinaBalanceInput = {
  period: string; kind: 'month' | 'jan_feb_combined'; value: number; unit: 'metric_tonnes' | 'barrels'
  native_value: number | null; native_unit: string | null; available_date: string | null; availability_quality: string
  source: 'GACC' | 'NBS' | 'JODI'; source_url: string | null; label: string | null; derivation: string | null; assessment_code: string | null
}
export type ChinaBalanceRow = {
  /** YYYY-MM, or YYYY-01/02 for a combined January–February release. */
  period: string; kind: 'month' | 'jan_feb_combined'; start: string; end: string; days: number
  imports: number | null; production: number | null; throughput: number | null; exports: number | null
  /** imports + production − throughput − exports, mb/d; null unless all four exist for this exact period. */
  residual: number | null; residual_mb: number | null
  /** Latest availability date of the four inputs; null when the residual is incomplete. */
  available_date: string | null
  missing: Partial<Record<ChinaBalanceFlow, string>>
  inputs: Partial<Record<ChinaBalanceFlow, ChinaBalanceInput[]>>
}
export type ChinaBalanceCoverage = { first: string | null; last: string | null; periods: number; missing: string[] }
export type ChinaBalance = {
  available: boolean; reason: string | null
  rows: ChinaBalanceRow[]
  gaps: Array<{ period: string; kind: string; missing: Partial<Record<ChinaBalanceFlow, string>> }>
  conflicts: Array<{ flow: string; source: string; period: string; kind: string; values: number[]; reason: string }>
  rejected: Array<{ source: string; flow?: string; period: string; reason: string }>
  first_period?: string | null; last_period?: string | null; latest_complete?: string | null
  coverage?: Record<ChinaBalanceFlow | 'residual', ChinaBalanceCoverage>
  barrels_per_tonne?: number; factor_source?: string; unit?: 'mb/d'; volume_unit?: 'million bbl'; identity?: string
  point_in_time?: boolean; values_note?: string; as_of?: string
  sources?: Array<{ flow: ChinaBalanceFlow; source: string; series: string; native_unit: string; url: string; availability: string }>
  excluded_series?: Array<{ source: string; series: string; reason: string }>
  caveats?: string[]
}

/** `eu_crude`: EU-27 crude oil inventories from Eurostat member-state stocks (inventory_intel/eu_crude.py). Monthly,
 * million barrels (thousand tonnes x barrels_per_tonne / 1000). Every window is in the one response. */
export type EuCrudeWindowRow = { month: number; n: number; missing_years: number[]; average: number | null; min: number | null; max: number | null }
export type EuCrudeWindow = {
  window: number; reference_years: number[]; required_years: number; rows: EuCrudeWindowRow[]
  available: boolean; reason?: string
  latest?: { average: number; minimum: number; maximum: number; n_years: number; missing_years: number[]; deviation: number
    deviation_pct: number | null; range_position: 'below' | 'within' | 'above'
    percentile: number | null; percentile_basis: string | null; percentile_n: number | null; percentile_reason: string | null }
}
export type EuCrudeIncomplete = { period: string; reported: number; missing: string[]; missing_names: string[] }
export type EuCrudeScope = {
  id: string;
  label: string;
  short: string;
  definition: string;
  stk_flow: string;
  available: boolean;
  reason?: string
  unit?: 'mb';
  history_start?: string;
  years?: number[];
  missing_years?: number[]
  /** Month of year 1..12; values keyed by calendar year, only complete EU-27 months. */
  rows?: Array<{ month: number; label: string; values: Record<string, number> }>
  windows?: Record<string, EuCrudeWindow>
  /** Months after the latest complete one that some members already report: never drawn. */
  pending?: EuCrudeIncomplete[];
  gaps?: EuCrudeIncomplete[];
  next_period?: string | null
  latest?: { period: string; value: number; value_kt: number; provisional: string[]; previous_period: string | null; change: number | null
    change_reason: string | null; year_ago_period: string | null; year_change: number | null; year_change_pct: number | null
    /** Change since the end of December of the previous year (null with the reason when that month is incomplete). */
    ytd_period?: string | null; ytd_change?: number | null; ytd_reason?: string | null }
  members?: Array<{
    geo: string;
    name: string;
    kt: number;
    mb: number;
    change_kt: number | null;
    status: string | null;
    share: number | null;
    next_kt: number | null
  }>
}
export type EuCrude = {
  title: string; frequency: 'monthly'; unit: 'mb'; unit_label: string; dataset: string; product: string; source_url: string
  dataset_updated_at: string | null; retrieved_at: string | null; membership: string; members: Array<{ geo: string; name: string }>
  barrels_per_tonne: number; factor_source: string; factor_url: string; windows: number[]; default_window: number; min_year_share: number
  scopes: EuCrudeScope[]; as_of: string; point_in_time: false
}

/** `eu_crude_breakdown`: EU-27 crude oil split into commercial (Eurostat STKCL_EUE_NAT_CEO_DIR, Directive 2009/119/EC
 * Art. 14) and EU emergency (STKCL_EUE_NAT) stocks, with the total (STKCL_NAT). Components are reported directly and
 * never summed; the reconciliation shows how far they are from the total. inventory_intel/eu_crude_breakdown.py. */
export type EuBreakdownComponent = EuCrudeScope & {
  role: 'commercial' | 'emergency' | 'total'; eurostat_label: string; questionnaire: string
  age_months?: number; stale?: boolean
}
export type EuBreakdownChange = { period: string; previous: string; commercial: number | null; emergency: number | null
  total: number | null; non_eu: number | null; unreconciled: number | null }
export type EuBreakdownReading = {
  available: boolean; kind: 'monthly' | 'ytd'; reason?: string; start?: string; end?: string
  commercial?: number; emergency?: number; unreconciled?: number | null
  commercial_direction?: 'draw' | 'build' | 'stable'; emergency_direction?: 'draw' | 'build' | 'stable'
  headline?: string; text?: string; caveats?: string[]
}
export type EuBreakdownReconciliation = {
  period: string; total: number; emergency: number; commercial: number; gap: number; non_eu: number | null
  unreconciled: number | null; non_eu_reason?: string; total_kt: number; emergency_kt: number; commercial_kt: number
  unreconciled_kt: number | null; members: Array<{ geo: string; name: string; unreconciled_kt: number; unreconciled_mb: number }>
}
export type EuCrudeBreakdown = {
  title: string; frequency: 'monthly'; unit: 'mb'; dataset: string; product: string; source_url: string
  dataset_updated_at: string | null; retrieved_at: string | null; barrels_per_tonne: number; factor_source: string
  window: number; stable_mb: number; stale_after_months: number
  components: EuBreakdownComponent[]; changes: EuBreakdownChange[]
  reconciliation: { latest: EuBreakdownReconciliation | null; months_checked: number; months_exact: number
    first_period: string | null; largest_unreconciled_mb: number | null }
  interpretations: EuBreakdownReading[]; as_of: string; point_in_time: false
}

/** `regional_crude` endpoint (inventory_intel/regional_crude.py): US, EU-27, Japan and China crude stocks, each against its
 * own five-year same-season history. Never summed across regions. */
export type RegionalLevelClass = 'below' | 'near' | 'above' | 'unknown'
export type RegionalTrend = { periods: number; change: number | null; direction: 'building' | 'drawing' | 'stable' | 'unknown'
  norm: number | null; deviation: number | null; z: number | null; vs_normal: 'tighter' | 'looser' | 'in_line' | 'unknown'; reason: string | null }
export type RegionalStats = {
  period: string; period_label: string; value: number; change: number | null; previous_period: string | null; change_reason: string | null
  ytd_change: number | null; ytd_base: string | null; ytd_reason: string | null
  average: number | null; deviation: number | null; deviation_pct: number | null; minimum: number | null; maximum: number | null
  seasonal_periods: string[] | null; seasonal_reason: string | null
  percentile: number | null; percentile_basis: string | null; percentile_reason: string | null
  level_class: RegionalLevelClass; range_position?: 'below' | 'within' | 'above'; trend: RegionalTrend
}
export type RegionalFreshness = { period_end: string; age_days: number; published: string | null; published_kind: string | null
  lag_days: number | null; stale_after_days: number; stale: boolean }
export type RegionalQuality = { status: 'observed' | 'caveat' | 'stale' | 'estimated'; notes: string[] }
export type RegionalObserved = {
  available: true; kind: 'observed'; label: string; scope: string; source: string; source_url: string | null; unit: 'mb'; basis: string
  frequency: 'weekly' | 'monthly'; history_start: string; latest: RegionalStats; freshness: RegionalFreshness; quality: RegionalQuality
  chart: { year: number; window: number; rows: SeasonalRow[]; slots_without_full_history: number }
}
export type ChinaSeasonalRow = { slot: number; label: string; current: number | null; previous_year: number | null; n: number
  mean?: number; min?: number; max?: number }
export type RegionalEstimated = {
  available: true; kind: 'estimated'; label: string; scope: string; source: string; unit: 'mb/d'; volume_unit: 'mb'; frequency: string
  identity: string; level: { available: false; reason: string }
  latest: { period: string; days: number; residual: number; residual_mb: number; norm: number | null; deviation: number | null
    norm_years: number[]; norm_reason: string | null; direction: string; ytd_mb: number | null; ytd_through: string
    ytd_norm_mb: number | null; ytd_norm_years: number[]; ytd_reason: string | null }
  chart: { year: number; window: number; rows: ChinaSeasonalRow[]; min_years: number; reference_years: number[] }
  freshness: RegionalFreshness; quality: RegionalQuality; gaps: string[]
}
export type RegionalUnavailable = { available: false; kind?: 'unavailable' | 'estimated'; label: string; reason: string | null }
export type RegionalSeries = RegionalObserved | RegionalEstimated | RegionalUnavailable
export type RegionalRegion = { id: 'us' | 'eu' | 'japan' | 'china'; label: string; benchmark: string; relevance: string
  commercial: RegionalSeries; strategic: RegionalSeries }
export type RegionalCommonRow = ({ id: string; label: string; available: true; frequency: 'weekly' | 'monthly' } & RegionalStats)
  | { id: string; label: string; available: false; reason: string }
export type RegionalCrude = {
  title: string; window: number; unit: 'mb'; unit_label: string; barrels_per_kl: number; eu_barrels_per_tonne: number
  regions: RegionalRegion[]
  common: { commercial: { month: string; rows: RegionalCommonRow[] } | null; strategic: { month: string; rows: RegionalCommonRow[] } | null }
  oecd: { available: true; label: string; scope: string; note: string; unit: string; source: string; latest: RegionalStats
    freshness: { period_end: string; age_days: number } } | { available: false; label: string; reason: string }
  interpretation: { kind: string; title: string; text: string }[]
  thresholds: { level_low_pct: number; level_high_pct: number; directional_z: number }
  method: string[]; not_possible: string[]; today: string; as_of: string; point_in_time: false
}

/** /api/inventory-intel/global_stocks (inventory_intel/global_stocks.py): EIA STEO world implied stock change split into
 * observed OECD stocks and the unobserved residual. Builds positive, draws negative. */
export type GlobalStockComponent = 'us_commercial' | 'us_spr' | 'other_oecd' | 'residual' | 'world' | 'observed'
export type GlobalStockRow = {
  period: string
  days: number
  vintage: string
  status: 'historical' | 'estimate_forecast'
  mbd: Record<GlobalStockComponent, number | null>
  mb: Record<GlobalStockComponent, number | null>
}
export type GlobalStockSummary = {
  label: string;
  months: number;
  start: string;
  end: string;
  mb: Record<GlobalStockComponent, number | null>;
  mbd: Record<GlobalStockComponent, number | null>
  coverage: { missing_world_months: string[]; missing_component_months: string[] }
}
export type GlobalStocks = {
  title: string
  unit: string
  volume_unit: string
  history: GlobalStockRow[]
  forecast: GlobalStockRow[]
  summary: GlobalStockSummary[]
  reading: { headline: string; text: string; caveat: string | null } | null
  oecd_level: {
    period: string
    status: 'historical'
    oecd_commercial_mb: number
    us_commercial_mb: number
  } | null
  stable_mb: number
  source: { name: string; newest_release: string; released: string; url: string | null; releases_used: number; first_accepted_release: string;
    excluded_releases: number; excluded_example: { vintage: string; reason: string } | null }
  coverage: { first_period: string | null; last_period: string | null; months: number; forecast_through: string | null }
  point_in_time: boolean
  as_of: string
}
