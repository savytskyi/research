// Shape of /api/global-trade/* (frontend/server/globalTrade.ts). Volumes are JODI kb/d; customs quantities are tonnes.
import type { BilateralPair, Changes, ReportingStatus } from '../lib/globalTrade'
import type { MirrorExporterEntry } from './tradeMirror'

export type TradeMetricKey = 'crude_production' | 'crude_imports' | 'crude_exports' | 'refinery_intake' | 'product_imports' | 'product_exports'

export type MetricDefinition = {
  key: TradeMetricKey
  label: string
  /** JODI product / flow codes, e.g. CRUDEOIL / TOTIMPSB. */
  code: string
  file: string
  definition: string
}

export type TradeCountry = {
  code: string
  name: string
  region: string | null
  inScope: boolean
  /** Latest month with a numeric observation, per metric. */
  latest: Partial<Record<TradeMetricKey, string>>
}

export type RankRow = Changes & {
  /** A value used by the month or its changes is a suspect zero (lib/globalTrade.ts suspectZero); not a mover. */
  zeroFlag: boolean
  code: string
  name: string
  inScope: boolean
  value: number
  assessment: number | null
  note: string | null
}

export type NotRankedRow = { code: string; name: string; inScope: boolean; status: ReportingStatus; lastPeriod: string | null; lastValue: number | null }

export type MetricOverview = {
  definition: MetricDefinition
  month: string
  referenceMonth: string | null
  datasetLastPeriod: string | null
  /** Reporting countries in each of the newest 13 months. */
  monthCounts: Array<{ period: string; count: number }>
  rows: RankRow[]
  notRanked: NotRankedRow[]
  basket: {
    months: number
    endMonth: string
    members: Array<{ code: string; name: string }>
    history: Array<{ period: string; value: number | null }>
    changes: Changes
  }
  coverage: {
    everReported: number;
    current: number;
    lagging: number;
    stale: number;
    scopeMissing: Array<{
      code: string;
      name: string;
      lastPeriod: string | null
    }>
  }
}

export type ManifestFreshness = { checkedAt: string | null; lastModified: string | null }

export type GlobalTradeOverview = {
  meta: { source: string; unit: string; primary: ManifestFreshness; secondary: ManifestFreshness; scope: string[]; notes: string[] }
  countries: TradeCountry[]
  metrics: Record<'crude_imports' | 'crude_exports' | 'product_imports' | 'product_exports', MetricOverview>
}

export type CountrySeries = {
  definition: MetricDefinition
  points: Array<{ period: string; value: number | null; assessment: number | null }>
  firstPeriod: string | null
  lastPeriod: string | null
  /** The metric's ranking month across all countries; status is judged against it. */
  referenceMonth: string | null
  reportedMonths: number
  /** Months in the last five years up to the dataset end without an observation. */
  missingLast5y: number
  note: string | null
}

export type GlobalTradeCountry = {
  meta: { source: string; unit: string; datasetLastPeriod: string | null; primary: ManifestFreshness; secondary: ManifestFreshness }
  country: TradeCountry
  countries: TradeCountry[]
  series: Record<TradeMetricKey, CountrySeries>
}

export type BilateralProduct = { code: string; name: string; class: 'crude' | 'refined'; sources: string[]; definition: string }

export type GlobalTradeBilateral = {
  meta: {
    country: string
    countryName: string
    product: BilateralProduct
    unit: 'tonnes'
    publishedAt: string | null
    sources: Array<{ source: string; measure: string; basis: string; firstPeriod: string; lastPeriod: string; reporters: number }>
    duplicatesDropped: Array<{ kept: string; dropped: string; count: number }>
    notes: string[]
    /** The crude mirror layer's canonical coverage for a priority exporter (crude and condensate only), else null. */
    mirror: Pick<MirrorExporterEntry, 'exporter' | 'name' | 'mirror' | 'direct' | 'blind_spots'> | null
  }
  products: BilateralProduct[]
  countries: Array<{ code: string; name: string }>
  names: Record<string, string>
  /** Canonical pairs (trade_mirror/bilateral.py) involving the country, oriented around it. */
  pairs: BilateralPair[]
  /** The selected country's own published totals (partner = world), never computed. */
  reportedTotals: Array<{ dir: 'in' | 'out'; period: string; t: number; source: string }>
}

export type RelevanceRow = Changes & {
  zeroFlag: boolean
  code: string
  name: string
  value: number
  percentile1: number | null
  percentile12: number | null
  large: boolean
  note: string | null
}

export type RelevanceGroup = {
  key: 'asian_crude_imports' | 'atlantic_crude_exports' | 'refinery_intake' | 'product_exports'
  title: string
  metric: TradeMetricKey
  members: string[]
  month: string
  rows: RelevanceRow[]
  aggregate: { d1: number | null; d1Members: number; d12: number | null; d12Members: number; of: number }
  gaps: Array<{ code: string; name: string; status: ReportingStatus; lastPeriod: string | null }>
  /** Members whose month or comparison months include a suspect zero; excluded from highlights and group changes. */
  suspectZeros: Array<{ code: string; name: string }>
  highlights: string[]
}

export type GlobalTradeRelevance = { meta: { rule: string; notes: string[] }; groups: RelevanceGroup[]; bilateralLimits: string[] }
