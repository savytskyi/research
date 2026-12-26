// Crude mirror-flow layer: importer-reported (mirror) and exporter-reported (direct)
// records are separate; subtotals are labelled lower bounds over observed importing markets, never national exports.
export type MirrorPerspective = 'mirror' | 'direct'
export type MarketStatus = 'observed' | 'reported_zero' | 'not_listed' | 'suppressed' | 'not_published'

export type MirrorRecord = {
  id: string; perspective: MirrorPerspective; source: string; dataset_kind: string
  reporting_country: string; partner_country: string | null; exporter_country: string; importer_country: string | null
  market: string | null; market_member: string | null; trade_direction: 'imports' | 'exports'; period: string
  product: string; codes: string[]; measure: string; measure_role: string; unit: string; value: number | null
  partner_basis: string | null; partner_basis_class: string; quantity_estimated: boolean | null
  suspect_placeholder_zero?: boolean
  provenance: { upstream: string; slice_id?: string; slice_sha256?: string; raw_response_sha256?: string[]; source_url?: string | null
    published_at?: string | null; first_seen_at?: string | null; release_status?: string | null }
}

export type MarketObservation = {
  market: string; period: string; source: string; reporting_country: string; unit: string; value: number | null
  products: string[]; record_ids: string[]; partner_basis_class: string; dataset_kind: string; product_scope: string
  partial_market: boolean; members?: string[]
}

export type MirrorCoverage = {
  period: string; monitored_markets: number; observed: string[]; reported_zero: string[]; not_listed: string[]
  suppressed: string[]; not_published: string[]; observed_count: number; published_count: number; indicator: string
}

export type ObservedSubtotal = {
  period: string;
  unit: string;
  value: number;
  kind: 'observed_destination_subtotal';
  is_national_total: false;
  lower_bound: true
  comparable_to_previous_month: boolean;
  partner_bases: string[];
  product_scopes: string[];
  label: string
  markets: {
    market: string;
    source: string;
    reporting_country: string;
    value: number;
    partner_basis_class: string;
    product_scope: string;
    partial_market: boolean
  }[]
}

export type MarketAudit = {
  market: string; name: string; sources: string[]; monitored: boolean; first_observed: string | null; last_observed: string | null
  observed_months: number; last_published: string | null; units: string[]; partner_bases: string[]
}

export type DirectView = {
  jodi_first_numeric: string | null; jodi_last_numeric: string | null; jodi_last_row: string | null; jodi_suspect_zero_months: string[]
  partner_report_sources: string[]; partner_report_months: string[]; partner_destinations?: Record<string, string[]>
}

export type BlindSpots = {
  unobserved_reference_importers: { market: string; reason: string }[]
  exporter_absent_from_publishing_markets: { market: string; last_observed: string; last_published: string }[]
  lagging_markets: { market: string; last_published: string }[]
}

export type MirrorExporterEntry = {
  exporter: string; name: string; file: string; sha256: string; records: number
  mirror: { first_period: string | null; last_period: string | null; months_with_observations: number; monitored_markets: string[]
    latest: Pick<MirrorCoverage, 'period' | 'observed' | 'not_published' | 'not_listed' | 'observed_count' | 'monitored_markets' | 'indicator'> | null
    overlaps: number; markets: MarketAudit[] }
  direct: DirectView; blind_spots: BlindSpots
}

/** Canonical bilateral pairs for every customs product family (trade_mirror/bilateral.py). */
export type BilateralCatalog = {
  method_version: number; unit: 'tonnes'; notes: string[]
  products: { product: string; file: string; sha256: string; fingerprint: string; pairs: number; first_period: string | null; last_period: string | null
    sources: { source: string; first_period: string | null; last_period: string | null; reporters: number }[] }[]
  excluded: { source: string; reporter: string; product: string; flow: string; measure: string; unit: string; reason: string }[]
}

export type BilateralShard = {
  schema_version: 1; method_version: number; product: string; unit: 'tonnes'; notes: string[]
  sources: { source: string; measures: string[]; first_period: string | null; last_period: string | null; reporters: number
    partner_bases: { text: string; rows: number; basis: string }[] }[]
  columns: string[]; pairs: Array<Array<string | number | boolean | null>>
  total_columns: string[]; totals: Array<[string, 'imports' | 'exports', string, string, number]>
  duplicates_dropped: { kept: string; dropped: string; count: number }[]
}

export type TradeMirrorIndex = {
  schema_version: 1; method_version: number; published_at: string; notes: string[]; priority_exporters: string[]
  source_precedence: string[]; aggregate_markets: Record<string, string[]>; exporters: MirrorExporterEntry[]
  bilateral?: BilateralCatalog
  inputs: { name: string; path: string; sha256: string | null; published_at: string | null; status: 'read' | 'missing' }[]
  unmapped_partners: { source: string; name: string; reason: string }[]
  validation: { status: string; exporters_checked: number; records: number; missing_inputs: string[] }
}

export type TradeMirrorExporter = {
  schema_version: 1; method_version: number; exporter: string; exporter_name: string; notes: string[]
  records: MirrorRecord[]; observations: MarketObservation[]; coverage: MirrorCoverage[]; subtotals: ObservedSubtotal[]
  overlaps: { market: string; period: string; reason: string; selected: { source: string; reporting_country: string } | null
    candidates: { source: string; reporting_country: string; unit: string; value: number | null; products: string[]; record_ids: string[] }[] }[]
  markets: MarketAudit[]; direct: DirectView
  comparisons: { importer_country: string; period: string; unit: string; product: string; mirror_to_direct_ratio: number | null; note: string
    mirror: { source: string; value: number; record_id: string }; direct: { source: string; value: number; record_id: string } }[]
}
