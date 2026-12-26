import { randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { cp, lstat } from 'node:fs/promises'
import { homedir } from 'node:os'
import { isAbsolute, resolve } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import { type CopyReport, type PluginManifest, type PluginRegistration } from '../../shared/plugins.ts'
import { isSealed, seal, settingsKey, unseal } from '../infra/sealed.ts'
import { copiesToKeep, inspectWith, tidyCopies } from './copies.ts'
import { publicArtifact, readManifest } from './manifest.ts'
import { availableRelease, isPublished, resolveSource, stageSource, validateFrontend, validateSource } from './source.ts'
import { PluginWorker, type CoreServices } from './worker.ts'

type Release = { source: string; ref: string; revision: string; manifest: PluginManifest }
type JobStatus = { due: number; scheduled: number; status: 'running' | 'ok' | 'failed' }
type Installation = {
  release?: Release
  previous?: Release
  enabled: boolean
  dataVersion?: number
  dataRevision?: string
  generation?: string
  /** Generations replaced by upgrades and restores, oldest first. */
  retired?: string[]
  settings: Record<string, string>
  jobs: Record<string, JobStatus>
}
type Online = { worker: PluginWorker; updates: Record<string, string>; checked: number; healthy: boolean; polling: boolean }

/** The registry is readable without a login, so its errors name no credentials or folders of this computer. */
export const publicMessage = (text: string) => text
  .replace(/\b([a-z][a-z0-9+.-]*:\/\/)[^\s/@]+@/gi, '$1')
  .replace(/(^|[\s'"(=[])(?:\/[^\s/'"()[\]:]+){2,}/g, (path, lead: string) => `${lead}…/${path.split('/').at(-1)}`)
  .slice(0, 500)

export class PluginRuntime {
  private installed: Record<string, Installation> = {}
  private lock?: DatabaseSync
  private timer?: ReturnType<typeof setInterval>
  private online = new Map<string, Online>()
  private mutation?: Promise<void>
  private blocked = new Set<string>()
  private polling = new Map<string, Promise<void>>()
  private running = false
  private errors = new Map<string, string[]>()
  private requestFailures = new Set<string>()
  private updates = new Map<string, string>()
  private copies = new Map<string, CopyReport>()
  /** Plugins whose recovery copies need attention, and whether to verify the ones without a manifest. */
  private untidy = new Map<string, boolean>()
  private tidying?: { stop: AbortController; done: Promise<void> }
  private root: string
  private coreCall: CoreServices
  private localRoot?: string
  private python?: string
  private checkout: string

  constructor(root: string, checkout: string, coreCall: CoreServices, localRoot?: string, python?: string) {
    this.coreCall = coreCall
    this.localRoot = localRoot
    this.python = python
    this.checkout = checkout
    if (!isAbsolute(root)) throw new Error('Plugin storage must be an absolute path outside the core checkout')
    const canonical = (path: string): string => {
      if (existsSync(path)) return realpathSync(path)
      return resolve(canonical(resolve(path, '..')), path.split('/').at(-1)!)
    }
    this.root = canonical(root)
    const core = realpathSync(checkout)
    if (this.root === core || this.root.startsWith(core + '/') || core.startsWith(this.root + '/')) {
      throw new Error('Plugin storage must be outside the core checkout')
    }
  }

  static defaultRoot() { return resolve(homedir(), '.local', 'share', 'savytskyi-research', 'plugins') }

  start() {
    if (this.lock) return
    mkdirSync(this.root, { recursive: true, mode: 0o700 })
    const lock = new DatabaseSync(resolve(this.root, 'owner.sqlite'))
    try {
      lock.exec('BEGIN EXCLUSIVE')
      const file = resolve(this.root, 'registry.json')
      this.installed = existsSync(file) ? JSON.parse(readFileSync(file, 'utf8')) : {}
      this.lock = lock
      this.adoptRestored()
      this.sealStored()
      this.running = true
      this.timer = setInterval(() => this.tick(), 2000)
      this.timer.unref()
      this.tick()
      for (const id of Object.keys(this.installed)) this.untidy.set(id, false)
      this.tidy()
    } catch (error) {
      lock.close()
      throw error
    }
  }

  /** Plugins restored by backend/portability. They arrive disabled; the previous entry stays in the restore's copy. */
  private adoptRestored() {
    const file = resolve(this.root, 'registry.restored.json')
    if (!existsSync(file)) return
    const restored = JSON.parse(readFileSync(file, 'utf8')) as Record<string, Installation>
    for (const [id, entry] of Object.entries(restored)) {
      this.installed[id] = { ...entry, enabled: false, jobs: {}, retired: this.retire(id, this.installed[id]) }
    }
    this.save()
    rmSync(file)
  }

  /** Encrypts secret settings saved before encryption existed. Every value is read back before the registry is replaced. */
  private sealStored() {
    const before = this.installed
    const after = Object.fromEntries(Object.entries(before).map(([id, entry]) => [id, entry.release && entry.settings
      ? { ...entry, settings: this.sealSettings(entry.release, entry.settings) } : entry]))
    let changed = false
    for (const [id, entry] of Object.entries(after)) {
      for (const [field, value] of Object.entries(entry.settings ?? {})) {
        const old = before[id].settings[field]
        if (value === old) continue
        if (unseal(settingsKey(this.checkout), this.secretName(id, field), value) !== old) throw new Error('Plugin settings could not be encrypted')
        changed = true
      }
    }
    if (!changed) return
    this.installed = after
    this.save()
  }

  private secretName(id: string, field: string) { return `plugin:${id}:${field}` }

  /** Secret settings are encrypted in registry.json. */
  private sealSettings(release: Release, settings: Record<string, string>) {
    const secret = release.manifest.settings.filter(field => field.secret && settings[field.id] && !isSealed(settings[field.id]))
    if (!secret.length) return settings
    const key = settingsKey(this.checkout, true)
    return { ...settings, ...Object.fromEntries(secret.map(({ id }) =>
      [id, seal(key, this.secretName(release.manifest.id, id), settings[id])])) }
  }

  async stop() {
    this.running = false
    clearInterval(this.timer)
    await Promise.all([...this.online.keys()].map(id => this.stopWorker(id)))
    await Promise.all(this.polling.values())
    await this.mutation?.catch(() => {})
    await this.pauseTidy()
    await Promise.all([...this.online.keys()].map(id => this.stopWorker(id)))
    this.lock?.close()
    this.lock = undefined
  }

  private save() {
    const temp = resolve(this.root, `.registry-${randomUUID()}`)
    writeFileSync(temp, JSON.stringify(this.installed), { mode: 0o600, flag: 'wx' })
    try {
      renameSync(temp, resolve(this.root, 'registry.json'))
    } finally {
      rmSync(temp, { force: true })
    }
  }

  private releasePath(release: Release) { return resolve(this.root, 'releases', release.manifest.id, release.revision) }

  registrations(): PluginRegistration[] {
    return Object.entries(this.installed).flatMap(([id, entry]) => {
      if (!entry.enabled || !entry.release || this.blocked.has(id)) return []
      const { name, description, pages, panels, aiResearch } = entry.release.manifest
      return [{ id, name, description, pages, panels, ...(aiResearch ? { aiResearch } : {}), revision: entry.release.revision, updates: this.online.get(id)?.updates ?? {} }]
    })
  }

  list() {
    return Object.entries(this.installed).flatMap(([id, entry]) => {
      if (!entry.release) return []
      const online = this.online.get(id)
      let frontend = 'available'
      try {
        publicArtifact(this.releasePath(entry.release), entry.release.manifest.frontend)
      } catch {
        frontend = 'missing'
      }
      return [{
        ...entry.release, enabled: entry.enabled, previous: entry.previous?.revision,
        backend: !entry.enabled ? 'disabled' : online?.healthy && !online.worker.error && !this.requestFailures.has(id) ? 'healthy' : 'unavailable',
        frontend: entry.enabled ? frontend : 'disabled', jobs: entry.jobs,
        errors: this.errors.get(id) ?? [], update: this.updates.get(id),
        configured: Object.keys(entry.settings), recovery: this.copies.get(id),
      }]
    })
  }

  private active(id: string) {
    const entry = this.installed[id]
    if (!entry?.enabled || !entry.release || this.blocked.has(id)) return undefined
    return entry.release
  }

  frontend(id: string, revision: string) {
    const release = this.active(id)
    if (!release || release.revision !== revision) return undefined
    return readFileSync(publicArtifact(this.releasePath(release), release.manifest.frontend))
  }

  /** QuantLab modules of the enabled plugins. A plugin with a missing file contributes nothing. */
  researchExtensions(): { id: string; path: string }[] {
    return Object.keys(this.installed).sort().flatMap(id => {
      const release = this.active(id)
      const entry = release?.manifest.research?.entry
      if (!release || !entry) return []
      try {
        return [{ id, path: publicArtifact(this.releasePath(release), entry) }]
      } catch { return [] }
    })
  }

  async request(id: string, params: unknown, signal?: AbortSignal) {
    const release = this.active(id)
    if (!release) return undefined
    const online = this.online.get(id)
    if (!online?.healthy) throw new Error('Plugin backend unavailable')
    try {
      const timeout = release.manifest.backend.requestTimeoutSeconds
      const result = await online.worker.request('request', params, timeout === undefined ? undefined : timeout * 1000,
        timeout === undefined ? undefined : signal)
      const status = (result as { status?: number } | null)?.status
      if (typeof status === 'number' && Number.isInteger(status) && status >= 200 && status < 500) {
        if (status < 400) this.requestFailures.delete(id)
      } else {
        this.requestFailures.add(id)
        this.record(id, typeof status === 'number' && status >= 500 && status <= 599
          ? new Error(`Plugin API returned HTTP ${status}`) : new Error('Invalid plugin API response'))
      }
      return result
    } catch (error) {
      if (signal?.aborted) throw error
      this.requestFailures.add(id)
      this.record(id, error)
      throw error
    }
  }

  private async launch(release: Release, data: string, configured: Record<string, string>) {
    const settings = Object.fromEntries(release.manifest.settings.flatMap(field => {
      const stored = configured[field.id] ?? field.default
      const value = field.secret && stored && isSealed(stored)
        ? unseal(settingsKey(this.checkout), this.secretName(release.manifest.id, field.id), stored) : stored
      if (field.required && !value) throw new Error(`Required setting is missing: ${field.id}`)
      return value === undefined ? [] : [[field.id, value]]
    }))
    mkdirSync(data, { recursive: true, mode: 0o700 })
    const worker = new PluginWorker(this.releasePath(release), data, release.manifest, settings, this.coreCall, this.python)
    try {
      await worker.ready
      const online: Online = { worker, updates: {}, checked: 0, healthy: false, polling: false }
      await this.check(release, online)
      if (!online.healthy) throw new Error('Plugin health check failed')
      return online
    } catch (error) {
      await worker.stop()
      throw error
    }
  }

  private async stopWorker(id: string) {
    const online = this.online.get(id)
    this.online.delete(id)
    await online?.worker.stop()
  }

  private async check(release: Release, online: Online) {
    online.checked = Date.now()
    const result = await online.worker.request('health', {}) as { healthy?: boolean; updates?: Record<string, string> } | null
    online.healthy = result?.healthy === true
    online.updates = Object.fromEntries(release.manifest.pages.flatMap(({ id }) => {
      const value = result?.updates?.[id]
      return typeof value === 'string' && value.length <= 128 ? [[id, value]] : []
    }))
  }

  private record(id: string, error: unknown) {
    const message = publicMessage(error instanceof Error ? error.message : 'Plugin operation failed')
    this.errors.set(id, [...(this.errors.get(id) ?? []).slice(-7), `${new Date().toISOString()} ${message}`])
  }

  /** A restored installation starts nothing until its storage was validated (backend/portability/restore.py). */
  private held() { return existsSync(resolve(this.checkout, 'state/restore_hold.json')) }

  private tick() {
    if (!this.running || this.held()) return
    for (const [id, entry] of Object.entries(this.installed)) {
      if (!entry.enabled || !entry.release || !entry.generation || this.blocked.has(id) || this.polling.has(id)) continue
      const online = this.online.get(id)
      if (online?.polling || (online && !online.worker.error && Date.now() - online.checked < 5000)) continue
      if (online) online.polling = true
      const pending = this.poll(id, entry, online).catch(error => this.record(id, error)).finally(() => this.polling.delete(id))
      this.polling.set(id, pending)
    }
  }

  private dataPath(id: string, generation: string) { return resolve(this.root, 'data', id, generation) }

  private retire(id: string, entry?: Installation) {
    return [...entry?.retired ?? [], ...entry?.generation ? [entry.generation] : []]
      .filter(generation => existsSync(this.dataPath(id, generation)))
  }

  /** Runs in the background after a change. The next administration operation interrupts it and it starts again afterwards. */
  private tidy() {
    if (!this.running || this.held() || !this.untidy.size) return
    const stop = new AbortController()
    const run = async () => {
      for (const [id, verifyOld] of this.untidy) {
        const { generation: active, retired = [] } = this.installed[id]
        try {
          const report = await tidyCopies({ root: this.root, id, active, retired, verifyOld, keep: copiesToKeep(this.checkout),
            inspect: inspectWith(this.checkout), signal: stop.signal })
          this.copies.set(id, report)
          if (report.removed.length) console.log(`[plugins] ${id}: removed ${report.removed.length} recovery copies, ${report.freedBytes} bytes`)
        } catch (error) {
          if (stop.signal.aborted) return
          this.record(id, error)
        }
        this.untidy.delete(id)
      }
    }
    this.tidying = { stop, done: run() }
  }

  private async pauseTidy() {
    this.tidying?.stop.abort()
    await this.tidying?.done
    this.tidying = undefined
  }

  private async poll(id: string, entry: Installation, online?: Online) {
    const release = entry.release!
    if (!online || online.worker.error) {
      if (online?.worker.error) this.record(id, online.worker.error)
      await this.stopWorker(id)
      online = await this.launch(release, this.dataPath(id, entry.generation!), entry.settings)
      this.online.set(id, online)
    }
    try {
      await this.check(release, online)
      if (!online.healthy) return
      for (const job of release.manifest.jobs) {
        if (!this.running || this.blocked.has(id) || this.installed[id] !== entry || !entry.enabled) return
        if (job.enabledSetting) {
          const value = entry.settings[job.enabledSetting] ?? release.manifest.settings.find(field => field.id === job.enabledSetting)?.default
          if (value !== 'true') continue
        }
        const now = Math.floor(Date.now() / 1000)
        const scheduled = now - now % job.intervalSeconds
        const previous = entry.jobs[job.id]
        if (previous?.status === 'running') previous.status = 'failed'
        if ((previous?.due ?? 0) > now) continue
        entry.jobs[job.id] = { due: scheduled + job.intervalSeconds, scheduled, status: 'running' }
        this.save()
        try {
          await online.worker.request('job', { id: job.id, scheduled }, (job.timeoutSeconds ?? 60) * 1000)
          entry.jobs[job.id].status = 'ok'
        } catch (error) {
          entry.jobs[job.id].status = 'failed'
          this.record(id, error)
        }
        this.save()
      }
    } finally { online.polling = false }
  }

  async action(input: Record<string, unknown>) {
    if (!this.running) throw new Error('Plugin service is stopping')
    if (this.mutation) throw new Error('Another plugin administration operation is running')
    const id = typeof input.id === 'string' ? input.id : ''
    this.mutation = this.pauseTidy().then(() => this.change(id, input))
    try {
      await this.mutation
    } catch (error) {
      if (id) this.record(id, error)
      throw error
    } finally {
      if (id) this.blocked.delete(id)
      this.mutation = undefined
      this.tidy()
    }
  }

  private async change(id: string, input: Record<string, unknown>) {
    const entry = Object.hasOwn(this.installed, id) ? this.installed[id] : undefined
    const action = input.action
    if (action === 'install' || action === 'upgrade') {
      if (input.approved !== true) throw new Error('Explicit approval is required')
      const revision = input.revision
      if ((revision !== undefined && typeof revision !== 'string') || (action === 'upgrade' && !revision)) {
        throw new Error('Use an exact commit SHA or a pinned tag')
      }
      const source = action === 'install' ? input.source : entry?.release?.source
      if (typeof source !== 'string') throw new Error('Plugin source is required')
      const release = await this.stage(source, revision ?? '')
      if (action === 'upgrade' && release.manifest.id !== id) throw new Error('Upgrade must keep the plugin ID')
      const target = release.manifest.id
      const existing = Object.hasOwn(this.installed, target) ? this.installed[target] : undefined
      if (action === 'install' && existing?.release) throw new Error('Plugin already installed')
      if (existing?.dataVersion && !release.manifest.readsDataVersions.includes(existing.dataVersion)) {
        throw new Error('Plugin is incompatible with retained data')
      }
      if (action === 'upgrade' && !entry?.release) throw new Error('Plugin is not installed')
      if (action === 'upgrade' && !await isPublished(this.root, release.source, release.revision)) {
        throw new Error('Upgrades accept only commits on the default branch or under a tag. Uninstall the plugin and install this revision instead')
      }
      await this.activate(target, release, existing, Boolean(action === 'upgrade' && entry?.enabled), existing?.settings ?? {})
      this.updates.delete(target)
      return
    }
    if (!entry?.release) throw new Error('Plugin is not installed')
    if (action === 'check') {
      const requested = typeof input.revision === 'string' && input.revision ? input.revision : undefined
      const source = validateSource(entry.release.source, requested ?? entry.release.ref, this.localRoot)
      const candidate = requested ?? await availableRelease(this.root, source, entry.release.manifest.version)
      if (!candidate) {
        this.updates.set(id, 'No newer stable tag')
        return
      }
      const revision = await resolveSource(this.root, source, candidate)
      this.updates.set(id, revision === entry.release.revision ? 'Already installed' : `${candidate} · ${revision}`)
      return
    }
    if (action === 'verify-copies' || action === 'clean-copies') {
      if (this.held()) throw new Error('Resume collection in Storage & Recovery first')
      this.untidy.set(id, action === 'verify-copies')
      return
    }
    if (action === 'rollback') {
      if (!entry.previous || (entry.dataVersion && !entry.previous.manifest.readsDataVersions.includes(entry.dataVersion))) {
        throw new Error('Previous release is incompatible with current plugin data')
      }
      return this.activate(id, entry.previous, entry, entry.enabled, entry.settings)
    }
    if (action === 'enable' || action === 'configure') {
      const settings = { ...entry.settings }
      if (action === 'configure') {
        const changes = input.settings
        if (!changes || typeof changes !== 'object' || Array.isArray(changes)) throw new Error('Invalid settings')
        for (const [key, value] of Object.entries(changes)) {
          if (!entry.release.manifest.settings.some(field => field.id === key)
            || (value !== null && (typeof value !== 'string' || value.length > 2048))) throw new Error('Invalid plugin setting')
          if (value === null) delete settings[key]
          else settings[key] = value
        }
      }
      if (action === 'enable' && entry.enabled) return
      return this.activate(id, entry.release, entry, action === 'enable' || entry.enabled, settings)
    }
    if (action === 'disable' || action === 'uninstall') {
      await this.quiesce(id)
      const next = { ...entry, enabled: false }
      if (action === 'uninstall') {
        delete next.release
        delete next.previous
        next.settings = {}
      }
      this.replace(id, next, entry)
      this.requestFailures.delete(id)
      if (action === 'uninstall') rmSync(resolve(this.root, 'releases', id), { recursive: true, force: true })
      return
    }
    throw new Error('Unknown plugin operation')
  }

  private async quiesce(id: string) {
    this.blocked.add(id)
    await this.stopWorker(id)
    await this.polling.get(id)
    await this.stopWorker(id)
  }

  private replace(id: string, next: Installation, previous?: Installation) {
    this.installed[id] = next
    try {
      this.save()
    } catch (error) {
      if (previous) this.installed[id] = previous
      else delete this.installed[id]
      throw error
    }
  }

  private async activate(id: string, release: Release, previous: Installation | undefined, enabled: boolean, settings: Record<string, string>) {
    if (enabled && this.held()) throw new Error('Resume collection in Storage & Recovery first')
    const next: Installation = {
      enabled, release, settings: this.sealSettings(release, settings), jobs: previous?.jobs ?? {},
      generation: previous?.generation, dataVersion: previous?.dataVersion, dataRevision: previous?.dataRevision,
      retired: previous?.retired,
      previous: previous?.release?.revision === release.revision ? previous.previous : previous?.release,
    }
    if (!this.running) throw new Error('Plugin service is stopping')
    if (!enabled) return this.replace(id, next, previous)

    this.blocked.add(id)
    let candidateData: string | undefined
    let online: Online | undefined
    try {
      await this.quiesce(id)
      // Copy on revision changes. A failed startup or migration cannot modify the previous generation.
      if (!next.generation || next.dataRevision !== release.revision || next.dataVersion !== release.manifest.dataVersion) {
        next.generation = randomUUID()
        candidateData = this.dataPath(id, next.generation)
        if (previous?.generation) {
          // An interrupted copy keeps a name that is never taken for a recovery copy.
          const partial = `${candidateData}.partial`
          try {
            await cp(this.dataPath(id, previous.generation), partial, {
              recursive: true,
              async filter(source) {
                const item = await lstat(source)
                if (!item.isFile() && !item.isDirectory()) throw new Error('Plugin data contains unsupported filesystem entries')
                return true
              },
            })
            renameSync(partial, candidateData)
          } finally { rmSync(partial, { recursive: true, force: true }) }
          next.retired = this.retire(id, previous)
        }
      }
      online = await this.launch(release, this.dataPath(id, next.generation), settings)
      next.dataVersion = Math.max(next.dataVersion ?? 0, release.manifest.dataVersion)
      next.dataRevision = release.revision
      this.replace(id, next, previous)
      this.online.set(id, online)
      if (candidateData) this.untidy.set(id, this.untidy.get(id) ?? false)
    } catch (error) {
      await online?.worker.stop()
      if (candidateData) rmSync(candidateData, { recursive: true, force: true })
      throw error
    } finally {
      this.blocked.delete(id)
    }
  }

  private async stage(source: string, ref: string): Promise<Release> {
    const location = validateSource(source, ref, this.localRoot)
    const staging = mkdtempSync(resolve(this.root, '.stage-'))
    try {
      const revision = await stageSource(this.root, location, ref, staging)
      const manifest = readManifest(staging)
      await validateFrontend(publicArtifact(staging, manifest.frontend), staging)
      const release = { source: location, ref: ref || revision, revision, manifest }
      const target = this.releasePath(release)
      mkdirSync(resolve(target, '..'), { recursive: true, mode: 0o700 })
      if (!existsSync(target)) renameSync(staging, target)
      return release
    } finally { rmSync(staging, { recursive: true, force: true }) }
  }
}
