export type EnergyFrequency = 'hourly' | 'daily' | 'weekly' | 'monthly' | 'quarterly' | 'annual'
export type Country = { iso2: string; iso3: string; display_name: string; region: string; subregion?: string; aliases?: string[] }
export type EnergySummary = {
  percentile_5y?: number | null
  latest_date: string; latest_value: number; previous_change: number | null; previous_pct: number | null
  yoy_pct: number | null; yoy_basis: string; seasonal_average: number | null
  seasonal_min: number | null; seasonal_max: number | null; seasonal_difference: number | null; seasonal_years: number
}
export type QualitySeverity = 'error' | 'warning' | 'info'
export type QualityFinding = { code: string; severity: QualitySeverity; period: string | null; value: number | null; detail: string }
/** energy/quality.py check_series: derived from current revisions; never written back to the data. */
export type SeriesQuality = { status: 'ok' | 'warning' | 'error'; ruleset: string; counts: Record<string, number>
  stored_warnings: Record<string, number>; revised_periods: number; large_revisions: number; findings: QualityFinding[] }
export type NormalizationPlan = { target_unit: string; method: 'identity' | 'scale' | 'period_days'; factor: number; note: string | null }
export type AggregationLevel = 'country' | 'region' | 'analytical_region' | 'world' | 'facility' | 'bilateral'
export type SeriesProvenance = { aggregation_level: AggregationLevel; original_units: string[]; normalization: NormalizationPlan
  latest_source_updated_at: string | null; first_ingested_at: string | null; latest_ingested_at: string | null
  revised_periods: number; vintage_records: number }
