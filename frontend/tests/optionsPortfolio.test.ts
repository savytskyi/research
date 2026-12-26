import test from 'node:test'
import assert from 'node:assert/strict'
import { OptionsApiError, type PythonRunner } from '../server/options/optionsAnalytics.ts'
import { handlePortfolio, isPortfolioPath, portfolioRequest } from '../server/options/optionsPortfolio.ts'
import { fmtMoney, fmtNumber, parseQuantity, qualitySummary, sourceBadge } from '../src/lib/optionsPortfolio.ts'
import type { PortfolioPosition, PortfolioQuality } from '../src/types/optionsPortfolio.ts'

const q = (query: string) => new URLSearchParams(query)

test('portfolio routes map to Python actions and reject anything else', () => {
  assert.ok(isPortfolioPath('/api/options/portfolio'))
  assert.ok(isPortfolioPath('/api/options/portfolio/positions/3'))
  assert.ok(!isPortfolioPath('/api/options/portfolios'))
  assert.deepEqual(portfolioRequest('GET', '/api/options/portfolio', q('source=live')), { action: 'portfolio', params: { source: 'live' } })
  assert.deepEqual(portfolioRequest(
    'POST',
    '/api/options/portfolio/positions',
    q('source=latest'),
    {
      instrument_type: 'OPTION',
      option_con_id: 5,
      quantity: -3
    }
  ),
    { action: 'add', params: { source: 'latest', instrument_type: 'OPTION', option_con_id: 5, quantity: -3 } })
  assert.deepEqual(
    portfolioRequest(
      'PATCH',
      '/api/options/portfolio/positions/12',
      q(''),
      { quantity: 4 }
    ),
    {
      action: 'update',
      params: {
        quantity: 4,
        id: '12'
      }
    }
  )
  assert.equal(portfolioRequest('DELETE', '/api/options/portfolio/positions/12', q('')).action, 'delete')
  assert.equal(portfolioRequest('POST', '/api/options/portfolio/live', q('')).action, 'live')
  assert.equal(portfolioRequest('GET', '/api/options/portfolio/strikes', q('expiry_id=4&right=P')).action, 'strikes')
  for (const [method, path] of [
    [
      'GET',
      '/api/options/portfolio/live'
    ],
    [
      'DELETE',
      '/api/options/portfolio'
    ],
    [
      'PATCH',
      '/api/options/portfolio/positions/x'
    ]
  ]) {
    assert.throws(() => portfolioRequest(method, path, q('')), (e: unknown) => e instanceof OptionsApiError && e.status === 404)
  }
  assert.throws(() => portfolioRequest('GET', '/api/options/portfolio', q('sql=1')), /Unknown portfolio parameter/)
  assert.throws(() => portfolioRequest('POST', '/api/options/portfolio/positions', q(''), { quantity: { $gt: 1 } }), /Invalid portfolio field/)
})

test('portfolio handler relays the Python envelope', async () => {
  const calls: string[][] = []
  const ok: PythonRunner = async args => {
    calls.push(args)
    return JSON.stringify({ ok: true, data: { positions: [] } })
  }
  assert.deepEqual(await handlePortfolio('/repo', 'GET', '/api/options/portfolio', q('source=latest'), {}, ok), { positions: [] })
  assert.deepEqual(calls[0], ['-m', 'backend.markets.options.portfolio_api', 'portfolio', '{"source":"latest"}'])
  const notFound: PythonRunner = async () => JSON.stringify({ ok: false, status: 404, error: 'Position 9 not found' })
  await assert.rejects(handlePortfolio('/repo', 'DELETE', '/api/options/portfolio/positions/9', q(''), {}, notFound),
    (e: unknown) => e instanceof OptionsApiError && e.status === 404 && /not found/.test(e.message))
})

const base = { expired: false, data: { source: 'snapshot', fallback: false, captured_at: '2026-10-12T14:32:00Z' } } as unknown as PortfolioPosition

test('source badges never present snapshot data as live', () => {
  const now = new Date('2026-10-12T18:00:00Z')
  assert.match(sourceBadge(base, now).text, /^SNAPSHOT · /)
  assert.equal(sourceBadge({ ...base, data: { ...base.data, fallback: true } }, now).tone, 'fallback')
  assert.match(sourceBadge({ ...base, data: { source: 'live', fallback: false, captured_at: '2026-10-12T17:59:00Z' } }, now).text, /^LIVE · /)
  assert.equal(sourceBadge({ ...base, data: { source: 'none', fallback: false, captured_at: null } }, now).text, 'NO DATA')
  assert.equal(sourceBadge({ ...base, expired: true }, now).text, 'EXPIRED')
})

test('quality summary and formatting', () => {
  const quality = { source: 'live', options: 10, live: 9, fallback: 1, snapshot: 0, no_data: 0, partial: 0, expired: 0, futures: 2 } as PortfolioQuality
  assert.equal(qualitySummary(quality), '9/10 live · 1 snapshot fallback')
  assert.equal(qualitySummary({ ...quality, source: 'latest', snapshot: 10, live: 0, fallback: 0 }), '10/10 latest sync')
  assert.equal(fmtNumber(-1.3), '−1.30')
  assert.equal(fmtNumber(-0.0001, 2), '0.00')
  assert.equal(fmtMoney(184.2), '+$184')
  assert.equal(fmtMoney(-1340), '−$1,340')
  assert.equal(parseQuantity('+2'), 2)
  assert.equal(parseQuantity('-3'), -3)
  assert.equal(parseQuantity('0'), null)
  assert.equal(parseQuantity('1.5'), null)
})
