import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { python } from '../../server/infra/pythonCli.ts'
import { fixturePage } from './fixturePage.mjs'

const base = process.env.SR_WEB_BASE || '/'
const repo = fileURLToPath(new URL('../../../', import.meta.url))
let server
let browser
let url
let responses

before(async () => {
  responses = JSON.parse(execFileSync(python(repo), ['-c', `
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.markets.crypto.research_api import read_research
from backend.markets.crypto.research_store import Batch

metrics = {
    "fees": (40, 1000), "revenue": (20, 500),
    "dex": (400, 10000), "dex_share": (4, 12.5),
}
views = {}
for case in ("daily", "trailing", "both", "missing"):
    with TemporaryDirectory() as root:
        batch = Batch()
        key = "protocol:example"
        batch.entity("defi", key, "Example", "Protocol")
        for metric, (daily, trailing) in metrics.items():
            if case in ("daily", "both"):
                batch.point("defi", key, metric, date(2025, 1, 3), daily)
            if case in ("trailing", "both"):
                batch.point("defi", key, f"rank_{metric}", date(2025, 1, 2), trailing)
        if batch.points:
            batch.commit(Path(root))
        views[case] = {
            metric: read_research(Path(root), "defi", metric=metric, kind="Protocol")
            for metric in metrics
        }
print(json.dumps(views))
`], { cwd: repo, encoding: 'utf8' }))
  server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  url = `http://127.0.0.1:${server.httpServer.address().port}`
  browser = await chromium.launch()
})

after(async () => {
  await browser?.close()
  await server?.close()
})

for (const [metric, chartLabel, dailyValue, trailingValue] of [
  ['fees', 'Daily fees', '$40', '$1K'],
  ['revenue', 'Daily revenue', '$20', '$500'],
  ['dex', 'Daily spot DEX volume', '$400', '$10K'],
  ['dex_share', 'Share of tracked DEX volume', '+4 %', '+12.5 %'],
]) {
  test(`DeFi protocol ${metric} displays the ranking period and corresponding value`, async t => {
    const page = await fixturePage(browser, url, { locale: 'en-US' })
    t.after(() => page.close())
    let response
    await page.route('**/api/**', route =>
      new URL(route.request().url()).pathname === `${base}api/crypto/research`
        ? route.fulfill({ json: response })
        : route.fulfill({ status: 503, json: {} }))

    for (const [scenario, views] of Object.entries(responses)) {
      response = views[metric]
      await page.goto(`${url}${base}crypto/research/defi?metric=${metric}&kind=Protocol`)
      const table = page.getByRole('table', { name: 'Protocol rankings' })
      if (scenario === 'missing') {
        await page.getByText('No observations have been collected.').waitFor()
      } else {
        await page.getByRole('region', { name: chartLabel, exact: true }).waitFor()
      }

      if (scenario === 'daily' || scenario === 'both') {
        const latest = page.locator('dt').filter({ hasText: 'Example · 2025-01-03' }).locator('+ dd')
        assert.equal(await latest.textContent(), dailyValue, scenario)
      }
      if (scenario === 'trailing' || scenario === 'both') {
        const period = table.getByRole('columnheader', { name: 'Trailing 30 days', exact: true })
        const row = table.getByRole('row').filter({ hasText: 'Example' })
        assert.deepEqual([await period.textContent(), await row.getByRole('cell').allTextContents()],
          ['Trailing 30 days', ['—', trailingValue, '2025-01-02']], scenario)
      } else {
        assert.equal(await table.count(), 0, scenario)
      }
    }
  })
}
