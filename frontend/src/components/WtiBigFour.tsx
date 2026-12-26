import { useState } from 'react'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { ScatterRowsChart } from '@savytskyi/charts/views/ScatterRowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import {
  bn, CURVE_COLOR, curveSegments, DEFAULT_VARIANT, domains, DOT_COLOR, IMPLIED_LABEL, LATEST_COLOR, nonPositiveNote, otherVariantSign, pct, percentileText, rangeNote,
  residualAxis, residualSeries, scatterPoints, ticks, usd, type ResidualPoint, type ScatterPoint
} from '../lib/wtiBigFour'
import { ErrorState, LoadingState } from './LoadingState'
import type { WtiBigFour, WtiBigFourVariant } from '../../shared/types/inventoryIntel'
import { DataFreshness } from './DataFreshness'

// WTI Spot Price vs. Selected U.S. Petroleum Stocks on Market Pulse: monthly scatter from stored EIA
// RWTC spot and the Big Four weekly stocks of the US inventory detail. Collapsed and loaded only when opened
// (/api/inventory-intel/wti_big_four).


function PointTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: ScatterPoint & { latest?: boolean } }> }) {
  const p = active ? payload?.find(x => x.payload?.week_ending)?.payload : null
  if (!p) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{p.latest ? 'Latest matched observation' : p.month}</p>
      <p>WTI spot {formatDate(p.price_date)}: <b className="font-mono">{usd(p.price)}</b></p>
      <p>Selected petroleum stocks, week ending {formatDate(p.week_ending)}: <b className="font-mono">{bn(p.stocks)} bn bbl</b></p>
      <p className="text-muted">released {p.released_at ? formatDate(p.released_at.slice(0, 10)) : '—'} · week ended {p.lag_days} days before the price</p>
      {p.latest ? <p>{IMPLIED_LABEL} <span className="font-mono">{usd(p.model)}</span> · residual <span className="font-mono">{usd(p.residual, true)}</span></p>
        : p.rt_model != null ? <p>Implied by the fit on earlier months <span className="font-mono">
          {usd(p.rt_model)}
        </span> · residual <span className="font-mono">{usd(
          p.rt_residual,
          true
        )} ({pct(p.rt_residual_pct)})</span></p>
        : <p className="text-muted">No real-time implied price: fewer prior months than the minimum window.</p>}
      {p.latest ? null : <p className="text-muted">Full-sample curve here <span className="font-mono">
        {usd(p.model)}
      </span> (in-sample: fitted with later months too)</p>}
      {p.outlier ? <p className="text-amber">Flagged residual outlier (kept in the fit)</p> : null}
    </div>
  )
}

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="min-w-0">
      <p className="text-[10px] uppercase tracking-[0.12em] text-muted">{label}</p>
      <p className="font-mono text-sm text-foreground">{value}</p>
      {note ? <p className="text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

type PlotRow = { stocks: number; price: number } | (ScatterPoint & { latest?: boolean })

function Scatterplot({ variant }: { variant: WtiBigFourVariant }) {
  const points = scatterPoints(variant)
  const { x, y } = domains(variant)
  const latest = variant.latest ? [{ ...variant.latest, latest: true, outlier: false }] : []
  const curve = curveSegments(variant)
  return (
    <div className="h-96">
      <ScatterRowsChart<PlotRow>
        title="WTI spot price by petroleum stocks"
        height={384}
        legend={false}
        x={{
          value: 'stocks',
          label: `Selected petroleum stocks ${variant.includes_spr ? 'incl.' : 'excl.'} SPR (billion barrels)`,
          min: x[0],
          max: x[1],
          format: value => value.toFixed(1),
          ticks: ticks(x, 0.1),
        }}
        y={{ value: 'price', label: 'WTI spot ($/bbl)', min: y[0], max: y[1], format: value => `$${value}`, ticks: ticks(y, 20) }}
        series={[
          { label: 'Fitted curve', rows: curve.fitted, color: CURVE_COLOR, path: { width: 2, monotone: true }, pathOnly: true },
          ...curve.extrapolated.map(rows => ({
            label: 'Extrapolated',
            rows,
            color: CURVE_COLOR,
            path: { width: 1.5, dash: [4, 3], monotone: true, opacity: 0.7 },
            pathOnly: true,
          })),
          {
            label: 'Monthly',
            rows: points,
            color: DOT_COLOR,
            opacity: 0.55,
            appearance: (row: PlotRow) => ({
              radius: 'outlier' in row && row.outlier ? 4.5 : 3.5,
              stroke: 'outlier' in row && row.outlier ? '#f5b942' : 'rgb(var(--color-panel))',
              width: 'outlier' in row && row.outlier ? 1.5 : 1,
            }),
          },
          ...(variant.latest
            ? [
                {
                  label: 'Latest residual',
                  rows: [{ stocks: variant.latest.stocks, price: variant.latest.model }, variant.latest],
                  color: LATEST_COLOR,
                  path: { width: 2, dash: [3, 2] },
                  pathOnly: true,
                },
                {
                  label: 'Implied price',
                  rows: [{ stocks: variant.latest.stocks, price: variant.latest.model }],
                  color: CURVE_COLOR,
                  inspect: false,
                  appearance: () => ({ radius: 5, fill: 'rgb(var(--color-panel))', stroke: CURVE_COLOR, width: 2 }),
                },
              ]
            : []),
          {
            label: 'Latest',
            rows: latest,
            color: LATEST_COLOR,
            appearance: () => ({
              radius: 6.5,
              stroke: '#f8fafc',
              width: 1.5,
              ring: { radius: 11, color: LATEST_COLOR, opacity: 0.4 },
            }),
            annotation: (row: PlotRow) =>
              'residual' in row && row.latest
                ? [
                    `Latest: ${usd(row.price)} at ${bn(row.stocks)} bn bbl`,
                    `Implied ${usd(row.model)} · residual ${usd(row.residual, true)} (${pct((row.residual / row.model) * 100)})`,
                    `spot ${formatDate(row.price_date)} · stocks w/e ${formatDate(row.week_ending)}`,
                  ]
                : undefined,
          },
        ]}
        tooltip={row => ('week_ending' in row ? <PointTooltip active payload={[{ payload: row }]} /> : null)}
      />
    </div>
  )
}

function Summary({ variant }: { variant: WtiBigFourVariant }) {
  const l = variant.latest
  const rank = percentileText(variant)
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
      <Stat label="WTI spot (latest)" value={usd(l?.price)} note={l ? `EIA RWTC, ${formatDate(l.price_date)}` : 'no matched observation'} />
      <Stat label={`Stocks ${variant.includes_spr ? 'incl.' : 'excl.'} SPR`} value={l ? `${bn(l.stocks)} bn bbl` : '—'}
        note={l ? `w/e ${formatDate(l.week_ending)}, published by the price date` : undefined} />
      <Stat label={IMPLIED_LABEL} value={usd(l?.model)} note={l ? `fitted curve at ${bn(l.stocks)} bn bbl` : undefined} />
      <Stat label="Residual" value={l ? `${usd(l.residual, true)}/bbl` : '—'} note="actual − implied" />
      <Stat label="Residual %" value={pct(l?.residual_pct)} note="of the implied price" />
      <Stat label="Residual percentile" value={rank.value} note={rank.note} />
    </div>
  )
}

