import assert from 'node:assert/strict'
import test from 'node:test'
import { sourceProblems, syncSummary, type SyncStatusResponse } from '../shared/lib/syncStatus.ts'

const base: SyncStatusResponse = {
  status: {
    started_at: '2026-10-12T01:00:00+00:00', finished_at: '2026-10-12T02:00:00+00:00', in_progress: false,
    failed: [{ step: 'eia/90_sync_all_eia.py', exit: 1 }], skipped: [], model_built: true,
    last_success: { 'eia/90_sync_all_eia.py': '2026-10-05T02:00:00+00:00' }
  },
  qualityFailures: [{ dataset: 'cot/brent_ice', check: 'exists', detail: 'missing', model_input: true }],
  qualityReportAt: null
}

test('a failed collector is reported on pages backed by it, with its last success', () => {
  const problems = sourceProblems(base, 'eia_wpsr', 'us_commercial_crude_stocks_weekly')
  assert.equal(problems.length, 1)
  assert.equal(problems[0].kind, 'collector_failed')
  assert.match(problems[0].detail, /2026-10-05 02:00 UTC/)
  assert.deepEqual(sourceProblems(base, 'fred_daily'), [])
})

test('validation failures attach to the matching COT contract only', () => {
  assert.equal(sourceProblems(base, 'ice_cot')[0].kind, 'validation_failed')
  assert.deepEqual(sourceProblems(base, 'cftc_cot'), [])
})

test('summary flags failures, missing status and an interrupted sync', () => {
  assert.equal(syncSummary(base).tone, 'error')
  assert.equal(syncSummary({ ...base, status: null }).tone, 'error')
  assert.equal(syncSummary({ ...base, status: null, qualityFailures: [] }).tone, 'warning')
  const running = { ...base, status: { ...base.status!, finished_at: null, in_progress: true, started_at: '2026-10-12T01:00:00Z' } }
  assert.equal(syncSummary(running, new Date('2026-10-12T02:00:00Z')).tone, 'warning')
  assert.match(syncSummary(running, new Date('2026-10-12T09:00:00Z')).text, /did not finish/)
  const clean = { ...base, qualityFailures: [], status: { ...base.status!, failed: [] } }
  assert.equal(syncSummary(clean).tone, 'ok')
  const noModel = { ...clean, status: { ...clean.status, model_requested: false, model_built: false } }
  assert.equal(syncSummary(noModel).tone, 'ok')
  assert.equal(syncSummary({ ...noModel, status: { ...noModel.status, model_requested: true } }).tone, 'error')
  assert.equal(syncSummary({ ...noModel, status: { ...noModel.status, model_requested: undefined } }).tone, 'error')
})

test('a completed first download reports pending model inputs separately from failures', () => {
  const pending: SyncStatusResponse = {
    ...base,
    qualityFailures: [],
    status: {
      ...base.status!,
      failed: [],
      model_requested: true,
      model_built: false,
      skipped: ['pipeline/02_build_monthly_model_table.py'],
      step_details: {
        'pipeline/01_validate.py': { reason: 'pending: model inputs not collected yet: fred/vix_daily' },
        'pipeline/02_build_monthly_model_table.py': { reason: 'pending: model inputs not collected yet' }
      }
    }
  }
  assert.equal(syncSummary(pending).tone, 'warning')
  assert.match(syncSummary(pending).text, /waiting for additional datasets/)
  assert.equal(syncSummary({ ...pending, status: { ...pending.status!, failed: base.status!.failed } }).tone, 'error')
})
