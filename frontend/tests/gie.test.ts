import test from 'node:test'
import assert from 'node:assert/strict'
import { gasSeasonal, gieRanges } from '../src/lib/gie.ts'
import { withGaps } from '../src/lib/energy.ts'

test('daily seasonal statistics require all five years and align leap dates', () => {
  const points = Array.from({ length: 6 }, (_, i) => ({ date: `${2020 + i}-03-01`, value: i }))
  const rows = gasSeasonal(points, 2025)
  const march = rows.find(r => r.date === '03-01')!
  assert.equal(march.current, 5)
  assert.equal(march.previous, 4)
  assert.equal(march.average, 2)
  assert.equal(march.minimum, 0)
  assert.equal(march.maximum, 4)
  assert.equal(rows.find(r => r.date === '02-29')!.average, null)
  assert.equal(gasSeasonal(points.slice(1), 2025).find(r => r.date === '03-01')!.average, null)
})

test('zero remains numeric and missing daily observations break the chart', () => {
  const points = [{ date: '2025-01-01', value: 0 }, { date: '2025-01-03', value: 3 }]
  assert.deepEqual(withGaps(points, 'daily'), [points[0], { date: '2025-01-02', value: null }, points[1]])
  assert.equal(gasSeasonal(points, 2025)[0].current, 0)
  assert.deepEqual(gieRanges, ['1M', '3M', '6M', '1Y', '3Y', '5Y', 'MAX'])
})

test('authenticated ALSI fixture reaches raw storage, normalization, prepared API data, and LNG charts', async () => {
  const { mkdtemp, rm, symlink } = await import('node:fs/promises')
  const { tmpdir } = await import('node:os')
  const { resolve } = await import('node:path')
  const { spawnSync } = await import('node:child_process')
  const { existsSync } = await import('node:fs')
  const { energyBrowserCatalog, energyHistory } = await import('../server/energy/energy.ts')
  const { build } = await import('esbuild')
  const { pathToFileURL } = await import('node:url')
  const { createElement } = await import('react')
  const { renderToStaticMarkup } = await import('react-dom/server')
  const root = await mkdtemp(resolve(tmpdir(), 'gie-e2e-'))
  const repo = resolve(import.meta.dirname, '../..')
  const renderRoot = await mkdtemp(resolve(tmpdir(), 'gie-e2e-render-'))  // never inside the checkout
  await symlink(resolve(repo, 'frontend/node_modules'), resolve(renderRoot, 'node_modules'), 'dir')
  try {
    const fixtureScript = [
      'import sys, importlib.util',
      'sys.path.insert(0, ".")',
      'if importlib.util.find_spec("pandas") is None:',
      '    sys.path.insert(0, ".venv/packages")',
      'from pathlib import Path',
      'from tests.gie_e2e_fixture import build',
      'build(Path(sys.argv[1]))',
    ].join('\n')
    const localPython = resolve(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
    const python = process.env.PYTHON || (existsSync(localPython) ? localPython : 'python3')
    const result = spawnSync(python, ['-c', fixtureScript, root], { cwd: repo, encoding: 'utf8' })
    assert.equal(result.status, 0, result.stderr || result.stdout)
    const catalog = await energyBrowserCatalog(root, undefined, 'gas-lng')
    const lng = catalog.series.filter(s => s.source === 'GIE ALSI')
    assert.equal(lng.length, 8)
    const component = resolve(renderRoot, 'chart.mjs')
    await build({
      entryPoints: [resolve(
        repo,
        'frontend/src/components/EnergyHistoryChart.tsx'
      )],
      outfile: component,
      bundle: true,
      platform: 'node',
      format: 'esm',
      packages: 'external',
      jsx: 'automatic'
    })
    const { EnergyHistoryChart } = await import(pathToFileURL(component).href)
    for (const [field, expected, unit] of [
      ['inventory', 12, '1000 m3 LNG'], ['dtmi', 48, '1000 m3 LNG'],
      ['inventoryGwh', 120, 'GWh'], ['dtmiGwh', 480, 'GWh'],
      ['inventoryUtilization', 100 * 12 / 48, '%'],
      ['sendOut', 22, 'GWh/d'], ['dtrs', 44, 'GWh/d'], ['sendoutUtilization', 100 * 22 / 44, '%'],
    ] as const) {
      const series = lng.find(s => s.metadata.gie_field === field)!
      const history = await energyHistory(root, series.id)
      assert.equal(history.points[0].value, expected)
      assert.equal(history.meta.unit, unit)
      assert.equal(history.points[0].source_updated_at, '2026-10-09 16:00:00')
      assert.equal(history.meta.gie_status?.source_updated_at, '2026-10-09 16:00:00')
      const html = renderToStaticMarkup(createElement(EnergyHistoryChart, { history }))
      assert.ok(html.includes(expected.toLocaleString(undefined, { maximumFractionDigits: 2 })))
      assert.ok(html.includes('Historical coverage:'))
      assert.ok(html.includes('Latest observation source updated:'))
      assert.ok(html.includes('2026-10-09 16:00:00'))
    }
  } finally {
    await rm(renderRoot, { recursive: true, force: true })
    await rm(root, { recursive: true, force: true })
  }
})
