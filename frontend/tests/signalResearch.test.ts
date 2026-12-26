import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { ComponentType } from 'react'
import { loadTradingSignals, tradingSignalParameters, TradingSignalsApiError } from '../server/research/tradingSignals.ts'
import { checkMark, excludes, histogramBars, interval, num, pct, qValue, ratePair, share, TIER_SHORT, usd, VALIDATION_LABEL } from '../src/lib/signalResearch.ts'
import { loadComponent } from './loadComponent.ts'

test('research endpoints accept only their own parameters', () => {
  assert.deepEqual(tradingSignalParameters('research', new URLSearchParams()), {})
  assert.deepEqual(tradingSignalParameters('research_signal', new URLSearchParams({ id: 'vol.ovx_elevated_proxy' })), { id: 'vol.ovx_elevated_proxy' })
  assert.deepEqual(tradingSignalParameters('research_event', new URLSearchParams({ id: 'a', day: '2015-01-02' })), { id: 'a', day: '2015-01-02' })
  assert.throws(() => tradingSignalParameters('research', new URLSearchParams({ id: 'a' })), TradingSignalsApiError)
  assert.throws(() => tradingSignalParameters('research_event', new URLSearchParams({ as_of: '2020-01-01' })), /Unknown/)
})

test('research endpoints relay the python envelope', async () => {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return JSON.stringify({ ok: true, data: { run_id: 3 } })
  }
  const out = await loadTradingSignals('/tmp/none', 'research_signal', new URLSearchParams({ id: 'x' }), run)
  assert.deepEqual(out, { run_id: 3 })
  assert.deepEqual(calls[0], ['-m', 'backend.analytics.trading_signals.api', 'research_signal', '{"id":"x"}'])
  const failing = async () => JSON.stringify({ ok: false, status: 503, error: 'signal research unavailable' })
  await assert.rejects(loadTradingSignals('/tmp/none', 'research', new URLSearchParams(), failing), (e: TradingSignalsApiError) => e.status === 503)
})

test('formatting keeps signs, units and missing values explicit', () => {
  assert.equal(pct(1.234), '+1.23%')
  assert.equal(pct(-0.5, 1), '−0.5%')
  assert.equal(pct(null), '—')
  assert.equal(share(0.456), '46%')
  assert.equal(num(2.25, 1, true), '+2.3')
  assert.equal(interval([-1, 2], x => num(x)), '[−1.0, 2.0]')
  assert.equal(interval(null, x => num(x)), '')
  assert.equal(ratePair({ event: { n: 10, rate: 0.3 }, baseline: { n: 100, rate: 0.1 } }), '30% vs 10%')
})

test('an interval excludes the reference only when it lies on one side', () => {
  assert.equal(excludes([0.1, 2]), true)
  assert.equal(excludes([-2, -0.1]), true)
  assert.equal(excludes([-0.1, 2]), false)
  assert.equal(excludes(null), false)
  assert.equal(excludes([20, 30], 25), false)
})

test('paired histogram bars share one scale', () => {
  const bars = histogramBars([0, 1, 2], [0.5, 0.5], [0.25, 0.75])
  assert.equal(bars.length, 2)
  assert.equal(bars[1].baselineH, 1)
  assert.equal(bars[0].eventH, 0.5 / 0.75)
})

test('robustness formatting', () => {
  assert.equal(usd(-8.86), '−$8.86')
  assert.equal(usd(3), '+$3.00')
  assert.equal(usd(3, 1, false), '$3.0')
  assert.equal(usd(null), '—')
  assert.equal(qValue(0.0004), '< 0.001')
  assert.equal(qValue(0.1234), '0.123')
  assert.equal(qValue(undefined), '—')
  assert.equal(checkMark({ passed: true }), '✓')
  assert.equal(checkMark({ passed: false }), '✗')
  assert.equal(checkMark({ passed: null }), '–')
  assert.equal(TIER_SHORT.prospective, 'prospective')
  assert.notEqual(TIER_SHORT.point_in_time, TIER_SHORT.exploratory_partial)
  assert.equal(VALIDATION_LABEL.further_validation, 'Worth further validation')
})

test('prospective validation displays registry counts and their underlying transition rows', async t => {
  const { createElement } = await import('react')
  const { renderToStaticMarkup } = await import('react-dom/server')
  const { OutOfSample } = await loadComponent<{ OutOfSample: ComponentType<{ r: object }> }>(t, '/src/sections/signal-research/ResearchOutcomes.tsx')
  const older = 'a'.repeat(64)
  const current = 'b'.repeat(64)
  const row = { signal_id: 'test.rule', evaluated_at: '2026-10-28T12:00:00Z', sessions_after: 6, matured: [1, 5] }
  const events = [
    { ...row, evaluation_id: 3, registry_digest: current, state: 'active', transition: 'triggered', episode_start: true },
    { ...row, evaluation_id: 2, registry_digest: older, state: 'active', transition: 'confirmed', episode_start: false },
    { ...row, evaluation_id: 1, registry_digest: older, state: 'pending_confirmation', transition: 'candidate', episode_start: true },
  ]
  const render = (prospective: object) => renderToStaticMarkup(createElement(OutOfSample, {
    r: { registry_digest: older, current_registry_digest: current, registry_current: false, prospective },
  }))
  const html = render({
    available: true, evaluations: 5, history_truncated: true, history_limit: 3, events,
    counts_by_registry: {
      [current]: { transitions: 1, candidate_activations: 0, confirmations: 0, episodes: 1 },
      [older]: { transitions: 2, candidate_activations: 1, confirmations: 1, episodes: 1 },
    },
  })
  const summaries = [...html.matchAll(/<th scope="row"[^>]*>.*?<code title="([^"]+)">[^<]+<\/code> ([^<]+)<\/th><td[^>]*>(\d+)<\/td><td[^>]*>(\d+)<\/td><td[^>]*>(\d+)<\/td><td>(\d+)<\/td>/g)]
  assert.deepEqual(summaries.map(match => match.slice(1)), [
    [current, 'Current registry', '1', '0', '0', '1'],
    [older, 'Different from current registry', '2', '1', '1', '1'],
  ])
  const transitions = [...html.matchAll(/<td[^>]*><code title="([^"]+)">[^<]+<\/code><\/td><td[^>]*>([^<]+)<\/td><td[^>]*>(Yes|No)<\/td>/g)]
  assert.deepEqual(transitions.map(match => match.slice(1)), [
    [current, 'Direct trigger', 'Yes'],
    [older, 'Confirmation', 'No'],
    [older, 'Candidate activation', 'Yes'],
  ])
  assert.match(html, /Entry transitions.*Candidate activations.*Confirmations.*Unique episodes/)
  assert.match(html, /truncated to the latest 3 entry transitions/)
  const legacy = render({ available: true, events })
  assert.match(legacy, /Refresh the research report/)
  assert.doesNotMatch(legacy, /test\.rule|Unique episodes/)
})
