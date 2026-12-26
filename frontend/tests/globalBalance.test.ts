import assert from 'node:assert/strict'
import { test } from 'node:test'
import { addMonths, cumulativeBalance, cumulativeRange, globalBalanceFromSteo, monthDays, type SteoBalancePage } from '../shared/lib/globalBalance.ts'
import { loadBalanceReleases, loadGlobalBalance } from '../server/research/marketPulse.ts'

// Mirrors steo/build.py balance(): value = production − consumption, volume = value × calendar days,
// status historical only when both inputs are historical.
function page(vintage: string, rows: Array<[string, number, number, 'historical' | 'estimate_forecast']>): SteoBalancePage {
  const days = (p: string) => new Date(Date.UTC(Number(p.slice(0, 4)), Number(p.slice(5, 7)), 0)).getUTCDate()
  return {
    vintage, released: `${vintage}-06`, source: 'https://www.eia.gov/outlooks/steo/',
    series: { papr_world: { definition: 'prod-fp' }, patc_world: { definition: 'cons-fp' }, balance: { definition: 'balance-v1' } },
    curves: {
      papr_world: rows.map(([period, production, , status]) => ({ period, value: production, status })),
      patc_world: rows.map(([period, , consumption, status]) => ({ period, value: consumption, status })),
      balance: rows.map(([period, production, consumption, status]) => ({
        period,
        value: production - consumption,
        volume: (production - consumption) * days(period),
        status
      }))
    }
  }
}

test('calendar days follow the month, including leap February', () => {
  assert.equal(monthDays('2024-02'), 29)
  assert.equal(monthDays('2025-02'), 28)
  assert.equal(monthDays('2026-04'), 30)
  assert.equal(monthDays('2026-12'), 31)
  assert.equal(addMonths('2026-01', -1), '2025-12')
  assert.equal(addMonths('2025-12', 1), '2026-01')
  assert.equal(addMonths('2026-10', -11), '2025-11')
})

test('sign convention: supply above consumption is a positive surplus (implied build)', () => {
  const data = globalBalanceFromSteo(page('2024-04', [['2024-02', 102, 100, 'historical'], ['2024-03', 100, 101.5, 'historical']]))
  const [feb, mar] = data.months
  assert.equal(feb.balance, 2)
  assert.equal(feb.days, 29)
  assert.equal(feb.volume, 58)
  assert.equal(feb.production, 102)
  assert.equal(feb.consumption, 100)
  assert.equal(mar.balance, -1.5)
  assert.equal(mar.volume, -46.5)
  assert.deepEqual(data.warnings, [])
})

test('historical and forecast months are kept apart; observation month is the last reported month', () => {
  const data = globalBalanceFromSteo(page('2026-10', [
    ['2026-08', 106, 105, 'historical'], ['2026-09', 106, 105.5, 'historical'],
    ['2026-10', 107, 105, 'estimate_forecast'], ['2026-11', 107, 106, 'estimate_forecast']
  ]))
  assert.equal(data.observationMonth, '2026-09')
  assert.deepEqual(data.months.map(m => m.status), ['historical', 'historical', 'estimate_forecast', 'estimate_forecast'])
  assert.deepEqual(data.definitions, { production: 'prod-fp', consumption: 'cons-fp' })
  assert.equal(data.vintage, '2026-10')
  // A month is only history when both inputs are (engine status), so a mixed month is never shown as reported.
  const mixed = page('2026-10', [['2026-09', 106, 105, 'historical']])
  mixed.curves.balance![0].status = 'estimate_forecast'
  assert.equal(globalBalanceFromSteo(mixed).months[0].status, 'estimate_forecast')
  assert.equal(globalBalanceFromSteo(mixed).observationMonth, null)
})

test('cumulative balance resets at the window start and sums calendar-day volumes', () => {
  const data = globalBalanceFromSteo(page('2024-05', [
    ['2023-12', 105, 100, 'historical'], // outside a 3-month window: must not carry in
    ['2024-01', 101, 100, 'historical'], ['2024-02', 102, 100, 'historical'], ['2024-03', 100, 101, 'historical'],
    ['2024-04', 103, 100, 'estimate_forecast']
  ]))
  assert.equal(data.observationMonth, '2024-03')
  const w = cumulativeBalance(data, 3)
  assert.equal(w.start, '2024-01')
  assert.equal(w.end, '2024-03')
  assert.deepEqual(w.rows.map(r => r.volume), [31, 58, -31])
  assert.deepEqual(w.rows.map(r => r.cumulative), [31, 89, 58])
  assert.deepEqual(w.missing, [])
  // Window ends at the observation month by default, so forecasts are excluded.
  assert.ok(w.rows.every(r => r.status === 'historical'))
  // An explicit end can include forecasts; statuses carry through (April: 3 mb/d × 30 days).
  const ahead = cumulativeBalance(data, 2, '2024-04')
  assert.deepEqual(ahead.rows.map(r => [r.period, r.cumulative, r.status]), [['2024-03', -31, 'historical'], ['2024-04', 59, 'estimate_forecast']])
})

