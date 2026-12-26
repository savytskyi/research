import test from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync, spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { clearOptionsAnalyticsCache, loadOptionsAnalytics, OptionsApiError, type PythonRunner } from '../server/options/optionsAnalytics.ts'
import type { OptionsAnalyticsResponses } from '../shared/types/optionsAnalytics.ts'

const repo = resolve(import.meta.dirname, '../..')
const LO = 'future=CLZ6&expiry=20261117'
const q = (query: string) => new URLSearchParams(query)

async function rejectsWith(promise: Promise<unknown>, status: number, pattern: RegExp) {
  await assert.rejects(promise, (error: unknown) => {
    assert.ok(error instanceof OptionsApiError, String(error))
    assert.equal(error.status, status)
    assert.match(error.message, pattern)
    return true
  })
}

test('Options health is refreshed by a failed instrument collection and by intraday boundaries', async () => {
  const root = await mkdtemp(join(tmpdir(), 'options-health-'))
  const status = join(root, 'state/options_pipeline_MCL.json')
  const before = Date.parse('2026-11-06T19:29:59Z')
  const cutoff = Date.parse('2026-11-06T19:30:00Z')
  let reads = 0
  const run: PythonRunner = async () => JSON.stringify({
    ok: true, data: { reads: ++reads, attempt: await readFile(status, 'utf8').then(JSON.parse, () => null) }
  })
  const load = (endpoint: string, now: number) => loadOptionsAnalytics(root, endpoint, q(''), run, now)
  try {
    clearOptionsAnalyticsCache()
    assert.deepEqual(await load('overview', before), { reads: 1, attempt: null })
    await mkdir(join(root, 'state'))
    await writeFile(status, JSON.stringify({ status: 'failed' }))
    assert.deepEqual(await load('overview', before), { reads: 2, attempt: { status: 'failed' } })
    assert.deepEqual(await load('overview', before), { reads: 2, attempt: { status: 'failed' } })
    assert.deepEqual(await load('overview', cutoff), { reads: 3, attempt: { status: 'failed' } })
    await load('expiries', before)
    await load('expiries', cutoff)
    assert.equal(reads, 5)
    await load('gamma-strikes', before)
    await load('gamma-strikes', cutoff)
    assert.equal(reads, 7)
  } finally {
    clearOptionsAnalyticsCache()
    await rm(root, { recursive: true, force: true })
  }
})

