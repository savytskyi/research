import { CompactSegmented } from './Controls'
import { Fragment, useMemo, useState } from 'react'
import { RowsChart, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import {
  checksPassed, curveRows, describeTest, effectPct, KIND_STYLE, modelLabel, numFmt, pctFmt, pFmt, REGIME_COLORS, regimeLabel,
  regimeSpans, seriesRows, signed, STATUS_STYLE, testsFor
} from '../lib/inventoryHedger'
import { ErrorState, LoadingState } from './LoadingState'
import type { InventoryHedger, Outcome, Regime, Status, Test, WeeklySeries } from '../types/inventoryHedger'
import { DataFreshness } from './DataFreshness'
import { ordinal } from '../../shared/lib/format'
import { rowAction } from '../lib/rowAction'

// Inventory Hedger Behaviour (research) on Market Pulse: Bouchouev's storage / hedging-pressure framework tested on stored
// inventories, CL calendar spreads and COT positions. Collapsed and loaded only when opened. Every number comes from the
// cached Python study (python -m backend.analytics.inventory_hedger.api build); this panel only presents it.

const C = {
  crude: '#4cc9f0',
  cush: '#f5b942',
  s13: '#37d39a',
  s12: '#8be9c4',
  s16: '#b388ff',
  pmpu: '#ff6b6b',
  sd: '#f5b942',
  mm: '#4cc9f0',
  hedge: '#e2e8f0',
  proxy: '#b388ff',
  scarcity: '#37d39a',
  scarcity_long: '#8b98a8'
}

function H4({ children }: { children: React.ReactNode }) {
  return <h4 className="mb-1 text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">{children}</h4>
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="mt-1 text-[10px] leading-4 text-muted">{children}</p>
}

function Badge({ status }: { status: Status }) {
  const s = STATUS_STYLE[status]
  return <span className={`inline-block whitespace-nowrap rounded border px-1.5 py-0.5 text-[10px] font-semibold ${s.className}`}>{s.label}</span>
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <section className="min-w-0 space-y-2 border-t border-edge px-4 py-3">{<H4>{title}</H4>}{children}</section>
}

function Table({ head, rows }: { head: string[]; rows: Array<Array<React.ReactNode>> }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[32rem] text-[11px]">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-muted">
            {head.map((h, i) => <th
              key={i}
              className="px-1.5 py-1 font-semibold"
            >
              {h}
            </th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => <tr
            key={i}
            className="border-t border-edge/60"
          >
            {r.map((c, j) => <td
              key={j}
              className={`px-1.5 py-1 ${j ? 'font-mono text-subtle' : 'text-foreground'}`}
            >
              {c}
            </td>)}
          </tr>)}
        </tbody>
      </table>
    </div>
  )
}

// Verdict and observed-vs-inferred ---------------------------------------------------------------------------------------
function Verdict({ data }: { data: InventoryHedger }) {
  const v = data.verdict
  const supported = v.supported > 0
  const calibration = data.null
  return (
    <div className={`rounded-lg border px-3 py-2 text-[12px] leading-5 text-foreground ${supported ? 'border-positive/40 bg-positive/5' : 'border-amber/40 bg-amber/5'}`}>
      <p className="font-semibold text-foreground">
        {v.insufficient === v.tests ? 'Insufficient history' : supported ? 'Supported predictive relationships found' : 'No relationship passed every check'}
      </p>
      <p>
        {v.supported} of {v.tests} pre-registered forecasts passed every check. {v.fragile} are fragile leads, {v.not_supported} are unsupported and {v.insufficient} have insufficient data.
        Smallest out-of-sample q {numFmt(v.min_q_oos)}.
      </p>
      <div className="mt-1.5 flex flex-wrap gap-1.5">
        {(['supported', 'fragile', 'not_supported'] as Status[]).map(s => (
          <span key={s} className={`rounded border px-1.5 py-0.5 text-[10px] ${STATUS_STYLE[s].className}`}>{STATUS_STYLE[s].label}: {v[s]}</span>
        ))}
      </div>
      <Note>
        {calibration.share_05 == null || calibration.share_01 == null ? 'P-value calibration unavailable. ' : <>
          With features shifted by at least a year, {numFmt(calibration.share_05 * 100, 1)}% of {calibration.tests} null tests
          reject at 5% ({numFmt(calibration.share_01 * 100, 1)}% at 1%).{' '}
        </>}
        Timing audit: {data.timing.decisions} weekly decisions, {data.timing.inventory_violations + data.timing.cot_violations + data.timing.entry_violations} publication-time violations. {data.timing.rule}
      </Note>
      {data.stale ? <p className="mt-1 text-[11px] text-amber">A newer WPSR week or COT report exists than this build used. Re-run <code>python -m backend.analytics.inventory_hedger.api build</code>.</p> : null}
    </div>
  )
}

