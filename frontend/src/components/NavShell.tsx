import { storePreference } from '../lib/browserPreferences.ts'
import type { Catalog } from '../config/navigation'
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Link, NavLink, useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { ChangeDot } from './ChangeDot'
import { ResearchLogo } from './ResearchLogo'
import { SyncStatusBar } from './SyncStatusBar'
import { areaBase, entryLink, entryPages, entryVisible, tabVisible, type Entry, type NavArea } from '../config/navigation'
import { hasSelector, type ShellLocation } from '../sections/registry'
import type { AssetSection, Market } from '../sections/types'
import { nodeChanged, nodeUnreadSources, pageKey, type ChangeNode, type ReadState } from '../lib/changeIndicators'
import { summarizeChanges } from '../lib/changeSummary'
import { usePlugins } from '../plugins/context'
import { liveCharts } from '../lib/chartReads'
import type { SourceFreshnessResponse } from '../../shared/types/dataSources'

type Signals = {
  freshness: SourceFreshnessResponse | null | undefined;
  reads: ReadState | null | undefined;
  recoveryActions: number;
  catalog: Catalog;
  instrument: string
}

/** An entry's change node: the pages it shows (embedded routes with the COT instrument in view, panels). */
export function entryNode(area: NavArea, entry: Entry, instrument: string): ChangeNode {
  return { children: entryPages(area, entry, instrument).map((leaf) => ({ page: pageKey(leaf.page), sources: leaf.sources })) }
}

export function areaNode(area: NavArea, catalog: Catalog, instrument: string): ChangeNode {
  return { children: area.sections.flatMap((section) => section.entries.filter((entry) => entryVisible(
      entry,
      catalog
    )).map((entry) => entryNode(
      area,
      entry,
      instrument
    ))) }
}

export function marketNode(market: Market, catalog: Catalog, instrument: string): ChangeNode {
  return { children: market.areas.map((area) => areaNode(area, catalog, instrument)) }
}

function sectionNode(section: AssetSection, catalog: Catalog, instrument: string): ChangeNode {
  return { children: section.markets.map((market) => marketNode(market, catalog, instrument)) }
}

/** The area's landing link: Oil's Overview opens Market Pulse directly; other areas open their landing. */
export function areaLink(area: NavArea) {
  return area.id === 'overview' && !area.base ? '/' : areaBase(area)
}

function Dot({ node, label, signals }: { node: ChangeNode; label: string; signals: Signals }) {
  const { freshness, reads } = signals
  return nodeChanged(freshness, reads, node, liveCharts)
    ? <ChangeDot
      className="mr-2"
      title={`New or revised data in ${label}`}
      summary={() => summarizeChanges(
        freshness,
        nodeUnreadSources(
          freshness,
          reads,
          node,
          liveCharts
        )
      )}
    />
    : null
}

function RecoveryBadge({ count }: { count: number }) {
  return count > 0
    ? <span
      className="ml-1.5 rounded-full bg-negative/20 px-1.5 py-0.5 text-[10px] font-bold text-negative"
      title={`${count} report(s) need a manual download or upload`}
    >
      {count}
    </span>
    : null
}

/** Where an entry sits, for search results: market (when selectable), area (when there are several) and section. */
function trail(area: NavArea, sectionLabel: string, owner: { section: AssetSection; market: Market } | null) {
  const parts = owner
    ? [...(hasSelector(owner.section) ? [owner.market.label] : [owner.section.label]), ...(owner.market.areas.length > 1 ? [area.label] : [])]
    : [area.label]
  return [...parts, sectionLabel].join(' › ')
}

