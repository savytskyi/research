export type ProductionPoint = {
  period: string;
  value: number | null;
  mom: number | null;
  yoy: number | null;
  mom_pct: number | null;
  yoy_pct: number | null;
  ma3: number | null;
  ma12: number | null;
  contributors: number
}
export type ProductionSeries = {
  history_file?: string;
  history_sha256?: string;
  source_series_id: string;
  source: string;
  country: string;
  area: string;
  title: string;
  product: string;
  metric: string;
  definition: string;
  unit: string;
  source_url: string;
  poll_status: string;
  captured_at: string;
  points: ProductionPoint[];
  coverage: {
    freshness: string;
    age_days: number;
    possible_partial_latest: boolean;
    first: string;
    last: string;
    expected_months: number;
    reported_months: number;
    missing_months: string[];
    latest_contributors: number
  }
}
export type OfficialProduction = {
  jodi_comparisons?: {
    country: string;
    period: string;
    official_value: number | null;
    jodi_value: number | null;
    difference_kbd: number | null;
    difference_pct: number | null;
    unit: string;
    series_id: string;
    definition: string
  }[];
  publication?: {
    status: string;
    error?: string;
    checked_at?: string
  };
  growth_period?: string | null;
  growth_countries?: string[];
  missing_growth_countries?: string[];
  comparison_status?: Record<string, string>;
  schema_version: number;
  published_at: string;
  sources: Record<string, {
    source: string;
    status: string;
    last_poll: string;
    last_success?: string;
    error?: string;
    revisions?: string[]
  }>;
  series: ProductionSeries[];
  limitations: string[];
  jodi: {
    source: string;
    country: string;
    period: string;
    value: number | null;
    unit: string;
    definition: string
  }[];
  forecasts: {
    country: string;
    vintage: string;
    released: string;
    period: string;
    value: number | null;
    unit: string;
    definition: string;
    notes: string[]
  }[];
  contributions: {
    country: string;
    product: string;
    source: string;
    period: string;
    growth_kbd: number | null;
    mom_kbd: number | null;
    series_id: string
  }[]
}