function ObservedInferred({ data }: { data: InventoryHedger }) {
  return (
    <Table head={['Quantity', 'Status', 'What it is']} rows={data.observed_vs_inferred.map(r => [
      r.item,
      <span
        key="k"
        className={`font-sans font-semibold ${KIND_STYLE[r.kind]}`}
      >
        {r.kind}
      </span>,
      <span
        key="n"
        className="font-sans text-muted"
      >
        {r.note}
      </span>
    ])} />
  )
}

// Current state ----------------------------------------------------------------------------------------------------------
function Tile({ label, value, sub }: { label: string; value: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge bg-panel/30 px-2.5 py-1.5">
      <p className="text-[10px] uppercase tracking-wide text-muted">{label}</p>
      <p className="font-mono text-[13px] text-foreground">{value}</p>
      {sub ? <p className="text-[10px] text-muted">{sub}</p> : null}
    </div>
  )
}

function CurrentState({ data }: { data: InventoryHedger }) {
  const c = data.current
  const dot = (r: Regime | null) => r ? <span className="mr-1 inline-block h-2 w-2 rounded-full" style={{ background: REGIME_COLORS[r] }} /> : null
  return (
    <div className="space-y-1.5">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
        <Tile label="Regime (crude)" value={<>{dot(c.regime)}{regimeLabel(data, c.regime)}</>} sub={<>Cushing rule: {regimeLabel(data, c.regime_cushing)}</>} />
        <Tile
          label="Commercial crude"
          value={`${numFmt(
            c.crude_mb,
            1
          )} mb`}
          sub={`${signed(
            c.crude_sa,
            1,
            '%'
          )} vs 5y norm · ${c.crude_pct_10y == null || !Number.isFinite(c.crude_pct_10y) ? '—' : `${ordinal(c.crude_pct_10y)} pct`} (10y)`}
        />
        <Tile label="Cushing" value={`${numFmt(c.cush_mb, 1)} mb`} sub={`${signed(c.cush_sa, 1, '%')} vs 5y norm · 4w ${signed(c.cush_d4, 1, 'pp')}`} />
        <Tile
          label="CL1-CL2 / CL1-CL3 / CL1-CL6"
          value={`${signed(
            c.s12,
            2
          )} / ${signed(
            c.s13,
            2
          )} / ${signed(
            c.s16,
            2
          )}%`}
          sub="% of front; + = backwardation"
        />
        <Tile
          label="Scarcity index"
          value={signed(
            c.scarcity,
            2
          )}
          sub={`${c.scarcity_pct == null || !Number.isFinite(c.scarcity_pct) ? '—' : `${ordinal(c.scarcity_pct)} pct`} since 2012 · no-Cushing ${signed(
            c.scarcity_long,
            2
          )}`}
        />
        <Tile label="Curve vs stocks" value={`${signed(c.curve_resid, 2)}pp`} sub="+ = curve tighter than stocks imply" />
        <Tile
          label="Commercial footprint"
          value={`${signed(
            c.hedge_net,
            1
          )}% OI`}
          sub={`PMPU+SD z ${signed(
            c.hedge_z,
            2
          )} · PMPU ${signed(
            c.pmpu_z,
            2
          )} · SD ${signed(
            c.sd_z,
            2
          )}`}
        />
        <Tile label="Managed money" value={`${signed(c.mm_net, 1)}% OI`} sub={`z ${signed(c.mm_z, 2)}`} />
        <Tile label="Carry-storage proxy (inferred)" value={`${numFmt(c.proxy_mb, 1)} mb`} sub="Cushing excess in contango; 0 in backwardation" />
        <Tile label="Brent - WTI (spot, lagged)" value={`$${numFmt(c.brent_wti, 2)}`} />
        <Tile label="Inputs as of" value={c.date} sub={`WPSR ${c.crude_week ?? '–'} · COT ${c.cot_date ?? '–'}`} />
      </div>
      <Note>Descriptive state, not a forecast: none of these readings has supported out-of-sample predictive power below.</Note>
    </div>
  )
}

