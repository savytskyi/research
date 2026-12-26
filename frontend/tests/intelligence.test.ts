import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import {
  contractFreshness, disagreementSeverity, explainDisagreement, findDisagreements, futuresAvailability, METHODS, SCIENTIFIC, type FuturesDashboardLike
} from '../shared/lib/intelligence.ts'
import { assessmentReading, buildConclusions, conclusionDisagreements } from '../server/research/intelligence.ts'
import { assessmentPhysical, loadMarketPulse, withSupplyDemand, type MarketPulseLoaders, type Signal } from '../server/research/marketPulse.ts'
import { loadWhatChanged } from '../server/research/whatChanged.ts'
import type { Conclusion } from '../shared/types/intelligence.ts'
import type { DimensionSummary, WhatChangedResponse } from '../shared/types/whatChanged.ts'
import type { InventorySignals } from '../shared/types/inventoryIntel.ts'
import type { SupplyDemandSignals } from '../shared/types/supplyDemand.ts'
import type { PulseFactor } from '../shared/types/marketPulse.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

// Consistency and regression tests across the intelligence layer.

const TODAY = '2026-10-28'
const NOW = new Date('2026-10-28T14:00:00Z')
const contract = (price: number | null) => ({ price })
const curve = (product: string, prices: Array<number | null>, reason: string | null = null) => ({ product, reason, contracts: prices.map(contract) })
const FULL = ['CL', 'BZ', 'HO', 'RB'].map(p => curve(p, [80, 79, 78]))
const dashboard = (over: Partial<FuturesDashboardLike> = {}): FuturesDashboardLike => ({
  status: 'current',
  limitation: null,
  latest: {
    trading_date: '2026-10-27',
    observed_at: '2026-10-27T18:30:00Z',
    price_type: 'settlement'
  },
  curves: FULL,
  ...over
})

// Windows as published by pricing/contracts.py market_closed_window (tests/test_market_closed_freshness.py); EST = UTC-5.
const STALE_AFTER = 1200
const at = (iso: string) => Date.parse(iso)
const quote = (observed: string, trading: string) => ({ price_type: 'live', observed_at: observed, trading_date: trading, delay_seconds: 0 })
const FRIDAY_CLOSE = quote('2026-11-06T21:50:00Z', '2026-11-06')  // Fri 16:50 New York
const FRIDAY_CLOSE_WINDOW = { closedAt: '2026-11-06T22:00:00Z', reopensAt: '2026-11-08T23:00:00Z', until: '2026-11-07T02:05:00Z' }
const FRIDAY_EARLY = quote('2026-11-06T19:26:39.573Z', '2026-11-06')  // production: collector host off from 14:26 New York
const settledOn = (day: string) => ({ price_type: 'settlement', trading_date: day, observed_at: `${day}T19:30:00Z`, delay_seconds: 0 })

