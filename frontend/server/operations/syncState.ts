import { open, readFile, readdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import Papa from 'papaparse'
import type { ProgressRun, SyncProgressResponse } from '../../shared/lib/syncProgress'
import type { QualityFailure, SyncStatus, SyncStatusResponse } from '../../shared/lib/syncStatus'

const missing = (error: unknown) => (error as NodeJS.ErrnoException).code === 'ENOENT'

async function readOptional(path: string) {
  try {
    return await readFile(path, 'utf8')
  } catch (error) {
    if (missing(error)) return null
    throw error
  }
}

async function qualityReport(path: string) {
  // Read the content and timestamp from the same file even if a collector replaces it.
  const file = await open(path, 'r').catch(error => {
    if (missing(error)) return null
    throw error
  })
  if (!file) return { qualityFailures: [], qualityReportAt: null }
  try {
    type QualityRow = Omit<QualityFailure, 'model_input'> & { status: string; model_input: string }
    const report = Papa.parse<QualityRow>(await file.readFile('utf8'), { header: true, skipEmptyLines: true })
    if (report.errors.length) throw new Error(`Could not parse data quality report: ${report.errors[0]?.message}`)
    return {
      qualityFailures: report.data.filter(row => row.status === 'FAIL')
        .map(row => ({ dataset: row.dataset, check: row.check, detail: row.detail, model_input: row.model_input === 'True' })),
      qualityReportAt: (await file.stat()).mtime.toISOString()
    }
  } finally {
    await file.close()
  }
}

export async function loadSyncStatus(root: string): Promise<SyncStatusResponse> {
  const [status, quality] = await Promise.all([
    readOptional(resolve(root, 'state', 'sync_status.json')),
    qualityReport(resolve(root, 'reports', 'data_quality_latest.csv'))
  ])
  return { status: status === null ? null : JSON.parse(status) as SyncStatus, ...quality }
}

function processAlive(pid: unknown) {
  if (typeof pid !== 'number' || !Number.isInteger(pid) || pid <= 0 || pid > 0x7fff_ffff) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ESRCH') return false
    if ((error as NodeJS.ErrnoException).code === 'EPERM') return true
    throw error
  }
}

export async function loadSyncProgress(root: string): Promise<SyncProgressResponse> {
  const stateDir = resolve(root, 'state')
  const names = await readdir(stateDir).catch(error => {
    if (missing(error)) return []
    throw error
  })
  const runs = await Promise.all(names.filter(name => /^sync_progress_\w+\.json$/.test(name)).map(async name => {
    const text = await readOptional(resolve(stateDir, name))
    if (text === null) return null
    let run: Omit<ProgressRun, 'alive'> | null
    try {
      run = JSON.parse(text)
    } catch {
      // Keep other tiers visible if one progress file is damaged.
      console.warn(`Could not parse ${name}`)
      return null
    }
    if (!run || !Array.isArray(run.steps) || typeof run.tier !== 'string') {
      console.warn(`Invalid sync progress in ${name}`)
      return null
    }
    return { ...run, alive: !run.finished_at && processAlive(run.pid) }
  }))
  return { now: new Date().toISOString(), runs: runs.filter(run => run !== null) }
}
