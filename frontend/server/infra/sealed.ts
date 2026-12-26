/** Credential encryption shared with backend/common/sealed.py, which documents the format. */
import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto'
import { linkSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, resolve } from 'node:path'

const prefix = 'v1:'

export const isSealed = (value: string) => value.startsWith(prefix)

function keyPath(root: string) {
  const configured = process.env.SR_SETTINGS_KEY_FILE?.trim()
  return configured ? resolve(configured.replace(/^~(?=\/)/, homedir())) : resolve(root, 'state/settings.key')
}

function readKey(path: string) {
  const key = Buffer.from(readFileSync(path, 'utf8').trim(), 'base64')
  if (key.length !== 32) throw new Error('The settings key is invalid')
  return key
}

/** Creates the key only when `create` is set. A lost key must be recovered, not replaced. */
export function settingsKey(root: string, create = false) {
  const path = keyPath(root)
  try {
    return readKey(path)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
    if (!create) throw new Error('The settings key is missing. Restore it from a backup with the recovery passphrase.', { cause: error })
  }
  mkdirSync(dirname(path), { recursive: true })
  const temporary = `${path}.${process.pid}.tmp`
  writeFileSync(temporary, randomBytes(32).toString('base64'), { mode: 0o600, flag: 'wx' })
  try {
    linkSync(temporary, path)
  } catch (error) {
    // Another process was first, or the filesystem has no hard links.
    if ((error as NodeJS.ErrnoException).code !== 'EEXIST') renameSync(temporary, path)
  } finally { rmSync(temporary, { force: true }) }
  return readKey(path)
}

export function seal(key: Buffer, name: string, text: string) {
  const nonce = randomBytes(12)
  const cipher = createCipheriv('aes-256-gcm', key, nonce)
  cipher.setAAD(Buffer.from(name))
  return prefix + Buffer.concat([nonce, cipher.update(text, 'utf8'), cipher.final(), cipher.getAuthTag()]).toString('base64')
}

export function unseal(key: Buffer, name: string, value: string) {
  try {
    if (!isSealed(value)) throw new Error()
    const data = Buffer.from(value.slice(prefix.length), 'base64')
    const cipher = createDecipheriv('aes-256-gcm', key, data.subarray(0, 12))
    cipher.setAAD(Buffer.from(name))
    cipher.setAuthTag(data.subarray(-16))
    return Buffer.concat([cipher.update(data.subarray(12, -16)), cipher.final()]).toString('utf8')
  } catch {
    throw new Error(`${name}: the stored credential does not match this settings key`)
  }
}