test('contract freshness: CME closures label the last quote closed, never current, and missed sessions stale', () => {
  // Normal weekday trading hours.
  const wednesday = quote('2026-11-04T15:00:00Z', '2026-11-04')
  assert.equal(contractFreshness(wednesday, STALE_AFTER, null, at('2026-11-04T15:19:00Z')), 'current')
  assert.equal(contractFreshness(wednesday, STALE_AFTER, null, at('2026-11-04T15:21:00Z')), 'stale')
  // Friday after the close: closed until the settlement is collectible plus one closed-market interval.
  assert.equal(contractFreshness(FRIDAY_CLOSE, STALE_AFTER, FRIDAY_CLOSE_WINDOW, at('2026-11-06T22:30:00Z')), 'closed')
  assert.equal(contractFreshness(FRIDAY_CLOSE, STALE_AFTER, FRIDAY_CLOSE_WINDOW, at('2026-11-07T02:06:00Z')), 'stale')
  // Saturday, Sunday and Monday before the open: Friday's settlement is current; any Friday quote is stale.
  for (const now of ['2026-11-07T17:00:00Z', '2026-11-08T15:23:00Z', '2026-11-08T22:30:00Z', '2026-11-09T13:00:00Z']) {
    assert.equal(contractFreshness(settledOn('2026-11-06'), STALE_AFTER, null, at(now)), 'current', now)
    assert.equal(contractFreshness(FRIDAY_CLOSE, STALE_AFTER, FRIDAY_CLOSE_WINDOW, at(now)), 'stale', now)
    assert.equal(contractFreshness(FRIDAY_EARLY, STALE_AFTER, null, at(now)), 'stale', now)
  }
  // Genuinely missed sessions: a Wednesday settlement on Monday.
  assert.equal(contractFreshness(settledOn('2026-11-04'), STALE_AFTER, null, at('2026-11-09T13:00:00Z')), 'stale')
  // Thanksgiving halt (13:30 New York) until the 18:00 reopen plus the live allowance.
  const thanksgiving = { closedAt: '2026-11-26T18:30:00Z', reopensAt: '2026-11-26T23:00:00Z', until: '2026-11-26T23:20:00Z' }
  const holidayQuote = quote('2026-11-26T18:20:00Z', '2026-11-27')
  assert.equal(contractFreshness(holidayQuote, STALE_AFTER, thanksgiving, at('2026-11-26T20:00:00Z')), 'closed')
  assert.equal(contractFreshness(holidayQuote, STALE_AFTER, thanksgiving, at('2026-11-26T23:30:00Z')), 'stale')
  assert.equal(contractFreshness(null, STALE_AFTER, null, at('2026-11-08T15:00:00Z')), 'unavailable')
})

test('an explicit missing settlement cutoff marks the snapshot stale', () => {
  const settlement = settledOn('2026-10-27')
  assert.equal(contractFreshness(settlement, STALE_AFTER, null, NOW.getTime()), 'current')
  assert.equal(contractFreshness(settlement, STALE_AFTER, null, NOW.getTime(), null), 'stale')
  assert.equal(futuresAvailability(dashboard({ settlementStaleAt: null }), { today: TODAY }).status, 'stale')
})

test('futures availability: a closed market is described as the last session, not as live', () => {
  const closed = futuresAvailability(dashboard({ status: 'closed', marketClosed: FRIDAY_CLOSE_WINDOW,
    latest: { trading_date: '2026-11-06', observed_at: FRIDAY_CLOSE.observed_at, price_type: 'live' } }), { today: '2026-11-06' })
  assert.equal(closed.status, 'ok')
  assert.match(closed.detail, /CME Globex closed since 2026-11-06T22:00:00Z: last marks of the 2026-11-06 session \(not live\)/)
  const sunday = futuresAvailability(
    dashboard({
      status: 'stale',
      latest: {
        trading_date: '2026-11-06',
        observed_at: FRIDAY_EARLY.observed_at,
        price_type: 'live'
      }
    }),
    { today: '2026-11-08' }
  )
  assert.deepEqual([sunday.status, sunday.detail], ['stale', 'Live feed not updating; last marks from 2026-11-06'])
})

test('futures availability: one verdict with explicit precedence', () => {
  assert.equal(futuresAvailability(dashboard(), { today: TODAY }).status, 'ok')
  assert.equal(futuresAvailability(null, { today: TODAY, error: 'boom' }).status, 'unavailable')
  assert.equal(futuresAvailability(null, { today: TODAY }).status, 'unavailable')
  const none = futuresAvailability(dashboard({ status: 'unavailable', latest: null, limitation: 'No entitled contract feed configured' }), { today: TODAY })
  assert.deepEqual([none.status, none.detail], ['unavailable', 'No entitled contract feed configured'])
  // A snapshot exists but the CL curve is not usable: never "ok" (the old What Changed bug).
  const noCurve = futuresAvailability(dashboard({ curves: [curve('CL', [80, null], 'Missing contract price')] }), { today: TODAY })
  assert.equal(noCurve.status, 'unavailable')
  assert.match(noCurve.detail, /No usable CL curve \(Missing contract price\)/)
  const old = futuresAvailability(
    dashboard({
      status: 'current',
      latest: {
        trading_date: '2026-10-22',
        observed_at: '2026-10-22T18:30:00Z',
        price_type: 'settlement'
      }
    }),
    { today: TODAY }
  )
  assert.deepEqual([old.status, old.detail], ['stale', 'Latest futures session 2026-10-22 is 6 days old (limit 4)'])
  const liveStale = futuresAvailability(
    dashboard({
      status: 'stale',
      latest: {
        trading_date: '2026-10-28',
        observed_at: '2026-10-28T13:00:00Z',
        price_type: 'live'
      }
    }),
    { today: TODAY }
  )
  assert.equal(liveStale.status, 'stale')
  assert.match(liveStale.detail, /Live feed not updating/)
  const partial = futuresAvailability(dashboard({ curves: [curve('CL', [80, 79]), curve('BZ', [])] }), { today: TODAY })
  assert.deepEqual([partial.status, partial.missingProducts], ['partial', ['BZ', 'HO', 'RB']])
  // Stale outranks partial.
  assert.equal(
    futuresAvailability(
      dashboard({
        curves: [curve(
          'CL',
          [
            80,
            79
          ]
        )],
        latest: {
          trading_date: '2026-10-20',
          price_type: 'settlement'
        }
      }),
      { today: TODAY }
    ).status,
    'stale'
  )
})