/** Page search over every section and tool. Cmd/Ctrl+K focuses it. */
function PageSearch({ signals }: { signals: Signals }) {
  const [query, setQuery] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const box = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()
  const { navigation } = usePlugins()
  const results = useMemo(() => navigation.searchAll(query).filter(({ entry }) => entryVisible(entry, signals.catalog)).slice(0, 30), [navigation, query, signals.catalog])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        input.current?.focus()
        input.current?.select()
      }
    }
    // A click elsewhere closes floating results.
    const onDown = (event: MouseEvent) => {
      if (box.current && !box.current.contains(event.target as Node)) setQuery('')
    }
    window.addEventListener('keydown', onKey)
    window.addEventListener('mousedown', onDown)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('mousedown', onDown)
    }
  }, [])
  const pick = (to: string) => {
    setQuery('')
    navigate(to)
  }
  return (
    <div ref={box} className="shell-search relative min-w-0">
      <input
        ref={input}
        type="search"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') setQuery('')
          if (event.key === 'Enter' && results[0]) pick(entryLink(results[0].area, results[0].entry))
        }}
        placeholder="Search pages… (⌘K)"
        aria-label="Search pages"
        aria-keyshortcuts="Meta+K Control+K"
        className="w-full rounded-md border border-edge bg-ink px-2 py-1 text-xs text-foreground placeholder:text-muted focus:border-accent/60 focus:outline-none"
      />
      {query ? (
        <ul aria-label="Matching pages" className="absolute right-0 top-full z-40 mt-1 max-h-[65dvh] w-[min(20rem,calc(100vw-1.5rem))] space-y-0.5 overflow-y-auto rounded border border-edge bg-panel p-1.5 shadow-panel">
          {results.length ? results.map(({ area, section, entry }) => (
            <li key={`${areaBase(area)}/${entry.id}`}>
              <button type="button" onClick={() => pick(entryLink(area, entry))} className="w-full rounded px-2 py-1.5 text-left hover:bg-hover">
                <span className="block text-xs font-medium text-foreground">{entry.label}</span>
                <span className="block text-[10px] text-muted">{trail(area, section.label, navigation.ownerOf(area))}</span>
              </button>
            </li>
          )) : <li className="px-2 py-1.5 text-xs text-muted">No matching page</li>}
        </ul>
      ) : null}
    </div>
  )
}

/** The active area's sections and pages. */
function Sidebar({ area, activeEntry, signals, onPick }: { area: NavArea; activeEntry: string | null; signals: Signals; onPick: () => void }) {
  return (
    <nav aria-label={`${area.label} pages`} className="space-y-3">
      <Link to={areaLink(area)} onClick={onPick} className="block px-2 py-1 text-xs font-semibold text-muted hover:text-foreground">
        {area.label}
      </Link>
      {area.sections.map((section) => {
        const visible = section.entries.filter((entry) => entryVisible(entry, signals.catalog))
        if (!visible.length) return null
        return (
          <div key={section.id}>
            {area.sections.length > 1 ? <p className="mb-1 px-2 text-[10px] font-semibold uppercase tracking-wide text-muted">{section.label}</p> : null}
            <ul className="space-y-px">
              {visible.map((entry) => (
                <li key={entry.id} className="shell-page flex items-center border-l-2 border-transparent text-subtle hover:bg-hover">
                  <Link
                    to={entryLink(area, entry)}
                    onClick={onPick}
                    aria-current={entry.id === activeEntry ? 'page' : undefined}
                    className="flex min-h-[calc(var(--size-row)-.25rem)] min-w-0 flex-1 items-center gap-1 px-2 py-1 text-xs leading-4 focus-visible:-outline-offset-2"
                  >
                    <span className="min-w-0 flex-1 break-words">{entry.label}</span>
                    {entry.id === 'data-recovery' ? <RecoveryBadge count={signals.recoveryActions} /> : null}
                  </Link>
                  <Dot node={entryNode(area, entry, signals.instrument)} label={entry.label} signals={signals} />
                </li>
              ))}
            </ul>
          </div>
        )
      })}
    </nav>
  )
}

/** Deep links get a short trail back to their page and area. The destination itself has a heading. */
function Breadcrumb({ here, hash, catalog }: { here: ShellLocation; hash: string; catalog: Catalog }) {
  const { placement } = here
  if (!placement || here.landing) return null
  const { entry } = placement
  const block = placement.block ?? (entry.kind === 'subject' && entry.blocks.find(
    (item) => hash === `#${item.id}` && (item.kind === 'panel' || item.tabs.some((tab) => tabVisible(tab, catalog)))
  ))
  if (!block) return null
  return (
    <nav aria-label="Breadcrumb" className="mb-2 flex flex-wrap items-baseline gap-x-1.5 text-[11px] text-muted">
      <Link to={areaLink(placement.area)} className="hover:text-foreground">{placement.area.label}</Link>
      <span aria-hidden>›</span>
      <Link to={entryLink(placement.area, placement.entry)} className="hover:text-foreground">{placement.entry.label}</Link>
      <span aria-hidden>›</span>
      <span aria-current="location">{block.title}</span>
    </nav>
  )
}