// Storage relationship ---------------------------------------------------------------------------------------------------
function StorageCurve({ data }: { data: InventoryHedger }) {
  const [inv, setInv] = useState<'crude_sa' | 'cush_sa'>('crude_sa')
  const fit = data.storage[inv].s13
  const rows = fit.bins.map(b => ({
    x: `${signed(
      b.lo,
      0
    )}…${signed(
      b.hi,
      0
    )}%`,
    mean: b.mean * 100,
    err: [
      b.mean * 100 - b.p25 * 100,
      b.p75 * 100 - b.mean * 100
    ],
    back: b.backwardation_share,
    n: b.n
  }))
  const d6 = data.storage.cl1_cl6 as Record<string, { n: number; pearson: number | null }>
  return (
    <div className="space-y-2">
      <CompactSegmented variant="radio" wrap
        label="Inventory"
        value={inv}
        onChange={setInv}
        options={[
          {
            value: 'crude_sa',
            label: 'US commercial crude'
          },
          {
            value: 'cush_sa',
            label: 'Cushing'
          }
        ]}
      />
      <div className="h-56">
        <RowsChart
          rows={rows}
          height="100%"
          legend={false}
          x={{ kind: 'category', value: 'x' }}
          formatAxis={{ left: value => `${value}%` }}
          references={[{ value: 0, label: '', color: '#5b6676' }]}
          series={[
            {
              id: 'mean',
              value: 'mean',
              label: 'Mean CL1-CL3',
              kind: 'bar',
              color: C.s13,
              opacity: 0.75,
              bars: row => ({ error: { below: row.err[0], above: row.err[1], color: 'rgb(var(--color-foreground))', cap: 3 } }),
            },
          ]}
          tooltip={(row, label, entries) => (
            <ChartRowTooltip row={row} label={label} entries={entries} format={value => `${Number(value).toFixed(2)}%`} />
          )}
        />
      </div>
      <Table head={['Era', 'Weeks', 'Spearman ρ', 'Slope (pp spread per 1pp stocks)', 't (HAC 26)']} rows={[
        ['All', fit.n, numFmt(fit.spearman), numFmt(fit.slope == null ? null : fit.slope * 100, 3), numFmt(fit.t)],
        ...Object.entries(fit.eras).map(([e, r]) => [e, r.n, numFmt(r.spearman), numFmt(r.slope == null ? null : r.slope * 100, 3), numFmt(r.t)])
      ]} />
      <Note>
        CL1-CL3 (% of front) by decile of {inv === 'crude_sa' ? 'commercial crude' : 'Cushing stocks'} versus the prior five years’ same week; bars are means, whiskers the 25th–75th percentile.
        This is Working’s supply-of-storage curve: low stocks go with backwardation, high stocks with contango, and
          the relationship flattens in deep contango, where carry is capped by storage cost.
        Contemporaneous and descriptive. CL1-CL6 (IBKR, {String(data.storage.cl1_cl6.first ?? '–')} → {String(data.storage.cl1_cl6.last ?? '–')}, {d6.crude_sa?.n ?? 0} weeks) correlates {numFmt(d6.s13?.pearson)} with CL1-CL3 — too short a history to test separately.
      </Note>
    </div>
  )
}

// Time series ------------------------------------------------------------------------------------------------------------
type View = 'physical' | 'positioning' | 'scarcity'
const VIEWS: Record<View, {
  label: string;
  left: Array<keyof WeeklySeries>;
  right: Array<keyof WeeklySeries>;
  leftUnit: string;
  rightUnit: string;
  names: Record<string, string>
}> = {
  physical: {
    label: 'Stocks vs curve',
    left: [
      'crude_sa',
      'cush_sa'
    ],
    right: ['s13'],
    leftUnit: '%',
    rightUnit: '%',
    names: {
      crude_sa: 'Crude vs norm',
      cush_sa: 'Cushing vs norm',
      s13: 'CL1-CL3 (right)'
    }
  },
  positioning: {
    label: 'Positioning',
    left: [
      'pmpu',
      'sd',
      'mm',
      'hedge'
    ],
    right: ['proxy'],
    leftUnit: '%',
    rightUnit: 'mb',
    names: {
      pmpu: 'PMPU net % OI',
      sd: 'Swap dealer net',
      mm: 'Managed money net',
      hedge: 'PMPU + SD',
      proxy: 'Carry-storage proxy (inferred, right)'
    }
  },
  scarcity: {
    label: 'Scarcity',
    left: [
      'scarcity',
      'scarcity_long'
    ],
    right: ['s13'],
    leftUnit: '',
    rightUnit: '%',
    names: {
      scarcity: 'Scarcity index',
      scarcity_long: 'Scarcity (no Cushing)',
      s13: 'CL1-CL3 (right)'
    }
  }
}

