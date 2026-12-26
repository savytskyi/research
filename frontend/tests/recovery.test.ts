import assert from 'node:assert/strict'
import { mkdtemp, readdir, writeFile, mkdir, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { WriteStream } from 'node:fs'
import { Readable } from 'node:stream'
import { setImmediate } from 'node:timers/promises'
import test from 'node:test'
import type { IncomingMessage } from 'node:http'
import { acceptList, canUpload, filterTasks, sortTasks } from '../src/lib/recovery.ts'
import { handleRecovery, receiveFile, RecoveryApiError } from '../server/operations/recovery.ts'

const task = (id: number, status: string, updated: string, extra = {}) =>
  ({ id, status, updated_at: updated, period: '2026-10', source: 'opec', reason: 'http_403', upload_supported: 1, ...extra }) as never

test('unresolved tasks sort first by urgency, then newest', () => {
  const sorted = sortTasks([task(1, 'completed', '2026-11-05'), task(2, 'download_failed', '2026-11-04'),
    task(3, 'pending_download', '2026-11-01'), task(4, 'pending_download', '2026-11-03'), task(5, 'validation_failed', '2026-11-02')])
  assert.deepEqual(sorted.map((t: { id: number }) => t.id), [4, 3, 5, 2, 1])
})

test('filters hide completed unless asked and match source/status/reason', () => {
  const tasks = [task(1, 'completed', 'a'), task(2, 'pending_download', 'b'), task(3, 'download_failed', 'c', { source: 'jodi', reason: 'timeout' })]
  const base = { source: '', status: '', reason: '', showResolved: false }
  assert.deepEqual(filterTasks(tasks, base).map((t: { id: number }) => t.id), [2, 3])
  assert.deepEqual(filterTasks(tasks, { ...base, showResolved: true }).map((t: { id: number }) => t.id), [1, 2, 3])
  assert.deepEqual(filterTasks(tasks, { ...base, status: 'completed' }).map((t: { id: number }) => t.id), [1])
  assert.deepEqual(filterTasks(tasks, { ...base, source: 'jodi' }).map((t: { id: number }) => t.id), [3])
  assert.deepEqual(filterTasks(tasks, { ...base, reason: 'http_403' }).map((t: { id: number }) => t.id), [2])
})

test('upload is offered only for open tasks with an adapter', () => {
  assert.equal(canUpload({ upload_supported: 1, status: 'pending_download' }), true)
  assert.equal(canUpload({ upload_supported: 0, status: 'download_failed' }), false)
  assert.equal(canUpload({ upload_supported: 1, status: 'processing' }), false)
  assert.equal(canUpload({ upload_supported: 1, status: 'completed' }), false)
  assert.equal(acceptList(['pdf', 'xlsx']), '.pdf,application/pdf,.xlsx')
})

function request(method: string, body: Buffer | string, headers: Record<string, string>) {
  const stream = Readable.from([Buffer.from(body)]) as unknown as IncomingMessage
  Object.assign(stream, { method, headers })
  return stream
}

test('uploads need octet-stream, respect the size limit and pass the stored file to Python', async () => {
  const root = await mkdtemp(join(tmpdir(), 'recovery-api-'))
  try {
    await mkdir(join(root, 'config'))
    await writeFile(join(root, 'config/recovery.json'), JSON.stringify({ max_upload_bytes: 10 }))
    const calls: string[][] = []
    const run = async (args: string[]) => {
      calls.push(args)
      return JSON.stringify({ ok: true, data: { upload: { status: 'queued' } } })
    }
    const json = async () => ({})
    const url = (path: string) => new URL(`http://x${path}`)
    await assert.rejects(handleRecovery(root, request('POST', 'x', { 'content-type': 'multipart/form-data' }), url('/api/recovery/upload?id=1'), json, run),
      (error: RecoveryApiError) => error.status === 415)
    await assert.rejects(handleRecovery(
      root,
      request(
        'POST',
        '01234567890',
        { 'content-type': 'application/octet-stream' }
      ),
      url('/api/recovery/upload?id=1'),
      json,
      run
    ),
      (error: RecoveryApiError) => error.status === 413)
    assert.deepEqual(await readdir(join(root, 'data/recovery/incoming')), [])  // partial file removed
    await handleRecovery(
      root,
      request(
        'POST',
        '%PDF-1.4',
        { 'content-type': 'application/octet-stream' }
      ),
      url('/api/recovery/upload?id=7&filename=momr.pdf&revision=1'),
      json,
      run
    )
    const params = JSON.parse(calls[0][3])
    assert.equal(calls[0][2], 'register-upload')
    assert.deepEqual([params.id, params.filename, params.allow_revision], [7, 'momr.pdf', true])
    assert.match(params.incoming, /^[a-f0-9]{32}\.part$/)
    await handleRecovery(root, request('POST', '%PDF-1.4', { 'content-type': 'application/octet-stream' }),
      url('/api/recovery/manual-upload?source=opec&report=momr&filename=report.pdf'), json, run)
    const direct = JSON.parse(calls[1][3])
    assert.equal(direct.direct, true)
    assert.equal(direct.source, 'opec')
    assert.equal(direct.report, 'momr')
    assert.equal(direct.period, null)
    assert.deepEqual(await readdir(join(root, 'data/recovery/incoming')), [])
    await assert.rejects(handleRecovery(root, request('POST', '{}', { 'content-type': 'text/plain' }), url('/api/recovery/retry'), json, run),
      (error: RecoveryApiError) => error.status === 415)
    const failing = async () => JSON.stringify({ ok: false, status: 409, error: 'busy' })
    await assert.rejects(handleRecovery(root, request('GET', '', {}), url('/api/recovery/task?id=1'), json, failing),
      (error: RecoveryApiError) => error.status === 409 && error.message === 'busy')
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('a failed disk write between upload chunks rejects and removes the partial file', async t => {
  const root = await mkdtemp(join(tmpdir(), 'recovery-disk-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const failed = Promise.withResolvers<void>()
  t.mock.method(WriteStream.prototype, '_write', (_chunk: Buffer, _encoding: string, done: (error: Error) => void) => {
    process.nextTick(() => {
      done(new Error('disk full'))
      failed.resolve()
    })
  })
  const stream = Readable.from((async function* () {
    yield Buffer.from('abc')
    await failed.promise
    await setImmediate()   // the write stream reports the error before the next chunk
    yield Buffer.from('def')
  })())
  const req = Object.assign(stream, { headers: {} }) as unknown as IncomingMessage
  await assert.rejects(receiveFile(root, req, 100), /disk full/)
  assert.deepEqual(await readdir(join(root, 'data/recovery/incoming')), [])
})

test('concurrent oversized uploads leave no incoming files', async t => {
  const root = await mkdtemp(join(tmpdir(), 'recovery-concurrent-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const uploads = Array.from({ length: 32 }, () =>
    receiveFile(root, request('POST', '01234567890', {}), 10))
  const results = await Promise.allSettled(uploads)
  for (const result of results) {
    assert.equal(result.status, 'rejected')
    assert.ok(result.reason instanceof RecoveryApiError)
    assert.equal(result.reason.status, 413)
  }
  assert.deepEqual(await readdir(join(root, 'data/recovery/incoming')), [])
})
