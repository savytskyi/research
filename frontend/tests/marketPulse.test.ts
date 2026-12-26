import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  buildCatalysts, dimensionReading, estimateMonthly, fitsHorizon, fromSignal, horizonImplication, leanOf, loadMarketPulse, parseHorizon,
  physicalReading, rankChanges, signalLink, signalTitle, type MarketPulseLoaders, type Signal
} from '../server/research/marketPulse.ts'
import { catalystWhen, countdown, horizonFromSearch, implicationTone } from '../src/lib/marketPulse.ts'
import type { ChangeItem, DimensionSummary, WhatChangedResponse } from '../shared/types/whatChanged.ts'
import type { Catalyst, PulseFactor } from '../shared/types/marketPulse.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

const NOW = new Date('2026-10-25T14:00:00Z')

function signal(overrides: Partial<Signal> & { series?: Partial<Signal['series']> } = {}): Signal {
  const { series, ...rest } = overrides
  return {
    id: 'sig1', headline: '', tier: 'high', period: '2026-10-16', value: 412517, unit: 'kb', frequency: 'weekly',
    series: { key: 'catalog:abc', source: 'EIA', dataset: 'us_commercial_crude_stocks_weekly', metric: 'stocks', product: 'crude',
      country: 'US', geography: 'United States', title: 'U.S. ending stocks of crude oil excluding SPR', ...series },
    change: -3060, pct_change: -0.74, previous_period: '2026-10-09', seasonal_deviation_pct: -3.7, percentile: 5,
    primary_baseline: { kind: 'modeled', label: 'Modeled', value: 418125, deviation: -5608, units: 'kb' },
    statistical_score: 97, direction: 'bullish', direction_market: 'crude_oil', direction_rationale: 'Larger draw than the same-season norm.',
    confidence: { label: 'high' }, positioning_state: null, profile: 'inventory',
    freshness: { status: 'fresh', age_days: 9, limit_days: 21, period_end: '2026-10-16' },
    development: { detected_at: '2026-10-22T15:00:00Z', status: 'new_release' }, ...rest
  }
}

function item(overrides: Partial<ChangeItem> = {}): ChangeItem {
  return {
    id: 'options/x', category: 'options', dimension: 'options', title: 'Call volume', source: 'Options analytics', link: '/options-flow/oi-volume',
    previous: 10, current: 200, change: 190, unit: '', previousLabel: '10', currentLabel: '200', changeLabel: '20× average',
    previousDate: '2026-10-22', currentDate: '2026-10-23', timestamp: null, score: 96, significance: 'high', basis: [],
    explanation: '', stale: false, staleReason: null, ...overrides
  }
}

const dimension = (name: DimensionSummary['name'], direction: string | null, confidence = 'medium', state = 'directional evidence'): DimensionSummary => ({
  name, title: name, available: true, direction, state, confidence, regime: null, basis: state, freshness: 'fresh', changes: 0, link: '/oil-market'
})

test('physical fundamentals need two agreeing dimensions and none opposing', () => {
  assert.equal(physicalReading({ supply: 'bullish', demand: 'bullish', inventories: 'mixed' }).reading, 'bullish')
  assert.equal(physicalReading({ supply: 'bearish', demand: 'bearish', inventories: 'unknown' }).reading, 'bearish')
  assert.equal(physicalReading({ supply: 'bullish', demand: 'bearish', inventories: 'bullish' }).reading, 'mixed')
  assert.equal(physicalReading({ supply: 'bullish', demand: 'mixed', inventories: 'mixed' }).reading, 'mixed')
  assert.equal(physicalReading({ supply: 'bullish', demand: 'unknown', inventories: 'unknown' }).reading, 'unknown')
  // Insufficient evidence is unknown, never a neutral vote.
  assert.equal(dimensionReading(dimension('demand', 'neutral', 'insufficient', 'insufficient evidence')), 'unknown')
  assert.equal(dimensionReading(undefined), 'unknown')
  assert.equal(dimensionReading(dimension('supply', 'neutral', 'low', 'conflicting evidence')), 'mixed')
})

