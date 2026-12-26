// Shape of /api/south-america-production-exports (server/southAmericaProductionExports.ts). Volumes are kb/d; the
// panel shows mb/d on the charts and kb/d for changes.
import type { CountryMonth, CountrySummary } from '../lib/southAmericaProductionExports'

export type ProductionExportsInput = { name: string; path: string; newestPeriod: string | null }

export type SouthAmericaProductionExports = {
  title: string
  unit: 'kb/d'
  firstPeriod: string
  countries: Array<CountrySummary & { crossCheckLabel: string; rows: CountryMonth[] }>
  inputs: ProductionExportsInput[]
  notes: string[]
  generatedAt: string
}
