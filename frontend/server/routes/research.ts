import { resolve } from 'node:path'
import type { MarketPulseResponse, PulseHorizon } from '../../shared/types/marketPulse'
import { loadMarketIntel, postMarketIntel } from '../research/marketIntelligence'
import { loadRiskIntel } from '../research/riskIntel'
import { loadSteo } from '../energy/steo'
import { loadOpec } from '../energy/opec'
import { loadPricing } from '../markets/pricing'
import { loadMacro } from '../macro/macro'
import { assertEventsAccess, handleEvents, isEventsPath } from '../research/events'
import { loadWhatChanged } from '../research/whatChanged'
import { loadMarketSignals } from '../research/marketSignals'
import { intelligenceView, loadMarketPulse, parseHorizon } from '../research/marketPulse'
import { createPulseCache, sourceVersion } from '../research/pulseCache'
import { loadInventoryIntel } from '../research/inventoryIntel'
import { loadPositioningModel } from '../research/positioningModel'
import { quantLab } from '../research/quantlab'
import { savedResearch } from '../research/savedResearch'
import { backtestRuns, savedStrategies } from '../research/strategies'
import { signalResearch, type ResearchExtension } from '../research/signals'
import { loadPositioningResearch } from '../research/positioningResearch'
import { loadInventoryHedger } from '../options/inventoryHedger'
import { loadMarketStructure } from '../research/marketStructure'
import { loadTradingSignals } from '../research/tradingSignals'
import { loadSupplyDemand } from '../research/supplyDemand'
import { loadReleaseCalendars } from '../operations/dataSources'
import { readJsonBody } from '../infra/httpRequest'
import { loadEia, loadNormalizedCot, loadRigs } from '../catalog/catalogData'
import { withResponsePolicy, type Route } from './types'