test('lean needs enough weight, twice the opposing weight and a margin', () => {
  assert.equal(leanOf([{ implication: 'bullish', tier: 'high' }]).lean, 'unknown')
  assert.equal(leanOf([{ implication: 'bullish', tier: 'high' }, { implication: 'bullish', tier: 'medium' }]).lean, 'bullish')
  assert.equal(
    leanOf([
      {
        implication: 'bullish',
        tier: 'high'
      },
      {
        implication: 'bullish',
        tier: 'medium'
      },
      {
        implication: 'bearish',
        tier: 'high'
      }
    ]).lean,
    'mixed'
  )
  assert.equal(
    leanOf([
      {
        implication: 'bearish',
        tier: 'high'
      },
      {
        implication: 'bearish',
        tier: 'high'
      },
      {
        implication: 'neutral',
        tier: 'high'
      }
    ]).lean,
    'bearish'
  )
  assert.deepEqual(leanOf([{ implication: 'unclassified', tier: 'high' }]).weights, { bullish: 0, bearish: 0 })
})

test('signals become changes with geography, evidence context, routes and honest percentages', () => {
  const change = fromSignal(signal())!
  assert.equal(change.title, 'U.S. ending stocks of crude oil excluding SPR')
  assert.equal(change.changeLabel, '−3,060 kb')
  assert.equal(change.previousLabel, '415,577 kb')
  assert.equal(change.link, '/eia/crude-stocks')
  assert.equal(change.implication, 'bullish')
  assert.ok(change.context.some(text => /modeled/.test(text)))
  const jodi = fromSignal(signal({
    series: {
      source: 'JODI',
      dataset: 'crude_production_kbd',
      geography: 'Saudi Arabia',
      country: 'SA',
      title: 'Crude production',
      metric: 'production'
    },
    profile: 'production'
  }))!
  assert.equal(jodi.title, 'Saudi Arabia: Crude production')
  assert.equal(jodi.link, '/jodi/country/SA')
  assert.equal(jodi.group, 'supply')
  const cot = fromSignal(signal({
    unit: 'contracts',
    pct_change: null,
    direction: 'unknown',
    profile: 'positioning',
    series: {
      source: 'CFTC',
      dataset: 'cl_nymex',
      geography: 'Global',
      country: null,
      title: 'cl_nymex managed money net'
    }
  }))!
  assert.equal(cot.title, 'WTI (NYMEX) managed money net')
  assert.equal(cot.pctChange, null)
  assert.equal(cot.implication, 'unclassified')
  assert.equal(cot.layer, 'financial')
  const cotSeries = (title: string) => ({ source: 'CFTC', dataset: 'cl_nymex', geography: 'Global', country: null, title, metric: 'positioning' })
  const lowLength = fromSignal(signal({
    unit: 'contracts',
    value: 21_728,
    percentile: 6,
    direction: 'unknown',
    profile: 'positioning',
    positioning_state: 'extended_low',
    series: cotSeries('cl_nymex managed money net')
  }))!
  assert.ok(lowLength.context.includes('Net long, historically low net length vs 3Y range'))
  assert.ok(!lowLength.context.some(text => /short/i.test(text)))
  const grossShorts = fromSignal(signal({
    unit: 'contracts',
    value: 180_000,
    percentile: 95,
    direction: 'unknown',
    profile: 'positioning',
    positioning_state: 'extended_high',
    series: cotSeries('cl_nymex managed money short')
  }))!
  assert.ok(grossShorts.context.includes('Gross shorts historically high vs 3Y range'))
  assert.equal(fromSignal(signal({ tier: 'noise' })), null)
  const stale = fromSignal(signal({ freshness: { status: 'stale', age_days: 900, limit_days: 10, period_end: '2024-04-05' } }))!
  assert.ok(stale.stale && /900 days/.test(stale.staleReason!))
  assert.equal(signalTitle({ ...signal().series, geography: 'World', title: 'Total liquids' }), 'World: Total liquids')
  assert.equal(
    signalLink({
      frequency: 'monthly',
      series: {
        ...signal().series,
        source: 'EIA International',
        dataset: 'monthly_production',
        country: 'RU',
        metric: 'production'
      }
    }),
    '/energy/countries/RU/production'
  )
})

