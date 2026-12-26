import type { Catalog } from '../config/navigation'
import { Suspense, useEffect, type ReactNode } from 'react'
import { MemoryRouter, UNSAFE_LocationContext, UNSAFE_RouteContext, useLocation, useNavigate } from 'react-router-dom'
import { blockScore, matchScore, tabLink, tabVisible, type RouteBlock } from '../config/navigation'
import { LoadingState } from './LoadingState'
import { EmbeddedContext } from '../lib/embedded'

// An existing route shown inside a subject page. It runs in its own memory router at the route's own path, so the page
// gets the same params, query state and in-page navigation as on its own URL, and read tracking keeps the route's
// path as the chart page (hooks/useChartRead.ts reads the location), so read state and change dots carry over.
// Navigation that leaves the block (a link to another subject) is handed to the browser router.

const TOP_ROUTE = { outlet: null, matches: [], isDataRoute: false }
const BASE = import.meta.env.BASE_URL.replace(/\/+$/, '')

/** Hands locations outside the block to the browser router; inside, reports the current one. */
function ScopeGuard({ block, outer }: { block: RouteBlock; outer: (to: string) => void }) {
  const location = useLocation()
  const navigate = useNavigate()
  useEffect(() => {
    if (blockScore(block, location.pathname) > 0) return
    outer(`${location.pathname}${location.search}${location.hash}`)
    navigate(-1)
  }, [block, location, navigate, outer])
  return null
}

function Tabs({ block, catalog }: { block: RouteBlock; catalog: Catalog }) {
  const location = useLocation()
  const navigate = useNavigate()
  const instrument = (location.pathname.startsWith('/cot/') && location.pathname.split('/')[2]) || 'wti'
  const tabs = block.tabs.filter((tab) => tabVisible(tab, catalog))
  if (tabs.length < 2) return null
  // The tab that best matches the location: exact first, then the deepest prefix (/catalysts/:id keeps its tab);
  // COT tabs match any instrument.
  let active: string | null = null
  let best = 0
  for (const tab of tabs) {
    const score = matchScore(tab.path.replace(/^\/cot\/wti\//, '/cot/*/'), location.pathname)
    if (score > best) {
      active = tab.path
      best = score
    }
  }
  return (
    <div role="tablist" aria-label={block.title} className="mb-stack flex flex-wrap gap-1">
      {tabs.map((tab) => (
        <button
          key={tab.path}
          type="button"
          role="tab"
          aria-selected={tab.path === active}
          onClick={() => navigate(tabLink(tab, instrument))}
          className={`research-segment rounded-panel border px-2.5 text-label font-medium ${tab.path === active ? 'border-transparent bg-accent/10 text-accent-text' : 'border-edge text-muted hover:bg-hover hover:text-foreground'}`}
        >
          {tab.label}
        </button>
      ))}
    </div>
  )
}

export function EmbeddedRoute({ block, catalog, initial, children }: { block: RouteBlock; catalog: Catalog; initial?: string; children: ReactNode }) {
  const outerNavigate = useNavigate()
  const first = initial ?? block.tabs.find((tab) => tabVisible(tab, catalog))?.path ?? block.tabs[0].path
  return (
    <EmbeddedContext.Provider value>
      {/* A memory router may not sit inside another router: clearing the location and route-match contexts makes this
          one independent (otherwise its routes would match relative to the subject page's route). */}
      <UNSAFE_LocationContext.Provider value={null as never}>
      <UNSAFE_RouteContext.Provider value={TOP_ROUTE}>
        <MemoryRouter basename={BASE || '/'} initialEntries={[`${BASE}${first}`]}>
          <ScopeGuard block={block} outer={outerNavigate} />
          <Tabs block={block} catalog={catalog} />
          <div className="embedded-route">
            <Suspense fallback={<LoadingState compact />}>
              {children}
            </Suspense>
          </div>
        </MemoryRouter>
      </UNSAFE_RouteContext.Provider>
      </UNSAFE_LocationContext.Provider>
    </EmbeddedContext.Provider>
  )
}
