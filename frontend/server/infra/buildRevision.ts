import { execFile, execFileSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'

export const BUILD_REVISION_FILE = 'build-revision.json'

export function commitId(value: unknown): string | null {
  return typeof value === 'string' && /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(value) ? value : null
}

const headCommand = (root: string) => ['-C', root, 'rev-parse', '--verify', 'HEAD']
const gitEnvironment = () => ({ ...process.env, GIT_OPTIONAL_LOCKS: '0' })
// A worktree has a .git file. An exported tree must not pick up a parent repository.
const isCheckout = (root: string) => existsSync(resolve(root, '.git'))

export function checkoutHead(root: string, timeout = 1000) {
  if (!isCheckout(root)) return null
  try {
    const head = execFileSync('git', headCommand(root), {
      encoding: 'utf8', timeout, stdio: ['ignore', 'pipe', 'ignore'], env: gitEnvironment(),
    })
    return commitId(head.trim())
  } catch {
    return null
  }
}

/** The same without blocking the server, so a busy computer gets more time to answer. */
export function readCheckoutHead(root: string, timeout = 5000) {
  return new Promise<string | null>(done => {
    if (!isCheckout(root)) return done(null)
    execFile('git', headCommand(root), { encoding: 'utf8', timeout, env: gitEnvironment() },
      (error, head) => done(error ? null : commitId(head.trim())))
  })
}