test('top changes de-duplicate engines, cap each group and respect the horizon', () => {
  const signals = Array.from({ length: 5 }, (_, i) => signal({ id: `s${i}`, statistical_score: 90 - i }))
  const items = [
    item({ id: 'eia/dup', category: 'inventories', dimension: 'inventories' }),
    item({ id: 'notice', category: 'notices', dimension: 'physical', score: 85, significance: 'medium', currentDate: '2026-10-24' }),
    item({ id: 'opt', category: 'options' })
  ]
  const swing = rankChanges(signals, items, 'swing', NOW)
  assert.equal(swing.changes.filter(c => c.group === 'inventories').length, 3)
  assert.ok(!swing.changes.some(c => c.id === 'change:eia/dup'), 'what-changed inventories are covered by market signals')
  assert.ok(!swing.changes.some(c => c.group === 'options'), 'strike-level options flow is short-term only')
  assert.ok(swing.changes.some(c => c.id === 'change:notice'))
  assert.equal(swing.changes[0].tier, 'high')
  const short = rankChanges(signals, items, 'short', NOW)
  assert.ok(short.changes.some(c => c.group === 'options'))
  // Without market signals the change feed's own fundamentals stay.
  assert.ok(rankChanges(null, items, 'swing', NOW).changes.some(c => c.id === 'change:eia/dup'))
  const monthly = fromSignal(signal({ frequency: 'monthly', period: '2026-06-01', profile: 'production' }))!
  assert.equal(fitsHorizon(monthly, 'swing', NOW), false)
  assert.equal(fitsHorizon(monthly, 'long', NOW), true)
  assert.equal(fitsHorizon(fromSignal(signal({ frequency: 'daily', profile: 'price', period: '2026-10-20' }))!, 'long', NOW), false)
})

test('monthly releases are estimated from stored release days and flagged when not collected', () => {
  const vintages = ['05', '06', '07', '08', '09'].map(m => ({ vintage: `2026-${m}`, released: `2026-${m}-${m === '07' ? '15' : '12'}` }))
  const estimate = estimateMonthly({ latest: '2026-09', vintages }, NOW)!
  assert.equal(estimate.at.slice(0, 10), '2026-10-12')
  assert.equal(estimate.status, 'overdue')
  assert.equal(estimateMonthly({ latest: '2026-09', vintages }, new Date('2026-10-01T00:00:00Z'))!.status, 'upcoming')
  assert.equal(estimateMonthly({ latest: '2026-09', vintages: vintages.slice(0, 2) }, NOW), null)
})

test('catalysts come from the calendar, release rules or stored history, never invented', () => {
  const event = (id: string, at: string) => ({
    id,
    title: 'EIA Weekly Petroleum Status Report',
    source: 'EIA',
    scheduled_at: at,
    schedule_basis: 'rule',
    display_status: 'upcoming',
    consensus_entered: 0
  })
  const catalysts = buildCatalysts({
    events: [
      event(
        'eia_wpsr:2026-10-23',
        '2026-10-28T14:30:00Z'
      ),
      event(
        'eia_wpsr:2026-10-30',
        '2026-11-04T15:30:00Z'
      ),
      event(
        'eia_wpsr:2026-11-06',
        '2026-11-12T16:00:00Z'
      )
    ],
    eventsError: null,
    latest: { cftc_cot: '2026-10-20', baker_hughes: null },
    opec: null,
    steo: null,
    contracts: null
  }, NOW)
  assert.equal(catalysts.filter(c => c.id.startsWith('event:eia_wpsr')).length, 2)
  assert.match(catalysts[0].basisNote, /no consensus recorded/)
  const cot = catalysts.find(c => c.id === 'cftc_cot')!
  // No backend calendar: the weekday-rule date is a fallback estimate, labelled as such.
  assert.equal(cot.basis, 'estimated')
  assert.match(cot.basisNote, /estimated from the weekday rule/)
  assert.equal(cot.at, '2026-10-30T19:30:00.000Z')
  const rigs = catalysts.find(c => c.id === 'baker_hughes')!
  assert.equal(rigs.at, null)
  assert.equal(rigs.basis, 'unknown')
  assert.equal(catalysts.find(c => c.id === 'opec_momr')!.at, null)
  assert.ok(!catalysts.some(c => c.id === 'cl_expiry'), 'no expiry without a contract curve')
})

test('holiday: rule catalysts take the backend calendar date (Veterans Day COT on Monday)', () => {
  const now = new Date('2026-11-12T12:00:00Z')
  const catalysts = buildCatalysts({ events: [], eventsError: null, opec: null, steo: null, contracts: null,
    latest: { cftc_cot: '2026-11-03', ice_cot: '2026-11-03' },
    calendars: { cftc_cot: { last_expected: '2026-11-06T20:30:00+00:00', next_expected: '2026-11-16T20:30:00+00:00' },
      ice_cot: { last_expected: '2026-11-06T18:30:00+00:00', next_expected: '2026-11-13T18:30:00+00:00' } } }, now)
  const cot = catalysts.find(c => c.id === 'cftc_cot')!
  assert.equal(cot.at, '2026-11-16T20:30:00.000Z')
  assert.equal(cot.status, 'upcoming')
  assert.equal(cot.basis, 'rule')
  assert.match(cot.basisNote, /holiday shifts applied/)
  assert.match(cot.basisNote, /Expected release; covers 2026-11-10/)
})

