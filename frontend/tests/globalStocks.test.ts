import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtemp, rm, symlink } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'
import { build } from 'esbuild'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { INVENTORY_ENDPOINTS } from '../server/research/inventoryIntel.ts'
import { baselineLabel, chartRows, cumulativeRows, formatSigned } from '../src/lib/globalStocks.ts'
import type { GlobalStockRow, GlobalStocks } from '../shared/types/inventoryIntel.ts'
import { monthLabel } from '../shared/lib/format.ts'

const row = (period: string, world: number, observed: number, status: GlobalStockRow['status'] = 'historical'): GlobalStockRow => {
  const mb = { us_commercial: observed, us_spr: 0, other_oecd: 0, residual: world - observed, world, observed }
  return { period, days: 30, vintage: '2026-11', status, mb, mbd: mb }
}
const history = Array.from({ length: 40 }, (_, i) => row(`${2023 + Math.floor((i + 6) / 12)}-${String(((i + 6) % 12) + 1).padStart(2, '0')}`, 10, 4))
const forecast = [row('2026-11', -5, -1, 'estimate_forecast')]

test('endpoint is allowed by the server', () => {
  assert.ok((INVENTORY_ENDPOINTS as readonly string[]).includes('global_stocks'))
})

test('range keeps the latest months; forecast appended only on request and flagged', () => {
  assert.equal(chartRows({ history, forecast }, '3y', false).length, 36)
  assert.equal(chartRows({ history, forecast }, 'all', false).length, 40)
  const withF = chartRows({ history, forecast }, '3y', true)
  assert.equal(withF.length, 37)
  assert.equal(withF.at(-1)!.forecast, true)
  assert.equal(withF.at(-1)!.observed, null)
  assert.equal(cumulativeRows(withF).at(-1)!.observed, null)
  assert.equal(withF[0].forecast, false)
  assert.equal(withF[0].period, history[4].period)
})

test('cumulative rows are running sums from the start of the range, observed + residual = world', () => {
  const rows = chartRows({ history: history.slice(0, 3), forecast: [] }, 'all', false)
  const c = cumulativeRows(rows)
  assert.deepEqual(c.map(r => r.world), [10, 20, 30])
  assert.deepEqual(c.map(r => r.observed), [4, 8, 12])
  for (const r of c) assert.equal(r.observed! + r.residual!, r.world)
  assert.equal(baselineLabel(rows), 'end Jun 2023')
  assert.equal(baselineLabel(chartRows({ history: [row('2024-01', 1, 1)], forecast: [] }, 'all', false)), 'end Dec 2023')
})

test('monthly chart shows a missing calendar month and cumulative values stop at the gap', () => {
  const rows = chartRows({
    history: [row('2026-01', 31, 0), row('2026-03', -155, 0)], forecast: [],
  }, 'all', false)
  assert.deepEqual(rows.map(r => [r.label, r.world]), [['Jan 26', 31], ['Feb 26', null], ['Mar 26', -155]])
  assert.deepEqual(cumulativeRows(rows).map(r => r.world), [31, null, null])
})

test('investigation fixtures agree across the strict API, chart volumes and rendered labels', async () => {
  const repo = resolve(import.meta.dirname, '../..')
  const responses: GlobalStocks[] = JSON.parse(execFileSync(resolve(repo, '.venv/bin/python'), ['-c', `
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from backend.analytics.inventory_intel.global_stocks import OECD_LEVEL
from tests.test_global_stocks import fixture_api, window_fixture

with TemporaryDirectory() as temp:
    root = Path(temp)
    results = []
    for gap in (None, "2026-03"):
        window_fixture(root, missing_residual=gap)
        results.append(fixture_api(root))
    window_fixture(root, missing_world="2026-04")
    results.append(fixture_api(root))
    window_fixture(root, level_changes={
        (OECD_LEVEL, "2026-04"): dict(value=3200, status="estimate_forecast")
    })
    results.append(fixture_api(root))
    print(json.dumps(results))
`], { cwd: repo, encoding: 'utf8' }))

  for (const [index, response] of responses.entries()) {
    const rows = chartRows(response, 'all', false)
    const worldMissing = index === 2
    const levelForecast = index === 3
    assert.deepEqual(rows.slice(-4).map(r => r.world), [31, 28, -155, worldMissing ? null : 30])
    assert.equal(rows.find(r => r.period === '2026-03')?.residual, index === 1 ? null : -155)
    for (const [label, expected] of [['Last 3 months', -97], ['2026 to date', -66]] as const) {
      const summary = response.summary.find(s => s.label === label)!
      const window = rows.filter(r => summary.start <= r.period && r.period <= summary.end)
      const final = cumulativeRows(window).at(-1)!
      assert.equal(final.label, 'Apr 26')
      assert.equal(final.world, summary.mb.world)
      assert.equal(final.world, worldMissing ? null : expected)
      assert.equal(final.residual, summary.mb.residual)
      assert.equal(final.observed, summary.mb.observed)
    }
    if (worldMissing) {
      assert.equal(response.reading, null)
    } else {
      assert.match(response.reading!.headline, /^Feb 2026 to Apr 2026: .* draw of 97 mb/)
      if (index === 1) assert.match(response.reading!.text, /Component coverage is incomplete for Mar 2026/)
      if (levelForecast) assert.match(response.reading!.text, /Component coverage is incomplete for Apr 2026/)
    }
  }

  const [historical, , , levelForecast] = responses
  assert.deepEqual(levelForecast.oecd_level, {
    period: '2026-03', status: 'historical', oecd_commercial_mb: 2800, us_commercial_mb: 1200,
  })
  const renderDir = await mkdtemp(resolve(tmpdir(), 'global-stocks-render-'))
  try {
    await symlink(resolve(repo, 'frontend/node_modules'), resolve(renderDir, 'node_modules'), 'dir')
    const out = resolve(renderDir, 'global-stocks.mjs')
    await build({
      entryPoints: [resolve(repo, 'frontend/src/components/GlobalStockChange.tsx')],
      outfile: out, bundle: true, platform: 'node', format: 'esm', packages: 'external', jsx: 'automatic',
    })
    const { GlobalStockChangeBody } = await import(pathToFileURL(out).href)
    const render = (data: GlobalStocks) => renderToStaticMarkup(createElement(GlobalStockChangeBody, { data }))
    assert.match(render(historical), /Observed OECD commercial stocks stood at 2,800 mb at end Apr 2026/)
    const html = render(levelForecast)
    assert.match(html, /Observed OECD commercial stocks stood at 2,800 mb at end Mar 2026/)
    assert.match(html, /Incomplete component coverage · Apr 2026/)
    assert.doesNotMatch(html, /3,200/)
  } finally {
    await rm(renderDir, { recursive: true, force: true })
  }
})

test('formatting', () => {
  assert.equal(formatSigned(-12.4), '−12')
  assert.equal(formatSigned(3.26, 1), '+3.3')
  assert.equal(formatSigned(-0.2), '0')
  assert.equal(formatSigned(null), '—')
  assert.equal(monthLabel('2026-10'), 'Oct 2026')
})
