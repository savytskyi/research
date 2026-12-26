import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  BASIS_LABEL, changeLiquidity, liquidity, priceBasis, maturityTicks, changeAxis, changeBars, changeTone, concentrationText, deliveryMonthText, coverageText, curveCoverage, curveNotes, curveOf, MATURITY_NOTATION, maturityAlias, observationText, pct, pointDetail,
  segmentCoverageText, spreadChangeText, spreadRows, structureText, tenorRows,
  type ChangeRow, type Concentration, type Curve, type CurveChange, type CurveKey, type CurvePoint, type CurveMetrics, type ForwardProduct, type Segment
} from '../src/lib/forwardCurve.ts'

// Fixtures mirror /api/pricing?curve=forward (pricing/forward_curve.py build_product).
function point(tenor: number, contract: string, price: number | null, extra: Partial<CurvePoint> = {}): CurvePoint {
  return {
    tenor, label: `M+${tenor}`, contract_id: contract, local_symbol: contract.replace(/(\d)(\d)$/, '$2'), con_id: tenor + 1,
    delivery_month: '2027-01', expiration_date: '2026-12-18', days_to_expiry: 30 * tenor + 7, months_to_expiry: tenor + 0.23,
    session: '2026-11-11', price, basis: price == null ? null : 'historical_bar_close', fetched_at: price == null ? null : '2026-11-12T20:45:00+00:00',
    capture: price == null ? null : 'captured', revisions: 0, settlement: null, settlement_quality: null, settlement_captured_at: null,
    reason: price == null ? 'no bar for CLH7 on 2026-11-11 (no trade reported or not collected)' : null, ...extra
  }
}
function metrics(spreads: Array<[number, number | null]>, extra: Partial<CurveMetrics> = {}): CurveMetrics {
  return {
    spreads: spreads.map(([tenor, value]) => ({
      id: `m0_m${tenor}`,
      label: `M+0 − M+${tenor}`,
      tenor,
      near: 'CLZ26',
      far: `F${tenor}`,
      value,
      regime: value == null ? null : value > 0 ? 'backwardation' : 'contango',
      reason: null
    })),
    shape: 'backwardation',
    front_regime: 'backwardation',
    pairs: {
      backwardation: 2,
      contango: 0,
      flat: 0,
      total: 2
    },
    flip: null,
    front_to_back: null,
    adjacent: [],
    ...extra
  }
}
function curve(key: CurveKey, session: string | null, points: CurvePoint[], extra: Partial<Curve> = {}): Curve {
  return {
    key,
    label: key === 'latest' ? 'Latest' : key === 'day' ? '1 session ago' : key === 'week' ? '1 week ago' : '1 month ago',
    target: session ?? '2026-10-11',
    available: session != null,
    reason: session == null ? 'No stored CL session between 2026-10-07 and 2026-10-11 with a bar for the front contract; nothing is substituted' : null,
    session,
    points,
    metrics: null,
    front_proven: true,
    front_note: null,
    end_reason: null,
    kind: 'captured',
    ...extra
  }
}
function product(curves: Curve[], extra: Partial<ForwardProduct> = {}): ForwardProduct {
  return {
    product: 'CL',
    name: 'WTI',
    unit: 'USD/barrel',
    depth: 37,
    core_months: 12,
    max_tenor: 36,
    available: true,
    reason: null,
    curves,
    changes: {},
    coverage: null,
    ...extra
  }
}

test('tenor rows align curves by maturity and keep unpriced maturities as gaps', () => {
  const p = product([
    curve('latest', '2026-11-11', [point(0, 'CLZ26', 60), point(1, 'CLF27', 59), point(2, 'CLG27', null)]),
    curve('week', '2026-11-04', [point(0, 'CLZ26', 62), point(1, 'CLF27', 61), point(2, 'CLG27', 60.5), point(3, 'CLH27', 60)]),
    curve('month', null, [])
  ])
  const rows = tenorRows(p)
  assert.deepEqual(rows.map(r => r.label), ['M+0', 'M+1', 'M+2', 'M+3'])
  assert.equal(rows[2].latest, null) // listed but unpriced: a gap, never a neighbour's price
  assert.equal(rows[2].week, 60.5)
  assert.equal(rows[3].latest, undefined) // not listed on the latest curve at all
  assert.equal('month' in rows[0], false) // an unavailable curve contributes nothing
  assert.equal(rows[1].points.week?.contract_id, 'CLF27')
})

