// Shape of /api/jodi-product-trade (frontend/server/jodiProductTrade.ts).
import type { SeriesMeta } from './data'

export type ProductCode = 'TOTPRODS' | 'LPG' | 'NAPHTHA' | 'GASOLINE' | 'KEROSENE' | 'JETKERO' | 'GASDIES' | 'RESFUEL' | 'ONONSPEC'

export type ProductGroup = {
  code: ProductCode
  name: string
  /** total: the source total; group: a component of TOTPRODS; of-which: a subset of another group. */
  role: 'total' | 'group' | 'of-which'
  parent?: ProductCode
  definition: string
}

export type ProductTradePoint = {
  date: string
  period: string
  imports: number | null
  exports: number | null
  /** imports - exports; null unless both flows are reported for the month. */
  net: number | null
  importsAssessment: number | null
  exportsAssessment: number | null
}

export type ProductTradeCountry = {
  code: string
  name: string
  firstPeriod: string
  lastPeriod: string
  /** Months with a numeric TOTPRODS import or export observation. */
  reportedMonths: number
  products: ProductCode[]
}

export type ProductTradeRow = {
  code: ProductCode;
  name: string;
  role: ProductGroup['role'];
  imports: number | null;
  exports: number | null;
  net: number | null
}

export type ProductTradeResponse = {
  meta: SeriesMeta & {
    product: ProductCode
    productName: string
    unitLabel: string
    datasetFirstPeriod: string | null
    datasetLastPeriod: string | null
    latestReportedPeriod: string | null
    sourceLastModified: string | null
  }
  countries: ProductTradeCountry[]
  products: ProductGroup[]
  points: ProductTradePoint[]
  breakdown: { period: string; rows: ProductTradeRow[] } | null
}
