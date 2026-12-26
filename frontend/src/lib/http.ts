import { createReadCache } from '../../shared/lib/readCache.ts'
import { withBase } from './basePath.ts'

/** Send a request through the base configured for this application build. */
export function fetchApi(path: string, init?: RequestInit): Promise<Response> {
  return fetch(withBase(path), init)
}

type Failure = string | ((status: number) => string)

export type JsonRequest = RequestInit & {
  /** Message for a failed response whose body has no `error` field. Default: "Request failed: <status>". */
  failure?: Failure
}

/** Fetch a JSON document. A non-2xx response throws an Error with the body's `error` message when present. */
export async function fetchJson<T>(input: string, { failure = status => `Request failed: ${status}`, ...init }: JsonRequest = {}): Promise<T> {
  return readJson<T>(await fetchApi(input, init), failure, init.signal)
}

/** The document of a response, or an Error as described for fetchJson. */
export async function readJson<T>(response: Response, failure: Failure, signal?: AbortSignal | null): Promise<T> {
  if (response.ok) return await response.json() as T
  const body = await response.json().catch(() => {
    signal?.throwIfAborted()
    return null
  }) as { error?: unknown } | null
  if (typeof body?.error === 'string' && body.error) throw new Error(body.error)
  throw new Error(typeof failure === 'function' ? failure(response.status) : failure)
}

type ReadCache = Pick<JsonRequest, 'cache' | 'failure'> & { ttlMs: number; maxEntries: number; timeoutMs?: number }

/** Share GETs by URL. An abandoned caller only aborts transport when no other caller needs it. */
export function cachedJson({ ttlMs, maxEntries, timeoutMs = 180_000, ...options }: ReadCache) {
  const read = createReadCache<unknown>({ ttlMs, maxEntries })
  return <T>(url: string, signal?: AbortSignal) =>
    read(url, sharedSignal => fetchJson<T>(url, { ...options, signal: withTimeout(timeoutMs, sharedSignal) }), signal) as Promise<T>
}

export function postJson<T>(path: string, body: unknown, init?: JsonRequest): Promise<T> {
  const headers = new Headers(init?.headers)
  headers.set('Content-Type', 'application/json')
  return fetchJson<T>(path, { ...init, headers, method: 'POST', body: JSON.stringify(body) })
}

export function withTimeout(milliseconds: number, signal?: AbortSignal): AbortSignal {
  const timeout = AbortSignal.timeout(milliseconds)
  return signal ? AbortSignal.any([signal, timeout]) : timeout
}
