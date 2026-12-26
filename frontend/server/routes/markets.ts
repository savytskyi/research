import { optionsResearchRoutes } from './optionsResearch.ts'
import { runProviderCommand } from '../operations/providerSettings'
import type { cryptoFeed } from '../markets/crypto'
import { aggregateDepthRequest, cryptoOptionsRequest, cryptoRequest, cryptoResearchRequest, derivativeRequest, flowRequest } from '../markets/crypto.ts'
import { COMMODITIES_API, loadCommodities } from '../markets/commodities'
import { loadPricing } from '../markets/pricing'
import { loadOptionsVolatility, loadOptionsVolatilityHistory } from '../options/optionsVolatility'
import { loadOptionsAnalytics } from '../options/optionsAnalytics'
import { handleMarketDepth, isMarketDepthPath } from '../markets/marketDepth'
import { loadWtiXop } from '../markets/wtiXop'
import { loadSeasonality, parseExclude } from '../markets/seasonality'
import { loadWeeklyPrice } from '../markets/weeklyPrice'
import { loadFuturesBars, loadFuturesCurve, runChartBarsPython } from '../charts/chartBars'
import { searchChartDatasets } from '../charts/chartDatasets'
import { loadArchivalCurve } from '../charts/chartArchival'
import { loadOptionsSyncStatus, startOptionsSync } from '../options/optionsSync'
import { handlePortfolio, isPortfolioPath } from '../options/optionsPortfolio'
import { isJsonRequest, readJsonBody } from '../infra/httpRequest'
import { intParam, withResponsePolicy, type Route } from './types'

