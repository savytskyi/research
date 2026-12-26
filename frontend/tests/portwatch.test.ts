import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import { gzipSync } from 'node:zlib'
import { ageDays, chartPoints, collectionStatus, datasetSummary, eventsFor, freshnessState, isOngoing } from '../src/lib/portwatch.ts'
import { loadPortWatch, loadPortWatchSeries, typedSeriesRow } from '../server/trade/portwatch.ts'
import type { PortWatchEvent } from '../shared/types/portwatch.ts'

const NOW = Date.parse('2026-10-10T12:00:00Z')

function event(extra: Partial<PortWatchEvent>): PortWatchEvent {
  return { event_id: '1', event_type: 'OT', event_type_label: 'Other', event_name: 'X', title: 'X', description: '',
    alert_level: 'RED', countries: '', from_at: '2026-03-01T00:00:00+00:00', to_at: '', edit_at: '', severity: '',
    affected_ids: 'chokepoint6', n_affected: '1', affected_population: '', monitored_ports: '',
    monitored_chokepoints: 'chokepoint6', revision_status: 'first_observed', retrieved_at: '', quality_flag: '', ...extra }
}

test('freshness uses whole UTC days against the configured window', () => {
  assert.equal(ageDays('2026-10-02', NOW), 8)
  assert.equal(freshnessState('2026-10-02', 14, NOW), 'fresh')
  assert.equal(freshnessState('2026-09-20', 14, NOW), 'stale')
  assert.equal(freshnessState('', 14, NOW), 'unknown')
  assert.equal(ageDays('2026-10-11', NOW), null)
})

test('open-ended disruptions are ongoing and link by affected id', () => {
  assert.equal(isOngoing(event({}), NOW), true)
  assert.equal(isOngoing(event({ to_at: '2026-08-01T00:00:00+00:00' }), NOW), false)
  assert.equal(eventsFor([event({}), event({ event_id: '2', affected_ids: 'port1;port2' })], ['port2']).map(e => e.event_id).join(), '2')
})

test('chart points keep missing values as gaps and apply the range to the last date', () => {
  const rows = ['2026-10-01', '2026-10-02', '2026-10-03'].map((date, i) => typedSeriesRow({
    date, observed: i === 1 ? 'False' : 'True', provisional: i === 2 ? 'True' : 'False', quality_flag: '',
    n_tanker: i === 1 ? '' : String(i), n_tanker_7d: '', n_tanker_30d: '', n_tanker_7d_prior_year: '4.5', n_tanker_7d_yoy_pct: '-50'
  }))
  const points = chartPoints(rows, 'n_tanker', 2)
  assert.deepEqual(points.map(p => p.date), ['2026-10-02', '2026-10-03'])
  assert.equal(points[0].value, null)
  assert.equal(points[1].value, 2)
  assert.equal(points[1].prior, 4.5)
  assert.equal(points[1].provisional, true)
})

test('server verifies object checksums and reports uncollected data honestly', async () => {
  const root = await mkdtemp(join(tmpdir(), 'portwatch-'))
  try {
    assert.match((await loadPortWatch(root)).error || '', /not collected|Missing data do not mean zero/i)
    const clean = join(root, 'data/clean/portwatch_global')
    await mkdir(join(clean, 'objects'), { recursive: true })
    const store = async (content: Buffer, suffix: string) => {
      const sha = createHash('sha256').update(content).digest('hex')
      const path = `data/clean/portwatch_global/objects/${sha}${suffix}`
      await writeFile(join(root, path), content)
      return { path, sha256: sha }
    }
    const snapshot = await store(Buffer.from(JSON.stringify({ regions: {}, entities: [], groups: [] })), '.json')
    const disruptions = await store(gzipSync('event_id,to_at\n1,\n'), '.csv.gz')
    const series = await store(gzipSync('date,observed,provisional,n_tanker\n2026-10-01,True,False,3\n'), '.csv.gz')
    const manifest = { schema_version: 1, committed_at: 'c', computed_at: 'c', attribution: 'a', usage: {}, datasets: {},
      dataset_dates: { ports: { first_date: '', last_date: '' }, chokepoints: { first_date: '2026-10-01', last_date: '2026-10-01' } },
      config: { freshness_days: 14, provisional_days: 14 },
      files: { snapshot, disruptions, coverage: snapshot, series: { ports: {}, groups: {}, chokepoints: { chokepoint6: series } } } }
    await writeFile(join(clean, 'current.json'), JSON.stringify(manifest))
    const overview = await loadPortWatch(root)
    assert.equal(overview.available, true)
    assert.equal(overview.events[0].event_id, '1')
    const loaded = await loadPortWatchSeries(root, 'chokepoints', 'chokepoint6')
    assert.deepEqual(loaded.rows[0], { date: '2026-10-01', observed: true, provisional: false, n_tanker: 3 })
    await assert.rejects(loadPortWatchSeries(root, 'chokepoints', 'chokepoint99'), /not found/)
    await assert.rejects(loadPortWatchSeries(root, '../x', 'a'), /Unknown/)
    manifest.files.series.chokepoints.chokepoint6 = { ...series, sha256: '0'.repeat(64) }
    await writeFile(join(clean, 'current.json'), JSON.stringify(manifest))
    await assert.rejects(loadPortWatchSeries(root, 'chokepoints', 'chokepoint6'), /integrity/)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})


test('permission and disabled states remain visible without history or with malformed history', async () => {
  const root = await mkdtemp(join(tmpdir(), 'portwatch-state-'))
  try {
    await mkdir(join(root, 'state'), { recursive: true })
    for (const state of ['permission_required', 'disabled', 'unavailable']) {
      await writeFile(join(root, 'state/portwatch_global_health.json'), JSON.stringify({
        poll_status: state, detail: 'Official permission pending', last_success_at: '2026-10-01'
      }))
      const overview = await loadPortWatch(root)
      assert.equal(overview.available, false)
      assert.match(overview.error || '', /Official permission pending/)
      assert.ok(overview.error?.includes(state.replaceAll('_', ' ')))
      // A last committed dataset status must never label a current skip as collector OK.
      overview.datasets = { ports: { status: 'ok' }, chokepoints: { status: 'ok' }, disruptions: { status: 'ok' } }
      overview.dataset_dates.ports.last_date = '2026-10-01'
      assert.ok(datasetSummary(overview, NOW).every(item => item.collector === state))
      assert.equal(collectionStatus(overview, 'disruptions'), state)
      assert.equal(overview.health.last_success_at, '2026-10-01')
    }
    await mkdir(join(root, 'data/clean/portwatch_global'), { recursive: true })
    await writeFile(join(root, 'data/clean/portwatch_global/current.json'), '{malformed')
    assert.match((await loadPortWatch(root)).error || '', /Official permission pending/)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})