function ModelFacts({ variant }: { variant: WtiBigFourVariant }) {
  const m = variant.model!
  const l = variant.latest
  return (
    <p className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
      <span>R² <b className="font-mono text-subtle">{m.r2 == null ? '—' : m.r2.toFixed(2)}</b> (log fit {m.r2_log?.toFixed(2) ?? '—'})</span>
      <span><b className="font-mono text-subtle">{m.n}</b> months, {variant.start} – {variant.end}</span>
      <span>Slope <b className="font-mono text-subtle">{pct(m.pct_per_100mb)}</b> price per +100 mb</span>
      <span>Sample range {bn(m.x_min)}–{bn(m.x_max)} bn bbl{l ? ` (latest ${l.in_sample_range ? 'inside' : 'outside'})` : ''}</span>
    </p>
  )
}

function ResidualTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: ResidualPoint }> }) {
  const p = active ? payload?.[0]?.payload : null
  if (!p) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{p.latest ? `Latest (${formatDate(p.price_date)})` : formatDate(`${p.month}-01`, true)}</p>
      <p>Residual <b className="font-mono">{pct(p.pct)}</b> · spot {usd(p.price)} vs implied {usd(p.model)}</p>
      <p className="text-muted">{p.latest ? 'curve fitted on every completed month' : 'curve fitted on earlier months only'}</p>
    </div>
  )
}

