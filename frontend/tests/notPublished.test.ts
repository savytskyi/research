import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadOilMarket } from '../server/research/oilMarket.ts'
import { isNotCollected, NotPublishedError } from '../server/infra/notPublished.ts'

test('an oil-market history that was never saved is an empty list; the latest assessment is "not published"', async () => {
  const root = mkdtempSync(join(tmpdir(), 'oil-market-'))
  mkdirSync(join(root, 'data', 'derived'), { recursive: true })
  assert.deepEqual(await loadOilMarket(root, null, true), [])
  await assert.rejects(loadOilMarket(root, null, false), (error: unknown) =>
    error instanceof NotPublishedError && error.status === 503 && /No oil-market assessment has been saved yet/.test(error.message))
})

test('a corrupt history is still an error, not an empty state', async () => {
  const root = mkdtempSync(join(tmpdir(), 'oil-market-'))
  mkdirSync(join(root, 'data', 'derived', 'oil_market'), { recursive: true })
  writeFileSync(join(root, 'data', 'derived', 'oil_market', 'history.json'), '{not json')
  await assert.rejects(loadOilMarket(root, null, true), (error: unknown) => !(error instanceof NotPublishedError))
})

test('inputs not collected yet are recognized; other errors stay server errors', () => {
  const enoent = Object.assign(new Error("ENOENT: no such file or directory, open 'data/clean/asian_oil/x.json'"), { code: 'ENOENT' })
  assert.equal(isNotCollected(enoent), true)
  assert.equal(isNotCollected(new Error('ENOENT: dataset not stored: data/clean/cftc/cftc_disaggregated_all.csv')), true)
  assert.equal(isNotCollected(new Error('Positioning model failed: FileNotFoundError: dataset clean.cftc.cl_nymex')), true)
  assert.equal(isNotCollected(new Error('STEO prepared data unavailable. Run python steo/sync.py')), true)
  assert.equal(isNotCollected(new Error('Invalid dimension')), false)
  assert.equal(isNotCollected(new SyntaxError('Unexpected token } in JSON')), false)
})
