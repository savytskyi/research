import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

const base = process.env.SR_WEB_BASE || '/'
const id = 'a'.repeat(32)
const at = '2026-12-18T12:00:00+00:00'
const day = 86_400_000
const time = Array.from({ length: 40 }, (_, index) => Date.UTC(2026, 2, 6) + index * 7 * day)
const chart = {
  title: 'Commercial crude stocks', kind: 'timeseries',
  series: [{ id: 'energy:stocks', dataset: 'inline:0', label: 'Stocks', axis: 'left' }],
  datasets: { 'inline:0': {
    kind: 'series', meta: { id: 'inline:0', title: 'Stocks', source: 'EIA', unit: 'thousand barrels', frequency: 'weekly', timeBasis: 'period', notes: [] },
    time, value: time.map((_, index) => 420_000 + index * 100),
  } },
}
const step = { id: 't1', name: 'create_chart', arguments: { series: ['energy:stocks'] } }
const done = { ...step, ok: true, elapsed_ms: 1200, chart, withheld: [], local: { series: [{ id: 'energy:stocks', title: 'Commercial crude stocks', source: 'EIA', basis: 'weekly', latest: '2026-12-11' }] } }
const answer = 'Stocks were **422,481** thousand barrels.\n\n| Date | Stocks |\n|---|---:|\n| 2026-12-11 | 422,481 |\n\n![x](https://tracker.example/p.png) <script>window.hacked = true</script> [bad](javascript:alert(1))'
const provider = { id: 'ollama', name: 'Ollama', configured: true, enabled: true, key_setting: null, has_key: false, key_required: false,
  base_url: null, default_base_url: 'http://127.0.0.1:11434/v1', models: [], can_be_local: true, local: true, private_address: true }
const status = { chat_enabled: true, mcp_enabled: false, providers: [provider], default_provider: 'ollama', default_model: 'local-model' }
let server
let browser
let url

before(async () => {
  server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  url = `http://127.0.0.1:${server.httpServer.address().port}`
  browser = await chromium.launch()
})
after(async () => {
  await browser?.close()
  await server?.close()
})

