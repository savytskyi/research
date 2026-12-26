export type ShippingRegion = {
  id: string; name: string; geometry_method: string
  geometry: { type: 'Polygon'; coordinates: number[][][] }
}
export type ShippingPoint = {
  region_id: string; region_sha256: string; date: string; product: string
  metric: string; value: number | null; unit: string; dataset: string; methodology_id: string
  unknown_vessel_count: number; classified_vessel_count: number; query_complete: boolean
  retrieved_at: string; quality_notes?: string
  observed_vessel_count?: number | null; known_tanker_count?: number | null
  classification_fraction?: number | null; is_lower_bound?: boolean
}
export type ShippingVessel = {
  id: string; name: string; mmsi: string; imo: string; vessel_type: string
  vessel_subtype: string; flag_country: string; raw_types: string[]
}
export type ShippingObservation = {
  record_id: string; revision_id: string; source_record_id: string; canonical_event_id: string
  region_id: string; region_name: string; region_sha256: string; product: string; event_type: string
  timestamp: string; end_timestamp: string; latitude: number | null; longitude: number | null
  vessel_type: string; vessels: ShippingVessel[]; confidence: number | null
  port_id: string; port_name: string; port_country: string; country: string
  dataset: string; source_url: string; retrieved_at: string; location_method: string
}
export type ShippingResponse = {
  regions: ShippingRegion[]; points: ShippingPoint[]; observations: ShippingObservation[]
  observation_count: number; health: Record<string, string>; error: string | null
  coverage?: ShippingCoverage | null
  loaded_at: string; computed_at: string | null; history_target: string
  scopes: { region_id: string; product: string; status: string; start?: string; end?: string; detail?: string }[]
}

export type ShippingCoverage = {
  region_id: string; earliest_observation: string | null; latest_observation: string | null
  last_success_at: string | null; observed_vessel_count: number | null
  known_tanker_count: number | null; unknown_vessel_count: number | null
  classification_fraction: number | null; source_latency_days: number | null
  freshness: string; freshness_threshold_days: number; limitations: string
  products: {
    product: string; status: string; target_start: string; target_end: string
    progress_percent: number | null; covered_days: number; target_days: number; target_complete: boolean
    earliest_observation: string | null; latest_observation: string | null; last_success_at: string | null
    missing_periods: { start: string; end: string }[]; detail: string
    availability: { available_start: string | null; availability_status: string; availability_note: string }
  }[]
}
