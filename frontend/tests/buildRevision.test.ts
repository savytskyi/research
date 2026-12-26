import assert from 'node:assert/strict'
import { execFile, execFileSync, fork } from 'node:child_process'
import { once } from 'node:events'
import { cpSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import type { health } from '../server/operations/health.ts'

const frontend = fileURLToPath(new URL('../', import.meta.url))
const run = promisify(execFile)

test('standalone health detects an old bundle restarted in a newer checkout', async () => {
  const root = mkdtempSync(join(tmpdir(), 'build-revision-'))
  const fixture = join(root, 'frontend')
  try {
    for (const path of [
      'frontend/server', 'frontend/shared', 'frontend/public',
      'frontend/src/assets/fonts/OFL.txt', 'frontend/src/assets/fonts/Inter-OFL.txt', 'frontend/src/assets/fonts/IBMPlexMono-OFL.txt',
      'frontend/vite.config.ts', 'frontend/package.json', 'LICENSE', 'THIRD_PARTY_NOTICES.md',
      'config/cftc_bank_participation.json', 'config/cot_calendar.json', 'backend/markets/instrument_specs.json',
    ]) {
      const target = join(root, path)
      mkdirSync(dirname(target), { recursive: true })
      cpSync(resolve(frontend, '..', path), target, { recursive: true })
    }
    symlinkSync(join(frontend, 'node_modules'), join(fixture, 'node_modules'))
    const git = (...args: string[]) => execFileSync('git', ['-C', root, ...args], { encoding: 'utf8' }).trim()
    git('init', '-q')
    const entry = 'frontend/server/production.ts'
    const commit = (title: string) => {
      git('add', '--', entry, 'frontend/index.html')
      git('-c', 'user.name=Test', '-c', 'user.email=test@example.com', '-c', 'commit.gpgsign=false',
        '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', title)
      return git('rev-parse', 'HEAD')
    }
    writeFileSync(join(fixture, 'index.html'), '<!doctype html><title>Old build</title>')
    const old = commit('Old revision')
    const env = { ...process.env, SR_BUILD_REVISION: '', SR_WEB_BASE: '/', SR_WEB_HOST: '127.0.0.1' }
    const vite = (...args: string[]) => run(process.execPath, [join(frontend, 'node_modules/vite/bin/vite.js'),
      'build', ...args], { cwd: fixture, env })
    const buildServer = () => vite('--ssr', 'server/production.ts', '--outDir', 'dist-server', '--emptyOutDir')
    await vite()
    await buildServer()

    writeFileSync(join(fixture, 'index.html'), '<!doctype html><title>New build</title>')
    const current = commit('New revision')

    // Bind to an automatically assigned loopback port so the test can coexist with a dashboard.
    const preload = join(root, 'port.mjs')
    writeFileSync(preload, `
      import net from 'node:net'
      const listen = net.Server.prototype.listen
      net.Server.prototype.listen = function (...args) {
        args[0] = 0
        this.once('listening', () => process.send(this.address().port))
        return listen.apply(this, args)
      }
    `)
    const child = fork(join(fixture, 'dist-server/production.js'), [], {
      cwd: fixture, env, execArgv: ['--import', join(frontend, 'tests/setup.ts'), '--import', preload],
    })
    const exited = once(child, 'exit')
    try {
      const [port] = await Promise.race([
        once(child, 'message'),
        exited.then(([code]) => { throw new Error(`Standalone server exited with code ${code}`) }),
      ])
      const report = async () => {
        const response = await fetch(`http://127.0.0.1:${port}/api/health`)
        assert.equal(response.status, 200)
        return await response.json() as ReturnType<typeof health>
      }
      const stale = await report()
      assert.equal(stale.checkout_revision, current)
      assert.equal(stale.server.revision, old)
      assert.equal(stale.server.built_revision, old)
      assert.equal(stale.build?.revision, old)
      assert.equal(stale.application.status, 'degraded')
      assert.equal(stale.application.problems.length, 2)
      assert.match(stale.application.problems[0], /Rebuild the server bundle/)
      assert.match(stale.application.problems[1], /Rebuild the frontend assets/)

      await vite()
      await buildServer()
      const rebuilt = await report()
      assert.equal(rebuilt.checkout_revision, current)
      assert.equal(rebuilt.server.revision, old)
      assert.equal(rebuilt.server.built_revision, current)
      assert.equal(rebuilt.build?.revision, current)
      assert.equal(rebuilt.application.problems.length, 1)
      assert.match(rebuilt.application.problems[0], /Restart the web service/)
    } finally {
      child.kill()
      await exited
    }
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})
