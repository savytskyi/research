import { cotScheduledTime } from '../../shared/lib/releaseSchedule.ts'
import { weeklyCot } from '../../shared/lib/cotChanges.ts'
import { NotPublishedError } from '../infra/notPublished.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { isPrivateAddress } from '../infra/env'
import { listProviderSettings, runProviderCommand } from '../operations/providerSettings'
import { handleIbkr, isIbkrPath } from '../operations/ibkrIngest'
import { handleRecovery, isRecoveryPath } from '../operations/recovery'
import { CHART_READS_PATH, handleChartReads } from '../charts/chartReads'
import { DATA_SOURCES_PATH, loadDataSources, loadStorageStatus, loadStorageOverview, loadSourceFreshness, requestSourceSync } from '../operations/dataSources'
import { HttpRequestError, readJsonBody } from '../infra/httpRequest'
import { loadSyncProgress, loadSyncStatus } from '../operations/syncState'
import { cotCatalog, isNormalizedCot, loadCatalog, loadChinaProducts, loadChinaTrade, loadEia, loadFred, loadGenericCot, loadJodi, loadModel, loadNormalizedCot, loadRigs } from '../catalog/catalogData'
import { withResponsePolicy, type Route } from './types'
import { energyDb, fundamentalsScore, publishedFundamentals } from '../energy/energyDb'
import { publishedGasFundamentals } from '../energy/fundamentalsPublication'

export function applicationRoutes(repoRoot: string): Route[] {
  return [
    ...withResponsePolicy('/api/data-sources/', 'gzip', [
      {
        path: DATA_SOURCES_PATH, method: 'GET',
        handle: async ({ reply }) => {
          const [sources, storage] = await Promise.all([loadDataSources(repoRoot), loadStorageStatus(repoRoot)])
          return reply(200, { ...sources, storage })
        }
      },
      {
        path: `${DATA_SOURCES_PATH}/freshness`, method: 'GET',
        handle: async ({ ok }) => ok(await loadSourceFreshness(repoRoot))
      },
      {
        path: `${DATA_SOURCES_PATH}/sync`, method: 'POST',
        handle: async ({ req, reply }) => {
          const body = await readJsonBody(req)
          const disabled = new Set<string>(await runProviderCommand(repoRoot, 'disabled-sources'))
          return reply(202, await requestSourceSync(repoRoot, body, disabled))
        }
      },
      {
        path: `${DATA_SOURCES_PATH}/settings`, methods: ['GET', 'POST'],
        handle: async ({ req, method, ok, signal }) => {
          if (!isPrivateAddress(req.socket.remoteAddress)) {
            throw new HttpRequestError('Provider settings are restricted to the dashboard network', 403)
          }
          if (method === 'GET') return ok(await listProviderSettings(repoRoot, signal))
          const { id, enabled } = await readJsonBody(req)
          if (typeof id !== 'string' || !/^[a-z0-9_]{1,64}$/.test(id) ||
              !(typeof enabled === 'boolean' || enabled === null)) {
            throw new HttpRequestError('Choose a provider and a valid collection setting', 400)
          }
          const providers = await runProviderCommand(repoRoot, 'list') as { id: string; configurable: boolean }[]
          const provider = providers.find(provider => provider.id === id)
          if (!provider) throw new HttpRequestError('Provider not found', 404)
          if (!provider.configurable) throw new HttpRequestError('Provider has no collection setting', 409)
          return ok(await runProviderCommand(repoRoot, 'set', id, enabled === null ? 'default' : String(enabled)))
        }
      },
      {
        path: `${DATA_SOURCES_PATH}/guide`, method: 'GET', response: undefined,
        handle: async ({ url, res, signal }) => {
          const id = url.searchParams.get('provider')
          const guide = id === null ? 'docs/data-sources.md' : 'docs/provider-reference.md'
          const document = await readFile(resolve(repoRoot, guide), { encoding: 'utf8', signal })
          const section = id ? document.split('\n### ').slice(1).find(part => part.startsWith(`${id} — `)) : null
          if (id && !section) throw new HttpRequestError('Provider documentation not found', 404)
          res.writeHead(200, {
            'Content-Type': 'text/plain; charset=utf-8',
            'X-Content-Type-Options': 'nosniff'
          })
          res.end(section ? section.split('\n## ')[0] : document)
        }
      },
    ]),
    {
      matches: isIbkrPath, methods: 'ANY',
      handle: async ({ url, req, res, reply }) => {
        const result = await handleIbkr(repoRoot, req, url.pathname)
        for (const [name, value] of Object.entries(result.headers ?? {})) res.setHeader(name, value)
        return reply(result.status, result.body)
      }
    },
    {
      path: '/api/catalog',
      handle: async ({ ok, signal }) => ok(await loadCatalog(signal))
    },
    {
      path: '/api/sync-status',
      handle: async ({ ok }) => ok(await loadSyncStatus(repoRoot))
    },
    {
      path: '/api/sync-progress',
      handle: async ({ ok }) => ok(await loadSyncProgress(repoRoot))
    },
    {
      matches: isRecoveryPath, methods: 'ANY',
      handle: async ({ url, req, ok, signal }) => ok(await handleRecovery(repoRoot, req, url, readJsonBody, undefined, signal))
    },
    {
      path: CHART_READS_PATH, methods: ['GET', 'POST'],
      handle: async ({ req, ok, signal }) => ok(await handleChartReads(repoRoot, req, undefined, undefined, signal))
    },
    {
      path: '/api/storage', method: 'GET',
      handle: async ({ ok, signal }) => ok(await loadStorageOverview(repoRoot, undefined, signal))
    },
    {
      path: '/api/cot/catalog',
      handle: async ({ reply, signal }) => reply(200, { instruments: await cotCatalog(signal) })
    },
    {
      path: '/api/china-trade',
      handle: async ({ ok, signal }) => ok(await loadChinaTrade(signal))
    },
    {
      path: '/api/china-products',
      handle: async ({ ok, signal }) => ok(await loadChinaProducts(signal))
    },
    {
      path: '/api/rigs',
      handle: async ({ ok, signal }) => ok(await loadRigs(signal))
    },
    {
      path: '/api/model',
      handle: async ({ ok, signal }) => ok(await loadModel(false, signal))
    },
    {
      path: '/api/oil-fundamentals', response: 'private',
      handle: async ({ ok, publishedJson, signal }) => {
        const published = await publishedFundamentals(repoRoot, 'oil')
        if (published) return publishedJson(published)
        return ok(await fundamentalsScore(repoRoot, 'oil_fundamentals', signal))
      }
    },
    {
      path: '/api/natural-gas-fundamentals', response: 'private',
      handle: async ({ ok, publishedJson, signal }) => {
        const published = await publishedGasFundamentals(repoRoot, async () => {
          try {
            return (await energyDb(repoRoot).request<{ generation: number }>('generation', {}, signal)).generation
          } catch (error) {
            if (error instanceof NotPublishedError) return null
            throw error
          }
        })
        if (published) return publishedJson(published)
        return ok(await fundamentalsScore(repoRoot, 'gas_fundamentals', signal))
      }
    },
    {
      path: '/api/features',
      handle: async ({ ok, signal }) => ok(await loadModel(true, signal))
    },
  ]
}

