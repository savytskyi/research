import { pluginContributionPath, pluginPagePath, pluginSourceId, type PluginRegistration } from '../../shared/plugins.ts'
import { page, route, tab, type NavArea } from '../config/navigation.ts'
import { createRegistry, globalTools, sections } from '../sections/registry.ts'

export function pluginNavigation(plugins: readonly PluginRegistration[]) {
  const updateArea = (area: NavArea): NavArea => {
    const pages = plugins.flatMap(plugin => plugin.pages.map(item => ({ plugin, item })).filter(({ item }) => {
      if (item.desk && sections.some(section => section.id === item.desk)) return false
      const match = baseNavigation.allAreas.find(candidate => candidate.id === item.area)
      return (match ?? baseNavigation.allAreas.find(candidate => candidate.id === 'admin')) === area
    }))
    if (!pages.length) return area
    return {
      ...area,
      sections: area.sections.map((section, index) => {
        const contributions = pages.filter(({ item }) => (area.id === item.area && area.sections.some(s => s.id === item.section))
          ? section.id === item.section : index === 0)
        if (!contributions.length) return section
        const entries = section.entries.map(entry => {
          if (entry.kind !== 'subject') return entry
          const blocks = contributions.filter(({ item }) => item.subject === entry.id && item.area === area.id)
            .map(({ plugin, item }) => route(`plugin:${plugin.id}:${item.id}`, item.label, [
              tab(item.label, pluginPagePath(plugin.id, item.id), { sources: [pluginSourceId(plugin.id, item.id)] }),
            ]))
          return blocks.length ? { ...entry, blocks: [...entry.blocks, ...blocks] } : entry
        })
        for (const { plugin, item } of contributions) {
          if (item.area === area.id && entries.some(entry => entry.kind === 'subject' && entry.id === item.subject)) continue
          entries.push(page(`plugin:${plugin.id}:${item.id}`, item.label, pluginPagePath(plugin.id, item.id),
            plugin.description, 'Installed plugin', { sources: [pluginSourceId(plugin.id, item.id)] }))
        }
        return { ...section, entries }
      }),
    }
  }
  if (!plugins.length) return baseNavigation
  return createRegistry(
    sections.map(section => ({
      ...section,
      markets: [
        ...section.markets.map(market => ({ ...market, areas: market.areas.map(updateArea) })),
        ...plugins.flatMap(plugin => {
          const pages = plugin.pages.filter(item => item.desk === section.id)
          if (!pages.length) return []
          const label = pages.length === 1 ? pages[0].label : plugin.name
          const home = pluginContributionPath(plugin.id, pages[0])
          const id = `plugin-${plugin.id}`
          return [{
            id, label, home, summary: plugin.description,
            areas: [{
              id, label, base: home, summary: plugin.description,
              sections: [{
                id, label,
                entries: pages.map(item => page(
                  `plugin:${plugin.id}:${item.id}`, item.label, pluginContributionPath(plugin.id, item),
                  plugin.description, '', { sources: [pluginSourceId(plugin.id, item.id)] },
                )),
              }],
            }],
          }]
        }),
      ],
    })),
    globalTools.map(tool => ({ ...tool, area: updateArea(tool.area) })),
  )
}

export const baseNavigation = createRegistry(sections, globalTools)
