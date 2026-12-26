/** @deprecated as a classifier: describes movement only. Canonical bullish/bearish labels come from the
 * oil-market assessment (AssessmentBadge, /api/oil-market/labels). */
import type { SeriesDescription, TimePoint } from '../../shared/types/data'
import type { SeriesDefinition } from '../../shared/config/seriesMetadata'
import { currentStats, latestSeasonalDeviation } from '../../shared/lib/stats'
import { formatValue, ordinalPercentile } from '../../shared/lib/format'

// Deprecated: this module used to derive bullish/bearish labels from the sign of the latest change.
// Those labels could contradict the oil-market assessment (assessment/), which is the canonical
// source for market-state labels. It now only describes movement; see AssessmentBadge for labels.

export function movementLabel(description: SeriesDescription) {
  return { rising: 'Rising', falling: 'Falling', unchanged: 'Unchanged', unavailable: 'No data' }[description.movement]
}

export function describeSeries(points: TimePoint[], definition: SeriesDefinition): SeriesDescription {
  const stats = currentStats(points)
  if (!stats) return { movement: 'unavailable', extreme: 'none', reasons: ['No usable observations are available.'] }
  const reasons: string[] = []
  const movement: SeriesDescription['movement'] = stats.change == null || stats.change === 0 ? (stats.change == null ? 'unavailable' : 'unchanged') : stats.change > 0 ? 'rising' : 'falling'
  if (stats.change != null) reasons.push(`${definition.shortName} ${stats.change > 0 ? 'rose' : stats.change < 0 ? 'fell' : 'was unchanged'} ${formatValue(
    Math.abs(stats.change),
    definition.unit
  )} in the latest observation.`)
  const seasonal = definition.supportsSeasonality ? latestSeasonalDeviation(points) : null
  if (seasonal != null) reasons.push(`The latest level is ${formatValue(
    Math.abs(seasonal),
    definition.unit
  )} ${seasonal < 0 ? 'below' : 'above'} its five-year seasonal average.`)
  if (stats.percentile5y != null) reasons.push(`The current level is in the ${ordinalPercentile(stats.percentile5y)} of the last five years.`)
  const extreme = stats.percentile5y != null && (stats.percentile5y >= 95 || stats.percentile5y <= 5)
    ? 'very_high'
    : stats.percentile5y != null && (stats.percentile5y >= 90 || stats.percentile5y <= 10) ? 'high' : 'none'
  return { movement, extreme, reasons }
}
