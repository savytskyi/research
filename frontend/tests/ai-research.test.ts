import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test, type TestContext } from 'node:test'
import { aiRoutes } from '../server/ai/routes.ts'
import { AiService } from '../server/ai/service.ts'
import { HttpRequestError } from '../server/infra/httpRequest.ts'
import { readResearch } from '../server/plugins/research.ts'
import { parseEvents, type Message, type ToolStep } from '../src/sections/ai-research/api.ts'
import { exchanges, references, withStep, withText, type Part } from '../src/sections/ai-research/transcript.ts'
import { until } from './until.ts'

// Stands in for `python -m backend.research_ai serve`: echoes the request, or streams until the client leaves.
const FAKE = `
const http = require('node:http')
let left = 0
http.createServer((req, res) => {
  if (req.url.endsWith('/messages')) {
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    res.write('event: text\\ndata: {"delta":"a"}\\n\\n')
    res.on('close', () => { left += 1 })
    return
  }
  let body = ''
  req.on('data', chunk => { body += chunk })
  req.on('end', () => {
    res.writeHead(200, { 'Content-Type': 'application/json', 'X-Private': 'no' })
    res.end(JSON.stringify({ url: req.url, method: req.method, headers: req.headers, body, left, core: process.env.SR_AI_CORE_URL }))
  })
}).listen(process.argv[2])
`

