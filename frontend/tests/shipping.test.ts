import assert from 'node:assert/strict'
import { test } from 'node:test'
import { shippingChart, shippingGroups } from '../src/lib/shipping.ts'
import type { ShippingPoint } from '../shared/types/shipping.ts'

function row(date: string, value: number, extra: Partial<ShippingPoint> = {}): ShippingPoint {
  return { date, value, region_id: 'hormuz', region_sha256: 'region-v1', product: 'ais_presence',
    metric: 'daily_tanker_count', unit: 'observed vessel identities', dataset: 'presence:v4.0',
    methodology_id: 'v1', unknown_vessel_count: 0, classified_vessel_count: value,
    query_complete: true, retrieved_at: '2026-10-08', quality_notes: '', ...extra }
}

test('calendar-day means require complete windows and preserve observed zero', () => {
  const rows = Array.from({ length: 30 }, (_, i) => row(new Date(Date.UTC(2026, 8, i + 1)).toISOString().slice(0, 10), i))
  const points = shippingChart(rows)
  assert.equal(points[0].value, 0)
  assert.equal(points[5].avg7, null)
  assert.equal(points[6].avg7, 3)
  assert.equal(points[29].avg30, 14.5)
  const missing = shippingChart(rows.filter(point => point.date !== '2026-09-25'))
  assert.equal(missing.at(-1)?.avg7, null)
  assert.equal(missing.at(-1)?.avg30, null)
  assert.equal(missing.find(point => point.date === '2026-09-25')?.value, null)
})

test('same-date YoY uses a positive prior and does not roll leap day', () => {
  const points = shippingChart([row('2025-09-01', 10), row('2026-09-01', 15)])
  assert.equal(points.at(-1)?.yoy, 50)
  assert.equal(shippingChart([row('2025-09-01', 0), row('2026-09-01', 15)]).at(-1)?.yoy, null)
  assert.equal(shippingChart([row('2023-03-01', 10), row('2024-02-29', 15)]).at(-1)?.yoy, null)
})

test('dataset, geography and method changes cannot create artificial YoY', () => {
  const groups = shippingGroups([row('2025-09-01', 10), row('2026-09-01', 15, { dataset: 'presence:v5' }),
    row('2026-09-02', 12, { region_sha256: 'region-v2' }), row('2026-09-03', 12, { methodology_id: 'v2' })], 'daily_tanker_count')
  assert.equal(groups.size, 4)
  for (const rows of groups.values()) assert.equal(shippingChart(rows).at(-1)?.yoy, null)
})

test('unresolved tanker classification remains a gap with its diagnostic count', () => {
  const points = shippingChart([row('2026-09-01', 0, { value: null, unknown_vessel_count: 23 })])
  assert.equal(points[0].value, null)
  assert.equal(points[0].unknown, 23)
  assert.equal(points[0].avg7, null)
})

test('confirmed lower bounds remain visible but cannot create tanker averages or YoY', () => {
  const rows = Array.from(
    { length: 30 },
    (_, i) => row(
      new Date(Date.UTC(
        2026,
        8,
        i + 1
      )).toISOString().slice(
        0,
        10
      ),
      3,
      {
        is_lower_bound: true,
        unknown_vessel_count: 20
      }
    )
  )
  rows.unshift(row('2025-09-30', 2))
  const last = shippingChart(rows).at(-1)!
  assert.equal(last.value, 3)
  assert.equal(last.avg7, null)
  assert.equal(last.avg30, null)
  assert.equal(last.yoy, null)
})
