export const countries: Record<string, string> = {
  US: 'United States', EA: 'Euro area', GB: 'United Kingdom', CN: 'China',
  JP: 'Japan', CA: 'Canada', AU: 'Australia',
}

export type ReleaseEvent = {
  name: string
  country: string
  category: string
  importance: string
  unit: string | null
  dashboard: string | null
  indicator: string | null
}

type Revision = { date: string; value: number | null; unit: string }

export type Release = {
  event: string
  date: string
  scheduled_at: string | null
  publisher_timezone: string | null
  reference: string | null
  title: string | null
  meeting_start: string | null
  source: string
  source_url: string
  tentative: boolean
  actual: number | null
  previous: number | null
  actual_basis?: string
  value_date?: string
  value_unit?: string
  forecast?: { value: number; captured_at: string; source: string; scheduled_at: string }
  surprise?: number
  revisions?: Revision[]
  latest_revision?: Revision
}

export type CalendarPage = {
  updated_at: string | null
  events: Record<string, ReleaseEvent>
  releases: Release[]
  total: number
  unavailable: string[]
}

export function chartLink(event: ReleaseEvent) {
  if (!event.dashboard) return null
  const economy = event.country === 'EA' ? 'Euro area' : event.country
  const search = new URLSearchParams({ economy })
  if (event.indicator) search.set('indicator', event.indicator)
  return `/macro/${event.dashboard}?${search}`
}
