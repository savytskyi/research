import assert from 'node:assert/strict'
import { test } from 'node:test'
import { loadPositioningModel, PositioningModelApiError } from '../server/research/positioningModel.ts'
import {
  changeRows, convert, decodeSeries, dmText, domainOf, driverBars, formatQty, groupLabel, levelRows, nowcastLabel, rankedModels, windowRows
} from '../src/lib/positioningModel.ts'
import type { Columns, PositioningModel, SeriesRow } from '../src/types/positioningModel.ts'

const FIELDS: Array<keyof SeriesRow> = ['date', 'reported', 'available', 'net', 'change', 'estimate', 'lo80', 'hi80', 'lo95', 'hi95', 'est_net', 'est_steps',
  'est_net_lo80', 'est_net_hi80', 'est_net_lo95', 'est_net_hi95', 'residual', 'linear_weekly', 'linear_momentum', 'boosted', 'weekly_return_pct',
  'direction', 'vol_pct', 'spot_sessions']
const row = (date: string, reported: boolean, net: number | null, change: number | null, estimate: number | null, spot = 0) =>
  FIELDS.map(f => ({ date, reported, available: reported ? date : null, net, change, estimate, lo80: -1000, hi80: 2000, lo95: -3000, hi95: 4000,
    est_net: net == null ? 50000 : net - (change ?? 0) + (estimate ?? 0), est_steps: 1, est_net_lo80: 40000, est_net_hi80: 60000, est_net_lo95: 30000,
    est_net_hi95: 70000, residual: change != null && estimate != null ? change - estimate : null, linear_weekly: null, linear_momentum: null, boosted: null,
    weekly_return_pct: 1, direction: 0.2, vol_pct: 30, spot_sessions: spot } as SeriesRow)[f])
const columns: Columns<keyof SeriesRow> = {
  fields: FIELDS,
  rows: [
    row(
      '2026-10-20',
      true,
      36187,
      -4387,
      5225
    ),
    row(
      '2026-10-27',
      true,
      31128,
      -5059,
      2225
    ),
    row(
      '2026-11-03',
      false,
      null,
      null,
      -7312,
      4
    )
  ]
}

test('decodes the columnar series and converts contracts to million barrels', () => {
  const s = decodeSeries(columns)
  assert.equal(s.length, 3)
  assert.equal(s[1].net, 31128)
  assert.equal(s[2].reported, false)
  assert.equal(convert(31128, 'mb'), 31.128)
  assert.equal(convert(31128, 'contracts'), 31128)
  assert.equal(convert(null, 'mb'), null)
  assert.equal(formatQty(-7312, 'contracts', true), '−7.3k contracts')
  assert.equal(formatQty(-7312, 'mb', true), '−7.3 mb')
  assert.equal(formatQty(5059, 'mb', true), '+5.1 mb')
  assert.equal(formatQty(450, 'contracts'), '450 contracts')
  assert.equal(formatQty(null, 'contracts'), '—')
})

test('change bands are the estimate plus the stored error quantiles; unpublished weeks have no actual', () => {
  const rows = changeRows(decodeSeries(columns), 'contracts')
  assert.deepEqual(rows[0].band80, [4225, 7225])
  assert.deepEqual(rows[0].band95, [2225, 9225])
  assert.equal(rows[0].residual, -4387 - 5225)
  assert.equal(rows[2].actual, null)
  assert.equal(rows[2].spot, 4)
  const mb = changeRows(decodeSeries(columns), 'mb')
  assert.deepEqual(mb[0].band80, [4.225, 7.225])
  const level = levelRows(decodeSeries(columns), 'mb')
  assert.equal(level[2].actual, null)
  assert.equal(level[2].estimate, 50)
  assert.deepEqual(level[2].band80, [40, 60])
})

test('windows keep the newest weeks', () => {
  const rows = Array.from({ length: 300 }, (_, i) => ({ date: String(i) }))
  assert.equal(windowRows(rows, '1y').length, 52)
  assert.equal(windowRows(rows, '1y')[51].date, '299')
  assert.equal(windowRows(rows, 'all').length, 300)
})

test('driver bars scale to the largest contribution and keep the sign', () => {
  const bars = driverBars([{ group: 'trend_flip', contribution: -2740, features: [] }, { group: 'mom_20', contribution: 1370, features: [] }])
  assert.equal(bars[0].width, 1)
  assert.equal(bars[1].width, 0.5)
  assert.equal(bars[0].label, 'Trend direction change')
  assert.equal(groupLabel('mom_120'), '120-session momentum')
  assert.equal(groupLabel('position'), 'Published position state')
})

