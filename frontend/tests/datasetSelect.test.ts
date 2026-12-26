import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import {
  DatasetIntegrityError, fileDatasetBackend, selectDataset, selectDatasets, selectFromText, setDatasetBackend,
  type DatasetBackend, type SelectRequest
} from '../server/storage/datasets.ts'

const csv = 'code,name,date\n067651,WTI,2026-01-02\n023651,Gas,2026-01-09\n067651,WTI,2026-01-09\n,Brent,2026-01-01\n'

test('selections follow storage/select.py: filters, latest per group (ties: last row), projection', () => {
  assert.equal(selectFromText(csv, {}), csv)
  assert.equal(selectFromText(csv, { where: { code: ['067651'] }, columns: ['date', 'code'] }),
    'code,date\n067651,2026-01-02\n067651,2026-01-09\n')
  assert.equal(selectFromText(csv, { where: { code: [''] } }), 'code,name,date\n,Brent,2026-01-01\n')
  assert.equal(selectFromText(csv, { where: { absent: [''] } }), csv, 'a missing column is empty')
  assert.equal(selectFromText(csv, { where: { name: [] } }), 'code,name,date\n')
  assert.equal(selectFromText(csv, { latest: { by: ['code'], max: 'date' } }),
    'code,name,date\n023651,Gas,2026-01-09\n067651,WTI,2026-01-09\n,Brent,2026-01-01\n')
  assert.throws(() => selectFromText('a,b\n1,2,3\n', { where: { a: ['1'] } }), /Invalid processed CSV/)
})

test('selections issued together share one backend call and are cached until the database commits', async () => {
  const root = await mkdtemp(join(tmpdir(), 'select-test-'))
  const calls: SelectRequest[][] = []
  const backend = {
    async read() {
      return {}
    }, async list() {
      return []
    }, async *lines() {},
    async select(_root: string, requests: SelectRequest[]) {
      calls.push(requests)
      return requests.map(r => r.path.includes('missing') ? { text: null }
        : r.expectSha256 === 'bad' ? { text: null, error: 'Processed snapshot integrity check failed' }
          : { text: selectFromText(csv, r) })
    }
  } as DatasetBackend
  setDatasetBackend(backend)
  try {
    const [a, b, c] = await Promise.all([
      selectDataset(root, { path: 'data/clean/cftc/x.csv', where: { code: ['067651'] } }),
      selectDataset(root, { path: join(root, 'data/clean/eia/y.csv'), columns: ['name'] }),
      selectDatasets(root, [{ path: 'data/clean/eia/missing.csv' }])
    ])
    assert.equal(calls.length, 1, 'one storage process for the whole response')
    // Order inside the batch follows async timing of the three callers, so look requests up by path.
    const sent = calls[0].map(r => r.path)
    assert.ok(sent.includes('data/clean/eia/y.csv'), 'paths are sent root-relative')
    assert.ok(sent.every(path => !path.startsWith('/')), 'no absolute path reaches the backend')
    assert.equal(a, 'code,name,date\n067651,WTI,2026-01-02\n067651,WTI,2026-01-09\n')
    assert.equal(b, 'name\nWTI\nGas\nWTI\nBrent\n')
    assert.deepEqual(c, [null])
    await selectDataset(root, { path: 'data/clean/cftc/x.csv', where: { code: ['067651'] } })
    assert.equal(calls.length, 1, 'repeated selection served from the cache')
    await assert.rejects(selectDataset(root, { path: 'data/clean/eia/missing.csv' }), /ENOENT/)
    await assert.rejects(selectDataset(root, { path: 'data/clean/eia/z.csv', expectSha256: 'bad' }), DatasetIntegrityError)
    await assert.rejects(selectDataset(root, { path: 'data/clean/eia/z.csv', expectSha256: 'bad' }), DatasetIntegrityError)
    assert.equal(calls.length, 3, 'failed selections are not cached')
  } finally {
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  }
})

test('the file backend selects from plain CSV fixtures and checks digests', async () => {
  setDatasetBackend(fileDatasetBackend)
  const root = await mkdtemp(join(tmpdir(), 'select-file-'))
  try {
    const { mkdir, writeFile } = await import('node:fs/promises')
    await mkdir(join(root, 'data/clean/cftc'), { recursive: true })
    await writeFile(join(root, 'data/clean/cftc/x.csv'), csv)
    const digest = (await import('node:crypto')).createHash('sha256').update(csv).digest('hex')
    assert.equal(await selectDataset(root, { path: 'data/clean/cftc/x.csv', expectSha256: digest, where: { name: ['Gas'] } }),
      'code,name,date\n023651,Gas,2026-01-09\n')
    await assert.rejects(selectDataset(root, { path: 'data/clean/cftc/x.csv', expectSha256: '0'.repeat(64) }), DatasetIntegrityError)
  } finally {
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  }
})
