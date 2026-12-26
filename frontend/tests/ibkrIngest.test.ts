import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import type { IncomingMessage } from 'node:http'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { Readable } from 'node:stream'
import { authorized, handleIbkr, isIbkrPath, isPrivateAddress, readDotEnv, type IngestRunner } from '../server/operations/ibkrIngest.ts'

const TOKEN = 's3cret-token'
const root = mkdtempSync(join(tmpdir(), 'ibkr-ingest-'))
writeFileSync(join(root, '.env'), `# comment\nSR_INGEST_TOKEN="${TOKEN}"\nIBKR_COLLECTION_MODE=remote\nOTHER=x # trailing\n`)

function request(method: string, body = '', headers: Record<string, string> = {}, address = '192.168.1.20') {
  const req = Readable.from(body ? [Buffer.from(body)] : []) as unknown as IncomingMessage
  Object.assign(req, { method, headers: { 'content-type': 'application/json', ...headers }, socket: { remoteAddress: address } })
  return req
}

const ok = (data: Record<string, unknown>): IngestRunner => async () => JSON.stringify({ ok: true, data })

test('routes, LAN addresses and constant-time bearer check', () => {
  assert.ok(isIbkrPath('/api/ibkr/import'))
  assert.ok(!isIbkrPath('/api/ibkrx'))
  for (const address of ['127.0.0.1', '::1', '::ffff:192.168.0.5', '10.1.2.3', '172.20.0.1', '169.254.1.1', '100.100.1.1', 'fd12:3456::1', 'fe80::1']) {
    assert.ok(isPrivateAddress(address), address)
  }
  for (const address of ['8.8.8.8', '172.32.0.1', '2001:db8::1', '', undefined, 'not-an-ip']) assert.ok(!isPrivateAddress(address), String(address))
  assert.ok(authorized(`Bearer ${TOKEN}`, TOKEN))
  assert.ok(!authorized(`Bearer ${TOKEN}x`, TOKEN))
  assert.ok(!authorized(TOKEN, TOKEN))
  assert.ok(!authorized(undefined, TOKEN))
  assert.ok(!authorized('Bearer ', ''))
  assert.equal(readDotEnv(join(root, '.env')).SR_INGEST_TOKEN, TOKEN)
  assert.equal(readDotEnv(join(root, '.env')).OTHER, 'x')
})

test('dotenv only accepts fixtures within the test session', t => {
  const outside = mkdtempSync(join(dirname(tmpdir()), 'outside-test-session-'))
  t.after(() => rmSync(outside, { recursive: true, force: true }))
  const source = join(outside, '.env')
  const link = join(root, '.env.link')
  writeFileSync(source, 'SR_INGEST_TOKEN=outside-fixture\n')
  symlinkSync(source, link)
  assert.deepEqual(readDotEnv(source), {})
  assert.deepEqual(readDotEnv(link), {})
})

test('import requires the token, JSON and the LAN; the body reaches Python on stdin', async () => {
  const calls: Array<{ args: string[]; input?: string }> = []
  const run: IngestRunner = async (args, _cwd, input) => {
    calls.push({ args, input })
    return JSON.stringify({ ok: true, data: { received: 1, inserted: 1, updated: 0, unchanged: 0, runs_ready: 1 } })
  }
  let analyzed = 0
  const analyze = () => {
    analyzed += 1
  }
  const body = JSON.stringify({ schema: 1, rows: [{ kind: 'future', key: 'future:1', data: { con_id: 1 } }] })

  let result = await handleIbkr(root, request('POST', body), '/api/ibkr/import', run, analyze)
  assert.equal(result.status, 401)
  assert.equal(result.headers?.['WWW-Authenticate'], 'Bearer')
  result = await handleIbkr(root, request('POST', body, { authorization: 'Bearer wrong' }), '/api/ibkr/import', run, analyze)
  assert.equal(result.status, 401)
  assert.ok(!JSON.stringify(result.body).includes(TOKEN))
  result = await handleIbkr(root, request('POST', body, { authorization: `Bearer ${TOKEN}` }, '203.0.113.9'), '/api/ibkr/import', run, analyze)
  assert.equal(result.status, 403)
  result = await handleIbkr(root, request('POST', body, { authorization: `Bearer ${TOKEN}`, 'content-type': 'text/plain' }), '/api/ibkr/import', run, analyze)
  assert.equal(result.status, 415)
  result = await handleIbkr(root, request('GET', '', { authorization: `Bearer ${TOKEN}` }), '/api/ibkr/import', run, analyze)
  assert.equal(result.status, 405)
  assert.equal(calls.length, 0)

  result = await handleIbkr(root, request('POST', body, { authorization: `Bearer ${TOKEN}` }), '/api/ibkr/import', run, analyze)
  assert.equal(result.status, 200)
  assert.deepEqual(calls[0], { args: ['-m', 'backend.markets.options.ingest', 'import'], input: body })
  assert.equal(analyzed, 1)
})

