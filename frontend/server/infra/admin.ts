/** Administrator sign-in. The password is set on the host only (backend/common/admin.py), never through the dashboard. */
import { createHash, randomBytes, scrypt, timingSafeEqual } from 'node:crypto'
import type { IncomingMessage } from 'node:http'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import type { Route } from '../routes/types.ts'
import { HttpRequestError, readJsonBody } from './httpRequest.ts'

export const ADMIN_PATH = '/api/admin/session'
const COOKIE = 'sr_admin'
const SESSION_MS = 30 * 60_000
/** Exporting credentials, restoring and installing code need a password entered this recently. */
const RECENT_MS = 5 * 60_000
const MAX_FAILURES = 5
const PAUSE_MS = 60_000

type Password = { n: number; r: number; p: number; salt: string; hash: string }
type Session = { signedInAt: number; password: string }

const setup = 'No administrator password is set. On the computer that runs Research, use: python -m backend.portability admin-password'
const digest = (token: string) => createHash('sha256').update(token).digest('hex')

function readPassword(root: string): Password | undefined {
  let text: string
  try {
    text = readFileSync(resolve(root, 'state/admin.json'), 'utf8')
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined
    throw new HttpRequestError('The administrator password cannot be read', 503, { cause: error })
  }
  try {
    const value = JSON.parse(text)
    if (value.version !== 1 || value.kdf !== 'scrypt' || Buffer.from(value.hash, 'base64').length !== 32) throw new Error()
    return value
  } catch {
    throw new HttpRequestError('The administrator password file is damaged. Set the password again on the host', 503)
  }
}

function matches({ n, r, p, salt, hash }: Password, password: string) {
  return new Promise<boolean>((done, failed) => scrypt(password, Buffer.from(salt, 'base64'), 32,
    { N: n, r, p, maxmem: 256 * n * r }, (error, key) => error ? failed(error) : done(timingSafeEqual(key, Buffer.from(hash, 'base64')))))
}

function cookieToken(req: IncomingMessage) {
  return (req.headers.cookie ?? '').split(';').map(part => part.trim().split('=')).find(([name]) => name === COOKIE)?.[1]
}

export type AdminAccess = ReturnType<typeof adminAccess>

/** Sessions live in memory: a restart or a changed password signs everybody out. */
export function adminAccess(root: string, now = Date.now) {
  const sessions = new Map<string, Session>()
  let failures = 0
  let pausedUntil = 0
  let checking = false

  function session(req: IncomingMessage) {
    const token = cookieToken(req)
    const found = token ? sessions.get(digest(token)) : undefined
    if (!found) return undefined
    if (now() - found.signedInAt < SESSION_MS && readPassword(root)?.hash === found.password) return found
    sessions.delete(digest(token!))
    return undefined
  }

  /** Throws unless this request comes from a signed-in administrator. */
  function require(req: IncomingMessage, { recent = false } = {}) {
    const found = session(req)
    if (found && (!recent || now() - found.signedInAt < RECENT_MS)) return
    req.resume()
    if (!readPassword(root)) throw new HttpRequestError(setup, 403)
    throw new HttpRequestError(found ? 'Enter the administrator password again' : 'Administrator sign-in is required', 401)
  }

  async function signIn(password: unknown) {
    const stored = readPassword(root)
    if (!stored) throw new HttpRequestError(setup, 403)
    if (typeof password !== 'string' || !password || password.length > 1024) throw new HttpRequestError('Enter the administrator password', 400)
    // One check at a time: each needs 64 MB, and parallel guesses would pass the limit below.
    if (checking || now() < pausedUntil) throw new HttpRequestError('Too many sign-in attempts. Try again in a minute', 429)
    checking = true
    try {
      if (!await matches(stored, password)) {
        if (++failures >= MAX_FAILURES) {
          failures = 0
          pausedUntil = now() + PAUSE_MS
        }
        throw new HttpRequestError('The administrator password is incorrect', 403)
      }
    } finally { checking = false }
    failures = 0
    for (const [key, value] of sessions) if (now() - value.signedInAt >= SESSION_MS) sessions.delete(key)
    const token = randomBytes(32).toString('base64url')
    sessions.set(digest(token), { signedInAt: now(), password: stored.hash })
    return token
  }

  const route: Route = {
    path: ADMIN_PATH, methods: ['GET', 'POST', 'DELETE'],
    async handle({ req, res, method, ok }) {
      const secure = req.headers.origin?.startsWith('https:') ? '; Secure' : ''
      const cookie = (value: string, seconds: number) =>
        res.setHeader('Set-Cookie', `${COOKIE}=${value}; Path=/; HttpOnly; SameSite=Strict; Max-Age=${seconds}${secure}`)
      if (method === 'POST') {
        const { password } = await readJsonBody(req)
        cookie(await signIn(password), SESSION_MS / 1000)
        return ok({ signed_in: true })
      }
      if (method === 'DELETE') {
        const token = cookieToken(req)
        if (token) sessions.delete(digest(token))
        cookie('', 0)
        return ok({ signed_in: false })
      }
      return ok({ configured: Boolean(readPassword(root)), signed_in: Boolean(session(req)) })
    },
  }
  return { require, route }
}
