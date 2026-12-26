import { homedir } from 'node:os'
import { setting } from '../infra/env.ts'
import { python } from '../infra/pythonCli.ts'
import type { AdminAccess } from '../infra/admin.ts'
import { HttpRequestError, readJsonBody } from '../infra/httpRequest.ts'
import { loadFuturesBars } from '../charts/chartBars.ts'
import type { cryptoFeed } from '../markets/crypto.ts'
import type { Route } from '../routes/types.ts'
import { trustedLocalPlugins } from './config.ts'
import { pluginId, sha } from './manifest.ts'
import { PluginRuntime } from './runtime.ts'
import type { CoreServices } from './worker.ts'

const unavailable = () => new HttpRequestError('Plugin is unavailable', 404)

function coreCapabilities(root: string, crypto: ReturnType<typeof cryptoFeed>): CoreServices {
  const request: CoreServices['request'] = async (capability, params) => {
    const input = (params ?? {}) as Record<string, unknown>
    if (capability === 'market.futures-bars') {
      const { product, interval, contract } = input
      if (typeof product !== 'string' || !/^[A-Z0-9]{1,12}$/.test(product) || !['1d', '1w'].includes(String(interval))
        || (contract !== undefined && (typeof contract !== 'string' || !/^[A-Za-z0-9-]{1,24}$/.test(contract)))) {
        throw new Error('Invalid futures-bars request')
      }
      return loadFuturesBars(root, product, String(interval), undefined, contract, AbortSignal.timeout(8000))
    }
    if (capability === 'market.depth-archive' || capability === 'research.quantlab') {
      return { version: 1, root, executable: python(root), home: homedir(),
        paths: Object.fromEntries(['SR_DEPTH_ARCHIVE_ROOT', 'SR_STORAGE_DIR', 'SR_LOG_DIR'].flatMap(key => {
          const value = setting(root, key)
          return value ? [[key, value]] : []
        })) }
    }
    if (capability === 'market.crypto-books') {
      const socket = crypto.bookSocket()
      if (!socket) throw new Error('Validated book feed is unavailable')
      return {
        version: 1, socket,
        ...(input.archive === true ? { archive: { root, executable: python(root), home: homedir() } } : {}),
      }
    }
    const query = new URLSearchParams()
    if (typeof input.instrument === 'string' && input.instrument.length <= 160) query.set('instrument', input.instrument)
    if (capability === 'market.instruments') {
      const result = crypto.request('catalog', 'GET', query, {}).data as { listings?: unknown }
      return result.listings ?? []
    }
    if (!query.has('instrument')) throw new Error('Instrument is required')
    return {
      market: crypto.request('live', 'GET', query, {}).data,
      depth: crypto.request('flow-live', 'GET', query, {}).data,
    }
  }
  return {
    request,
    subscribe: (id, send) => crypto.subscribeSnapshots((market, depth) => {
      send({ market: market[id] ?? {}, depth: depth[id] ?? {} })
    }),
  }
}

const openActions = new Set(['check', 'disable', 'upgrade', 'rollback'])

export function pluginRoutes(root: string, crypto: ReturnType<typeof cryptoFeed>, access: Pick<AdminAccess, 'require'>) {
  const trustedLocal = trustedLocalPlugins(root)
  let runtime: PluginRuntime | undefined
  if (trustedLocal) {
    try {
      runtime = new PluginRuntime(setting(root, 'SR_PLUGIN_ROOT') || PluginRuntime.defaultRoot(), root,
        coreCapabilities(root, crypto), setting(root, 'SR_PLUGIN_DEV_ROOT'), setting(root, 'SR_PLUGIN_PYTHON'))
    } catch { console.error('[plugins] Invalid plugin storage configuration') }
  }
  let started = false
  const route: Route = {
    prefix: '/api/plugins/v1/', methods: ['GET', 'POST'],
    async handle({ req, res, suffix, method, url, ok, reply, signal }) {
      if (suffix === 'registry' && method === 'GET') {
        return ok({ available: started, role: started ? 'admin' : null, plugins: started ? runtime!.registrations() : [] })
      }
      if (!trustedLocal) throw new HttpRequestError('Trusted-local plugin access is disabled', 403)
      if (!started || !runtime) throw new HttpRequestError('Plugin service is disabled', 503)
      if (suffix === 'admin') {
        if (method === 'POST') {
          const input = await readJsonBody(req, 32 * 1024)
          // Installed code can read every credential, so adding a plugin needs the password. Changing the version of an
          // installed one does not: it keeps the source approved at installation and accepts only commits that source published.
          if (typeof input.action !== 'string' || !openActions.has(input.action)) {
            access.require(req, { recent: input.action === 'install' })
          }
          try {
            await runtime.action(input)
          } catch (error) {
            // Installer and worker failures use operator-safe messages. Filesystem errors can contain private paths.
            const message = error instanceof Error && !('code' in error) && !(error instanceof SyntaxError)
              ? error.message : 'Plugin operation failed'
            throw new HttpRequestError(message, 409)
          }
        }
        return ok(runtime.list())
      }
      const [id, resource, ...parts] = suffix.split('/')
      if (!pluginId.test(id)) throw unavailable()
      if (resource === 'bundle' && method === 'GET' && parts.length === 1 && sha.test(parts[0])) {
        const bytes = runtime.frontend(id, parts[0])
        if (!bytes) throw unavailable()
        res.writeHead(200, {
          'Content-Type': 'text/javascript; charset=utf-8', 'Cache-Control': 'private, no-store',
          'X-Content-Type-Options': 'nosniff', 'Cross-Origin-Resource-Policy': 'same-origin',
        }).end(bytes)
        return
      }
      if (resource !== 'data' || !parts.length || parts.some(part => !/^[a-zA-Z0-9_.-]{1,100}$/.test(part)
        || part === '.' || part === '..')) throw unavailable()
      const body = method === 'POST' ? await readJsonBody(req, 32 * 1024) : undefined
      let result: unknown
      try {
        result = await runtime.request(id, { method, path: '/' + parts.join('/'), query: [...url.searchParams], body }, signal)
      } catch {
        throw new HttpRequestError('Plugin backend unavailable', 503)
      }
      if (result === undefined) throw unavailable()
      const response = result as { status?: number; data?: unknown } | null
      if (!response || !Number.isInteger(response.status) || response.status! < 200 || response.status! > 599) {
        throw new HttpRequestError('Invalid plugin response', 502)
      }
      return reply(response.status!, response.data ?? null)
    },
  }
  return {
    route,
    researchExtensions: () => started ? runtime!.researchExtensions() : [],
    start() {
      if (runtime) {
        try {
          runtime.start()
          started = true
        } catch { console.error('[plugins] Could not acquire plugin storage or load its registry') }
      }
      return () => {
        started = false
        return runtime?.stop().catch(() => console.error('[plugins] Could not close plugin storage cleanly'))
      }
    },
  }
}
