import { useState } from 'react'
import { numberText } from '../lib/optionsResearch'

type Estimate = {
  n: number
  nonoverlap: number
  first_mean: number | null
  second_mean: number | null
  mean_difference: number | null
  ci95: [number, number] | null
  adjusted_p?: number | null
}
type Phase = { n: number; counts: Record<string, number>; estimates: Record<string, Estimate> }
type Bucket = {
  expiry: 'monthly' | 'weekly'
  horizon: number
  regime: 'all' | 'lower' | 'higher'
  purged: number
  development: Phase
  holdout: Phase
}
type Audit = {
  session: string; run_id: number; cutoff: string; entry: string; last: string
  horizon: number; expiry_family: string; contract: string; expiry: string | null
  series: string | null; oi_day: string | null; observed_legs: number | null; gamma_legs: number | null
  comparison_coverage?: { compared: number; excluded: Record<string, number> }
  iv: number | null; full_window: boolean; window_exclusion: keyof typeof exclusions | null; eligible_metrics: string[]
}
export type ClOptionsResult = {
  study: 'cl_options'
  exposure_comparison_version?: number
  coverage: { runs?: number; completed_runs?: number; completed_sessions?: number; full_sessions?: number; usable_sessions?: number;
    selected_sessions?: number; first?: string; last?: string; status_counts?: Record<string, number> }
  validation_start: string
  minimum_nonoverlap: number
  minimum_training: number
  regime_cutoff: number
  family_size: number
  buckets: Bucket[]
  audits: Audit[]
}

export const clOptionsMetricLabels = {
  wall_touch: 'Gross gamma wall touched',
  wall_touch_distance: 'Wall touched · distance-only sensitivity',
  flip_touch: 'Flip proxy touched',
  flip_close_beyond: 'Flip touched and closed beyond',
  flip_followthrough: 'Closed beyond when all three levels touched',
  move_range_coverage: 'IV band coverage',
  move_rmse_calibration: 'Realized RMS vs implied RMS',
  move_qlike: 'Expected move variance forecast loss',
  gamma: 'Add gamma change',
  vanna: 'Add vanna change',
  charm: 'Add charm change',
  combined: 'Add all exposure changes',
}
const labels = clOptionsMetricLabels
const exclusions = {
  after_study_end: 'After study end',
  delivery_ends_in_window: 'Delivery ends in window',
  unverified_futures_contract_terms: 'Futures terms unavailable at capture',
  unverified_option_contract_terms: 'Option terms unavailable at capture',
  abbreviated_holiday: 'Abbreviated holiday',
  missing_exact_delivery_bars: 'Missing exact-delivery bars',
  unavailable_exact_delivery_bars: 'Exact-delivery bars unavailable by the study cutoff',
}
const keys = Object.keys(labels) as Array<keyof typeof labels>
const field = 'rounded border border-edge bg-panel px-2 py-1.5 text-sm text-foreground'
const cell = 'px-2 py-1.5'
const panel = 'space-y-3 rounded-lg border border-edge bg-panel p-4'

function formatMetric(name: keyof typeof labels, value: number | null, difference = false) {
  if (value == null) return '—'
  if (name.startsWith('flip_') || name.startsWith('wall_touch') || name === 'move_range_coverage') {
    return numberText(value * 100, 1, difference ? ' pp' : '%')
  }
  if (name === 'move_rmse_calibration' && !difference) return numberText(Math.sqrt(value) * 100, 2, '%')
  return name === 'move_qlike' ? numberText(value, 3) : numberText(value * 10_000, 3, ' %²')
}