async function pricingRoot(payload: unknown) {
  const root = await mkdtemp(join(tmpdir(), 'intel-'))
  const bytes = Buffer.from(JSON.stringify(payload))
  const sha = createHash('sha256').update(bytes).digest('hex')
  const file = `contract_dashboard-${sha}.json`
  await mkdir(join(root, 'data/derived/pricing'), { recursive: true })
  await writeFile(join(root, 'data/derived/pricing', file), bytes)
  await writeFile(join(root, 'data/derived/pricing/index.json'), JSON.stringify({ series: [], curves: { contracts: { file, sha256: sha } } }))
  return root
}

const pulseLoaders = (contracts: unknown): MarketPulseLoaders => {
  const fail = () => Promise.reject(new Error('offline'))
  return { whatChanged: fail, signals: fail, events: fail, contracts: async () => contracts, opec: fail, steo: fail, rigs: fail }
}

test('What Changed and Market Pulse report the same futures status for the same dashboard', async () => {
  // The pricing loader ages the snapshot with the real clock, so the dates here are relative to it.
  const now = new Date()
  const ago = (days: number) => new Date(now.getTime() - days * 86_400_000).toISOString().slice(0, 10)
  const session = (days: number) => ({ trading_date: ago(days), observed_at: `${ago(days)}T18:30:00.000Z`, price_type: 'settlement' })
  const cases: Array<[string, Record<string, unknown>]> = [
    [
      'unavailable',
      {
        status: 'unavailable',
        limitation: 'No IBKR futures curve retained yet',
        latest: null,
        curves: [curve(
          'CL',
          [],
          'Missing curve'
        )],
        spreads: []
      }
    ],
    ['unavailable', { latest: session(0), curves: [curve('CL', [null, null], 'Missing contract price')], spreads: [] }],
    ['stale', { latest: session(6), curves: FULL, spreads: [] }],
    ['partial', { latest: session(0), curves: [curve('CL', [80, 79])], spreads: [] }],
    ['ok', { latest: session(0), curves: FULL, spreads: [] }]
  ]
  for (const [expected, payload] of cases) {
    const root = await pricingRoot(payload)
    try {
      const fail = async () => {
        throw new Error('offline')
      }
      const feed = await loadWhatChanged(root, { eia: fail, cot: fail }, { now })
      // Pulse receives what the pricing loader returns for the same file (`current` when it has a fresh snapshot).
      const pulse = await loadMarketPulse(pulseLoaders({ ...payload, status: payload.status ?? (expected === 'stale' ? 'stale' : 'current') }), { now })
      const wc = feed.sources.find(s => s.id === 'contracts')!, mp = pulse.quality.sources.find(s => s.id === 'contracts')!
      assert.equal(wc.status, expected, `What Changed: ${JSON.stringify(payload)}`)
      assert.equal(mp.status, expected, `Market Pulse: ${JSON.stringify(payload)}`)
      assert.equal(pulse.futures.status, expected)
      if (expected !== 'ok') assert.equal(wc.detail, mp.detail)
    } finally { await rm(root, { recursive: true, force: true }) }
  }
})