function TimeSeries({ data }: { data: InventoryHedger }) {
  const [view, setView] = useState<View>('physical')
  const [since, setSince] = useState<string>('2009-01-01')
  const v = VIEWS[view]
  const rows = useMemo(() => seriesRows(data.series, [...v.left, ...v.right, 'regime'], since), [data, v, since])
  const spans = useMemo(() => regimeSpans(rows), [rows])
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <CompactSegmented variant="radio" wrap label="View" value={view} onChange={setView} options={(Object.keys(VIEWS) as View[]).map(k => ({ value: k, label: VIEWS[k].label }))} />
        <CompactSegmented variant="radio" wrap
          label="Since"
          value={since}
          onChange={setSince}
          options={[
            {
              value: '1990-01-01',
              label: '1990'
            },
            {
              value: '2009-01-01',
              label: '2009'
            },
            {
              value: '2020-01-01',
              label: '2020'
            }
          ]}
        />
      </div>
      <div className="h-64">
        <RowsChart
          rows={rows}
          height="100%"
          x={{ kind: 'category', value: 'date', tick: value => value.slice(0, 4) }}
          formatAxis={{ left: value => `${value}${v.leftUnit}`, right: value => `${value}${v.rightUnit}` }}
          references={[{ value: 0, label: '', color: '#5b6676' }]}
          shading={spans.map(span => ({ from: span.from, to: span.to, fill: REGIME_COLORS[span.regime], opacity: 0.1 }))}
          series={[
            ...v.left.map(key => ({
              id: key,
              value: key,
              label: v.names[key] ?? key,
              color: C[key as keyof typeof C],
              width: 1.3,
            })),
            ...v.right.map(key => ({
              id: key,
              value: key,
              label: v.names[key] ?? key,
              color: C[key as keyof typeof C],
              width: 1.3,
              axis: 'right' as const,
              dash: [4, 2],
            })),
          ]}
          tooltip={(row, label, entries) => (
            <ChartRowTooltip
              row={row}
              label={label}
              entries={entries}
              format={(value, name) => [Number(value).toFixed(2), name]}
            />
          )}
        />
      </div>
      <div className="flex flex-wrap gap-3 text-[10px] text-muted">
        {data.settings.regimes.map(r => <span key={r}>
          <span
            className="mr-1 inline-block h-2 w-3 rounded-sm"
            style={{
              background: REGIME_COLORS[r],
              opacity: 0.6
            }}
          />
          {data.settings.regime_labels[r]}
        </span>)}
      </div>
      <Note>Weekly decision grid (Fridays), point in time. Background bands: regime from the crude rule. Positioning lines are net
        % of open interest (observed); the carry-storage proxy is an inference, not a measurement.</Note>
    </div>
  )
}

// Lead-lag ---------------------------------------------------------------------------------------------------------------
function LeadLagView({ data }: { data: InventoryHedger }) {
  const [inv, setInv] = useState<'crude' | 'cush'>('cush')
  const L = data.lead_lag[inv]
  const W: Array<['week' | 'pre' | 'rel' | 'post', string]> = [
    [
      'week',
      'Reference week (Fri→Fri)'
    ],
    [
      'pre',
      'After week end, before release'
    ],
    [
      'rel',
      'Release session'
    ],
    [
      'post',
      'Rest of the following week'
    ]
  ]
  const outs: Outcome[] = ['sp12', 'sp13', 'cl']
  const g = (o: Outcome) => L[o].granger
  return (
    <div className="space-y-2">
      <CompactSegmented variant="radio" wrap label="Inventory" value={inv} onChange={setInv} options={[{ value: 'cush', label: 'Cushing' }, { value: 'crude', label: 'US commercial crude' }]} />
      <Table head={['Window', ...outs.map(o => `${data.settings.outcome_labels[o].split(' (')[0]} corr (t)`)]} rows={W.map(([k, label]) => [
        label, ...outs.map(o => {
          const w = L[o].windows[k]
          return w ? `${signed(w.corr, 3)} (${numFmt(w.t)})` : '–'
        })
      ])} />
      <Table head={['Granger-style (weekly, HAC)', ...outs.map(o => data.settings.outcome_labels[o].split(' (')[0])]} rows={[
        [
          'Last week’s change → this week’s surprise (market leads the data)',
          ...outs.map(o => g(o).spread_to_inventory ? `t ${numFmt(g(o).spread_to_inventory!.t)} · p ${pFmt(g(o).spread_to_inventory!.p)}` : '–')
        ],
        [
          'Last week’s surprise → this week’s change (data lead the market)',
          ...outs.map(o => g(o).inventory_to_spread ? `t ${numFmt(g(o).inventory_to_spread!.t)} · p ${pFmt(g(o).inventory_to_spread!.p)}` : '–')
        ]
      ]} />
      <div className="flex flex-wrap gap-1 font-mono text-[10px] text-subtle">
        <span className="text-muted">Cross-correlation, surprise(t) vs CL1-CL3 change(t+L):</span>
        {L.sp13.cross.map(x => <span
          key={x.lag}
          className={x.corr != null && x.se != null && Math.abs(x.corr) > 2 * x.se ? 'text-amber' : ''}
        >L{x.lag >= 0 ? '+' : ''}{x.lag}: {signed(
          x.corr,
          2
        )}</span>)}
      </div>
      <Note>
        Surprise = weekly stock change minus the prior five years’ average change for that week (mb). Spread changes
        are same-contract (long front), so a build
        that weakens the spread shows as a negative correlation. Amber lags exceed ±2 standard errors.
        Reading (build {data.generated_at.slice(
          0,
          10
        )}): for Cushing the spread moves in the weeks <em>before</em> the number (lags −3…0) and predicts the surprise, while the surprise does not predict
        later spread changes — private storage and pipeline data reach prices before the WPSR. For commercial crude
          the links are weaker, and most of the reaction comes between the week’s end and the release.
      </Note>
    </div>
  )
}

