import assert from 'node:assert/strict'
import { test } from 'node:test'
import { eventsRequest } from '../server/research/events.ts'
import { confirmedReleases } from '../server/research/marketPulse.ts'
import { dayKey, filterItems, groupByDay, whenText, zonedClock, zonedTime } from '../src/lib/catalysts.ts'
import type { CatalystItem } from '../src/types/catalysts.ts'

const q = (text = '') => new URLSearchParams(text)

test('catalyst routes map to Python actions with whitelisted parameters', () => {
  assert.deepEqual(
    eventsRequest(
      'GET',
      '/api/events/calendar',
      q('days=14&importance=notable')
    ),
    {
      action: 'calendar',
      params: {
        days: '14',
        importance: 'notable'
      }
    }
  )
  assert.deepEqual(eventsRequest('GET', '/api/events/catalyst', q('id=cftc_cot:2026-10-27')), { action: 'catalyst', params: { id: 'cftc_cot:2026-10-27' } })
  assert.deepEqual(eventsRequest('GET', '/api/events/releases', q('days=7')), { action: 'releases', params: { days: '7' } })
  assert.throws(() => eventsRequest('GET', '/api/events/calendar', q('id=x')), /Unknown events parameter/)
  assert.throws(() => eventsRequest('POST', '/api/events/calendar', q()), (e: Error & { status?: number }) => e.status === 404)
})

test('times follow each zone’s own daylight-saving dates', () => {
  // 28 Oct 2026: New York still on EDT, Europe already on CET (the one-week mismatch).
  assert.equal(zonedClock('2026-10-28T14:30:00Z', 'America/New_York'), '10:30 EDT')
  assert.equal(zonedClock('2026-10-28T14:30:00Z', 'Europe/Vienna'), '15:30 GMT+1')
  // After 1 Nov the same 10:30 ET release is an hour later in UTC.
  assert.equal(zonedClock('2026-11-04T15:30:00Z', 'America/New_York'), '10:30 EST')
  assert.match(zonedTime('2026-11-04T15:30:00Z', 'America/New_York'), /^Wed 04 Nov 10:30 EST$/)
})

function item(over: Partial<CatalystItem>): CatalystItem {
  return {
    id: 'x:1', type: 'eia_wpsr', title: 'T', short: 'T', source: 'EIA', category: null, reference_period: '1', at: null, date: null, window: null,
    time_known: false, confirmation: 'rule', schedule_note: null, status: 'upcoming', publisher_timezone: 'America/New_York', expected_data: null,
    markets: [], source_url: null, schedule_url: null, notes: [], importance: { level: 'notable', basis: 'measured', reason: '' }, ...over
  }
}

test('calendar days are New York days; estimated items show a window, never a time', () => {
  // 01:00Z on 29 Oct is still 28 Oct in New York.
  assert.equal(dayKey(item({ at: '2026-10-29T01:00:00Z' })), '2026-10-28')
  assert.equal(dayKey(item({ date: '2026-11-10' })), '2026-11-10')
  assert.equal(whenText(item({ date: '2026-11-10', window: ['2026-11-06', '2026-11-13'], confirmation: 'estimated' })), '≈ 6 Nov – 13 Nov')
  assert.equal(whenText(item({ date: '2026-11-30', confirmation: 'tentative' })), 'time not announced')
  assert.equal(whenText(item({})), 'no date')
  const groups = groupByDay([
    item({
      id: 'a',
      at: '2026-10-28T14:30:00Z'
    }),
    item({
      id: 'b',
      at: '2026-10-28T19:30:00Z'
    }),
    item({
      id: 'c',
      date: '2026-10-30'
    })
  ])
  assert.deepEqual(groups.map(([day, rows]) => [day, rows.map(r => r.id)]), [['2026-10-28', ['a', 'b']], ['2026-10-30', ['c']]])
})

test('importance and type filters', () => {
  const rows = [item({ id: 'r', type: 'cftc_cot', importance: { level: 'routine', basis: 'measured', reason: '' } }),
    item({ id: 'n' }), item({ id: 'h', type: 'cl_expiry', importance: { level: 'high_impact', basis: 'measured', reason: '' } })]
  assert.deepEqual(filterItems(rows, { types: null, minImportance: 'notable' }).map(r => r.id), ['n', 'h'])
  assert.deepEqual(filterItems(rows, { types: new Set(['cftc_cot']), minImportance: 'routine' }).map(r => r.id), ['r'])
})

test('Market Pulse takes only first-hand, recent, notable-or-significant releases', () => {
  const now = new Date('2026-10-22T12:00:00Z')
  const base = {
    title: 'EIA WPSR',
    reference_period: '2026-10-16',
    released_date: null,
    headline: ['Crude −3.06 mb'],
    picture: [{ text: 'Crude −2.7% → −3.3%' }],
    deviations: [],
    significance: null,
    link: '/catalysts/x'
  }
  const releases = [
    { ...base, id: 'eia_wpsr:2026-10-16', expected_at: '2026-10-21T14:30:00Z', first_hand: true, importance: { level: 'notable' as const } },
    { ...base, id: 'eia_wpsr:old', expected_at: '2026-09-01T14:30:00Z', first_hand: true, importance: { level: 'notable' as const } },
    { ...base, id: 'eia_wpsr:vintage', expected_at: '2026-10-21T14:30:00Z', first_hand: false, importance: { level: 'notable' as const } },
    { ...base, id: 'cftc_cot:quiet', expected_at: '2026-10-16T19:30:00Z', first_hand: true, importance: { level: 'routine' as const } },
    {
      ...base,
      id: 'cftc_cot:big',
      expected_at: '2026-10-16T19:30:00Z',
      first_hand: true,
      importance: { level: 'routine' as const },
      significance: 'high' as const,
      deviations: [{ label: 'Managed money net', level: 'high' as const, text: 'MM net −40k', chart: null }]
    }
  ]
  const swing = confirmedReleases({ releases }, 'swing', now)
  assert.deepEqual(swing.map(r => r.id), ['eia_wpsr:2026-10-16', 'cftc_cot:big'])
  assert.equal(swing[1].deviations[0].level, 'high')
  assert.deepEqual(swing[0].picture, ['Crude −2.7% → −3.3%'])
  assert.deepEqual(confirmedReleases({ releases }, 'short', now).map(r => r.id), ['eia_wpsr:2026-10-16'])
  assert.deepEqual(confirmedReleases(null, 'swing', now), [])
})
