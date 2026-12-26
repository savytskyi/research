import { createHash } from 'node:crypto'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadSteo } from '../server/energy/steo.ts'

test('STEO serves only manifest-listed prepared vintage pages', async () => {
  const root = await mkdtemp(join(tmpdir(), 'steo-test-'))
  try {
    const dir = join(root, 'data/derived/steo')
    await mkdir(dir, { recursive: true })
    const content = JSON.stringify({ curves: { balance: [{ value: 2, period: '2026-09' }] } })
    const file = `2026-09-${createHash('sha256').update(content).digest('hex').slice(0, 20)}.json`
    await writeFile(join(dir, 'index.json'), JSON.stringify({ prepared_version: 4, latest: '2026-09', vintages: [{ vintage: '2026-09', file, publication: { available_at: '2026-09-10T04:00:00Z' } }] }))
    await writeFile(join(dir, file), content)
    assert.equal((await loadSteo(root) as { latest: string }).latest, '2026-09')
    assert.equal((await loadSteo(root, '2026-09') as { curves: { balance: Array<{ value: number }> } }).curves.balance[0].value, 2)
    await assert.rejects(loadSteo(root, '../../.env'), /not found/)
    await assert.rejects(loadSteo(root, '2020-01'), /not found/)
    await mkdir(join(root, 'state'), { recursive: true })
    await writeFile(join(root, 'state/steo_health.json'), JSON.stringify({ poll_status: 'failed', failures: [{ vintage: 'generation', error: 'disk full' }] }))
    assert.equal((await loadSteo(root) as { failures: Array<{ error: string }> }).failures[0].error, 'disk full')
    await writeFile(join(dir, file), content + ' ')
    await assert.rejects(loadSteo(root, '2026-09'), /checksum/)
    await writeFile(join(dir, 'index.json'), JSON.stringify({ prepared_version: 3, vintages: [] }))
    await assert.rejects(loadSteo(root), /prepared data unavailable/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('STEO as_of excludes unavailable editions and later reported outcomes', async () => {
  const root = await mkdtemp(join(tmpdir(), 'steo-as-of-'))
  try {
    const dir = join(root, 'data/derived/steo')
    await mkdir(dir, { recursive: true })
    const vintages = []
    for (const [vintage, availableAt] of [
      ['2026-10', null],
      ['2026-11', '2026-11-11T05:00:00Z'],
      ['2026-12', '2026-12-09T05:00:00Z'],
    ] as const) {
      const content = JSON.stringify({
        vintage,
        errors: vintage === '2026-11' ? [{ reported_vintage: '2026-12', reported_available_at: '2026-12-09T05:00:00Z' }] : [],
      })
      const file = `${vintage}-${createHash('sha256').update(content).digest('hex').slice(0, 20)}.json`
      await writeFile(join(dir, file), content)
      vintages.push({ vintage, file, publication: { available_at: availableAt } })
    }
    await writeFile(join(dir, 'index.json'), JSON.stringify({ prepared_version: 4, latest: '2026-12', vintages }))
    const before = '2026-12-09T04:59:59.999Z'
    const at = '2026-12-09T05:00:00Z'
    assert.equal((await loadSteo(root, null, before) as { latest: string }).latest, '2026-11')
    await assert.rejects(loadSteo(root, '2026-12', before), /not found/)
    await assert.rejects(loadSteo(root, '2026-10', at), /not found/)
    assert.equal((await loadSteo(root, null, at) as { latest: string }).latest, '2026-12')
    assert.deepEqual((await loadSteo(root, '2026-11', before) as { errors: unknown[] }).errors, [])
    assert.equal((await loadSteo(root, '2026-11', at) as { errors: unknown[] }).errors.length, 1)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('STEO selects a source edition by cutoff and still shows the original historical comparison', async () => {
  const root = await mkdtemp(join(tmpdir(), 'steo-correction-'))
  try {
    const dir = join(root, 'data/derived/steo')
    await mkdir(dir, { recursive: true })
    const originalAt = '2026-09-10T04:00:00Z'
    const correctedAt = '2026-09-21T17:00:00Z'
    const editions = []
    for (const [vintage, availableAt, value] of [
      ['2026-08', '2026-08-12T04:00:00Z', 30],
      ['2026-09', originalAt, 20],
      ['2026-09', correctedAt, 21],
    ] as const) {
      const content = JSON.stringify({
        value,
        previous_vintage: vintage === '2026-09' ? '2026-08' : null,
        curves: { balance: [{ value, previous: 30, revision: value - 30 }] },
        spreads: [{ count: 2 }],
        errors: vintage === '2026-08'
          ? [{ forecast: 30, reported_editions: [['2026-09', originalAt, 20], ['2026-09', correctedAt, 21]] }]
          : [],
      })
      const sha256 = createHash('sha256').update(content).digest('hex')
      const file = `${vintage}-${sha256.slice(0, 20)}.json`
      await writeFile(join(dir, file), content)
      editions.push({ vintage, file, sha256, publication: { available_at: availableAt } })
    }
    await writeFile(join(dir, 'index.json'), JSON.stringify({ prepared_version: 4, vintages: [editions[0], editions[2]], editions }))
    const before = '2026-09-21T16:59:59.999Z'
    const index = await loadSteo(root, null, before) as { latest: string; vintages: typeof editions }
    assert.equal(index.latest, '2026-09')
    assert.deepEqual(index.vintages, [editions[0], editions[1]])
    assert.equal((await loadSteo(root, '2026-09', before) as { value: number }).value, 20)
    assert.equal((await loadSteo(root, '2026-09', correctedAt) as { value: number }).value, 21)
    assert.equal((await loadSteo(root, '2026-09') as { value: number }).value, 21)
    const historical = await loadSteo(root, '2026-08', before) as { errors: Array<{ reported: number; error: number }> }
    assert.equal(historical.errors[0].reported, 20)

    const conflictAt = '2026-09-22T17:00:00Z'
    const resolvedAt = '2026-09-23T17:00:00Z'
    await writeFile(join(dir, 'index.json'), JSON.stringify({
      prepared_version: 4,
      vintages: [editions[0], editions[2]],
      editions,
      edition_conflicts: [{
        vintage: '2026-09',
        edition_conflict_at: conflictAt,
        resolved_at: resolvedAt,
        error: 'Active STEO edition is ambiguous',
      }],
    }))
    const ambiguous = await loadSteo(root, null, conflictAt) as { latest: string | null; failures: Array<{ error: string }> }
    assert.equal(ambiguous.latest, null)
    assert.equal(ambiguous.failures[0].error, 'Active STEO edition is ambiguous')
    await assert.rejects(loadSteo(root, '2026-09', conflictAt), /ambiguous/)
    assert.equal((await loadSteo(root, '2026-09', correctedAt) as { value: number }).value, 21)
    assert.equal((await loadSteo(root, '2026-09', resolvedAt) as { value: number }).value, 21)
    assert.equal(historical.errors[0].error, 10)
    await writeFile(join(dir, 'index.json'), JSON.stringify({
      prepared_version: 4, vintages: [], editions: editions.reverse(),
      edition_conflicts: [{ vintage: '2026-08', edition_conflict_at: conflictAt, resolved_at: resolvedAt, error: 'ambiguous' }],
    }))
    const page = await loadSteo(root, '2026-09', conflictAt) as { curves: { balance: unknown[] }; spreads: unknown[] }
    assert.deepEqual(page.curves.balance, [{ value: 21, previous: null, revision: null }])
    assert.deepEqual(page.spreads, [])
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('STEO attaches shared market metadata without changing the edition page or historical view', async t => {
  const root = await mkdtemp(join(tmpdir(), 'steo-market-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const dir = join(root, 'data/derived/steo')
  const market = join(root, 'data/clean/steo/market')
  await mkdir(dir, { recursive: true })
  await mkdir(market, { recursive: true })
  const vintage = '2026-09'
  const body = JSON.stringify({ vintage })
  const hash = (value: string) => createHash('sha256').update(value).digest('hex')
  const file = `${vintage}-${hash(body).slice(0, 20)}.json`
  const supplement = JSON.stringify({ points: [1] })
  const supplementFile = `${vintage}-wti_market-${'a'.repeat(64)}-${hash(supplement).slice(0, 16)}.json`
  await writeFile(join(dir, file), body)
  await writeFile(join(market, supplementFile), supplement)
  await writeFile(join(dir, 'index.json'), JSON.stringify({
    prepared_version: 4,
    vintages: [{ vintage, file, publication: { available_at: '2026-09-10T04:00:00Z' } }],
    market_availability: { wti_market: { latest_source_vintage: vintage } },
    market_supplements: { [vintage]: { wti_market: { file: supplementFile, sha256: hash(supplement) } } },
  }))
  const current = await loadSteo(root, vintage)
  assert('market' in current)
  assert.deepEqual(current.market, { wti_market: { points: [1] } })
  assert.deepEqual(await loadSteo(root, vintage, '2026-09-11'), { vintage })
  assert(!('market_supplements' in await loadSteo(root)))
  await writeFile(join(market, supplementFile), supplement + ' ')
  await assert.rejects(loadSteo(root, vintage), /supplement failed checksum/)
})

test('STEO resolves a shared availability boundary by publisher receipt', async t => {
  const root = await mkdtemp(join(tmpdir(), 'steo-same-day-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const dir = join(root, 'data/derived/steo')
  await mkdir(dir, { recursive: true })
  const vintage = '2026-09'
  const boundary = '2026-09-10T04:00:00.000002Z'
  const editions = []
  for (const [value, receipt] of [[2000, '15:00:00'], [-2000, '18:00:00']] as const) {
    const body = JSON.stringify({ value })
    const sha256 = createHash('sha256').update(body).digest('hex')
    const file = `${vintage}-${sha256.slice(0, 20)}.json`
    await writeFile(join(dir, file), body)
    editions.push({ vintage, file, sha256, publication: {
      available_at: boundary,
      retrieved_at_utc: `2026-09-09T${receipt}Z`,
    } })
  }
  const [original, corrected] = editions
  const publish = (rows: typeof editions) => writeFile(join(dir, 'index.json'), JSON.stringify({
    prepared_version: 4, vintages: [corrected], editions: rows,
  }))
  for (const rows of [[original, corrected], [corrected, original], [corrected, original, corrected]]) {
    await publish(rows)
    await assert.rejects(loadSteo(root, vintage, '2026-09-10T04:00:00.000001Z'), /not found/)
    assert.equal((await loadSteo(root, vintage, boundary) as { value: number }).value, -2000)
  }
  await publish([{ ...corrected, publication: original.publication }, original])
  await assert.rejects(loadSteo(root, vintage, boundary), /ambiguous editions/)
  const index = await loadSteo(root, null, boundary) as { latest: string | null; vintages: unknown[] }
  assert.equal(index.latest, null)
  assert.deepEqual(index.vintages, [])
})
