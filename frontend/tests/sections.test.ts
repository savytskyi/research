import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { areaBase, entries, entryLink, navigation, page, resolvePlacement, route, subject, subjectPath, tab, type NavArea, type RouteBlock } from '../src/config/navigation.ts'
import { allAreas, createRegistry, globalTools, locate, placementOf, redirectOf, searchAll, sections } from '../src/sections/registry.ts'
import type { AssetSection } from '../src/sections/types.ts'

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '../src')
const appRoutes = [...readFileSync(
  resolve(
    SRC,
    'routes.tsx'
  ),
  'utf8'
).matchAll(/<Route path="([^"]+)"/g)].map((match) => match[1]).filter((path) => path !== '*')
const where = (path: string) => {
  const here = locate(path)
  return [here.section?.id ?? '-', here.market?.id ?? '-', here.tool?.id ?? '-'].join('/')
}

test('Options is the fifth primary section and Market Depth remains accessible', () => {
  assert.deepEqual(sections.map((section) => section.label), ['Commodities', 'Equities', 'Macro', 'Crypto', 'Options', 'Market Depth', 'AI Research'])
  assert.deepEqual(globalTools.map((tool) => tool.label), ['Data Explorer', 'QuantLab', 'Administration'])
  assert.equal(sections[0].markets[0].label, 'Oil')
  assert.ok(sections[0].markets.some((market) => market.id === 'natural-gas'))
})

test('Commodities › Oil is the existing navigation, unchanged and in order', () => {
  const oil = sections[0].markets[0]
  assert.deepEqual(oil.areas, navigation.filter((area) => !area.utility))
  assert.equal(oil.home, '/')
  assert.ok(oil.areas.every((area) => !area.base), 'Oil areas stay at /desk/<area>')
  assert.deepEqual(allAreas.slice(0, navigation.length - globalTools.length), navigation.filter((area) => !area.utility), 'Oil areas come first, so ties resolve as before')
})

test('each section keeps its pages under its own home, so sections never claim each other\'s URLs', () => {
  const under = (home: string, path: string) => path === home || path.startsWith(home + '/')
  for (const section of sections) {
    for (const market of section.markets) {
      if (section.id === 'commodities' && market.id === 'oil') continue  // the existing dashboard keeps its URLs
      for (const area of market.areas) assert.ok(area.base && under(section.home, area.base), `${section.id}: area ${area.id} base ${area.base}`)
      assert.ok(under(section.home, market.home), `${section.id}: market ${market.id} home ${market.home}`)
    }
    for (const item of section.routes ?? []) assert.ok(under(section.home, item.path), `${section.id}: route ${item.path}`)
  }
  assert.equal(new Set(sections.map((section) => section.id)).size, sections.length)
  assert.equal(new Set(allAreas.map((area) => area.id)).size, allAreas.length, 'area ids are unique across sections')
})

test('a section folder imports only the contract, the shared navigation model and its own files', () => {
  const root = resolve(SRC, 'sections')
  for (const folder of readdirSync(root, { withFileTypes: true }).filter((item) => item.isDirectory())) {
    for (const file of readdirSync(resolve(root, folder.name), { recursive: true }).map(String).filter((name) => /\.tsx?$/.test(name))) {
      const text = readFileSync(resolve(root, folder.name, file), 'utf8')
      for (const [, target] of text.matchAll(/from '(\.\.\/[^']+)'/g)) {
        const other = /^\.\.\/([^./][^/]*)\//.exec(target)?.[1]
        assert.ok(!other || !readdirSync(root).includes(other) || other === folder.name, `${folder.name}/${file} imports ${target}`)
        assert.ok(!target.includes('registry'), `${folder.name}/${file} imports the registry`)
      }
    }
  }
})