/** Real-time residual % by month: shows how long gaps from the curve have lasted, not that they close. */
function ResidualChart({ variant }: { variant: WtiBigFourVariant }) {
  const points = residualSeries(variant)
  if (!points.length) return null
  const { domain, step } = residualAxis(points)
  const latest = points.find(p => p.latest)
  const years = points.filter(p => p.month.endsWith('-01')).map(p => p.month)
  return (
    <div className="space-y-1">
      <h4 className="text-[11px] font-semibold text-foreground">Residual over time: spot vs {IMPLIED_LABEL.toLowerCase()}, real time (%)</h4>
      <div className="h-44">
        <RowsChart
          rows={points}
          height="100%"
          legend={false}
          x={{ kind: 'category', value: 'month', ticks: years, tick: value => value.slice(0, 4) }}
          fixedAxis={{ left: domain }}
          yTicks={{ left: ticks(domain, step) }}
          formatAxis={{ left: value => `${value > 0 ? '+' : ''}${value}%` }}
          references={[{ value: 0, label: '', color: '#64748b' }]}
          points={
            latest
              ? [
                  {
                    at: latest.month,
                    value: latest.pct,
                    label: `Latest ${pct(latest.pct)}`,
                    radius: 5.5,
                    fill: LATEST_COLOR,
                    stroke: '#f8fafc',
                    width: 1.5,
                  },
                ]
              : []
          }
          series={[{ id: 'pct', value: 'pct', label: 'Residual', color: DOT_COLOR }]}
          tooltip={row => <ResidualTooltip active payload={[{ payload: row }]} />}
        />
      </div>
      <p className="text-[11px] leading-4 text-muted">
        Each month compares that month-end spot price with the curve fitted only on months before it ({variant.realtime?.n ?? 0} months from {variant.realtime?.start ?? '—'};
        the first {variant.realtime?.min_months ?? '—'} months only train the fit). Long runs on one side of zero mean the gap persists from month to month; this chart
        does not show that it closes, or when.
      </p>
    </div>
  )
}

