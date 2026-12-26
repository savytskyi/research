// Response shapes of /api/supply-demand (supply_demand/api.py). Rates are kb/d unless a field says otherwise.
import type { EngineMethodology } from './intelligence.ts'

export type Direction = 'tightening' | 'loosening' | 'no_clear_direction' | 'unknown'
export type BalanceState = 'deficit' | 'surplus' | 'within_uncertainty' | 'unknown'
export type Effect = 'tightening' | 'loosening' | 'neutral'
export type Unavailable = { available: false; reason: string | null }

export type WorldSummary = {
  available: true
  kind: 'supply' | 'demand'
  code: string
  label: string
  period: string
  value: number
  previous: { period: string; value: number | null }
  mom: number | null
  yoy: number | null
  yoy_pct: number | null
  lag_months: number
  recent_estimate: boolean
  range: { years: number; start: string | null; minimum: number | null; maximum: number | null; percentile: number | null; n: number }
  mom_percentile: number | null
  yoy_percentile: number | null
  seasonal: { norm: number | null; deviation: number | null; years: number; basis: string }
  source: string
  released: string
  history: { releases: number; oldest: string | null; newest: string | null; note: string }
}

export type BlockRow = { id: string; label: string; code: string; value: number | null; mom: number | null; yoy: number | null
  mom_share: number | null; yoy_share: number | null; period?: string | null; note?: string | null }

export type Groups = { rows: BlockRow[]; warnings: string[]; classification_supported: Record<string, boolean>; period: string
  classification_note: string[] }

export type RevisionLag = { lag: number; n: number; median_abs: number; p90_abs: number }

export type BalanceRow = {
  period: string
  status: 'reported' | 'forecast'
  steo_status: string | null
  demand_status: string | null
  previous_reported: boolean
  lag_months: number
  supply: number
  demand: number
  balance: number
  revision_vs_previous: number | null
  uncertainty: number | null
  uncertainty_p90: number | null
  reported_oecd_build: number | null
  residual_build: number | null
  oecd_stock_change: number | null
}

export type Balance = {
  available: true
  period: string
  rows: BalanceRow[]
  avg3: number
  prior_avg3: number
  change: number
  uncertainty_avg3: number | null
  direction: Exclude<Direction, 'unknown'>
  state: Exclude<BalanceState, 'unknown'>
  direction_margin: number
  last3: string[]
  prior3: string[]
  oecd_avg3: number | null
  oecd_agreement: 'same_direction' | 'opposite_direction' | null
  revisions: RevisionLag[]
  source: string
  released: string
  rule: string
  coverage: string[]
  caveat: string
}

export type WaterfallStep = {
  id: string
  label: string
  type: 'total' | 'increase' | 'decrease'
  value: number
  kind?: 'country' | 'other' | 'aggregate' | 'grouped'
  share?: number | null
  members?: string[]
}

export type Waterfall = {
  available: true
  kind: 'supply' | 'demand'
  basis: 'mom' | 'yoy'
  start: string
  end: string
  start_value: number
  end_value: number
  change: number
  gross_increases: number
  gross_decreases: number
  steps: WaterfallStep[]
  warnings: string[]
  source: string
  note: string
}

export type SteoCountry = {
  iso2: string
  country: string
  region: string
  opec: boolean
  opecplus: 'subject' | 'exempt' | 'other' | null
  period: string
  value: number
  mom: number | null
  yoy: number | null
  mom_share: number | null
  yoy_share: number | null
  percentile: number | null
  sample: number
  sample_start: string | null
  source: string
  definition: string
  lag_months: number
}

export type EiaCountry = {
  iso2: string
  country: string
  region: string | null
  series: string
  period: string
  value: number
  mom: number | null
  yoy: number | null
  mom_share: number | null
  yoy_share: number | null
  percentile: number | null
  sample: number
  recorded_at: string
  source: string
}

export type EiaContributions = ({
  available: true
  period: string
  world: number
  world_mom: number | null
  world_yoy: number | null
  sum_of_countries: number
  unallocated: number
  rows: EiaCountry[]
  note: string
} | Unavailable) & { label: string }

export type SpareCapacity = ({ available: true; period: string; value: number; mom: number | null; yoy: number | null; capacity: number | null
  crude: number | null; minimum: number; maximum: number; history_start: string; source: string; label: string; note: string }) | Unavailable

export type MomrCountry = {
  country: string
  iso2: string | null
  opec_member: boolean
  value: number | null
  change: number | null
  published_change: number | null
  share_of_doc_change: number | null
  direct: number | null
  direct_status: 'reported' | 'not reported' | 'footnoted (excluded)' | null
  direct_minus_secondary: number | null
  target: number | null
  deviation: number | null
  target_status: string
}