test('section homes, area bases and subject paths are unique and do not collide with existing routes', () => {
  const explicitPaths = sections.flatMap(section => (section.routes ?? []).map(route => route.path))
  const paths = [
    // A section whose area sits at its home has that area's landing there instead of the section landing.
    ...sections.filter((section) => !allAreas.some((area) => area.base === section.home)).map((section) => section.home),
    ...explicitPaths,
    // A custom page at an area URL replaces the generated landing.
    ...allAreas.filter(area => area.base && !explicitPaths.includes(area.base)).map(areaBase),
    ...entries(allAreas).filter(({ entry }) => entry.kind === 'subject').map(({ area, entry }) => subjectPath(area, entry))
  ]
  assert.equal(new Set(paths).size, paths.length, 'duplicate path')
  const existing = new Set(appRoutes)
  assert.deepEqual(paths.filter((path) => existing.has(path)), [])
  assert.equal(new Set(allAreas.map(areaBase)).size, allAreas.length, 'area landing paths')
})

test('every existing route keeps its Oil placement when other commodities are registered', () => {
  for (const path of appRoutes.filter((path) => !path.startsWith('/desk')).map((path) => path.replace(/:[^/]+/g, 'x'))) {
    const alone = resolvePlacement(path)
    const shared = placementOf(path)
    // Natural gas adds two parameter values of existing templates; every other route resolves exactly as before.
    assert.equal(`${shared?.area.id}/${shared?.entry.id}/${shared?.block?.id}`, `${alone?.area.id}/${alone?.entry.id}/${alone?.block?.id}`, path)
  }
  for (const { area, entry } of entries()) {
    const link = entryLink(area, entry)
    assert.equal(placementOf(link)?.entry.id, entry.id, link)
  }
})

test('each route has one primary home across all sections', () => {
  const owners = new Map<string, string[]>()
  const add = (path: string, owner: string) => owners.set(path, [...(owners.get(path) ?? []), owner])
  for (const { area, entry } of entries(allAreas)) {
    if (entry.kind === 'page') {
      add(entry.to, `${area.id}/${entry.id}`)
      continue
    }
    for (const block of entry.blocks.filter((item): item is RouteBlock => item.kind === 'route' && !item.secondary)) {
      for (const tab of block.tabs) add(tab.path, `${area.id}/${entry.id}/${block.id}`)
    }
  }
  assert.deepEqual([...owners].filter(([, list]) => list.length > 1), [])
})

test('the shell locates sections, markets and tools from the URL', () => {
  assert.equal(where('/'), 'commodities/oil/-')
  assert.equal(where('/cot/wti/managed-money'), 'commodities/oil/-')
  assert.equal(where('/desk/fundamentals/us-inventories'), 'commodities/oil/-')
  assert.equal(where('/desk/fundamentals'), 'commodities/oil/-')
  assert.equal(where('/commodities'), 'commodities/-/-')
  assert.equal(where('/commodities/natural-gas'), 'commodities/natural-gas/-')
  assert.equal(where('/commodities/natural-gas/storage'), 'commodities/natural-gas/-')
  assert.equal(where('/markets/henry-hub'), 'commodities/natural-gas/-')
  assert.equal(where('/eia/gas-storage'), 'commodities/natural-gas/-')
  // Pages shared with Oil open in Oil on their own URL.
  assert.equal(where('/energy/gas-lng'), 'commodities/oil/-')
  assert.equal(where('/rigs/gas'), 'commodities/oil/-')
  assert.equal(where('/data-sources'), '-/-/admin')
  assert.equal(where('/desk/explorer/sources'), '-/-/explorer')
  for (const section of sections.filter(({ id }) => id !== 'commodities')) {
    const areaOwner = section.markets.find((market) => market.areas.some((area) => area.base === section.home))
    const market = areaOwner ?? (section.markets.length === 1 ? section.markets[0] : null)
    assert.equal(where(section.home), `${section.id}/${market?.id ?? '-'}/-`)
  }
  assert.equal(locate('/commodities/natural-gas').landing, true)
  assert.equal(locate('/commodities/natural-gas/storage').landing, false)
})

