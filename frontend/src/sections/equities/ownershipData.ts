import { getJson } from '../../charts/data/adapters.ts'

export type OwnershipCoverage = {
  dataset: '13f' | 'form4' | 'beneficial' | 'short'
  first: string | null
  latest: string | null
  filed_through: string | null
  entities: number
  records: number | null
}

type Owner = { name: string; relationship?: string; title?: string; other?: string }
export type OwnershipRow = {
  [key: string]: string | number | boolean | Owner[] | null | undefined
  manager_cik?: number
  issuer_cik?: number
  cusip?: string
  manager?: string
  issuer?: string
  security_class?: string
  symbol?: string
  accession?: string
  prior_accession?: string
  period?: string
  settlement?: string
  short_shares?: number
  days_to_cover?: number
  owners?: Owner[]
  purchases?: number
  sales?: number
  through?: string
}

export type PositioningMetrics = {
  insider_purchases?: number | null
  insider_sales?: number | null
  insider_through?: string | null
  short_shares?: number | null
  days_to_cover?: number | null
  short_settlement?: string | null
}

export type OwnershipResult = {
  rows?: OwnershipRow[]
  overview?: OwnershipRow[]
  security?: OwnershipRow
  reports?: OwnershipRow[]
  periods?: string[]
  period?: string
  comparison?: string
  total?: number
  mapped?: boolean
  pending?: boolean
  coverage?: OwnershipCoverage[]
  mapped_securities?: number
  metrics?: Record<string, PositioningMetrics>
  long_share_value?: number
  top_five_percent?: number
  sectors?: Array<{ sector: string; value_usd: number; percent: number }>
}

export function loadOwnership(params: Record<string, string>, signal?: AbortSignal) {
  const values = new URLSearchParams(Object.entries(params).filter(([, value]) => value))
  return getJson<OwnershipResult>(`${import.meta.env.BASE_URL}api/equities/ownership?${values}`, signal)
}

export const loadPositioningMetrics = (signal: AbortSignal) => loadOwnership({ view: 'screener' }, signal)