const base = (over: Partial<Conclusion>): Conclusion => ({
  id: 'x', engine: 'assessment', layer: 'interpretation', title: 'A', topic: 'inventories', reading: 'bullish', label: 'bullish', scope: 's', horizon: 'h',
  window: 'week', source: { name: 'EIA', dataset: 'EIA WPSR', periodStart: null, periodEnd: '2026-10-16', released: null },
  method: { ...METHODS.inventory_tightness }, quality: { status: 'ok', confidence: null, notes: [] }, supporting: [], opposing: [], link: '/', ...over
})

test('disagreements name their reasons and keep genuine conflicts', () => {
  assert.equal(disagreementSeverity('bullish', 'bearish'), 'opposite')
  assert.equal(disagreementSeverity('bullish', 'mixed'), 'partial')
  assert.equal(disagreementSeverity('bullish', 'unknown'), null)
  assert.equal(disagreementSeverity('mixed', 'neutral'), null)
  const a = base({ id: 'a', title: 'Weekly' })
  const same = explainDisagreement(a, base({ id: 'b', title: 'Other', reading: 'bearish' }))!
  assert.deepEqual(same.reasons.map(r => r.kind), ['conflicting_observations'])
  const monthly = base({ id: 'c', title: 'Monthly', reading: 'bearish', window: '3 months vs prior 3', method: { ...METHODS.sd_balance_direction },
    source: { name: 'STEO', dataset: 'EIA STEO world balance', periodStart: null, periodEnd: '2026-09-30', released: '2026-10-06' } })
  const d = explainDisagreement(a, monthly)!
  assert.deepEqual(d.reasons.map(r => r.kind), ['different_periods', 'reporting_delay', 'different_datasets', 'different_methodologies'])
  assert.match(d.reasons[1].text, /Monthly has data through 2026-09-30, Weekly through 2026-10-16 \(16 days apart\)/)
  assert.equal(explainDisagreement(a, base({ id: 'e', topic: 'supply', reading: 'bearish' })), null)  // different topics never compared
  assert.equal(findDisagreements([a, monthly, base({ id: 'f', reading: 'mixed' })])[0].severity, 'opposite')
})

test('every editorial or unvalidated method is labelled as such', () => {
  for (const id of ['assessment_dimension', 'assessment_overall', 'inventory_tightness', 'sd_balance_direction', 'market_structure_listed']) {
    assert.equal(METHODS[id].calibration, 'editorial', id)
  }
  assert.equal(METHODS.pulse_vote.calibration, 'unvalidated')
  assert.equal(METHODS.trading_candidate.calibration, 'unvalidated')
  assert.ok(Object.values(METHODS).every(m => m.thresholds.length && /\.md$/.test(m.doc)))
})

const dim = (name: DimensionSummary['name'], direction: string | null, confidence = 'low', state = 'directional evidence', familyVotes: Record<string, string> = {}): DimensionSummary => ({
  name,
  title: name,
  available: true,
  direction,
  state,
  confidence,
  regime: null,
  basis: null,
  freshness: 'fresh',
  latestObservation: null,
  familyVotes,
  changes: 0,
  link: '/oil-market'
})

const intel: InventorySignals = {
  as_of: NOW.toISOString(),
  latest_weekly_period: '2026-10-16',
  outcome: 'tightening',
  explanation: '',
  weights: { tightening: 4.5, loosening: 1.9 },
  counts: { tightening: 2, loosening: 1, neutral: 0, unknown: 0 },
  caveat: '',
  link: '/inventories',
  notes: [],
  metrics: [],
  signals: [
    {
      id: 'crude:level',
      metric: 'crude',
      label: 'US crude level',
      direction: 'tightening',
      weight: 1,
      explanation: '',
      period: '2026-10-16',
      link: null
    },
    {
      id: 'cushing:level',
      metric: 'cushing',
      label: 'Cushing level',
      direction: 'loosening',
      weight: 0.8,
      explanation: '',
      period: '2026-10-16',
      link: null
    }
  ] as InventorySignals['signals']
}
const sd: SupplyDemandSignals = {
  as_of: NOW.toISOString(), link: '/supply-demand', release: { vintage: '2026-10', released: '2026-10-06', history_end: '2026-09' },
  direction: 'loosening', state: 'deficit', text: '', balance: { avg3: -1882, prior_avg3: -2600, change: 718, uncertainty: 555, period: '2026-09' },
  supply: { period: '2026-09', value: 100000, mom: 890, yoy: -7532 }, demand: null, signals: [], sources: [], caveat: ''
}

