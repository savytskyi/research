export type TradeSlice = {
  id: string;
  source: string;
  reporter: string;
  product: string;
  flow: string;
  district: string;
  district_name: string
  measure: string;
  unit: string;
  first_period: string;
  last_period: string;
  records: number;
  file: string;
  sha256: string
  numeric_months?: number;
  latest_numeric_partner_count?: number;
  observed_months?: number;
  missing_months?: string[];
  reporting_age_days?: number;
  partners?: string[];
  latest_partners?: string[]
}
export type TradeRow = {
  period: string;
  partner: string;
  partner_name: string;
  partner_kind: string;
  value: number | null;
  codes: string[]
  rolling_3m: number | null;
  mom: { change: number | null; pct: number | null };
  yoy: { change: number | null; pct: number | null }
  share_is_lower_bound?: boolean;
  share_pct: number | null;
  share_change_pp: number | null;
  baseline_change: number | null
  unidentified_value?: number | null;
  unidentified_share_pct?: number | null
  hhi_lower_bound: number | null;
  identified_coverage_pct: number | null;
  russian_share_pct?: number | null
  russian_decline_vs_2021?: number | null;
  non_russian_gains_vs_2021?: number | null;
  replacement_proxy_pct?: number | null
  rank?: number | null;
  share_mom_pp?: number | null;
  share_yoy_pp?: number | null
  goods_origin_country?: string | null;
  exporter_country?: string | null;
  reported_flow_from_country?: string | null;
  reported_flow_to_country?: string | null;
  origin_country?: string | null;
  destination_country?: string | null;
  partner_iso2?: string | null;
  partner_basis?: string
  source_url?: string | null;
  source_urls?: string[];
  dataset_kind?: string;
  revised_at?: string | null;
  mixed_publication_vintages?: boolean;
  inputs?: {
    code: string;
    measure: string;
    source_url?: string | null;
    published_at?: string | null;
    first_seen_at?: string | null
  }[];
  published_at?: string | null;
  fetched_at?: string | null;
  publication_lag_days?: number | null
  observed_fetch_lag_days?: number | null;
  release_status?: string;
  reexports?: string
  publication_basis?: string;
  first_seen_at?: string | null
  shipment_country?: string | null;
  partner_basis_source?: string | null
  quantity_estimated?: boolean | null;
  source_total_inconsistent?: boolean;
  denominator_status?: string
}
export type DetailedTradeIndex = {
  schema_version: number;
  published_at: string;
  slices: TradeSlice[];
  notes: string[];
  latency: Record<string, string>
  health: {
    sources?: Record<string, {
      status: string;
      detail: string;
      partitions?: number;
      planned_partitions?: number
    }>;
    errors?: {
      partition: string;
      detail: string
    }[]
  }
  comparisons: {
    status: string;
    detail: string;
    sources?: Record<string, string>;
    rows?: {
      period: string;
      census_bbl: number | null;
      jodi_bbl: number | null;
      eia_reported_bbl?: number | null
    }[]
  }
  mapping?: { changes?: { year: number; from: string[]; to: string[]; note: string; source?: string }[] }
  code_reference: { code: string; source: string; classification: string; label: string; product: string; observed_years: number[] }[]
  source_coverage?: Record<string, { country: string; url: string; status: string; detail: string }>
  priority_partners?: string[];
  latest_partners?: string[]
}
export type DetailedTradeHistory = { schema_version: number; meta: TradeSlice; rows: TradeRow[] }