export function marketRoutes(repoRoot: string, crypto: ReturnType<typeof cryptoFeed>): Route[] {
  return [
    ...withResponsePolicy('/api/crypto/', 'gzip', [
      {
        path: '/api/crypto/depth-aggregate', methods: 'ANY',
        handle: async ({ url, method, signal, reply }) => {
          const { status, data } = await aggregateDepthRequest(repoRoot, method, url.searchParams, crypto.aggregateSocket(), signal, crypto.depthFx)
          return reply(status, data)
        }
      },
      {
        path: '/api/crypto/options', methods: 'ANY',
        handle: async ({ url, method, signal, reply }) => {
          const { status, data } = await cryptoOptionsRequest(repoRoot, method, url.searchParams, undefined, signal)
          return reply(status, data)
        }
      },
      {
        path: '/api/crypto/flow', methods: 'ANY',
        handle: async ({ url, method, signal, reply }) => {
          const { status, data } = await flowRequest(repoRoot, method, url.searchParams, crypto.catalog(), undefined, signal)
          return reply(status, data)
        }
      },
      {
        path: '/api/crypto/research', methods: 'ANY',
        handle: async ({ url, method, signal, reply }) => {
          const { status, data } = await cryptoResearchRequest(repoRoot, method, url.searchParams, undefined, signal)
          return reply(status, data)
        }
      },
      {
        path: '/api/crypto/derivatives', methods: 'ANY',
        handle: async ({ url, method, signal, reply }) => {
          const { status, data } = await derivativeRequest(repoRoot, method, url.searchParams, crypto.catalog(), undefined, signal)
          return reply(status, data)
        }
      },
      {
        path: '/api/crypto/markets', methods: 'ANY',
        handle: async ({ url, method, signal, reply }) => {
          const { status, data } = await cryptoRequest(repoRoot, method, url.searchParams, undefined, crypto.catalog(), signal)
          return reply(status, data)
        }
      },
      {
        path: [
          '/api/crypto/catalog', '/api/crypto/live', '/api/crypto/selection',
          '/api/crypto/flow-live', '/api/crypto/flow-selection'
        ],
        methods: 'ANY',
        handle: async ({ url, req, method, reply }) => {
          const endpoint = url.pathname.split('/').at(-1)!
          const setting = endpoint === 'selection' || endpoint === 'flow-selection'
          const body = method === 'POST' && setting ? await readJsonBody(req) : {}
          const { status, data } = crypto.request(endpoint, method, url.searchParams, body)
          return reply(status, data)
        }
      },
    ]),
    ...withResponsePolicy('/api/charts/', 'gzip', [
      {
        path: '/api/charts/datasets',
        handle: async ({ url, ok, signal }) => ok(await searchChartDatasets(
          repoRoot,
          url.searchParams.get('q') || '',
          intParam(url.searchParams.get('limit'), 40), signal
        ))
      },
      {
        path: '/api/charts/futures-curve',
        handle: async ({ url, ok, signal }) => ok(await loadFuturesCurve(
          repoRoot,
          (url.searchParams.get('product') || 'CL').toUpperCase(), undefined, signal
        ))
      },
      {
        path: '/api/charts/archival-curve',
        handle: async ({ url, ok }) => ok(await loadArchivalCurve(
          repoRoot,
          (url.searchParams.get('product') || 'wti').toLowerCase()
        ))
      },
      {
        path: '/api/charts/futures-bars',
        handle: async ({ url, ok, signal }) => ok(await loadFuturesBars(
          repoRoot,
          (url.searchParams.get('product') || 'CL').toUpperCase(),
          url.searchParams.get('interval') || '1d',
          runChartBarsPython,
          url.searchParams.get('contract') ?? undefined, signal
        ))
      },
    ]),
    {
      prefix: '/api/equities/', methods: 'ANY', response: 'gzip',
      handle: async ({ url, req, signal, reply }) => {
        const { equitiesResponse } = await import('../markets/equities')
        const result = await equitiesResponse(repoRoot, url, req.method, req, signal)
        return reply(result.status, result.body)
      }
    },
    {
      path: '/api/pricing/wti-xop', response: 'gzip',
      handle: async ({ ok, signal }) => ok(await loadWtiXop(repoRoot, undefined, signal))
    },
    {
      path: '/api/pricing/seasonality', response: 'gzip',
      handle: async ({ url, reply, ok, signal }) => {
        const exclude = parseExclude(url.searchParams.get('exclude'))
        if (exclude === undefined) return reply(400, { error: 'exclude must be a four-digit year' })
        return ok(await loadSeasonality(repoRoot, exclude, undefined, signal))
      }
    },
    {
      prefix: COMMODITIES_API, response: 'gzip', method: 'GET', methodError: 'Commodities data supports GET only',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadCommodities(repoRoot, suffix, url.searchParams, signal))
    },
    {
      path: '/api/pricing/week-price',
      handle: async ({ url, reply, ok, signal }) => {
        const product = (url.searchParams.get('product') || 'CL').toUpperCase()
        if (!['CL', 'BZ'].includes(product)) return reply(400, { error: 'product must be CL or BZ' })
        return ok(await loadWeeklyPrice(repoRoot, product, undefined, undefined, signal))
      }
    },
    {
      path: '/api/pricing', response: 'private',
      handle: async ({ url, ok }) => ok(await loadPricing(repoRoot, url.searchParams.get('series'), url.searchParams.get('curve')))
    },
    {
      path: '/api/options/sync-status', response: 'gzip',
      handle: async ({ ok, signal }) => ok(await loadOptionsSyncStatus(repoRoot, undefined, signal))
    },
    {
      path: '/api/options/sync', response: 'gzip', method: 'POST', methodError: 'Use POST to start an options snapshot',
      handle: async ({ req, reply }) => {
        if (!isJsonRequest(req.headers['content-type'])) return reply(415, { error: 'Content-Type must be application/json' })
        if (!(await runProviderCommand(repoRoot, 'enabled', 'ibkr'))) {
          return reply(409, { error: 'IBKR collection is disabled in Data Sources settings' })
        }
        return reply(202, startOptionsSync(repoRoot))
      }
    },
    {
      path: '/api/options/volatility', response: 'private',
      handle: async ({ url, ok }) => ok(await loadOptionsVolatility(
        repoRoot,
        (url.searchParams.get('symbol') || 'CL').toUpperCase()
      ))
    },
    {
      path: '/api/options/volatility/history', response: 'private',
      handle: async ({ url, ok }) => ok(await loadOptionsVolatilityHistory(
        repoRoot,
        (url.searchParams.get('symbol') || 'CL').toUpperCase(),
        url.searchParams.get('contract')
      ))
    },
    {
      matches: isPortfolioPath, methods: 'ANY',
      handle: async ({ url, req, method, ok, signal }) => {
        const body = method === 'POST' || method === 'PATCH' ? await readJsonBody(req) : {}
        return ok(await handlePortfolio(repoRoot, method, url.pathname, url.searchParams, body, undefined, signal))
      }
    },
    {
      matches: isMarketDepthPath, methods: 'ANY', response: path => path === '/api/market-depth' ? undefined : 'gzip',
      handle: async ({ url, method, signal, ok }) => ok(await handleMarketDepth(
        repoRoot,
        method,
        url.pathname,
        url.searchParams,
        undefined,
        signal
      ))
    },
    ...optionsResearchRoutes(repoRoot),
    {
      prefix: '/api/options/', response: 'private',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadOptionsAnalytics(
        repoRoot,
        suffix,
        url.searchParams, undefined, undefined, signal
      ))
    },
  ]
}
