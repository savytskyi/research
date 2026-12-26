import assert from 'node:assert/strict'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

const base = process.env.SR_WEB_BASE || '/'

test('a page whose code is gone keeps the navigation and offers a reload', async t => {
  const server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  t.after(() => server.close())
  const browser = await chromium.launch()
  t.after(() => browser.close())
  const url = `http://127.0.0.1:${server.httpServer.address().port}`
  const page = await fixturePage(browser, url, { viewport: { width: 1280, height: 900 } })
  await page.route('**/api/**', route => route.fulfill({ status: 404, json: { error: 'Not found' } }))
  // After a deploy an open tab asks for chunks with names of the previous build.
  await page.route(/\/assets\/ResearchPage-[^/]*\.js/, route => route.fulfill({ status: 404, body: '' }))
  await page.goto(`${url}${base}ai`)
  await page.getByText('This page could not be shown').waitFor()
  await page.getByRole('button', { name: 'Retry' }).waitFor()
  assert.ok(await page.getByRole('navigation').count() > 0)
})
