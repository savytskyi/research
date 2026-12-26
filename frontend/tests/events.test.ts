import assert from 'node:assert/strict'
import { test } from 'node:test'
import { assertEventsAccess, eventsRequest, handleEvents, isEventsPath } from '../server/research/events.ts'
import { countdown, formatMetricValue, formatPercentile, formatZ, liveStatus } from '../src/lib/events.ts'

const q = (text = '') => new URLSearchParams(text)

test('events routes map to Python actions with whitelisted parameters', () => {
  assert.equal(isEventsPath('/api/events/upcoming'), true)
  assert.equal(isEventsPath('/api/eventsx'), false)
  assert.deepEqual(eventsRequest('GET', '/api/events/upcoming', q('type=eia_wpsr&limit=5')), { action: 'upcoming', params: { type: 'eia_wpsr', limit: '5' } })
  assert.deepEqual(eventsRequest('GET', '/api/events/detail', q('id=eia_wpsr:2026-10-09')), { action: 'event', params: { id: 'eia_wpsr:2026-10-09' } })
  assert.equal(eventsRequest('GET', '/api/events/historical', q('metric=crude&type=eia_wpsr')).action, 'historical')
  assert.throws(() => eventsRequest('GET', '/api/events/upcoming', q('id=x')), /Unknown events parameter/)
  assert.throws(() => eventsRequest('POST', '/api/events/upcoming', q()), (e: Error & { status?: number }) => e.status === 404)
  assert.throws(() => eventsRequest('GET', '/api/events/expectations', q()), (e: Error & { status?: number }) => e.status === 404)
})

test('expectation bodies are validated before reaching Python; backfill is CLI-only', () => {
  const ok = eventsRequest(
    'POST',
    '/api/events/expectations',
    q(),
    {
      id: 'eia_wpsr:2026-10-09',
      values: {
        crude: '-1.8m',
        gasoline: 0.4,
        jet: null
      },
      source: 'Example survey'
    }
  )
  assert.deepEqual(
    ok,
    {
      action: 'expect',
      params: {
        id: 'eia_wpsr:2026-10-09',
        values: {
          crude: '-1.8m',
          gasoline: 0.4,
          jet: null
        },
        source: 'Example survey',
        note: null
      }
    }
  )
  const bad: Array<Record<string, unknown>> = [
    { values: { crude: '-1' } },
    { id: 'x', values: [] },
    { id: 'x', values: {} },
    { id: 'x', values: { crude: { nested: 1 } } },
    { id: 'x', values: { 'Crude Oil': '1' } },
    { id: 'x', values: { crude: '1' }, backfill: true },
    { id: 'x', values: { crude: '1' }, source: 5 }
  ]
  for (const body of bad) assert.throws(
    () => eventsRequest(
      'POST',
      '/api/events/expectations',
      q(),
      body
    ),
    (e: Error & { status?: number }) => e.status === 400,
    JSON.stringify(body)
  )
})

test('Python envelopes are relayed with their HTTP status', async () => {
  const calls: string[][] = []
  const data = await handleEvents(
    '/repo',
    'GET',
    '/api/events/upcoming',
    q(),
    {},
    async (args) => {
      calls.push(args)
      return '{"ok":true,"data":{"events":[]}}'
    }
  )
  assert.deepEqual(data, { events: [] })
  assert.deepEqual(calls[0], ['-m', 'backend.analytics.events.api', 'upcoming', '{}'])
  await assert.rejects(handleEvents('/repo', 'POST', '/api/events/expectations', q(), { id: 'eia_wpsr:2026-10-02', values: { crude: '-1m' } },
    async () => '{"ok":false,"status":409,"error":"expectations are frozen"}'), (e: Error & { status?: number }) => e.status === 409 && /frozen/.test(e.message))
})

test('metric values keep their units; changes are signed and missing values stay visible', () => {
  const stock = { units: 'million barrels', basis: 'change' as const }
  const flow = { units: 'kb/d', basis: 'level' as const }
  const util = { units: 'percentage points', basis: 'change' as const }
  assert.equal(formatMetricValue(-3.186, stock), '−3.19 mb')
  assert.equal(formatMetricValue(0.4, stock), '+0.40 mb')
  assert.equal(formatMetricValue(13979, flow), '13,979 kb/d')
  assert.equal(formatMetricValue(120, flow, true), '+120 kb/d')
  assert.equal(formatMetricValue(0.2, util), '+0.2 pp')
  assert.equal(formatMetricValue(null, stock), '—')
  assert.equal(formatZ(-1.234), '−1.23σ')
  assert.equal(formatZ(null), '—')
  assert.equal(formatPercentile(92.6), '93rd pct')
  assert.equal(formatPercentile(11), '11th pct')
  assert.equal(formatPercentile(null), null)
})

