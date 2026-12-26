import type { PhysicalRow } from '../../shared/types/physical.ts'
import { freshness } from './physical.ts'

export function satelliteAgeReference(row: PhysicalRow) {
  return row.time_precision === 'year' ? row.observation_end_at : row.observed_at
}

export function satelliteHealth(health: PhysicalRow, source: string, now: number) {
  const observation = freshness(health.latest_observation_at, source === 'flare_context' ? 730 : 3, now)
  const poll = freshness(source === 'gdacs' ? health.feed_published_at : health.last_success_at, 1, now)
  return { observation, poll }
}
