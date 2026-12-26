import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { collectionText, freshnessFields, freshnessSummary, publicationDate, resolveSources, UNKNOWN } from '../src/lib/sourceFreshness.ts'
import type { SourceFreshness, SourceFreshnessResponse } from '../shared/types/dataSources.ts'
import { loadSourceFreshness } from '../server/operations/dataSources.ts'

const NOW = Date.parse('2026-11-06T12:00:00Z')

function source(overrides: Partial<SourceFreshness> = {}): SourceFreshness {
  return {
    id: 'eia_weekly', name: 'EIA WPSR', publisher: 'EIA', url: null, release: 'Wednesday 10:30 ET', health: 'current',
    data_through: '2026-10-30', last_updated: '2026-11-04T19:32:00+00:00', last_updated_basis: 'energy catalog: values inserted or revised', revision: 3,
    publication: { calendar: 'schedule', last_expected: '2026-11-04T15:30:00+00:00', next_expected: '2026-11-12T16:00:00+00:00',
      time_known: true, approximate: false, basis: 'Publisher rule: Wednesday 10:30 America/New_York', note: null },
    collection: { rule: 'Wednesday 10:30 America/New_York', state: 'current', last_check: '2026-11-04T15:30:00+00:00',
      next_check: '2026-11-12T16:00:00+00:00', last_success: '2026-11-04T19:40:00+00:00' },
    ...overrides
  }
}

test('the four fields are last updated, data through, last expected and next expected', () => {
  const fields = freshnessFields(source(), NOW)
  assert.deepEqual(fields.map((field) => field.label), ['Last updated', 'Data through', 'Last expected', 'Next expected'])
  assert.equal(fields[1].value, '2026-10-30')
  assert.match(fields[0].value, /\(40 h ago\)$/)
  assert.match(fields[0].title ?? '', /Not the time of the last sync run/)
  assert.ok(fields.every((field) => field.value !== UNKNOWN))
})

