/**
 * Loaded before every frontend test file (`node --import ./tests/setup.ts --test`, see package.json): the frontend
 * counterpart of lib/testguard.py. Tests stay safe without mocking each dangerous operation themselves:
 *
 * - no network beyond loopback (fetch, http/https and raw sockets all go through net.Socket.connect);
 * - the scheduler never starts (SR_SCHEDULER=0); storage variables are cleared so each test root uses its own data/db;
 * - no child process for launchctl/hermes, the scheduler, or a script or working directory inside the production
 *   checkout; Python children get the Python guard (SR_TEST_MODE=1, lib/obs_boot on PYTHONPATH: lib/testguard.py).
 *
 * A refused operation throws at once with the reason. docs/testing.md.
 */
import childProcess from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, realpathSync, rmSync, statSync } from 'node:fs'
import { syncBuiltinESMExports } from 'node:module'
import net from 'node:net'
import { tmpdir } from 'node:os'
import { basename, dirname, join, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const CHECKOUT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..')

function refuse(what: string, detail: string): never {
  throw new Error(`Test isolation: refused ${what}: ${detail}. Frontend tests use temporary roots and fakes `
    + '(frontend/tests/setup.ts, docs/testing.md).')
}

function localStorageHost(root: string): { root?: string } | undefined {
  let git = resolve(root, '.git')
  try {
    if (statSync(git).isFile()) {
      const pointer = readFileSync(git, 'utf8').trim()
      if (!pointer.startsWith('gitdir: ')) return
      git = resolve(root, pointer.slice(8))
      const common = resolve(git, 'commondir')
      if (existsSync(common)) git = resolve(git, readFileSync(common, 'utf8').trim())
    }
    const current = resolve(git, 'storage-layout.json')
    return JSON.parse(readFileSync(existsSync(current) ? current : resolve(git, 'oil-storage.json'), 'utf8'))
  } catch (error) {
    if (['ENOENT', 'ENOTDIR'].includes((error as NodeJS.ErrnoException).code ?? '')) return
    throw error
  }
}

const host = localStorageHost(CHECKOUT)
const PRODUCTION = host?.root ? realpathSync(host.root) : null
const PROTECTED = PRODUCTION && PRODUCTION !== realpathSync(CHECKOUT) ? PRODUCTION + sep : null

// Environment: no scheduler, Python children guarded, no real credentials or inherited storage overrides.
const session = mkdtempSync(join(tmpdir(), 'frontend-tests-'))
process.on('exit', () => rmSync(session, { recursive: true, force: true }))
for (const name of Object.keys(process.env)) {
  if (/^(?:SR|OIL)_STORAGE_/.test(name) || name === 'SR_RUNTIME_ROOT' || name === 'OPTIONS_DB' || name === 'MARKET_INTELLIGENCE_DB') delete process.env[name]
}
Object.assign(process.env, {
  SR_SCHEDULER: '0',
  SR_CRYPTO_LIVE: '0',
  SR_TEST_MODE: '1',
  SR_LOG_DIR: join(session, 'logs'),
  TMPDIR: session,
  PYTHONPATH: [join(CHECKOUT, 'backend/common/obs_boot'), CHECKOUT, process.env.PYTHONPATH].filter(Boolean).join(':'),
})
for (const name of Object.keys(process.env)) {
  if (/^(TELEGRAM_|IBKR_|TWS_|HERMES_)/.test(name) || /(TOKEN|SECRET|PASSWORD|API_KEY)$/.test(name)) {
    delete process.env[name]
  }
}

// Network: loopback and Unix sockets only.
const IBKR_PORTS = new Set([7496, 7497, 4001, 4002])
function isLoopback(host: string) {
  const h = host.replace(/^\[|\]$/g, '')
  if (/^localhost$/i.test(h) || /\.localhost$/i.test(h)) return true
  if (net.isIPv4(h)) return h.startsWith('127.')
  if (net.isIPv6(h)) return h === '::1' || /^(0+:){7}0*1$/.test(h) || /^::ffff:127\./i.test(h)
  return false   // any other name would be resolved through DNS: 127.0.0.1.example.com is not loopback
}
// Socket.connect's forms, as Node normalizes them: (options[, cb]), (path[, cb]), (port[, host][, cb]), and the
// pre-normalized [options, cb] array that net.connect, http, https and fetch (undici) pass.
function target(args: unknown[]): { host?: string; port?: number | string; path?: string } {
  const first = Array.isArray(args[0]) ? args[0][0] : args[0]
  if (typeof first === 'object' && first !== null) return first as { host?: string; port?: number; path?: string }
  if (typeof first === 'string' && Number.isNaN(Number(first))) return { path: first }   // a pipe name
  return { port: first as number | string, host: typeof args[1] === 'string' ? args[1] : undefined }
}
const connect = net.Socket.prototype.connect
net.Socket.prototype.connect = function (this: net.Socket, ...args: unknown[]) {
  const { host, port, path } = target(args)
  if (!path) {
    if (port !== undefined && IBKR_PORTS.has(Number(port))) refuse('a broker connection', `port ${port}`)
    if (host && !isLoopback(host)) refuse('network access', `connection to ${host}:${port}`)
  }
  return (connect as (...a: unknown[]) => net.Socket).apply(this, args)
} as typeof net.Socket.prototype.connect

// Child processes.
const SERVICE_COMMANDS = new Set(['launchctl', 'hermes', 'brew', 'osascript', 'shutdown', 'reboot'])
function checkCommand(command: unknown, args: unknown, options: unknown) {
  const words = [command, ...(Array.isArray(args) ? args : [])].filter((w): w is string => typeof w === 'string')
  if (words.length === 0) return
  if (SERVICE_COMMANDS.has(basename(words[0].split(' ')[0]))) refuse('a production service command', words.join(' '))
  if (words.some(w => w.endsWith('sync_scheduler.py') || w === 'scripts.sync_scheduler')) refuse('starting the scheduler', words.join(' '))
  if (!PROTECTED) return
  const cwd = (Array.isArray(args) ? options : args) as { cwd?: string } | undefined
  // Shared tooling a worktree links to (the virtualenv, frontend packages such as esbuild) may run.
  const tools = [PROTECTED + '.venv' + sep, PROTECTED + join('frontend', 'node_modules') + sep]
  const inside = (p: string) => {
    try {
      const real = realpathSync(p) + sep
      return real.startsWith(PROTECTED) && !tools.some(tool => real.startsWith(tool))
    } catch { return false }
  }
  if (words.some(w => w.includes(sep) && inside(w))) refuse('a command inside the production checkout', words.join(' '))
  if (cwd && typeof cwd === 'object' && cwd.cwd && inside(String(cwd.cwd))) refuse('a command run in production', String(cwd.cwd))
}
// Nearly every loader first reads the storage layout, and the server gives that read ten seconds. Starting Python can
// take longer on a busy machine, so here only the suite's own --test-timeout bounds it.
const isLayoutRead = (args: unknown) => Array.isArray(args) && args[1] === 'backend.storage' && args[2] === 'routes'
for (const name of ['spawn', 'spawnSync', 'execFile', 'execFileSync', 'exec', 'execSync'] as const) {
  const original = childProcess[name] as (...a: unknown[]) => unknown
  ;
  (childProcess as Record<string, unknown>)[name] = function (...args: unknown[]) {
    checkCommand(args[0], args[1], args[2])
    if (name === 'execFile' && isLayoutRead(args[1])) args[2] = { ...args[2] as object, timeout: 0 }
    return original.apply(this, args)
  }
}
syncBuiltinESMExports()
