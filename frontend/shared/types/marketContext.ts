export interface ContextPoint {
  date: string;
  value: number | null;
  change: number | null;
  change_absolute?: number | null;
  yoy: number | null;
  average7: number | null;
  weekly_change: number | null;
  seasonal_deviation: number | null;
  percentile5y: number | null
}
export interface ContextSeries {
  id: string;
  title: string;
  source: string;
  source_url: string;
  unit: string;
  frequency: string;
  kind: string;
  views: string[];
  latest: ContextPoint | null;
  points: {
    date: string;
    value: number | null
  }[];
  weekly_points?: {
    date: string;
    value: number | null
  }[];
  latest_week?: ContextPoint | null;
  trading?: boolean;
  last_success_at?: string | null;
  checked_at: string | null;
  publication_date: string | null;
  provider_updated_at?: string | null;
  stale_after_days: number;
  stale: boolean;
  check_stale?: boolean;
  status?: string;
  detail?: string;
  new_observations?: number;
  revised_observations?: number
}
export interface Outlook {
  stale?: boolean;
  horizon: string;
  publication_date?: string;
  valid_start?: string;
  valid_end?: string;
  categories?: {
    category: string;
    minimum_probability: number;
    maximum_probability: number
  }[];
  status: string;
  detail?: string;
  source_url?: string;
  checked_at?: string;
  interpretation?: string
}
export interface ContextRevision {
  country?: string | null;
  region?: string | null;
  title: string;
  source: string;
  unit: string;
  commodity: string;
  metric: string;
  period: string;
  previous: unknown;
  current: unknown;
  kind: string;
  first_seen_at: string;
  publication_date: string | null;
  source_updated_at?: string | null;
  availability_quality: string
}
export interface MarketContextData {
  schema_version: number;
  prepared_at: string | null;
  series: ContextSeries[];
  outlooks: Outlook[];
  industrial_comparison?: {
    date: string;
    industrial: number | null;
    vehicle_miles: number | null
  }[];
  revisions: ContextRevision[];
  methodology: string
}
