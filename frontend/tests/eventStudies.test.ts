import assert from 'node:assert/strict'
import { test } from 'node:test'
import { eventsRequest, handleEvents } from '../server/research/events.ts'
import { DEFAULT_FORM, formatReaction, hasStatistics, histogram, studyQuery } from '../src/lib/eventStudies.ts'

const q = (text = '') => new URLSearchParams(text)

test('study routes whitelist parameters and drop empty values', () => {
  assert.deepEqual(eventsRequest('GET', '/api/events/study', q('type=eia_wpsr&instrument=cl_m1_m2&horizon=t%2B5&conditions=crude.actual%3C%3D-5&date_from=')),
    { action: 'study', params: { type: 'eia_wpsr', instrument: 'cl_m1_m2', horizon: 't+5', conditions: 'crude.actual<=-5' } })
  assert.deepEqual(eventsRequest('GET', '/api/events/study-options', q('type=eia_wpsr')), { action: 'study_options', params: { type: 'eia_wpsr' } })
  assert.deepEqual(eventsRequest('GET', '/api/events/reactions', q('id=eia_wpsr:2026-10-02')), { action: 'reactions', params: { id: 'eia_wpsr:2026-10-02' } })
  assert.throws(() => eventsRequest('GET', '/api/events/study', q('sql=1')), /Unknown events parameter/)
  assert.throws(() => eventsRequest('GET', '/api/events/study', q(`conditions=${'x'.repeat(400)}`)), /too long/)
  assert.throws(() => eventsRequest('POST', '/api/events/study', q()), (e: Error & { status?: number }) => e.status === 404)
})

test('study errors from Python keep their status', async () => {
  await assert.rejects(handleEvents('/repo', 'GET', '/api/events/study', q('z_bucket=le_-1'),
    {}, async () => '{"ok":false,"status":400,"error":"surprise filters need metric"}'), (e: Error & { status?: number }) => e.status === 400)
})

test('form becomes a minimal query; surprise filters need a metric', () => {
  assert.equal(studyQuery(DEFAULT_FORM).toString(), 'type=eia_wpsr&instrument=cl_m1&horizon=t%2B5&measure=change&metric=crude_inventories')
  const z = studyQuery({ ...DEFAULT_FORM, z_bucket: 'le_-1', conditions: ' crude.actual<0; gasoline.actual>0 ', curve: 'contango' })
  assert.equal(z.get('z_bucket'), 'le_-1')
  assert.equal(z.get('conditions'), 'crude.actual<0; gasoline.actual>0')
  assert.equal(z.get('curve'), 'contango')
  const noMetric = studyQuery({ ...DEFAULT_FORM, metric: '', z_bucket: 'le_-1', surprise: 'negative' })
  assert.equal(noMetric.has('z_bucket'), false)
  assert.equal(noMetric.has('surprise'), false)
})

test('reactions are signed in their unit; small samples hide statistics', () => {
  assert.equal(formatReaction(0.4213, 'USD/bbl'), '+0.421 $/bbl')
  assert.equal(formatReaction(-1.5, 'USD/bbl'), '−1.50 $/bbl')
  assert.equal(formatReaction(-0.153, '%'), '−0.15%')
  assert.equal(formatReaction(null, '%'), '—')
  assert.equal(hasStatistics({ n: 3, sample: 'insufficient' }), false)
  assert.equal(hasStatistics({ n: 12, sample: 'small' }), true)
})

test('histogram bins every value exactly once', () => {
  const bins = histogram([-1, -0.5, 0, 0.5, 1, 1], 4)
  assert.equal(bins.length, 4)
  assert.equal(bins.reduce((n, b) => n + b.count, 0), 6)
  assert.equal(bins[3].count, 3)
  assert.deepEqual(histogram([2, 2]), [{ from: 2, to: 2, mid: 2, count: 2 }])
  assert.deepEqual(histogram([]), [])
})
