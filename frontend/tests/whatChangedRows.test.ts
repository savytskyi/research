import assert from 'node:assert/strict'
import { test } from 'node:test'
import { changeDetails, changeWithUnit } from '../src/lib/whatChangedRows.ts'
import type { ChangeItem } from '../shared/types/whatChanged.ts'

test('change labels gain the unit only when the server label leaves it out', () => {
  assert.equal(changeWithUnit('−0.88', 'USD/bbl'), '−0.88 USD/bbl')
  assert.equal(changeWithUnit('+5.00 (5.6% of F)', 'strike'), '+5.00 strike (5.6% of F)')
  assert.equal(changeWithUnit('−48,466 contracts', 'contracts'), '−48,466 contracts')
  assert.equal(changeWithUnit('−1,179 kb/d · 1.5σ decline', 'kb/d'), '−1,179 kb/d · 1.5σ decline')
  assert.equal(changeWithUnit('−13.3% · −1.8σ vs 1Y', 't'), '−13.3% · −1.8σ vs 1Y')
  assert.equal(changeWithUnit('New high-severity warning · Gulf of Aden', ''), 'New high-severity warning · Gulf of Aden')
  assert.equal(changeWithUnit('neutral → bullish', ''), 'neutral → bullish')
  assert.equal(changeWithUnit('+1.2', ''), '+1.2')
})

const item: ChangeItem = {
  id: 'curve/x',
  category: 'curve',
  dimension: 'curve',
  title: 'WTI M1–M2',
  source: 'Pricing · CL',
  link: '/curve',
  previous: 8.47,
  current: 7.59,
  change: -0.88,
  unit: 'USD/bbl',
  previousLabel: '$8.47',
  currentLabel: '$7.59',
  changeLabel: '−0.88',
  previousDate: '2026-11-05',
  currentDate: '2026-11-06',
  timestamp: '2026-11-06T19:26:39.573Z',
  score: 70,
  significance: 'low',
  basis: [
    {
      kind: 'change_percentile',
      value: 70,
      label: 'Daily move 70th percentile'
    },
    {
      kind: 'level_percentile',
      value: 90,
      label: 'Level 90th percentile'
    }
  ],
  explanation: 'Prompt spread.',
  stale: true,
  staleReason: 'Quote older than 1 day'
}
const time = (value: string | null) => value ?? '—'

test('expanded details carry every field the previous row showed', () => {
  const text = changeDetails(item, time).map(detail => `${detail.label}: ${detail.value}`).join('\n')
  for (const field of [item.changeLabel, item.previousLabel, item.currentLabel, item.previousDate!, item.currentDate!, item.timestamp!, item.source,
    item.basis[0].label, item.basis[1].label, item.staleReason!]) assert.ok(text.includes(field), `missing ${field}`)
})

test('a level percentile never reads as the reason an item ranks', () => {
  const levelOnly = { ...item, stale: false, basis: [{ kind: 'level_percentile' as const, value: 90, label: 'Level 90th percentile' }] }
  const details = changeDetails(levelOnly, time)
  assert.equal(details.find(detail => detail.label === 'Why it ranks'), undefined)
  assert.equal(details.find(detail => detail.label === 'Context')?.value, 'Level 90th percentile')
  assert.equal(details.find(detail => detail.label === 'Stale'), undefined)
})
