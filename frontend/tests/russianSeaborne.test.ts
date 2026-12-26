import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import { loadRussianSeaborne } from '../server/trade/russianSeaborne.ts'

test('Russian monitor keeps unavailable distinct from zero and verifies generations', async () => {
  const root = await mkdtemp(join(tmpdir(), 'russian-seaborne-'))
  try {
    assert.equal((await loadRussianSeaborne(root)).status, 'unavailable')
    const folder = join(root, 'data/derived/russian_seaborne')
    await mkdir(join(folder, 'versions'), { recursive: true })
    const data = {
      schema_version: 1,
      source: 'russian_seaborne',
      ais: {
        regions: [{
          id: 'ru_kozmino',
          observed_vessels: null
        }],
        daily: [],
        events: []
      },
      portwatch: { daily: [] },
      customs: { series: [{ rows: [
            {
              period: '2026-01',
              value: 100
            },
            {
              period: '2026-03',
              value: null
            }
          ] }] }
    }
    const raw = JSON.stringify(data)
    const sha = createHash('sha256').update(raw).digest('hex')
    const manifest = { schema_version: 1, source: 'russian_seaborne', revision: sha, sha256: sha, file: `data/derived/russian_seaborne/versions/${sha}.json` }
    await writeFile(join(folder, 'versions', sha + '.json'), raw)
    await writeFile(join(folder, 'current.json'), JSON.stringify(manifest))
    const result = await loadRussianSeaborne(root)
    assert.equal(result.ais.regions[0].observed_vessels, null)
    assert.deepEqual(result.customs.series[0].rows, [{ period: '2026-03', value: null }])
    await writeFile(join(folder, 'versions', sha + '.json'), raw + ' ')
    await assert.rejects(loadRussianSeaborne(root), /checksum/)
    await writeFile(join(folder, 'current.json'), JSON.stringify({ ...manifest, file: '../../secret' }))
    await assert.rejects(loadRussianSeaborne(root), /manifest/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('source freshness advances without a new collector generation', async () => {
  const root = await mkdtemp(join(tmpdir(), 'russian-freshness-'))
  try {
    const folder = join(root, 'data/derived/russian_seaborne')
    await mkdir(join(folder, 'versions'), { recursive: true })
    const data = { schema_version: 1, source: 'russian_seaborne', computed_at: '2026-10-12T12:00:00Z',
      ais: { regions: [{ id: 'ru_primorsk', latest_observation: '2026-10-12T12:00:00Z', freshness: 'recent_reception' }], daily: [], events: [],
        sanctions: { coverage: { uk: { status: 'available', fetched_at: '2026-10-12T12:00:00Z' } }, matches: [{ authority: 'uk', stale: false }] } },
      norwegian_transit: { status: 'credentials_required', latest_observation: '2026-10-12T12:00:00Z', positions: [] },
      portwatch: { daily: [{ region_id: 'ru_primorsk', date: '2026-10-12', freshness: 'within_14_day_threshold' }] }, customs: { series: [] } }
    const raw = JSON.stringify(data)
    const sha = createHash('sha256').update(raw).digest('hex')
    await writeFile(join(folder, 'versions', sha + '.json'), raw)
    await writeFile(
      join(
        folder,
        'current.json'
      ),
      JSON.stringify({
        schema_version: 1,
        source: 'russian_seaborne',
        revision: sha,
        sha256: sha,
        file: `data/derived/russian_seaborne/versions/${sha}.json`
      })
    )
    const result = await loadRussianSeaborne(root, new Date('2026-11-01T12:00:00Z'))
    assert.equal(result.ais.regions[0].freshness, 'stale')
    assert.equal(result.ais.regions[0].freshness_age_hours, 480)
    assert.equal(result.portwatch.daily[0].freshness, 'stale')
    assert.equal(result.ais.sanctions.coverage.uk.status, 'stale')
    assert.equal(result.ais.sanctions.matches[0].stale, true)
    assert.equal(result.norwegian_transit.freshness, 'stale')
    assert.equal(result.norwegian_transit.status, 'credentials_required')
    assert.equal(result.computed_at, data.computed_at)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('calendar gaps break AIS chart lines and observed zeros remain zeros', async () => {
  const { russianCalendarHistory } = await import('../src/lib/russianSeaborne.ts')
  const rows = russianCalendarHistory([{ date: '2026-10-01', count: 3 }, { date: '2026-10-03', count: 0 }], ['count'], 365)
  assert.deepEqual(rows, [{ date: '2026-10-01', count: 3 }, { date: '2026-10-02', count: null }, { date: '2026-10-03', count: 0 }])
  assert.deepEqual(russianCalendarHistory([], ['count'], 365), [])
})