test('Veterans Day: each COT catalyst follows its own leg (ICE Brent Friday, CFTC Monday)', () => {
  const calendars = { cftc_cot: { last_expected: '2026-11-06T20:30:00+00:00', next_expected: '2026-11-16T20:30:00+00:00' },
    ice_cot: { last_expected: '2026-11-13T18:30:00+00:00', next_expected: '2026-11-20T18:30:00+00:00' } }
  // Before ICE's Friday release both legs end at Nov 3; ICE is due Friday 13 Nov, the CFTC Monday 16 Nov.
  const before = buildCatalysts({ events: [], eventsError: null, opec: null, steo: null, contracts: null,
    latest: { cftc_cot: '2026-11-03', ice_cot: '2026-11-03' },
    calendars: { ...calendars, ice_cot: { last_expected: '2026-11-06T18:30:00+00:00', next_expected: '2026-11-13T18:30:00+00:00' } } },
    new Date('2026-11-13T12:00:00Z'))
  assert.equal(before.find(c => c.id === 'ice_cot')!.at, '2026-11-13T18:30:00.000Z')
  // After ICE published Nov 10: Brent's next report covers Nov 17; WTI still waits for Nov 10 on Monday.
  const after = buildCatalysts({ events: [], eventsError: null, opec: null, steo: null, contracts: null,
    latest: { cftc_cot: '2026-11-03', ice_cot: '2026-11-10' }, calendars }, new Date('2026-11-14T12:00:00Z'))
  const ice = after.find(c => c.id === 'ice_cot')!, cftc = after.find(c => c.id === 'cftc_cot')!
  assert.equal(ice.at, '2026-11-20T18:30:00.000Z')
  assert.match(ice.basisNote, /covers 2026-11-17/)
  assert.equal(cftc.at, '2026-11-16T20:30:00.000Z')
  assert.match(cftc.basisNote, /covers 2026-11-10/)
})

test('Market Pulse takes each COT leg date from its own What Changed source, never the newer of the two', async () => {
  const fail = () => Promise.reject(new Error('offline'))
  const base = feed()
  const whatChanged = { ...base, sources: [...base.sources.filter(s => s.id !== 'cot'),
    { id: 'cot_wti', label: 'COT positioning · WTI (CFTC)', status: 'ok' as const, latest: '2026-11-03', detail: null, link: '/cot/wti/managed-money' },
    { id: 'cot_brent', label: 'COT positioning · Brent (ICE)', status: 'ok' as const, latest: '2026-11-10', detail: null, link: '/cot/brent/managed-money' }] }
  const loaders: MarketPulseLoaders = { whatChanged: async () => whatChanged, signals: fail, events: fail, contracts: fail, opec: fail, steo: fail, rigs: fail }
  const pulse = await loadMarketPulse(loaders, { now: new Date('2026-11-14T12:00:00Z') })
  const cftc = pulse.catalysts.find(c => c.id === 'cftc_cot'), ice = pulse.catalysts.find(c => c.id === 'ice_cot')
  assert.ok(cftc && ice, 'both COT catalysts are listed')
  assert.match(cftc.basisNote, /covers 2026-11-10/, 'the WTI leg is not marked current by the newer Brent report')
  assert.match(ice.basisNote, /covers 2026-11-17/)
})

const factor = (key: PulseFactor['key'], reading: PulseFactor['reading']): PulseFactor => ({ key, label: key, reading, state: '', summary: '', confidence: null,
  counts: { bullish: 0, bearish: 0, neutral: 0 }, evidence: [], warnings: [] })

