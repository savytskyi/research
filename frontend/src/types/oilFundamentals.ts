type Component = {
  code: string
  label: string
  value: number | null
  seasonal_average: number | null
  seasonal_percentile: number | null
  sample_size: number
  normalized: number | null
  weight: number
  effective_weight: number | null
  contribution: number | null
  reason: string | null
}

type ScorePoint = {
  date: string
  edition: string
  score: number | null
  coverage: number
  contributions: Record<string, number | null>
}

export type IndicatorPoint = {
  date: string
  edition: string | null
  retrieved_at?: string | null
  basis?: string
  value: number | null
  score: number | null
  contribution: number | null
  targets?: string[]
  legs?: string[]
  baseline?: number | null
  deviation?: number | null
  level?: number | null
  sample?: number | null
  reason?: string | null
}

export type OilIndicator = {
  key: string
  label: string
  group: string
  unit: string
  method: string
  current: IndicatorPoint | null
  stale_days: number
  history: IndicatorPoint[]
  basis?: string
  reason?: string | null
  context?: boolean
  forecast_cycle?: boolean
  latest_retained_cycle?: string | null
  baseline_label?: string
  stale?: boolean
  frequency?: 'weekly' | 'monthly' | 'daily'
  release_state?: 'current' | 'awaiting' | 'overdue'
}

export type OilFundamentals = {
  methodology: string
  minimum_coverage: number
  current: {
    week: string | null
    edition: string | null
    basis: string | null
    release_state: 'current' | 'awaiting' | 'overdue' | null
    score: number | null
    coverage: number
    components: Component[]
  }
  history: ScorePoint[]
  indicators: OilIndicator[]
  as_of: string
}

export type NaturalGasFundamentals = Pick<OilFundamentals, 'methodology' | 'indicators' | 'as_of'> & {
  energy_generation: number | null
  incomplete_storage: string[]
}
