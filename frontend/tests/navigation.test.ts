import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import {
  entries, entryPages, matchScore, MOVED_ANCHORS, navigation, panelPlacement, PULSE_ALIASES, PULSE_MOVED, redirectFor, resolvePlacement,
  routeSources, searchEntries, splitLocation, subjectPath, type PanelBlock, type RouteBlock
} from '../src/config/navigation.ts'
import { CHART_CONFIG_VERSION, decodeChartConfig, encodeChartConfig } from '@savytskyi/charts/core/config'
import { reportTabs, subnav } from '../src/config/legacyNavigation.ts'
import { sectionSources, tabSources } from '../src/config/changeSources.ts'
import { INVENTORY_FILE, renderInventory } from '../scripts/navInventory.ts'
import { allAreas } from '../src/sections/registry.ts'

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '../src')
const read = (path: string) => readFileSync(resolve(SRC, path), 'utf8')

const classicLinks = [...reportTabs.map((tab) => tab.to), ...Object.values(subnav).flat().map((link) => link.to)]
const routeBlocks = () => entries().flatMap(({ area, entry }) => entry.kind === 'subject'
  ? entry.blocks.filter((block): block is RouteBlock => block.kind === 'route').map((block) => ({ area, entry, block })) : [])
const panelBlocks = () => entries().flatMap(({ area, entry }) => entry.kind === 'subject'
  ? entry.blocks.filter((block): block is PanelBlock => block.kind === 'panel').map((block) => ({ area, entry, block })) : [])

test('area, entry and block ids are unique', () => {
  const unique = (ids: string[], what: string) => assert.equal(new Set(ids).size, ids.length, what)
  unique(navigation.map((area) => area.id), 'areas')
  unique(entries().map(({ entry }) => entry.id), 'entries')
  for (const { entry } of entries()) if (entry.kind === 'subject') unique(entry.blocks.map((block) => block.id), entry.id)
})

test('every classic tab and section link has a primary place in the new navigation', () => {
  // The classic menu also links the Natural gas pages, which live in another commodity's areas (sections/).
  const paths = [...new Set(classicLinks)]
  const missing = paths.filter((to) => {
    const placement = resolvePlacement(to, false, allAreas)
    return !placement || (placement.entry.kind === 'page' ? placement.entry.to !== to : !placement.block?.tabs.some((tab) => tab.path === to))
  })
  assert.deepEqual(missing, [])
})

test('every app route resolves to a navigation entry', () => {
  const paths = [...read('routes.tsx').matchAll(/<Route path="([^"]+)"/g)].map((match) => match[1]).filter((path) => path !== '*' && !path.startsWith('/desk') && path !== '/plugins/:pluginId/:pageId')
  assert.ok(paths.length > 40)
  const unresolved = paths.map((path) => path.replace(/:[^/]+/g, 'x')).filter((path) => !resolvePlacement(path))
  assert.deepEqual(unresolved, [])
})

test('an existing route has one primary home: one standalone entry or one primary block lists it', () => {
  const owners = new Map<string, string[]>()
  const add = (path: string, owner: string) => owners.set(path, [...(owners.get(path) ?? []), owner])
  for (const { entry } of entries()) if (entry.kind === 'page') add(entry.to, entry.id)
  for (const { entry, block } of routeBlocks()) if (!block.secondary) for (const tab of block.tabs) add(tab.path, `${entry.id}/${block.id}`)
  const shared = [...owners].filter(([, list]) => list.length > 1)
  assert.deepEqual(shared, [])
  // Every route shown in a block resolves back to that block (no other block's scope captures it).
  for (const { entry, block } of routeBlocks()) {
    if (block.secondary) continue
    for (const tab of block.tabs) {
      const placement = resolvePlacement(tab.path, false)
      assert.equal(`${placement?.entry.id}/${placement?.block?.id}`, `${entry.id}/${block.id}`, tab.path)
    }
  }
  // Data Explorer includes second placements for other asset sections.
  for (const { block } of routeBlocks()) if (block.secondary) for (const tab of block.tabs) {
    assert.ok(resolvePlacement(tab.path, false, allAreas), tab.path)
  }
})

