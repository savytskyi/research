import type { IncomingMessage, ServerResponse } from 'node:http'

type RouteContext = {
  req: IncomingMessage
  res: ServerResponse
  url: URL
  method: string
  suffix: string
  signal: AbortSignal
  reply: (status: number, body: unknown) => void
  ok: (body: unknown) => void
  publishedJson: (body: Buffer) => void
  /** The client already holds the response with this ETag. */
  notModified: (tag: string) => void
}

type ResponsePolicy = 'gzip' | 'private'

export type Route = ({ path: string | string[] } | { prefix: string } | { matches: (path: string) => boolean }) & {
  method?: string
  methods?: readonly string[] | 'ANY'
  methodError?: string
  response?: ResponsePolicy | ((path: string) => ResponsePolicy | undefined)
  handle?: (context: RouteContext) => void | Promise<void>
}

export function matchesRoute(route: Route, path: string): boolean {
  if ('path' in route) return Array.isArray(route.path) ? route.path.includes(path) : route.path === path
  if ('prefix' in route) return path.startsWith(route.prefix)
  return route.matches(path)
}

/** Returns the 405 error message when a matched route rejects the request method, or null when allowed. */
export function routeMethodError(route: Route | undefined, method: string): string | null {
  if (!route?.handle) {
    return method === 'GET' || method === 'HEAD' ? null : 'Method not allowed'
  }
  if (route.methods === 'ANY') return null
  if (route.methods) {
    return route.methods.includes(method) ? null : (route.methodError ?? 'Method not allowed')
  }
  if (route.method) {
    return route.method === method ? null : (route.methodError ?? 'Method not allowed')
  }
  return method === 'GET' || method === 'HEAD' ? null : (route.methodError ?? 'Method not allowed')
}

/** The namespace's response headers also apply when no endpoint matches. */
export function withResponsePolicy(prefix: string, response: ResponsePolicy, routes: Route[]): Route[] {
  return [...routes.map(route => ({ response, ...route })), { prefix, response }]
}

/** Parse a finite integer query parameter, falling back when absent or non-numeric. */
export function intParam(raw: string | null, fallback: number): number {
  if (raw == null || !raw.trim()) return fallback
  const parsed = Number(raw)
  return Number.isFinite(parsed) ? Math.trunc(parsed) : fallback
}