async function served(t: TestContext, signedIn = false) {
  const root = await mkdtemp(join(tmpdir(), 'ai-proxy-'))
  const script = join(root, 'fake.cjs')
  await writeFile(script, FAKE)
  const service = new AiService(root, socket => ({ file: process.execPath, args: [script, socket] }))
  const access = {
    require() {
      if (!signedIn) throw new HttpRequestError('Administrator sign-in is required', 401)
    },
  }
  const { routes, stop } = aiRoutes(root, access, service)
  const server = createServer((req, res) => {
    const controller = new AbortController()
    res.once('close', () => controller.abort())
    const url = new URL(req.url ?? '/', 'http://localhost')
    const route = routes.find(item => 'path' in item ? item.path === url.pathname : url.pathname.startsWith(item.prefix ?? '\0'))!
    const suffix = 'prefix' in route && route.prefix ? url.pathname.slice(route.prefix.length) : ''
    void Promise.resolve(route.handle({ req, res, url, suffix, method: req.method!, signal: controller.signal } as unknown as Parameters<typeof route.handle>[0]))
      .catch((error: unknown) => {
        if (res.headersSent || res.destroyed) return
        res.writeHead(error instanceof HttpRequestError ? error.status : 500).end(String(error))
      })
  })
  await new Promise<void>(done => server.listen(0, '127.0.0.1', done))
  t.after(async () => {
    stop()
    server.closeAllConnections()
    await new Promise(done => server.close(done))
    await rm(root, { recursive: true, force: true })
  })
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}`
}

const json = { 'Content-Type': 'application/json' }

test('the AI proxy forwards open requests and keeps administration behind the password', async t => {
  const origin = await served(t)
  const found = await (await fetch(`${origin}/api/ai/status`, { headers: { Cookie: 'session=secret' } })).json() as { url: string; headers: Record<string, string>; core: string }
  assert.equal(found.url, '/status')
  assert.equal(found.headers.cookie, undefined)
  assert.equal(found.core, `${origin}`)
  for (const [method, path] of [['PUT', 'settings'], ['GET', 'tokens'], ['POST', 'tokens'], ['DELETE', 'tokens/abcdefabcdef'], ['GET', 'audit'], ['POST', 'providers/openai/test']]) {
    const answer = await fetch(`${origin}/api/ai/${path}`, { method, headers: json, body: ['GET', 'DELETE'].includes(method) ? undefined : '{}' })
    assert.equal(answer.status, 401, `${method} ${path}`)
  }
  assert.equal((await fetch(`${origin}/api/ai/mcp/`)).status, 404)
  assert.equal((await fetch(`${origin}/api/ai/conversations`, { method: 'POST', body: 'x' })).status, 415)
  assert.equal((await fetch(`${origin}/api/ai/conversations`, { method: 'POST', headers: json, body: 'x'.repeat(300_000) })).status, 413)
})

test('an administrator reaches the settings', async t => {
  const origin = await served(t, true)
  const answer = await (await fetch(`${origin}/api/ai/settings`, { method: 'PUT', headers: json, body: '{"a":1}' })).json() as { method: string; body: string }
  assert.deepEqual([answer.method, answer.body], ['PUT', '{"a":1}'])
})

test('MCP requests carry only their own credential and are refused from other sites', async t => {
  const origin = await served(t)
  const headers = { ...json, Authorization: 'Bearer token', 'MCP-Protocol-Version': '2025-11-25', Cookie: 'session=secret' }
  const answer = await fetch(`${origin}/mcp`, { method: 'POST', headers, body: '{}' })
  const found = await answer.json() as { url: string; headers: Record<string, string> }
  assert.equal(found.url, '/mcp/')
  assert.equal(found.headers.authorization, 'Bearer token')
  assert.equal(found.headers['mcp-protocol-version'], '2025-11-25')
  assert.equal(found.headers.cookie, undefined)
  assert.equal(answer.headers.get('x-private'), null)
  assert.equal((await fetch(`${origin}/mcp`, { method: 'POST', headers: { ...headers, Origin: 'https://other.example' }, body: '{}' })).status, 403)
})

test('leaving a stream closes it in the AI process', async t => {
  const origin = await served(t)
  const controller = new AbortController()
  const stream = await fetch(`${origin}/api/ai/conversations/${'a'.repeat(32)}/messages`, { method: 'POST', headers: json, body: '{}', signal: controller.signal })
  const first = await stream.body!.getReader().read()
  assert.match(new TextDecoder().decode(first.value), /event: text/)
  controller.abort()
  await until(async () => (await (await fetch(`${origin}/api/ai/status`)).json() as { left: number }).left, left => left === 1)
})

test('a missing Python feature is reported without affecting the server', async t => {
  const service = new AiService(tmpdir(), () => ({ file: process.execPath, args: ['-e', 'process.exit(1)'] }))
  t.after(() => service.stop())
  const req = Object.assign(new (await import('node:stream')).PassThrough(), { headers: {}, method: 'GET', socket: { localPort: 1 }, iterator: () => [] })
  await assert.rejects(service.forward(req as never, {} as never, '/status', new AbortController().signal), /could not start/)
})

test('plugin research blocks are validated', () => {
  const tool = { id: 'incidents', description: 'Incidents', endpoint: 'history', providers: ['ukmto'], params: { page: { type: 'integer' } } }
  const dataset = { id: 'incidents', name: 'Incidents', description: 'Maritime incidents', providers: ['ukmto'], tools: ['incidents'] }
  const read = readResearch({ tools: [tool], datasets: [dataset] })
  assert.equal(read.tools[0].endpoint, 'history')
  assert.deepEqual(readResearch({}), { datasets: [], tools: [] })
  const invalid: unknown[] = [
    [], { tools: [{ ...tool, endpoint: '../secrets' }] }, { tools: [{ ...tool, endpoint: 'a?b=1' }] }, { tools: [tool, tool] },
    { tools: [{ ...tool, params: { limit: { type: 'integer' } } }] }, { tools: [{ ...tool, params: { x: { type: 'object' } } }] },
    { tools: [], datasets: [dataset] }, { tools: [{ ...tool, description: '' }] },
  ]
  for (const value of invalid) assert.throws(() => readResearch(value), /Invalid plugin research/)
})

test('events split across chunks are read once', () => {
  const first = parseEvents('event: text\ndata: {"delta":"a"}\n\nevent: te')
  assert.deepEqual(first.events, [{ name: 'text', data: { delta: 'a' } }])
  assert.deepEqual(parseEvents(`${first.rest}xt\ndata: {"delta":"b"}\n\n`).events, [{ name: 'text', data: { delta: 'b' } }])
})

test('answers keep text and tool calls in order', () => {
  const step: ToolStep = { id: '1', name: 'get_inventories', arguments: {} }
  let parts: Part[] = withText([], 'Look')
  parts = withText(parts, 'ing')
  parts = withStep(parts, step)
  parts = withStep(parts, { ...step, ok: true, local: { series: { id: 'energy:x', title: 'Stocks', source: 'EIA', basis: 'week', latest: '2026-12-11' }, page: '/cot' } })
  assert.equal(parts.length, 2)
  assert.deepEqual(references(parts), { series: [{ key: 'energy:x', title: 'Stocks', source: 'EIA', latest: '2026-12-11' }], pages: ['/cot'] })
  const at = '2026-12-23T00:00:00Z'
  const messages: Message[] = [
    { id: 1, role: 'user', created_at: at, text: 'Q' },
    { id: 2, role: 'assistant', created_at: at, text: '' },
    { id: 3, role: 'tool', created_at: at, results: [{ ...step, ok: true }] },
    { id: 4, role: 'assistant', created_at: at, text: 'A', model: 'm', stop: 'stop' },
  ]
  const [exchange] = exchanges(messages)
  assert.deepEqual(exchange.answer.parts.map(part => part.kind), ['tools', 'text'])
  assert.equal(exchange.answer.model, 'm')
})