function Body({ data }: { data: WtiBigFour }) {
  const [id, setId] = useState(DEFAULT_VARIANT)
  const variant = data.variants.find(v => v.id === id) ?? data.variants[0]
  const m = variant.model
  const l = variant.latest
  return (
    <div className="space-y-3 px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-foreground">WTI Spot Price vs. Selected U.S. Petroleum Stocks ({data.start_month.slice(
          0,
          4
        )}–Present)</h3>
        <DataFreshness sources={[
          'eia_weekly',
          'pricing'
        ]} />
        <div role="radiogroup" aria-label="Strategic Petroleum Reserve inclusion" className="flex rounded-md border border-edge p-0.5 text-[11px]">
          {data.variants.map(v => (
            <button key={v.id} role="radio" aria-checked={v.id === variant.id} onClick={() => setId(v.id)}
              className={`rounded px-2 py-1 ${v.id === variant.id ? 'bg-edge text-foreground' : 'text-muted hover:text-foreground'}`}>
              {v.includes_spr ? 'Including SPR' : 'Excluding SPR'}
            </button>
          ))}
        </div>
      </div>
      {!variant.available || !m ? <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">Unavailable: {variant.reason}</div> : <>
        <Scatterplot variant={variant} />
        <ul className="flex flex-wrap gap-x-4 text-[11px] text-muted">
          <li><span
            className="mr-1 inline-block h-2.5 w-2.5 rounded-full align-middle opacity-60"
            style={{ background: DOT_COLOR }}
          />Historical month-ends ({m.n}, in the fit)</li>
          <li><svg
            width="16"
            height="6"
            aria-hidden
            className="mr-1 inline-block align-middle"
          >
            <line
              x1="0"
              y1="3"
              x2="16"
              y2="3"
              stroke={CURVE_COLOR}
              strokeWidth={2}
            />
          </svg>
            {IMPLIED_LABEL}: e<sup>{m.a.toFixed(2)}</sup> × e<sup>{m.b.toFixed(2)} × stocks</sup></li>
          {curveSegments(variant).extrapolated.length ? <li><span
            className="mr-1 inline-block w-4 border-t-2 border-dashed align-middle"
            style={{ borderColor: CURVE_COLOR }}
          />Curve extrapolated beyond the fitted range</li> : null}
          <li><span
            className="mr-1 inline-block h-3 w-3 rounded-full border border-foreground align-middle"
            style={{ background: LATEST_COLOR }}
          />Latest (not in the fit)</li>
          {l ? <li><svg
            width="16"
            height="10"
            aria-hidden
            className="mr-1 inline-block align-middle"
          >
            <line
              x1="8"
              y1="0"
              x2="8"
              y2="10"
              stroke={LATEST_COLOR}
              strokeWidth={2}
              strokeDasharray="3 2"
            />
          </svg>Residual to the implied price (hollow dot)</li> : null}
          {m.outliers.length ? <li><span
            className="mr-1 inline-block h-2.5 w-2.5 rounded-full border border-amber align-middle"
            style={{ background: DOT_COLOR }}
          />Flagged residual |z| &gt; {data.outlier_z}: {m.outliers.map(o => o.month).join(', ')}</li> : null}
        </ul>
        <Summary variant={variant} />
        <ModelFacts variant={variant} />
        <p className="text-[11px] text-muted">
          <span className="mr-1 rounded border border-amber/50 px-1 py-px text-[10px] font-semibold uppercase tracking-wide text-amber">Descriptive</span>
          The curve describes how WTI and the selected petroleum stocks moved together since {variant.start}. It is not a fair value, a forecast or a trading signal:
          whether the residual predicts later prices has not been tested here. The implied price and the residual change materially with the start
          of the window, with SPR in or out and with the curve form, and the relationship is much weaker in months since 2021 alone.
          {l ? <> The latest stock level is {rangeNote(variant)}.</> : null}
          {otherVariantSign(data, variant) ? <> {otherVariantSign(data, variant)}.</> : null}
          {l?.newer_week ? <> A newer week (w/e {formatDate(l.newer_week.week_ending)}, {bn(l.newer_week.stocks)} bn bbl) was released after the latest priced session and is not paired yet.</> : null}
        </p>
        <ResidualChart variant={variant} />
      </>}
      <Methodology data={data} variant={variant} />
    </div>
  )
}