// Outright vs spread -----------------------------------------------------------------------------------------------------
function PriceVsSpread({ data }: { data: InventoryHedger }) {
  return (
    <>
      <Table
        head={[
          'Weeks',
          'n',
          'corr(CL, CL1-CL3)',
          'Spread beta to CL',
          't',
          'sd CL / week',
          'sd spread / week'
        ]}
        rows={Object.entries(data.price_vs_spread).map(([g, r]) => [
        g, r.n, numFmt(r.corr), numFmt(r.beta, 3), numFmt(r.t), `${numFmt(r.sd_cl)}%`, `${numFmt(r.sd_sp)}%`
      ])}
      />
      <Note>
        Weekly CL return vs same-contract CL1-CL3 change (both in % of the front price). Calendar spreads carry about
        a quarter to a third of outright volatility, and
        are most tied to flat price in tight markets: rallies come with steeper backwardation when stocks are scarce.
        Outright and spread forecasts are therefore tested separately.
      </Note>
    </>
  )
}

// Regimes ----------------------------------------------------------------------------------------------------------------
function Regimes({ data }: { data: InventoryHedger }) {
  const [rule, setRule] = useState<'crude' | 'cushing'>('crude')
  const [o, setO] = useState<Outcome>('sp13')
  const [h, setH] = useState<number>(20)
  const R = data.regimes[rule]
  const cell = R.outcomes[o]?.[String(h)]
  const minQ = Math.min(...Object.values(R.outcomes).flatMap(byH => Object.values(byH).flatMap(x => Object.values(x.regimes).map(c => c.q ?? 1))))
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <CompactSegmented variant="radio" wrap label="Rule" value={rule} onChange={setRule} options={[{ value: 'crude', label: 'Commercial crude' }, { value: 'cushing', label: 'Cushing' }]} />
        <CompactSegmented variant="radio" wrap
          label="Outcome"
          value={o}
          onChange={setO}
          options={data.settings.outcomes.map(x => ({
            value: x,
            label: data.settings.outcome_labels[x].split(' (')[0]
          }))}
        />
        <CompactSegmented variant="radio" wrap
          label="Horizon"
          value={h}
          onChange={setH}
          options={data.settings.horizons.map(x => ({
            value: x,
            label: data.settings.horizon_labels[String(x)]
          }))}
        />
      </div>
      <Table head={['Regime', 'Weeks', 'Episodes (median wks)', 'Mean fwd', 'HAC se', 'Up', 'vs rest p', 'q']} rows={data.settings.regimes.map(r => {
        const x = cell?.regimes[r]
        return [
          <span key="r">
            <span
              className="mr-1 inline-block h-2 w-2 rounded-full"
              style={{ background: REGIME_COLORS[r] }}
            />
            {data.settings.regime_labels[r]}
          </span>,
          R.counts[r],
          `${R.spells[r].episodes} (${numFmt(R.spells[r].median_weeks, 0)})`,
          pctFmt(x?.mean),
          pctFmt(x?.se ?? null),
          x?.hit != null ? `${(x.hit * 100).toFixed(0)}%` : '–',
          pFmt(x?.p_vs_rest),
          pFmt(x?.q)
        ]
      })} />
      <ul className="space-y-0.5 text-[10px] text-muted">
        {data.settings.regimes.map(r => <li key={r}><span className="text-subtle">{data.settings.regime_labels[r]}:</span> {data.settings.regime_rules[r]}</li>)}
      </ul>
      <Note>
        Point-in-time rules from {R.first ?? '–'} (10-year trailing percentiles need 5 years of history). All-weeks mean {pctFmt(cell?.all_mean)} (n {cell?.n_all}).
        q is Benjamini-Hochberg over all {R.comparisons} regime comparisons (smallest {pFmt(minQ)}).
        {minQ > 0.1 ? ' None is below 0.10: differences in forward returns between regimes are suggestive at best, not reliable.' : ' Cells with q ≤ 0.10 survive the correction for this many comparisons.'}
      </Note>
    </div>
  )
}

