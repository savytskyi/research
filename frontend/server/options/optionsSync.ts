import { HttpRequestError } from '../infra/httpRequest.ts'
import { spawn } from 'node:child_process'
import { closeSync, mkdirSync, openSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { parsePythonResponse, python, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'

// Options Flow -> Data & Sync (options/sync_history.py):
//   GET  /api/options/sync-status  dates with stored CL option snapshots, every sync attempt, schedule, running state
//   POST /api/options/sync         start one full-chain snapshot now (`sync_options.py --job snapshot`, no window check)
// The manual run is detached (it outlives a server restart) and logs to logs/options_sync/<UTC stamp>.log. Its own
// lock (state/options_sync_CL.lock) keeps it from overlapping a scheduled snapshot.

export class OptionsSyncError extends HttpRequestError {}

const runStatus = pythonCli('Options sync status', { maxBuffer: 16 * 1024 * 1024, timeout: 60_000 })

export async function loadOptionsSyncStatus(root: string, run: PythonRunner = runStatus, signal?: AbortSignal): Promise<unknown> {
  const stdout = await run(['-m', 'backend.markets.options.sync_history', 'status'], root, undefined, signal)
  return parsePythonResponse(stdout, OptionsSyncError, 'Options sync status returned invalid JSON')
}

/** The snapshot in progress per state/options_sync_running.json, if its process is still alive. */
export function runningSnapshot(root: string): { pid: number; trigger: string; started_at: string } | null {
  try {
    const state = JSON.parse(readFileSync(resolve(root, 'state/options_sync_running.json'), 'utf8'))
    process.kill(Number(state.pid), 0)
    return state
  } catch { return null }
}

export function startOptionsSync(root: string, spawnProcess: typeof spawn = spawn, now = new Date()) {
  const busy = runningSnapshot(root)
  if (busy) throw new OptionsSyncError(`An options snapshot (${busy.trigger}) has been running since ${busy.started_at}`, 409)
  const directory = resolve(root, 'logs/options_sync')
  mkdirSync(directory, { recursive: true })
  const log = resolve(directory, `${now.toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, 'Z')}_manual.log`)
  const out = openSync(log, 'a')
  try {
    const child = spawnProcess(python(root), ['-m', 'scripts.sync_options_manual'], {
      cwd: root, detached: true, stdio: ['ignore', out, out], env: { ...process.env, OPTIONS_SYNC_TRIGGER: 'manual' }
    })
    child.once('error', error => console.error('[options-sync] unable to start snapshot:', (error as NodeJS.ErrnoException).code))
    child.unref()
    return { started: true, pid: child.pid ?? null, startedAt: now.toISOString(), log: log.slice(root.length + 1) }
  } finally {
    closeSync(out)
  }
}