// Older catalog URLs use exactly one dataset ID. Keep the validation for unknown groups too.
export async function legacyDataset(url: URL, signal?: AbortSignal) {
  const segments = url.pathname.slice('/api/'.length).split('/')
  if (segments.length !== 2 || !segments[1]) throw new HttpRequestError('API route not found', 404)
  const [group, id] = segments
  if (!/^[A-Za-z0-9_.-]+$/.test(id) || id.includes('..')) {
    throw new HttpRequestError('Invalid dataset identifier', 400)
  }
  switch (group) {
    case 'eia': return loadEia(id, signal)
    case 'fred': return loadFred(id, signal)
    case 'jodi': return loadJodi(id, url.searchParams.get('country'), signal)
    case 'cot': {
      const resolution = url.searchParams.get('resolution') ?? 'native'
      if (!['native', 'weekly'].includes(resolution)) throw new HttpRequestError('Unknown COT resolution', 400)
      const resolveCot = (raw: unknown) => {
        const { meta, points } = raw as { meta: Record<string, unknown>; points: Array<Record<string, unknown> & { date: string }> }
        const weekly = resolution === 'weekly'
        const ice = meta.source === 'ICE'
        const selected = (weekly ? weeklyCot(points, ice) : points).map(point => {
          const time = cotScheduledTime(Date.parse(point.date), ice)
          return time == null ? point : { ...point, scheduledReleaseAt: new Date(time).toISOString() }
        })
        const last = selected.at(-1)
        return { points: selected, meta: { ...meta, resolution, latestObservation: points.at(-1)?.date ?? null,
          ...(weekly ? { estimatedReleaseDate: last?.estimatedReleaseDate ?? null, availableDate: last?.availableDate ?? null,
            revisionFirstSeenAt: last?.revisionFirstSeenAt ?? null, reportFirstSeenDate: last?.reportFirstSeenDate ?? null, releaseDate: last?.releaseDate ?? null } : {}) } }
      }
      if (isNormalizedCot(id)) return resolveCot(await loadNormalizedCot(id, signal))
      const combined = /^cftc-[a-z0-9]+_fo$/i.test(id)
      const market = combined ? id.slice(0, -3) : id
      const item = (await cotCatalog(signal)).find(candidate => candidate.id === market)
      if (!item) throw new HttpRequestError(`COT instrument not found: ${id}`, 404)
      return resolveCot(await loadGenericCot(item, combined, signal))
    }
    default: throw new HttpRequestError('API route not found', 404)
  }
}
