import { CompactSegmented } from './Controls'
import { useMemo, useState } from 'react'
import { RowsChart, rowTooltipEntries, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import {
  ACTUAL_COLOR, changeRows, decodeSeries, directionWord, dmText, domainOf, driverBars, ESTIMATE_COLOR, formatQty, groupLabel, levelRows,
  nowcastLabel, num, pct, pctMove, rankedModels, RESIDUAL_COLOR, windowRows, WINDOWS, type ChangeRow, type LevelRow, type Unit, type WindowId
} from '../lib/positioningModel'
import { ErrorState, LoadingState } from './LoadingState'
import type { PositioningModel } from '../types/positioningModel'
import { DataFreshness } from './DataFreshness'

// Managed Money Momentum Model on Market Pulse: estimated weekly CFTC managed-money changes in NYMEX WTI from CL price
// momentum, compared with the published reports. Collapsed and loaded only when opened (/api/positioning-model). The
// actual net-length history in barrels and USD stays in Speculative Oil Positioning; this panel only charts estimates
// against actuals.


function Stat({ label, value, note, tone }: { label: string; value: string; note?: string; tone?: 'estimate' | 'actual' }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge px-3 py-2">
      <p className="text-[10px] uppercase tracking-[0.12em] text-muted">
        {tone ? <span
          className="mr-1 inline-block h-2 w-2 rounded-full align-middle"
          style={{ background: tone === 'estimate' ? ESTIMATE_COLOR : ACTUAL_COLOR }}
        /> : null}
        {label}
      </p>
      <p className="font-mono text-sm text-foreground">{value}</p>
      {note ? <p className="text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

function ChangeTooltip({ active, payload, unit }: { active?: boolean; payload?: Array<{ payload: ChangeRow }>; unit: Unit }) {
  const p = active ? payload?.[0]?.payload : null
  if (!p) return null
  const q = (v: number | null) => v == null ? '—' : formatQty(unit === 'mb' ? v * 1000 : v, unit, true)
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">Week to {formatDate(p.date)}{p.reported ? '' : ' · not yet published'}</p>
      <p><span style={{ color: ACTUAL_COLOR }}>■</span> Actual (CFTC): <b className="font-mono">{p.reported ? q(p.actual) : 'not published'}</b></p>
      <p><span style={{ color: ESTIMATE_COLOR }}>■</span> Estimated (model): <b className="font-mono">{q(p.estimate)}</b></p>
      {p.band80 ? <p className="text-muted">80% band {q(p.band80[0])} to {q(p.band80[1])}{p.band95 ? ` · 95% ${q(p.band95[0])} to ${q(p.band95[1])}` : ''}</p> : null}
      {p.residual != null ? <p>Residual (actual − estimate): <span className="font-mono">{q(p.residual)}</span></p> : null}
      {p.spot ? <p className="text-amber">{p.spot} spot-based sessions in the feature window</p> : null}
    </div>
  )
}

function LevelTooltip({ active, payload, unit }: { active?: boolean; payload?: Array<{ payload: LevelRow }>; unit: Unit }) {
  const p = active ? payload?.[0]?.payload : null
  if (!p) return null
  const q = (v: number | null) => v == null ? '—' : formatQty(unit === 'mb' ? v * 1000 : v, unit)
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(p.date)}{p.reported ? '' : ' · not yet published'}</p>
      <p><span style={{ color: ACTUAL_COLOR }}>■</span> Actual net: <b className="font-mono">{p.reported ? q(p.actual) : 'not published'}</b></p>
      <p><span style={{ color: ESTIMATE_COLOR }}>■</span> Estimated net: <b className="font-mono">
        {q(p.estimate)}
      </b>{p.steps && p.steps > 1 ? ` (${p.steps} estimated weeks chained)` : ''}</p>
      {p.band80 ? <p className="text-muted">80% band {q(p.band80[0])} to {q(p.band80[1])}</p> : null}
    </div>
  )
}

const yTick = (unit: Unit) => (v: number) => unit === 'mb' ? `${v.toFixed(0)}` : `${(v / 1000).toFixed(0)}k`

