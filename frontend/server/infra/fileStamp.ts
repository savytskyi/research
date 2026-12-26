import { stat } from 'node:fs/promises'

export const COMMIT_REVALIDATION_MS = 5 * 60_000

/**
 * Cache-key stamp of one input file: `mtime:size`, or '-' when it does not exist.
 *
 * A SQLite write-ahead log (`*-wal`) that is empty carries no content, exactly like a missing one, so both stamp as
 * '-'. Without this, response caches keyed on a database's WAL missed on every request: when the last connection
 * to a WAL database closes, SQLite deletes the empty log and the next reader recreates it with a new mtime (the
 * events database flips this way on every /api/events call). Any real write still changes the stamp: it adds
 * frames to the log, and a checkpoint rewrites the database file itself.
 *
 * A DuckDB database (`*.duckdb`) is stamped by identity only (inode): every write, including derived-cache writes
 * that must not invalidate responses, rewrites it in place at checkpoints. Its committed collected data is tracked
 * by the storage commit marker (storagePaths.ts databaseInputs); the file identity catches a replacement by a restore.
 *
 * Every cache using a commit marker shares a revalidation window, even if the marker is missing. This lets
 * layered caches reload from storage after a committed transaction whose marker could not be published.
 */
export async function fileStamp(file: string): Promise<string> {
  const identity = await fileIdentity(file)
  return file.endsWith('.commit') ? `commit:${Math.floor(Date.now() / COMMIT_REVALIDATION_MS)}:${identity}` : identity
}

/** The stamp without the revalidation window: unchanged while no commit has been published. */
export async function fileIdentity(file: string): Promise<string> {
  const s = await stat(file).catch(() => null)
  if (file.endsWith('.commit')) return s ? `${s.ino}:${s.mtimeMs}:${s.size}` : '-'
  if (!s || (s.size === 0 && file.endsWith('-wal'))) return '-'
  if (file.endsWith('.duckdb')) return `ino:${s.dev}:${s.ino}`
  return `${s.mtimeMs}:${s.size}`
}

/** Build a deterministic cache key combining input file stamps, a clock bucket, endpoint and sorted params. */
export async function stampCacheKey(
  root: string,
  files: readonly string[],
  clockBucket: string | number,
  endpoint: string,
  params: Record<string, string>,
): Promise<string> {
  const stamp = (await Promise.all(files.map(fileStamp))).join('|')
  return `${root}\n${stamp}|${clockBucket}\n${endpoint}\n${JSON.stringify(Object.entries(params).sort())}`
}
