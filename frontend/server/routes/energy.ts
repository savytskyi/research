import { loadOilMarket, loadOilMarketAudit, loadOilMarketInput, loadOilMarketEvidence, loadOilMarketLabels } from '../research/oilMarket'
import { gulfDisruptions } from '../trade/gulf'
import { loadOfficialProduction } from '../energy/officialProduction'
import { loadAsianOil } from '../energy/asianOil'
import { loadInventories } from '../energy/inventories'
import { loadPetroleumTrade } from '../trade/petroleumTrade'
import { loadTradeMirror } from '../trade/tradeMirror'
import { loadEiaInternational } from '../energy/eiaInternational'
import { loadEiaPetroleum } from '../energy/eiaPetroleum'
import { loadSteo } from '../energy/steo'
import { loadOpec } from '../energy/opec'
import { weatherCatalog, weatherHistory, weatherStorms, weatherWeighted, weatherGasStorage, weatherForecast } from '../energy/weather'
import { marketContext } from '../research/marketContext'
import { energyBrowserCatalog, energyComparison, energySourceHealth, energyHistory, energyTradeCountry, energyOverviewIndex, energyOverviewRows, energyOverviewCatalog, energyQuality } from '../energy/energy'
import { loadNgaSecurity } from '../trade/ngaSecurity'
import { currentPhysical, loadSatelliteComparison } from '../trade/physical'
import { loadShipping } from '../trade/shipping'
import { loadTankerActivity } from '../trade/tankerActivity'
import { loadRussianSeaborne } from '../trade/russianSeaborne'
import { loadPortWatch, loadPortWatchSeries } from '../trade/portwatch'
import { loadHormuz } from '../trade/hormuz'
import { loadGulfShipping } from '../trade/gulfShipping'
import { loadJodiProductTrade } from '../trade/jodiProductTrade'
import { loadEiOilTrade } from '../trade/eiOilTrade'
import { loadGlobalTrade } from '../trade/globalTrade'
import { loadSouthAmericaCrude } from '../trade/southAmericaCrude'
import { loadSouthAmericaProductionExports } from '../trade/southAmericaProductionExports'
import { intParam, withResponsePolicy, type Route } from './types'

