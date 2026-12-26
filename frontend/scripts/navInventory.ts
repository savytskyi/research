// Before/after inventory of the navigation redesign, generated from the two navigation configs so it cannot drift:
// tests/fixtures/navigation-inventory.md. tests/navigation.test.ts fails when the committed file is out of date.
// Regenerate: node --experimental-strip-types scripts/navInventory.ts --write   (from frontend/)
import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  entries, entryLink, MOVED_ANCHORS, navigation, panelPlacement, PULSE_ALIASES, redirectFor, resolvePlacement, subjectPath,
  type Block, type Placement
} from '../src/config/navigation.ts'
import { reportTabs, subnav, type ReportTab } from '../src/config/legacyNavigation.ts'
import { allAreas } from '../src/sections/registry.ts'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
export const INVENTORY_FILE = resolve(ROOT, 'tests/fixtures/navigation-inventory.md')

// What the Market Pulse summary keeps (MarketPulsePage.tsx outside the `summary ? <MovedPanels />` branch).
const PULSE_KEPT = [
  'Header: WTI chip and horizon control (short / swing / long)', 'Summary age and last-known-good notice', 'Factor overview cards',
  'Candidate signals (links to Signal monitor)', 'Portfolio risk context', 'Ranked changes', 'Upcoming catalysts', 'Confirmed releases',
  'Bull vs bear evidence', 'Readings & why they differ', 'Trading implications', 'Data quality, freshness and methodology',
  'Detailed charts: one link per moved panel, grouped by subject page (new)'
]

function classicLinks(tab: ReportTab) {
  const key = tab.section ?? (tab.group === 'fred' ? 'markets' : tab.group)
  const links = key && subnav[key] ? subnav[key] : []
  return links.some((link) => link.to === tab.to) ? links : [{ label: tab.label, to: tab.to }, ...links]
}

/** The classic tab a path belonged to: an exact classic link, else the tab whose links share its first segment. */
function classicOwner(path: string) {
  const first = path.split('/')[1] ?? ''
  for (const tab of reportTabs) if (classicLinks(tab).some((link) => link.to === path)) return tab.label
  const owners = reportTabs.filter((tab) => first && classicLinks(tab).some((link) => link.to.split('/')[1] === first))
  return owners.length === 1 ? owners[0].label : owners.map((tab) => tab.label).join(' / ') || '(not in the classic menu)'
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`

function where(placement: Placement | null) {
  if (!placement) return '—'
  return `${placement.area.label} › ${placement.entry.label}${placement.block ? ` › ${placement.block.title}` : ''}`
}

/** Where an old URL opens with the new navigation: the subject page and block (the `?at=` part is left out). */
function behaviour(path: string) {
  const target = redirectFor(path, '', '', allAreas)
  return target ? `→ \`${target.replace(/\?at=[^#]*/, '')}\`` : 'stays (standalone page)'
}

function blockLine(block: Block) {
  if (block.kind === 'panel') {
    const from = Object.entries(MOVED_ANCHORS).find(([, ids]) => ids.includes(block.id))?.[0]
    const origin = from === '/' ? 'Market Pulse' : from === '/seasonality' ? 'Seasonality' : 'new'
    return `${block.title} — panel${from ? ` moved from ${origin} (\`${from === '/' ? '' : from}#${block.id}\`)` : ' (new)'}`
  }
  const paths = block.tabs.map((tab) => `\`${tab.path}\``).join(', ')
  const owners = [...new Set(block.tabs.map((tab) => classicOwner(tab.path)))].join(', ')
  return `${block.title} — ${block.tabs.length > 1 ? `${block.tabs.length} views: ` : ''}${paths} (classic: ${owners})${block.scope ? `; also ${block.scope.map((s) => `\`${s}/…\``).join(', ')}` : ''}`
}

