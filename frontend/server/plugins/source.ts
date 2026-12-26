import { execFile } from 'node:child_process'
import { mkdtempSync, mkdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { isAbsolute, resolve } from 'node:path'
import { sha } from './manifest.ts'

const github = /^(?:https:\/\/github\.com\/|git@github\.com:|ssh:\/\/git@github\.com\/)([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)$/
const tag = /^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}$/

export function validateSource(source: string, revision: string, localRoot?: string) {
  if (revision && !sha.test(revision) && (!tag.test(revision) || revision.includes('..') || revision.endsWith('/') || revision.startsWith('refs/'))) {
    throw new Error('Use an exact commit SHA or a pinned tag')
  }
  const githubPath = github.exec(source)?.[1]
  if (githubPath && githubPath.split('/').every(part => part !== '.' && part !== '..')) return source
  if (localRoot && isAbsolute(source)) {
    const root = realpathSync(localRoot)
    const directory = realpathSync(source)
    if (directory.startsWith(root + '/')) return directory
  }
  throw new Error('Use a GitHub repository URL or a repository within the configured development root')
}

function command(args: string[], options: { cwd: string; timeout: number; maxBuffer: number; env?: NodeJS.ProcessEnv }) {
  return new Promise<Buffer>((resolve, reject) => {
    execFile('git', args, { ...options, encoding: 'buffer' }, (error, stdout) => {
      if (error) reject(new Error('Git could not read the pinned plugin revision'))
      else resolve(stdout)
    }).stdin?.end()
  })
}

function git(cwd: string, ...args: string[]) {
  return command(['-c', 'protocol.ext.allow=never', '-c', 'core.hooksPath=/dev/null', ...args], {
    cwd, timeout: 45_000, maxBuffer: 8 * 1024 * 1024,
    env: { ...process.env, GIT_TERMINAL_PROMPT: '0', SSH_ASKPASS_REQUIRE: 'never' },
  }).then(result => result.toString('utf8'))
}

async function readRemote(cwd: string, args: string[], source: string, ...refs: string[]) {
  try {
    return await git(cwd, ...args, '--', source, ...refs)
  } catch (error) {
    // An ordinary GitHub URL works with the host's HTTPS helper or with its SSH deployment key.
    const path = source.startsWith('https://github.com/') && github.exec(source)?.[1]
    if (!path) throw error
    return git(cwd, ...args, '--', `git@github.com:${path}`, ...refs)
  }
}

export async function availableRelease(scratch: string, source: string, version: string) {
  const pattern = /^v?(\d{1,9})\.(\d{1,9})\.(\d{1,9})$/
  const current = pattern.exec(version.split('-')[0])?.slice(1).map(Number)
  if (!current) return undefined
  const refs = await readRemote(scratch, ['ls-remote', '--tags', '--refs', '--sort=-version:refname'], source)
  const newer = refs.split('\n').map(line => line.split('\t')[1]?.replace(/^refs\/tags\//, '')).filter((tag): tag is string => !!tag)
    .flatMap(tag => {
      const match = pattern.exec(tag)
      return match ? [{ tag, parts: match.slice(1).map(Number) }] : []
    })
    .filter(({ parts }) => {
      const firstChange = parts.findIndex((value, index) => value !== current[index])
      return firstChange < 0 ? version.includes('-') : parts[firstChange] > current[firstChange]
    })
    .sort((left, right) => (right.parts[0] - left.parts[0]) || (right.parts[1] - left.parts[1]) || (right.parts[2] - left.parts[2]))
  return newer[0]?.tag
}

export async function resolveSource(scratch: string, source: string, revision: string, inspect?: (repository: string, commit: string) => Promise<void>) {
  const repository = mkdtempSync(resolve(scratch, '.fetch-'))
  try {
    await git(repository, 'init', '-q')
    const ref = revision && !sha.test(revision) ? `refs/tags/${revision}` : revision || 'HEAD'
    await readRemote(repository, ['fetch', '--no-tags', '--depth=1'], source, ref)
    const commit = (await git(repository, 'rev-parse', 'FETCH_HEAD^{commit}')).trim()
    if (!sha.test(commit) || (sha.test(revision) && revision !== commit)) throw new Error('Invalid resolved commit')
    await inspect?.(repository, commit)
    return commit
  } finally {
    rmSync(repository, { recursive: true, force: true })
  }
}

/** GitHub also serves commits of forks and pull requests from the repository's own URL. Only its owners can move the
 *  default branch or a tag, so a commit counts as published by the source when one of those contains it. */
export async function isPublished(scratch: string, source: string, commit: string) {
  const repository = mkdtempSync(resolve(scratch, '.fetch-'))
  try {
    await git(repository, 'init', '-q')
    await readRemote(repository, ['fetch', '-q', '--no-tags'], source,
      '+HEAD:refs/published/head', '+refs/tags/*:refs/published/tags/*')
    // An unknown commit is an error for Git, and here it means that the source did not publish it.
    const refs = await git(repository, 'for-each-ref', '--count=1', `--contains=${commit}`, 'refs/published').catch(() => '')
    return refs.trim() !== ''
  } finally {
    rmSync(repository, { recursive: true, force: true })
  }
}

export async function validateFrontend(entry: string, cwd: string) {
  await new Promise<void>((resolve, reject) => {
    execFile(process.execPath, ['--check', entry], { cwd, env: {}, timeout: 5000 }, error => {
      if (error) reject(new Error('Plugin frontend is not a valid ES module'))
      else resolve()
    })
  })
}

// Materialize tracked regular files only. Avoid hooks, smudge filters, submodules and archive extraction.
export async function stageSource(scratch: string, source: string, revision: string, destination: string) {
  return resolveSource(scratch, source, revision, async (repository, commit) => {
    const tree = (await git(repository, 'ls-tree', '-r', '-z', '-l', commit)).split('\0').filter(Boolean)
    let bytes = 0
    if (tree.length > 512) throw new Error('Plugin source exceeds 512 tracked files')
    for (const entry of tree) {
      const match = /^(100644|100755) blob ([a-f0-9]{40}) +([0-9]+)\t([a-zA-Z0-9_./-]+)$/.exec(entry)
      if (!match || match[4].split('/').some(part => !part || part === '.' || part === '..' || part === '.git')) {
        throw new Error('Plugin source must contain regular files with portable paths')
      }
      bytes += Number(match[3])
      if (bytes > 16 * 1024 * 1024) throw new Error('Plugin source exceeds 16 MiB')
      const data = await command(['cat-file', 'blob', match[2]], {
        cwd: repository, maxBuffer: 16 * 1024 * 1024, timeout: 10_000,
      })
      const target = resolve(destination, match[4])
      mkdirSync(resolve(target, '..'), { recursive: true, mode: 0o700 })
      writeFileSync(target, data, { flag: 'wx', mode: 0o600 })
    }
  })
}