/** Publishes the sticky header's height as --nav-height, for sticky elements below it (the sidebar, on-page indexes). */
function useHeaderHeight() {
  const header = useRef<HTMLElement>(null)
  useLayoutEffect(() => {
    const element = header.current
    if (!element) return
    const update = () => document.documentElement.style.setProperty('--nav-height', `${element.offsetHeight}px`)
    update()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(update)
    observer.observe(element)
    return () => {
      observer.disconnect()
      document.documentElement.style.removeProperty('--nav-height')
    }
  }, [])
  return header
}

function ShellTab({ to, active, label, node, signals, children }: {
  to: string
  active: boolean
  label: string
  node: ChangeNode
  signals: Signals
  children?: React.ReactNode
}) {
  return (
    <div className="shell-tab flex items-center border-b-2 border-transparent text-muted hover:bg-hover hover:text-foreground">
      <Link to={to} aria-current={active ? 'page' : undefined}
        className="flex h-full items-center whitespace-nowrap px-2 text-xs font-medium focus-visible:-outline-offset-2">
        {label}{children}
      </Link>
      <Dot node={node} label={label} signals={signals} />
    </div>
  )
}

const sidebarKey = 'sr-sidebar-collapsed'

function sidebarPreference() {
  try {
    return localStorage.getItem(sidebarKey) === 'true'
  } catch {
    return false
  }
}

function SidebarToggle({ expanded, controls, onClick, className }: {
  expanded: boolean
  controls: string
  onClick: () => void
  className: string
}) {
  return (
    <button type="button" aria-expanded={expanded} aria-controls={controls} onClick={onClick}
      className={`rounded px-2 py-1 text-xs text-muted hover:bg-hover hover:text-foreground ${className}`}>
      {expanded ? 'Hide pages' : 'Show pages'}
    </button>
  )
}

/**
 * The application shell: primary sections (Commodities, Equities, Macro, Crypto), the selected section's markets and
 * the selected market's areas, and global tools (search, Data Explorer, Administration) on every page. The side menu
 * lists the pages of the area in view. Sections and tools come from sections/registry.ts.
 */
