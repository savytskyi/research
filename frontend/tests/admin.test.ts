import assert from 'node:assert/strict'
import { scryptSync } from 'node:crypto'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import type { IncomingMessage } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test, type TestContext } from 'node:test'
import { adminAccess } from '../server/infra/admin.ts'
import { portabilityRoutes } from '../server/operations/portability.ts'

const PASSWORD = 'an administrator password'

function setPassword(root: string, password: string) {
  const salt = Buffer.alloc(16, password.length)
  writeFileSync(join(root, 'state/admin.json'), JSON.stringify({
    version: 1, kdf: 'scrypt', n: 1024, r: 8, p: 1, salt: salt.toString('base64'),
    hash: scryptSync(password, salt, 32, { N: 1024, r: 8, p: 1 }).toString('base64'),
  }))
}

function setup(t: TestContext) {
  const root = mkdtempSync(join(tmpdir(), 'admin-access-'))
  mkdirSync(join(root, 'state'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  let time = 1_000_000
  const access = adminAccess(root, () => time)
  const request = (body?: unknown, cookie = '', type = 'application/json') => ({
    headers: { 'content-type': type, cookie }, resume() {},
    async *iterator() { yield Buffer.from(JSON.stringify(body)) },
    async *[Symbol.asyncIterator]() { yield Buffer.from(JSON.stringify(body)) },
  }) as unknown as IncomingMessage
  const signIn = async (password: unknown) => {
    let cookie = ''
    const setHeader = (_: string, value: string) => {
      cookie = value
    }
    const res = { setHeader }
    await access.route.handle!({ req: request({ password }), res, method: 'POST', ok: () => {} } as never)
    return cookie
  }
  const pass = (ms: number) => {
    time += ms
  }
  return { root, access, request, signIn, pass }
}
const status = (code: number) => (error: { status?: number }) => error.status === code

test('nobody is an administrator until the password is set on the host', async t => {
  const { access, request, signIn } = setup(t)
  assert.throws(() => access.require(request()), status(403))
  await assert.rejects(signIn(PASSWORD), status(403))
})

test('a session expires, needs the password again for sensitive actions and ends when the password changes', async t => {
  const { root, access, request, signIn, pass } = setup(t)
  setPassword(root, PASSWORD)
  assert.throws(() => access.require(request()), status(401))
  assert.throws(() => access.require(request(undefined, 'sr_admin=forged')), status(401))
  const header = await signIn(PASSWORD)
  assert.match(header, /HttpOnly; SameSite=Strict/)
  const cookie = header.split(';')[0]
  access.require(request(undefined, cookie), { recent: true })
  pass(6 * 60_000)
  access.require(request(undefined, cookie))
  assert.throws(() => access.require(request(undefined, cookie), { recent: true }), status(401))
  setPassword(root, 'another administrator password')
  assert.throws(() => access.require(request(undefined, cookie)), status(401))
  const next = (await signIn('another administrator password')).split(';')[0]
  pass(31 * 60_000)
  assert.throws(() => access.require(request(undefined, next)), status(401))
})

test('an existing short administrator password still signs in', async t => {
  const { root, signIn } = setup(t)
  setPassword(root, 'four')
  assert.match(await signIn('four'), /^sr_admin=/)
})

test('repeated wrong passwords pause sign-in', async t => {
  const { root, signIn, pass } = setup(t)
  setPassword(root, PASSWORD)
  for (let count = 0; count < 5; count++) await assert.rejects(signIn('wrong'), status(403))
  await assert.rejects(signIn(PASSWORD), status(429))
  pass(61_000)
  assert.match(await signIn(PASSWORD), /^sr_admin=/)
})

test('a visitor cannot change the passphrase, export credentials, restore, upload or download', async t => {
  const { root, access, request, signIn, pass } = setup(t)
  setPassword(root, PASSWORD)
  const calls: string[] = []
  const routes = portabilityRoutes(root, access, async (_args, _cwd, input) => {
    calls.push(JSON.parse(input!).action)
    return JSON.stringify({ directory: root })
  })
  const invoke = (index: number, req: IncomingMessage, query = '') => routes[index].handle!({
    req, res: {}, method: index === 2 ? 'GET' : 'POST', url: new URL(`http://localhost/api/portability${query}`), ok: () => {},
  } as never)
  const protectedCalls = [
    ...['save', 'clear', 'reset', 'passphrase', 'start', 'preview', 'adopt-preview', 'validate', 'resume'].map(action => ({ action })),
    { action: 'start', params: { kind: 'config', credentials: true } }, { action: 'start', params: { kind: 'restore' } },
  ]
  for (const body of protectedCalls) await assert.rejects(async () => invoke(0, request(body)), status(401), body.action)
  await assert.rejects(async () => invoke(1, request('zip', '', 'application/zip')), status(401))
  await assert.rejects(async () => invoke(2, request(), '?name=research-config-1.zip'), status(401))
  assert.deepEqual(calls, [])
  await invoke(0, request({ action: 'settings' }))
  const cookie = (await signIn(PASSWORD)).split(';')[0]
  await invoke(0, request(protectedCalls[3], cookie))
  pass(6 * 60_000)
  await invoke(0, request({ action: 'save' }, cookie))
  for (const body of [protectedCalls[3], ...protectedCalls.slice(-2)]) await assert.rejects(async () => invoke(0, request(body, cookie)), status(401))
  await assert.rejects(async () => invoke(2, request(undefined, cookie), '?name=research-config-1.zip'), status(401))
  assert.deepEqual(calls, ['settings', 'passphrase', 'save'])
})
