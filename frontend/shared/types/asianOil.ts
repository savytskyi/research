export type AsianPoint = {
  period: string; value: number | null; original_value: number | null; original_unit: string;
  source_url: string; period_start: string; period_end: string;
  mom: number | null; yoy: number | null; mom_pct: number | null; yoy_pct: number | null;
  ma3: number | null; ma12: number | null; seasonal_deviation: number | null;
  [key: string]: string | number | null | undefined
}
export type AsianSeries = {
  frequency?: 'monthly' | 'weekly' | 'annual';
  personal_use_only?: boolean;
  id: string;
  country: string;
  source: string;
  product: string;
  metric: string;
  scope: string;
  title: string;
  definition: string;
  unit: string;
  source_url: string;
  terms_url: string;
  poll_status: string;
  stale: boolean;
  preparation_failed?: boolean;
  points: AsianPoint[];
  history_file: string;
  history_sha256: string;
  coverage: {
    first: string;
    last: string;
    observations: number;
    missing_months?: number;
    missing_periods?: number;
    period_unit?: string;
    latest_reported_end?: string | null;
    latest_age_days: number | null;
    latest_reported_period?: string | null
  }
}
export type AsianOilData = {
  schema_version: number; published_at: string; series: AsianSeries[];
  combined_periods: AsianPoint[];
  sources: Record<string, {
    source: string;
    enabled: boolean;
    status?: string;
    detail?: string;
    access: string;
    permission: string;
    history: string;
    terms: string;
    pending_documents?: number;
    backfill?: {
      discovered_documents: number;
      collected_documents: number;
      downloaded_documents?: number;
      unattempted_documents?: number;
      remaining_documents: number;
      known_documents_pct: number;
      historical_complete: boolean;
      discovery_complete: boolean;
      completion_scope: string;
      earliest_observation?: string;
      latest_observation?: string;
      unresolved_quality_issues: string[];
      failed_documents: {
        url: string;
        title: string;
        reason: string
      }[]
    };
    rejections?: { url: string; title: string; error: string }[]
  }>;
  regional_coverage: { complete: boolean; countries: string[]; definition: string };
  limitations: string[]; publication?: { status: string; errors?: string[] }
  comparisons?: { product: string; metric: string; period: string; complete_region: false;
    rows: { id: string; country: string; source: string; scope: string; unit: string; definition: string;
      value: number; yoy_pct: number | null; ma3: number | null; ma12: number | null }[] }[]
}