// Positioning vs inventories ---------------------------------------------------------------------------------------------
function Attribution({ data }: { data: InventoryHedger }) {
  const A = data.attribution
  const labels: Record<string, string> = { pmpu: 'Producers/merchants', sd: 'Swap dealers', hedge: 'PMPU + SD', mm: 'Managed money' }
  const k = ['pmpu', 'sd', 'hedge', 'mm'].filter(x => A.changes[x])
  return (
    <div className="space-y-2">
      <Table head={['Weekly Δ net % OI', 'n', 'R² price', 'R² physical', 'R² all', 't CL ret', 't Δcrude', 't ΔCushing', 't ΔCL1-CL3']} rows={k.map(c => {
        const r = A.changes[c]
        return [
          labels[c],
          r.n,
          numFmt(
            r.r2_price,
            3
          ),
          numFmt(
            r.r2_physical,
            3
          ),
          numFmt(
            r.r2_full,
            3
          ),
          numFmt(r.coefs.cl_return.t),
          numFmt(r.coefs.d_crude_sa.t),
          numFmt(r.coefs.d_cush_sa.t),
          numFmt(r.coefs.d_s13.t)
        ]
      })} />
      <Table
        head={[
          'Inferred carry-storage proxy vs',
          'Weeks',
          'Level corr',
          'Weekly Δ corr',
          '13-week Δ corr',
          '13-week Δ t (HAC)'
        ]}
        rows={([
          'pmpu',
          'sd',
          'hedge'
        ] as const).filter(c => data.inferred[c]).map(c => {
        const r = data.inferred[c]
        return [labels[c], r.n, numFmt(r.level_corr), numFmt(r.change_corr), numFmt(r.change13_corr), numFmt(r.change13_t)]
      })}
      />
      <Note>
        Reading (build {data.generated_at.slice(
          0,
          10
        )}). Inventory hedgers are a latent group: COT does not report them. If storage were the main driver of commercial
          positions, weekly position changes would
        track stock changes. They hardly do (physical R² ≈ 1%); commercial and swap-dealer positions move with price and with the curve. Over quarters,
        swap-dealer net length rises as Cushing fills in contango (the inferred carry-storage proxy), the pattern
          expected when investor length absorbs the short hedges
        of stored barrels. Producer/merchant net shorts are largest in high-storage periods (level correlation), but
          that is a slow co-trend, not a weekly link.
      </Note>
    </div>
  )
}

// Tests ------------------------------------------------------------------------------------------------------------------
function CurveChart({ id, last }: { id: string; last: string }) {
  const result = useApi(signal => api.inventoryHedgerCurve(id, signal), [id])
  if (result.error) return <p className="text-[11px] text-negative">{result.error}</p>
  if (result.data?.test !== id) return <p className="text-[11px] text-muted">Loading walk-forward curve…</p>
  const rows = curveRows(result.data)
  const through = result.data.days.at(-1)
  return <>
    {through && through < last ? <p className="text-[11px] text-amber">
      The cached chart ends on {through}. Summary statistics include settlements through {last}.
    </p> : null}
    <div className="h-40">
      <RowsChart
        rows={rows}
        height={'100%'}
        x={{ kind: 'category', value: 'date', tick: (d: string) => d.slice(0, 4) }}
        units={{ left: '%' }}
        legend={false}
        references={[{ value: 0, color: '#5b6676', label: '' }]}
        series={[{ id: 'net', value: 'net', label: 'net', color: '#4cc9f0', width: 1.3 }]}
        tooltip={(row, label, entries) => (
          <ChartRowTooltip
            row={row}
            label={label}
            entries={entries}
            format={x => [`${Number(x).toFixed(2)}%`, 'cumulative net P&L']}
          />
        )}
      />
    </div>
  </>
}

