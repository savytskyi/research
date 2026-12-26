import { HttpRequestError } from '../infra/httpRequest.ts'
import type { IncomingMessage } from 'node:http'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'

// Read state of the change dots: which source revisions the operator last viewed on each chart
// (orchestration/chart_reads.py, stored in system.sqlite (chart_reads tables); docs/collectors.md "Read tracking").
//   GET  /api/chart-reads   {baseline, charts, pages}: anyone may read it
//   POST /api/chart-reads   {reads: [{key, page, seen}], pages: [{page, charts: [{key, sources}]}]}
//        Acknowledgements come only from the dashboard page in a person's browser. The dashboard has no login, so
//        this reuses what the server already trusts for mutations (same-origin JSON) and adds the signals a browser
//        sets itself and page scripts cannot change: Sec-Fetch-Site same-origin + Sec-Fetch-Mode cors. Server-side
//        callers, collectors, scheduled jobs, curl/python clients and headless or driven browsers are refused (403),
//        and SR_READ_ACKS=0 turns acknowledgements off for a whole server (temporary preview servers).

export const CHART_READS_PATH = '/api/chart-reads'
const MAX_BODY = 128 * 1024

export class ChartReadsError extends HttpRequestError {}

const runApi = pythonCli('Read state', { maxBuffer: 16 * 1024 * 1024, timeout: 30_000, error: message => new ChartReadsError(message, 500) })

/** User agents of automation: headless browsers, browser drivers, HTTP libraries and crawlers. */
export const AUTOMATED_AGENT = /HeadlessChrome|Headless|PhantomJS|Playwright|Puppeteer|Selenium|WebDriver|Electron|jsdom|node-fetch|undici|axios|python|curl|wget|httpie|Go-http-client|okhttp|libwww|Java\/|bot\b|crawler|spider|claude|anthropic|openai|gpt|hermes/i

type Headers = IncomingMessage['headers']

/** Why a request may not acknowledge reads, or null when it may. */
export function ackRefusal(headers: Headers, env: Record<string, string | undefined> = process.env): string | null {
  if (env.SR_READ_ACKS === '0') return 'Read acknowledgements are disabled on this server'
  if ((headers['content-type'] || '').split(';')[0].trim().toLowerCase() !== 'application/json') return 'Content-Type must be application/json'
  if (headers['sec-fetch-site'] !== 'same-origin' || headers['sec-fetch-mode'] !== 'cors') return 'Only the dashboard page in a browser can mark charts read'
  const agent = String(headers['user-agent'] || '')
  if (!agent.startsWith('Mozilla/') || AUTOMATED_AGENT.test(agent)) return 'Automated clients cannot mark charts read'
  if (headers['x-chart-read'] !== '1') return 'Missing X-Chart-Read header'
  return null
}

async function readBody(req: IncomingMessage) {
  let text = ''
  for await (const chunk of req) {
    text += chunk
    if (text.length > MAX_BODY) throw new ChartReadsError('Request body too large', 413)
  }
  try {
    const body = JSON.parse(text || '{}')
    if (!body || typeof body !== 'object' || Array.isArray(body)) throw new Error()
    return body as Record<string, unknown>
  } catch {
    throw new ChartReadsError('Body must be a JSON object', 400)
  }
}

async function call(root: string, action: string, params: Record<string, unknown>, run: PythonRunner, signal?: AbortSignal) {
  const stdout = await run(['-m', 'backend.orchestration.chart_reads', action, JSON.stringify(params)], root, undefined, signal)
  return parsePythonResponse(stdout, ChartReadsError, 'Read state returned invalid JSON')
}

export async function handleChartReads(root: string, req: IncomingMessage, run: PythonRunner = runApi, env = process.env, signal?: AbortSignal) {
  if (req.method === 'GET') return call(root, 'state', {}, run, signal)
  if (req.method !== 'POST') throw new ChartReadsError('Use GET or POST', 405)
  const refusal = ackRefusal(req.headers, env)
  if (refusal) {
    req.resume()
    throw new ChartReadsError(refusal, 403)
  }
  const body = await readBody(req)
  return call(root, 'ack', { reads: body.reads ?? [], pages: body.pages ?? [] }, run)
}
