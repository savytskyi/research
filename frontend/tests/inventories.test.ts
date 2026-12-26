import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, copyFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadInventories } from '../server/energy/inventories.ts'
import { publishEnergy } from './energyFixture.ts'

test('inventory views come from the published generation, retain frequency and canonicalize country filters', async () => {
  const root = await mkdtemp(join(tmpdir(), 'inventory-'))
  try {
    await mkdir(join(root, 'config'), { recursive: true })
    await copyFile(new URL('../../config/countries.json', import.meta.url), join(root, 'config/countries.json'))
    await assert.rejects(loadInventories(root, null), /not been published yet/)
    publishEnergy(root, [
      {
        source: 'EIA',
        dataset: 'w',
        name: 'weekly',
        country: 'US',
        metric: 'stocks',
        frequency: 'weekly',
        unit: 'kb',
        title: 'US weekly stocks',
        points: [[
          '2025-01-03',
          10
        ]]
      },
      {
        source: 'EIA',
        dataset: 'm',
        name: 'monthly',
        country: 'US',
        metric: 'stocks',
        frequency: 'monthly',
        unit: 'kb',
        title: 'US monthly stocks',
        points: [[
          '2025-01',
          20
        ]]
      },
      { source: 'JODI', dataset: 'k', name: 'kr', country: 'KR', metric: 'stocks', unit: 'kb', title: 'KR stocks', points: [['2025-01', 30]] },
      { source: 'JODI', dataset: 'k', name: 'kr-prod', country: 'KR', title: 'KR production', points: [['2025-01', 1]] }
    ],
      { after: "store.record_failure('EIA', 'm', 'HTTP 500'); from backend.markets.energy import generation; generation.publish(store, log=lambda *a: None)" })
    const filtered = await loadInventories(root, 'usa')
    assert.deepEqual(new Set(filtered.series.map(s => s.title)), new Set(['US weekly stocks', 'US monthly stocks']))
    assert.deepEqual(new Set(filtered.series.map(s => s.frequency)), new Set(['weekly', 'monthly']))
    assert.ok(filtered.series.every(s => s.freshness_status === 'stale'))
    assert.ok(filtered.published_at)
    // Sync status of each series is its dataset's run at the generation's cutoff.
    assert.deepEqual(Object.fromEntries(filtered.series.map(s => [s.title, s.sync_status])), { 'US weekly stocks': 'ok', 'US monthly stocks': 'error' })
    assert.equal((await loadInventories(root, null, 'Singapore')).series.length, 0)
    assert.deepEqual(new Set((await loadInventories(root, null, 'North America')).series.map(s => s.country)), new Set(['US']))
    assert.equal((await loadInventories(root, null)).series.length, 3)          // production is not an inventory
    await assert.rejects(loadInventories(root, null, 'Worldwide'), /Unknown inventory region/)
    await assert.rejects(loadInventories(root, 'bad'), /Unknown/)
  } finally { await rm(root, { recursive: true, force: true }) }
})
