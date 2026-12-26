import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadPricing } from '../server/markets/pricing.ts'

test('pricing API reports missing preparation', async () => {
  const root = await mkdtemp(join(tmpdir(), 'pricing-'))
  try {
    await assert.rejects(loadPricing(root), /Run python -m backend\.markets\.pricing\.sync/)
  }
  finally { await rm(root, { recursive: true, force: true }) }
})

test('pricing API validates content, curve identity and paths', async () => {
  const root = await mkdtemp(join(tmpdir(), 'pricing-'))
  try {
    const directory = join(root, 'data/derived/pricing')
    await mkdir(directory, { recursive: true })
    const payload = { status: 'archival', points: [{ date: '2024-04-05', value: null }] }
    const content = JSON.stringify(payload)
    const sha256 = createHash('sha256').update(content).digest('hex')
    const entry = { id: 'wti_m1', file: `wti_m1-${sha256}.json`, sha256 }
    await writeFile(join(directory, entry.file), content)
    await writeFile(join(directory, 'index.json'), JSON.stringify({ series: [entry], curves: { wti: entry } }))
    assert.deepEqual(await loadPricing(root, 'wti_m1'), payload)
    assert.deepEqual(await loadPricing(root, null, 'wti'), payload)
    await assert.rejects(loadPricing(root, '../../.env'), /not found/)
    await assert.rejects(loadPricing(root, null, '__proto__'), /not found/)
    await writeFile(join(directory, entry.file), '{}')
    await assert.rejects(loadPricing(root, 'wti_m1'), /checksum mismatch/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('pricing API serves the bar-close CL1 − CL2 series with contracts, rolls and null sessions intact', async () => {
  const root = await mkdtemp(join(tmpdir(), 'pricing-'))
  try {
    const directory = join(root, 'data/derived/pricing')
    await mkdir(directory, { recursive: true })
    const points = [
      {
        date: '2024-11-21',
        value: 0.33,
        m1: 70.1,
        m2: 69.77,
        legs: [
          'CLF25',
          'CLG25'
        ],
        expirations: [
          '2024-12-19',
          '2025-01-21'
        ],
        roll: true,
        rolledFrom: 'CLZ24',
        reason: null,
        quality: 'historical_bar'
      },
      {
        date: '2024-11-22',
        value: null,
        m1: null,
        m2: null,
        legs: [
          'CLF25',
          'CLG25'
        ],
        expirations: [
          '2024-12-19',
          '2025-01-21'
        ],
        roll: false,
        rolledFrom: null,
        reason: 'no bar for CLF5',
        quality: 'historical_bar'
      }
    ]
    const payload = { id: 'contract_cl1_cl2_bars', basis: 'historical_bar', status: 'current', latestDate: new Date().toISOString().slice(0, 10), points }
    const content = JSON.stringify(payload)
    const sha256 = createHash('sha256').update(content).digest('hex')
    const entry = { id: 'contract_cl1_cl2_bars', file: `contract_cl1_cl2_bars-${sha256}.json`, sha256 }
    await writeFile(join(directory, entry.file), content)
    await writeFile(join(directory, 'index.json'), JSON.stringify({ series: [entry], curves: {} }))
    assert.deepEqual(await loadPricing(root, 'contract_cl1_cl2_bars'), payload)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('pricing spot status ages to stale and latest build failure remains visible', async () => {
  const root = await mkdtemp(join(tmpdir(), 'pricing-'))
  try {
    const directory = join(root, 'data/derived/pricing')
    await mkdir(directory, { recursive: true })
    await mkdir(join(root, 'state'))
    const payload = { id: 'wti_spot', status: 'current', latestDate: '2000-01-01' }
    const content = JSON.stringify(payload)
    const sha256 = createHash('sha256').update(content).digest('hex')
    const entry = { ...payload, file: `wti_spot-${sha256}.json`, sha256 }
    await writeFile(join(directory, entry.file), content)
    await writeFile(join(directory, 'index.json'), JSON.stringify({ series: [entry], curves: {} }))
    const failures = [{ series: 'pricing_wti_spot', error: 'outage after last published generation' }]
    await writeFile(join(root, 'state/pricing_health.json'), JSON.stringify({ status: 'failed', error: 'Invalid source units', failures }))
    const index = await loadPricing(root) as { series: Array<{ status: string }>; health: { status: string }; failures: unknown[] }
    assert.equal(index.series[0].status, 'stale')
    assert.equal(index.health.status, 'failed')
    assert.deepEqual(index.failures, failures)
    assert.equal((await loadPricing(root, 'wti_spot') as { status: string }).status, 'stale')
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('contract API ages quotes and settlements independently and reads the latest import health', async () => {
  const root = await mkdtemp(join(tmpdir(), 'contract-pricing-'))
  const directory = join(root, 'data/derived/pricing')
  try {
    await mkdir(directory, { recursive: true })
    await mkdir(join(root, 'state'))
    for (const priceType of ['live', 'delayed', 'settlement']) {
      const payload = {
        status: 'current',
        latest: {
          observed_at: '2000-01-01T19:00:00Z',
          trading_date: '2000-01-01',
          price_type: priceType,
          delay_seconds: 600
        }
      }
      const content = JSON.stringify(payload)
      const sha256 = createHash('sha256').update(content).digest('hex')
      const entry = { file: `contract_dashboard-${sha256}.json`, sha256 }
      await writeFile(join(directory, entry.file), content)
      await writeFile(join(directory, 'index.json'), JSON.stringify({ series: [], curves: { contracts: entry } }))
      await writeFile(
        join(
          root,
          'state/contract_prices_health.json'
        ),
        JSON.stringify({
          status: 'partial',
          sources: [{
            source: 'broker',
            status: 'failed',
            error: 'export missing'
          }]
        })
      )
      const result = await loadPricing(root, null, 'contracts') as { status: string; health: { status: string }; freshnessAsOf: string }
      assert.equal(result.status, 'stale')
      assert.equal(result.health.status, 'partial')
      assert.ok(result.freshnessAsOf)
    }
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('contract API re-judges a published live curve: closed inside the CME closure window, stale after it', async () => {
  const root = await mkdtemp(join(tmpdir(), 'contract-closed-'))
  const directory = join(root, 'data/derived/pricing')
  const iso = (offsetMinutes: number) => new Date(Date.now() + offsetMinutes * 60_000).toISOString()
  try {
    await mkdir(directory, { recursive: true })
    const latest = { observed_at: iso(-60), trading_date: iso(-60).slice(0, 10), price_type: 'live', delay_seconds: 0 }
    const cases: Array<[unknown, string]> = [
      [{ closedAt: iso(-50), reopensAt: iso(600), until: iso(30) }, 'closed'],  // closed while the quote was current
      [{ closedAt: iso(-50), reopensAt: iso(600), until: iso(-1) }, 'stale'],   // settlement or new quote overdue
      [null, 'stale'],                                                         // no closure: the collector stopped
    ]
    for (const [marketClosed, expected] of cases) {
      const content = JSON.stringify({ status: 'current', latest, liveStaleAfterSeconds: 1200, marketClosed })
      const sha256 = createHash('sha256').update(content).digest('hex')
      const entry = { file: `contract_dashboard-${sha256}.json`, sha256 }
      await writeFile(join(directory, entry.file), content)
      await writeFile(join(directory, 'index.json'), JSON.stringify({ series: [], curves: { contracts: entry } }))
      assert.equal((await loadPricing(root, null, 'contracts') as { status: string }).status, expected)
    }
  } finally { await rm(root, { recursive: true, force: true }) }
})