test('options API layer validates requests, relays Python errors and caches per database state', async () => {
  const root = await mkdtemp(join(tmpdir(), 'options-api-'))
  const calls: string[][] = []
  const runner = (stdout: string): PythonRunner => async args => {
    calls.push(args)
    return stdout
  }
  try {
    clearOptionsAnalyticsCache()
    await rejectsWith(loadOptionsAnalytics(root, 'secrets', q(''), runner('{}')), 404, /endpoint not found/)
    await rejectsWith(loadOptionsAnalytics(root, 'oi', q(`${LO}&compar=1w`), runner('{}')), 400, /Unknown options parameter: compar/)
    await rejectsWith(loadOptionsAnalytics(root, 'oi', q(`${LO}&expiry=20261118`), runner('{}')), 400, /Repeated/)
    assert.equal(calls.length, 0)

    const ok = runner(JSON.stringify({ ok: true, data: { status: 'ok', strikes: [] } }))
    assert.deepEqual(await loadOptionsAnalytics(root, 'oi', q(`${LO}&compare=1w`), ok), { status: 'ok', strikes: [] })
    assert.deepEqual(calls[0], ['-m', 'backend.markets.options.api', 'oi', JSON.stringify({ future: 'CLZ6', expiry: '20261117', compare: '1w' })])
    await loadOptionsAnalytics(root, 'oi', q(`compare=1w&${LO}`), ok)  // same request, other order: cached
    assert.equal(calls.length, 1)

    await rejectsWith(loadOptionsAnalytics(root, 'oi', q('future=CLQ9&expiry=20261117'),
      runner(JSON.stringify({ ok: false, status: 404, error: 'No option expiry 20261117 on future CLQ9' }))), 404, /No option expiry/)
    const broken = runner('Traceback')
    await assert.rejects(loadOptionsAnalytics(root, 'volume', q(LO), broken), /invalid JSON/)
    await assert.rejects(loadOptionsAnalytics(root, 'volume', q(LO), broken), /invalid JSON/)
    assert.equal(calls.length, 4)  // failures are not cached

    await loadOptionsAnalytics(root, 'gamma-dealer-scenarios', q(`${LO}&move=2&iv_shift=-4&elapsed_days=0.5`), ok)
    assert.deepEqual(JSON.parse(calls.at(-1)![3]), {
      future: 'CLZ6', expiry: '20261117', move: '2', iv_shift: '-4', elapsed_days: '0.5'
    })
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('options API end to end: Python analytics over a synthetic multi-snapshot database', async () => {
  const root = await mkdtemp(join(tmpdir(), 'options-api-e2e-'))
  const db = join(root, 'options.sqlite3')
  const local = resolve(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const python = process.env.PYTHON || (existsSync(local) ? local : 'python3')
  const previous = process.env.OPTIONS_DB
  try {
    clearOptionsAnalyticsCache()
    process.env.OPTIONS_DB = db
    assert.equal((await loadOptionsAnalytics(repo, 'futures', q('')) as { status: string }).status, 'unavailable')
    const built = spawnSync(
      python,
      [
        '-c',
        'import sys; sys.path.insert(0, "tests"); from options_api_fixture import build; build(sys.argv[1]).db.close()',
        db
      ],
      {
        cwd: repo,
        encoding: 'utf8'
      }
    )
    assert.equal(built.status, 0, built.stderr)
    const get = async <E extends keyof OptionsAnalyticsResponses>(endpoint: E, query = LO) =>
      await loadOptionsAnalytics(repo, endpoint, q(query)) as OptionsAnalyticsResponses[E]

    const futures = await get('futures', 'on=2026-10-12')
    assert.deepEqual(futures.futures.map(f => [f.local_symbol, f.position_label]), [['CLZ6', 'front'], ['CLF7', 'second']])
    const expiries = await get('expiries', 'future=CLZ6&on=2026-10-12')
    assert.deepEqual(expiries.expiries.map(e => [e.expiry, e.trading_class, e.latest_snapshot?.trading_date ?? null]),
      [['20261106', 'LO1', null], ['20261117', 'LO', '2026-10-12']])

    const smile = await get('smile', `${LO}&compare=previous,1w,1m,2026-08-01&mode=both&x=moneyness`)
    assert.deepEqual(smile.series.map(s => [s.key, s.snapshot?.trading_date ?? null]),
      [['current', '2026-10-12'], ['previous', '2026-10-09'], ['1w', '2026-10-05'], ['1m', '2026-09-10'], ['2026-08-01', null]])
    assert.equal(smile.series[4].status, 'no_data')
    assert.match(smile.warnings[0], /2026-08-01/)
    assert.deepEqual(smile.series[0].curves.puts?.map(p => p.iv), [0.52, 0.46, 0.49])

    const oi = await get('oi', `${LO}&compare=1w`)
    const at = (strike: number) => oi.strikes.find(s => s.strike === strike)!
    assert.deepEqual([at(95).call_oi, at(95).call_oi_compare, at(95).call_oi_change], [200, 80, 120])
    assert.equal(oi.snapshots.comparison.snapshot?.trading_date, '2026-10-05')
    assert.deepEqual([at(100).put_oi, at(100).total_oi, at(100).put_oi_change_flag], [null, null, 'no_current'])

    const missing = await get('oi', `${LO}&compare=2026-08-01`)
    assert.equal(missing.snapshots.comparison.status, 'no_data')
    assert.equal(missing.strikes[0].call_oi_change, null)
    assert.equal(missing.strikes[0].call_oi_change_flag, 'no_base')

    const volume = await get('volume')
    assert.deepEqual(volume.baseline.trading_dates, ['2026-09-10', '2026-10-05', '2026-10-09'])
    assert.equal(volume.strikes.find(s => s.strike === 95)!.total_volume, 50)

    const gex = await get('gex')
    const g95 = gex.strikes.find(s => s.strike === 95)!
    assert.ok(Math.abs(g95.total_gamma_oi! - 18) < 1e-9)
    assert.ok(g95.total_signed_gex_proxy! > 0 && g95.put_signed_gex_proxy! < 0)
    assert.match(gex.definitions.signed_gex_proxy, /NOT dealer gamma/)

    const chain = await get('chain')
    const c95 = chain.contracts.find(c => c.strike === 95 && c.right === 'C')!
    assert.deepEqual([c95.open_interest, c95.oi_change_previous, c95.oi_change_1w, c95.oi_change_1m], [200, 110, 120, 150])
    assert.deepEqual(Object.keys(chain.snapshots).sort(), ['1m', '1w', 'current', 'previous', 'prior'])

    const otmSmile = await get('smile', `${LO}&mode=otm`)
    const point = otmSmile.series[0].curves.otm!.find(p => p.strike === 90)!
    assert.deepEqual(point.contracts!.map(c => c.right), ['P'])
    assert.ok('bid_iv' in point.contracts![0] && 'open_interest' in point.contracts![0])

    const movers = await get('movers', `${LO}&side=calls&metrics=oi_increase,volume_spike`)
    assert.deepEqual(movers.rankings.oi_increase.rows.map(r => [r.strike, r.oi_change]), [[100, 310], [95, 110]])
    assert.equal(movers.rankings.volume_spike.status, 'insufficient_history')

    const history = await get('strike-history', `${LO}&strike=95&right=C`)
    assert.deepEqual(history.points.map(p => p.open_interest), [50, 80, 90, 200])
    assert.deepEqual(history.coverage, { expiry_snapshots: 4, observed: 4, missing: 0 })

    const heat = await get('heatmap', `${LO}&metric=oi&side=calls`)
    assert.deepEqual(heat.dates, ['2026-09-10', '2026-10-05', '2026-10-09', '2026-10-12'])
    assert.deepEqual(heat.strikes, [90, 95, 100])
    assert.deepEqual(heat.values[1], [50, 80, 90, 200])

    const overview = await get('overview')
    assert.deepEqual([overview.summary?.call_oi, overview.summary?.put_oi, overview.changes?.call_oi], [610, 400, 340])

    await rejectsWith(get('oi', 'future=CLZ6&expiry=20991231'), 404, /No option expiry 20991231/)
    await rejectsWith(get('oi', 'future=CLQ9&expiry=20261117'), 404, /No option expiry/)
    await rejectsWith(get('strike-history', `${LO}&strike=97.5&right=C`), 404, /No C contract/)
    await rejectsWith(get('heatmap', `${LO}&metric=popularity`), 400, /metric must be one of/)
  } finally {
    if (previous === undefined) delete process.env.OPTIONS_DB
    else process.env.OPTIONS_DB = previous
    clearOptionsAnalyticsCache()
    await rm(root, { recursive: true, force: true })
  }
})

test('gamma dashboard routes end to end: contracts, rolls, profile scenario, data quality', async () => {
  const root = await mkdtemp(join(tmpdir(), 'options-gamma-e2e-'))
  const db = join(root, 'options.sqlite3')
  const local = resolve(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const python = process.env.PYTHON || (existsSync(local) ? local : 'python3')
  const previous = process.env.OPTIONS_DB
  try {
    clearOptionsAnalyticsCache()
    process.env.OPTIONS_DB = db
    const built = spawnSync(
      python,
      [
        '-c',
        'import sys; sys.path.insert(0, "tests"); from options_gamma_api_fixture import build; build(sys.argv[1]).db.close()',
        db
      ],
      {
        cwd: repo,
        encoding: 'utf8'
      }
    )
    assert.equal(built.status, 0, built.stderr)
    const get = async <E extends keyof OptionsAnalyticsResponses>(endpoint: E, query = '') =>
      await loadOptionsAnalytics(repo, endpoint, q(query)) as OptionsAnalyticsResponses[E]

    const contracts = await get('gamma-contracts')
    assert.deepEqual(contracts.contracts.map(c => [c.label, c.status]), [['Front · CLZ6', 'ok'], ['2nd · CLF7', 'ok']])
    assert.equal(contracts.contracts[0].gross_gamma_exposure, 4_800_000)
    assert.equal(contracts.scenario.positioning, 'inferred_not_observed')
    assert.equal(contracts.quality.complete, false)  // 110P has no gamma, CLF7 80P no OI
    assert.equal(contracts.quality.snapshot?.trading_date, '2026-10-21')

    const strikes = await get('gamma-strikes', 'future=CLZ6&expiry=20261117')
    assert.deepEqual(strikes.strikes.map(s => [s.strike, s.call_gamma, s.complete]), [[90, 0.01, true], [100, 0.04, true], [110, 0.01, false]])

    const series = await get('gamma-series', 'rank=1')
    assert.deepEqual(series.points.map(p => [p.contract, p.roll_event]), [['CLX6', false], ['CLX6', false], ['CLZ6', true]])
    assert.deepEqual(series.roll_markers.map(r => [r.old_contract, r.new_contract, r.trading_date]), [['CLX6', 'CLZ6', '2026-10-21']])

    const compare = await get('gamma-compare', 'future=CLZ6&compare=previous,2026-10-12')
    assert.deepEqual(compare.series.map(s => [s.key, s.requested_date, s.actual_date]),
      [['current', null, '2026-10-21'], ['previous', '2026-10-21', '2026-10-19'], ['custom', '2026-10-12', '2026-10-12']])

    const profile = await get('gamma-profile', 'future=CLZ6&scenario=dealers_long_all&grid=abs&range=5&step=2.5')
    assert.deepEqual(profile.points.map(p => p.price), [95, 97.5, 100, 102.5, 105])
    assert.equal(profile.scenario.id, 'dealers_long_all')
    assert.ok(profile.points.every(p => Math.abs(p.signed_gex - p.gross_gamma_exposure) < 1e-6))
    assert.deepEqual(profile.zero_crossings, [])

    const heat = await get('gamma-heatmap', 'future=CLZ6&metric=gross_gamma_exposure_change')
    assert.deepEqual(heat.dates, ['2026-10-12', '2026-10-19', '2026-10-21'])
    assert.deepEqual(heat.values[0], [null, 1_400_000, -1_400_000])

    const term = await get('gamma-term', 'depth=3')
    assert.deepEqual(term.rows.map(r => r.label), ['Front · CLZ6', '2nd · CLF7'])

    await rejectsWith(get('gamma-strikes', 'future=CLZ6&rank=1'), 400, /not both/)
    await rejectsWith(get('gamma-strikes', 'future=CLQ9'), 404, /No future CLQ9/)
    await rejectsWith(get('gamma-profile', 'future=CLZ6&scenario=nope'), 400, /scenario must be one of/)
  } finally {
    if (previous === undefined) delete process.env.OPTIONS_DB
    else process.env.OPTIONS_DB = previous
    clearOptionsAnalyticsCache()
    await rm(root, { recursive: true, force: true })
  }
})

test('response cache survives the analytics cache writes and follows the collected data', async () => {
  const root = await mkdtemp(join(tmpdir(), 'options-cache-'))
  const db = join(root, 'options.sqlite3')
  const local = resolve(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const python = process.env.PYTHON || (existsSync(local) ? local : 'python3')
  const previous = process.env.OPTIONS_DB
  const calls: string[] = []
  const counting: PythonRunner = async (args, cwd) => {
    calls.push(args[2])
    return execFileSync(python, args, { cwd, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 })
  }
  // Collected-data writes go through the storage layer (one transaction on options.duckdb, mark 'data').
  const sql = (statement: string) => spawnSync(
    python,
    [
      '-c',
      'import sys; from backend.markets.options.store import OptionsStore; from backend.markets.options.duck import OneShot; OneShot(OptionsStore(sys.argv[1]), priority="urgent").execute(sys.argv[2])',
      db,
      statement
    ],
    {
      cwd: repo,
      encoding: 'utf8'
    }
  )
  try {
    clearOptionsAnalyticsCache()
    process.env.OPTIONS_DB = db
    const built = spawnSync(
      python,
      [
        '-c',
        'import sys; sys.path.insert(0, "tests"); from options_gamma_api_fixture import build; build(sys.argv[1]).db.close()',
        db
      ],
      {
        cwd: repo,
        encoding: 'utf8'
      }
    )
    assert.equal(built.status, 0, built.stderr)
    const now = Date.parse('2026-10-22T19:01:00Z')
    const get = (endpoint: string, query = '') => loadOptionsAnalytics(repo, endpoint, q(query), counting, now)

    await get('gamma-contracts')
    await get('gamma-series', 'rank=1')         // materializes gamma summaries and profiles in the database file
    await get('gamma-flip-history', 'rank=1')
    await get('gamma-contracts')                // still cached: only derived tables were written
    await get('gamma-series', 'rank=1')
    assert.deepEqual(calls, ['gamma-contracts', 'gamma-series', 'gamma-flip-history'])

    // A new collection run (source data) invalidates every cached response.
    assert.equal(
      sql("INSERT INTO option_snapshot_runs(symbol, exchange, started_at, trading_date, status) VALUES ('CL', 'NYMEX', '2026-10-22T19:00:00.000Z', '2026-10-22', 'running')").status,
      0
    )
    await get('gamma-contracts')
    assert.deepEqual(calls.slice(3), ['gamma-contracts'])
    // ... and so does a retry upserting an observation of a run that is still open.
    assert.equal(
      sql("INSERT INTO option_observations(run_id, option_contract_id, captured_at, trading_date, underlying_con_id, status) SELECT MAX(r.id), 1, '2026-10-22T19:00:00.000Z', '2026-10-22', 1001, 'partial' FROM option_snapshot_runs r").status,
      0
    )
    await get('gamma-contracts')
    assert.equal(sql('UPDATE option_observations SET attempts = attempts + 1 WHERE run_id = (SELECT MAX(id) FROM option_snapshot_runs)').status, 0)
    await get('gamma-contracts')
    assert.deepEqual(calls.slice(4), ['gamma-contracts', 'gamma-contracts'])
  } finally {
    if (previous === undefined) delete process.env.OPTIONS_DB
    else process.env.OPTIONS_DB = previous
    clearOptionsAnalyticsCache()
    await rm(root, { recursive: true, force: true })
  }
})
