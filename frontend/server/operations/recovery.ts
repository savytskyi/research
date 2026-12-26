import { HttpRequestError } from '../infra/httpRequest.ts'
import { randomUUID } from 'node:crypto'
import { pipeline } from 'node:stream/promises'
import { mkdir, open, readFile, unlink, type FileHandle } from 'node:fs/promises'
import type { IncomingMessage } from 'node:http'
import { resolve } from 'node:path'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'

// /data-recovery: failed report downloads and manual uploads (recovery/api.py, docs/data-recovery.md).
//   GET  /api/recovery                   tasks, summary, reason labels
//   GET  /api/recovery/summary           counts only (navigation badge)
//   GET  /api/recovery/manual            local manual source status and import results
//   GET  /api/recovery/task?id=          one task with its event log and upload history
//   GET  /api/recovery/sources           reports that accept uploads and sources with failure tracking only
//   POST /api/recovery/create|retry|reopen|opened   JSON bodies (a cross-site form cannot send JSON without a preflight)
//   POST /api/recovery/upload?id=&filename=&revision=1   raw file body, Content-Type application/octet-stream
//   POST /api/recovery/manual-upload?source=&report=&filename=   same upload pipeline with automatic report identity
//        (also not sendable by a plain cross-site form). Streamed to data/recovery/incoming with the configured
//        size limit; Python validates the content, stores it with provenance and starts the processor.

export const RECOVERY_PREFIX = '/api/recovery'
const INCOMING = 'data/recovery/incoming'
const JSON_ACTIONS = new Set(['create', 'retry', 'reopen', 'opened'])

export class RecoveryApiError extends HttpRequestError {}

const runApi = pythonCli('Recovery API', { maxBuffer: 32 * 1024 * 1024, timeout: 120_000, error: message => new RecoveryApiError(message, 500) })

export async function callRecovery(root: string, action: string, params: Record<string, unknown>, run: PythonRunner = runApi, signal?: AbortSignal) {
  const stdout = await run(['-m', 'backend.recovery.api', action, JSON.stringify(params)], root, undefined, signal)
  return parsePythonResponse(stdout, RecoveryApiError, 'Recovery API returned invalid JSON')
}

export async function uploadLimit(root: string) {
  const config = JSON.parse(await readFile(resolve(root, 'config/recovery.json'), 'utf8')) as { max_upload_bytes: number }
  return config.max_upload_bytes
}

/** Streams the request body to a new incoming file; rejects (and removes it) beyond `limit` bytes. */
export async function receiveFile(root: string, req: IncomingMessage, limit: number) {
  const declared = Number(req.headers['content-length'] || 0)
  if (declared > limit) throw new RecoveryApiError(`The file exceeds the ${Math.floor(limit / 1048576)} MB limit.`, 413)
  const directory = resolve(root, INCOMING)
  await mkdir(directory, { recursive: true })
  const name = `${randomUUID().replace(/-/g, '')}.part`
  const path = resolve(directory, name)
  let size = 0
  async function* chunks() {
    for await (const chunk of req.iterator({ destroyOnReturn: false }) as AsyncIterable<Buffer>) {
      size += chunk.length
      if (size > limit) throw new RecoveryApiError(`The file exceeds the ${Math.floor(limit / 1048576)} MB limit.`, 413)
      yield chunk
    }
    if (size === 0) throw new RecoveryApiError('The upload was empty.', 400)
  }
  let file: FileHandle | undefined
  try {
    // Own the file before reading any chunks so rejection cannot race its creation.
    file = await open(path, 'wx')
    await pipeline(chunks, file.createWriteStream())
  } catch (error) {
    req.resume()
    if (file) {
      await file.close().catch(() => {})
      await unlink(path).catch(() => {})
    }
    throw error
  }
  return name
}

export function isRecoveryPath(pathname: string) {
  return pathname === RECOVERY_PREFIX || pathname.startsWith(`${RECOVERY_PREFIX}/`)
}

export async function handleRecovery(root: string, req: IncomingMessage, url: URL,
  readJson: (req: IncomingMessage) => Promise<Record<string, unknown>>, run: PythonRunner = runApi, signal?: AbortSignal) {
  const action = url.pathname.slice(RECOVERY_PREFIX.length).replace(/^\//, '') || 'list'
  const method = req.method || 'GET'
  const contentType = (req.headers['content-type'] || '').split(';')[0].trim().toLowerCase()
  if (method === 'GET') {
    if (action === 'list') return callRecovery(root, 'list', {}, run, signal)
    if (action === 'summary') return callRecovery(root, 'list', { summary_only: true }, run, signal)
    if (action === 'task') {
      const id = Number(url.searchParams.get('id'))
      if (!Number.isInteger(id) || id <= 0) throw new RecoveryApiError('id is required', 400)
      return callRecovery(root, 'task', { id }, run, signal)
    }
    if (action === 'manual') return callRecovery(root, 'manual', { summary_only: url.searchParams.get('summary') === '1' }, run, signal)
    if (action === 'sources') return callRecovery(root, 'sources', {}, run, signal)
    throw new RecoveryApiError(`Unknown recovery route: ${url.pathname}`, 404)
  }
  if (method !== 'POST') throw new RecoveryApiError('Use GET or POST', 405)
  if (action === 'upload' || action === 'manual-upload') {
    if (contentType !== 'application/octet-stream') throw new RecoveryApiError('Content-Type must be application/octet-stream', 415)
    const id = Number(url.searchParams.get('id'))
    const direct = action === 'manual-upload'
    if (!direct && (!Number.isInteger(id) || id <= 0)) throw new RecoveryApiError('id is required', 400)
    const incoming = await receiveFile(root, req, await uploadLimit(root))
    try {
      return await callRecovery(root, 'register-upload', {
        id, incoming, filename: (url.searchParams.get('filename') || 'upload').slice(0, 200),
        allow_revision: url.searchParams.get('revision') === '1',
        direct,
        source: url.searchParams.get('source'),
        report: url.searchParams.get('report'),
        period: url.searchParams.get('period'),
      }, run)
    } finally {
      await unlink(resolve(root, INCOMING, incoming)).catch(() => {})
    }
  }
  if (!JSON_ACTIONS.has(action)) throw new RecoveryApiError(`Unknown recovery route: ${url.pathname}`, 404)
  if (contentType !== 'application/json') throw new RecoveryApiError('Content-Type must be application/json', 415)
  return callRecovery(root, action, await readJson(req), run)
}
