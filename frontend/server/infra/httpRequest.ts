import type { IncomingMessage } from 'node:http'

const MAX_JSON_BYTES = 4096

export class HttpRequestError extends Error {
  readonly status: number

  constructor(message: string, status: number, options?: ErrorOptions) {
    super(message, options)
    this.status = status
  }
}

export function isJsonRequest(contentType: string | undefined) {
  return (contentType || '').split(';')[0].trim().toLowerCase() === 'application/json'
}

/** Browser write policy. Clients without browser origin headers still rely on the private network. */
export function isCrossOrigin(headers: IncomingMessage['headers']) {
  if (headers['sec-fetch-site'] === 'cross-site' || headers['sec-fetch-site'] === 'same-site') return true
  if (headers.origin === undefined) return false
  try {
    const origin = new URL(headers.origin)
    return (origin.protocol !== 'http:' && origin.protocol !== 'https:') ||
      origin.origin !== headers.origin || origin.host !== headers.host?.toLowerCase()
  } catch {
    return true
  }
}

/** Another website's request for data. Following a link here stays possible, as a sign-in redirect needs. */
export function isCrossSiteRead(headers: IncomingMessage['headers']) {
  return headers['sec-fetch-site'] === 'cross-site' && headers['sec-fetch-mode'] !== 'navigate'
}

export async function readJsonBody(req: IncomingMessage, maxBytes = MAX_JSON_BYTES): Promise<Record<string, unknown>> {
  if (!isJsonRequest(req.headers['content-type'])) {
    req.resume()
    throw new HttpRequestError('Content-Type must be application/json', 415)
  }
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req.iterator({ destroyOnReturn: false }) as AsyncIterable<Buffer>) {
    size += chunk.length
    if (size > maxBytes) {
      req.resume()
      throw new HttpRequestError('Request body too large', 413)
    }
    chunks.push(chunk)
  }
  const text = Buffer.concat(chunks).toString('utf8')
  if (!text.trim()) return {}
  try {
    const value: unknown = JSON.parse(text)
    if (typeof value !== 'object' || value == null || Array.isArray(value)) throw new Error()
    return value as Record<string, unknown>
  } catch {
    throw new HttpRequestError('Request body must be a JSON object', 400)
  }
}

/** Validate allowlisted, non-repeating query parameters for Python CLI endpoints. */
export function validateQueryParams(
  query: URLSearchParams,
  options: {
    allowed: ReadonlySet<string> | readonly string[]
    label: string
    ErrorType: typeof HttpRequestError
    maxLength?: number
    validate?: (key: string, value: string) => boolean
  },
): Record<string, string> {
  const { allowed, label, ErrorType, maxLength, validate } = options
  const has = (key: string) => (allowed instanceof Set ? allowed.has(key) : (allowed as readonly string[]).includes(key))
  const params: Record<string, string> = {}
  const capitalized = label.charAt(0).toUpperCase() + label.slice(1)
  for (const [key, value] of query) {
    if (!has(key)) throw new ErrorType(`Unknown ${label} parameter: ${key}`, 400)
    if (key in params) throw new ErrorType(`Repeated ${label} parameter: ${key}`, 400)
    if (maxLength !== undefined && value.length > maxLength) {
      throw new ErrorType(`${capitalized} parameter too long: ${key}`, 400)
    }
    if (validate && !validate(key, value)) {
      throw new ErrorType(`Invalid ${label} parameter: ${key}`, 400)
    }
    params[key] = value
  }
  return params
}
