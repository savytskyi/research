import type { ReleaseScheduleId } from './releaseSchedule'

// Written by sync_fast/daily/slow/all.py (state/sync_status.json, merged across tiers) plus FAIL rows of
// reports/data_quality_latest.csv, served by /api/sync-status.
export type SyncStatus = {
  started_at: string | null
  finished_at: string | null
  in_progress?: boolean
  steps?: Record<string, number>
  last_success?: Record<string, string>
  failed?: Array<{ step: string; exit: number }>
  skipped?: string[]
  step_details?: Record<string, { reason?: string }>
  model_requested?: boolean
  model_built?: boolean
}

export type QualityFailure = { dataset: string; check: string; detail: string; model_input: boolean }

export type SyncStatusResponse = {
  status: SyncStatus | null
  qualityFailures: QualityFailure[]
  qualityReportAt: string | null
}

export type SourceProblem = {
  kind: 'collector_failed' | 'validation_failed'
  label: string
  detail: string
}

/** sync_all.py steps that refresh the data behind each release calendar. */
export const scheduleSteps: Record<ReleaseScheduleId, string[]> = {
  eia_wpsr: ['eia/90_sync_all_eia.py'],
  eia_wngsr: ['eia/gas_weekly.py'],
  fred_daily: [],
  baker_hughes: ['rigs/50_baker_hughes_north_america.py'],
  cftc_cot: ['cftc/40_sync_disaggregated.py', 'cftc/41_cl_nymex.py'],
  ice_cot: ['cftc/40_sync_disaggregated.py', 'cftc/42_brent_ice.py'],
  jodi_monthly: [
    'jodi/01_sync_primary.py',
    'jodi/02_sync_secondary.py',
    'jodi/10_crude_production.py',
    'jodi/11_crude_exports.py',
    'jodi/12_crude_imports.py',
    'jodi/13_crude_closing_stocks.py',
    'jodi/14_crude_stock_change.py',
    'jodi/15_crude_refinery_intake.py',
    'jodi/16_total_products_demand.py',
    'jodi/17_total_products_closing_stocks.py',
    'jodi/19_jet_kerosene_demand.py'
  ],
  mysteel_weekly: ['mysteel/90_sync_all_mysteel.py'],
  gacc_monthly: ['gacc/90_sync_all_gacc.py']
}

/** pipeline/01_validate.py dataset names checked for each calendar. */
const scheduleDatasets: Record<ReleaseScheduleId, (dataset: string) => boolean> = {
  eia_wpsr: (dataset) => dataset.startsWith('eia/'),
  eia_wngsr: (dataset) => dataset.startsWith('eia/us_working_gas_storage_'),
  fred_daily: () => false,
  baker_hughes: (dataset) => dataset.startsWith('rigs/'),
  cftc_cot: (dataset) => dataset === 'cot/cl_nymex',
  ice_cot: (dataset) => dataset === 'cot/brent_ice',
  jodi_monthly: (dataset) => dataset.startsWith('jodi/'),
  mysteel_weekly: (dataset) => dataset.startsWith('mysteel/'),
  gacc_monthly: (dataset) => dataset.startsWith('gacc/')
}

function shortDate(value: string | undefined) {
  return value ? value.slice(0, 16).replace('T', ' ') + ' UTC' : 'never in recorded history'
}

/**
 * Problems from the latest completed sync for one source. `datasetId` narrows
 * validation failures to that series when the dataset is named after it.
 */
export function sourceProblems(response: SyncStatusResponse | null, schedule: ReleaseScheduleId | null | undefined, datasetId?: string): SourceProblem[] {
  if (!response || !schedule) return []
  const problems: SourceProblem[] = []
  const status = response.status
  const failed = new Map((status?.failed ?? []).map((item) => [item.step, item.exit]))
  for (const step of scheduleSteps[schedule]) {
    if (!failed.has(step)) continue
    problems.push({
      kind: 'collector_failed',
      label: 'Collector failed in last sync',
      detail: `${step} exited ${failed.get(step)} in the sync finished ${shortDate(status?.finished_at ?? undefined)}. Data shown is from the last successful run (${shortDate(status?.last_success?.[step])}).`
    })
  }
  const matches = response.qualityFailures.filter((row) => scheduleDatasets[schedule](row.dataset))
  const specific = datasetId ? matches.filter((row) => row.dataset.endsWith(`/${datasetId}`)) : []
  for (const row of specific.length ? specific : matches) {
    problems.push({ kind: 'validation_failed', label: 'Failed validation', detail: `${row.dataset} ${row.check}: ${row.detail}` })
  }
  return problems
}

export type SyncSummary = { tone: 'ok' | 'warning' | 'error'; text: string; details: string[] }

const UNFINISHED_AFTER_HOURS = 4

/** One-line state of the last sync for the global banner. */
export function syncSummary(response: SyncStatusResponse | null, now = new Date()): SyncSummary {
  const status = response?.status
  if (!status) {
    const details = (response?.qualityFailures ?? []).map(row => `Validation FAIL ${row.dataset} ${row.check}: ${row.detail}`)
    return details.length
      ? { tone: 'error', text: 'Data validation reported problems.', details }
      : { tone: 'warning', text: 'No collection run has been recorded yet.', details }
  }
  const details: string[] = []
  if (status.in_progress || !status.finished_at) {
    const started = status.started_at ? new Date(status.started_at) : null
    const hours = started ? (now.getTime() - started.getTime()) / 3_600_000 : Infinity
    if (hours > UNFINISHED_AFTER_HOURS) {
      return {
        tone: 'error',
        text: `The sync started ${shortDate(status.started_at ?? undefined)} did not finish. Any source may be stale or partly refreshed.`,
        details
      }
    }
    return { tone: 'warning', text: `Sync in progress since ${shortDate(status.started_at ?? undefined)}. Figures may change when it finishes.`, details }
  }
  for (const item of status.failed ?? []) details.push(`${item.step} exited ${item.exit}; last success ${shortDate(status.last_success?.[item.step])}`)
  const modelInputsPending = status.step_details?.['pipeline/01_validate.py']?.reason?.startsWith('pending:')
  for (const step of status.skipped ?? []) {
    if (modelInputsPending && status.step_details?.[step]?.reason?.startsWith('pending:')) continue
    details.push(`${step} skipped (upstream requirement failed)`)
  }
  for (const row of response?.qualityFailures ?? []) details.push(`Validation FAIL ${row.dataset} ${row.check}${row.model_input ? ' (model input)' : ''}`)
  const finished = `Last sync finished ${shortDate(status.finished_at)}`
  if (status.model_requested !== false && !status.model_built && !modelInputsPending) details.unshift('Model table was not rebuilt in the last sync.')
  if (details.length) return { tone: 'error', text: `${finished} with ${details.length} problem${details.length === 1 ? '' : 's'}.`, details }
  if (modelInputsPending) return { tone: 'warning', text: `${finished}. The model is waiting for additional datasets.`, details }
  return { tone: 'ok', text: `${finished}; all steps succeeded.`, details }
}
