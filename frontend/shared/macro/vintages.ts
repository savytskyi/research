import type { EnergyFrequency, EnergyPoint } from '../types/energy.ts'

export const revisionIndicators = [
  { code: 'GDPC1', label: 'Real GDP' },
  { code: 'UNRATE', label: 'Unemployment rate' },
  { code: 'PAYEMS', label: 'Nonfarm payrolls' },
  { code: 'INDPRO', label: 'Industrial production' },
  { code: 'CPIAUCSL', label: 'Consumer prices' },
  { code: 'RSAFS', label: 'Retail sales' },
  { code: 'CPILFESL', label: 'Core consumer prices' },
  { code: 'HOUST', label: 'Housing starts' },
] as const

export type VintageDefinition = { units: string; frequency: EnergyFrequency; seasonal_adjustment: string; methodology?: string; time_precision?: string }
export type VintagePoint = EnergyPoint & { available: string; publisher_date?: string; available_at?: string; time_precision?: string; edition?: string }
export type Revision = {
  date: string; first: number; first_date: string; latest: number; latest_date: string; delta: number; percent: number | null
}
export type VintageArchive = {
  first_date: string | null
  last_as_of: string | null
  checked_at: string | null
  definition: VintageDefinition | null
  comparable: boolean
  through: string | null
  eras: { start: string; end: string; definition: VintageDefinition }[]
  points: VintagePoint[]
  observations: Revision[]
  recent: Revision[]
  intervals: { available: string; available_at?: string; edition?: string; time_precision?: string; through: string; value: number | null; definition: VintageDefinition | null }[]
}

export function vintageUrl(id: string, generation: number, mode: string, day = '') {
  return `/api/macro/vintages?${new URLSearchParams({ id, generation: String(generation), mode, ...(day ? { day } : {}) })}`
}

export function earlierDefinitions(archive: VintageArchive | undefined) {
  return (archive?.eras ?? []).slice().reverse().filter(era => era.end !== '9999-12-31' &&
    archive?.checked_at && era.end <= archive.checked_at.slice(0, 10))
}
