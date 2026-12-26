export type SteoPoint = {
  period: string;
  value: number;
  status: string;
  previous: number | null;
  revision: number | null;
  volume?: number;
  previous_volume?: number | null;
  volume_revision?: number | null;
  previous_status?: string | null
}
export type SteoSeries = { label: string; unit: string; table: string; context: string }
export type MarketSupplement = {
  vintage: string;
  source: string;
  market_data_as_of: string;
  unit: string;
  interval_status: string;
  comparison_limit: string;
  methodology: string
  points: Array<{
    period: string;
    forecast?: number | null;
    futures: number | null;
    gap?: number | null;
    implied_volatility?: number | null;
    probabilities?: Array<{
      comparison: string;
      threshold: number;
      probability: number
    }>
  }>
}
export type SteoPublication = {
  archive_listed_date: string | null
  scheduled_date: string | null
  published_date: string | null
  published_at: string | null
  publication_source: string | null
  workbook_correction_date: string | null
  workbook_correction_source: string | null
  retrieved_at_utc: string | null
  available_at: string | null
  availability_basis: string | null
}
export type SteoPageData = {
  vintage: string; released: string | null; publication: SteoPublication; source: string; sha256: string; previous_vintage: string | null
  series: Record<string, SteoSeries>; curves: Record<string, SteoPoint[]>; limitations: string[]; table_notes: Record<string, string[]>
  coverage_notes: string[]; classification_warnings: Array<{ reason: string }>
  market: Record<string, MarketSupplement>; market_availability: Record<string, { latest_source_vintage: string; market_data_as_of: string; source: string }>
  errors: Array<{ series: string; period: string; forecast: number; reported: number; error: number; reported_vintage: string }>
  spreads: Array<{ series: string; period: string; min: number; max: number; count: number; range: number }>
}
export type SteoIndex = {
  discovered_count: number; latest: string | null; updated_at: string; latest_source_checked_at: string | null
  vintages: Array<{ vintage: string; publication: SteoPublication; series_count: number; global_balance_available: boolean }>
  failures: Array<{ vintage: string; error: string }>
}