/** The AI service of one page: `asked` turns the stored transcript from empty to answered. */
async function open(t, { path = 'ai', state = status, hold = false } = {}) {
  const page = await fixturePage(browser, url, { viewport: { width: 1280, height: 1000 } })
  t.after(() => page.close())
  let asked = false
  const requests = []
  await page.route('**/api/**', route => {
    const request = route.request()
    const name = new URL(request.url()).pathname.replace(/^.*\/api\//, '')
    requests.push(`${request.method()} ${name}`)
    const conversation = { id, title: asked ? 'How are stocks?' : 'New conversation', updated_at: at, provider: 'ollama', model: 'local-model' }
    if (name === 'ai/status') return route.fulfill({ json: state })
    if (name.endsWith('/models')) return route.fulfill({ json: { models: [{ id: 'local-model', name: 'Local', tools: true, context: null }] } })
    if (name === 'ai/conversations' && request.method() === 'POST') return route.fulfill({ json: conversation })
    if (name === 'ai/conversations') return route.fulfill({ json: { conversations: asked ? [conversation] : [] } })
    if (name === `ai/conversations/${id}`) return route.fulfill({ json: { ...conversation, answering: false, messages: asked ? [
      { id: 1, role: 'user', created_at: at, text: 'How are stocks?' },
      { id: 2, role: 'assistant', created_at: at, text: '' },
      { id: 3, role: 'tool', created_at: at, results: [done] },
      { id: 4, role: 'assistant', created_at: at, text: answer, model: 'local-model', stop: 'end', stopped: hold, usage: { input: 100, output: 20, cached: 0, tool_calls: 1, cost_usd: null, local: true } },
    ] : [] } })
    if (name.endsWith('/messages')) {
      asked = true
      if (hold) return
      const events = [['thinking', { round: 1 }], ['tool_start', step], ['tool_result', done], ['text', { delta: answer }], ['done', { stop: 'end', usage: {} }]]
      return route.fulfill({ contentType: 'text/event-stream', body: events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('') })
    }
    return route.fulfill({ status: 404, json: { error: 'Not found' } })
  })
  await page.goto(`${url}${base}${path}`)
  return { page, requests }
}

test('a question shows its tools, chart, table and sources, and runs nothing from the model', async t => {
  const { page } = await open(t)
  await page.getByRole('button', { name: /five-year seasonal average/ }).click()
  await page.getByLabel('Question').fill('How are stocks?')
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
  await page.getByText('422,481').first().waitFor()
  assert.equal(new URL(page.url()).pathname, `${base}ai/${id}`)
  await page.getByText('create chart').click()
  await page.getByRole('cell', { name: '2026-12-11' }).first().waitFor()
  await page.locator('canvas').first().waitFor()
  await page.getByText('Data used: 1 series').waitFor()
  assert.equal(await page.evaluate(() => window.hacked), undefined)
  assert.equal(await page.locator('article img, article script').count(), 0)
  assert.equal(await page.locator('a[href^="javascript"]').count(), 0)
  if (process.env.SR_SCREENSHOT) await page.screenshot({ path: process.env.SR_SCREENSHOT, fullPage: true })
})

test('an answer that ends in the background leaves the opened conversation alone', async t => {
  const { page } = await open(t)
  const other = 'b'.repeat(32)
  let finish
  const answered = new Promise(resolve => { finish = resolve })
  await page.route(`**/api/ai/conversations/${id}/messages`, async route => {
    await answered
    await route.fulfill({ contentType: 'text/event-stream', body: 'event: done\ndata: {"stop":"end","usage":{}}\n\n' })
  })
  await page.route(`**/api/ai/conversations/${other}`, route => route.fulfill({ json: { id: other, title: 'Older question', updated_at: at, provider: 'ollama',
    model: 'local-model', answering: false, messages: [{ id: 1, role: 'user', created_at: at, text: 'What did Cushing do?' }] } }))
  await page.getByLabel('Question').fill('How are stocks?')
  await page.getByLabel('Question').press('Enter')
  await page.waitForURL(`**/ai/${id}`)
  await page.evaluate(path => { history.pushState({}, '', path); dispatchEvent(new PopStateEvent('popstate')) }, `${base}ai/${other}`)
  await page.getByText('What did Cushing do?').waitFor()
  const stored = page.waitForResponse(`**/api/ai/conversations/${id}`)
  finish()
  await stored
  await page.waitForTimeout(500)
  assert.equal(await page.getByText('What did Cushing do?').count(), 1)
})

test('an answer can be stopped', async t => {
  const { page } = await open(t, { hold: true })
  await page.getByLabel('Question').fill('How are stocks?')
  await page.getByLabel('Question').press('Enter')
  await page.getByRole('button', { name: 'Stop' }).click()
  await page.getByText('Stopped before the answer was complete.').waitFor()
  await page.getByRole('button', { name: 'Retry' }).waitFor()
})

test('without a provider the page explains the setup', async t => {
  const { page } = await open(t, { state: { ...status, providers: [{ ...provider, configured: false }] } })
  await page.getByRole('heading', { name: 'Connect a model' }).waitFor()
  assert.equal(await page.getByLabel('Question').count(), 0)
})

test('the page fits a phone', async t => {
  const { page } = await open(t)
  await page.setViewportSize({ width: 390, height: 800 })
  await page.getByLabel('Question').waitFor()
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
})

test('settings show providers, disclosure and MCP access', async t => {
  const { page } = await open(t, { path: 'settings/ai' })
  const settings = { chat_enabled: true, mcp_enabled: false, providers: { ollama: { enabled: true, base_url: null, models: [], local: true } }, default_provider: 'ollama',
    default_model: null, retention_days: 180, max_tool_calls: 20, max_output_tokens: 8000, max_turn_tokens: 600000, mcp_calls_per_minute: 60, allowed_providers: [] }
  let saved
  await page.route('**/api/ai/settings', route => {
    if (route.request().method() === 'PUT') saved = route.request().postDataJSON()
    return route.fulfill({ json: { settings: saved ?? settings, status, disclosure: [
      { id: 'eia', name: 'EIA', classification: 'VERIFIED_PERMITTED', note: null, terms: null },
      { id: 'ibkr', name: 'IBKR', classification: 'PROHIBITED_WITHOUT_GRANT', note: null, terms: null }] } })
  })
  await page.reload()
  await page.getByLabel('Enable the MCP server').check()
  await page.getByText(/Providers with conditions/).click()
  assert.equal(await page.getByLabel('IBKR').isChecked(), false)
  await page.getByRole('button', { name: 'Save settings' }).click()
  await page.getByText('All changes are saved.').waitFor()
  assert.equal(saved.mcp_enabled, true)
  assert.deepEqual(saved.allowed_providers, [])
  if (process.env.SR_SCREENSHOT) await page.screenshot({ path: process.env.SR_SCREENSHOT.replace('.png', '-settings.png'), fullPage: true })
})
