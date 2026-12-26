import { alignMarkets, buildMarket, categoryPoint, type Alignment, type CategoryLeg, type MarketPositioning } from './positioningCategories.ts'
import { buildAggregates, type Aggregates } from './positioningAggregates.ts'
import { buildFlows, type Flows } from './positioningFlows.ts'
import type { LegId, PositioningView } from './specPositioning.ts'
import type { CotPoint, SeriesResponse } from '../../shared/types/data.ts'

// Derived datasets of the Speculative Oil Positioning panel, built once per loaded report and shared by every section and
// by both pages that render the panel (Market Pulse and the COT overview). Nothing here calculates: it calls the same
// buildMarket / alignMarkets / buildFlows / buildAggregates the sections called before, with the same inputs, and keeps
// the result next to the leg responses it came from.
//  - Key: the object holding one report's leg responses (one per report and page session; see SpecPositioning.tsx), then
//    whether ICE WTI is included, then the market split. A new download is a new object, so it never meets an old result.
//  - WeakMap: when the legs object is no longer referenced, its derived data goes with it.
//  - A failed build is cached as its error message, as each section showed it before.

export type LegResponses = Partial<Record<LegId, SeriesResponse<CotPoint>>>
export type Built<T> = { value: T; error: null } | { value: null; error: string }
export type CategoryMarkets = { wti: MarketPositioning; brent: MarketPositioning; alignment: Alignment }

type Entry = {
  markets: Map<boolean, Built<CategoryMarkets>>
  flows: Map<string, Built<Flows>>
  aggregates: Map<boolean, Built<Aggregates>>
}
const cache = new WeakMap<LegResponses, Entry>()

function entry(legs: LegResponses): Entry {
  let found = cache.get(legs)
  if (!found) cache.set(legs, found = { markets: new Map(), flows: new Map(), aggregates: new Map() })
  return found
}

function remember<K, T>(map: Map<K, Built<T>>, key: K, build: () => T): Built<T> {
  let found = map.get(key)
  if (!found) {
    try {
      found = { value: build(), error: null }
    } catch (error) {
      found = { value: null, error: (error as Error).message }
    }
    map.set(key, found)
  }
  return found
}

/** The legs a section uses, in the loaded order; ICE WTI only when the coverage includes it. */
export function categoryLegs(legs: LegResponses, includeIceWti: boolean): CategoryLeg[] {
  return (Object.keys(legs) as LegId[]).filter(id => legs[id] && (id !== 'ice_wti' || includeIceWti)).map(id => {
    const response = legs[id]!
    return { id, contractUnit: typeof response.meta.contractUnit === 'string' ? response.meta.contractUnit : null, points: response.points.map(categoryPoint) }
  })
}

/** WTI and Brent trader-category weeks and their alignment (positioningCategories.ts), once per legs and coverage. */
export function categoryMarkets(legs: LegResponses, includeIceWti: boolean): Built<CategoryMarkets> {
  return remember(entry(legs).markets, includeIceWti, () => {
    const inputs = categoryLegs(legs, includeIceWti)
    const wti = buildMarket('wti', inputs)
    const brent = buildMarket('brent', inputs)
    return { wti, brent, alignment: alignMarkets(wti, brent) }
  })
}

/** Weekly change decomposition for one market split (positioningFlows.ts). */
export function positioningFlows(legs: LegResponses, includeIceWti: boolean, view: PositioningView): Built<Flows> {
  return remember(entry(legs).flows, `${includeIceWti}:${view}`, () => {
    const markets = categoryMarkets(legs, includeIceWti)
    if (markets.error != null) throw new Error(markets.error)
    const { wti, brent, alignment } = markets.value
    return buildFlows(view, wti, brent, alignment)
  })
}

/** Managed money vs managed money + other reportables, whole basket (positioningAggregates.ts). */
export function positioningAggregates(legs: LegResponses, includeIceWti: boolean): Built<Aggregates> {
  return remember(entry(legs).aggregates, includeIceWti, () => {
    const markets = categoryMarkets(legs, includeIceWti)
    if (markets.error != null) throw new Error(markets.error)
    const { wti, brent, alignment } = markets.value
    return buildAggregates(alignment, [...wti.legs, ...brent.legs])
  })
}