test('change dots keep their sources: every classic source map entry is shown, every embedded route has sources', () => {
  const shown = new Set([...entries(allAreas).flatMap(({ area, entry }) => entryPages(area, entry).map((leaf) => leaf.page))])
  const missing = [...Object.keys(tabSources), ...Object.keys(sectionSources)].filter((to) => !shown.has(to))
  assert.deepEqual(missing, [])
  // Market Intelligence pages read their own database and have never shown dots in the classic menu either.
  const unmapped = routeBlocks().flatMap(({ block }) => block.tabs)
    .filter((tab) => !tab.sources && !(tab.path in tabSources) && !(tab.path in sectionSources) && !tab.path.startsWith('/market-intelligence/'))
    .map((tab) => tab.path)
  assert.deepEqual(unmapped, [])
  assert.deepEqual(routeSources('/eia/cushing'), ['eia_weekly'])
  assert.deepEqual(routeSources('/eia/padd3'), ['eia_weekly'])
})

test('every panel removed from Market Pulse or Seasonality has exactly one home on a subject page', () => {
  const placed = panelBlocks().map(({ block }) => block.id)
  assert.equal(new Set(placed).size, placed.length)
  for (const ids of Object.values(MOVED_ANCHORS)) for (const id of ids) assert.ok(panelPlacement(id), id)
})

test('every detailed Market Pulse panel has a subject page', () => {
  for (const id of PULSE_MOVED) assert.ok(panelPlacement(id), id)
  assert.ok(PULSE_ALIASES['speculative-oil-positioning'].startsWith('/cot#'))
})

test('the build/draw chart is placed under US inventories', () => {
  assert.equal(panelPlacement('inventory-build-draw')?.entry.id, 'us-inventories')
})