function ChangeChart({ rows, unit }: { rows: ChangeRow[]; unit: Unit }) {
  const domain = domainOf(rows.flatMap(r => [r.actual, r.estimate, r.band95]))
  return (
    <div className="h-72">
      <RowsChart
        axisLabels={{ left: unit === 'mb' ? 'weekly change (mb)' : 'weekly change (contracts)' }}
        rows={rows}
        height={'100%'}
        x={{ kind: 'category', value: 'date', tick: d => String(d).slice(0, 7) }}
        formatAxis={{ left: yTick(unit) }}
        domain={{ left: domain }}
        legend={true}
        references={[{ value: 0, color: 'rgb(var(--color-edge))', label: '' }]}
        series={[
          {
            id: 'band95',
            value: 'band95',
            label: 'Estimate 95% band',
            kind: 'area' as const,
            fill: ESTIMATE_COLOR,
            fillOpacity: 0.1,
            legend: true,
          },
          {
            id: 'band80',
            value: 'band80',
            label: 'Estimate 80% band',
            kind: 'area' as const,
            fill: ESTIMATE_COLOR,
            fillOpacity: 0.2,
            legend: true,
          },
          {
            id: 'actual',
            value: 'actual',
            label: 'Actual CFTC change',
            kind: 'bar' as const,
            color: ACTUAL_COLOR,
            barRadius: [2, 2, 0, 0],
          },
          { id: 'estimate', value: 'estimate', label: 'Estimated change', color: ESTIMATE_COLOR, width: 2 },
        ]}
        tooltip={(row, _label, entries) => <ChangeTooltip unit={unit} active payload={rowTooltipEntries(row, entries)} />}
      />
    </div>
  )
}

function ResidualChart({ rows, unit }: { rows: ChangeRow[]; unit: Unit }) {
  const data = rows.filter(r => r.residual != null)
  return (
    <div className="h-40">
      <RowsChart
        axisLabels={{ left: 'actual − estimate' }}
        rows={data}
        height={'100%'}
        x={{ kind: 'category', value: 'date', tick: d => String(d).slice(0, 7) }}
        formatAxis={{ left: yTick(unit) }}
        domain={{ left: domainOf(data.map(r => r.residual)) }}
        legend={false}
        references={[{ value: 0, color: 'rgb(var(--color-edge))', label: '' }]}
        series={[{ id: 'residual', value: 'residual', label: 'Residual', kind: 'bar' as const, color: RESIDUAL_COLOR }]}
        tooltip={(row, _label, entries) => <ChangeTooltip unit={unit} active payload={rowTooltipEntries(row, entries)} />}
      />
    </div>
  )
}

function LevelChart({ rows, unit }: { rows: LevelRow[]; unit: Unit }) {
  return (
    <div className="h-64">
      <RowsChart
        axisLabels={{ left: unit === 'mb' ? 'net position (mb)' : 'net position (contracts)' }}
        rows={rows}
        height={'100%'}
        x={{ kind: 'category', value: 'date', tick: d => String(d).slice(0, 7) }}
        formatAxis={{ left: yTick(unit) }}
        domain={{ left: domainOf(rows.flatMap(r => [r.actual, r.estimate, r.band80])) }}
        legend={true}
        references={[{ value: 0, color: 'rgb(var(--color-edge))', label: '' }]}
        series={[
          {
            id: 'band80',
            value: 'band80',
            label: 'Estimate 80% band',
            kind: 'area' as const,
            fill: ESTIMATE_COLOR,
            fillOpacity: 0.18,
            legend: true,
          },
          { id: 'actual', value: 'actual', label: 'Actual net (CFTC)', color: ACTUAL_COLOR, width: 2 },
          {
            id: 'estimate',
            value: 'estimate',
            label: 'Estimated net (last published + estimated change)',
            color: ESTIMATE_COLOR,
            width: 1.5,
            dash: parseChartDash('4 2'),
          },
        ]}
        tooltip={(row, _label, entries) => <LevelTooltip unit={unit} active payload={rowTooltipEntries(row, entries)} />}
      />
    </div>
  )
}