test('benchmark curve joins by tenor only when requested', () => {
  const cl = product([curve('latest', '2026-11-11', [point(0, 'CLZ26', 60)])])
  const bz = product([curve('latest', '2026-11-11', [point(0, 'BZF27', 64), point(1, 'BZG27', 63)])], { product: 'BZ', max_tenor: 5 })
  assert.equal(tenorRows(cl)[0].benchmark, undefined)
  const rows = tenorRows(cl, bz)
  assert.equal(rows.length, 2)
  assert.equal(rows[1].benchmark, 63)
  assert.equal(rows[1].latest, undefined)
})

function changeRow(tenor: number, contract: string, latest: number | null, baseline: number | null, extra: Partial<ChangeRow> = {}): ChangeRow {
  const change = latest != null && baseline != null ? Math.round((latest - baseline) * 1e6) / 1e6 : null
  return {
    tenor,
    label: `M+${tenor}`,
    contract_id: contract,
    local_symbol: contract,
    con_id: tenor + 1,
    delivery_month: '2027-01',
    expiration_date: '2026-12-18',
    months_to_expiry: tenor + 0.2,
    latest,
    latest_session: '2026-11-12',
    latest_fetched_at: '2026-11-13T02:15:00+00:00',
    latest_capture: 'captured',
    baseline,
    baseline_session: '2026-11-05',
    baseline_fetched_at: baseline == null ? null : '2026-11-06T02:10:00+00:00',
    baseline_capture: baseline == null ? null : 'captured',
    baseline_tenor: tenor + 1,
    change,
    pct_change: change != null && baseline ? Math.round(change / baseline * 1e6) / 1e4 : null,
    status: latest == null ? 'no_latest_bar' : baseline == null ? 'no_baseline_bar' : 'ok',
    reason: latest == null ? 'no latest bar' : baseline == null ? `${contract} has no bar on 2026-11-05` : null,
    ...extra
  }
}
function seg(key: Segment['key'], mean: number | null, n = 6, listed = n): Segment {
  const [label, first_tenor, last_tenor] = key === 'front' ? ['Front', 0, 5] : key === 'middle' ? ['Middle', 6, 17] : ['Back', 18, 36]
  return { key, label: label as string, first_tenor: first_tenor as number, last_tenor: last_tenor as number, listed, n, mean, min: mean, max: mean }
}
function conc(pattern: Concentration['pattern'], segments: Segment[]): Concentration {
  return {
    segments,
    pattern,
    leader: [
      'front',
      'middle',
      'back'
    ].includes(pattern) ? pattern as Segment['key'] : null,
    missing: segments.filter(s => s.mean == null).map(s => s.key)
  }
}
function curveChange(rows: ChangeRow[], extra: Partial<CurveChange> = {}): CurveChange {
  return {
    session: '2026-11-05',
    latest_session: '2026-11-12',
    rows,
    spreads: [],
    expired: [],
    concentration: conc(
      'insufficient',
      []
    ),
    front_to_back: null,
    compared: rows.filter(r => r.change != null).length,
    listed: rows.length,
    ...extra
  }
}

