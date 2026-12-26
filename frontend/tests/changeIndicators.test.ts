import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { chartKey, chartRevision, chartUnread, nodeChanged, pageKey, pageUnread, unreadSources, withReads, type ReadState } from '../src/lib/changeIndicators.ts'
import { automatedBrowser, visibleEnough } from '../src/lib/chartReads.ts'
import { sectionSources, tabSources } from '../src/config/changeSources.ts'
import { reportTabs, subnav } from '../src/config/legacyNavigation.ts'
import type { SourceFreshness, SourceFreshnessResponse } from '../shared/types/dataSources.ts'

const NOW = Date.parse('2026-11-06T12:00:00Z')
const HOUR = 3_600_000
const iso = (ms: number) => new Date(ms).toISOString()

function source(id: string, lastUpdated: string | null, revision = lastUpdated ? 1 : 0): SourceFreshness {
  return {
    id, name: id, publisher: null, url: null, release: null, health: 'current', data_through: null,
    last_updated: lastUpdated, last_updated_basis: null, revision, publication: null,
    collection: { rule: null, state: null, last_check: null, next_check: null, last_success: null }
  }
}

function response(...items: SourceFreshness[]): SourceFreshnessResponse {
  return { generated_at: iso(NOW), sources: Object.fromEntries(items.map((item) => [item.id, item])), catalog: { 'GIE AGSI': ['gie'] } }
}

const DATA = response(
  source('eia_weekly', iso(NOW - 2 * HOUR), 7),       // revised two hours ago
  source('cftc_cot', iso(NOW - 6 * 24 * HOUR), 4),    // last changed six days ago; later syncs stored nothing new
  source('gie', iso(NOW - 30 * 60_000), 2),
  source('opec', null)                                 // no change ever seen
)

test('a chart revision is the newest change among its sources, with each source revision', () => {
  const revision = chartRevision(DATA, ['cftc_cot', 'eia_weekly', 'missing'])
  assert.equal(revision.at, iso(NOW - 2 * HOUR))
  assert.deepEqual(revision.sources, { cftc_cot: 4, eia_weekly: 7 })
  assert.equal(chartRevision(DATA, [], ['GIE AGSI']).at, iso(NOW - 30 * 60_000))
  assert.deepEqual(chartRevision(null, ['eia_weekly']), { at: null, sources: {} })
})

// Read tracking started when eia_weekly was at 6 and cftc_cot at 4; one EIA chart was since viewed at 7.
const READS: ReadState = {
  baseline: { eia_weekly: 6, cftc_cot: 4, gie: 2 },
  charts: { '/eia/overview|eia_weekly|0': { page: '/eia/overview', seen: { eia_weekly: 7 } } },
  pages: { '/eia/overview': [{ key: '/eia/overview|eia_weekly|0', sources: ['eia_weekly'] }, { key: '/eia/overview|eia_weekly|1', sources: ['eia_weekly'] }] }
}

test('a chart is unread while a source revision is above the one viewed on it', () => {
  const eia = chartRevision(DATA, ['eia_weekly'])
  assert.equal(chartUnread(eia, READS, '/eia/overview|eia_weekly|0'), false)   // viewed at 7
  assert.equal(chartUnread(eia, READS, '/eia/overview|eia_weekly|1'), true)    // same data, never on screen
  assert.equal(chartUnread(chartRevision(DATA, ['cftc_cot']), READS, '/cot|cftc_cot|0'), false)  // unchanged since the baseline
  assert.equal(chartUnread(chartRevision(DATA, ['opec']), READS, '/opec|opec|0'), false)         // revision 0
  // A newer revision arriving after the view makes it unread again.
  const newer = chartRevision(response(source('eia_weekly', iso(NOW), 8)), ['eia_weekly'])
  assert.equal(chartUnread(newer, READS, '/eia/overview|eia_weekly|0'), true)
  assert.deepEqual(unreadSources({ eia_weekly: 8, cftc_cot: 4 }, READS, '/eia/overview|eia_weekly|0'), ['eia_weekly'])
  // No read state (loading or unavailable) or no key yet: no dot rather than a false one.
  assert.equal(chartUnread(eia, undefined, 'x'), false)
  assert.equal(chartUnread(eia, null, 'x'), false)
  assert.equal(chartUnread(eia, READS, null), false)
})

test('acknowledgements merge without ever lowering a viewed revision', () => {
  const merged = withReads(READS, [
    { key: '/eia/overview|eia_weekly|0', page: '/eia/overview', seen: { eia_weekly: 5 } },
    { key: '/eia/overview|eia_weekly|1', page: '/eia/overview', seen: { eia_weekly: 7 } }
  ])
  assert.equal(merged.charts['/eia/overview|eia_weekly|0'].seen.eia_weekly, 7)
  assert.equal(merged.charts['/eia/overview|eia_weekly|1'].seen.eia_weekly, 7)
  assert.equal(READS.charts['/eia/overview|eia_weekly|1'], undefined, 'input not mutated')
})

