import type { EnergySeries } from './energy'

export type InventorySeries = EnergySeries & { ownership: string; measure: string; definition: string; acquisition?: string | null }
export type Inventories = {
  schema_version: number; published_at: string; methodology: string
  regions: Array<{ name: string; countries: string[]; configured_countries: string[]; series_ids: string[] }>
  series: InventorySeries[]
  source_terms: Array<{ source: string; reason: string; terms: string }>
  access: Array<{ source: string; collecting: boolean; url: string; terms: string; checked: string; history: string; frequency: string; reason: string }>
}