test('countdown and live status flip at the scheduled time', () => {
  const at = '2026-10-15T15:00:00Z'
  const t = Date.parse(at)
  assert.equal(countdown(at, t - (2 * 86_400_000 + 3 * 3_600_000)), 'in 2d 3h')
  assert.equal(countdown(at, t - 42 * 60_000 - 10_000), 'in 42m 10s')
  assert.equal(countdown(at, t + 2 * 3_600_000), '2h 0m ago')
  assert.equal(liveStatus('upcoming', at, t - 1), 'upcoming')
  assert.equal(liveStatus('upcoming', at, t), 'awaiting')
  assert.equal(liveStatus('upcoming', at, t + 31 * 3_600_000), 'overdue')
  assert.equal(liveStatus('released', at, t + 31 * 3_600_000), 'released')
})

test('API weekly entries: shape checks before Python; numbers stay text so units are never guessed', () => {
  assert.deepEqual(eventsRequest('GET', '/api/events/api-weekly', q('limit=12')), { action: 'api_weekly', params: { limit: '12' } })
  const ok = eventsRequest('POST', '/api/events/api-weekly/observations', q(), {
    week_ending: '2026-11-06', values: { crude: '+7.0m', cushing: '237k', gasoline: null }, source: 'Example calendar', source_url: '', kind: 'actual'
  })
  assert.deepEqual(
    ok,
    {
      action: 'api_observe',
      params: {
        week_ending: '2026-11-06',
        kind: 'actual',
        source: 'Example calendar',
        values: {
          crude: '+7.0m',
          cushing: '237k',
          gasoline: null
        }
      }
    }
  )
  const bad: Array<Record<string, unknown>> = [
    { values: { crude: '1m' }, source: 'A' },
    { week_ending: '2026-11-06', values: { crude: '1m' } },
    { week_ending: '2026-11-06', source: 'A', values: { crude: 9 } },
    { week_ending: '2026-11-06', source: 'A', values: { jet: '1m' } },
    { week_ending: '2026-11-06', source: 'A', values: {} },
    { week_ending: '2026-11-06', source: 'A', values: { crude: '1m' }, primary: true },
    { week_ending: '2026-11-06', source: 'A'.repeat(301), values: { crude: '1m' } }
  ]
  for (const body of bad) assert.throws(
    () => eventsRequest(
      'POST',
      '/api/events/api-weekly/observations',
      q(),
      body
    ),
    (e: Error & { status?: number }) => e.status === 400
  )
  assert.throws(() => eventsRequest('GET', '/api/events/api-weekly/observations', q()), (e: Error & { status?: number }) => e.status === 404)
})

test('API weekly routes are LAN-only', () => {
  for (const path of ['/api/events/api-weekly', '/api/events/api-weekly/observations', '/api/events/api-weekly/news-review']) {
    assert.doesNotThrow(() => assertEventsAccess(path, '127.0.0.1'))
    assert.doesNotThrow(() => assertEventsAccess(path, '::ffff:192.168.65.1')) // Docker Desktop nginx peer
    assert.doesNotThrow(() => assertEventsAccess(path, '::ffff:192.168.1.20'))
    assert.throws(() => assertEventsAccess(path, '203.0.113.9'), (e: Error & { status?: number }) => e.status === 403)
    assert.throws(() => assertEventsAccess(path, undefined), (e: Error & { status?: number }) => e.status === 403)
  }
  assert.doesNotThrow(() => assertEventsAccess('/api/events/upcoming', '203.0.113.9'))
})

test('news review bodies are validated', () => {
  assert.deepEqual(eventsRequest('POST', '/api/events/api-weekly/news-review', q(), { article_id: 'cc6d5f9be43a', decision: 'approve' }),
    { action: 'api_news_review', params: { article_id: 'cc6d5f9be43a', decision: 'approve' } })
  for (const body of [
    {
      article_id: 'zz',
      decision: 'approve'
    },
    {
      article_id: 'cc6d5f9be43a',
      decision: 'publish'
    },
    {
      article_id: 'cc6d5f9be43a',
      decision: 'dismiss',
      extra: 1
    }
  ]) {
    assert.throws(
      () => eventsRequest(
        'POST',
        '/api/events/api-weekly/news-review',
        q(),
        body
      ),
      (e: Error & { status?: number }) => e.status === 400,
      JSON.stringify(body)
    )
  }
})