test('conclusions carry scope, horizon, period, method, quality and evidence; risk and candidates never vote', () => {
  const dimensions = new Map<string, DimensionSummary>([
    [
      'inventories',
      dim(
        'inventories',
        'bullish',
        'low',
        'conflicting evidence',
        {
          'US crude': 'bullish',
          'Official inventories': 'neutral'
        }
      )
    ],
    ['supply', dim('supply', 'neutral', 'low', 'conflicting evidence', { 'US production': 'bullish', 'International production': 'bearish' })]
  ])
  const conclusions = buildConclusions({
    horizon: 'swing',
    horizonWindow: '1–6 weeks',
    dimensions,
    inventory: intel,
    supplyDemand: sd,
    marketStructure: null,
    assessment: {
      asOf: TODAY,
      methodology: 'oil-evidence-v4',
      overall: {
        direction: 'neutral',
        state: 'conflicting evidence',
        confidence: 'low',
        familyVotes: {
          inventories: 'bullish',
          supply: 'neutral'
        }
      }
    },
    futures: futuresAvailability(dashboard(), { today: TODAY }),
    signalVotes: {},
    tradingSignals: null,
    riskWarnings: [{ topic: 'positioning', text: 'Managed money at the 13th percentile' }]
  })
  for (const c of conclusions) {
    assert.ok(c.scope && c.horizon && c.window && c.source.dataset && c.method.summary && c.quality.status, c.id)
  }
  const byId = new Map(conclusions.map(c => [c.id, c]))
  assert.equal(byId.get('assessment:physical')!.reading, 'mixed')
  assert.deepEqual(byId.get('assessment:inventories')!.supporting, ['US crude: bullish'])
  assert.deepEqual(byId.get('assessment:supply')!.opposing, ['International production: bearish'])
  assert.deepEqual(
    [
      byId.get('inventory_intel:inventories')!.supporting,
      byId.get('inventory_intel:inventories')!.opposing
    ],
    [
      ['US crude level'],
      ['Cushing level']
    ]
  )
  const balance = byId.get('supply_demand:physical')!
  assert.deepEqual(
    [
      balance.reading,
      balance.label,
      balance.source.periodEnd,
      balance.quality.status
    ],
    [
      'bearish',
      'deficit (implied draw) · loosening',
      '2026-09-30',
      'estimate'
    ]
  )
  assert.equal(byId.get('market_pulse:risk:0')!.layer, 'risk_warning')
  const disagreements = conclusionDisagreements(conclusions)
  assert.ok(disagreements.every(d => !d.a.startsWith('market_pulse:risk') && !d.b.startsWith('market_pulse:risk')))
  assert.ok(disagreements.some(d => d.a === 'assessment:physical' && d.b === 'supply_demand:physical' && d.severity === 'partial'))
  // Two readings that agree are not reported as a disagreement.
  assert.ok(!disagreements.some(d => d.a === 'assessment:inventories' && d.b === 'inventory_intel:inventories'))
})