test('unknown values read "Unknown" instead of falling back to the collection schedule', () => {
  const fields = freshnessFields(source({
    data_through: null, last_updated: null, last_updated_basis: null,
    publication: { calendar: null, last_expected: null, next_expected: null, time_known: false, approximate: null, basis: null, note: null }
  }), NOW)
  assert.deepEqual(fields.map((field) => field.value), [UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN])
  assert.match(fields[2].title ?? '', /No publisher calendar is recorded; the publisher's stated cadence: Wednesday 10:30 ET/)
  assert.equal(freshnessSummary(source({ last_updated: null, data_through: null, publication: null }), NOW),
    'Updated: Unknown · Data through: Unknown · Next expected: Unknown')
})

test('estimated monthly releases show the day only and are marked approximate or released', () => {
  const calendar = { calendar: 'catalyst' as const, last_expected: '2026-10-12', next_expected: '2026-11-12', last_basis: 'estimated',
    next_basis: 'estimated', time_known: false, approximate: true, basis: 'OPEC MOMR calendar (/catalysts)', note: null }
  assert.match(publicationDate('2026-11-12', calendar, 'estimated'), /12.*\(approx\.\)$/)
  assert.match(publicationDate('2026-09-10', calendar, 'released'), /\(released\)$/)
  assert.doesNotMatch(publicationDate('2026-11-12', calendar, 'estimated'), /:/)
  assert.equal(publicationDate(null, calendar), UNKNOWN)
})

test('the collection schedule is reported separately from the publisher calendar', () => {
  const text = collectionText(
    source({ collection: {
        rule: 'daily 13:00 UTC',
        state: 'failed',
        last_check: null,
        next_check: '2026-11-06T13:00:00Z',
        last_success: null
      } }),
    NOW
  )
  assert.equal(text, 'Collection: daily 13:00 UTC · next check in 60 min · last successful sync unknown')
})

test('catalog names resolve to registry ids without duplicates', () => {
  const data = { generated_at: '', sources: {}, catalog: { EIA: ['eia_weekly', 'eia_petroleum'], 'GIE AGSI': ['gie'] } } as SourceFreshnessResponse
  assert.deepEqual(resolveSources(data, ['eia_weekly'], ['EIA', 'GIE AGSI', 'Unknown source']), ['eia_weekly', 'eia_petroleum', 'gie'])
  assert.deepEqual(resolveSources(null, ['fred'], ['EIA']), ['fred'])
})

test('the freshness endpoint projects the report and maps catalog names, without fingerprints', async () => {
  const root = await mkdtemp(join(tmpdir(), 'freshness-'))
  await mkdir(join(root, 'reports'))
  await mkdir(join(root, 'config'))
  await writeFile(join(root, 'config/data_sources.json'), JSON.stringify({ sources: [
    { id: 'eia_weekly', catalog: ['EIA'], providers: ['EIA'] }, { id: 'eia_petroleum', catalog: ['EIA'], providers: ['EIA'] }] }))
  await writeFile(join(root, 'reports/source_status.json'), JSON.stringify({
    generated_at: new Date(NOW).toISOString(), scheduler: { running: true },
    sources: [{
      id: 'eia_weekly',
      name: 'EIA WPSR',
      publisher: 'EIA',
      url: null,
      release: 'Wednesday',
      health: 'current',
      last_success: '2026-11-04T19:40:00+00:00',
      schedule: {
        rule: 'Wednesday 10:30',
        state: 'current',
        cycle: '2026-11-04T15:30:00+00:00',
        next_release: '2026-11-12T16:00:00+00:00',
        next_attempt_at: null
      },
      freshness: { data_through: '2026-10-30', last_updated: '2026-11-04T19:32:00+00:00', last_updated_basis: 'catalog',
        publication: { calendar: 'schedule' }, fingerprint: { file: 'abc' } }
    },
    { id: 'ibkr_futures_history', name: 'CL bars', schedule: { rule: 'every 0.25 h', cycle: '2026-11-06T11:45:00+00:00' },
      latest_observation: '2026-11-06T11:45:00+00:00',
      freshness: { data_through: '2026-11-05', data_through_basis: 'Newest stored CL daily bar', data_through_stale: true } }]
  }))
  const result = await loadSourceFreshness(root, async () => {
    throw new Error('must not rebuild a fresh report')
  }, NOW)
  const item = result.sources.eia_weekly as SourceFreshness & { fingerprint?: unknown }
  assert.equal(item.data_through, '2026-10-30')
  assert.equal(item.collection.next_check, '2026-11-12T16:00:00+00:00')
  assert.equal(item.collection.last_check, '2026-11-04T15:30:00+00:00')
  assert.equal(item.fingerprint, undefined)
  // A check-time probe never becomes the observation date.
  assert.equal(result.sources.ibkr_futures_history.data_through, '2026-11-05')
  assert.equal(result.sources.ibkr_futures_history.data_through_basis, 'Newest stored CL daily bar')
  assert.equal(result.sources.ibkr_futures_history.data_through_stale, true)
  assert.equal(result.sources.eia_weekly.data_through_stale, false)
  assert.deepEqual(result.catalog.EIA, ['eia_weekly', 'eia_petroleum'])
})

test('the freshness endpoint uses the scheduler catalog links for registered collectors', async () => {
  const root = await mkdtemp(join(tmpdir(), 'freshness-'))
  await mkdir(join(root, 'reports'))
  await writeFile(join(root, 'reports/source_status.json'), JSON.stringify({
    generated_at: new Date(NOW).toISOString(),
    scheduler: { running: true },
    catalog_sources: { portwatch_global: ['portwatch'] },
    sources: [{ id: 'portwatch', name: 'IMF PortWatch' }],
  }))
  const result = await loadSourceFreshness(root, async () => {
    throw new Error('must not rebuild a fresh report')
  }, NOW)
  assert.deepEqual(result.catalog, { portwatch_global: ['portwatch'] })
})

test('an observation basis labels Data through as a market observation, apart from check times', () => {
  const ibkr = source({ id: 'ibkr_futures', data_through: '2026-11-11', publication: null,
    data_through_basis: 'Settled curve (prior CME session); live quotes are not counted' })
  const through = freshnessFields(ibkr, NOW)[1]
  assert.equal(through.value, '2026-11-11')
  assert.match(through.title!, /Settled curve.*Not a collection or check time/)
  assert.equal(freshnessFields({ ...ibkr, data_through_stale: true }, NOW)[1].value, '2026-11-11 (stale)')
  assert.match(freshnessSummary(ibkr, NOW), /Data through: 2026-11-11/)
})