test('change bars align index by index with the curve chart tenors and never fill a gap', () => {
  const p = product([
    curve('latest', '2026-11-12', [point(0, 'CLZ26', 60), point(1, 'CLF27', 59), point(2, 'CLG27', 58)]),
    curve('week', '2026-11-05', [point(0, 'CLZ26', 62), point(1, 'CLF27', 61), point(2, 'CLG27', 60.5), point(3, 'CLH27', 60)]),
    curve('day', '2026-11-11', [point(0, 'CLZ26', 61)])
  ], { changes: { week: curveChange([changeRow(0, 'CLZ26', 60, 62), changeRow(1, 'CLF27', 59, null), changeRow(2, 'CLG27', 58, 60.5)],
    { spreads: [
            {
              tenor: 0,
              label: 'M+0/M+1',
              near: 'CLZ26',
              far: 'CLF27',
              latest: 1,
              baseline: null,
              change: null,
              reason: 'CLF27: CLF27 has no bar on 2026-11-05'
            },
      {
              tenor: 1,
              label: 'M+1/M+2',
              near: 'CLF27',
              far: 'CLG27',
              latest: 1,
              baseline: null,
              change: null,
              reason: 'CLF27: CLF27 has no bar on 2026-11-05'
            }
          ] }) } })
  const tenors = tenorRows(p).map(r => r.tenor)
  assert.deepEqual(tenors, [0, 1, 2, 3]) // the 1-session curve is a change baseline only, it never widens the axis
  const bars = changeBars(p, 'week', tenors)
  assert.equal(bars.length, tenors.length)
  assert.deepEqual(bars.map(b => b.tenor), tenors) // same order, same index: syncId tooltips land on the same maturity
  assert.deepEqual(bars.map(b => b.change), [-2, null, -2.5, null])
  assert.deepEqual(bars.map(b => b.status), ['ok', 'no_baseline_bar', 'ok', 'not_listed'])
  assert.equal(bars[1].reason, 'CLF27 has no bar on 2026-11-05')
  assert.match(bars[3].reason!, /M\+3 is not listed on the latest curve/)
  assert.equal(bars[0].row?.contract_id, 'CLZ26')
  assert.equal(bars[0].spread, null)
  assert.deepEqual(changeBars(p, 'month', tenors).map(b => [b.change, b.reason]), tenors.map(() => [null, null]))
})

test('change axis always contains zero with round ticks, so rises sit above and falls below the axis', () => {
  const week = changeAxis([-1.78, -1.51, 0.29, 1.23, null])
  assert.deepEqual(week, { domain: [-2, 2], ticks: [-2, -1, 0, 1, 2] })
  assert.deepEqual(changeAxis([-4.75, -3.38]), { domain: [-6, 0], ticks: [-6, -4, -2, 0] })
  assert.deepEqual(changeAxis([0.05, 0.24]).domain, [0, 0.3])
  assert.ok(changeAxis([0.05, 0.24]).ticks.includes(0))
  assert.deepEqual(changeAxis([null, 0]), { domain: [-1, 1], ticks: [-1, 0, 1] })
  for (const values of [[-0.27, 0.12], [-17, 3], [0.003]]) {
    const { domain, ticks } = changeAxis(values)
    assert.ok(domain[0] <= Math.min(0, ...values) && domain[1] >= Math.max(0, ...values) && ticks.includes(0))
  }
})