function Drivers({ data, unit }: { data: PositioningModel; unit: Unit }) {
  const [index, setIndex] = useState(data.drivers.length - 1)
  const d = data.drivers[Math.min(index, data.drivers.length - 1)]
  const [open, setOpen] = useState<string | null>(null)
  if (!d) return null
  const bpc = data.barrels_per_contract
  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">What drives the estimate</h4>
        <label className="text-[11px] text-muted">Week{' '}
          <select value={index} onChange={e => setIndex(Number(e.target.value))} className="rounded border border-edge bg-panel px-1 py-0.5 text-foreground">
            {data.drivers.map((x, i) => <option key={x.date} value={i}>{x.date}{x.reported ? '' : ' (unpublished)'}</option>)}
          </select>
        </label>
      </div>
      <p className="text-[11px] text-muted">
        Estimate {formatQty(d.estimate, unit, true, bpc)} = training-window average {formatQty(d.intercept, unit, true, bpc)} + the contributions
        below (standardized ridge coefficient × standardized feature value, penalty λ = {d.lam}). Positive bars add estimated buying, negative bars selling.
      </p>
      <ul className="space-y-1">
        {driverBars(d.groups).map(g => (
          <li key={g.group}>
            <button
              onClick={() => setOpen(open === g.group ? null : g.group)}
              className="grid w-full grid-cols-[7rem_1fr_5.5rem] items-center gap-2 text-left text-[11px] sm:grid-cols-[10rem_1fr_6.5rem]"
            >
              <span className="truncate text-subtle">{g.label}</span>
              <span className="relative h-3 rounded bg-hover/60" aria-hidden>
                <span className="absolute top-0 h-3 rounded" style={{
                  left: g.contribution >= 0 ? '50%' : `${50 - g.width * 50}%`, width: `${g.width * 50}%`,
                  background: RESIDUAL_COLOR
                }} />
                <span className="absolute left-1/2 top-0 h-3 w-px bg-line" />
              </span>
              <span className="text-right font-mono text-foreground">{formatQty(g.contribution, unit, true, bpc)}</span>
            </button>
            {open === g.group ? (
              <table className="mt-1 text-[10px] text-muted sm:ml-[10.5rem]">
                <thead>
                  <tr>
                    <th className="pr-3 text-left font-normal">feature</th>
                    <th className="pr-3 text-right font-normal">value</th>
                    <th className="pr-3 text-right font-normal">std. coef</th>
                    <th className="text-right font-normal">contribution</th>
                  </tr>
                </thead>
                <tbody>{g.features.map(f => (
                  <tr key={f.feature}>
                    <td className="pr-3">
                      {f.label}
                    </td>
                    <td className="pr-3 text-right font-mono">
                      {num(
                        f.value,
                        f.feature === 'last_change' ? 0 : 2
                      )}
                    </td>
                    <td className="pr-3 text-right font-mono">{formatQty(f.standardized_coefficient, unit, true, bpc)}</td>
                    <td className="text-right font-mono">{formatQty(f.contribution, unit, true, bpc)}</td>
                  </tr>
                ))}</tbody>
              </table>
            ) : null}
          </li>
        ))}
      </ul>
      <p className="text-[10px] text-muted">Bars right of the centre line add to the estimate, bars left of it subtract; the value on the right is the contribution. Click a row for its features.</p>
    </section>
  )
}

/** CL futures feed status (price_feed): degraded estimates are withheld by the API and flagged here, never shown as fresh. */
function FeedBanner({ data }: { data: PositioningModel }) {
  const f = data.price_feed
  if (f?.status === 'ok') return null
  return (
    <div role="alert" className="rounded-lg border border-rose-400/50 bg-rose-500/10 px-3 py-2 text-[11px] leading-4 text-rose-200">
      <b>Degraded: CL futures price feed.</b>
      {f ? f.reasons.map(r => <span key={r} className="mt-1 block">{r}</span>)
        : <span className="mt-1 block">The server did not report the CL feed status; treat the newest estimate as unverified.</span>}
    </div>
  )
}

