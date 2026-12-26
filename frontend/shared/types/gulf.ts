export interface GulfReport {
  source_url: string; event_id: string; event_name: string; season: number; title: string
  report_date?: string; canonical_url?: string; published_date: string; survey_at: string | null; oil_bpd: number | null; oil_pct: number | null
  gas_mmcf_d: number | null; gas_pct: number | null; platforms_evacuated: number | null
  platforms_pct: number | null; final_report: boolean; recovery_notes: string[]
  production_kind: string; evacuation_kind: string
}
export interface GulfEvent {
  id: string; name: string; season: number; reports: GulfReport[]; latest: GulfReport
  changes: Record<string, number | null>; peak_oil_bpd: number | null; change_oil_bpd: number | null; previous_report_date: string | null
  recovery_from_peak_pct: number | null; accumulated_barrel_days: number | null; documented_days: number
  intervals: { start: string; end: string; days: number; barrel_days: number; time_basis: string; source_urls: string[] }[]
  gaps: { start: string; end: string }[]
}
export interface GulfStorm {
  id: string; name: string; issuance: string; latitude: number; longitude: number; gulf_relevant: boolean
  forecast_error?: string | null; forecast_points: { valid_at: string; latitude: number; longitude: number; kind: string }[]
  products: Record<string, { url?: string; kmzFile?: string; issuance?: string } | null>
}
export interface GulfSnapshot {
  schema_version: number; fetched_at: string; events: GulfEvent[]; latest_report: GulfReport | null
  current_estimated_oil_bpd: number | null; current_status: string; production_freshness: string; methodology: string
  sources: Record<string, { status: string; checked_at: string | null; detail?: string | null }>
  errors: { url: string; detail: string }[]; active_storms: GulfStorm[]; advisory_history: GulfStorm[]
  discovered: unknown[]; reports: GulfReport[]; report_history: unknown[]
  seasons: { year: number; statement: string }[]
  historical_gulf_positions: { name?: string; id: string; time: string; latitude: number; longitude: number; kind: string; source_url: string }[]
  historical_positions_fetched_at: string | null
}