test('maturity ticks are shared by both charts and scale with depth', () => {
  assert.deepEqual(maturityTicks(11), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
  assert.deepEqual(maturityTicks(36), [0, 6, 12, 18, 24, 30, 36])
})

test('concentration text names front, back, parallel, twist and missing segments', () => {
  assert.match(concentrationText(conc('front', [seg('front', -4.47), seg('middle', -1.2), seg('back', null, 0, 0)])),
    /^Concentrated at the front of the compared curve \(falling most\): front −\$4\.47 avg \(M\+0–M\+5, 6 contracts\); middle −\$1\.20 avg .*back \(M\+18–M\+36\) not compared: not collected yet\.$/)
  assert.match(
    concentrationText(conc(
      'back',
      [
        seg(
          'front',
          0.2
        ),
        seg(
          'middle',
          0.5,
          12
        ),
        seg(
          'back',
          1.8,
          19
        )
      ]
    )),
    /^Concentrated at the back of the compared curve \(rising most\)/
  )
  assert.match(concentrationText(conc('parallel', [seg('front', -2), seg('middle', -1.9, 12)])), /^Broadly parallel fall across the compared segments/)
  assert.match(concentrationText(conc('twist', [seg('front', -0.78), seg('middle', 0.95)])), /^Twist: front down while middle up/)
  assert.match(concentrationText(conc('flat', [seg('front', 0.01), seg('middle', 0)])), /^Little repricing/)
  assert.match(
    concentrationText(conc(
      'insufficient',
      [
        seg(
          'front',
          -1
        ),
        seg(
          'middle',
          null,
          0,
          6
        )
      ]
    )),
    /^Too few compared maturities.*middle \(M\+6–M\+17\) not compared\.$/
  )
  assert.equal(concentrationText(null), 'No comparison available.')
})

test('spread text separates the slope change from the outright move', () => {
  const ftb = (baseline: number, latest: number) => curveChange(
    [],
    { front_to_back: {
        near: 'CLZ26',
        far: 'CLX27',
        tenor: 11,
        baseline,
        latest,
        change: Math.round((latest - baseline) * 100) / 100
      } }
  )
  assert.equal(
    spreadChangeText(ftb(
      15.41,
      12.4
    )),
    'Calendar spread CLZ26 − CLX27 (M+0 − M+11, same contracts): +$15.41 → +$12.40, −$3.01: backwardation flattened.'
  )
  assert.match(spreadChangeText(ftb(2, 3)), /backwardation steepened\.$/)
  assert.match(spreadChangeText(ftb(-2, -1)), /contango narrowed\.$/)
  assert.match(spreadChangeText(ftb(-1, -2)), /contango deepened\.$/)
  assert.match(spreadChangeText(ftb(-0.5, 0.5)), /flipped from contango into backwardation\.$/)
  assert.match(spreadChangeText(ftb(1, 1)), /unchanged\.$/)
  assert.match(spreadChangeText(curveChange([])), /slope change is unknown/)
})

test('tooltip observation text names session, storage time and capture; percentages are signed', () => {
  assert.equal(observationText('2026-11-12', '2026-11-13T02:15:00+00:00', 'captured'), '2026-11-12 close · stored 2026-11-13 02:15 UTC (recorded at the time)')
  assert.equal(observationText('2026-10-12', '2026-10-29T08:00:00+00:00', 'backfilled'), '2026-10-12 close · stored 2026-10-29 08:00 UTC (backfilled later)')
  assert.equal(observationText('2026-11-05', null, null), '2026-11-05 close')
  assert.equal(pct(-1.4085), '−1.41%')
  assert.equal(pct(0.5), '+0.50%')
  assert.equal(pct(null), '—')
})

test('notes report a front roll in the 1D window too', () => {
  const p = product([curve('latest', '2026-11-20', [point(0, 'CLF27', 60)]), curve('day', '2026-11-19', [point(0, 'CLZ26', 61)])],
    { rolls: { day: { rolled: true, from_contract: 'CLZ26', to_contract: 'CLF27' } } })
  assert.match(curveNotes(p).join('\n'), /Front roll since 1 session ago: CLZ26 → CLF27/)
})

test('spread rows compare tenors across curves and skip spreads no curve has', () => {
  const p = product([
    curve('latest', '2026-11-11', [], { metrics: metrics([[1, 1.1], [3, 3.7], [12, null], [36, null]]) }),
    curve('week', '2026-11-04', [], { metrics: metrics([[1, 1.02], [3, 3.85], [12, null], [36, null]]) }),
    curve('month', '2026-10-09', [], { metrics: metrics([[1, 0.84], [3, 3.02], [12, 13.57], [36, null]]) })
  ])
  const rows = spreadRows(p)
  assert.deepEqual(rows.map(r => r.id), ['m0_m1', 'm0_m3', 'm0_m12'])
  assert.equal(rows[0].weekChange, 0.08)
  assert.equal(rows[1].monthChange, 0.68)
  assert.equal(rows[2].latest?.value, null)
  assert.equal(rows[2].monthChange, null) // no latest value: no change is invented
})

test('structure text names backwardation, contango and the flip point', () => {
  assert.match(structureText(metrics([[1, 1]])), /^Backwardation across the curve: all 2/)
  assert.match(structureText(metrics([[1, -1]], { shape: 'contango', front_regime: 'contango' })), /^Contango/)
  const mixed = structureText(metrics([[1, -0.2]], { shape: 'mixed', front_regime: 'contango', pairs: { backwardation: 3, contango: 2, flat: 0, total: 5 },
    flip: { tenor: 2, near: 'CLG27', far: 'CLH27', to: 'backwardation' } }))
  assert.match(mixed, /prompt in contango, turning to backwardation from CLG27–CLH27 \(M\+2→M\+3\); 3 of 5/)
  assert.match(structureText(null), /unknown/)
})

test('notes say what is unavailable, substituted sessions, rolls and depth limits', () => {
  const p = product([
    curve(
      'latest',
      '2026-11-11',
      [
        point(
          0,
          'CLZ26',
          60
        ),
        point(
          1,
          'CLF27',
          null
        )
      ],
      { end_reason: 'only 12 listed months (M+0..M+11) are in the IBKR contract table for this session; deeper months were not collected, so the curve ends there' }
    ),
    curve('week', '2026-11-02', [point(0, 'CLZ26', 61)], { target: '2026-11-04' }),
    curve('month', null, [])
  ], { rolls: { month: { rolled: true, from_contract: 'CLX26', to_contract: 'CLZ26' } } })
  const notes = curveNotes(p).join('\n')
  assert.match(notes, /1 month ago: No stored CL session .* nothing is substituted/)
  assert.match(notes, /1 week ago: target 2026-11-04 was not a stored session; using 2026-11-02/)
  assert.match(notes, /Depth: only 12 listed months/)
  assert.match(notes, /1 listed month without a bar \(no bar for CLH7/)
  assert.doesNotMatch(notes, /Front roll since 1 week/)
})

test('point detail shows contract, expiry, observation and settlement agreement', () => {
  const lines = pointDetail(point(
    0,
    'CLZ26',
    58.49,
    {
      settlement: 58.49,
      settlement_quality: 'settlement',
      capture: 'backfilled',
      fetched_at: '2026-10-29T08:00:00+00:00'
    }
  ))
  assert.match(lines[0], /^CLZ26 \(CLZ6\)/)
  assert.match(lines[1], /Last trade 2026-12-18 · 7 days/)
  assert.match(lines[2], /Session 2026-11-11 close \$58\.49 · backfilled 2026-10-29 08:00 UTC/)
  assert.match(lines[3], /Settlement \$58\.49 \(settlement\) = bar close/)
  assert.match(pointDetail(point(2, 'CLH27', null)).at(-1)!, /^No price: no bar for CLH7/)
})

// Coverage with partial depth, as in production on 2026-11-14: the latest curve (2026-11-12) lists M+0..M+11 against a
// configured M+0..M+36, while the 1M curve (2026-10-12) still lists M+12.
function partialDepth(missing: number[] = []) {
  const latestPoints = Array.from({ length: 12 }, (_, t) => point(t, `CL${t}`, 60 - t))
  const monthPoints = Array.from({ length: 13 }, (_, t) => point(t, `CL${t}`, 62 - t, { session: '2026-10-12' }))
  const rows = latestPoints.map(p => changeRow(p.tenor, p.contract_id, p.price, missing.includes(p.tenor) ? null : (p.price ?? 0) + 1))
  const spreads = rows.slice(0, -1).map(r => {
    const next = rows[r.tenor + 1]
    const ok = r.change != null && next.change != null
    return {
      tenor: r.tenor,
      label: `M+${r.tenor} − M+${r.tenor + 1}`,
      near: r.contract_id,
      far: next.contract_id,
      latest: 1,
      baseline: ok ? 1 : null,
      change: ok ? 0 : null,
      reason: ok ? null : 'no baseline bar'
    }
  })
  const segments = [
    seg(
      'front',
      -1,
      6 - missing.filter(t => t <= 5).length,
      6
    ),
    seg(
      'middle',
      -1,
      6 - missing.filter(t => t >= 6).length,
      6
    ),
    seg(
      'back',
      null,
      0,
      0
    )
  ]
  return product([
    curve('latest', '2026-11-12', latestPoints),
    curve('week', '2026-11-05', latestPoints.map(p => ({ ...p, session: '2026-11-05' }))),
    curve('month', '2026-10-12', monthPoints, { kind: 'reconstructed' })
  ], { changes: { month: curveChange(rows, { session: '2026-10-12', spreads, concentration: conc('parallel', segments) }) } })
}

test('coverage: target, listed, available and compared maturities are separate counts; historical-only depth is kept', () => {
  const c = curveCoverage(partialDepth(), 'month')
  assert.deepEqual([c.target, c.listed, c.priced, c.available, c.compared, c.latestLast], [37, 12, 12, 12, 12, 11])
  assert.equal(coverageText(c), '12 of 37 target maturities · 12 of 12 currently available contracts compared')
  assert.deepEqual(c.segments.map(s => [s.key, s.first, s.last, s.target, s.listed, s.compared]),
    [['front', 0, 5, 6, 6, 6], ['middle', 6, 17, 12, 6, 6], ['back', 18, 36, 19, 0, 0]])
  assert.deepEqual(c.segments.map(s => segmentCoverageText(s, 'outright')), [
    '6 of 6 target maturities compared',
    '6 of 12 target maturities compared · 6 listed on the latest curve',
    '0 of 19 target maturities compared · not collected yet'
  ])
  // M+12 is on the 1M curve only: reported, not hidden, and not counted as a latest maturity.
  assert.deepEqual(c.historicalOnly, [{ key: 'month', label: '1 month ago', session: '2026-10-12', tenors: [12] }])
  assert.deepEqual(tenorRows(partialDepth()).map(r => r.tenor).at(-1), 12)
  assert.equal(tenorRows(partialDepth())[12].month, 50)
  assert.equal(tenorRows(partialDepth())[12].latest, undefined)
})

test('coverage: a missing comparison lowers compared, never available; calendar spreads count adjacent pairs', () => {
  const p = partialDepth([3, 8])
  const out = curveCoverage(p, 'month', 'outright')
  assert.equal(coverageText(out), '10 of 37 target maturities · 10 of 12 currently available contracts compared')
  assert.deepEqual(out.segments.map(s => s.compared), [5, 5, 0])
  const spread = curveCoverage(p, 'month', 'spread')
  // 12 priced maturities give 11 adjacent pairs; pairs touching M+3 or M+8 (2–3, 3–4, 7–8, 8–9) have no comparison.
  assert.deepEqual([spread.target, spread.available, spread.compared], [36, 11, 7])
  assert.equal(coverageText(spread), '7 of 36 target adjacent spreads · 7 of 11 currently available spreads compared')
  assert.deepEqual(spread.segments.map(s => [s.key, s.first, s.last, s.target, s.listed, s.compared]),
    [['front', 0, 5, 6, 6, 4], ['middle', 6, 17, 12, 5, 3], ['back', 18, 35, 18, 0, 0]])
  // An unpriced latest maturity removes both of its spreads from what is available.
  const gap = partialDepth()
  curveOf(gap, 'latest')!.points[5].price = null
  assert.equal(curveCoverage(gap, 'month', 'spread').available, 9)
  assert.equal(curveCoverage(gap, 'month', 'outright').available, 11)
})

test('repricing text is qualified when the middle or back is only partly compared', () => {
  const p = partialDepth()
  const text = concentrationText(p.changes.month!.concentration, p.max_tenor)
  assert.match(text, /middle −\$1\.00 avg \(M\+6–M\+17, 6 of 12 target maturities\)/)
  assert.match(text, /Partial coverage: middle 6 of 12, back 0 of 19 target maturities compared, so this describes M\+0–M\+11 only, not the whole curve\./)
  // Without the configured depth the old wording stays (no invented target).
  assert.doesNotMatch(concentrationText(p.changes.month!.concentration), /Partial coverage/)
  const ftb = spreadChangeText(curveChange([], { front_to_back: { near: 'CLZ26', far: 'CLX27', tenor: 11, latest: 12.4, baseline: 13.14, change: -0.74 } }), 36)
  assert.match(ftb, /M\+0 − M\+11, same contracts/)
  assert.match(ftb, /M\+11 is the deepest compared month, not the configured M\+36\./)
})

test('maturity notation: M+0 = M1 = CL1 and M+1 = M2 = CL2', () => {
  assert.equal(MATURITY_NOTATION, 'M+0 = M1 = CL1 (prompt) · M+1 = M2 = CL2 (next delivery month)')
  assert.equal(maturityAlias(0), 'M1 / CL1')
  assert.equal(maturityAlias(1), 'M2 / CL2')
  assert.equal(maturityAlias(11, 'BZ'), 'M12 / BZ12')
})

test('bar tone: rises green, falls red, a missing comparison has no tone (a gap, never a zero bar)', () => {
  assert.equal(changeTone(1.25), 'up')
  assert.equal(changeTone(-0.01), 'down')
  assert.equal(changeTone(0), 'flat')
  assert.equal(changeTone(null), null)
  assert.equal(changeTone(undefined), null)
})

test('tooltip delivery month is the contract own month, also across a roll', () => {
  assert.equal(deliveryMonthText('2026-12'), 'Dec 2026')
  assert.equal(deliveryMonthText('2027-01'), 'Jan 2027')
  assert.equal(deliveryMonthText(null), '—')
  assert.equal(deliveryMonthText('bad'), 'bad')
})

test('liquidity: traded, zero-volume and unreported volume are distinct; a missing price stays a gap', () => {
  assert.equal(liquidity(70.1, 1200), 'traded')
  assert.equal(liquidity(70.1, 0), 'no_trades')
  assert.equal(liquidity(70.1, null), 'unknown')
  assert.equal(liquidity(70.1, undefined), 'unknown')
  assert.equal(liquidity(null, 0), null)
})

test('price basis: settlement, differing settlement, settlement-basis close, indicative zero-volume close', () => {
  assert.equal(priceBasis(58.49, 0, 58.49), 'settlement')        // retained settlement confirms it, even without trades
  assert.equal(priceBasis(58.49, 900, 58.6), 'differs')
  assert.equal(priceBasis(58.49, 900, null), 'settlement_basis')
  assert.equal(priceBasis(58.49, 0, null), 'indicative')
  assert.equal(priceBasis(58.49, undefined, null), 'unconfirmed')
  assert.equal(priceBasis(null, 0, null), null)
  const zero = pointDetail(point(30, 'BZF0', 64.2, { volume: 0 }))
  assert.ok(zero.includes(`Basis: ${BASIS_LABEL.indicative}`))
  assert.equal(zero.filter(l => /volume 0/.test(l)).length, 1)  // said once, by the basis line
  assert.ok(pointDetail(point(
    30,
    'BZF0',
    64.2,
    {
      volume: 0,
      settlement: 64.2,
      settlement_quality: 'settlement'
    }
  )).some(l => /^No trades this session \(volume 0\): the close is the settlement/.test(l)))
  assert.ok(pointDetail(point(0, 'CLZ26', 58.49, { volume: 152340 })).includes('Basis: settlement-basis close (traded session) · volume 152,340'))
})

test('change bar is flagged when either side had no trades, and the change is still reported', () => {
  const base = changeRow(3, 'BZK7', 64.0, 63.0)
  assert.deepEqual(changeLiquidity({ ...base, latest_volume: 10, baseline_volume: 5 }), { flagged: false, sides: [] })
  const flagged = changeLiquidity({ ...base, latest_volume: 0, baseline_volume: 5 })
  assert.equal(flagged.flagged, true)
  assert.match(flagged.sides[0], /^current /)
  assert.deepEqual(changeLiquidity({ ...base, latest_volume: 0, baseline_volume: 0 }).sides.length, 2)
  assert.equal(changeLiquidity({ ...base, baseline_volume: 0 }).sides[0].startsWith('comparison '), true)
  assert.deepEqual(changeLiquidity({ ...base, change: null, latest_volume: 0 }), { flagged: false, sides: [] })  // no bar: a gap, not a flag
  assert.deepEqual(changeLiquidity(base), { flagged: false, sides: [] })  // older payload without volumes
})