test('months the release does not publish are reported missing, never filled', () => {
  const data = globalBalanceFromSteo(page('2026-10', [['2026-07', 101, 100, 'historical'], ['2026-09', 101, 100, 'historical']]))
  const w = cumulativeBalance(data, 6)
  assert.deepEqual(w.missing, ['2026-04', '2026-05', '2026-06', '2026-08'])
  assert.deepEqual(w.rows.map(r => r.cumulative), [31, 61])
  assert.deepEqual(cumulativeBalance({ months: [], observationMonth: null }, 12).rows, [])
})

// Custom range -----------------------------------------------------------------------------------------------------
// Each month: production − consumption = 1 mb/d unless set otherwise, so the total equals the calendar days.
const months = (vintage: string, from: string, to: string, lastHistorical: string, balance: (p: string) => number = () => 1) => {
  const rows: Array<[string, number, number, 'historical' | 'estimate_forecast']> = []
  for (let p = from; p <= to; p = addMonths(p, 1)) rows.push([p, 100 + balance(p), 100, p <= lastHistorical ? 'historical' : 'estimate_forecast'])
  return globalBalanceFromSteo(page(vintage, rows))
}

test('custom range is inclusive at both ends and sums March–August 2026 over 184 calendar days', () => {
  const data = months('2026-10', '2025-01', '2027-12', '2026-09', () => -1)
  const r = cumulativeRange(data, '2026-03', '2026-08')
  assert.ok(r.ok)
  assert.equal(r.start, '2026-03')
  assert.equal(r.end, '2026-08')
  assert.deepEqual(r.rows.map(row => row.period), ['2026-03', '2026-04', '2026-05', '2026-06', '2026-07', '2026-08'])
  assert.deepEqual(r.rows.map(row => row.days), [31, 30, 31, 30, 31, 31])
  assert.equal(r.months, 6)
  assert.equal(r.days, 184)
  assert.equal(r.total, -184)
  // Starts from zero: February's −28 is not carried in.
  assert.equal(r.rows[0].cumulative, -31)
  const single = cumulativeRange(data, '2026-04', '2026-04')
  assert.ok(single.ok)
  assert.deepEqual([single.months, single.days, single.total], [1, 30, -30])
})

test('custom range uses each month\'s own calendar days across leap and non-leap Februaries', () => {
  const data = months('2025-01', '2023-01', '2025-12', '2024-12')
  const leap = cumulativeRange(data, '2024-01', '2024-03')
  const plain = cumulativeRange(data, '2023-01', '2023-03')
  assert.ok(leap.ok && plain.ok)
  assert.deepEqual(leap.rows.map(row => row.days), [31, 29, 31])
  assert.deepEqual(plain.rows.map(row => row.days), [31, 28, 31])
  assert.equal(leap.total, 91)
  assert.equal(plain.total, 90)
  const year = cumulativeRange(data, '2024-01', '2024-12')
  assert.ok(year.ok)
  assert.deepEqual([year.months, year.days, year.total], [12, 366, 366])
  // Varying balances: volume is balance × that month's days (2 × 29 + −1.5 × 31).
  const mixed = globalBalanceFromSteo(page('2024-04', [['2024-02', 102, 100, 'historical'], ['2024-03', 100, 101.5, 'historical']]))
  const r = cumulativeRange(mixed, '2024-02', '2024-03')
  assert.ok(r.ok)
  assert.equal(r.total, 58 - 46.5)
})

test('custom range lists months missing inside the release and never fills them', () => {
  const data = globalBalanceFromSteo(page('2026-10', [['2026-03', 101, 100, 'historical'], ['2026-04', 101, 100, 'historical'],
    ['2026-06', 101, 100, 'historical'], ['2026-08', 101, 100, 'historical']]))
  const r = cumulativeRange(data, '2026-03', '2026-08')
  assert.ok(r.ok)
  assert.deepEqual(r.missing, ['2026-05', '2026-07'])
  assert.equal(r.months, 6)
  assert.equal(r.rows.length, 4)
  assert.equal(r.days, 31 + 30 + 30 + 31)
  assert.equal(r.total, 122)
})

test('custom range keeps reported history and estimate / forecast months labeled', () => {
  const data = months('2026-10', '2026-01', '2027-12', '2026-06')
  const r = cumulativeRange(data, '2026-03', '2026-08')
  assert.ok(r.ok)
  assert.deepEqual(r.rows.map(row => row.status), ['historical', 'historical', 'historical', 'historical', 'estimate_forecast', 'estimate_forecast'])
  assert.deepEqual([r.historical, r.forecast], [4, 2])
  const ahead = cumulativeRange(data, '2027-01', '2027-03')
  assert.ok(ahead.ok)
  assert.deepEqual([ahead.historical, ahead.forecast], [0, 3])
})

