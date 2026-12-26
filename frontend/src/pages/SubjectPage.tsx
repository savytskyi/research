import { PageHeader } from '../components/PageHeader'
import { usePlugins } from '../plugins/context'
import { PluginSlot } from '../plugins/PluginView'
import type { Catalog } from '../config/navigation'
import { Suspense, useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { Link, Navigate, useLocation, useParams } from 'react-router-dom'
import { areaBase, blockScore, tabVisible, type Block, type NavArea } from '../config/navigation'
import { EmbeddedRoute } from '../components/EmbeddedRoute'
import { subjectPanels } from '../components/subjectPanels'
import { LoadingState } from '../components/LoadingState'
import { PageErrorBoundary } from '../components/PageErrorBoundary'

// A subject page (/desk/<area>/<subject>, config/navigation.ts): existing routes and panels stacked as blocks, in named
// groups where the config gives them. A block mounts when it comes near the viewport and stays mounted. `#block` scrolls
// to a block; `?at=<location>` (set by the redirect from an existing URL) opens the block holding that location at
// exactly that location. The on-page index follows the block in view.

const MOUNT_MARGIN = '600px 0px'
// Height a block keeps while it loads. Without it a mounted block shrinks to its loading line, pulls the next
// placeholder into the mount margin, and every block on the page mounts (and fetches) at once.
const RESERVED_PX = 720
const RESERVE_MAX_MS = 12_000
const ALIGN_AT_MS = [150, 1200, 3000, 6000]
// Offset of a block scrolled to (scroll-mt-36) plus slack: a block whose top is above this line is the one being read.
const READING_LINE_PX = 170

function useNear(enabled: boolean) {
  const ref = useRef<HTMLElement>(null)
  const [near, setNear] = useState(enabled)
  useEffect(() => {
    if (near) return
    if (enabled) {
      setNear(true)
      return
    }
    const element = ref.current
    if (!element || typeof IntersectionObserver === 'undefined') {
      setNear(true)
      return
    }
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setNear(true)
    }, { rootMargin: MOUNT_MARGIN })
    observer.observe(element)
    return () => observer.disconnect()
  }, [enabled, near])
  return { ref, near: near || enabled }
}

/**
 * Keeps the reserved height while the block loads: until its content is that tall, or shows no loading indicator
 * (LoadingState's pulse) and has kept its height for a second; at most RESERVE_MAX_MS.
 */
function useReserved(near: boolean, content: React.RefObject<HTMLDivElement | null>) {
  const [reserved, setReserved] = useState(true)
  useEffect(() => {
    if (!near || !reserved) return
    const started = Date.now()
    let last = -1
    let steadySince = Date.now()
    const timer = setInterval(() => {
      const element = content.current
      if (!element) return
      const height = element.offsetHeight
      if (height !== last) {
        last = height
        steadySince = Date.now()
      }
      const loaded = height > 0 && !element.querySelector('.animate-pulse') && Date.now() - steadySince >= 1000
      if (height >= RESERVED_PX || loaded || Date.now() - started >= RESERVE_MAX_MS) setReserved(false)
    }, 250)
    return () => clearInterval(timer)
  }, [near, reserved, content])
  return reserved
}

/** A panel moved from Market Pulse is a disclosure there, closed until opened; on its subject page it opens on mount. */
function OpenPanel({ id }: { id: string }) {
  useEffect(() => {
    const element = document.getElementById(id)
    if (element instanceof HTMLDetailsElement && !element.open) element.open = true
  }, [id])
  return null
}

function BlockView({ block, catalog, targeted, at, visit, embeddedRoutes }: {
  block: Block;
  catalog: Catalog;
  targeted: boolean;
  at: string | null;
  visit: string;
  embeddedRoutes: ReactNode
}) {
  const { ref, near } = useNear(targeted)
  const content = useRef<HTMLDivElement>(null)
  const reserved = useReserved(near, content)
  useEffect(() => {
    if (!targeted) return
    const element = ref.current
    if (!element) return
    // Opens a collapsed panel that was linked to and scrolls to the block; blocks above it settle to their real height
    // over the next seconds, so it aligns again until the reader scrolls or types.
    const timers = ALIGN_AT_MS.map((delay, index) => setTimeout(() => {
      if (index === 0) {
        const anchor = document.getElementById(block.id)
        const details = anchor?.tagName === 'DETAILS' ? anchor as HTMLDetailsElement : anchor?.closest('details')
        if (details && !details.open) details.open = true
      }
      element.scrollIntoView({ block: 'start' })
    }, delay))
    const stop = () => {
      for (const timer of timers) clearTimeout(timer)
    }
    const events = ['wheel', 'touchstart', 'keydown', 'mousedown'] as const
    for (const name of events) window.addEventListener(name, stop, { passive: true, once: true })
    return () => {
      stop()
      for (const name of events) window.removeEventListener(name, stop)
    }
  }, [targeted, block.id, ref, visit])
  const Panel = block.kind === 'panel' ? subjectPanels[block.id] : null
  return (
    <section id={block.kind === 'route' ? block.id : undefined} data-block={block.id} ref={ref} className="scroll-mt-36" aria-label={block.title}
      style={reserved ? { minHeight: RESERVED_PX } : undefined}>
      {block.kind === 'route' && !block.id.startsWith('plugin:') ? <h3 className="mb-2 text-[11px] font-bold uppercase tracking-[0.18em] text-muted">
        {block.title}
      </h3> : <span id={`block-${block.id}`} />}
      <div ref={content}>
        <PageErrorBoundary path={block.id} title={`${block.title} could not be shown`}>
          {!near ? <div className="rounded-xl border border-dashed border-edge/60" style={{ height: RESERVED_PX - 40 }} />
            : Panel ? <Suspense fallback={<LoadingState compact />}><Panel /><OpenPanel id={block.id} /></Suspense>
            : block.kind === 'route' ? <EmbeddedRoute block={block} catalog={catalog} initial={at ?? undefined}>{embeddedRoutes}</EmbeddedRoute> : null}
        </PageErrorBoundary>
      </div>
    </section>
  )
}

