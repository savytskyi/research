import { createReadCache } from '../../shared/lib/readCache.ts'
import { isEnergyMarket, isEquityMarket, markets, type MarketReturns } from '../../shared/macro/crossAssetMarkets.ts'
import { runChartBarsPython } from '../charts/chartBars.ts'
import { policyFutures, type RateBar } from '../../shared/macro/policy.ts'
import { macroCalendar } from './macroCalendar.ts'
import { energyCountries } from '../energy/energy.ts'
import { energyDb, EnergyNotFound } from '../energy/energyDb.ts'
import { NotPublishedError } from '../infra/notPublished.ts'
import { macroProviderSeries, macroSeries, type MacroCatalog, type MacroSeries } from '../../shared/macro/indicators.ts'
import type { EnergyHistory, EnergySeries } from '../../shared/types/energy.ts'
import { freshness } from '../../shared/lib/energyIntegrity.ts'
import type { VintageArchive } from '../../shared/macro/vintages.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { commitMarker } from '../storage/storagePaths.ts'
import { loadReleaseCalendars } from '../operations/dataSources.ts'

// Keep the assembled catalog for the published generation. Concurrent pages share the
// same provider selection and always use a single publication.
const catalog = createReadCache<MacroCatalog>({ maxEntries: 1 })

export async function macroCatalog(root: string, signal?: AbortSignal): Promise<MacroCatalog> {
  const db = energyDb(root)
  try {
    const { generation } = await db.request<{ generation: number }>('generation', {}, signal)
    return await catalog(JSON.stringify([root, generation]), async shared => {
      const [countries, series] = await Promise.all([
        energyCountries(),
        db.request<MacroSeries[]>('provider_catalog', { providers: macroProviderSeries, generation }, shared),
      ])
      return { generation, countries, series }
    }, signal)
  } catch (error) {
    if (!(error instanceof NotPublishedError)) throw error
    return { generation: null, countries: await energyCountries(), series: [] }
  }
}

export async function macroHistory(root: string, search: URLSearchParams, signal?: AbortSignal): Promise<EnergyHistory | null> {
  const id = search.get('id') || ''
  const generation = Number(search.get('generation'))
  if (!/^[a-f0-9]{32}$/.test(id) || !Number.isSafeInteger(generation) || generation < 1) return null
  try {
    const { payload, item } = await energyDb(root).request<{ payload: EnergyHistory; item: EnergySeries }>(
      'history', { id, generation, compact: true }, signal,
    )
    if (!macroSeries(item) || payload.meta.id !== id || item.id !== id) return null
    return { ...payload, meta: freshness(item, Date.now(), await loadReleaseCalendars(root)) }
  } catch (error) {
    if (error instanceof EnergyNotFound) return null
    throw error
  }
}

async function macroVintages(root: string, search: URLSearchParams, signal?: AbortSignal) {
  const id = search.get('id') || ''
  const generation = Number(search.get('generation'))
  const mode = search.get('mode')
  const day = search.get('day')
  if (!/^[a-f0-9]{32}$/.test(id) || !Number.isSafeInteger(generation) || generation < 1 ||
      !mode || !['asof', 'first', 'original', 'revisions', 'intervals', 'growth'].includes(mode)) {
    return { status: 400, body: { error: 'Invalid vintage selection' } }
  }
  if ((mode === 'asof' || mode === 'intervals' || day != null) &&
      (!day || !/^[1-9]\d{3}-\d{2}-\d{2}$/.test(day) || !Number.isFinite(Date.parse(day)) ||
       new Date(day).toISOString().slice(0, 10) !== day)) {
    return { status: 400, body: { error: 'Choose a valid date (YYYY-MM-DD)' } }
  }
  try {
    const { item, archive } = await energyDb(root).request<{ item: EnergySeries; archive: VintageArchive }>(
      'macro_vintages', { id, generation, mode, day }, signal,
    )
    if (macroSeries(item)) return { status: 200, body: archive }
  } catch (error) {
    if (!(error instanceof EnergyNotFound)) throw error
  }
  return { status: 404, body: { error: 'Macro series not found' } }
}

const returnCache = createReadCache<MarketReturns>({ ttlMs: 5 * 60_000, maxEntries: 32 })

async function marketReturns(root: string, search: URLSearchParams, signal?: AbortSignal) {
  const instrument = search.get('instrument') ?? ''
  if (!Object.hasOwn(markets, instrument)) return { status: 400, body: { error: 'Choose a supported instrument' } }
  if (isEnergyMarket(instrument)) {
    const db = energyDb(root)
    const requested = search.get('generation')
    let generation: number
    if (requested === null) {
      try {
        ({ generation } = await db.request<{ generation: number }>('generation', {}, signal))
      } catch (error) {
        if (!(error instanceof NotPublishedError)) throw error
        const body = await db.request<MarketReturns>('macro_market_returns', { instrument }, signal)
        return { status: 200, body }
      }
    } else {
      generation = Number(requested)
      if (!Number.isSafeInteger(generation) || generation < 1) {
        return { status: 400, body: { error: 'Invalid Energy generation' } }
      }
    }
    const body = await returnCache(JSON.stringify([root, instrument, generation]), shared =>
      db.request<MarketReturns>('macro_market_returns', { instrument, generation }, shared), signal)
    return { status: 200, body }
  }
  const equityStamp = isEquityMarket(instrument)
    ? await fileStamp(await commitMarker(root, 'equities'))
    : null
  const body = await returnCache(JSON.stringify([root, instrument, equityStamp]), shared =>
    runChartBarsPython(['-m', 'backend.markets.macro_market.cross_asset', instrument], root, undefined, shared)
      .then(stdout => JSON.parse(stdout) as MarketReturns), signal)
  return { status: 200, body }
}

export async function loadMacro(root: string, url: URL, signal?: AbortSignal) {
  if (url.pathname === '/api/macro/market-returns') return marketReturns(root, url.searchParams, signal)
  if (url.pathname === '/api/macro/rate-futures') {
    const economy = url.searchParams.get('economy') ?? ''
    if (!Object.hasOwn(policyFutures, economy)) return { status: 404, body: { error: 'Rate futures economy unavailable' } }
    const stdout = await runChartBarsPython(['-m', 'backend.markets.macro_market.rate_futures', ...policyFutures[economy]], root, undefined, signal)
    const result = JSON.parse(stdout) as { ok: true; data: RateBar[] } | { ok: false; error: string }
    if (!result.ok) throw new Error(result.error)
    return { status: 200, body: result.data }
  }
  if (url.pathname === '/api/macro/calendar') return macroCalendar(root, url.searchParams)
  if (url.pathname === '/api/macro/catalog') return { status: 200, body: await macroCatalog(root, signal) }
  if (url.pathname === '/api/macro/vintages') return macroVintages(root, url.searchParams, signal)
  if (url.pathname === '/api/macro/history') {
    const history = await macroHistory(root, url.searchParams, signal)
    if (history) return { status: 200, body: history }
  }
  return { status: 404, body: { error: 'Macro series or endpoint not found' } }
}