export type Momr = ({
  available: true
  vintage: string
  released: string
  period: string
  months: string[]
  totals: Record<'Total OPEC' | 'Total Non-OPEC DoC' | 'Total DoC', { value: number; change: number | null } | null>
  countries: MomrCountry[]
  quotas: { available: boolean; countries: number; reason: string | null; total_deviation: number | null; note: string }
  notes: string[]
  url: string | null
  licensing: string | null
  unit: string
  definition: string
}) | Unavailable

export type ExportRow = { iso2: string; country: string } & ({ available: true; period: string; production: number; exports: number; stale: boolean
  export_share: number | null; production_change: number | null; exports_change: number | null } | Unavailable)

export type CrudeAgreement = {
  iso2: string
  country: string
  opec: boolean
  period: string
  values: Record<string, number>
  latest: Record<string, { period: string; value: number }>
  spread: number
  spread_pct: number | null
  sources: number
}

export type Agreement = {
  world_supply: { available: boolean; rows: Array<{ period: string; steo: number; eia_international: number; difference: number; steo_status: string | null }>
    comparability: string; explanation: string; reason: string | null }
  world_demand: { available: boolean; rows: Array<{ period: string; steo: number; opec: number; difference: number; steo_basis: string; opec_basis: string }>
    comparability?: string; explanation?: string; opec_vintage?: string; reason: string | null }
  crude: CrudeAgreement[]
  definitions: Array<{ id: string; label: string; definition: string }>
  not_compared: Array<{ label: string; reason: string }>
}

export type SdSignal = {
  id: string
  title: string
  change: number | null
  unit: string
  percentile: number | null
  score: number | null
  tier: 'high' | 'medium' | 'low'
  effect: Effect
  detail: string
  period: string
  source: string
  link: string
  kind: 'supply' | 'demand' | 'balance' | 'revision' | 'country' | 'opec'
  /** Value after and before the change (for the seasonal signal: the change and its norm). */
  current: number | null
  previous: number | null
}

export type SourceStatus = { id: string; label: string; status: 'ok' | 'stale' | 'unavailable'; latest?: string; released?: string
  observation?: string; age_days?: number; detail?: string | null; link?: string }

export type SteoHistoryCoverage = {
  eligible_editions: number
  included_editions: number
  excluded_editions: Array<{ vintage: string; file: string; reason: string }>
}

export type SupplyDemandOverview = {
  generated_at: string
  as_of: string
  point_in_time: boolean
  release: { vintage: string; released: string; history_end: string; source: string | null }
  reading: { direction: Direction; state: BalanceState; text: string }
  supply: { world: WorldSummary | Unavailable; regions: BlockRow[]; groups: Groups }
  demand: { world: WorldSummary | Unavailable; blocs: BlockRow[] }
  balance: Balance | (Unavailable & { rows?: BalanceRow[] })
  waterfalls: Record<'supply_mom' | 'supply_yoy' | 'demand_mom' | 'demand_yoy', Waterfall | Unavailable>
  contributions: {
    steo: { available: boolean; rows: SteoCountry[]; period: string; label: string; note: string }
    eia_international: Record<'total_liquids' | 'crude_and_condensate', EiaContributions>
  }
  opec: { groups: Groups; spare_capacity: SpareCapacity; momr: Momr; exports: ExportRow[]; exports_note: string }
  agreement: Agreement
  signals: SdSignal[]
  sources: SourceStatus[]
  steo_history_coverage: SteoHistoryCoverage
  warnings: string[]
  caveat: string
}

export type CountrySeries = { id: string; label: string; points: Array<{ period: string; value: number; status?: string }> }

export type SupplyDemandCountry = {
  iso2: string
  name: string
  opec: boolean | null
  opecplus: string | null
  region: string | null
  release: string
  contribution: SteoCountry | null
  unit: string
  series: CountrySeries[]
  definitions: Array<{ id: string; label: string; definition: string }>
  note: string
}

/** Compact `signals` endpoint used by Market Pulse. */
export type SupplyDemandSignals = {
  as_of: string
  link: string
  release: { vintage: string; released: string; history_end: string }
  direction: Direction
  state: BalanceState
  text: string
  balance: { avg3: number; prior_avg3: number; change: number; uncertainty: number | null; period: string } | null
  supply: { period: string; value: number; mom: number | null; yoy: number | null } | null
  demand: { period: string; value: number; mom: number | null; yoy: number | null; seasonal_deviation: number | null } | null
  signals: SdSignal[]
  sources: SourceStatus[]
  steo_history_coverage?: SteoHistoryCoverage
  warnings?: string[]
  caveat: string
  /** How the balance direction and state are built and calibrated (editorial thresholds). */
  methodology?: EngineMethodology
}
