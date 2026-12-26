// Shape of /api/ei-oil-trade (frontend/server/eiOilTrade.ts), from energy_institute/oil_trade.py.

export type EiTradeDatasetId = 'movements' | 'area_trade' | 'inter_area'
export type EiTradeProduct = 'crude_and_products' | 'crude_and_condensate' | 'refined_products'
export type EiTradeUnit = 'Mt' | 'kb/d'

export type EiTradeArea = {
  label: string
  /** country: one country is the whole trade area; residual: complement of the areas listed beside it. */
  kind: 'country' | 'region' | 'residual' | 'world'
  country?: string
}

export type EiTradeRecord = {
  dataset: EiTradeDatasetId
  year: number
  product: EiTradeProduct
  unit: EiTradeUnit
  /** Published value; null for "n/a" and for same-area cells, where intra-area trade is excluded. */
  value: number | null
  raw_value: number | string | null
  source_label: string
  /** movements and area_trade: annual imports into or exports from one area. */
  flow?: 'imports' | 'exports'
  area?: string
  footnote?: string
  /** inter_area: origin area to destination area. */
  origin?: string
  destination?: string
  destination_label?: string
  intra_area_excluded?: true
  original_unit?: string
}

export type EiTradeDataset = {
  sheet: string
  title: string
  relationship: string
  notes: string[]
  unit?: EiTradeUnit
  units?: EiTradeUnit[]
  original_unit?: string
  first_year?: number
  last_year?: number
  years?: number[]
  year?: number
  product?: EiTradeProduct
  products?: EiTradeProduct[]
  title_note?: string
}

export type EiOilTradeResponse = {
  meta: {
    source: string
    edition: number | null
    frequency: 'annual'
    sourceUrl: string
    rawSha256: string
    processedAt: string | null
    availability: string
    commonNotes: string
    limitations: string[]
    reconciledCells: number
    totalRecords: number
  }
  areas: Record<string, EiTradeArea>
  products: Record<EiTradeProduct, string>
  datasets: Record<EiTradeDatasetId, EiTradeDataset>
  records: EiTradeRecord[]
}
