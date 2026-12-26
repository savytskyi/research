/**
 * Human-readable COT positioning terms. Presentation only: it never changes values, percentiles, thresholds or the
 * state identifiers (extended_high / extended_low, crowdedLong / crowdedShort) that callers compute.
 *
 * Four separate dimensions, never conflated:
 *   direction  - the sign of the net position: net long / net short / flat
 *   level      - where net exposure sits in its own history (percentile): historically high / low
 *   flow       - what drove this week's net change: longs added, short covering, long liquidation, new shorts
 *   crowding   - the contrarian risk that follows from an extreme level
 * A low percentile means net exposure is low for this market, not that the position is net short.
 */

type Num = number | null | undefined
const finite = (value: Num): value is number => typeof value === 'number' && Number.isFinite(value)
const cap = (text: string) => `${text[0].toUpperCase()}${text.slice(1)}`

export type NetDirection = 'net long' | 'net short' | 'flat'
export type LevelExtreme = 'high' | 'low' | null

export function netDirection(net: number): NetDirection {
  return net > 0 ? 'net long' : net < 0 ? 'net short' : 'flat'
}

/** "Net long 21,728 contracts" / "Net short 4,100 contracts" / "Flat". */
export function netPositionText(net: Num, unit = 'contracts'): string {
  if (!finite(net)) return 'Net position unavailable'
  if (net === 0) return 'Flat (longs equal shorts)'
  return `${cap(netDirection(net))} ${Math.round(Math.abs(net)).toLocaleString('en-US')} ${unit}`
}

/** Historical level of net exposure, worded from the actual sign of the net position. */
export function netLevelLabel(net: Num, extreme: LevelExtreme): string {
  if (!extreme) return 'Normal range'
  if (!finite(net) || net === 0) return extreme === 'high' ? 'Historically high net exposure' : 'Historically low net exposure'
  if (net > 0) return extreme === 'high' ? 'Historically high net length' : 'Historically low net length'
  // Net short: a low net percentile is a large net short; a high one is a small net short.
  return extreme === 'high' ? 'Historically small net short' : 'Historically large net short'
}

/** Direction plus level, e.g. "Net long · Historically low net length". */
export function positioningLabel(net: Num, extreme: LevelExtreme): string {
  return `${finite(net) ? cap(netDirection(net)) : 'Net position unavailable'} · ${netLevelLabel(net, extreme)}`
}

/** Contrarian risk that follows from an extreme net level, without implying the direction of the position. */
export function crowdingRiskText(net: Num, extreme: LevelExtreme): string {
  if (!extreme) return 'No crowding extreme is active.'
  if (net === 0) return `Longs equal shorts. ${netLevelLabel(net, extreme)} relative to history.`
  if (extreme === 'high') {
    return finite(net) && net < 0
      ? 'Net short exposure is historically small: little short covering is left to fuel a rally.'
      : 'Net length is historically high and crowded, increasing long-liquidation risk.'
  }
  return finite(net) && net > 0
    ? 'Net length is historically low. Further long liquidation remains possible, while short covering or renewed buying could amplify an upside move.'
    : 'Net short exposure is historically large and crowded, increasing short-covering risk.'
}

export type WeeklyFlow = 'longs_added' | 'short_covering' | 'long_liquidation' | 'new_shorts' | 'mixed_increase' | 'mixed_decrease' | 'unchanged' | 'unknown'

/** Share of the net change one side must explain to be called the predominant driver. */
export const PREDOMINANT_SHARE = 2 / 3

/**
 * What drove the weekly net change. Net change = change in longs - change in shorts; each side's contribution in the
 * direction of the net change is compared. Without both legs, only the net direction is known. An explicit null
 * net change marks the comparison as unavailable.
 */
export function weeklyFlow(longChange: Num, shortChange: Num, netChange?: Num): WeeklyFlow {
  const net = netChange === undefined && finite(longChange) && finite(shortChange) ? longChange - shortChange : netChange
  if (!finite(net)) return 'unknown'
  if (net === 0) return 'unchanged'
  if (!finite(longChange) || !finite(shortChange)) return 'unknown'
  const sign = net > 0 ? 1 : -1
  const fromLongs = Math.max(0, sign * longChange)
  const fromShorts = Math.max(0, -sign * shortChange)
  const total = fromLongs + fromShorts
  if (total === 0) return net > 0 ? 'mixed_increase' : 'mixed_decrease'
  if (fromLongs / total >= PREDOMINANT_SHARE) return net > 0 ? 'longs_added' : 'long_liquidation'
  if (fromShorts / total >= PREDOMINANT_SHARE) return net > 0 ? 'short_covering' : 'new_shorts'
  return net > 0 ? 'mixed_increase' : 'mixed_decrease'
}

const FLOW_LABELS: Record<WeeklyFlow, string> = {
  longs_added: 'Longs added',
  short_covering: 'Short covering',
  long_liquidation: 'Long liquidation',
  new_shorts: 'New shorts',
  mixed_increase: 'Longs added and shorts covered',
  mixed_decrease: 'Longs cut and shorts added',
  unchanged: 'Unchanged',
  unknown: 'Net change only'
}

export function weeklyFlowLabel(longChange: Num, shortChange: Num, netChange?: Num): string {
  const flow = weeklyFlow(longChange, shortChange, netChange)
  if (flow !== 'unknown') return FLOW_LABELS[flow]
  const net = finite(netChange) ? netChange : null
  return net == null ? 'No comparable week' : net > 0 ? 'Net exposure increased' : 'Net exposure decreased'
}

/** Kind of COT series from a market-signals title such as "cl_nymex managed money short". */
export function cotSeriesKind(title: string): 'net' | 'long' | 'short' | 'other' {
  const last = title.trim().toLowerCase().split(/\s+/).at(-1)
  return last === 'net' || last === 'long' || last === 'short' ? last : 'other'
}

/**
 * Market-signals positioning_state (extended_high / extended_low) as words. Gross long and short series describe the
 * size of that side, not net direction; net series are worded from the sign of the current value.
 */
export function positioningStateText(state: string | null | undefined, title: string, value: Num, window = '3Y'): string | null {
  const extreme: LevelExtreme = state === 'extended_high' ? 'high' : state === 'extended_low' ? 'low' : null
  if (!extreme) return null
  const word = extreme === 'high' ? 'high' : 'low'
  const kind = cotSeriesKind(title)
  if (kind === 'long') return `Gross longs historically ${word} vs ${window} range`
  if (kind === 'short') return `Gross shorts historically ${word} vs ${window} range`
  if (kind === 'net') {
    const level = netLevelLabel(value, extreme)
    return finite(value) && value !== 0 ? `${cap(netDirection(value))}, ${level.toLowerCase()} vs ${window} range` : `${level} vs ${window} range`
  }
  return `Historically ${word} vs ${window} range`
}