test('a page is unread until every chart on it was viewed; parents follow their children', () => {
  assert.equal(pageUnread(DATA, READS, '/eia/overview', ['eia_weekly']), true)
  const viewed = withReads(READS, [{ key: '/eia/overview|eia_weekly|1', page: '/eia/overview', seen: { eia_weekly: 7 } }])
  assert.equal(pageUnread(DATA, viewed, '/eia/overview', ['eia_weekly']), false)
  // A chart mounted now but never stored still counts.
  assert.equal(pageUnread(DATA, viewed, '/eia/overview', ['eia_weekly'], [{ key: '/eia/overview|eia_weekly|2', sources: ['eia_weekly'] }]), true)
  // A page never viewed: its declared sources against the baseline.
  assert.equal(pageUnread(DATA, READS, '/eia/cushing', ['eia_weekly']), true)
  assert.equal(pageUnread(DATA, READS, '/cot/wti/positioning', ['cftc_cot']), false)
  // Once a page's charts are known, a declared source none of them shows counts for nothing: it could never be read.
  assert.equal(pageUnread(DATA, viewed, '/eia/overview', ['eia_weekly', 'gie']), false)   // gie at baseline 2
  assert.equal(pageUnread(response(source('eia_weekly', iso(NOW), 7), source('gie', iso(NOW), 3)), viewed, '/eia/overview', ['eia_weekly', 'gie']), false)
  // A page never viewed (no chart known) still lights from it.
  assert.equal(pageUnread(response(source('gie', iso(NOW), 3)), viewed, '/energy/gas-lng', ['gie']), true)
  // Charts without sources (hand-built studies, `inputs`) are not charts the page waits for.
  assert.equal(pageUnread(response(source('gie', iso(NOW), 3)), viewed, '/energy/gas-lng', ['gie'], [{ key: 'study', sources: [] }]), true)

  const tab = { children: [
      {
        page: '/cot/wti/positioning',
        sources: ['cftc_cot']
      },
      { children: [
          {
            page: '/opec',
            sources: ['opec']
          },
          {
            page: '/eia/overview',
            sources: ['eia_weekly']
          }
        ] }
    ] }
  assert.equal(nodeChanged(DATA, READS, tab), true)
  assert.equal(nodeChanged(DATA, viewed, tab), false)
  assert.equal(nodeChanged(DATA, READS, tab.children[0]), false)
  assert.equal(nodeChanged(undefined, READS, tab), false)
  assert.equal(nodeChanged(DATA, undefined, tab), false)
  assert.equal(nodeChanged(DATA, READS, { sources: ['eia_weekly'] }), false, 'no page, nothing to read')
  assert.equal(nodeChanged(DATA, viewed, tab, (page) => page === '/eia/overview' ? [{ key: 'new', sources: ['eia_weekly'] }] : []), true)
})

test('chart keys number same-source charts per page and stay within the stored key limit', () => {
  assert.equal(chartKey('/eia/overview', ['eia_weekly'], [], 0), '/eia/overview|eia_weekly|0')
  assert.equal(chartKey('/energy/gas-lng', [], ['GIE AGSI'], 1), '/energy/gas-lng|@GIE%20AGSI|1')
  const long = chartKey('/energy/trade', Array.from({ length: 40 }, (_, i) => `source_${i}`), [], 2)
  assert.ok(long.length <= 300 && /^\/energy\/trade\|#\w+\|2$/.test(long), long)
  assert.equal(pageKey('/eia/overview/'), '/eia/overview')
  assert.equal(pageKey('/'), '/')
})

test('only a visible-enough chart in a non-automated browser can be read', () => {
  assert.equal(visibleEnough({ width: 400, height: 300 }, { width: 400, height: 160 }, 900), true)
  assert.equal(visibleEnough({ width: 400, height: 300 }, { width: 400, height: 100 }, 900), false)
  assert.equal(visibleEnough({ width: 400, height: 3000 }, { width: 400, height: 400 }, 900), true)   // taller than the viewport
  assert.equal(visibleEnough({ width: 0, height: 0 }, { width: 0, height: 0 }, 900), false)          // collapsed / display:none
  assert.equal(automatedBrowser({ webdriver: true, userAgent: 'Mozilla/5.0 Chrome/131.0' }), true)
  assert.equal(automatedBrowser({ webdriver: false, userAgent: 'Mozilla/5.0 (Macintosh) HeadlessChrome/131.0' }), true)
  assert.equal(automatedBrowser({ webdriver: false, userAgent: 'Mozilla/5.0 (Macintosh) Chrome/131.0 Safari/537.36' }), false)
})

// --------------------------------------------------------------------------- navigation map vs the charts
const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '../src')
const ROOT = resolve(SRC, '../..')

