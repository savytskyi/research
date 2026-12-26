import assert from 'node:assert/strict'
import test from 'node:test'
import { shareUnchanged } from '../src/lib/pulseShare.ts'
import type { MarketPulseResponse } from '../shared/types/marketPulse.ts'

test('unchanged parts keep the cached reference; changed parts and scalars are the fresh ones', () => {
  const cached = {
    generatedAt: 'a',
    horizon: 'swing',
    evidence: {
      bullish: [1],
      bearish: []
    },
    catalysts: [{ id: 'x' }],
    wti: { value: 60 }
  } as unknown as MarketPulseResponse
  const fresh = {
    generatedAt: 'b',
    horizon: 'swing',
    evidence: {
      bullish: [1],
      bearish: []
    },
    catalysts: [{ id: 'y' }],
    wti: { value: 60.5 }
  } as unknown as MarketPulseResponse
  const out = shareUnchanged(cached, fresh) as unknown as Record<string, unknown>
  const c = cached as unknown as Record<string, unknown>, f = fresh as unknown as Record<string, unknown>
  assert.equal(out.evidence, c.evidence)        // same content: cached object, memoized section skips
  assert.equal(out.catalysts, f.catalysts)      // changed: fresh
  assert.equal(out.wti, f.wti)                  // a newer price is never replaced by the old one
  assert.equal(out.generatedAt, 'b')            // the computation time is always the fresh one
  assert.deepEqual(out, fresh)                  // content identical to the fresh summary
})
