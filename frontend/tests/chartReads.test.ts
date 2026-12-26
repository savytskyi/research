import assert from 'node:assert/strict'
import type { IncomingMessage } from 'node:http'
import { Readable } from 'node:stream'
import test from 'node:test'
import { ackRefusal, ChartReadsError, handleChartReads } from '../server/charts/chartReads.ts'

const CHROME = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
const BROWSER = { 'content-type': 'application/json', 'sec-fetch-site': 'same-origin', 'sec-fetch-mode': 'cors', 'user-agent': CHROME, 'x-chart-read': '1' }

function request(method: string, headers: Record<string, string>, body = '') {
  const req = Readable.from(body ? [body] : []) as unknown as IncomingMessage
  Object.assign(req, { method, headers })
  return req
}

test('only the dashboard page in a person\'s browser may acknowledge reads', () => {
  assert.equal(ackRefusal(BROWSER, {}), null)
  // Server-side callers, scheduled jobs and scripts send no fetch metadata.
  const { 'sec-fetch-site': _site, 'sec-fetch-mode': _mode, ...script } = BROWSER
  assert.match(ackRefusal(script, {})!, /browser/)
  // Another site, a navigation or a form post.
  assert.match(ackRefusal({ ...BROWSER, 'sec-fetch-site': 'cross-site' }, {})!, /browser/)
  assert.match(ackRefusal({ ...BROWSER, 'sec-fetch-mode': 'navigate' }, {})!, /browser/)
  assert.match(ackRefusal({ ...BROWSER, 'content-type': 'text/plain' }, {})!, /Content-Type/)
  // Automation user agents, even with browser headers copied.
  for (const agent of [
    'Mozilla/5.0 (Macintosh) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0.0.0 Safari/537.36',
    'curl/8.7.1', 'python-requests/2.32', 'node', 'Mozilla/5.0 (compatible; ClaudeBot/1.0)', 'Mozilla/5.0 Playwright/1.48', ''
  ]) assert.match(ackRefusal({ ...BROWSER, 'user-agent': agent }, {})!, /Automated/, agent)
  assert.match(ackRefusal({ ...BROWSER, 'x-chart-read': '' }, {})!, /X-Chart-Read/)
  // A whole server can refuse (temporary preview servers, test runs).
  assert.match(ackRefusal(BROWSER, { SR_READ_ACKS: '0' })!, /disabled/)
})

test('reads are open, acknowledgements go through the gate to the Python store', async () => {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return JSON.stringify({ ok: true, data: { baseline: {}, charts: {}, pages: {} } })
  }
  assert.deepEqual(await handleChartReads('/repo', request('GET', {}), run, {}), { baseline: {}, charts: {}, pages: {} })
  assert.deepEqual(calls[0], ['-m', 'backend.orchestration.chart_reads', 'state', '{}'])

  const body = { reads: [{ key: '/eia/overview|eia_weekly|0', page: '/eia/overview', seen: { eia_weekly: 7 } }], pages: [], extra: 1 }
  await handleChartReads('/repo', request('POST', BROWSER, JSON.stringify(body)), run, {})
  assert.deepEqual(calls[1].slice(0, 3), ['-m', 'backend.orchestration.chart_reads', 'ack'])
  assert.deepEqual(JSON.parse(calls[1][3]), { reads: body.reads, pages: [] })

  await assert.rejects(handleChartReads('/repo', request('POST', { ...BROWSER, 'user-agent': 'curl/8' }, '{}'), run, {}),
    (error: unknown) => error instanceof ChartReadsError && error.status === 403)
  await assert.rejects(handleChartReads('/repo', request('POST', BROWSER, '{}'), run, { SR_READ_ACKS: '0' }),
    (error: unknown) => error instanceof ChartReadsError && error.status === 403)
  await assert.rejects(handleChartReads('/repo', request('POST', BROWSER, 'not json'), run, {}),
    (error: unknown) => error instanceof ChartReadsError && error.status === 400)
  await assert.rejects(handleChartReads('/repo', request('DELETE', BROWSER), run, {}),
    (error: unknown) => error instanceof ChartReadsError && error.status === 405)
  assert.equal(calls.length, 2, 'refused requests never reach the store')

  const failing = async () => JSON.stringify({ ok: false, status: 400, error: 'Invalid page' })
  await assert.rejects(handleChartReads('/repo', request('POST', BROWSER, '{}'), failing, {}),
    (error: unknown) => error instanceof ChartReadsError && error.status === 400 && error.message === 'Invalid page')
})