export function energyRoutes(repoRoot: string): Route[] {
  return [
    ...withResponsePolicy('/api/energy/', 'private', [
      {
        path: '/api/energy/petroleum-trade',
        handle: async ({ url, ok }) => ok(await loadPetroleumTrade(repoRoot, url.searchParams.get('id')))
      },
      {
        path: '/api/energy/trade-mirror',
        handle: async ({ url, ok, signal }) => ok(await loadTradeMirror(repoRoot, url.searchParams.get('exporter'), signal))
      },
      {
        path: '/api/energy/official-production',
        handle: async ({ url, ok }) => ok(await loadOfficialProduction(
          repoRoot,
          url.searchParams.get('country'),
          url.searchParams.get('id')
        ))
      },
      {
        path: '/api/energy/asian-oil',
        handle: async ({ url, ok }) => ok(await loadAsianOil(
          repoRoot,
          url.searchParams.get('country'),
          url.searchParams.get('id')
        ))
      },
      {
        path: '/api/energy/inventories',
        handle: async ({ url, ok, signal }) => ok(await loadInventories(
          repoRoot,
          url.searchParams.get('country'),
          url.searchParams.get('region'), signal
        ))
      },
      {
        path: '/api/energy/health',
        handle: async ({ ok, signal }) => ok(await energySourceHealth(repoRoot, signal))
      },
      {
        path: '/api/energy/quality',
        handle: async ({ ok, signal }) => ok(await energyQuality(repoRoot, signal))
      },
      {
        path: '/api/energy/overview',
        handle: async ({ url, reply, signal }) => {
          const key = url.searchParams.get('group')
          return reply(200, key ? await energyOverviewRows(repoRoot, key, url.searchParams.get('period') || '', signal) : await energyOverviewIndex(repoRoot, signal))
        }
      },
      {
        path: '/api/energy/portwatch',
        handle: async ({ ok }) => ok(await loadPortWatch(repoRoot))
      },
      {
        path: '/api/energy/portwatch/series',
        handle: async ({ url, ok }) => ok(await loadPortWatchSeries(
          repoRoot,
          url.searchParams.get('dataset') || '',
          url.searchParams.get('id') || ''
        ))
      },
      {
        path: '/api/energy/shipping',
        handle: async ({ url, ok }) => ok(await loadShipping(
          repoRoot,
          url.searchParams.get('region') || 'persian_gulf',
          intParam(url.searchParams.get('days'), 365)
        ))
      },
      {
        path: '/api/energy/gulf-disruptions',
        handle: async ({ ok }) => ok(await gulfDisruptions(repoRoot))
      },
      {
        path: '/api/energy/market-context',
        handle: async ({ url, ok }) => ok(await marketContext(
          repoRoot,
          url.searchParams.get('view') || 'macro',
          url.searchParams.get('country')
        ))
      },
      {
        path: '/api/energy/weather',
        handle: async ({ ok }) => ok(await weatherCatalog(repoRoot))
      },
      {
        path: '/api/energy/weather/forecast',
        handle: async ({ ok, url, signal }) => ok(await weatherForecast(repoRoot, url.searchParams.get('cycle'), signal))
      },
      {
        path: '/api/energy/weather/gas-storage',
        handle: async ({ ok, signal }) => ok(await weatherGasStorage(repoRoot, signal))
      },
      {
        prefix: '/api/energy/weather/weighted/',
        handle: async ({ suffix, ok, reply }) => {
          let id: string
          try {
            id = decodeURIComponent(suffix)
          } catch {
            return reply(400, { error: 'Invalid weather index identifier' })
          }
          return ok(await weatherWeighted(repoRoot, id))
        }
      },
      {
        path: '/api/energy/weather/storms',
        handle: async ({ ok }) => ok(await weatherStorms(repoRoot))
      },
      {
        prefix: '/api/energy/weather/regions/',
        handle: async ({ ok, suffix }) => ok(await weatherHistory(
          repoRoot,
          suffix
        ))
      },
      {
        path: ['/api/energy/catalog', '/api/energy/countries'],
        handle: async ({ url, reply, signal }) => {
          if (url.searchParams.get('view') === 'overview' && !url.searchParams.get('country')) return reply(200, await energyOverviewCatalog(repoRoot, signal))
          const catalog = await energyBrowserCatalog(repoRoot, url.searchParams.get('country') || undefined, url.searchParams.get('view') || undefined, signal)
          return reply(200, catalog)
        }
      },
      {
        prefix: '/api/energy/comparison/',
        handle: async ({ ok, suffix, signal }) => ok(await energyComparison(
          repoRoot,
          suffix, signal
        ))
      },
      {
        prefix: '/api/energy/trade/',
        handle: async ({ url, ok, suffix, signal }) => ok(await energyTradeCountry(
          repoRoot,
          suffix,
          url.searchParams.get('period') || undefined, signal
        ))
      },
      {
        prefix: '/api/energy/series/',
        handle: async ({ url, ok, suffix, signal }) => ok(await energyHistory(
          repoRoot,
          suffix,
          url.searchParams.get('compact') === '1', signal
        ))
      },
    ]),
    {
      path: '/api/oil-market/evidence',
      handle: async ({ url, ok, signal }) => ok(await loadOilMarketEvidence(
        repoRoot,
        url.searchParams.get('assessment') || '',
        url.searchParams.get('dimension') || '',
        intParam(url.searchParams.get('offset'), 0),
        url.searchParams.get('q') || '', signal
      ))
    },
    {
      path: '/api/oil-market/input',
      handle: async ({ url, ok, signal }) => ok(await loadOilMarketInput(
        repoRoot,
        url.searchParams.get('assessment') || '',
        url.searchParams.get('series') || '', signal
      ))
    },
    {
      path: '/api/oil-market',
      handle: async ({ url, ok, signal }) => ok(await loadOilMarket(
        repoRoot,
        url.searchParams.get('id'),
        url.searchParams.get('history') === '1',
        true, signal
      ))
    },
    {
      path: '/api/oil-market/labels',
      handle: async ({ ok, signal }) => ok(await loadOilMarketLabels(repoRoot, signal))
    },
    {
      path: '/api/oil-market/audit',
      handle: async ({ ok, signal }) => ok(await loadOilMarketAudit(repoRoot, signal))
    },
    {
      path: '/api/eia-international',
      handle: async ({ url, ok }) => ok(await loadEiaInternational(
        repoRoot,
        url.searchParams.get('id'),
        url.searchParams.get('generation')
      ))
    },
    {
      path: '/api/eia-petroleum',
      handle: async ({ url, ok }) => ok(await loadEiaPetroleum(
        repoRoot,
        url.searchParams.get('id'),
        url.searchParams.get('generation')
      ))
    },
    {
      path: '/api/steo', response: 'private',
      handle: async ({ url, ok }) => ok(await loadSteo(repoRoot, url.searchParams.get('vintage'), url.searchParams.get('as_of')))
    },
    {
      path: '/api/opec',
      handle: async ({ url, ok }) => ok(await loadOpec(repoRoot, url.searchParams.get('vintage')))
    },
    {
      path: '/api/physical/nga-security', response: 'gzip',
      handle: async ({ url, ok }) => ok(await loadNgaSecurity(
        repoRoot,
        url.searchParams.get('region') || 'all',
        intParam(url.searchParams.get('page'), 0)
      ))
    },
    {
      path: '/api/physical', response: 'gzip',
      handle: async ({ req, res, notModified, publishedJson, signal }) => {
        const { tag, body } = await currentPhysical(repoRoot, signal)
        if (tag && req.headers['if-none-match']?.includes(tag)) return notModified(tag)
        const json = await body()
        if (tag) res.setHeader('ETag', tag)
        publishedJson(json)
      }
    },
    {
      path: '/api/physical/satellite-comparison', response: 'gzip',
      handle: async ({ url, ok, signal }) => ok(await loadSatelliteComparison(repoRoot, url.searchParams, signal))
    },
    {
      path: '/api/tanker-activity',
      handle: async ({ ok }) => ok(await loadTankerActivity(repoRoot))
    },
    {
      path: '/api/russian-seaborne',
      handle: async ({ ok }) => ok(await loadRussianSeaborne(repoRoot))
    },
    {
      path: '/api/hormuz',
      handle: async ({ ok }) => ok(await loadHormuz(repoRoot))
    },
    {
      path: '/api/hormuz/shipping', response: 'gzip',
      handle: async ({ url, ok }) => ok(await loadGulfShipping(
        repoRoot,
        url.searchParams.get('view') === 'summary' ? 'summary' : 'full'
      ))
    },
    {
      path: '/api/jodi-product-trade',
      handle: async ({ url, ok, signal }) => ok(await loadJodiProductTrade(repoRoot, url.searchParams, signal))
    },
    {
      path: '/api/ei-oil-trade',
      handle: async ({ url, ok }) => ok(await loadEiOilTrade(repoRoot, url.searchParams))
    },
    {
      prefix: '/api/global-trade/',
      handle: async ({ url, ok, suffix, signal }) => ok(await loadGlobalTrade(
        repoRoot,
        suffix,
        url.searchParams, signal
      ))
    },
    {
      path: '/api/south-america-crude-exports',
      handle: async ({ ok }) => ok(await loadSouthAmericaCrude(repoRoot))
    },
    {
      path: '/api/south-america-production-exports',
      handle: async ({ ok }) => ok(await loadSouthAmericaProductionExports(repoRoot))
    },
  ]
}