function moduleFile(path: string) {
  for (const suffix of ['.tsx', '.ts', '/index.tsx', '/index.ts']) if (existsSync(path + suffix)) return path + suffix
  return null
}

/** Static source ids declared by charts in ``file`` and every local module it imports. */
function declaredSources(file: string, seen = new Set<string>(), ids = new Set<string>()) {
  if (seen.has(file)) return ids
  seen.add(file)
  const text = readFileSync(file, 'utf8')
  for (const match of text.matchAll(/sources(?:=\{|:\s*)\[([^\]]*)\]/g)) for (const id of match[1].matchAll(/'(\w+)'/g)) ids.add(id[1])
  for (const match of text.matchAll(/from\s+'(\.[^']+)'/g)) {
    const next = moduleFile(resolve(dirname(file), match[1]))
    // Another page imported for shared components is a route of its own, with its own entry.
    if (next && !next.endsWith('changeSources.ts') && !next.startsWith(resolve(SRC, 'pages') + '/')) declaredSources(next, seen, ids)
  }
  return ids
}

/** Route path -> page module, from routes.tsx. */
function routes() {
  const app = readFileSync(resolve(SRC, 'routes.tsx'), 'utf8')
  const modules = Object.fromEntries([...app.matchAll(/const (\w+) = lazy\(\(\) => import\('\.\/pages\/(\w+)'\)/g)].map(([, name, file]) => [name, file]))
  return [...app.matchAll(/<Route path="([^"]+)" element=\{<(\w+) \/>\}/g)]
    .filter(([, , name]) => modules[name])
    .map(([, path, name]) => ({ path, file: moduleFile(resolve(SRC, 'pages', modules[name]))! }))
}

const SUBNAV_PREFIX = ['/energy', '/options-flow', '/eia', '/cot', '/jodi', '/rigs', '/markets', '/model', '/market-intelligence']

test('every chart source on a page is in its tab or section map', () => {
  const pages = routes()
  for (const [to, declared] of Object.entries(tabSources)) {
    const page = pages.find((route) => route.path === to)
    assert.ok(page, `no route for tab ${to}`)
    const charts = declaredSources(page.file)
    const missing = [...charts].filter((id) => !declared.includes(id))
    assert.deepEqual(missing, [], `tab ${to} is missing chart sources`)
    // A listed source no chart on the page declares would light the tab before the page is first viewed and then
    // count for nothing; keep the lists exact.
    // The shared Event Studies page selects its source list at runtime for petroleum and macro releases.
    const extra = to === '/event-studies' ? [] : declared.filter((id) => !charts.has(id))
    assert.deepEqual(extra, [], `tab ${to} lists sources none of its charts show`)
  }
  for (const prefix of SUBNAV_PREFIX) {
    const declared = new Set(Object.entries(sectionSources).filter(([to]) => to.startsWith(prefix + '/') || to === prefix).flatMap(([, ids]) => ids))
    const files = new Set(pages.filter((route) => route.path === prefix || route.path.startsWith(prefix + '/')).map((route) => route.file))
    assert.ok(files.size, `no pages under ${prefix}`)
    const missing = [...files].flatMap((file) => [...declaredSources(file)]).filter((id) => !declared.has(id))
    assert.deepEqual([...new Set(missing)], [], `sections under ${prefix} are missing chart sources`)
  }
})

test('every navigation entry is mapped and names registry sources', () => {
  for (const { to } of reportTabs) {
    assert.ok(to in tabSources || SUBNAV_PREFIX.some((prefix) => to.startsWith(prefix)), `tab ${to} has no change sources`)
  }
  // Market Intelligence pages read their own database and show no dots.
  const links = Object.entries(subnav).flatMap(([section, items]) => section === 'market-intelligence' ? [] : items)
  for (const { to } of links) assert.ok(to in sectionSources, `section ${to} has no change sources`)
  const registry = new Set((JSON.parse(readFileSync(
    resolve(
      ROOT,
      'config/data_sources.json'
    ),
    'utf8'
  )) as { sources: Array<{ id: string }> }).sources.map((item) => item.id))
  for (const [to, ids] of Object.entries({ ...tabSources, ...sectionSources })) {
    for (const id of ids) assert.ok(registry.has(id), `${to}: unknown source ${id}`)
  }
})
