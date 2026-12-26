export const pluginApiVersion = 1

export const pluginCapabilities = ['market.instruments', 'market.futures-bars', 'market.crypto-snapshot', 'market.crypto-subscribe', 'market.crypto-books', 'market.depth-archive', 'research.quantlab'] as const
export type PluginCapability = typeof pluginCapabilities[number]

export type PluginResearchParam = {
  type: 'string' | 'integer' | 'number' | 'boolean'
  description?: string
  required?: boolean
  enum?: string[]
}

export type PluginResearch = {
  datasets: {
    id: string; name: string; description: string; domain?: string; frequency?: string; tools: string[]
    /** Provider IDs of config/data_providers.json. Without them the values never leave the installation. */
    providers: string[]
    units?: Record<string, string>; columns?: Record<string, string>; notes?: string[]; page?: string
  }[]
  /** GET requests to the plugin backend. `path` is the default part of the answer. */
  tools: {
    id: string; description: string; endpoint: string; path?: string; providers: string[]
    params?: Record<string, PluginResearchParam>; fixed?: Record<string, string>
    /** Parts of the answer returned beside the selected rows, such as a total. */
    include?: string[]
    /** The answer describes the installation (status, coverage) and holds no provider values. */
    metadata?: boolean
    notes?: string[]; page?: string
  }[]
}

export type PluginManifest = {
  id: string
  name: string
  description: string
  version: string
  apiVersion: number
  backend: { runtime: 'python3' | 'node'; entry: string; shutdownSeconds?: number; requestTimeoutSeconds?: number }
  frontend: string
  /** Python module whose `register(registry)` adds QuantLab signals and outcomes. */
  research?: { entry: string }
  pages: { id: string; label: string; area?: string; section?: string; subject?: string; desk?: string }[]
  panels: { id: string; slot: string }[]
  capabilities: PluginCapability[]
  settings: { id: string; label: string; secret?: boolean; required?: boolean; default?: string }[]
  jobs: { id: string; intervalSeconds: number; timeoutSeconds?: number; enabledSetting?: string }[]
  dataVersion: number
  readsDataVersions: number[]
  /** Datasets and read-only tools for AI Research (chat and MCP). Optional. */
  aiResearch?: PluginResearch
  /** Backup guidance. Without it, the whole data directory is backed up as irreplaceable. */
  persistence?: { exclude?: string[]; recovery?: string }
}

export type PluginRegistration = {
  id: string
  name: string
  description: string
  revision: string
  pages: PluginManifest['pages']
  panels: PluginManifest['panels']
  aiResearch?: PluginResearch
  updates: Record<string, string>
}

export const pluginPagePath = (plugin: string, page: string) => `/plugins/${plugin}/${page}`
export const pluginSourceId = (plugin: string, page: string) => `plugin:${plugin}:${page}`

export const pluginContributionPath = (plugin: string, page: PluginManifest['pages'][number]) =>
  page.desk ? `/${page.desk}/${page.id}` : pluginPagePath(plugin, page.id)

/** Result of the last check of a plugin's recovery copies. */
export type CopyReport = {
  /** Recovery copies left, their disk usage, and how many of them have a manifest. */
  copies: number
  bytes: number
  recorded: number
  /** Entries that are neither the active data nor a recovery copy. They are never touched. */
  unrecognised: string[]
  removed: string[]
  freedBytes: number
  notes: string[]
}