export function NavShell({ catalog, freshness, reads, recoveryActions, manualAttention = 0, children }: {
  catalog: Catalog
  freshness: SourceFreshnessResponse | null | undefined
  reads: ReadState | null | undefined
  recoveryActions: number
  manualAttention?: number
  children: React.ReactNode
}) {
  const location = useLocation()
  const { navigation } = usePlugins()
  const { sections, globalTools } = navigation
  const here = navigation.locate(location.pathname)
  const { area, placement, section, market } = here
  const content = useRef<HTMLElement>(null)
  const fallbackTitle = placement?.block?.title ?? placement?.entry.label ?? area?.label ?? section?.label ?? 'Research dashboard'
  useLayoutEffect(() => {
    const main = content.current
    if (!main) return

    // Route headings can mount after lazy loading or change when data arrives.
    // Embedded routes belong to the surrounding subject page.
    function updateTitle() {
      const heading = main?.querySelector('h1:not(.embedded-route h1)')?.textContent?.trim()
      const title = `${heading || fallbackTitle} | Savytskyi Research`
      if (document.title !== title) document.title = title
    }

    updateTitle()
    const observer = new MutationObserver(updateTitle)
    observer.observe(main, { childList: true, characterData: true, subtree: true })
    return () => observer.disconnect()
  }, [fallbackTitle, location.pathname])
  const instrument = (location.pathname.startsWith('/cot/') && location.pathname.split('/')[2]) || 'wti'
  const signals: Signals = { freshness, reads, recoveryActions, catalog, instrument }
  const [collapsed, setCollapsed] = useState(sidebarPreference)
  const [mobileMenu, setMobileMenu] = useState<string | null>(null)
  const mobileOpen = mobileMenu === location.key
  const toggleSidebar = () => {
    const next = !collapsed
    setCollapsed(next)
    try {
      storePreference(sidebarKey, String(next))
    } catch {
      // The control still works for the current session when persistence is unavailable.
    }
  }
  // A link to another page opens at its top; back/forward keep the browser's scroll, and #block links scroll themselves.
  const navigationType = useNavigationType()
  useEffect(() => {
    if (navigationType === 'PUSH' && !location.hash) window.scrollTo(0, 0)
  }, [location.pathname, navigationType, location.hash])
  const header = useHeaderHeight()
  const activeEntry = placement?.entry.id ?? null
  const hasMarketRow = section && hasSelector(section)
  const hasAreaRow = market && market.areas.length > 1
  const showSidebar = area && area.sections.some((group) => group.entries.some((entry) => entryVisible(entry, catalog)))

  return (
    <div className="flex min-h-dvh flex-col bg-ink text-foreground">
      <header ref={header} className="shell-header sticky top-0 z-30 border-b border-edge bg-navigation">
        <div className="shell-global mx-auto max-w-[2200px] px-3 lg:px-5">
          <NavLink to="/" aria-label="Savytskyi Research home" className="shell-brand justify-self-start">
            <ResearchLogo />
          </NavLink>
          <nav className="shell-assets flex flex-wrap" aria-label="Asset classes">
            {sections.map((item) => (
              <ShellTab key={item.id} to={item.home} active={section?.id === item.id} label={item.label}
                node={sectionNode(item, catalog, instrument)} signals={signals} />
            ))}
          </nav>
          <PageSearch signals={signals} />
          <nav className="shell-tools flex flex-wrap" aria-label="Tools">
            {globalTools.map((tool) => (
              <ShellTab key={tool.id} to={areaLink(tool.area)} active={here.tool?.id === tool.id} label={tool.label}
                node={areaNode(tool.area, catalog, instrument)} signals={signals}>
                {tool.id === 'admin' ? <RecoveryBadge count={recoveryActions} /> : null}
              </ShellTab>
            ))}
          </nav>
        </div>
        {hasMarketRow ? (
          <div className="border-t border-edge">
            <nav className="shell-level mx-auto flex max-w-[2200px] flex-wrap px-3 lg:px-5"
              aria-label={`${section.label}: ${(section.marketLabel ?? 'market').toLowerCase()}`}>
              {section.markets.map((item) => (
                <ShellTab key={item.id} to={item.home} active={market?.id === item.id} label={item.label}
                  node={marketNode(item, catalog, instrument)} signals={signals} />
              ))}
            </nav>
          </div>
        ) : null}
        {section && hasAreaRow ? (
          <div className="border-t border-edge">
            <nav className="shell-level mx-auto flex max-w-[2200px] flex-wrap px-3 lg:px-5"
              aria-label={`${hasMarketRow ? market.label : section.label} areas`}>
              {market.areas.map((item) => (
                <ShellTab key={item.id} to={areaLink(item)} active={area?.id === item.id} label={item.label}
                  node={areaNode(item, catalog, instrument)} signals={signals} />
              ))}
            </nav>
          </div>
        ) : null}
      </header>
      <div className="mx-auto flex w-full max-w-[2200px] flex-1">
        {showSidebar ? (
          <aside className={`hidden shrink-0 border-r border-edge bg-navigation lg:block ${collapsed ? '' : 'shell-sidebar'}`}>
            <div className="shell-aside sticky top-[var(--nav-height,44px)] max-h-[calc(100dvh-var(--nav-height,44px))] overflow-y-auto p-2">
              <SidebarToggle expanded={!collapsed} controls="desktop-pages" onClick={toggleSidebar} className="mb-1" />
              <div id="desktop-pages" hidden={collapsed}>
                <Sidebar area={area} activeEntry={activeEntry} signals={signals} onPick={() => {}} />
              </div>
            </div>
          </aside>
        ) : null}
        <main ref={content} className="research-content min-w-0 flex-1 p-content">
          {showSidebar ? (
            <div className="mb-2 lg:hidden">
              <SidebarToggle expanded={mobileOpen} controls="mobile-pages"
                onClick={() => setMobileMenu(mobileOpen ? null : location.key)} className="border border-edge" />
              <div id="mobile-pages" hidden={!mobileOpen} className="mt-2 rounded border border-edge bg-navigation p-2">
                <Sidebar area={area} activeEntry={activeEntry} signals={signals} onPick={() => setMobileMenu(null)} />
              </div>
            </div>
          ) : null}
          <Breadcrumb here={here} hash={location.hash} catalog={catalog} />
          {children}
        </main>
      </div>
      <p className="mx-auto w-full max-w-[2200px] border-t border-edge px-4 py-2 text-[10px] text-muted lg:px-5 print:hidden">
        Research context only. Heuristic labels are transparent interpretations, not trading recommendations.
      </p>
      <SyncStatusBar manualAttention={manualAttention} />
    </div>
  )
}