export function ClOptionsResults({ result }: { result: ClOptionsResult }) {
  const [phase, setPhase] = useState<'development' | 'holdout'>('holdout')
  const [expiry, setExpiry] = useState<Bucket['expiry']>('monthly')
  const [regime, setRegime] = useState<Bucket['regime']>('all')
  const [horizon, setHorizon] = useState<number>(1)
  const [showAudit, setShowAudit] = useState(false)
  const bucket = result.buckets.find(b => b.expiry === expiry && b.regime === regime && b.horizon === horizon)
  const summary = bucket?.[phase]
  const coverage = result.coverage
  const tested = result.buckets.some(b => Object.values(b.holdout.estimates).some(e => e.adjusted_p != null))
  const audit = result.audits.filter(row => row.expiry_family === expiry && row.horizon === horizon
    && (phase === 'holdout' ? row.session >= result.validation_start : row.last < result.validation_start)
    && (regime === 'all' || (row.iv != null && (row.iv >= result.regime_cutoff) === (regime === 'higher'))))
  return <div className="space-y-4">
    {!result.exposure_comparison_version && <p className="text-sm text-amber">
      This saved result uses earlier matching rules for gamma, vanna and charm forecasts.
    </p>}
    <section className={panel} aria-label="CL capture coverage">
      <h2 className="text-sm font-semibold">Capture coverage</h2>
      <dl className="grid gap-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
        {([
          ['Completed or partial runs', coverage.completed_runs ?? 0],
          ['Dates with completed or partial runs', coverage.completed_sessions ?? 0],
          ['Dates with a full-chain run', coverage.full_sessions ?? 0],
          ['Eligible capture sessions', coverage.selected_sessions ?? 0],
        ] as const).map(([label, count]) => <div key={label}>
          <dt className="text-muted">{label}</dt><dd className="text-lg font-semibold">{count}</dd>
        </div>)}
      </dl>
      {coverage.first ? <p className="text-xs text-muted">Capture history {coverage.first} through {coverage.last}. {coverage.usable_sessions ?? 0} dates have usable expiry observations. Holdout begins {result.validation_start}.</p>
        : <p className="text-xs text-muted">The selected dates contain no completed CL captures.</p>}
      <p className="text-xs text-muted">Inference requires {result.minimum_nonoverlap} non-overlapping holdout windows per comparison. Exposure forecasts also require {result.minimum_training} non-overlapping training windows with outcomes available before each capture cutoff.</p>
      {!tested ? <p className="text-sm text-amber">Insufficient eligible holdout history for inference. Available estimates are descriptive.</p> : null}
    </section>
    <section className={panel} aria-label="CL options comparisons">
      <div className="flex flex-wrap gap-3 text-xs text-muted">
        <label className="grid gap-1">Sample
          <select className={field} value={phase} onChange={e => setPhase(e.target.value as typeof phase)}>
            <option value="holdout">Chronological holdout</option><option value="development">Development</option>
          </select>
        </label>
        <label className="grid gap-1">Expiry
          <select className={field} value={expiry} onChange={e => setExpiry(e.target.value as typeof expiry)}>
            <option value="monthly">Monthly</option><option value="weekly">Weekly</option>
          </select>
        </label>
        <label className="grid gap-1">Horizon
          <select className={field} value={horizon} onChange={e => setHorizon(Number(e.target.value))}>
            {[1, 3, 5].map(h => <option key={h} value={h}>{h} {h === 1 ? 'session' : 'sessions'}</option>)}
          </select>
        </label>
        <label className="grid gap-1">ATM IV regime
          <select className={field} value={regime} onChange={e => setRegime(e.target.value as typeof regime)}>
            <option value="all">All captures</option>
            <option value="lower">Below {result.regime_cutoff * 100}%</option>
            <option value="higher">{result.regime_cutoff * 100}% or higher</option>
          </select>
        </label>
      </div>
      {summary ? <>
        {summary.counts.non_positive_price ? <p className="text-xs text-amber">{summary.counts.non_positive_price} price windows contain zero or negative prices. Proportional forecasts require strictly positive prices.</p> : null}
        <p className="text-xs text-muted">{summary.n} candidate sessions · {summary.counts.has_chain ?? 0} eligible chain observations · {summary.counts.has_bars ?? 0} complete price windows · {summary.counts.has_wall ?? 0} qualified walls · {summary.counts.has_flip ?? 0} single flip proxies · {summary.counts.has_iv ?? 0} quote-based IV estimates · {summary.counts.has_incremental_inputs ?? 0} matched Greek-change rows with full benchmark inputs. {bucket?.purged ?? 0} development windows cross the split and are excluded.</p>
        <div className="overflow-x-auto" role="region" aria-label="Comparison results" tabIndex={0}>
          <table className="w-full whitespace-nowrap text-right text-xs">
            <thead className="border-b border-edge text-muted"><tr>
              {['Comparison', 'Eligible', 'Disjoint', 'Observed / baseline', 'Control / model', 'Difference', '95% HAC interval', 'Holm p'].map((h, i) =>
                <th scope="col" className={`${cell} ${i === 0 ? 'text-left' : ''}`} key={h}>{h}</th>)}
            </tr></thead>
            <tbody>{keys.map(name => {
              const estimate = summary.estimates[name]
              return <tr className="border-b border-edge/60 last:border-0" key={name}>
                <th scope="row" className={`${cell} text-left font-medium`}>{labels[name]}</th>
                <td className={cell}>{estimate.n}</td><td className={cell}>{estimate.nonoverlap}</td>
                <td className={cell}>{formatMetric(name, estimate.first_mean)}</td>
                <td className={cell}>{formatMetric(name, estimate.second_mean)}</td>
                <td className={cell}>{formatMetric(name, estimate.mean_difference, true)}</td>
                <td className={cell}>{estimate.ci95?.map(value => formatMetric(name, value, true)).join(' to ') ?? '—'}</td>
                <td className={cell}>{numberText(estimate.adjusted_p, 4)}</td>
              </tr>
            })}</tbody>
          </table>
        </div>
      </> : null}
      <details className="text-xs text-muted">
        <summary className="cursor-pointer font-medium">Methods and interpretation</summary>
        <div className="mt-2 space-y-2">
          <p>One full live capture per session, available before the next Globex open. The study uses the nearest tracked CL delivery and the nearest monthly or weekly expiry still live after the full outcome window. Settlement holidays with abbreviated trading are excluded from affected windows.</p>
          <p>Wall and flip controls bracket the tested level on the same side of the opening price and match its round-number category. The distance-only wall check allows nearer controls of any roundness. Flip estimates use a single Black–76 zero crossing under a calls-positive, puts-negative open-interest scenario. Open interest has no dealer-side information. Daily ranges estimate level touches and cannot establish the sequence of trades.</p>
          <p>ATM IV scales to the horizon from the next session open. The band compares with a 68.3% reference. RMS compares opening-to-closing log returns with implied standard deviation. Variance forecast loss compares a trailing 20-session realized benchmark with IV on identical windows. Lower loss is better.</p>
          <p>Greek changes compare common option legs in consecutive captures of the same delivery and expiry. Each expanding return model compares its squared error with a baseline using ATM IV, trailing realized variance, momentum and the opening gap. Positive loss differences favor the options forecast. Holm adjustment covers all {result.family_size} declared holdout comparisons.</p>
        </div>
      </details>
      <details className="text-xs text-muted" onToggle={e => setShowAudit(e.currentTarget.open)}>
        <summary className="cursor-pointer font-medium">Capture and eligibility audit</summary>
        {showAudit ? <div className="mt-2 max-h-80 overflow-auto" role="region" aria-label="Capture audit" tabIndex={0}>
          <table className="w-full whitespace-nowrap text-left">
            <thead><tr>{['Capture / run', 'Available (UTC)', 'CL delivery', 'Option expiry', 'OI date', 'Price window', 'Gamma legs', 'Exposure comparison', 'ATM IV', 'Eligible comparisons'].map(h =>
              <th scope="col" className={cell} key={h}>{h}</th>)}</tr></thead>
            <tbody>{audit.map(row => <tr key={row.session} className="border-t border-edge">
              <td className={cell}>{row.session} · {row.run_id}</td><td className={cell}>{row.cutoff}</td>
              <td className={cell}>{row.contract}</td><td className={cell}>{row.expiry ? `${row.expiry} · ${row.series}` : '—'}</td>
              <td className={cell}>{row.oi_day ?? '—'}</td><td className={cell}>{row.entry} to {row.last} · {row.full_window ? 'Complete' : row.window_exclusion ? exclusions[row.window_exclusion] : 'Unavailable'}</td>
              <td className={cell}>{row.gamma_legs == null ? '—' : `${row.gamma_legs} / ${row.observed_legs}`}</td>
              <td className={cell}>{row.comparison_coverage ? <>
                {row.comparison_coverage.compared} matched
                {Object.entries(row.comparison_coverage.excluded).map(([reason, count]) => ` · ${count} ${reason.replaceAll('_', ' ')}`)}
              </> : '—'}</td>
              <td className={cell}>{row.iv == null ? '—' : numberText(row.iv * 100, 1, '%')}</td>
              <td className={cell}>{row.eligible_metrics.map(k => labels[k as keyof typeof labels]).join(', ') || '—'}</td>
            </tr>)}</tbody>
          </table>
          {!audit.length ? <p>No captures match these filters.</p> : null}
        </div> : null}
      </details>
    </section>
  </div>
}
