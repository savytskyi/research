import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  crowdingRiskText, netDirection, netLevelLabel, netPositionText, positioningLabel, positioningStateText, weeklyFlow, weeklyFlowLabel
} from '../shared/lib/positioningTerms.ts'

test('positive net exposure at a low percentile is low net length, never "short"', () => {
  // WTI, 2026-11-03: long 147,382, short 125,654, net +21,728, 6th 5Y percentile.
  const net = 147_382 - 125_654
  assert.equal(netDirection(net), 'net long')
  assert.equal(netPositionText(net), 'Net long 21,728 contracts')
  assert.equal(netLevelLabel(net, 'low'), 'Historically low net length')
  assert.equal(positioningLabel(net, 'low'), 'Net long · Historically low net length')
  assert.doesNotMatch(positioningLabel(net, 'low'), /short/i)
  assert.doesNotMatch(crowdingRiskText(net, 'low'), /net short/i)
  assert.match(crowdingRiskText(net, 'low'), /^Net length is historically low/)
  assert.match(crowdingRiskText(net, 'low'), /Further long liquidation remains possible/)
  assert.doesNotMatch(crowdingRiskText(net, 'low'), /left to liquidate/)
})

test('negative net exposure is net short', () => {
  assert.equal(netDirection(-5_000), 'net short')
  assert.equal(netPositionText(-5_000), 'Net short 5,000 contracts')
  assert.equal(positioningLabel(-5_000, 'low'), 'Net short · Historically large net short')
  assert.equal(positioningLabel(-5_000, 'high'), 'Net short · Historically small net short')
  assert.equal(positioningLabel(-5_000, null), 'Net short · Normal range')
  assert.match(crowdingRiskText(-5_000, 'low'), /short-covering risk/)
})

test('high net length is crowded length', () => {
  assert.equal(positioningLabel(320_000, 'high'), 'Net long · Historically high net length')
  assert.match(crowdingRiskText(320_000, 'high'), /long-liquidation risk/)
  assert.equal(positioningLabel(320_000, null), 'Net long · Normal range')
  assert.equal(netDirection(0), 'flat')
  assert.match(crowdingRiskText(0, 'low'), /^Longs equal shorts\./)
  assert.match(crowdingRiskText(0, 'high'), /^Longs equal shorts\./)
  assert.equal(netLevelLabel(0, 'low'), 'Historically low net exposure')
})

test('weekly change is attributed to the side that drove it', () => {
  assert.equal(weeklyFlow(-20_000, 1_000), 'long_liquidation')
  assert.equal(weeklyFlowLabel(-20_000, 1_000), 'Long liquidation')
  assert.equal(weeklyFlow(-1_000, 20_000), 'new_shorts')
  assert.equal(weeklyFlow(15_000, -500), 'longs_added')
  assert.equal(weeklyFlow(500, -15_000), 'short_covering')
  // Mixed: both legs contribute materially to the same net move.
  assert.equal(weeklyFlowLabel(-10_000, 8_000), 'Longs cut and shorts added')
  assert.equal(weeklyFlowLabel(9_000, -7_000), 'Longs added and shorts covered')
  // Longs rose but shorts rose more: the net fall is new shorts, not long liquidation.
  assert.equal(weeklyFlow(5_000, 20_000), 'new_shorts')
  // Longs fell but shorts fell more: net rose on short covering.
  assert.equal(weeklyFlow(-3_000, -12_000), 'short_covering')
  assert.equal(weeklyFlowLabel(0, 0, 0), 'Unchanged')
  assert.equal(weeklyFlowLabel(-20_000, 1_000, null), 'No comparable week')
  // Without both legs only the net direction is known; no driver is claimed.
  assert.equal(weeklyFlowLabel(null, null, -4_000), 'Net exposure decreased')
  assert.equal(weeklyFlowLabel(undefined, 2_000, 3_000), 'Net exposure increased')
  // The supplied net change wins when legs and net disagree in rounding.
  assert.equal(weeklyFlow(-20_000, 1_000, -21_000), 'long_liquidation')
})

test('market-signals positioning states are worded per series kind', () => {
  assert.equal(positioningStateText('extended_low', 'cl_nymex managed money net', 21_728), 'Net long, historically low net length vs 3Y range')
  assert.equal(positioningStateText('extended_low', 'cl_nymex managed money net', -8_000), 'Net short, historically large net short vs 3Y range')
  assert.equal(positioningStateText('extended_high', 'brent_ice managed money net', 300_000), 'Net long, historically high net length vs 3Y range')
  // A high gross-short count is not "extended long".
  assert.equal(positioningStateText('extended_high', 'cl_nymex managed money short', 180_000), 'Gross shorts historically high vs 3Y range')
  assert.equal(positioningStateText('extended_low', 'cl_nymex managed money long', 90_000), 'Gross longs historically low vs 3Y range')
  assert.equal(positioningStateText('within_range', 'cl_nymex managed money net', 21_728), null)
  assert.equal(positioningStateText(null, 'cl_nymex managed money net', 21_728), null)
})
