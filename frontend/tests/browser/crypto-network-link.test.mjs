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
let origin
let responses

before(async () => {
  responses = JSON.parse(execFileSync(python(repo), ['-c', `
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.markets.crypto.research_api import read_research
from backend.markets.crypto.research_store import Batch

day = date(2025, 1, 3)
batch = Batch()
batch.entity("assets", "btc", "Bitcoin", "Asset")
batch.entity("assets", "sol", "Solana", "Asset")
batch.entity("network", "btc", "Bitcoin", "Network")
selections = [
    ("assets", "btc", "circulating"),
    ("assets", "btc", "market_cap"),
    ("assets", "sol", "circulating"),
    ("network", "btc", "supply"),
    ("network", "btc", "market_cap"),
]
for section, entity, metric in selections:
    batch.point(section, entity, metric, day, 100)
with TemporaryDirectory() as root:
    batch.commit(Path(root))
    print(json.dumps({
        "/".join((section, entity, metric)): read_research(Path(root), section, entity, metric)
        for section, entity, metric in selections
    }))
`], { cwd: repo, encoding: 'utf8' }))
  server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  origin = `http://127.0.0.1:${server.httpServer.address().port}`
  browser = await chromium.launch()
})

after(async () => {
  await browser?.close()
  await server?.close()
})

for (const [asset, assetMetric, assetLabel, networkMetric, networkLabel] of [
  ['btc', 'circulating', 'Circulating supply', 'supply', 'Current supply'],
  ['btc', 'market_cap', 'Market capitalization', 'market_cap', 'Market capitalization'],
  ['sol', 'circulating', 'Circulating supply'],
]) {
  test(`network history link for ${asset} ${assetMetric}`, async t => {
    const page = await fixturePage(browser, origin)
    t.after(() => page.close())
    await page.route('**/api/**', route => {
      const { pathname, searchParams } = new URL(route.request().url())
      const selection = ['section', 'entity', 'metric'].map(key => searchParams.get(key)).join('/')
      const response = pathname === `${base}api/crypto/research` && responses[selection]
      return response ? route.fulfill({ json: response }) : route.fulfill({ status: 503, json: {} })
    })

    const research = `${origin}${base}crypto/research`
    await page.goto(`${research}/assets?entity=${asset}&metric=${assetMetric}`)
    await page.getByRole('region', { name: assetLabel, exact: true }).waitFor()
    const link = page.getByRole('link', { name: 'View Coin Metrics network history' })
    if (!networkMetric) {
      assert.equal(await link.count(), 0)
      return
    }

    await link.click()
    await page.waitForURL(`${research}/network?entity=${asset}&metric=${networkMetric}`)
    await page.getByRole('region', { name: networkLabel, exact: true }).waitFor()
    assert.equal(await page.getByRole('combobox', { name: 'Metric', exact: true }).inputValue(), networkMetric)
    assert.equal(await page.getByRole('combobox', { name: 'Series', exact: true }).inputValue(), asset)
  })
}
