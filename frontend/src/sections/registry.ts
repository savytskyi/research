import {
  areaBase, baseAreaPage, matchScore, navigation, redirectFor, resolvePlacement, searchEntries, type NavArea, type Placement
} from '../config/navigation.ts'
import type { AssetSection, GlobalTool, Market } from './types.ts'
import { commodities } from './commodities/index.ts'
import { equities } from './equities/index.ts'
import { macro } from './macro/index.ts'
import { crypto } from './crypto/index.ts'
import { options } from './options/index.ts'
import { marketDepth } from './market-depth/index.ts'
import { aiResearch } from './ai-research/index.ts'

// Every primary section and global tool of the application shell (components/NavShell.tsx). Each section owns its
// definition in sections/<section>/; this file only lists them. sections/README.md describes the contract.

/** Primary navigation, in order. */
export const sections: AssetSection[] = [commodities, equities, macro, crypto, options, marketDepth, aiResearch]

/**
 * Global navigation: tools reachable from every section. Search is part of the shell. Data Explorer, QuantLab and
 * Administration are the utility areas of config/navigation.ts. Watchlists and Settings are registered here when
 * they exist; until then they have no entry and no page.
 */
export const globalTools: GlobalTool[] = navigation.filter((area) => area.utility).map((area) => ({ id: area.id, label: area.label, area }))

/** A section with several markets shows a selector (Commodities: Oil, Natural gas); with one, its areas are the tabs. */
export const hasSelector = (section: AssetSection) => section.markets.length > 1

/** Where the shell is: the section, market and area of a location, or the global tool it belongs to. */
export type ShellLocation = {
  section: AssetSection | null
  market: Market | null
  tool: GlobalTool | null
  area: NavArea | null
  placement: Placement | null
  /** An area landing page (no breadcrumb). */
  landing: boolean
}

const routePattern = (path: string) => path.replace(/:[^/]+/g, '*')

/**
 * The shell's lookups over a list of sections and tools. The application uses the one instance below; tests build
 * others to check section layouts that no section uses yet.
 */
export function createRegistry(sectionList: AssetSection[], tools: GlobalTool[]) {
  /** Every navigation area: the markets' areas in section order (Oil first, so ties resolve as before), then the tools'. */
  const areas: NavArea[] = [...sectionList.flatMap((section) => section.markets.flatMap((market) => market.areas)), ...tools.map((tool) => tool.area)]
  const owners = new Map<NavArea, { section: AssetSection; market: Market }>()
  for (const section of sectionList) for (const market of section.markets) for (const area of market.areas) owners.set(area, { section, market })

  const placementOf = (pathname: string, secondary = true) => resolvePlacement(pathname, secondary, areas)

  /**
   * The area whose landing or subject page `pathname` is: /desk/<area> for Oil, an area's `base` or `base/<subject>`
   * elsewhere. Other paths under a base (a route another area embeds) are placed by the route, not by the prefix.
   */
  function areaAt(pathname: string): NavArea | null {
    if (pathname.startsWith('/desk/')) return areas.find(area => !area.base && area.id === pathname.split('/')[2]) ?? null
    return baseAreaPage(pathname, areas)
  }

  function locate(pathname: string): ShellLocation {
    const placement = placementOf(pathname)
    const area = areaAt(pathname) ?? placement?.area ?? null
    const landing = Boolean(area) && matchScore(areaBase(area!), pathname, false) > 0
    const owner = area ? owners.get(area) : undefined
    if (owner) return { ...owner, tool: null, area, placement, landing }
    const tool = area ? tools.find((item) => item.area === area) ?? null : null
    if (tool) return { section: null, market: null, tool, area, placement, landing }
    const section = sectionList.find((item) => matchScore(item.home, pathname, false)
      || item.routes?.some((route) => matchScore(routePattern(route.path), pathname, false)))
    // A section's own page: its only market when it has no selector, so its area tabs stay in view.
    if (section) return { section, market: hasSelector(section) ? null : section.markets[0] ?? null, tool: null, area: null, placement, landing: false }
    // Anything else (/desk, unknown paths that redirect home) is the existing dashboard: Commodities › Oil.
    return { section: sectionList[0], market: sectionList[0].markets[0], tool: null, area: null, placement, landing: false }
  }

  return {
    allAreas: areas,
    sections: sectionList,
    globalTools: tools,
    /** The section and market an area belongs to (none for a global tool's area). */
    ownerOf: (area: NavArea) => owners.get(area) ?? null,
    /** The lookups of config/navigation.ts over every registered area. */
    placementOf,
    redirectOf: (pathname: string, search = '', hash = '') => redirectFor(pathname, search, hash, areas),
    searchAll: (query: string) => searchEntries(query, areas),
    areaAt,
    locate
  }
}

const registry = createRegistry(sections, globalTools)
export const { allAreas, ownerOf, placementOf, redirectOf, searchAll, areaAt, locate } = registry
