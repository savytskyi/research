import { randomBytes } from 'node:crypto'
import type { ServerResponse } from 'node:http'
import type { AdminAccess } from '../infra/admin.ts'
import { HttpRequestError, readJsonBody } from '../infra/httpRequest.ts'
import { parsePythonResponse, pythonCli } from '../infra/pythonCli.ts'
import type { Route } from './types.ts'

const path = '/api/saxo/auth'
const callback = '/api/saxo/oauth/callback'
const attemptLifetime = 10 * 60 * 1000
const command = pythonCli('Saxo authorization', { maxBuffer: 64 * 1024, timeout: 35_000 })

type Authorization = {
  url: string
  state: string
  redirect: string
  verifier: string | null
  app_key: string
  realm: 'sim' | 'live'
}

function serveCallback(res: ServerResponse) {
  // Saxo returns through a top-level GET. The callback document completes
  // the exchange through the same browser write policy as other actions.
  const nonce = randomBytes(18).toString('base64')
  res.writeHead(200, {
    'Content-Type': 'text/html; charset=utf-8',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': `default-src 'none'; script-src 'nonce-${nonce}'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'`,
  }).end(`<!doctype html>
<meta charset="utf-8">
<title>Completing Saxo sign-in</title>
<p id="status" role="status">Completing Saxo sign-in…</p>
<noscript>Enable JavaScript and start again from Data Sources to finish Saxo sign-in.</noscript>
<script nonce="${nonce}">
  const params = new URLSearchParams(location.search)
  const single = key => params.getAll(key).length === 1 ? params.get(key) : null
  history.replaceState(null, '', location.pathname)
  fetch(location.pathname, {
    method: 'POST',
    mode: 'same-origin',
    referrerPolicy: 'origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ state: single('state'), code: single('code'), cancelled: params.has('error') })
  }).then(async response => {
    const result = await response.json()
    if (!response.ok) throw new Error(result.error)
    location.replace(result.returnTo)
  }).catch(error => {
    document.getElementById('status').textContent = error.message ||
      'Saxo sign-in could not be completed. Start again from Data Sources.'
  })
</script>`)
}

/** The callback Saxo returns to: loopback keeps the unprefixed API; other hosts sit behind the app base path. */
export function saxoRedirect(dashboard: URL, base: string) {
  if (['localhost', '127.0.0.1', '[::1]'].includes(dashboard.hostname) && dashboard.protocol === 'http:') {
    return new URL(callback, `http://localhost${dashboard.port ? ':' + dashboard.port : ''}`).href
  }
  // LAN mDNS names (dashboard.local) keep their own host so another machine's browser returns here.
  const lan = dashboard.hostname.endsWith('.local')
  return lan || dashboard.protocol === 'https:' ? new URL(`${base}${callback.slice(1)}`, dashboard).href : null
}

export function saxoAuthRoutes(root: string, base: string, access: Pick<AdminAccess, 'require'>): Route[] {
  const pending = new Map<string, { authorization: Authorization; returnTo: URL; expiresAt: number }>()
  const run = async (action: string, data = {}, signal?: AbortSignal) => parsePythonResponse(
    await command(['-m', 'backend.markets.options.saxo_auth', action], root, JSON.stringify(data), signal),
    HttpRequestError, 'Saxo authorization did not return a valid response',
  )

  return [
    { path, method: 'GET', handle: async ({ ok, signal }) => ok(await run('status', {}, signal)) },
    {
      path: `${path}/start`, method: 'POST',
      handle: async ({ req, ok }) => {
        access.require(req)
        const { appKey } = await readJsonBody(req)
        if (typeof appKey !== 'string' || (appKey !== '' && !/^[\w-]{1,256}$/.test(appKey))) {
          throw new HttpRequestError('Enter a valid Saxo API key.', 400)
        }
        const origin = req.headers.origin
        if (!origin) throw new HttpRequestError('Open Data Sources in your browser to connect to Saxo.', 400)
        const dashboard = new URL(origin)
        const redirect = saxoRedirect(dashboard, base)
        const now = Date.now()
        for (const [state, attempt] of pending) {
          if (attempt.expiresAt <= now) pending.delete(state)
        }
        const authorization = await run('start', { app_key: appKey, redirect }) as Authorization
        if (pending.size >= 32) throw new HttpRequestError('Too many Saxo sign-in attempts. Try again shortly.', 429)
        pending.set(authorization.state, {
          authorization,
          returnTo: new URL(`${base}settings/data-sources`, dashboard),
          expiresAt: Date.now() + attemptLifetime,
        })
        return ok({ url: authorization.url })
      },
    },
    {
      path: callback, methods: ['GET', 'POST'],
      handle: async ({ method, req, res, reply, ok }) => {
        if (method === 'GET') return serveCallback(res)
        const { state, code, cancelled } = await readJsonBody(req)
        const key = typeof state === 'string' ? state : ''
        const attempt = pending.get(key)
        if (!attempt || attempt.expiresAt <= Date.now() ||
          req.headers.origin !== new URL(attempt.authorization.redirect).origin) {
          return reply(400, { error: 'Saxo sign-in expired or could not be verified. Start again from Data Sources.' })
        }
        pending.delete(key)
        let result = 'cancelled'
        if (cancelled === false && typeof code === 'string' && code && code.length <= 2048) {
          try {
            const { app_key, realm, redirect, verifier } = attempt.authorization
            await run('finish', { app_key, realm, redirect, verifier, code })
            result = 'connected'
          } catch (error) {
            result = 'failed'
            // Only log recognized messages. Provider bodies and callback URLs may contain credentials.
            if (error instanceof HttpRequestError && error.message.startsWith('Saxo ')) {
              console.warn(`[saxo] ${attempt.authorization.realm} sign-in: ${error.message}`)
              if (error.message.includes('timed out')) result = 'timeout'
              else if (error.message.includes('could not be reached')) result = 'unreachable'
              else if (/HTTP 40[01]|invalid_grant|invalid_client|unauthorized_client/.test(error.message)) result = 'rejected'
              else if (error.message.includes('could not be saved')) result = 'save-failed'
            } else {
              console.warn('[saxo] Sign-in worker failed to complete')
            }
          }
        }
        attempt.returnTo.searchParams.set('saxo', result)
        return ok({ returnTo: attempt.returnTo.href })
      },
    },
  ]
}