test('with the new navigation, existing URLs open their subject page at the same location', () => {
  assert.equal(redirectFor('/eia/cushing'), `/desk/fundamentals/us-inventories?at=${encodeURIComponent('/eia/cushing')}#eia-stocks`)
  assert.equal(redirectFor('/cot/brent/managed-money', '?report=combined'),
    `/desk/financial/positioning?at=${encodeURIComponent('/cot/brent/managed-money?report=combined')}#cot-views`)
  assert.equal(
    redirectFor('/energy/countries/DE/trade'),
    `/desk/fundamentals/countries?at=${encodeURIComponent('/energy/countries/DE/trade')}#energy-countries`
  )
  assert.equal(redirectFor('/catalysts/eia-wpsr'), `/desk/intelligence/events?at=${encodeURIComponent('/catalysts/eia-wpsr')}#catalysts`)
  assert.equal(redirectFor('/options-flow/sync'), `/desk/admin/collection?at=${encodeURIComponent('/options-flow/sync')}#options-sync`)
  assert.equal(
    redirectFor('/market-intelligence/physical'),
    `/desk/physical/disruptions?at=${encodeURIComponent('/market-intelligence/physical')}#observations`
  )
  // Moved Pulse anchors open the panel; the positioning anchor opens the COT overview.
  assert.equal(redirectFor('/', '', '#global-balance'), '/desk/fundamentals/global-balance#global-balance')
  assert.equal(redirectFor('/', '', '#international-inventories'), '/desk/fundamentals/global-inventories#international-inventories')
  assert.equal(redirectFor('/', '', '#speculative-oil-positioning'),
    `/desk/financial/positioning?at=${encodeURIComponent('/cot#speculative-oil-positioning')}#cot-overview`)
  const positioning = '?report=combined&coverage=all&market=brent&chart=change'
  assert.equal(redirectFor('/', positioning, '#speculative-oil-positioning'),
    `/desk/financial/positioning?at=${encodeURIComponent(`/cot${positioning}#speculative-oil-positioning`)}#cot-overview`)
  assert.equal(redirectFor('/seasonality', '', '#inventory-build-draw'), '/desk/fundamentals/us-inventories#inventory-build-draw')
  // Former standalone pages now combined into subject pages.
  const into = (path: string, subject: string, block: string) => assert.equal(redirectFor(path), `${subject}?at=${encodeURIComponent(path)}#${block}`, path)
  into('/oil-market', '/desk/overview/assessment', 'oil-market')
  into('/oil-market/evidence/wti_spot', '/desk/overview/assessment', 'oil-market')
  into('/supply-demand', '/desk/fundamentals/global-balance', 'supply-demand')
  into('/opec', '/desk/fundamentals/production', 'opec')
  into('/seasonality', '/desk/research/price-studies', 'seasonality')
  into('/data-sources', '/desk/admin/collection', 'data-sources')
  into('/eia/refinery-inputs', '/desk/fundamentals/demand', 'eia-refinery')
  // Standalone pages, subject pages and routes with no primary home stay where they are.
  for (const path of ['/', '/what-changed', '/inventories', '/signals', '/data-recovery', '/eia/unknown', '/energy/other', '/desk/financial/prices']) {
    assert.equal(redirectFor(path), null, path)
  }
  // Every redirect target is a subject page that resolves to the block holding the location.
  for (const to of classicLinks) {
    const target = redirectFor(to)
    if (!target) continue
    const placement = resolvePlacement(target.split(/[?#]/)[0])
    assert.ok(placement?.entry.kind === 'subject', to)
    const block = target.split('#')[1]
    assert.ok(placement.entry.kind === 'subject' && placement.entry.blocks.some((item) => item.id === block), `${to} -> ${target}`)
  }
})

test('chart share links restore all builder options inside Data Explorer', () => {
  const config = {
    version: CHART_CONFIG_VERSION, id: 'shared-chart', title: 'WTI & Cushing', kind: 'timeseries', range: '1Y',
    series: [{ dataset: 'futures:CL:1d', field: 'close', transform: 'change', axis: 'right', style: 'area' }],
    brush: true
  } as const
  const chart = { ...config, series: [...config.series] }
  const query = `?c=${encodeChartConfig(chart)}`
  for (const path of ['/charts', '/desk/explorer/sources']) {
    const [page, search, hash] = splitLocation(redirectFor(path, query, '', allAreas) ?? '')
    assert.equal(page, '/desk/explorer/sources')
    assert.equal(hash, '#charts')
    const [innerPage, innerSearch] = splitLocation(new URLSearchParams(search).get('at') ?? '')
    assert.equal(innerPage, '/charts')
    assert.deepEqual(decodeChartConfig(new URLSearchParams(innerSearch).get('c') ?? ''), { ok: true, config: chart })
  }
})

test('diesel crack bookmarks pass the variant to Pricing and preserve its other filters', () => {
  for (const variant of ['spot_wti', 'spot_brent']) {
    const query = `?series=wti_m1_m2&crack=${variant}`
    const [page, search, hash] = splitLocation(redirectFor('/pricing', query, '#diesel-crack', allAreas) ?? '')
    assert.equal(page, '/desk/financial/prices')
    assert.equal(hash, '#pricing')
    assert.equal(new URLSearchParams(search).get('at'), `/pricing${query}#diesel-crack`)
  }
})

test('paths resolve to their home, subject pages to their subject', () => {
  const cases: Record<string, string> = {
    '/': 'market-pulse', '/oil-market/evidence/wti_spot': 'assessment', '/cot/brent/managed-money': 'positioning',
    '/cot': 'positioning', '/energy': 'global-balance', '/energy/countries/DE/trade': 'countries',
    '/energy/gas-lng/facilities/zeebrugge': 'gas-long-term', '/energy/shipping/tanker-activity': 'shipping', '/eia/padd3': 'us-inventories',
    '/eia/refinery-utilization': 'demand', '/eia/exports': 'trade', '/eia/gasoline-demand': 'demand', '/jodi/country/DE': 'countries',
    '/options-flow': 'options', '/options-flow/portfolio': 'risk', '/rigs': 'production', '/model': 'signal-research',
    '/desk/financial/prices': 'prices', '/inventories/': 'inventory-intel'
  }
  for (const [path, id] of Object.entries(cases)) assert.equal(resolvePlacement(path)?.entry.id, id, path)
  assert.equal(resolvePlacement('/energy/unlisted')?.block?.id, 'explore-energy')
  assert.equal(resolvePlacement('/energy/unlisted', false), null)
  assert.equal(matchScore('/cot/*/extremes', '/cot/ice-wti/extremes'), 1003)
})

test('pages are consolidated: few entries, no single-view subject, and only deliberate standalone pages', () => {
  const visible = entries().filter(({ area }) => !area.utility)
  // 32 classic report tabs (and 70+ section links) become 26 entries in seven subject areas, plus three utility areas.
  assert.equal(reportTabs.length, 32)
  assert.ok(visible.length <= 26, `${visible.length} entries`)
  for (const { entry } of entries()) {
    if (entry.kind === 'page') {
      assert.ok(entry.why.length > 20, `${entry.id}: say why it stays standalone`)
      continue
    }
    const views = entry.blocks.reduce((sum, block) => sum + (block.kind === 'panel' ? 1 : block.tabs.length), 0)
    assert.ok(views > 1, `${entry.id} holds a single view`)
  }
  // Every section of an area holds more than one entry, or is the area's only section.
  for (const area of navigation) for (const section of area.sections) {
    const providerSettings = area.id === 'admin' && section.id === 'settings'
    assert.ok(section.entries.length > 1 || area.sections.length === 1 || providerSettings, `${area.id}/${section.id} has one entry`)
  }
  const standalone = entries().filter(({ entry }) => entry.kind === 'page').map(({ entry }) => entry.id)
  assert.deepEqual(standalone, ['market-pulse', 'what-changed', 'inventory-intel', 'signals',
    'quantlab', 'quantlab-signals', 'quantlab-strategies', 'quantlab-backtests', 'quantlab-library', 'quantlab-saved', 'plugins', 'appearance', 'provider-settings', 'application-settings', 'ai-settings', 'storage', 'volatility-collection', 'data-recovery'])
  assert.equal(panelPlacement('physical-confirmation')?.entry.id, 'assessment')
  assert.equal(subjectPath(navigation[0], navigation[0].sections[0].entries[2]), '/desk/overview/assessment')
})

test('search matches entries, blocks and tabs', () => {
  const ids = (query: string) => searchEntries(query).map(({ entry }) => entry.id)
  assert.ok(ids('cushing').includes('us-inventories'))
  assert.ok(ids('diesel crack').includes('prices'))
  assert.ok(ids('gamma').includes('options'))
  assert.ok(ids('managed money').includes('positioning'))
  assert.ok(ids('hedger').includes('positioning-studies'))
  assert.deepEqual(ids('   '), [])
  assert.deepEqual(ids('cushing zzz'), [])
})

test('the before/after inventory (tests/fixtures/navigation-inventory.md) matches the navigation configs', () => {
  const doc = renderInventory()
  // Every classic link appears in it with a home.
  for (const to of classicLinks) assert.ok(doc.includes(`\`${to}\` |`), to)
  assert.equal(readFileSync(INVENTORY_FILE, 'utf8'), doc, 'regenerate: node --experimental-strip-types scripts/navInventory.ts --write')
})

test('a subject page shows each named group once, as consecutive blocks', () => {
  for (const { entry } of entries()) {
    if (entry.kind !== 'subject') continue
    const runs = entry.blocks.map((block) => block.heading ?? '').filter((name, index, all) => index === 0 || name !== all[index - 1])
    const named = runs.filter(Boolean)
    assert.equal(new Set(named).size, named.length, `${entry.id}: ${runs.join(' | ')}`)
    // Either every block is in a group or none is (no stray block under the previous group's heading).
    assert.ok(named.length === 0 || runs.every(Boolean), entry.id)
  }
})
