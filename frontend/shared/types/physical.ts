import type { NgaCoverage } from './nga'
export type PhysicalRow = Record<string, string>
/** The columns that identify a satellite comparison within its edition. */
export const COMPARISON_KEY = ['source', 'product', 'roi_sha256', 'source_record_id', 'as_of_at'] as const
export type PhysicalSignal = {
  state?: string; reason?: string; rule?: string; fresh?: boolean
  evidence?: string[]; latest_date?: string; [key: string]: unknown
}
export type InfrastructureStatus = {
  asset: string; asset_id: string; as_of_at: string; rule_version: string
  official_status: string; official_status_date: string
  inferred_status: string; confidence: string; confidence_reason: string
  latest_observation_at: string; latest_available_at: string
  supporting_evidence: string[]; conflicting_evidence: string[]
  evidence_revision_ids_json: string[]; rules_triggered: string[]; disagreement: boolean
  port_signal: PhysicalSignal; tanker_signal: PhysicalSignal; satellite_signal: PhysicalSignal
  official_signal: PhysicalSignal; rule_parameters: { freshness_days: number; official_freshness_days: number }
}
export type PhysicalSource = {
  health: PhysicalRow; error: string | null; rows: PhysicalRow[]
}
export type PhysicalResponse = {
  ngaCoverage?: NgaCoverage
  ngaWarnings?: PhysicalSource
  ngaHistory?: PhysicalRow[]
  satelliteEvidence?: Record<'firms' | 'gdacs' | 'flare_context', PhysicalSource>
  satelliteIndicators?: PhysicalRow[]
  satelliteCoverage?: PhysicalRow[]
  satelliteRegions?: { rois: { id: string; name: string; roi_sha256: string; geometry_method: string }[]; coverage_gaps: string[] }
  noticeConflicts?: { assetId: string; dimension: string; revisionIds: string[] }[]
  noticeSources?: Record<string, PhysicalSource>
  noticeHistory?: PhysicalRow[]
  evidenceRecords: Record<string, PhysicalRow>; officialHistory: PhysicalRow[]
  /** When the server last confirmed these data, from the response's Date header. */
  loadedAt: string; inference: InfrastructureStatus | null; inferenceError: string | null
  sources: Record<'aramco' | 'saudi_energy' | 'portwatch' | 'gfw' | 'copernicus', PhysicalSource>
  comparisonObservations: PhysicalRow[]; features: PhysicalRow[]; comparisons: PhysicalRow[]; tankers: PhysicalRow[]
}