function Momentum({ data, unit }: { data: PositioningModel; unit: Unit }) {
  const l = data.latest
  const bpc = data.barrels_per_contract
  return (
    <section className="grid gap-4 lg:grid-cols-2">
      <div className="min-w-0">
        <h4 className="mb-1 text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Momentum signals at {formatDate(l.price_session)}</h4>
        <div className="overflow-x-auto">
          <table className="w-full text-[11px]">
            <thead className="text-muted"><tr>
              <th className="py-1 text-left font-normal">Lookback</th>
              <th className="text-right font-normal">Return</th>
              <th className="text-right font-normal">Vol-normalized</th>
              <th className="text-right font-normal">Direction</th>
              <th
                className="text-right font-normal"
                title="CL move to the next weekly observation (5 sessions) at which this lookback's sign changes"
              >Sign-change move</th>
            </tr></thead>
            <tbody className="font-mono text-foreground">{l.momentum.map(m => (
              <tr key={m.horizon} className="border-t border-edge/60">
                <td className="py-1 font-sans text-subtle">{m.horizon} sessions</td>
                <td className="text-right">{pctMove(m.return_pct)}</td>
                <td className="text-right">{num(m.z)} <span className="text-muted">(prev {num(m.z_prev)})</span></td>
                <td className="text-right font-sans">
                  {directionWord(m.direction)}
                  {m.direction_prev != null && m.direction_prev !== m.direction ? <span className="ml-1 text-amber">turned</span> : null}
                </td>
                <td className="text-right">{m.horizon === 5 ? <span className="font-sans text-muted">any move</span> : pctMove(m.sign_change_move_pct)}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
        <p className="mt-1 text-[10px] leading-4 text-muted">
          Trend direction {num(l.direction)} (mean sign over lookbacks, −1 to +1), strength {num(l.strength)} (mean |vol-normalized momentum|),
          realized vol {num(l.vol_pct, 1)}% annualized ({data.config.vol_window} sessions). The sign-change move is the CL change by the next position date
          that would reverse a lookback's sign. It follows from this model's own lookback definitions and is <b>not</b> a CTA trigger level.
        </p>
      </div>
      <div className="min-w-0">
        <h4 className="mb-1 text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Price scenarios to the next position date</h4>
        <table className="w-full text-[11px]">
          <thead className="text-muted">
            <tr>
              <th className="py-1 text-left font-normal">CL move</th>
              <th className="text-right font-normal">Model-implied change</th>
              <th className="text-right font-normal">Lookbacks reversing</th>
            </tr>
          </thead>
          <tbody className="font-mono text-foreground">
            {l.withheld ? <tr className="border-t border-edge/60">
              <td
                colSpan={3}
                className="py-1 font-sans text-rose-300"
              >Withheld: the CL futures feed is degraded, so scenarios would rest on spot prices.</td>
            </tr> : l.scenarios.map(s => (
            <tr key={s.weekly_sd} className="border-t border-edge/60">
              <td className="py-1">{s.weekly_sd > 0 ? '+' : s.weekly_sd < 0 ? '−' : ''}{Math.abs(s.weekly_sd)} sd <span className="text-muted">({pctMove(s.move_pct)})</span></td>
              <td className="text-right">{formatQty(s.estimated_change, unit, true, bpc)}</td>
              <td className="text-right font-sans text-muted">{s.flipped.length ? s.flipped.join(', ') : '—'}</td>
            </tr>
          ))}
          </tbody>
        </table>
        <p className="mt-1 text-[10px] leading-4 text-muted">
          These are sensitivities of the current model to a hypothetical move spread evenly over 5 sessions (weekly sd {num(
            l.weekly_sd_pct,
            1
          )}%, volatility held,
          this week's estimate standing in for its unpublished report). They show where systematic buying or selling pressure could build if momentum changes
          direction. They are not price forecasts and not expected trades.
        </p>
      </div>
    </section>
  )
}

function Evaluation({ data, unit }: { data: PositioningModel; unit: Unit }) {
  const e = data.evaluation
  const bpc = data.barrels_per_contract
  return (
    <section className="space-y-2">
      <h4 className="text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Reconstructed walk-forward results · {e.weeks} weeks, {formatDate(e.start)} – {formatDate(e.end)}</h4>
      <p className="text-[11px] text-muted">{data.history_note}</p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[46rem] text-[11px]">
          <thead className="text-muted"><tr>
            <th className="py-1 text-left font-normal">Model</th>
            <th className="text-right font-normal">RMSE</th>
            <th className="text-right font-normal">MAE</th>
            <th
              className="text-right font-normal"
              title="1 − SSE / SSE of unchanged positions"
            >Skill vs unchanged</th>
            <th className="text-right font-normal">Direction hit rate</th>
            <th className="text-right font-normal">Correlation</th>
            <th
              className="text-right font-normal"
              title="Diebold-Mariano test on squared errors, Newey-West variance"
            >vs primary (DM)</th>
          </tr></thead>
          <tbody className="font-mono text-foreground">{rankedModels(data).map(m => (
            <tr key={m.id} className={`border-t border-edge/60 ${m.primary ? 'bg-hover/40' : ''}`}>
              <td className="py-1 font-sans text-subtle">
                {m.label}
                {m.baseline ? <span className="ml-1 text-muted">· baseline</span> : null}
                {m.primary ? <span className="ml-1 text-accent-text">· fixed primary</span> : null}
              </td>
              <td className="text-right">{formatQty(m.rmse, unit, false, bpc)}</td>
              <td className="text-right">{formatQty(m.mae, unit, false, bpc)}</td>
              <td className="text-right">{pct(m.r2_vs_unchanged)}</td>
              <td className="text-right">{m.id === 'zero' ? '—' : pct(m.directional_accuracy)}</td>
              <td className="text-right">{num(m.correlation)}</td>
              <td className="text-right font-sans text-muted">{dmText(data, m.id)}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      <ul className="list-disc space-y-0.5 pl-4 text-[11px] text-muted">
        <li>Band calibration: {Object.values(e.coverage).map(c => `${pct(c.nominal)} band held ${pct(c.observed, 1)} of ${c.n} weeks`).join(' · ')}.</li>
        <li>Multi-week tracking: {e.multiweek.map(m => `${m.weeks}-week sums skill ${pct(m.r2_vs_unchanged)}, direction ${pct(m.directional_accuracy)} (${m.n} blocks)`).join(' · ')}.</li>
      </ul>
    </section>
  )
}

function Regimes({ data }: { data: PositioningModel }) {
  const rows = data.regimes.rows
  const cuts = data.regimes.vol_cuts_annualized_pct
  return (
    <section className="space-y-1">
      <h4 className="text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Regime sensitivity (out-of-sample skill vs unchanged positions)</h4>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[40rem] text-[11px]">
          <thead className="text-muted"><tr>
            <th className="py-1 text-left font-normal">Regime</th>
            <th className="text-right font-normal">Weeks</th>
            <th className="text-right font-normal">Ridge</th>
            <th className="text-right font-normal">Linear momentum</th>
            <th className="text-right font-normal">Weekly return only</th>
            <th className="text-right font-normal">Ridge direction</th>
          </tr></thead>
          <tbody className="font-mono text-foreground">{rows.map(r => (
            <tr key={`${r.group}-${r.bucket}`} className="border-t border-edge/60">
              <td className="py-1 font-sans text-subtle">{r.bucket}</td><td className="text-right">{r.n}</td>
              <td className="text-right">{pct(r.ridge.r2_vs_unchanged)}</td><td className="text-right">{pct(r.linear_momentum.r2_vs_unchanged)}</td>
              <td className="text-right">{pct(r.linear_weekly.r2_vs_unchanged)}</td><td className="text-right">{pct(r.ridge.directional_accuracy)}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      <p className="text-[10px] text-muted">Volatility terciles of the evaluation sample: low ≤ {num(
        cuts.vol_low_max,
        1
      )}%, high &gt; {num(
        cuts.vol_high_min,
        1
      )}% annualized (a descriptive split, not a model input).</p>
    </section>
  )
}

function Stability({ data, unit }: { data: PositioningModel; unit: Unit }) {
  const s = data.stability
  const label = (id: string) => data.features.find(f => f.id === id)?.label ?? id
  const bpc = data.barrels_per_contract
  return (
    <section className="grid gap-4 lg:grid-cols-2">
      <div className="min-w-0 space-y-1">
        <h4 className="text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Coefficient stability · {s.refits} weekly refits</h4>
        <div className="overflow-x-auto">
          <table className="w-full text-[11px]">
            <thead className="text-muted">
              <tr>
                <th className="py-1 text-left font-normal">Feature</th>
                <th className="text-right font-normal">Latest</th>
                <th className="text-right font-normal">10th–90th pct</th>
                <th
                  className="text-right font-normal"
                  title="Share of refits with the latest coefficient's sign: all / last 5 years"
                >Same sign</th>
              </tr>
            </thead>
            <tbody className="font-mono text-foreground">{s.features.map(f => (
              <tr key={f.feature} className="border-t border-edge/60">
                <td className="py-1 font-sans text-subtle">{label(f.feature)}</td>
                <td className="text-right">{formatQty(f.latest, unit, true, bpc)}</td>
                <td className="text-right text-muted">{formatQty(f.p10, unit, true, bpc)} … {formatQty(f.p90, unit, true, bpc)}</td>
                <td className={`text-right ${f.same_sign_as_latest != null && f.same_sign_as_latest < 0.7 ? 'text-amber' : ''}`}>{pct(f.same_sign_as_latest)} / {pct(f.same_sign_recent)}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
        <p className="text-[10px] text-muted">Standardized coefficients (change per 1 sd of the feature). Amber: sign agrees in fewer than 70% of refits, so read
          that driver as unstable. Penalties chosen: {Object.entries(s.lambda_counts).map(([k, v]) => `λ ${k} × ${v}`).join(', ')}.</p>
      </div>
      <div className="min-w-0 space-y-1">
        <h4 className="text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Rolling 52-week skill vs unchanged positions</h4>
        <div className="h-56">
          <RowsChart
            rows={s.rolling_r2}
            height={'100%'}
            x={{ kind: 'category', value: 'date', tick: d => String(d).slice(0, 4) }}
            formatAxis={{ left: v => `${Math.round(v * 100)}%` }}
            domain={{ left: [-1, 1] }}
            legend={true}
            references={[{ value: 0, color: 'rgb(var(--color-edge))', label: '' }]}
            series={[
              { id: 'ridge', value: 'ridge', label: 'Ridge (primary)', color: ESTIMATE_COLOR, width: 2 },
              { id: 'linear_momentum', value: 'linear_momentum', label: 'Linear momentum', color: ACTUAL_COLOR, width: 1.5 },
              {
                id: 'linear_weekly',
                value: 'linear_weekly',
                label: 'Weekly return only',
                color: RESIDUAL_COLOR,
                width: 1.5,
                dash: parseChartDash('4 3'),
              },
            ]}
            tooltip={(row, label, entries) => (
              <ChartRowTooltip
                row={row}
                label={label}
                entries={entries}
                format={v => (typeof v === 'number' ? `${(v * 100).toFixed(0)}%` : String(v))}
                formatLabel={l => `52 weeks to ${l}`}
              />
            )}
          />
        </div>
        <p className="text-[10px] text-muted">Values below −100% are clipped. Each point scores the 52 out-of-sample weeks ending on that date.</p>
      </div>
    </section>
  )
}

function Events({ data, unit }: { data: PositioningModel; unit: Unit }) {
  const bpc = data.barrels_per_contract
  return (
    <section className="space-y-1">
      <h4 className="text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Weeks when momentum changed direction (out of sample)</h4>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[44rem] text-[11px]">
          <thead className="text-muted">
            <tr>
              <th className="py-1 text-left font-normal">Signal turned</th>
              <th className="text-right font-normal">Weeks</th>
              <th className="text-right font-normal">Mean actual change</th>
            <th className="text-right font-normal">Mean estimated</th>
              <th className="text-right font-normal">Actual in flip direction</th>
              <th className="text-right font-normal">Other weeks, mean actual</th>
              <th className="text-right font-normal">Last</th>
            </tr>
          </thead>
          <tbody className="font-mono text-foreground">{data.events.map(e => (
            <tr key={`${e.signal}-${e.direction}`} className="border-t border-edge/60">
              <td className="py-1 font-sans text-subtle">{e.signal === 'composite' ? 'Composite trend direction' : `${e.signal}-session momentum`} {e.direction}</td>
              <td className="text-right">{e.n}</td>
              <td className="text-right">
                {formatQty(
                  e.mean_actual,
                  unit,
                  true,
                  bpc
                )}
              </td>
              <td className="text-right">
                {formatQty(
                  e.mean_estimated,
                  unit,
                  true,
                  bpc
                )}
              </td>
              <td className="text-right">
                {pct(e.share_actual_with_flip)}
              </td>
              <td className="text-right">
                {formatQty(
                  e.mean_actual_other_weeks,
                  unit,
                  true,
                  bpc
                )}
              </td>
              <td className="text-right text-muted">{e.last ?? '—'}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      <p className="text-[10px] text-muted">Descriptive: the flips are defined by this model's lookbacks, and the change is measured in the same week the sign
        turned. A flip usually comes with a large price move, so the two are not independent evidence of CTA rules.</p>
    </section>
  )
}

function Methodology({ data }: { data: PositioningModel }) {
  const c = data.config
  const p = data.inputs.prices
  const r = data.reproduction
  const ll = data.lead_lag
  return (
    <details className="text-[11px] leading-4 text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">Data, publication lag, model and reproduction check</summary>
      <div className="mt-2 space-y-1.5">
        <p><b className="text-subtle">Positions:</b> {data.market}, {data.inputs.cot.reports} weekly reports {formatDate(data.inputs.cot.first)} – {formatDate(data.inputs.cot.last)}. Net = long − short, contracts of {data.barrels_per_contract.toLocaleString()} bbl (1,000 contracts = 1 mb). Weekly change only between reports at most 8 days apart.</p>
        <p><b className="text-subtle">Publication lag:</b> Weekly estimates use prices through the position date and reports available by then, with allowances for holiday delays and shutdowns. Report values are the current stored vintage.</p>
        <p><b className="text-subtle">Prices:</b> roll-adjusted CL front-contract daily returns (roll 5 sessions before last trade, same-contract returns only): EIA archival contracts to {p.cl_eia.last} and IBKR bars {p.cl_ibkr.first ?? '—'} – {p.cl_ibkr.last ?? '—'}. EIA Cushing spot returns fill only the sessions neither basis covers: {p.spot.gap_sessions} between the two CL bases and {p.spot.tail_sessions} after the last CL bar.</p>
        <p><b className="text-subtle">Features ({data.features.length}):</b> vol-normalized momentum r<sub>n</sub> / (σ<sub>
          {c.vol_window}
        </sub>·√n) for n = {c.horizons.join(', ')} sessions, this week and the previous week (so the model sees each signal's change), the change in trend direction, the {c.vol_short}-session volatility change × the side of the published position, the published net % of open interest as a z-score over {c.state_window} reports, and the last published weekly change. No signal is capped or thresholded.</p>
        <p><b className="text-subtle">Fixed primary model:</b> ridge regression on standardized features, refitted every week on the last {c.train_weeks} published weeks (at least {c.min_train_weeks}); λ chosen from {c.lambdas.join(', ')} by fitting on the window minus its last {c.inner_validation_weeks} weeks and scoring those. Bands: empirical 80% / 95% quantiles of ridge's last {c.band_residuals} out-of-sample errors observed by that date. Unpublished weeks chain from the last published net, with bands widened by √weeks.</p>
        <p><b className="text-subtle">Reproduction check:</b> correlation of weekly price changes and managed-money changes, {r.n} weeks {formatDate(r.start)} – {formatDate(r.end)}: {num(r.cl_log_return)} with CL log returns, {num(r.spot_usd_change)} with spot USD changes{r.reference && <>, against {r.reference.value} reported by {r.reference.source}</>}. By period: {r.periods.map(x => `${x.period} ${num(x.correlation)}`).join(', ')}. {r.note}</p>
        <p><b className="text-subtle">Lead-lag:</b> same week {num(ll.contemporaneous.correlation)}; position change → next week's return {num(ll.position_change_then_next_return.correlation)}; return → next week's position change {num(ll.return_then_next_position_change.correlation)}. The relationship is contemporaneous. Estimated flows are not a signal for future prices.</p>
      </div>
    </details>
  )
}

function Body({ data }: { data: PositioningModel }) {
  const [unit, setUnit] = useState<Unit>('contracts')
  const [win, setWin] = useState<WindowId>('3y')
  const series = useMemo(() => decodeSeries(data.series), [data])
  const bpc = data.barrels_per_contract
  const change = windowRows(changeRows(series, unit, bpc), win)
  const level = windowRows(levelRows(series, unit, bpc), win)
  const now = nowcastLabel(data, unit)
  const lastPublished = [...series].reverse().find(r => r.reported && r.change != null && r.estimate != null)
  const primary = data.evaluation.models.find(m => m.id === data.primary)!
  return (
    <div className="space-y-4 px-4 py-3">
      <FeedBanner data={data} />
      <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] leading-4 text-amber">
        Model estimates, not confirmed trades. CFTC managed money is an imperfect proxy for CTAs, and the estimate
        describes how positions moved with prices, not where prices go next.
        {data.warnings.map(w => <span key={w} className="mt-1 block">{w}</span>)}
      </div>
      <p className="text-[11px] text-muted">
        Ridge is the fixed primary model for estimates, bands and skill. Boosted stumps are an exploratory comparison.
        {' '}{data.history_note}
      </p>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-foreground">Estimated vs actual managed-money positioning, NYMEX WTI</h3>
        <div className="flex flex-wrap gap-2">
          <CompactSegmented variant="radio" label="Unit" value={unit} onChange={setUnit} options={[{ value: 'contracts', label: 'Contracts' }, { value: 'mb', label: 'Million bbl' }]} />
          <CompactSegmented variant="radio" label="Window" value={win} onChange={setWin} options={WINDOWS.map(w => ({ value: w.id, label: w.label }))} />
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-5">
        {now?.withheld ? <>
          <Stat label={`Estimated, week to ${formatDate(now.nowcast.date)}`} value="Withheld" note="CL futures feed degraded · spot-based estimate not shown" />
          <Stat
            label="CFTC release (expected)"
            value={formatDate(now.nowcast.expected_release)}
            note={`prices through ${formatDate(now.nowcast.price_session)}`}
          />
        </> : now ? <>
          <Stat
            tone="estimate"
            label={`Estimated, week to ${formatDate(now.nowcast.date)}`}
            value={formatQty(now.estimate, unit, true, bpc)}
            note={now.nowcast.band80 ? `80% ${formatQty(
              now.estimate + now.nowcast.band80[0],
              unit,
              true,
              bpc
            )} to ${formatQty(
              now.estimate + now.nowcast.band80[1],
              unit,
              true,
              bpc
            )} · not yet published` : 'not yet published'}
          />
          <Stat tone="estimate" label="Estimated net position" value={formatQty(now.nowcast.est_net, unit, false, bpc)}
            note={`${formatDate(now.nowcast.anchor)} published net + ${now.nowcast.est_steps} estimated week${now.nowcast.est_steps === 1 ? '' : 's'}`} />
          <Stat
            label="CFTC release (expected)"
            value={formatDate(now.nowcast.expected_release)}
            note={`prices through ${formatDate(now.nowcast.price_session)}${now.nowcast.spot_sessions ? ` · ${now.nowcast.spot_sessions} spot-based sessions` : ''}`}
          />
        </> : <Stat
          label="Unpublished week"
          value="—"
          note={data.price_feed?.status === 'degraded' ? 'CL futures feed degraded: no estimate' : 'prices do not reach the next position date yet'}
        />}
        {lastPublished ? <Stat
          tone="actual"
          label={`Last published, week to ${formatDate(lastPublished.date)}`}
          value={formatQty(
            lastPublished.change,
            unit,
            true,
            bpc
          )}
          note={`estimated ${formatQty(lastPublished.estimate, unit, true, bpc)} · residual ${formatQty(lastPublished.residual, unit, true, bpc)}`}
        /> : null}
        <Stat
          label="Ridge skill · reconstructed history"
          value={pct(primary.r2_vs_unchanged)}
          note={`vs unchanged positions · direction ${pct(primary.directional_accuracy)} · RMSE ${formatQty(
            primary.rmse,
            unit,
            false,
            bpc
          )}`}
        />
      </div>
      <div>
        <h4 className="mb-1 text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Weekly change: actual vs estimated</h4>
        <ChangeChart rows={change} unit={unit} />
      </div>
      <div>
        <h4 className="mb-1 text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Model residuals</h4>
        <ResidualChart rows={change} unit={unit} />
      </div>
      <div>
        <h4 className="mb-1 text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">Net position: actual vs estimated</h4>
        <LevelChart rows={level} unit={unit} />
        <p className="text-[10px] text-muted">Each estimated point is the previous published net plus that week's estimated change, so it can never drift from the
          reports. Long-run net length in barrels and USD, with ICE Brent and WTI, is in Speculative Oil Positioning; long and short legs are on <a
          className="text-accent-text hover:underline"
          href="/cot/wti"
        >/cot/wti</a>.</p>
      </div>
      <Drivers data={data} unit={unit} />
      <Momentum data={data} unit={unit} />
      <Evaluation data={data} unit={unit} />
      <Regimes data={data} />
      <Stability data={data} unit={unit} />
      <Events data={data} unit={unit} />
      <ul className="list-disc space-y-0.5 pl-4 text-[11px] text-muted">{data.caveats.map(c => <li key={c}>{c}</li>)}</ul>
      <Methodology data={data} />
      <p className="text-[10px] text-muted">Computed {formatDate(data.generated_at.slice(
        0,
        10
      ))} · model v{data.model_version} · {groupLabel('position')} uses only reports published by each estimate's date.</p>
    </div>
  )
}

/** Collapsed by default; the first open loads the endpoint and later toggles keep the result. */
export function PositioningModelPanel() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? api.positioningModel(signal) : Promise.resolve(null), [requested])
  return (
    <details id="positioning-model" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>Managed Money Momentum Model</h2>
        <span className="text-[11px] text-muted">Estimated weekly CFTC managed-money changes from CL momentum, walk-forward tested against simple baselines</span>
      </summary>
      <DataFreshness sources={['cftc_cot', 'pricing']} className="px-4 pt-2" />
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Running the walk-forward momentum model (first run after new data takes a few seconds)…" /> : <Body data={result.data} />}
      </div>
    </details>
  )
}
