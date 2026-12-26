export type WeatherRegion = { id: string; name: string; country: string | null; bbox: number[] }
export type WeatherHealth = { status: string; detail?: string; checked_at?: string; last_success?: string }
export type WeatherCatalog = {
  regions: WeatherRegion[];
  weighted?: Omit<WeightedIndex, 'points'>[];
  base_c: number;
  normal_years: number[];
  minimum_coverage: number;
  status: string;
  checked_at?: string;
  health: Record<string, WeatherHealth>;
  storms: WeatherHealth | null
}
export type WeatherPoint = {
  date: string;
  temperature: number | null;
  hdd: number | null;
  cdd: number | null;
  temperature_normal: number | null;
  temperature_anomaly: number | null;
  hdd_normal: number | null;
  cdd_normal: number | null;
  coverage: number;
  station_count: number
}
export type WeatherWindow = {
  value: number | null;
  normal: number | null;
  deviation: number | null;
  start: string;
  end: string;
  complete_days: number;
  normal_complete_days: number;
  expected_days: number;
  minimum_station_count?: number;
  minimum_coverage?: number
}
export type WeatherHistory = {
  schema_version: number;
  region: WeatherRegion;
  config: {
    base_c: number;
    normal_years: number[];
    minimum_coverage: number;
    minimum_stations?: number
  };
  source_url?: string;
  methodology?: string;
  stations: Array<{
    id: string;
    name: string;
    latitude: number;
    longitude: number;
    weight: number
  }>;
  fetched_at: string;
  points: WeatherPoint[];
  summary: {
    date: string;
    hdd: Record<string, WeatherWindow>;
    cdd: Record<string, WeatherWindow>
  } | null;
  health: WeatherHealth | null
}
export type StormPoint = {
  id: string;
  name: string;
  time: string;
  latitude: number;
  longitude: number;
  wind_kt: number | null;
  pressure_mb: number | null;
  status: string;
  kind: string;
  regions: string[]
}
export type StormHistory = {
  fetched_at: string | null;
  health: WeatherHealth | null;
  regions: Array<{
    id: string;
    name: string;
    kind: string;
    bbox: number[]
  }>;
  points: StormPoint[]
}

export type WeightedIndex = {
  id: string;
  name: string;
  metric: string;
  weighting: string;
  latest: string | null;
  summary: Record<string, WeatherWindow> | null;
  points: Array<{
    date: string;
    value: number | null;
    normal: number | null
  }>;
  normal_years?: number[];
  normal_method?: string;
  source_url?: string;
  health?: WeatherHealth | null
}
export type GasStorage = {
  fetched_at: string;
  source_checked_at: string | null;
  source_health?: WeatherHealth;
  source_url: string;
  methodology: string;
  health: WeatherHealth | null;
  points: Array<{
    date: string;
    working_gas_bcf: number;
    stock_change_bcf: number | null;
    five_year_stock_change_bcf: number | null;
    stock_change_deviation_bcf: number | null;
    five_year_average_bcf: number | null;
    deviation_bcf: number | null;
    weather: Record<string, {
      value: number | null;
      complete_days: number;
      change: number | null
    }>
  }>
}

export type ForecastMetric = 'temperature' | 'hdd' | 'cdd'
export type ForecastMetrics = Record<ForecastMetric, number>
export type GfsCycleCheck = {
  id: string
  status: 'stored' | 'missing' | 'awaiting' | 'scheduled'
  complete_leads?: number
  required_leads?: number
  missing_objects?: string[]
  missing_indices?: string[]
  error?: string
}
export type GfsForecast = {
  id: string
  editions: string[]
  archive_type: 'operational_live' | 'operational_archived'
  initialized_at: string
  available_at: string
  retrieved_at: string
  availability_quality: 'nodd_cycle_objects' | 'archive_copy_only'
  previous_initialized_at: string | null
  previous_expected_at: string
  previous_reason: string | null
  grid_degrees: number
  lead_hours: number[]
  stations: Record<string, { state: string; station: string; name: string }[]>
  coverage: {
    first: string
    last: string
    records: number
    historical_gaps: number
    gaps: { first: string; last: string; count: number }[]
    recent: GfsCycleCheck[]
  }
  methodology: { weights: string; normal: string }
  source_url: string
  regions: Record<string, {
    daily: {
      date: string; valid_from: string; valid_through: string
      values: ForecastMetrics; normal: ForecastMetrics; prior: ForecastMetrics | null
    }[]
    completeness: { days: number; complete_days: number; matched_days: number }[]
    horizons: {
      days: number; start_date: string; end_date: string
      values: ForecastMetrics; normal: ForecastMetrics
      anomaly: ForecastMetrics; revision: ForecastMetrics | null
    }[]
  }>
}