function TestDetail({ data, t }: { data: InventoryHedger; t: Test }) {
  const i = t.insample
  return (
    <div className="space-y-2 rounded-lg border border-edge bg-panel/30 p-3">
      <p className="text-[12px] text-foreground">{describeTest(data, t)}</p>
      <ul className="grid gap-x-4 gap-y-0.5 text-[11px] sm:grid-cols-2">
        {Object.entries(t.checks).map(([k, ok]) => <li
          key={k}
          className={ok ? 'text-positive' : 'text-muted'}
        >
          <span className="mr-1 font-mono">
            {ok ? '✓' : '✗'}
          </span>
          {data.settings.check_labels[k] ?? k}
        </li>)}
      </ul>
      {i ? (
        <div className="grid gap-2 text-[11px] text-subtle md:grid-cols-2">
          <div>
            <p className="text-muted">Eras (liquidity and market-structure changes)</p>
            {Object.entries(i.eras).map(([e, r]) => <p key={e} className="font-mono">{e}: {pctFmt(r.coef, 3)} per sd, t {numFmt(r.t)}, n {r.n}</p>)}
            <p className="font-mono">without 2008/2020: {pctFmt(i.ex_crisis?.coef, 3)}, p {pFmt(i.ex_crisis?.p)}</p>
            <p className="font-mono">with controls ({i.controls?.controls.join(', ')}): p {pFmt(i.controls?.p)}</p>
          </div>
          <div>
            <p className="text-muted">By regime</p>
            {Object.entries(i.regimes).map(([r, x]) => <p
              key={r}
              className="font-mono"
            >{data.settings.regime_labels[r as Regime]}: {pctFmt(
              x!.coef,
              3
            )}, t {numFmt(x!.t)}, n {x!.n}</p>)}
          </div>
        </div>
      ) : null}
      {i?.quintiles ? (
        <Table head={['Feature quintile', 'Range', 'n (indep.)', 'Mean fwd', 'HAC se', 'Up']} rows={i.quintiles.map((q, k) => [
          `Q${k + 1}`,
          `${numFmt(q.x_lo)} … ${numFmt(q.x_hi)}`,
          `${q.n} (${q.n_indep})`,
          pctFmt(q.mean),
          pctFmt(q.se),
          q.hit != null ? `${(q.hit * 100).toFixed(0)}%` : '–'
        ])} />
      ) : null}
      {t.oos ? (
        <p className="font-mono text-[11px] text-subtle">
          Walk-forward from {t.oos.first} ({t.oos.n} decisions, ~{t.oos.n_indep} independent): OOS R² {pctFmt(t.oos.r2_oos)}, Clark-West p {pFmt(t.oos.cw_p)};
          net {pctFmt(t.sim?.base?.ann_net ?? null)}/yr, Sharpe {numFmt(t.sim?.base?.sharpe_net)}, max drawdown {pctFmt(t.sim?.base ? -t.sim.base.max_dd : null)}; stress {pctFmt(t.sim?.stress?.ann_net ?? null)}/yr.
        </p>
      ) : null}
      {t.simulation_reason ? <p className="text-xs text-amber">{t.simulation_reason}</p> : null}
      {t.sim?.base ? <CurveChart id={t.id} last={t.sim.base.last} /> : null}
      <Note>{data.settings.costs.base.label} Stress: {data.settings.costs.stress.label}. P&L in % of one contract’s front notional, additive.</Note>
    </div>
  )
}