test('Market Pulse physical fundamentals reference the saved assessment overall instead of recomputing', () => {
  const readings = { supply: 'bullish', demand: 'bullish', inventories: 'mixed' } as const
  assert.equal(assessmentPhysical(null, readings).reading, 'bullish')
  assert.match(assessmentPhysical(null, readings).explanation, /Derived from the dimensions/)
  const overall = assessmentPhysical(
    {
      direction: 'neutral',
      state: 'conflicting evidence',
      confidence: 'low',
      familyVotes: { inventories: 'bullish' }
    },
    readings
  )
  assert.equal(overall.reading, 'mixed')
  assert.match(overall.explanation, /Overall neutral, low confidence \(conflicting evidence\); inventories bullish/)
  assert.equal(assessmentReading('neutral', 'insufficient', 'insufficient evidence'), 'unknown')
  assert.equal(assessmentReading('not_directional', 'medium', 'descriptive regime'), 'not_directional')
})

test('the Supply card states the balance state beside its direction', () => {
  const factor: PulseFactor = { key: 'supply', label: 'Supply', reading: 'mixed', state: '', summary: 'Assessment: neutral.', confidence: null,
    counts: { bullish: 0, bearish: 0, neutral: 0 }, evidence: [], warnings: [] }
  assert.match(withSupplyDemand(factor, sd, null).summary, /−1,882 kb\/d \(3-month avg to 2026-09, ±555\): deficit \(implied draw\), loosening vs the prior 3 months/)
})

test('no user-facing string in a Pulse response uses scientific notation', async () => {
  const signal: Signal = {
    id: 'sig1',
    headline: '',
    tier: 'high',
    period: '2026-10-16',
    value: 412517,
    unit: 'kb',
    frequency: 'weekly',
    series: {
      key: 'catalog:abc',
      source: 'EIA',
      dataset: 'us_commercial_crude_stocks_weekly',
      metric: 'stocks',
      product: 'crude',
      country: 'US',
      geography: 'United States',
      title: 'U.S. crude stocks'
    },
    change: -0.00003,
    pct_change: -0.0000001,
    previous_period: '2026-10-09',
    seasonal_deviation_pct: 1e-7,
    percentile: 5,
    primary_baseline: { kind: 'modeled', label: 'Modeled', value: 418125, deviation: -5608, units: 'kb' },
    statistical_score: 97,
    direction: 'bullish',
    direction_market: 'crude_oil',
    direction_rationale: 'Larger draw / smaller build than the same-season norm (deviation -31,870 kb).',
    confidence: { label: 'high' },
    positioning_state: null,
    profile: 'inventory',
    freshness: {
      status: 'fresh',
      age_days: 9,
      limit_days: 21,
      period_end: '2026-10-16'
    },
    development: { detected_at: '2026-10-22T15:00:00Z', status: 'new_release' }
  }
  const feed: WhatChangedResponse = {
    generatedAt: NOW.toISOString(),
    window: 'latest',
    today: TODAY,
    thresholds: {
      high: 95,
      medium: 80,
      low: 60
    },
    items: [],
    suppressed: 0,
    sources: [],
    dimensions: [dim(
      'inventories',
      'bullish'
    )],
    assessment: {
      id: 'x',
      asOf: TODAY,
      previousId: null,
      methodology: 'oil-evidence-v4',
      overall: null
    }
  }
  const fail = () => Promise.reject(new Error('offline'))
  const pulse = await loadMarketPulse({
    whatChanged: async () => feed,
    signals: async () => ({
      as_of: NOW.toISOString(),
      total: 1,
      items: [signal],
      status: null
    }),
    events: fail,
    contracts: fail,
    opec: fail,
    steo: fail,
    rigs: fail,
    supplyDemand: async () => sd,
    inventory: async () => intel
  }, { now: NOW })
  const strings: string[] = []
  const walk = (x: unknown, key = ''): void => {
    if (typeof x === 'string' && !/id$|Id$|key$|Key$|digest/.test(key)) strings.push(x)
    else if (Array.isArray(x)) x.forEach(v => walk(v, key))
    else if (x && typeof x === 'object') Object.entries(x).forEach(([k, v]) => walk(v, k))
  }
  walk(pulse)
  assert.ok(strings.length > 20)
  const bad = strings.filter(s => SCIENTIFIC.test(s))
  assert.deepEqual(bad, [])
  assert.ok(SCIENTIFIC.test('deviation -3.187e+04 kb'))
  assert.ok(!SCIENTIFIC.test('catalog:1e596edf6bc5f620faf843cf'))
})
