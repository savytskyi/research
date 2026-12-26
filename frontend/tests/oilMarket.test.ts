import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createHash } from 'node:crypto'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadOilMarket, loadOilMarketInput } from '../server/research/oilMarket.ts'
import { energyCatalog } from '../server/energy/energy.ts'
import { publishEnergy } from './energyFixture.ts'

test('saved assessments resolve frozen inputs and reject tampered or unrelated objects', async () => {
  const root = await mkdtemp(join(tmpdir(), 'oil-market-'))
  try {
    const directory = join(root, 'data/derived/oil_market')
    const objects = join(root, 'data/energy/objects')
    await mkdir(directory, { recursive: true })
    await mkdir(objects, { recursive: true })
    const id = 'a'.repeat(64), series = 'b'.repeat(32)
    const payload = JSON.stringify({ points: [{ date: '2026-10-02', value: 100 }] })
    const hash = createHash('sha256').update(payload).digest('hex')
    const saved = { assessment_id: id, input_hashes: { [series]: hash } }
    await writeFile(join(directory, `${id}.json`), JSON.stringify(saved))
    await writeFile(join(directory, 'current.json'), JSON.stringify(saved))
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id }]))
    await writeFile(join(objects, `${hash}.json`), payload)
    assert.deepEqual(await loadOilMarket(root, id), saved)
    assert.deepEqual(await loadOilMarket(root), saved)
    assert.equal((await loadOilMarket(root, null, true) as unknown[]).length, 1)
    assert.deepEqual(await loadOilMarketInput(root, id, series), JSON.parse(payload))
    await assert.rejects(loadOilMarket(root, '../../.env'), /Invalid/)
    await assert.rejects(loadOilMarketInput(root, '', series), /Invalid assessment/)
    await assert.rejects(loadOilMarketInput(root, id, 'c'.repeat(32)), /not present/)
    await writeFile(join(objects, `${hash}.json`), payload + ' ')
    await assert.rejects(loadOilMarketInput(root, id, series), /checksum/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('energy-db inputs reproduce the saved history after later revisions and refuse a wrong fingerprint', async () => {
  const root = await mkdtemp(join(tmpdir(), 'oil-market-db-'))
  try {
    const series = (value: number) => [{ source: 'EIA', name: 'crude', country: 'US', title: 'Crude', frequency: 'weekly',
      points: [['2026-09-25', 100], ['2026-10-02', value]] as Array<[string, number]> }]
    const { summary, ids } = publishEnergy(root, series(102))
    const item = (await energyCatalog(root, false)).series.find(s => s.id === ids.Crude)!
    const generation = summary!.generation as number, sid = ids.Crude
    const ref = { directory: 'energy-db', file: `energy-db/${generation}/${sid}`, series_id: sid, generation,
      revision_cutoff: summary!.revision_cutoff as number, sha256: item.sha256 }
    const directory = join(root, 'data/derived/oil_market')
    await mkdir(directory, { recursive: true })
    const id = 'e'.repeat(64)
    const saved = { assessment_id: id, input_hashes: { [sid]: item.sha256 }, input_objects: { [sid]: ref } }
    await writeFile(join(directory, `${id}.json`), JSON.stringify(saved))
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id }]))
    const before = await loadOilMarketInput(root, id, sid) as { points: Array<{ value: number }> }
    assert.deepEqual(before.points.map(p => p.value), [100, 102])
    publishEnergy(root, series(105))                                         // a later revision and generation
    assert.equal((await energyCatalog(root, false)).series.find(s => s.id === sid)!.summary?.latest_value, 105)
    assert.deepEqual(await loadOilMarketInput(root, id, sid), before)       // the saved input never changes
    const wrong = { ...saved, input_hashes: { [sid]: 'f'.repeat(64) }, input_objects: { [sid]: { ...ref, sha256: 'f'.repeat(64) } } }
    await writeFile(join(directory, `${id}.json`), JSON.stringify(wrong))
    await assert.rejects(loadOilMarketInput(root, id, sid))
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('v2 history verifies assessment checksums and serves frozen pricing and forecasts', async () => {
  const root = await mkdtemp(join(tmpdir(), 'oil-market-v2-'))
  try {
    const directory = join(root, 'data/derived/oil_market')
    const pricing = join(root, 'data/derived/pricing')
    const steo = join(root, 'data/derived/steo')
    await mkdir(directory, { recursive: true })
    await mkdir(pricing, { recursive: true })
    await mkdir(steo, { recursive: true })
    const id = 'd'.repeat(64)
    const payload = JSON.stringify({ points: [{ date: '2026-10-06', value: 25 }] })
    const priceHash = createHash('sha256').update(payload).digest('hex')
    const forecast = JSON.stringify({ curves: { papr_world: [{ period: '2026-10', value: 100 }] } })
    const forecastHash = createHash('sha256').update(forecast).digest('hex')
    const saved = {
      assessment_id: id,
      methodology_version: 'oil-evidence-v2',
      input_hashes: {
        'pricing/crack': priceHash,
        steo: forecastHash
      },
      input_objects: {
      'pricing/crack': { directory: 'pricing', file: 'crack.json', sha256: priceHash },
      steo: { directory: 'steo', file: 'vintage.json', sha256: forecastHash }
    }
    }
    const bytes = JSON.stringify(saved)
    await writeFile(join(directory, `${id}.json`), bytes)
    await writeFile(join(directory, 'current.json'), '{}') // interrupted/stale pointer is harmless
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id, sha256: createHash('sha256').update(bytes).digest('hex') }]))
    await writeFile(join(pricing, 'crack.json'), payload)
    await writeFile(join(steo, 'vintage.json'), forecast)
    assert.deepEqual(await loadOilMarket(root), saved)
    assert.deepEqual(await loadOilMarketInput(root, id, 'pricing/crack'), JSON.parse(payload))
    assert.deepEqual(await loadOilMarketInput(root, id, 'steo'), JSON.parse(forecast))
    await writeFile(join(directory, `${id}.json`), bytes + ' ')
    await assert.rejects(loadOilMarket(root, id), /checksum/)
    await assert.rejects(loadOilMarket(root), /checksum/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('v3 paginates frozen contextual evidence and requires snapshot integrity', async () => {
  const { loadOilMarketEvidence } = await import('../server/research/oilMarket.ts')
  const root = await mkdtemp(join(tmpdir(), 'oil-market-v3-'))
  try {
    const directory = join(root, 'data/derived/oil_market')
    await mkdir(directory, { recursive: true })
    const id = 'e'.repeat(64)
    const rows = Array.from({ length: 60 }, (_, i) => ({ id: String(i), title: `Reporter ${i}`, country: i % 2 ? 'US' : 'BR' }))
    const bytes = JSON.stringify(rows), hash = createHash('sha256').update(bytes).digest('hex')
    await writeFile(join(directory, 'detail.json'), bytes)
    const saved = {
      assessment_id: id,
      methodology_version: 'oil-evidence-v3',
      input_hashes: { 'detail/supply': hash },
      input_objects: { 'detail/supply': {
          directory: 'assessment',
          file: 'detail.json',
          sha256: hash
        } }
    }
    const snapshot = JSON.stringify(saved)
    await writeFile(join(directory, `${id}.json`), snapshot)
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id, sha256: createHash('sha256').update(snapshot).digest('hex') }]))
    const first = await loadOilMarketEvidence(root, id, 'supply')
    assert.equal(first.total, 60)
    assert.equal(first.rows.length, 25)
    assert.equal((await loadOilMarketEvidence(root, id, 'supply', 25)).rows[0].id, '25')
    const filtered = await loadOilMarketEvidence(root, id, 'supply', 0, 'US')
    assert.equal(filtered.total, 30)
    assert.equal(filtered.rows.length, 25)
    await assert.rejects(loadOilMarketEvidence(root, id, '../x'), /Invalid dimension/)
    const legacyBytes = JSON.stringify({ ...saved, dimensions: { supply: { evidence: [], additional_evidence: rows } } })
    await writeFile(join(directory, `${id}.json`), legacyBytes)
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id, sha256: createHash('sha256').update(legacyBytes).digest('hex') }]))
    assert.equal((await loadOilMarketEvidence(root, id, 'supply', 25)).rows[0].id, '25')
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id }]))
    await assert.rejects(loadOilMarket(root, id), /checksum unavailable/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('v3 compact manifest resolves exact inputs and rejects tampering', async () => {
  const root = await mkdtemp(join(tmpdir(), 'oil-market-manifest-'))
  try {
    const directory = join(root, 'data/derived/oil_market')
    await mkdir(directory, { recursive: true })
    const id = 'f'.repeat(64), input = JSON.stringify({ points: [{ date: '2026-09-01', value: 12 }] })
    const inputHash = createHash('sha256').update(input).digest('hex')
    await writeFile(join(directory, 'input.json'), input)
    const manifest = {
      input_hashes: { 'context/test': inputHash },
      input_objects: { 'context/test': {
          directory: 'assessment',
          file: 'input.json',
          sha256: inputHash
        } }
    }
    const manifestBytes = JSON.stringify(manifest), manifestHash = createHash('sha256').update(manifestBytes).digest('hex')
    await writeFile(join(directory, 'manifest.json'), manifestBytes)
    const snapshot = JSON.stringify({
      assessment_id: id,
      methodology_version: 'oil-evidence-v3',
      input_hashes: {},
      input_manifest: {
        directory: 'assessment',
        file: 'manifest.json',
        sha256: manifestHash
      }
    })
    await writeFile(join(directory, `${id}.json`), snapshot)
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id, sha256: createHash('sha256').update(snapshot).digest('hex') }]))
    assert.deepEqual(await loadOilMarketInput(root, id, 'manifest'), manifest)
    assert.deepEqual(await loadOilMarketInput(root, id, 'context/test'), JSON.parse(input))
    await writeFile(join(directory, 'manifest.json'), manifestBytes + ' ')
    await assert.rejects(loadOilMarketInput(root, id, 'context/test'), /checksum/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('v4 labels expose canonical assessment labels and market-state regimes only', async () => {
  const { loadOilMarketLabels } = await import('../server/research/oilMarket.ts')
  const root = await mkdtemp(join(tmpdir(), 'oil-market-v4-'))
  try {
    const directory = join(root, 'data/derived/oil_market')
    await mkdir(directory, { recursive: true })
    const id = 'f'.repeat(64)
    const saved = { assessment_id: id, as_of: '2026-10-14', methodology_version: 'oil-evidence-v4', input_hashes: {}, dimensions: {
      inventories: { direction: 'neutral', state: 'balanced / below thresholds', confidence: 'low', evidence: [
        { id: 'a', title: 'US gasoline stocks', source_series_id: 'WGTSTUS1', direction: 'bullish', eligible: true, role: 'vote', reason: 'Rule applied' },
        { id: 'b', title: 'Stale', source_series_id: 'WDISTUS1', direction: 'neutral', eligible: false, role: 'vote', reason: 'Stale: excluded' }] },
      products: {
          kind: 'market_state',
          regime: 'tight',
          regime_label: 'Tight',
          direction: 'bullish',
          confidence: 'medium',
          state: 'directional evidence',
          evidence: [
        { id: 'p', title: 'Duplicate', source_series_id: 'WGTSTUS1', direction: 'bearish', eligible: true, role: 'vote' }]
        }
    } }
    const bytes = JSON.stringify(saved)
    await writeFile(join(directory, `${id}.json`), bytes)
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id, sha256: createHash('sha256').update(bytes).digest('hex') }]))
    const labels = await loadOilMarketLabels(root)
    assert.equal(labels.as_of, '2026-10-14')
    // Fundamental evidence owns the per-series label; market-state rows never override it.
    assert.deepEqual(
      labels.series.WGTSTUS1,
      {
        dimension: 'inventories',
        direction: 'bullish',
        eligible: true,
        role: 'vote',
        reason: 'Rule applied',
        title: 'US gasoline stocks'
      }
    )
    assert.equal(labels.series.WDISTUS1.eligible, false)
    assert.equal(labels.dimensions.products.regime, 'tight')
    assert.equal('evidence' in labels.dimensions.products, false)
    await writeFile(join(directory, 'history.json'), JSON.stringify([{ assessment_id: id }]))
    await assert.rejects(loadOilMarketLabels(root), /checksum unavailable/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('compact assessment store: Python-written snapshots and evidence decode identically', async () => {
  const { execFileSync } = await import('node:child_process')
  const { resolve } = await import('node:path')
  const { loadOilMarketEvidence } = await import('../server/research/oilMarket.ts')
  const root = await mkdtemp(join(tmpdir(), 'oil-cas-'))
  try {
    const repo = resolve(import.meta.dirname, '../..')
    const script = `
import json, sys
from backend.analytics.assessment.storage import Store, canonical, sha256
root = sys.argv[1]
store = Store(root)
rows = [dict(id=f'{i:032x}', title=f'Row {i}', age_days=i % 5, last_success_at='2026-11-0%dT00:00:00+00:00' % (1 + i % 3), value=i * 0.1) for i in range(300)]
for row in rows[::7]: del row['last_success_at']
detail = store.put_value(rows)
saved = dict(assessment_id='a' * 64, methodology_version='oil-evidence-v4', as_of='2026-11-04', input_hashes={'detail/supply': detail},
             dimensions={'supply': {'evidence': [], 'additional_evidence_key': 'detail/supply'}},
             audit={'trade_datasets': [dict(id=str(i), n=i) for i in range(100)]})
manifest = store.put_value(dict(input_hashes={'detail/supply': detail}, input_objects={'detail/supply': dict(directory='assessment', file=f'objects/{detail}.json', sha256=detail)}))
saved['input_manifest'] = dict(directory='assessment', file=f'objects/{manifest}.json', sha256=manifest)
sha = store.put_value(saved)
store.flush()
import pathlib
out = pathlib.Path(root) / 'data/derived/oil_market'
out.mkdir(parents=True, exist_ok=True)
(out / 'history.json').write_text(json.dumps([dict(assessment_id=saved['assessment_id'], sha256=sha)]))
print(json.dumps(dict(saved=saved, rows=rows)))
`
    const expected = JSON.parse(execFileSync(
      resolve(
        repo,
        '.venv/bin/python'
      ),
      [
        '-c',
        script,
        root
      ],
      {
        cwd: repo,
        env: {
          ...process.env,
          PYTHONPATH: repo
        }
      }
    ).toString())
    assert.deepEqual(await loadOilMarket(root), expected.saved)
    // Default reads are private copies; `shared` reads return the one cached object (no 17 MB copy per request).
    const copy = await loadOilMarket(root), shared = await loadOilMarket(root, null, false, true)
    assert.notEqual(copy, await loadOilMarket(root))
    assert.equal(shared, await loadOilMarket(root, null, false, true))
    assert.deepEqual(shared, expected.saved)
    // The shared value cannot be changed by a reader; private copies stay writable.
    assert.ok(Object.isFrozen(shared))
    assert.throws(() => {
      (shared as { assessment_id: string }).assessment_id = 'x'
    }, TypeError)
    ;
    (copy as { assessment_id: string }).assessment_id = 'x'
    assert.deepEqual(await loadOilMarket(root), expected.saved)
    assert.deepEqual(await loadOilMarketInput(root, 'a'.repeat(64), 'detail/supply'), expected.rows)
    const page = await loadOilMarketEvidence(root, 'a'.repeat(64), 'supply', 25)
    assert.equal(page.total, 300)
    assert.deepEqual(page.rows[0], expected.rows[25])
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})