function Tests({ data }: { data: InventoryHedger }) {
  const [o, setO] = useState<Outcome>('sp13')
  const [h, setH] = useState<number>(20)
  const [open, setOpen] = useState<string | null>(null)
  const tests = testsFor(data, o, h)
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <CompactSegmented variant="radio" wrap label="Outcome" value={o} onChange={setO} options={data.settings.outcomes.map(x => ({ value: x, label: data.settings.outcome_labels[x] }))} />
        <CompactSegmented variant="radio" wrap
          label="Horizon"
          value={h}
          onChange={setH}
          options={data.settings.horizons.map(x => ({
            value: x,
            label: data.settings.horizon_labels[String(x)]
          }))}
        />
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[44rem] text-[11px]">
          <thead><tr className="text-left text-[10px] uppercase tracking-wide text-muted">
            {[
              'Predictor',
              'n',
              'Effect / sd',
              't',
              'p',
              'q',
              'OOS R²',
              'CW p',
              'Net Sharpe',
              'Checks',
              'Status'
            ].map(x => <th
              key={x}
              className="px-1.5 py-1 font-semibold"
            >
              {x}
            </th>)}
          </tr></thead>
          <tbody>
            {tests.map(t => (
              <Fragment key={t.id}>
                <tr {...rowAction(() => setOpen(open === t.id ? null : t.id), open === t.id)} className="cursor-pointer border-t border-edge/60 hover:bg-hover/40">
                  <td className="px-1.5 py-1 text-foreground">{modelLabel(data, t.model)}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{t.insample?.n ?? '–'}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{pctFmt(effectPct(t), 3)}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{numFmt(t.insample?.t[0])}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{pFmt(t.insample?.p)}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{pFmt(t.q_insample)}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{pctFmt(t.oos?.r2_oos ?? null)}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{pFmt(t.oos?.cw_p)}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{numFmt(t.sim?.base?.sharpe_net)}</td>
                  <td className="px-1.5 py-1 font-mono text-subtle">{checksPassed(t)}/{data.settings.core_checks.length}</td>
                  <td className="px-1.5 py-1"><Badge status={t.status} /></td>
                </tr>
                {open === t.id ? <tr><td colSpan={11} className="p-2"><TestDetail data={data} t={t} /></td></tr> : null}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
      <Note>
        Effect = change in the forward outcome (% of front notional) per 1 sd of the predictor, in sample, Newey-West
        errors; p is the larger of the HAC p and the median
        p of non-overlapping subsamples. Two-feature rows use a joint Wald test. Supported requires every check: {data.settings.core_checks.map(k => data.settings.check_labels[k]).join('; ')}. Click a row for details.
      </Note>
    </div>
  )
}

function Body({ data }: { data: InventoryHedger }) {
  return (
    <div>
      <div className="space-y-3 px-4 py-3">
        <Verdict data={data} />
        <CurrentState data={data} />
      </div>
      <Section title="Observed, derived and inferred"><ObservedInferred data={data} /></Section>
      <Section title="1 · Stocks and curve structure (storage relationship)"><StorageCurve data={data} /></Section>
      <Section title="History: stocks, curve, positioning and regimes"><TimeSeries data={data} /></Section>
      <Section title="2 · Do inventories lead spreads, or spreads lead inventories?"><LeadLagView data={data} /></Section>
      <Section title="3 · Outright price vs calendar spread"><PriceVsSpread data={data} /></Section>
      <Section title="4 · Regimes: tight, excess, normalizing"><Regimes data={data} /></Section>
      <Section title="Hedger positions vs inventories (latent exposure)"><Attribution data={data} /></Section>
      <Section title="6–9 · Predictive tests (walk-forward, publication-time safe)"><Tests data={data} /></Section>
      <Section title="Coverage and caveats">
        <ul className="list-disc space-y-0.5 pl-4 text-[11px] text-muted">{data.caveats.map((c, i) => <li key={i}>{c}</li>)}</ul>
        <Note>Built {data.generated_at} · method v{data.method_version} · eras: {data.settings.eras.map(e => `${e} (${data.settings.era_notes[e]})`).join('; ')}</Note>
      </Section>
    </div>
  )
}

export function InventoryHedgerPanel() {
  const [requested, setRequested] = useState(false)
  const [reconstructed, setReconstructed] = useState(false)
  const result = useApi(signal => requested && reconstructed ? api.inventoryHedger(signal) : Promise.resolve(null), [requested, reconstructed])
  return (
    <details id="inventory-hedger" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>Inventory Hedger Behaviour (research)</h2>
        <span className="text-[11px] text-muted"><b className="font-semibold text-amber">Research only.</b> Stocks, CL calendar spreads and commercial positions: what is related, what leads, and what (doesn’t) predict</span>
      </summary>
      <DataFreshness inputs={['eia_weekly', 'pricing', 'cftc_cot']} className="px-4 pt-2" />
      <div className="border-t border-edge">
        {requested ? <label className="flex items-start gap-2 px-4 py-2 text-[11px] text-amber">
          <input type="checkbox" checked={reconstructed} onChange={e => setReconstructed(e.target.checked)} />
          <span>Show reconstructed research. Strict results require verified COT releases and historical editions for the full inventory basket.</span>
        </label> : null}
        {!requested || !reconstructed ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Loading the inventory-hedger study…" /> : <Body data={result.data} />}
      </div>
    </details>
  )
}