export type EnergySeries = {
  publisher_vintage_records?: number | null;
  quality?: SeriesQuality;
  provenance?: SeriesProvenance
  upstream_fetch_status?: string;
  normalization_status?: string;
  cached_fallback?: boolean
  derived_inputs?: Array<{ id:string; metric:string; latest_date:string | null; last_period:string;
    freshness_status:string; sync_status:string; last_success_at:string | null; last_upstream_success_at:string | null }>
  aviation_coverage?: {
    numeric_observations: number;
    total_observations: number;
    expected_periods: number;
    geography: string;
    global_daily: boolean;
    collection_status?: string
  }
  gie_status?: {
    source_updated_at: string | null;
    source_updated_at_timezone: string;
    requested_history_pct: number;
    requested_days: number;
    historical_range_days: number;
    missing_dates_in_collected_windows: number;
    null_observations: number;
    platform_progress?: {
      collected_datasets: number;
      discovered_datasets: number;
      completed_datasets: number;
      remaining_windows: number;
      revision_windows_remaining?: number
    }
  }
  pipeline_summary?: {
    date: string;
    current: number | null;
    average_7d: number | null;
    average_30d: number | null;
    yoy_pct: number | null;
    window_7d?: {
      sample_count: number;
      expected_count: number;
      completeness_pct: number
    };
    window_30d?: {
      sample_count: number;
      expected_count: number;
      completeness_pct: number
    };
    coverage_pct?: number;
    reported_components?: number;
    component_count?: number;
    coverage_status?: string;
    reported_subtotal?: number | null;
    capacity_status?: string;
    yoy_comparable?: boolean;
    value_status?: string;
    collection_status?: string;
    last_complete?: {
      date: string;
      value: number
    } | null;
    history?: {
      first_date: string;
      last_date: string;
      calendar_days: number;
      numeric_days: number;
      completeness_pct: number;
      periods: Array<{
        start: string;
        end: string;
        scope: string | null;
        component_count?: number;
        numeric_days: number;
        calendar_days: number;
        status: string
      }>
    }
  } | null
  trade_points?: EnergyPoint[]
  id: string;
  source: string;
  dataset?: string;
  source_series_id: string;
  country: string | null;
  region: string | null
  commodity: string;
  product: string;
  metric: string;
  frequency: EnergyFrequency;
  unit: string;
  title: string
  origin_country: string | null;
  destination_country: string | null;
  facility: string | null;
  scope: string
  stale_after_days: number;
  priority: number;
  metadata: Record<string, unknown>;
  preferred?: boolean
  first_date: string;
  last_period: string;
  observations: number;
  summary: EnergySummary | null
  first_numeric_date?: string | null;
  numeric_observations?: number
  last_success_at: string | null;
  last_upstream_success_at: string | null;
  sync_status: string
  warning_counts: Record<string, number>;
  stale?: boolean;
  freshness_status?: 'fresh' | 'stale' | 'missing' | 'future' | 'invalid';
  release_state?: 'current' | 'awaiting' | 'overdue';
  next_release_expected_at?: string;
  next_release_overdue_at?: string;
  file?: string;
  sha256?: string
}
export type EnergyPoint = {
  source_updated_at?: string | null;
  date: string;
  value: number | null;
  revision_id?: number;
  original_value?: number | null;
  original_unit?: string;
  metadata?: {
    coverage_signature?: string;
    coverage_pct?: number;
    value_status?: string;
    native?: Record<string, unknown> | null
  }
}
export type EnergyHistory = {
  drilling_monthly?: {
    points: Array<{
      date: string;
      value: number | null;
      status: 'complete' | 'partial';
      reported: number;
      expected: number;
      reporting_dates: string[];
      ambiguous_slots: string[];
      reporting_slots: string[];
      values: Array<number | null>;
      prefix: number
    }>;
    mom: {
      change: number;
      basis: string;
      reports: number | null
    } | null;
    yoy: {
      change: number;
      basis: string;
      reports: number | null
    } | null;
    methodology: string
  }

  aviation_indicators?: {
    frequency: EnergyFrequency;
    points: Array<{
      date: string;
      value: number | null;
      change?: number | null;
      weekly_change?: number | null;
      average7: number | null;
      average30: number | null;
      yoy: number | null;
      normal: number | null;
      versus_normal: number | null;
      versus2019: number | null
    }>;
    aggregates: Record<string, Array<{
      date: string;
      value: number | null;
      change?: number | null;
      observed_subtotal: number;
      reported_days: number;
      expected_days: number;
      completeness: number
    }>>;
    interpretation: string;
    yoy_method: string;
    seasonal_method: string
  }
  meta: EnergySeries;
  points: EnergyPoint[];
  warnings: Array<{ period: string; code: string; detail: string }>
}
export type SourceHealth = { status:string; detail?:string; last_success?:string | null; last_success_at?:string | null;
  latest_observation?:string | null; frequency?:string; records?:number | null; numeric_records?:number;
  stale_after_days?:number | null; sync_stale_after_days?:number; freshness_status?:string; sync_freshness?:string; records_kind?:string }
export type EnergyCatalog = {
  /** Published generation in fundamentals.duckdb (energy/generation.py). */
  generation?: number
  country_sections?: Record<string, string[]>
  available_countries?: string[]
  overview_groups?: Array<{
    key: string;
    metric: string;
    source: string;
    product: string;
    frequency: string;
    unit: string;
    scope: string;
    count: number;
    periods: string[]
  }>
  country_counts?: Record<string, number>
  source_summaries?: Record<string, {
    series_count: number;
    numeric_series?:number;
    cached_series?:number;
    records: number;
    latest_observation: string | null;
    last_sync: string | null;
    frequencies: string[];
    warning_count: number;
    freshness_inputs?: Array<{
      source_series_id?: string;
      latest_date: string | null;
      stale_after_days: number;
      frequency?: EnergyFrequency
    }>;
    stale_series?: number;
    missing_series?:number
  }>
  /** Reporters with bilateral trade rows in the generation (keys only; rows: /api/energy/trade/<country>). */
  trade_shards?: Record<string, { generation: number }>
  source_health?: Record<string, SourceHealth & {
    review_periods?:string[];
    eurocontrol?: {
      status: string;
      detail: string
    };
    unavailable_hubs?: Record<string, string>
  }>
  schema_version: number;
  published_at: string | null;
  countries: Country[];
  series: EnergySeries[]
  sync_runs: Array<{ source: string; dataset: string; status: string; detail: string | null; last_success_at: string | null }>
}
