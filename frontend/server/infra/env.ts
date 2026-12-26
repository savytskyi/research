import { existsSync, readFileSync, realpathSync, statSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { resolve, sep } from 'node:path'
import { parseEnv } from 'node:util'
import { savedSetting } from './appSettings.ts'

let envCache: { path: string; mtimeMs: number; values: NodeJS.Dict<string> } | null = null

/** KEY=value lines of the repository .env (the Python collectors read the same file with python-dotenv). */
export function readDotEnv(path: string): NodeJS.Dict<string> {
  if (!existsSync(path)) return {}
  if (process.env.SR_TEST_MODE && !realpathSync(path).startsWith(realpathSync(tmpdir()) + sep)) return {}
  const { mtimeMs } = statSync(path)
  if (envCache?.path === path && envCache.mtimeMs === mtimeMs) return envCache.values
  const source = readFileSync(path, 'utf8')
  // Keep python-dotenv's literal hashes in bare values. Skip quoted values, including multiline values.
  const assignments = /^([ \t]*(?:export[ \t]+)?[A-Za-z_]\w*[ \t]*=)([ \t]*)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|([^\r\n]*))/gm
  let marker = '__SR_DOTENV_HASH__'
  while (source.includes(marker)) marker += '_'
  const literals = new Map<string, string>()
  const normalized = source.replace(assignments, (line, key: string, spacing: string, bare: string | undefined) => {
    if (bare === undefined) return line
    // Trailing spaces on an empty assignment can make Node consume the next line.
    if (!bare) return key
    if (spacing && bare.startsWith('#')) return line
    const literal = bare.replace(/[ \t]+#.*$/, '')
    if (!literal.includes('#')) return line
    const placeholder = marker + literals.size
    literals.set(placeholder, literal.trimEnd())
    return key + placeholder
  })
  const values = parseEnv(normalized)
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined) values[key] = literals.get(value) ?? value
  }
  envCache = { path, mtimeMs, values }
  return values
}

/** The value saved in the dashboard, then the environment, then .env. */
export function setting(root: string, name: string) {
  return savedSetting(root, name) ?? process.env[name] ?? readDotEnv(resolve(root, '.env'))[name] ?? ''
}

/** Loopback, RFC 1918, link-local, CGNAT (Tailscale) and IPv6 ULA/link-local peers. */
export function isPrivateAddress(address: string | undefined) {
  if (!address) return false
  const ip = address.toLowerCase().replace(/^::ffff:/, '')
  if (ip === '::1') return true
  if (/^(fc|fd)[0-9a-f]{2}:/.test(ip) || /^fe[89ab][0-9a-f]:/.test(ip)) return true
  const parts = ip.split('.').map(Number)
  if (parts.length !== 4 || parts.some(part => !Number.isInteger(part) || part < 0 || part > 255)) return false
  const [a, b] = parts
  return a === 127 || a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) ||
    (a === 169 && b === 254) || (a === 100 && b >= 64 && b <= 127)
}