test('with the new navigation, URLs redirect into their own commodity and Oil URLs are unchanged', () => {
  assert.equal(redirectOf('/eia/gas-storage'), `/commodities/natural-gas/storage?at=${encodeURIComponent('/eia/gas-storage')}#us-storage`)
  assert.equal(redirectOf('/eia/cushing'), `/desk/fundamentals/us-inventories?at=${encodeURIComponent('/eia/cushing')}#eia-stocks`)
  assert.equal(redirectOf('/energy/gas-lng'), `/desk/fundamentals/gas-long-term?at=${encodeURIComponent('/energy/gas-lng')}#gas`)
  for (const path of ['/markets/henry-hub', '/commodities', '/commodities/natural-gas', '/commodities/natural-gas/storage', '/equities', '/macro', '/crypto']) {
    assert.equal(redirectOf(path), null, path)
  }
})

test('search covers every section', () => {
  assert.ok(searchAll('henry hub').some(({ entry }) => entry.id === 'henry-hub'))
  assert.ok(searchAll('working gas').some(({ entry }) => entry.id === 'storage'))
  assert.ok(searchAll('cushing').some(({ entry }) => entry.id === 'us-inventories'))
})

test('a section without a selector: one market whose areas sit at and under the section home (Macro-shaped)', () => {
  const rates: NavArea = { id: 'macro-rates', label: 'Rates', summary: 'Policy and market rates.', base: '/macro', sections: [
    { id: 'us', label: 'United States', entries: [
      subject('curve', 'Treasury curve', 'Yields by maturity.', [route('fed-funds', 'Fed funds', [tab('Fed funds', '/macro/fed-funds')])]),
      page('calendar', 'Central bank calendar', '/macro/calendar', 'Upcoming meetings.', 'A standalone page.', { sources: ['fred'] })
    ] }
  ] }
  const inflation: NavArea = { id: 'macro-inflation', label: 'Inflation', summary: 'Prices.', base: '/macro/inflation', sections: [
    { id: 'cpi', label: 'CPI', entries: [subject('headline', 'Headline CPI', 'All items.', [route('cpi-us', 'US CPI', [tab('US', '/macro/cpi/us')])])] }
  ] }
  const shaped: AssetSection = { id: 'macro', label: 'Macro', home: '/macro', summary: 'Macro.', routes: [{ path: '/macro/calendar', element: null }],
    markets: [{ id: 'macro', label: 'Macro', home: '/macro', summary: 'Macro.', areas: [rates, inflation] }] }
  const registry = createRegistry([sections[0], shaped], globalTools)
  const at = (path: string) => {
    const here = registry.locate(path)
    return [here.section?.id, here.market?.id, here.area?.id, here.placement?.entry.id ?? '-', here.landing].join('/')
  }
  assert.equal(at('/macro'), 'macro/macro/macro-rates/-/true')
  assert.equal(at('/macro/curve'), 'macro/macro/macro-rates/curve/false')
  assert.equal(at('/macro/fed-funds'), 'macro/macro/macro-rates/curve/false')
  assert.equal(at('/macro/calendar'), 'macro/macro/macro-rates/calendar/false')
  assert.equal(at('/macro/inflation'), 'macro/macro/macro-inflation/-/true')
  assert.equal(at('/macro/inflation/headline'), 'macro/macro/macro-inflation/headline/false')
  assert.equal(at('/macro/cpi/us'), 'macro/macro/macro-inflation/headline/false')
  // Embedded routes redirect to their subject page; Oil is unaffected by another section's layout.
  assert.equal(registry.redirectOf('/macro/cpi/us'), `/macro/inflation/headline?at=${encodeURIComponent('/macro/cpi/us')}#cpi-us`)
  assert.equal(registry.redirectOf('/macro'), null)
  assert.equal(registry.redirectOf('/eia/cushing'), redirectOf('/eia/cushing'))
  assert.equal(at('/').slice(0, 'commodities/oil/'.length), 'commodities/oil/')
  assert.ok(registry.searchAll('treasury').some(({ entry }) => entry.id === 'curve'))
})
