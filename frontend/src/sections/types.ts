import type { ReactNode } from 'react'
import type { NavArea } from '../config/navigation'

// The contract between the application shell and the asset-class sections (sections/README.md).

/** A page a section implements, mounted by AppRoutes. Paths must be unique across sections (tests/sections.test.ts). */
export type SectionRoute = { path: string; element: ReactNode }

/**
 * One view of a section: a commodity in Commodities. Its areas are its secondary navigation, in the same shape as the
 * Oil navigation (config/navigation.ts): areas › sections › entries (pages or subject pages). A section with several
 * markets shows a selector; a section with one (Macro: rates, inflation, growth as areas) shows no selector and its
 * areas as tabs.
 */
export type Market = {
  id: string
  label: string
  /** The page the market selector opens; for a section's only market, its first area (often the section home). */
  home: string
  summary: string
  areas: NavArea[]
}

export type AssetSection = {
  id: string
  label: string
  /**
   * The primary tab's link. The shell mounts the section landing here (pages/SectionLandingPage.tsx), unless one of
   * the section's areas has this path as its `base`: then that area's landing is the section's landing.
   */
  home: string
  landing?: ReactNode
  summary: string
  /** What one market is called in the selector ("Commodity"); only shown when there are several markets. */
  marketLabel?: string
  /** Only markets with implemented pages. None: the landing page only. One: no selector. Several: a selector. */
  markets: Market[]
  /** Pages this section adds beyond its markets' subject pages (which the shell mounts itself). */
  routes?: SectionRoute[]
  /** Whether pages in this section read the legacy Oil catalog (/api/catalog). Defaults to false. */
  needsOilCatalog?: boolean
  /** Implemented pages elsewhere in the application that belong to this asset class, shown on its landing page. */
  related?: Array<{ label: string; to: string; description: string }>
}

/** A tool reachable from every section, with its own navigation area. Only implemented tools are registered. */
export type GlobalTool = { id: string; label: string; area: NavArea }