test('Python rejections keep their status and row list; status needs no token', async () => {
  const rejected: IngestRunner = async () => JSON.stringify({
    ok: false,
    status: 422,
    error: '1 of 1 rows rejected',
    rejected: [{
      index: 0,
      key: 'k',
      error: 'bad'
    }]
  })
  const result = await handleIbkr(
    root,
    request(
      'POST',
      '{}',
      { authorization: `Bearer ${TOKEN}` }
    ),
    '/api/ibkr/import',
    rejected,
    () => assert.fail('no analytics')
  )
  assert.equal(result.status, 422)
  assert.deepEqual((result.body as { rejected: unknown[] }).rejected, [{ index: 0, key: 'k', error: 'bad' }])
  const busy: IngestRunner = async () => JSON.stringify({ ok: false, status: 503, error: 'database unavailable: locked' })
  assert.equal((await handleIbkr(root, request('POST', '{}', { authorization: `Bearer ${TOKEN}` }), '/api/ibkr/import', busy)).status, 503)

  const status = await handleIbkr(root, request('GET'), '/api/ibkr/status', ok({ runs_pending_analysis: 0 }))
  assert.equal(status.status, 200)
  assert.deepEqual(status.body, { ok: true, runs_pending_analysis: 0, enabled: true })
  assert.equal((await handleIbkr(root, request('GET', '', {}, '8.8.8.8'), '/api/ibkr/status', ok({}))).status, 403)
})

test('import is disabled on a host that collects directly (IBKR_COLLECTION_MODE not remote)', async () => {
  const direct = mkdtempSync(join(tmpdir(), 'ibkr-ingest-direct-'))
  writeFileSync(join(direct, '.env'), `SR_INGEST_TOKEN="${TOKEN}"\nIBKR_HOST=tws.example\n`)
  let called = false
  const run: IngestRunner = async () => {
    called = true
    return JSON.stringify({ ok: true, data: {} })
  }
  const result = await handleIbkr(direct, request('POST', '{"schema":2,"rows":[]}', { authorization: `Bearer ${TOKEN}` }),
    '/api/ibkr/import', run)
  assert.equal(result.status, 503)
  assert.match(String(result.body.error), /collects directly/)
  assert.equal(called, false)  // nothing reaches the importer
  const status = await handleIbkr(direct, request('GET'), '/api/ibkr/status', ok({}))
  assert.equal(status.body.enabled, false)
})

test('import is disabled without a configured token', async () => {
  const empty = mkdtempSync(join(tmpdir(), 'ibkr-ingest-none-'))
  writeFileSync(join(empty, '.env'), 'IBKR_COLLECTION_MODE=remote\n')
  const saved = process.env.SR_INGEST_TOKEN
  delete process.env.SR_INGEST_TOKEN
  try {
    const result = await handleIbkr(empty, request('POST', '{}', { authorization: 'Bearer anything' }), '/api/ibkr/import', ok({}))
    assert.equal(result.status, 503)
  } finally {
    if (saved !== undefined) process.env.SR_INGEST_TOKEN = saved
  }
})

test('imported futures curves (wire schema 2) start the publisher; a curve-free batch with nothing pending does not', async () => {
  const body = JSON.stringify({ schema: 2, origin: 'ibkr-mac', rows: [] })
  const auth = { authorization: `Bearer ${TOKEN}` }
  let analyzed = 0
  const analyze = () => {
    analyzed += 1
  }
  const curves = ok({ received: 2, inserted: 2, updated: 0, unchanged: 0, runs_ready: 0, runs_pending_analysis: 0, curves_pending_publish: 2 })
  assert.equal((await handleIbkr(root, request('POST', body, auth), '/api/ibkr/import', curves, analyze)).status, 200)
  assert.equal(analyzed, 1)
  const idle = ok({ received: 2, inserted: 0, updated: 0, unchanged: 2, runs_ready: 0, runs_pending_analysis: 0, curves_pending_publish: 0 })
  await handleIbkr(root, request('POST', body, auth), '/api/ibkr/import', idle, analyze)
  assert.equal(analyzed, 1)
})