/** The block whose top has passed the sticky header and index last: the block being read. */
function useCurrentBlock(page: RefObject<HTMLDivElement | null>, blockIds: string) {
  const [current, setCurrent] = useState<string | null>(null)
  useEffect(() => {
    const root = page.current
    if (!root) return
    const update = () => {
      let found: string | null = null
      for (const element of root.querySelectorAll<HTMLElement>('[data-block]')) {
        if (element.getBoundingClientRect().top <= READING_LINE_PX) found = element.dataset.block ?? null
      }
      setCurrent(found)
    }
    let frame = 0
    const onScroll = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(update)
    }
    update()
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      window.removeEventListener('scroll', onScroll)
      cancelAnimationFrame(frame)
    }
  }, [page, blockIds])
  return current
}

/** `area`: an area outside /desk (sections/), whose route names only the subject. */
export function SubjectPage({ catalog, area: given, embeddedRoutes }: { catalog: Catalog; area?: NavArea; embeddedRoutes: ReactNode }) {
  const { area: areaId, subject: subjectId } = useParams()
  const location = useLocation()
  const { navigation } = usePlugins()
  const area = given ?? navigation.areaAt(`/desk/${areaId}`)
  const subject = area?.sections.flatMap((section) => section.entries).find((entry) => entry.id === subjectId)
  const blocks = subject?.kind === 'subject' ? subject.blocks.filter((block) => block.kind === 'panel' || block.tabs.some((tab) => tabVisible(
    tab,
    catalog
  ))) : []
  const page = useRef<HTMLDivElement>(null)
  const current = useCurrentBlock(page, blocks.map(block => block.id).join(','))
  if (!area || !subject || subject.kind !== 'subject') return <Navigate to={area ? areaBase(area) : '/desk'} replace />

  const at = new URLSearchParams(location.search).get('at')
  const atPath = at ? at.split(/[?#]/)[0] : null
  const target = location.hash.replace(/^#/, '')
  // The block named in the hash, else the one holding `at`.
  const atBlock = atPath ? blocks.find((block) => block.kind === 'route' && blockScore(block, atPath) > 0) ?? null : null
  const targetId = blocks.some((block) => block.id === target) ? target : atBlock?.id ?? null
  const active = blocks.some(block => block.id === current) ? current : targetId
  // Consecutive blocks of one group share a heading.
  const groups: Array<{ name: string | null; blocks: Block[] }> = []
  for (const block of blocks) {
    const name = block.heading ?? null
    if (groups.length && groups[groups.length - 1].name === name) groups[groups.length - 1].blocks.push(block)
    else groups.push({ name, blocks: [block] })
  }

  return (
    <div ref={page} className="space-y-5">
      <PageHeader title={subject.label} subtitle={subject.description} />
      {blocks.length > 1 ? (
        <nav
          aria-label="On this page"
          className="-mx-1 flex items-center gap-x-1 gap-y-0.5 overflow-x-auto whitespace-nowrap border-b border-edge bg-ink/95 px-1 py-1.5 backdrop-blur lg:sticky lg:top-[var(--nav-height,61px)] lg:z-20 lg:flex-wrap lg:overflow-visible lg:whitespace-normal"
        >
          {groups.map((group, index) => (
            <span
              key={`${group.name}-${index}`}
              className={`flex shrink-0 items-center gap-x-1 lg:shrink lg:flex-wrap ${index ? 'border-l border-edge/70 pl-2' : ''}`}
            >
              {group.name ? <span className="mr-0.5 text-[9px] font-bold uppercase tracking-[0.16em] text-muted">{group.name}</span> : null}
              {group.blocks.map((block) => (
                <Link
                  key={block.id}
                  to={`${location.pathname}${location.search}#${block.id}`}
                  replace
                  preventScrollReset
                  aria-current={block.id === active ? 'location' : undefined}
                  className={`rounded px-1.5 py-0.5 text-[11px] ${block.id === active ? 'bg-accent/10 text-accent-text' : 'text-muted hover:bg-hover hover:text-foreground'}`}
                >
                  {block.title}
                </Link>
              ))}
            </span>
          ))}
        </nav>
      ) : null}
      {groups.map((group, index) => (
        <div key={`${group.name}-${index}`} className="space-y-5">
          {group.name ? <h2 className="border-b border-edge/70 pb-1 pt-2 text-sm font-semibold text-foreground">{group.name}</h2> : null}
          {group.blocks.map((block) => (
            // A new `at` for a block remounts it at that location.
            <BlockView key={`${block.id}|${block.id === atBlock?.id ? at : ''}`} block={block} catalog={catalog}
              targeted={block.id === targetId} at={block.id === atBlock?.id ? at : null} visit={location.key} embeddedRoutes={embeddedRoutes} />
          ))}
        </div>
      ))}
      <PluginSlot slot={`subject.${area.id}.${subject.id}`} />
    </div>
  )
}