test('switching vintages recomputes the same interval from that release alone', () => {
  const october = months('2026-10', '2025-01', '2027-12', '2026-09', () => -1)
  const august = months('2026-08', '2025-01', '2027-12', '2026-07', p => p === '2026-08' ? 2 : 0.5)
  const a = cumulativeRange(october, '2026-03', '2026-08'), b = cumulativeRange(august, '2026-03', '2026-08')
  assert.ok(a.ok && b.ok)
  assert.equal(a.total, -184)
  assert.equal(b.total, 0.5 * 153 + 2 * 31)
  assert.deepEqual(b.rows.map(row => row.status).filter(s => s === 'historical').length, 5)
  // A release that ends before the interval is rejected, not padded with another release's months.
  const short = months('2026-03', '2025-01', '2026-06', '2026-02')
  assert.deepEqual(
    cumulativeRange(
      short,
      '2026-03',
      '2026-08'
    ),
    {
      ok: false,
      error: 'STEO 2026-03 publishes 2025-01 to 2026-06; 2026-08 is outside that range.'
    }
  )
})

test('invalid and out-of-range custom months are rejected with a reason', () => {
  const data = months('2026-10', '2025-01', '2027-12', '2026-09')
  const error = (start: string, end: string) => {
    const r = cumulativeRange(data, start, end)
    return r.ok ? null : r.error
  }
  assert.equal(error('2026-08', '2026-03'), 'Start month 2026-08 is after end month 2026-03.')
  assert.equal(error('2026-13', '2026-08'), 'Start month "2026-13" is not a valid YYYY-MM month.')
  assert.equal(error('2026-3', '2026-08'), 'Start month "2026-3" is not a valid YYYY-MM month.')
  assert.equal(error('2026-03', ''), 'End month is not a valid YYYY-MM month.')
  assert.equal(error('2026-03', '2026-00'), 'End month "2026-00" is not a valid YYYY-MM month.')
  assert.equal(error('2024-12', '2025-03'), 'STEO 2026-10 publishes 2025-01 to 2027-12; 2024-12 is outside that range.')
  assert.equal(error('2027-06', '2028-01'), 'STEO 2026-10 publishes 2025-01 to 2027-12; 2028-01 is outside that range.')
  assert.equal(error('2025-01', '2027-12'), null)
  assert.deepEqual(cumulativeRange({ vintage: '2026-10', months: [] }, '2026-03', '2026-08'), { ok: false, error: 'STEO 2026-10 publishes no balance months.' })
})

test('server reads exactly one release: the newest with a world balance, flagged when not the latest', async () => {
  const requested: string[] = []
  const index = { latest: '2026-10', vintages: [
    { vintage: '2026-08', global_balance_available: true }, { vintage: '2026-09', global_balance_available: true },
    { vintage: '2026-10', global_balance_available: false }] }
  const data = await loadGlobalBalance(index, async v => {
    requested.push(v)
    return page(v, [['2026-08', 101, 100, 'historical']])
  })
  assert.deepEqual(requested, ['2026-09'])
  assert.equal(data!.vintage, '2026-09')
  assert.deepEqual(data!.vintages, ['2026-09', '2026-08'])
  assert.match(data!.warnings[0], /STEO 2026-10 has no world production\/consumption pair; showing STEO 2026-09/)
  assert.equal(await loadGlobalBalance({ latest: '2026-10', vintages: [] }, async () => {
    throw new Error('not called')
  }), null)
})

test('a stored volume that disagrees with balance × days is flagged', () => {
  const p = page('2024-03', [['2024-02', 102, 100, 'historical']])
  p.curves.balance![0].volume = 60
  assert.match(globalBalanceFromSteo(p).warnings[0], /2024-02: stored volume does not equal balance × 29 days/)
})

test('point-in-time releases carry the archive release date and each release\'s newest reported-history month', async () => {
  const index = { latest: '2026-10', vintages: [
    { vintage: '2026-08', released: '2026-08-11', sha256: 'a', global_balance_available: true },
    { vintage: '2026-09', released: null, sha256: 'b', global_balance_available: true },
    { vintage: '2026-10', released: '2026-10-06', sha256: 'c', global_balance_available: true },
    { vintage: '2026-07', released: '2026-07-07', sha256: 'd', global_balance_available: false }] }
  const pages: Record<string, SteoBalancePage> = {
    '2026-08': page('2026-08', [['2026-06', 101, 100, 'historical'], ['2026-07', 100, 100.5, 'historical'], ['2026-08', 102, 100, 'estimate_forecast']]),
    '2026-09': page('2026-09', [['2026-07', 100, 100, 'historical']]),
    '2026-10': page('2026-10', [['2026-07', 100, 101, 'historical'], ['2026-09', 99, 100, 'historical'], ['2026-10', 103, 100, 'estimate_forecast']])
  }
  const releases = await loadBalanceReleases(index, async v => pages[v], 3)
  assert.deepEqual(releases, [
    { vintage: '2026-08', released: '2026-08-11', period: '2026-07', balance: -0.5 },
    { vintage: '2026-09', released: null, period: '2026-07', balance: 0 },
    { vintage: '2026-10', released: '2026-10-06', period: '2026-09', balance: -1 }])
  assert.deepEqual(await loadBalanceReleases(null, async () => {
    throw new Error('not called')
  }), [])
})
