import assert from 'node:assert/strict'
import { test } from 'node:test'
import { inventoryContext, inventorySnapshotMatches } from '../shared/lib/inventorySnapshot.ts'
import type { ChinaProductsResponse } from '../shared/types/data.ts'

test('metrics require the digest of the exact observation CSV, including old revisions', () => {
  assert.equal(inventorySnapshotMatches({ _data_sha256: 'current' }, 'current'), true)
  assert.equal(inventorySnapshotMatches({ _data_sha256: 'older' }, 'current'), false)
  assert.equal(inventorySnapshotMatches({}, 'current'), false)
  assert.equal(inventorySnapshotMatches(null, 'current'), false)
})

const data: ChinaProductsResponse = {
  status: 'ok', checkedAt: '2026-09-24',
  meta: { id: 'china_products_weekly', source: 'Mysteel', unit: 'metric_tonnes', frequency: 'weekly' },
  points: [{ date: '2026-09-24', gasoline: 100, diesel: 200 }],
  metrics: { gasoline: null, diesel: null, combined: null, interpretation: 'Tighter product-market balance.' }
}

test('product-market interpretation is dated and suppressed for stale or failed syncs', () => {
  assert.match(inventoryContext(data, new Date('2026-10-03')), /^As of 2026-09-24:/)
  assert.match(inventoryContext(data, new Date('2026-10-10')), /unavailable/)
  assert.match(inventoryContext(data, new Date('2026-11-03')), /unavailable/)
  assert.match(inventoryContext({ ...data, status: 'error' }, new Date('2026-10-03')), /unavailable/)
  assert.match(inventoryContext({ ...data, metrics: null }, new Date('2026-10-03')), /Insufficient/)
})
