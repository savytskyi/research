import { lstatSync, readFileSync, realpathSync } from 'node:fs'
import { resolve, sep } from 'node:path'
import { readResearch } from './research.ts'
import { pluginApiVersion, pluginCapabilities, type PluginManifest } from '../../shared/plugins.ts'

export const slug = /^[a-z][a-z0-9-]{0,62}$/
export const pluginId = /^(?:[a-z][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{0,62}$/
export const sha = /^[a-f0-9]{40}$/
const artifact = /^(?:[a-zA-Z0-9_-]+\/)*[a-zA-Z0-9_.-]+\.(?:mjs|py)$/

export function publicArtifact(root: string, entry: string) {
  if (!artifact.test(entry)) throw new Error('Invalid plugin entry path')
  const file = resolve(root, entry)
  const info = lstatSync(file)
  if (!info.isFile() || !realpathSync(file).startsWith(realpathSync(root) + sep) || info.size > 4 * 1024 * 1024) {
    throw new Error('Invalid plugin artifact')
  }
  return file
}

const isText = (value: unknown, limit = 160): value is string =>
  typeof value === 'string' && value.trim().length > 0 && value.length <= limit

function objects<T extends { id: string }>(value: T[] | undefined, check: (item: T) => boolean): T[] {
  if (value === undefined) return []
  if (!Array.isArray(value) || value.length > 32 || value.some(item => !item || typeof item.id !== 'string'
    || !slug.test(item.id) || !check(item)) || new Set(value.map(item => item.id)).size !== value.length) {
    throw new Error('Invalid or duplicate plugin contribution')
  }
  return value
}

const optionalSlug = (value: unknown) => value === undefined || (typeof value === 'string' && slug.test(value))

export function readManifest(root: string): PluginManifest {
  const file = resolve(root, 'research-plugin.json')
  if (!lstatSync(file).isFile() || lstatSync(file).size > 64 * 1024) throw new Error('Invalid manifest file')
  const value = JSON.parse(readFileSync(file, 'utf8')) as PluginManifest
  if (!isText(value.id) || !pluginId.test(value.id) || !isText(value.name) || !isText(value.description, 1000)
    || !isText(value.version, 64) || !/^\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?$/.test(value.version)) {
    throw new Error('Invalid plugin identity')
  }
  if (value.apiVersion !== pluginApiVersion) throw new Error(`Plugin requires unsupported API version ${String(value.apiVersion)}`)
  if (!value.backend || !['python3', 'node'].includes(value.backend.runtime) || typeof value.backend.entry !== 'string'
    || !value.backend.entry.endsWith(value.backend.runtime === 'node' ? '.mjs' : '.py')
    || typeof value.frontend !== 'string' || !value.frontend.endsWith('.mjs')) {
    throw new Error('Invalid plugin backend or frontend')
  }
  const shutdown = value.backend.shutdownSeconds
  if (shutdown !== undefined && (!Number.isSafeInteger(shutdown) || shutdown < 1 || shutdown > 10)) {
    throw new Error('Invalid plugin shutdown timeout')
  }
  const requestTimeout = value.backend.requestTimeoutSeconds
  if (requestTimeout !== undefined && (!Number.isSafeInteger(requestTimeout) || requestTimeout < 1 || requestTimeout > 900)) {
    throw new Error('Invalid plugin request timeout')
  }
  publicArtifact(root, value.backend.entry)
  const bundle = readFileSync(publicArtifact(root, value.frontend), 'utf8')
  if (/sourceMappingURL\s*=/.test(bundle)) throw new Error('Frontend source maps are forbidden')
  if (!Number.isSafeInteger(value.dataVersion) || value.dataVersion < 1
    || !Array.isArray(value.readsDataVersions) || !value.readsDataVersions.includes(value.dataVersion)
    || value.readsDataVersions.some(v => !Number.isSafeInteger(v) || v < 1)) throw new Error('Invalid data compatibility')
  const research = value.research
  if (research !== undefined) {
    if (typeof research !== 'object' || research === null || typeof research.entry !== 'string' || !research.entry.endsWith('.py')) {
      throw new Error('Invalid plugin research entry')
    }
    publicArtifact(root, research.entry)
  }
  const persistence = value.persistence
  if (persistence !== undefined && (typeof persistence !== 'object' || persistence === null
    || (persistence.recovery !== undefined && !isText(persistence.recovery, 1000))
    || (persistence.exclude !== undefined && (!Array.isArray(persistence.exclude) || persistence.exclude.length > 32
      || persistence.exclude.some(pattern => !isText(pattern) || pattern.startsWith('/') || pattern.includes('..')))))) {
    throw new Error('Invalid plugin persistence')
  }
  const capabilities = value.capabilities ?? []
  if (!Array.isArray(capabilities) || capabilities.some(capability => !pluginCapabilities.includes(capability))) {
    throw new Error('Unknown plugin capability')
  }
  const settings = objects(value.settings, s => isText(s.label) && (s.secret === undefined || typeof s.secret === 'boolean')
    && (s.required === undefined || typeof s.required === 'boolean')
    && (s.default === undefined || (!s.secret && typeof s.default === 'string' && s.default.length <= 2048)))
    .map(({ id, label, secret, required, default: initial }) => ({ id, label, secret, required, default: initial }))
  return {
    id: value.id, name: value.name, description: value.description, version: value.version, apiVersion: value.apiVersion,
    backend: { runtime: value.backend.runtime, entry: value.backend.entry, shutdownSeconds: shutdown, ...(requestTimeout === undefined ? {} : { requestTimeoutSeconds: requestTimeout }) }, frontend: value.frontend,
    dataVersion: value.dataVersion, readsDataVersions: value.readsDataVersions, capabilities,
    ...(research === undefined ? {} : { research: { entry: research.entry } }),
    ...(persistence === undefined ? {} : { persistence: { exclude: persistence.exclude, recovery: persistence.recovery } }),
    pages: objects(value.pages, p => isText(p.label) && optionalSlug(p.area) && optionalSlug(p.section)
      && optionalSlug(p.subject) && optionalSlug(p.desk) && (!p.desk || !p.area)
      && (!p.section || !!p.area) && (!p.subject || !!p.section))
      .map(({ id, label, area, section, subject, desk }) => ({ id, label, area, section, subject, desk })),
    ...(value.aiResearch === undefined ? {} : { aiResearch: readResearch(value.aiResearch) }),
    panels: objects(value.panels, p => typeof p.slot === 'string' && /^(dashboard|subject)\.[a-z][a-z0-9.-]+$/.test(p.slot))
      .map(({ id, slot }) => ({ id, slot })),
    settings,
    jobs: objects(value.jobs, j => Number.isSafeInteger(j.intervalSeconds) && j.intervalSeconds >= 10 && j.intervalSeconds <= 604800
      && (j.timeoutSeconds === undefined || (Number.isSafeInteger(j.timeoutSeconds) && j.timeoutSeconds >= 1 && j.timeoutSeconds <= 3600))
      && (j.enabledSetting === undefined || settings.some(s => s.id === j.enabledSetting && !s.secret)))
      .map(({ id, intervalSeconds, timeoutSeconds, enabledSetting }) => ({ id, intervalSeconds, timeoutSeconds, enabledSetting })),
  }
}
