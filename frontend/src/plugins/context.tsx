import { storePreference } from '../lib/browserPreferences.ts'
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { pluginSourceId, type PluginRegistration } from '../../shared/plugins.ts'
import type { SourceFreshness, SourceFreshnessResponse } from '../../shared/types/dataSources.ts'
import { fetchJson } from '../lib/http.ts'
import type { ReadState } from '../lib/changeIndicators.ts'
import { baseNavigation, pluginNavigation } from './navigation.ts'

export const pluginApi = '/api/plugins/v1'
const initial = { plugins: [] as PluginRegistration[], role: null as 'viewer' | 'admin' | null, available: false }

function savedReads(): Record<string, string> {
  try {
    return JSON.parse(localStorage.getItem('sr-plugin-reads') ?? '{}') ?? {}
  } catch {
    return {}
  }
}

const PluginContext = createContext({
  ...initial, loaded: false, refresh: async () => {}, navigation: baseNavigation,
  seen: {} as Record<string, string>, read: (_source: string, _revision: string) => {},
})

export function Plugins({ children }: { children: ReactNode }) {
  const [registry, setRegistry] = useState(initial)
  const [loaded, setLoaded] = useState(false)
  const [seen, setSeen] = useState(savedReads)
  const refresh = useCallback(async () => {
    try {
      const next = await fetchJson<typeof initial>(`${pluginApi}/registry`, { cache: 'no-store' })
      // Every page reads this context: an unchanged answer must not redraw the application.
      setRegistry(previous => JSON.stringify(previous) === JSON.stringify(next) ? previous : next)
    } catch {
      // Keep the last answer. Dropping it would unmount an open plugin page and its forms.
    } finally {
      setLoaded(true)
    }
  }, [])
  useEffect(() => {
    void refresh()
    const timer = setInterval(() => {
      if (!document.hidden) void refresh()
    }, 5000)
    return () => clearInterval(timer)
  }, [refresh])
  const structure = JSON.stringify(registry.plugins.map(({ updates: _updates, ...plugin }) => plugin))
  const navigation = useMemo(() => pluginNavigation(JSON.parse(structure)), [structure])
  const read = useCallback((source: string, revision: string) => {
    setSeen(previous => {
      if (previous[source] === revision) return previous
      const next = { ...previous, [source]: revision }
      try {
        storePreference('sr-plugin-reads', JSON.stringify(next))
      } catch {
        // Session state remains usable.
      }
      return next
    })
  }, [])
  const value = useMemo(
    () => ({ ...registry, loaded, refresh, navigation, seen, read }), [registry, loaded, refresh, navigation, seen, read]
  )
  return <PluginContext value={value}>{children}</PluginContext>
}

export const usePlugins = () => useContext(PluginContext)

export function usePluginChanges(freshness: SourceFreshnessResponse | null | undefined, reads: ReadState | null | undefined) {
  const { plugins, seen } = usePlugins()
  if (!plugins.length) return { freshness, reads }
  const sources: Record<string, SourceFreshness> = { ...freshness?.sources }
  const baseline = { ...reads?.baseline }
  for (const plugin of plugins) for (const page of plugin.pages) {
    const revision = plugin.updates[page.id]
    if (!revision) continue
    const id = pluginSourceId(plugin.id, page.id)
    sources[id] = {
      id, name: page.label, revision: 1, data_through: null, publisher: plugin.name,
      url: null, release: null, health: null, last_updated: null, last_updated_basis: null,
      publication: null, collection: { rule: null, state: null, last_check: null, next_check: null, last_success: null },
    }
    baseline[id] = seen[id] === revision ? 1 : 0
  }
  return {
    freshness: { generated_at: freshness?.generated_at ?? '', catalog: freshness?.catalog ?? {}, sources },
    reads: { charts: reads?.charts ?? {}, pages: reads?.pages ?? {}, baseline },
  }
}