export function researchRoutes(repoRoot: string, frontendRoot: string, extensions: () => ResearchExtension[] = () => []): Route[] {
  const signals = signalResearch(repoRoot, extensions)
  const saved = savedResearch(repoRoot)
  const strategies = savedStrategies(repoRoot)
  const backtests = backtestRuns(repoRoot)
  // Market Pulse summaries: one shared computation per horizon and a last-known-good summary per horizon
  // (stale-while-revalidate). Stored under state/market_pulse/, keyed by the summary code version.
  const pulseCache = createPulseCache<MarketPulseResponse>({
    dir: resolve(repoRoot, 'state/market_pulse'),
    version: sourceVersion(resolve(frontendRoot, 'server/research/marketPulse.ts'), frontendRoot),
    // A summary in which the saved assessment or any engine failed to load (status 'unavailable': a transient engine or
    // Python failure) is shown, but never kept as last-known-good. 'partial' and 'stale' describe the data and are kept.
    complete: pulse => pulse.assessment != null && !pulse.quality.sources.some(s => s.status === 'unavailable'),
    compute: (horizon, signal) => loadMarketPulse({
      whatChanged: () => loadWhatChanged(repoRoot, { eia: id => loadEia(id, signal), cot: id => loadNormalizedCot(id, signal) }, { window: 'latest' }, signal),
      signals: params => loadMarketSignals(repoRoot, 'ranked', new URLSearchParams(params), undefined, signal),
      events: () => handleEvents(repoRoot, 'GET', '/api/events/upcoming', new URLSearchParams({ limit: '10' }), undefined, undefined, signal),
      contracts: () => loadPricing(repoRoot, null, 'contracts'),
      opec: () => loadOpec(repoRoot),
      steo: () => loadSteo(repoRoot),
      steoRelease: vintage => loadSteo(repoRoot, vintage),
      rigs: async () => (await loadRigs(signal)).points.at(-1)?.date ?? null,
      inventory: () => loadInventoryIntel(repoRoot, 'signals', new URLSearchParams(), undefined, signal),
      internationalInventories: () => loadInventoryIntel(repoRoot, 'jodi_basket', new URLSearchParams(), undefined, signal),
      supplyDemand: () => loadSupplyDemand(repoRoot, 'signals', new URLSearchParams(), undefined, signal),
      marketStructure: () => loadMarketStructure(repoRoot, 'signals', new URLSearchParams(), undefined, signal),
      tradingSignals: () => loadTradingSignals(repoRoot, 'pulse', new URLSearchParams({ horizon }), undefined, signal),
      releases: () => handleEvents(repoRoot, 'GET', '/api/events/releases', new URLSearchParams(), undefined, undefined, signal),
      releaseCalendars: () => loadReleaseCalendars(repoRoot)
    }, { horizon: horizon as PulseHorizon, signal })
  })

  return [
    ...withResponsePolicy('/api/positioning-research/', 'gzip', [
      {
        path: ['/api/positioning-research', '/api/positioning-research/curve'], method: 'GET', methodError: 'Positioning research supports GET only',
        handle: async ({ url, ok, signal }) => ok(await loadPositioningResearch(repoRoot, url.pathname.endsWith('/curve') ? 'curve' : 'study', url.searchParams, undefined, signal))
      },
    ]),
    ...withResponsePolicy('/api/inventory-hedger/', 'gzip', [
      {
        path: ['/api/inventory-hedger', '/api/inventory-hedger/curve'], method: 'GET', methodError: 'Inventory-hedger study supports GET only',
        handle: async ({ url, ok, signal }) => ok(await loadInventoryHedger(repoRoot, url.pathname.endsWith('/curve') ? 'curve' : 'study', url.searchParams, undefined, signal))
      },
    ]),
    {
      prefix: '/api/market-signals/',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadMarketSignals(
        repoRoot,
        suffix,
        url.searchParams, undefined, signal
      ))
    },
    {
      prefix: '/api/inventory-intel/', response: 'gzip',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadInventoryIntel(
        repoRoot, suffix, url.searchParams, undefined, signal
      ))
    },
    {
      path: '/api/positioning-model',
      handle: async ({ url, ok, signal }) => ok(await loadPositioningModel(repoRoot, url.searchParams, undefined, undefined, signal))
    },
    {
      path: '/api/quantlab', method: 'GET', methodError: 'QuantLab supports GET only',
      handle: async ({ url, reply, signal }) => {
        const result = await quantLab(repoRoot, url.searchParams, undefined, undefined, signal)
        return reply(result.status, result.data)
      }
    },
    {
      path: '/api/quantlab/cl-options/coverage', method: 'GET', response: 'gzip',
      handle: async ({ url, reply, signal }) => {
        const result = await quantLab(repoRoot, url.searchParams, 'coverage', undefined, signal)
        return reply(result.status, result.data)
      }
    },
    {
      path: '/api/quantlab/cl-options/rerun', method: 'POST', response: 'gzip',
      handle: async ({ req, reply }) => {
        const result = await quantLab(repoRoot, new URLSearchParams(), 'rerun', await readJsonBody(req))
        return reply(result.status, result.data)
      }
    },
    {
      path: '/api/quantlab/saved', methods: ['GET', 'POST'], response: 'gzip',
      handle: async ({ url, req, method, reply, signal }) => {
        const params = url.searchParams
        if (method === 'POST' && !params.size) {
          const result = await quantLab(repoRoot, params, 'save', await readJsonBody(req))
          return reply(result.status, result.data)
        }
        if (method === 'GET' && (!params.size || (params.has('id')
          && [...params.keys()].every(key => key === 'id' || key === 'replay')
          && (!params.has('replay') || params.get('replay') === '1')))) {
          const action = !params.size ? 'list' : params.has('replay') ? 'replay' : 'load'
          const result = await quantLab(repoRoot, params, action, undefined, signal)
          return reply(result.status, result.data)
        }
        return reply(400, { error: 'Invalid saved QuantLab query' })
      }
    },
    {
      path: '/api/quantlab/strategies', methods: ['GET', 'POST'], response: 'gzip',
      handle: async ({ req, method, reply }) => method === 'POST'
        ? reply(201, await strategies.create(await readJsonBody(req, 64 * 1024))) : reply(200, { saved: await strategies.list() })
    },
    {
      prefix: '/api/quantlab/strategies/', methods: ['PATCH', 'DELETE'],
      handle: async ({ req, method, suffix, ok }) => ok(
        method === 'PATCH' ? await strategies.update(suffix, await readJsonBody(req, 64 * 1024)) : await strategies.remove(suffix)
      )
    },
    {
      path: '/api/quantlab/backtests', method: 'GET', response: 'gzip',
      handle: async ({ ok }) => ok({ runs: await backtests.list() })
    },
    {
      prefix: '/api/quantlab/backtests/', methods: ['GET', 'DELETE'], response: 'gzip',
      handle: async ({ method, suffix, ok }) => ok(method === 'DELETE' ? await backtests.remove(suffix) : await backtests.load(suffix))
    },
    {
      path: '/api/quantlab/signals', method: 'GET', response: 'gzip',
      handle: async ({ ok, signal }) => ok(await signals.catalog(signal))
    },
    {
      path: '/api/quantlab/signals/instruments', method: 'GET', response: 'gzip',
      handle: async ({ ok, signal }) => ok(await signals.instruments(signal))
    },
    {
      path: '/api/quantlab/signals/bars', method: 'POST', response: 'gzip',
      handle: async ({ req, ok, signal }) => ok(await signals.bars(await readJsonBody(req), signal))
    },
    {
      path: '/api/quantlab/signals/saved', methods: ['GET', 'POST'], response: 'gzip',
      handle: async ({ req, method, reply }) => method === 'POST'
        ? reply(201, await saved.create(await readJsonBody(req, 64 * 1024))) : reply(200, { saved: await saved.list() })
    },
    {
      prefix: '/api/quantlab/signals/saved/', methods: ['PATCH', 'DELETE'],
      handle: async ({ req, method, suffix, ok }) => ok(
        method === 'PATCH' ? await saved.rename(suffix, await readJsonBody(req)) : await saved.remove(suffix)
      )
    },
    {
      prefix: '/api/quantlab/signals/occurrences/', method: 'GET',
      handle: async ({ res, suffix }) => {
        const body = await signals.occurrences(suffix)
        res.setHeader('Content-Type', 'text/csv; charset=utf-8')
        res.setHeader('Content-Disposition', `attachment; filename="occurrences-${suffix.slice(0, 12)}.csv"`)
        res.end(body)
      }
    },
    {
      prefix: '/api/quantlab/signals/jobs/', methods: ['GET', 'DELETE'], response: 'gzip',
      handle: ({ method, suffix, ok }) => ok(method === 'DELETE' ? signals.cancel(suffix) : signals.job(suffix))
    },
    {
      prefix: '/api/quantlab/signals/', methods: ['POST'], response: 'gzip',
      handle: async ({ req, suffix, reply }) => reply(202, signals.start(suffix, await readJsonBody(req, 64 * 1024)))
    },
    {
      prefix: '/api/risk-intel/', method: 'GET', methodError: 'Risk intelligence supports GET only',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadRiskIntel(repoRoot, suffix, url.searchParams, undefined, signal))
    },
    {
      prefix: '/api/market-structure/', response: 'gzip',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadMarketStructure(
        repoRoot, suffix, url.searchParams, undefined, signal
      ))
    },
    {
      prefix: '/api/trading-signals/', method: 'GET', methodError: 'Trading signals support GET only',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadTradingSignals(repoRoot, suffix, url.searchParams, undefined, signal))
    },
    {
      prefix: '/api/supply-demand/', response: 'gzip',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadSupplyDemand(
        repoRoot, suffix, url.searchParams, undefined, signal
      ))
    },
    {
      path: ['/api/market-pulse', '/api/intelligence'],
      handle: async ({ url, reply, signal }) => {
        const horizon = parseHorizon(url.searchParams.get('horizon'))
        if (!horizon) return reply(400, { error: 'horizon must be short, swing or long' })
        // ?cached=1: the last-known-good summary of this horizon as computed (or null), at once; also starts a
        // fresh computation, which every concurrent request for the horizon shares (server/pulseCache.ts).
        if (url.pathname === '/api/market-pulse' && url.searchParams.get('cached') === '1') {
          if (url.searchParams.get('refresh') !== '0') void pulseCache.fresh(horizon).catch(() => undefined)
          return reply(200, await pulseCache.cached(horizon))
        }
        const pulse = await pulseCache.fresh(horizon, signal)
        return reply(200, url.pathname === '/api/intelligence' ? intelligenceView(pulse) : pulse)
      }
    },
    {
      path: '/api/what-changed',
      handle: async ({ url, ok, signal }) => ok(await loadWhatChanged(
        repoRoot,
        {
          eia: id => loadEia(id, signal),
          cot: id => loadNormalizedCot(id, signal)
        },
        { window: url.searchParams.get('window') === 'today' ? 'today' : 'latest' }, signal
      ))
    },
    {
      matches: isEventsPath, methods: 'ANY',
      handle: async ({ url, req, method, reply, signal }) => {
        assertEventsAccess(url.pathname, req.socket?.remoteAddress)
        return reply(200, await handleEvents(repoRoot, method, url.pathname, url.searchParams,
          method === 'POST' ? await readJsonBody(req) : {}, undefined, signal))
      }
    },
    {
      prefix: '/api/macro/', response: 'gzip', method: 'GET',
      handle: async ({ url, reply, signal }) => {
        const result = await loadMacro(
          repoRoot,
          url, signal
        )
        return reply(result.status,
          result.body
        )
      }
    },
    {
      prefix: '/api/market-intelligence/', methods: ['GET', 'HEAD', 'POST'],
      handle: async ({ url, req, reply, ok, suffix, signal }) => {
        const endpoint = suffix
        if (req.method === 'POST') {
          return reply(200, await postMarketIntel(repoRoot, endpoint, await readJsonBody(req)))
        }
        return ok(await loadMarketIntel(repoRoot, endpoint, url.searchParams, signal))
      }
    },
  ]
}