test('implications separate observations, interpretations and hypothetical scenarios', () => {
  const pool = [
    fromSignal(signal({ id: 'a' }))!,
    fromSignal(signal({ id: 'b', tier: 'medium' }))!,
    fromSignal(signal({
      id: 'c',
      direction: 'bearish',
      profile: 'consumption',
      series: {
        dataset: 'us_distillate_product_supplied_weekly',
        title: 'Distillate supplied'
      }
    }))!,
    fromSignal(signal({
      id: 'd',
      direction: 'bearish',
      tier: 'medium',
      profile: 'consumption',
      series: {
        dataset: 'us_gasoline_product_supplied_weekly',
        title: 'Gasoline supplied'
      }
    }))!
  ]
  const wpsr: Catalyst = {
    id: 'event:eia_wpsr:x',
    title: 'WPSR',
    source: 'EIA',
    at: '2026-10-28T14:30:00Z',
    basis: 'rule',
    basisNote: '',
    status: 'upcoming',
    updates: '',
    link: '/events'
  }
  const mixed = horizonImplication('swing', pool, { structure: factor('structure', 'unavailable'), risk: factor('risk', 'normal'), wpsr, now: NOW })
  assert.equal(mixed.lean, 'mixed')
  assert.ok(mixed.statements.some(s => s.kind === 'observation'))
  assert.match(mixed.statements.find(s => s.kind === 'interpretation')!.text, /No directional thesis/)
  assert.ok([...mixed.confirms, ...mixed.invalidates].every(s => s.kind === 'scenario' && /^Hypothetical/.test(s.text)))
  assert.match(mixed.confirms[0].text, /next check: EIA WPSR 2026-10-28/)
  assert.ok(mixed.gaps.some(g => /curve/i.test(g)))
  const bullish = horizonImplication('swing', pool.slice(0, 2), { structure: factor('structure', 'confirms'), risk: factor('risk', 'normal'), wpsr, now: NOW })
  assert.equal(bullish.lean, 'bullish')
  assert.ok(bullish.confirms.length && bullish.invalidates.length)
  assert.ok(bullish.invalidates.some(s => /building/.test(s.text)))
})

const feed = (): WhatChangedResponse => ({
  generatedAt: NOW.toISOString(), window: 'latest', today: '2026-10-25', thresholds: { high: 95, medium: 80, low: 60 },
  items: [item({ id: 'notice', category: 'notices', dimension: 'physical', currentDate: '2026-10-24' })], suppressed: 0,
  sources: [{ id: 'contracts', label: 'Futures', status: 'ok', latest: null, detail: null, link: '/pricing' },
    { id: 'eia', label: 'EIA weekly', status: 'ok', latest: '2026-10-16', detail: null, link: '/eia/overview' },
    { id: 'cot', label: 'COT', status: 'ok', latest: '2026-10-20', detail: null, link: '/cot/wti/managed-money' }],
  dimensions: [dimension('supply', 'bullish'), dimension('demand', 'bullish'), dimension('inventories', 'neutral', 'low', 'conflicting evidence'),
    dimension('curve', 'neutral', 'insufficient', 'insufficient evidence'), dimension('positioning', 'bearish')],
  assessment: { id: 'x', asOf: '2026-10-25', previousId: null, methodology: 'oil-evidence-v4' }
})

test('the pulse reports missing sources instead of filling them in', async () => {
  const fail = () => Promise.reject(new Error('offline'))
  const loaders: MarketPulseLoaders = { whatChanged: fail, signals: fail, events: fail, contracts: fail, opec: fail, steo: fail, rigs: fail }
  const pulse = await loadMarketPulse(loaders, { now: NOW })
  assert.equal(pulse.wti, null)
  assert.equal(pulse.changes.length, 0)
  assert.equal(pulse.quality.reading, 'poor')
  assert.equal(pulse.overview.find(f => f.key === 'physical')!.reading, 'unknown')
  assert.equal(pulse.overview.find(f => f.key === 'structure')!.reading, 'unavailable')
  assert.equal(pulse.overview.find(f => f.key === 'risk')!.reading, 'unavailable')
  assert.ok(pulse.implications.every(i => i.lean === 'unknown'))
  assert.ok(pulse.catalysts.every(c => c.at == null))
})