export function renderInventory() {
  const lines: string[] = []
  const out = (line = '') => lines.push(line)
  const subjectAreas = navigation.filter((area) => !area.utility)
  const all = entries()
  const visible = all.filter(({ area }) => !area.utility)
  const subjects = all.filter(({ entry }) => entry.kind === 'subject')
  const standalone = all.filter(({ entry }) => entry.kind === 'page')
  const classicLinkCount = new Set(reportTabs.flatMap((tab) => classicLinks(tab).map((link) => link.to))).size

  out('# Navigation redesign: before/after inventory')
  out()
  out('Generated from `frontend/src/config/legacyNavigation.ts` (before) and `frontend/src/config/navigation.ts` (after) by `frontend/scripts/navInventory.ts`; `tests/navigation.test.ts` fails when this file is out of date. The classic menu inventory is retained for route coverage.')
  out()
  out('## Summary')
  out()
  out('| | Before (classic) | After (new navigation) |')
  out('|---|---|---|')
  out(`| Top level | ${reportTabs.length} report tabs in one row | ${subjectAreas.length} subject areas + ${navigation.length - subjectAreas.length} utility areas (${navigation.filter((a) => a.utility).map((a) => a.label).join(', ')}) |`)
  out(`| Pages in the menu | ${classicLinkCount} distinct tab and section links | ${visible.length} entries in the subject areas: ${subjects.filter(({ area }) => !area.utility).length} subject pages and ${standalone.filter(({ area }) => !area.utility).length} standalone pages |`)
  out('| Market Pulse | Every detailed panel on one page | Summary with readings, evidence and links; detailed panels on their subject pages |')
  out('| Existing URLs | — | All still work. With the new navigation on they redirect to the subject page holding them; `?at=` keeps the exact path, query and fragment |')
  out()
  out('Each subject page stacks existing pages unchanged (each in its own router at its original path) and panels moved from Market Pulse or Seasonality, with an on-page index. No chart was reimplemented and none was dropped.')
  out()

  out('## Before → after, by classic tab')
  out()
  out('Every link of the classic header (report tab row and section rows) and where it lives now. "→" is where the old URL redirects.')
  out()
  out('| Classic tab | Classic link | New home | Old URL with new navigation |')
  out('|---|---|---|---|')
  for (const tab of reportTabs) {
    for (const [index, link] of classicLinks(tab).entries()) {
      out(`| ${index === 0 ? tab.label : ''} | ${link.label} \`${link.to}\` | ${where(resolvePlacement(link.to, false, allAreas))} | ${behaviour(link.to)} |`)
    }
  }
  out()

  out('## After: areas and pages')
  out()
  for (const area of navigation) {
    out(`### ${area.label}${area.utility ? ' (utility)' : ''}`)
    out()
    out(area.summary)
    out()
    for (const section of area.sections) for (const entry of section.entries) {
      const link = entryLink(area, entry)
      if (entry.kind === 'page') {
        out(`- **${entry.label}** — standalone page \`${link}\` (classic: ${classicOwner(entry.to)}). ${entry.description}`)
        continue
      }
      const owners = new Set(entry.blocks.flatMap((block) => block.kind === 'route' ? block.tabs.map((tab) => classicOwner(tab.path)) : []))
      const panels = entry.blocks.filter((block) => block.kind === 'panel').length
      out(`- **${entry.label}** — subject page \`${link}\`, ${plural(
        entry.blocks.length,
        'block'
      )} from ${plural(
        owners.size,
        'classic tab'
      )}${panels ? ` and ${plural(
        panels,
        'moved panel'
      )}` : ''}${area.utility && area.id === 'explorer' ? ' (second placement: old URLs open the primary home)' : ''}`)
      for (const block of entry.blocks) out(`  - ${blockLine(block)}`)
    }
    out()
  }

  out('## Consolidated pages')
  out()
  out('Subject pages that combine pages from more than one classic tab, or that receive moved panels. "Views" counts the existing pages (tabs of a block) shown on the page.')
  out()
  out('| Subject page | Views | Combines classic tabs | Moved panels |')
  out('|---|---|---|---|')
  const intact: string[] = []
  for (const { area, entry } of subjects) {
    if (entry.kind !== 'subject' || area.utility) continue
    const owners = [...new Set(entry.blocks.flatMap((block) => block.kind === 'route' ? block.tabs.map((tab) => classicOwner(tab.path)) : []))]
    const panels = entry.blocks.filter((block) => block.kind === 'panel').map((block) => block.title)
    const views = entry.blocks.reduce((sum, block) => sum + (block.kind === 'route' ? block.tabs.length : 0), 0)
    if (owners.length <= 1 && !panels.length) {
      intact.push(`${area.label} › ${entry.label} (${owners[0]}, ${plural(views, 'view')})`)
      continue
    }
    out(`| ${area.label} › ${entry.label} | ${views} | ${owners.join(', ') || '—'} | ${panels.join(', ') || '—'} |`)
  }
  out()
  if (intact.length) {
    out(`Pages from a single classic tab, kept together without moved panels: ${intact.join('; ')}.`)
    out()
  }

  out('## Remaining standalone pages')
  out()
  out('| Page | URL | Why it is not combined |')
  out('|---|---|---|')
  for (const { area, entry } of standalone) if (entry.kind === 'page') out(`| ${area.label} › ${entry.label} | \`${entry.to}\` | ${entry.why} |`)
  out()

  out('## Market Pulse split')
  out()
  out('With the new navigation, Market Pulse keeps:')
  out()
  for (const item of PULSE_KEPT) out(`- ${item}`)
  out()
  out('Panels moved off Market Pulse and Seasonality (old anchors such as `/#global-balance` redirect to the panel):')
  out()
  out('| Panel | Old location | New home |')
  out('|---|---|---|')
  for (const [page, ids] of Object.entries(MOVED_ANCHORS)) for (const id of ids) {
    const placement = panelPlacement(id)
    out(`| ${placement?.block.title ?? id} | \`${page === '/' ? '' : page}#${id}\` | ${placement ? `${placement.area.label} › ${placement.entry.label} (\`${subjectPath(
      placement.area,
      placement.entry
    )}#${id}\`)` : '—'} |`)
  }
  for (const [anchor, to] of Object.entries(PULSE_ALIASES)) {
    out(`| Speculative oil positioning (same component as the COT overview) | \`#${anchor}\` | ${where(resolvePlacement(
      to.split('#')[0],
      false
    ))} (\`${to}\`) |`)
  }
  out()

  out('## Routes outside the classic menu')
  out()
  out('Deep links and parameterised routes, and where each opens. For a parameterised route, values listed in the navigation open their subject page (`/eia/cushing` → US inventories); the row shows where any other value opens.')
  out()
  out('| Route | Home |')
  out('|---|---|')
  const classic = new Set(reportTabs.flatMap((tab) => classicLinks(tab).map((link) => link.to)))
  const routes = [...readFileSync(resolve(ROOT, 'src/routes.tsx'), 'utf8').matchAll(/<Route path="([^"]+)" element=\{<(\w+)/g)]
  for (const [, path, element] of routes) {
    if (path === '*' || path.startsWith('/desk') || classic.has(path) || element === 'RouteRedirect') continue
    out(`| \`${path}\` | ${where(resolvePlacement(path.replace(/:[^/]+/g, 'x')))} |`)
  }
  out()

  out('## Read state and change dots')
  out()
  out('- Embedded pages keep their own path as read-tracking page (their router runs at the original URL), so their chart read state and change dots carry over unchanged.')
  out('- Panels moved off Market Pulse and Seasonality track reads on their subject page. A changed chart there shows as unread once; nothing is marked read that was not seen.')
  out('- Menu dots aggregate the same sources as the classic tabs (`config/changeSources.ts`); the test suite checks every classic source entry is shown.')
  out()
  return lines.join('\n')
}

if (process.argv.includes('--write')) {
  writeFileSync(INVENTORY_FILE, renderInventory())
  console.log(`wrote ${INVENTORY_FILE}`)
} else if (import.meta.url === `file://${process.argv[1]}`) {
  process.stdout.write(renderInventory())
}
