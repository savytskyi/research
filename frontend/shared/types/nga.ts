export type Position = [number, number]
export type Geometry = {
  type: 'Point'
  coordinates: Position
} | {
  type: 'LineString'
  coordinates: Position[]
} | {
  type: 'MultiPoint'
  coordinates: Position[]
} | {
  type: 'Polygon'
  coordinates: Position[][]
} | {
  type: 'MultiLineString'
  coordinates: Position[][]
} | {
  type: 'MultiPolygon'
  coordinates: Position[][][]
}
export type Feature = { type: 'Feature'; geometry: Geometry; properties: Record<string, unknown> }
export type FeatureCollection = { type: 'FeatureCollection'; features: Feature[] }
export type NgaAsset = { id: string; name: string; kind: string; geometry: Geometry; geometry_method?: string; references?: { url: string }[] }
export type NgaProximity = {
  id: string
  name: string
  distance_nm: number
  relation: string
  threshold_nm: number
  geometry_accuracy: string
  references: { url: string }[]
}
export type NgaWindow = {
  from_at: string
  to_at: string
  precision: string
  year_assumption: boolean
  raw_text: string
  recurrence: {
    kind?: string
    start_utc?: string
    end_utc?: string
    overnight?: boolean
    raw?: string
  }
  open_end: boolean
}
export type NgaRow = Record<string, string>
export type NgaCoverage = {
  collected_at: string
  regions: {id: string; name: string; bbox?: number[]}[]
  region_counts: Record<string,number>
  active_region_counts?: Record<string,number>
  infrastructure?: { assets: NgaAsset[]; threshold_nm?: number; method?: string }
  security?: {
    status: string;
    detail?: string;
    asam_status: string;
    asam_cutoff: string;
    relevant_historical_incidents?: number;
    global_archive_records?: number;
    latest_oni_report?: string;
    verified_at?: string;
    source_url?: string
  }
}
export type NgaSecurityResponse = {
  error: string | null; security?: NgaCoverage['security']; regions: {id:string; name:string}[]
  incidents: NgaRow[]; reports: NgaRow[]; total: number; page: number; pageSize: number; generation: string
}