test('the pulse combines the engines and never presents lagged spot data as live', async () => {
  const spot = signal({
    id: 'wti',
    profile: 'price',
    unit: 'USD/bbl',
    value: 107.89,
    change: -2.12,
    pct_change: -1.93,
    period: '2026-10-20',
    frequency: 'daily',
    direction: 'unknown',
    series: {
      source: 'EIA',
      dataset: 'pricing_wti_spot',
      metric: 'price',
      title: 'Cushing, OK WTI Spot Price FOB (Dollars per Barrel)'
    }
  })
  const loaders: MarketPulseLoaders = {
    whatChanged: async () => feed(),
    signals: async () => ({ as_of: NOW.toISOString(), total: 2, items: [signal(), spot], status: { status: 'ok', finished_at: '2026-10-25T13:00:00Z' } }),
    events: async () => ({ now: NOW.toISOString(), events: [] }),
    contracts: async () => ({
      status: 'unavailable',
      limitation: 'No curve',
      latest: null,
      curves: [{
        product: 'CL',
        reason: 'Missing curve',
        contracts: []
      }]
    }),
    opec: async () => ({ latest: null, vintages: [] }),
    steo: async () => ({ latest: null, vintages: [] }),
    rigs: async () => '2026-10-23'
  }
  const pulse = await loadMarketPulse(loaders, { horizon: 'swing', now: NOW })
  assert.equal(pulse.wti!.source, 'EIA Cushing WTI spot')
  assert.match(pulse.wti!.basis, /not a live price/)
  assert.equal(pulse.overview.find(f => f.key === 'physical')!.reading, 'bullish')
  const structure = pulse.overview.find(f => f.key === 'structure')!
  assert.equal(structure.reading, 'unavailable')
  assert.ok(structure.warnings.some(w => /Missing curve/.test(w)))
  // The change feed claimed contracts were ok; the dashboard says unavailable and wins.
  assert.equal(pulse.quality.sources.find(s => s.id === 'contracts')!.status, 'unavailable')
  assert.ok(pulse.changes.some(c => c.id === 'signal:sig1') && pulse.changes.some(c => c.id === 'change:notice'))
  assert.ok(pulse.evidence.bullish.some(p => p.id === 'signal:sig1'))
  assert.ok(pulse.evidence.bearish.some(p => p.id === 'dimension:positioning' && p.layer === 'financial'))
  assert.equal(pulse.implications.length, 3)
  assert.ok(pulse.catalysts.some(c => c.id === 'baker_hughes' && c.basis === 'estimated'))
})

test('horizon parsing and client helpers', () => {
  assert.equal(parseHorizon(null), 'swing')
  assert.equal(parseHorizon('long'), 'long')
  assert.equal(parseHorizon('weekly'), null)
  assert.equal(horizonFromSearch('nonsense'), 'swing')
  const now = Date.parse('2026-10-25T14:00:00Z')
  assert.equal(countdown('2026-10-28T14:30:00Z', now), 'in 3d 0h')
  assert.equal(countdown('2026-10-25T15:05:00Z', now), 'in 1h 05m')
  assert.equal(countdown('2026-10-25T13:00:00Z', now), 'due')
  assert.equal(countdown(null, now), null)
  const base: Catalyst = {
    id: 'x',
    title: '',
    source: '',
    at: '2026-11-10T12:00:00Z',
    basis: 'estimated',
    basisNote: '',
    status: 'upcoming',
    updates: '',
    link: '/'
  }
  assert.match(catalystWhen(base, now).text, /^≈ in 15d/)
  assert.equal(catalystWhen({ ...base, status: 'overdue' }, now).tone, 'warning')
  assert.equal(catalystWhen({ ...base, at: null, status: 'unknown' }, now).text, 'Date unknown')
  assert.equal(implicationTone('bullish'), 'positive')
  assert.equal(implicationTone('unclassified'), 'muted')
})

test('the international inventories basket is passed through as is, and its failure is reported', async () => {
  const basket = { product: 'crude', available: true, end: '2026-07', countries: [{ country: 'US', name: 'United States', latest: 565.4 }] }
  const base: MarketPulseLoaders = {
    whatChanged: async () => feed(), signals: async () => ({ as_of: NOW.toISOString(), total: 0, items: [] }),
    events: async () => ({ now: NOW.toISOString(), events: [] }), contracts: async () => ({ curves: [] }),
    opec: async () => ({ latest: null, vintages: [] }), steo: async () => ({ latest: null, vintages: [] }), rigs: async () => null
  }
  const pulse = await loadMarketPulse({ ...base, internationalInventories: async () => basket }, { now: NOW })
  assert.deepEqual(pulse.internationalInventories, basket)
  const failed = await loadMarketPulse({ ...base, internationalInventories: () => Promise.reject(new Error('energy catalog unavailable')) }, { now: NOW })
  assert.equal(failed.internationalInventories, null)
  assert.ok(failed.quality.gaps.some(g => /International oil inventories chart: energy catalog unavailable/.test(g)))
  assert.equal((await loadMarketPulse(base, { now: NOW })).internationalInventories, null)
})