test('domains cover values and bands', () => {
  const [lo, hi] = domainOf([1, null, [-5, 10]], 0)
  assert.equal(lo, -5)
  assert.equal(hi, 10)
  assert.deepEqual(domainOf([]), [0, 1])
})

const model = (over: Partial<PositioningModel> = {}) => ({
  primary: 'ridge', barrels_per_contract: 1000,
  evaluation: {
    start: '2010-06-08', end: '2026-10-27', weeks: 856, coverage: {}, multiweek: [],
    models: [{ id: 'zero', label: 'Unchanged', baseline: true, rmse: 24753 }, { id: 'ridge', label: 'Ridge', baseline: false, rmse: 19311 }],
    diebold_mariano: { zero: { stat: -7.5, p: 0.00001, mean_loss_difference: -1, n: 856 } }
  },
  nowcast: [{ date: '2026-11-03', estimate: -7312, band80: [-26860, 22499], band95: null, est_net: 23816, est_net80: null, est_steps: 1, anchor: '2026-10-27',
    spot_sessions: 4, price_session: '2026-11-03', expected_release: '2026-11-06' }],
  ...over
}) as unknown as PositioningModel

test('models rank by out-of-sample RMSE with the primary flagged; DM text names the winner', () => {
  const ranked = rankedModels(model())
  assert.deepEqual(ranked.map(m => [m.id, m.primary, m.rank]), [['ridge', true, 1], ['zero', false, 2]])
  assert.equal(dmText(model(), 'zero'), 'primary better · p < 0.001')
  assert.equal(dmText(model(), 'ridge'), 'primary')
  const weak = model()
  weak.evaluation.diebold_mariano.boosted = { stat: -0.85, p: 0.394, mean_loss_difference: -1, n: 856 }
  assert.equal(dmText(weak, 'boosted'), 'no significant difference · p 0.394')
})

test('boosted can rank first by RMSE while ridge remains the fixed primary model', () => {
  const data = model()
  data.evaluation.models.push({
    ...data.evaluation.models[1],
    id: 'boosted',
    label: 'Boosted stumps (exploratory comparison)',
    rmse: 15_000,
  })
  data.evaluation.diebold_mariano.boosted = { stat: 3.5, p: 0.0004, mean_loss_difference: 1, n: 856 }
  assert.deepEqual(rankedModels(data).map(m => [m.id, m.primary]), [
    ['boosted', false], ['ridge', true], ['zero', false],
  ])
  assert.equal(dmText(data, 'boosted'), 'primary worse · p < 0.001')
})

test('the nowcast is labelled as an estimate with its band', () => {
  const n = nowcastLabel(model(), 'contracts')!
  assert.match(n.text, /^Estimated managed-money change, week to 2026-11-03: −7\.3k contracts \(80% band −34\.2k contracts to \+15\.2k contracts\)$/)
  assert.equal(nowcastLabel(model({ nowcast: [] }), 'mb'), null)
})

test('a withheld nowcast (degraded CL feed) never yields an estimate label', () => {
  const n = nowcastLabel(model({ nowcast: [{ date: '2026-11-03', estimate: null, withheld: true, band80: null, band95: null, est_net: null, est_net80: null,
    est_steps: null, anchor: '2026-10-27', spot_sessions: 4, price_session: '2026-11-03', expected_release: '2026-11-06' }] }), 'contracts')!
  assert.equal(n.withheld, true)
  assert.equal(n.text, 'Estimate for week to 2026-11-03 withheld: CL futures feed degraded')
})

test('server relays the Python envelope, rejects parameters and reuses a result', async () => {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return JSON.stringify({ ok: true, data: { a: calls.length } })
  }
  const now = new Date('2026-11-05T10:00:00Z')
  assert.deepEqual(await loadPositioningModel('/nonexistent', new URLSearchParams(), run, now), { a: 1 })
  assert.deepEqual(await loadPositioningModel('/nonexistent', new URLSearchParams(), run, now), { a: 1 })
  assert.deepEqual(calls[0], ['-m', 'backend.analytics.positioning_model.api', 'model', '{}'])
  assert.deepEqual(await loadPositioningModel('/nonexistent', new URLSearchParams(), run, new Date('2026-11-05T11:00:00Z')), { a: 2 })
  await assert.rejects(loadPositioningModel('/nonexistent', new URLSearchParams('as_of=2020-01-01'), run, now),
    (e: unknown) => e instanceof PositioningModelApiError && e.status === 400)
  await assert.rejects(loadPositioningModel('/nonexistent', new URLSearchParams(), async () => JSON.stringify({
    ok: false,
    status: 503,
    error: 'only 3 COT reports stored'
  }),
    new Date('2026-11-06T10:00:00Z')), (e: unknown) => e instanceof PositioningModelApiError && e.status === 503)
})
