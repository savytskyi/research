import assert from 'node:assert/strict'
import { test } from 'node:test'
import { chartRows, cumulative, LABELS, latest, missingText, periodLabel, spanRows, windowTotal } from '../src/lib/chinaBalance.ts'
import { INVENTORY_ENDPOINTS } from '../server/research/inventoryIntel.ts'
import type { ChinaBalanceRow } from '../shared/types/inventoryIntel.ts'

const days = (month: string) => new Date(Date.UTC(Number(month.slice(0, 4)), Number(month.slice(5, 7)), 0)).getUTCDate()

function month(period: string, residual: number | null, flows: Partial<ChinaBalanceRow> = {}): ChinaBalanceRow {
  const d = days(period)
  return {
    period, kind: 'month', start: `${period}-01`, end: `${period}-${d}`, days: d,
    imports: 9, production: 4.4, throughput: 14, exports: 0.05, residual, residual_mb: residual == null ? null : residual * d,
    available_date: residual == null ? null : `${period}-28`, missing: residual == null ? { exports: 'not stored' } : {}, inputs: {}, ...flows
  }
}

function janFeb(year: string, residual: number): ChinaBalanceRow {
  const d = days(`${year}-02`) + 31
  return { ...month(`${year}-02`, residual), period: `${year}-01/02`, kind: 'jan_feb_combined', start: `${year}-01-01`, days: d, residual_mb: residual * d }
}

test('period labels name combined January–February releases', () => {
  assert.equal(periodLabel(month('2026-03', 1)), 'Mar 2026')
  assert.equal(periodLabel(janFeb('2026', 1)), 'Jan–Feb 2026')
})

test('cumulative volume starts at zero and restarts after a gap, never bridging it', () => {
  const rows = [month('2024-01', 1), month('2024-02', -0.5), month('2024-03', null), month('2024-04', 2)]
  const sums = cumulative(rows)
  assert.equal(sums[0].cumulative, 31)
  assert.equal(sums[1].cumulative, 31 - 0.5 * 29)
  assert.equal(sums[2].cumulative, null)
  assert.deepEqual([sums[3].cumulative, sums[3].restarted], [60, true])
  assert.equal(sums[0].restarted, false)
})

test('a combined January–February period adds its 59-day volume once', () => {
  const sums = cumulative([month('2025-12', 1), janFeb('2026', 1.2), month('2026-03', 1)])
  assert.equal(sums[1].cumulative! - sums[0].cumulative!, 1.2 * 59)
  assert.equal(chartRows([janFeb('2026', 1.2)])[0].combined, true)
})

test('windows count calendar months, so a combined period counts as two', () => {
  const rows = [month('2025-11', 1), month('2025-12', 1), janFeb('2026', 1), month('2026-03', 1)]
  assert.deepEqual(spanRows(rows, '12M').map(r => r.period), ['2025-11', '2025-12', '2026-01/02', '2026-03'])
  const long = Array.from({ length: 30 }, (_, i) => month(`${2024 + Math.floor(i / 12)}-${String(i % 12 + 1).padStart(2, '0')}`, 1))
  assert.equal(spanRows(long, '12M').length, 12)
  assert.equal(spanRows(long, '12M')[0].period, '2025-07')
  assert.equal(spanRows(long, 'All').length, 30)
})

test('a window total needs every period; otherwise it names the missing ones', () => {
  assert.equal(windowTotal([month('2026-05', 1), month('2026-06', -1)]).total, 31 - 30)
  assert.deepEqual(windowTotal([month('2026-05', 1), month('2026-06', null)]), { total: null, missing: ['2026-06'] })
  assert.equal(windowTotal([]).total, null)
})

test('latest separates the newest residual from newer flows still waiting for an input', () => {
  const rows = [month('2026-08', -0.7), month('2026-09', null, { exports: null })]
  const { complete, flows } = latest(rows)
  assert.equal(complete!.period, '2026-08')
  assert.equal(flows!.period, '2026-09')
  assert.equal(missingText(flows!.missing), 'exports (not stored)')
  assert.equal(latest([month('2026-08', -0.7)]).flows, null)
})

test('labels call the residual a model and never present JODI intake as measured runs', () => {
  assert.match(LABELS.residual, /model residual/)
  assert.match(LABELS.chip, /not reported inventory/)
  assert.match(LABELS.throughput, /NBS/)
  assert.doesNotMatch(LABELS.throughput, /JODI/)
  assert.match(LABELS.jodiIntake, /calculated/)
  assert.match(LABELS.jodiIntake, /not measured/)
})

test('the China balance is registered as an inventory endpoint', () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('china_balance'))
})