function Methodology({ data, variant }: { data: WtiBigFour; variant: WtiBigFourVariant }) {
  const m = variant.model
  return (
    <details className="text-[11px] leading-4 text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">Data, alignment and model</summary>
      <div className="mt-2 space-y-1.5">
        <p><b className="text-subtle">Stocks:</b> <span className="font-mono">
          {variant.formula}
        </span> (EIA weekly ending stocks, same week ending, billion barrels){variant.includes_spr ? ', SPR counted once' : ', SPR excluded'}. This uses the selected stocks shown in U.S. Petroleum Inventory Detail. Missing weeks since {data.start_month}: {variant.missing_weeks?.length ? variant.missing_weeks.join(', ') : 'none'}. Release instants: {variant.release_basis?.recorded ?? 0} recorded WPSR times, {variant.release_basis?.rule ?? 0} from the Wednesday 10:30 ET rule.</p>
        <p><b className="text-subtle">Price:</b> <a
          href={data.price.source_url}
          target="_blank"
          rel="noreferrer"
          className="text-accent-text hover:underline"
        >{data.price.label} ({data.price.series_id})</a>, {data.price.unit}, {data.price.start} – {data.price.end} ({data.price.sessions} sessions). This is the physical Cushing spot assessment, not the CL front-month future; listed CL1 history in this
          dashboard is too short for a 2015+ fit.
          {data.price.non_positive.length ? <> Non-positive sessions in the window: {data.price.non_positive.map(p => `${p.date} ${usd(p.price)}`).join(', ')}; {nonPositiveNote(
            data,
            variant
          )}.</> : null}</p>
        <p><b className="text-subtle">Monthly alignment:</b> one point per completed month: the month's last spot session with a value, paired with the newest weekly stock
          observation whose WPSR was released at or before that session's 14:30 ET settlement. A price is never paired
          with stocks published later. The inventory week therefore lags the price date by {variant.lag_days ? `${variant.lag_days.min}–${variant.lag_days.max}` : '—'} days. The latest point is the newest spot session, matched the same way; it is plotted in red and not part of the fit.</p>
        {m ? <p><b className="text-subtle">Model:</b> ln(price) = a + b × stocks, ordinary least squares on {m.n} months (a = {m.a.toFixed(3)}, b = {m.b.toFixed(3)} ± {m.b_se.toFixed(3)} s.e.), i.e. price = e<sup>a</sup>·e<sup>b·stocks</sup>, a downward curve that flattens as stocks rise and never turns back up at the edges (a quadratic can).
          R² {m.r2?.toFixed(3) ?? '—'} on prices ({m.r2_log?.toFixed(3) ?? '—'} on log prices); model values are the curve, the conditional median under log-normal errors, not a mean. Months with a
            non-positive price cannot be logged and are listed{m.excluded.length ? `: ${m.excluded.map(e => `${e.month} ${usd(e.price)}`).join(', ')}` : ' (none)'}. Residual outliers beyond |z| {data.outlier_z} on the log scale are flagged, not removed{m.outliers.length ? `: ${m.outliers.map(o => `${o.month} (z ${o.z.toFixed(1)})`).join(', ')}` : ''}. Each SPR variant is fitted on its own.</p> : null}
        {m ? <p><b className="text-subtle">Look-ahead and the residual:</b> the curve above is fitted on every completed month, so its value at a past month is in-sample (it used later months).
          Historical comparisons therefore use real-time values: from the {data.realtime_min_months + 1}th month on, each month-end is compared with the same model fitted only on the months before it (expanding window){variant.realtime ? `; the slope b ranged ${variant.realtime.b_min.toFixed(2)} to ${variant.realtime.b_max.toFixed(2)} across those refits, so the relationship is not stable` : ''}. The latest point is outside the fit, so its {IMPLIED_LABEL.toLowerCase()} is already real time. Residual = spot − implied ($/bbl); residual % = spot ÷ implied − 1. The percentile is the
          latest residual %'s mid-rank among the real-time monthly residuals. They are strongly autocorrelated, so the
          rank rests on roughly n × (1 − ρ) ÷ (1 + ρ) independent months and is withheld below {data.percentile_min_effective_n}. It is a description of where today's gap sits in history, not a probability of a move.</p> : null}
        <p><b className="text-subtle">What it does not show:</b> correlation between stocks and price over 2015–{(variant.end ?? '').slice(
          0,
          4
        )} is not evidence that stocks drive the price or that a gap from the curve closes. No out-of-sample test of the
          residual as a predictor has been run, so the panel issues no signal.</p>
        <p><b className="text-subtle">Presentation and vintage:</b> history dots are muted blue rather than green, so they stay distinct from the red latest point with red–green colour
          blindness. Values are the current stored EIA vintage, so revised weeks can differ from first-release figures.</p>
      </div>
    </details>
  )
}

/** Collapsed by default; the first open loads the endpoint and later toggles keep the result. */
export function WtiBigFourPanel() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? api.wtiBigFour(signal) : Promise.resolve(null), [requested])
  return (
    <details id="wti-big-four" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>WTI Spot Price vs. Selected U.S. Petroleum Stocks</h2>
        <span className="text-[11px] text-muted">Monthly WTI spot against US crude, gasoline, distillate and jet stocks, with or without the SPR, since 2015</span>
      </summary>
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Matching WTI spot to published U.S. petroleum stocks…" /> : <Body data={result.data} />}
      </div>
    </details>
  )
}
