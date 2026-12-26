import { ScatterRowsChart } from '@savytskyi/charts/views/ScatterRowsChart'
import { ClOptionsResults } from '../../pages/ClOptionsResults'
import { RowsChart, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { histogram } from '../../lib/eventStudies'
import { type QuantLabForm as Form } from '../../lib/quantlab'

import type { Stats, Coverage, Point, Interval, Benchmark, Family, Validation, ReleaseAnalogs, MarketAnalogs, Result } from './types'
import { StudyTable } from './StudyTable'

import { crossMarkets } from './instruments'
import { StudyPanel } from './StudyPanel'

const cyan = '#49cbe0'
const decimal = (n: number | null | undefined, unit = '') => n == null ? '—' : `${n.toFixed(2)}${unit}`
const pct = (n: number | null | undefined) => decimal(n, '%')
const pValue = (n: number | null) => n == null ? '—' : n < 0.001 ? '< 0.001' : n.toFixed(3)
const interval = (range: Interval, unit = ' pp') =>
  range ? `${decimal(range[0], unit)} to ${decimal(range[1], unit)}` : '—'
const statCells = (stats: Stats) => [stats.n, pct(stats.mean), pct(stats.median), pct(stats.win)]

function Metrics({ items }: { items: Array<[string, string | number]> }) {
  return <dl className="flex flex-wrap gap-x-7 gap-y-3">
    {items.map(([label, value]) => <div key={label}>
      <dt className="text-xs text-muted">{label}</dt><dd className="mt-1 font-mono text-lg text-foreground">{value}</dd>
    </div>)}
  </dl>
}

function Path({ points, label, unit = '', benchmark }: { points: Point[]; label: string; unit?: string; benchmark?: Benchmark | null }) {
  if (!points.some(p => p.value != null)) return <p className="text-sm text-muted">Insufficient coverage for this chart.</p>
  const reference = new Map(benchmark?.curve.map(point => [point.date, point.value]))
  const chart = benchmark ? points.map(point => ({ ...point, reference: reference.get(point.date) ?? null })) : points
  return <div className="h-52" role="img" aria-label={benchmark ? `${label} and passive benchmark` : label}><RowsChart
                                                                                                              rows={chart}
                                                                                                              height={260}
                                                                                                              x={{ kind: 'category', value: 'date' }}
                                                                                                              legend={false}
                                                                                                              series={[
                                                                                                                { id: 'value', value: 'value', label: label, color: cyan },
                                                                                                                ...(benchmark
                                                                                                                  ? [
                                                                                                                      {
                                                                                                                        id: 'reference',
                                                                                                                        value: 'reference',
                                                                                                                        label: 'Passive benchmark',
                                                                                                                        color: '#f5bc63',
                                                                                                                      },
                                                                                                                    ]
                                                                                                                  : []),
                                                                                                              ]}
                                                                                                              tooltip={(row, label, entries) => (
                                                                                                                <ChartRowTooltip
                                                                                                                  row={row}
                                                                                                                  label={label}
                                                                                                                  entries={entries}
                                                                                                                  format={v => decimal(Number(v), unit)}
                                                                                                                />
                                                                                                              )}
                                                                                                            /></div>
}

function CoverageLine({ label, coverage }: { label: string; coverage: Coverage }) {
  return <p className="text-xs text-muted">{label} · {coverage.observed.toLocaleString()} of {coverage.expected.toLocaleString()} sessions with prices{coverage.availability_required ? " verified by the cutoff" : ""}
    {coverage.first ? ` · ${coverage.first} to ${coverage.last}` : ''}
    {coverage.unsupported_contract_schedule ? ' · Strict contract selection is unsupported for this delivery schedule' : ''}
    {coverage.unverified_contract_sessions ? ` · ${coverage.unverified_contract_sessions} sessions without a verified contract selection` : ''}
    {coverage.missing_roll_close_sessions ? ` · ${coverage.missing_roll_close_sessions} roll sessions missing a required close` : ''}
    {coverage.non_positive_prices ? ` · ${coverage.non_positive_prices} sessions outside the percentage-return method’s price domain` : ''}</p>
}

function ValidationPanel({ validation }: { validation: Validation }) {
  const sections = [
    { ...validation.development, label: 'Development' },
    { ...validation.holdout, label: 'Validation' },
  ]
  const forecast = validation.walk_forward
  return <StudyPanel title="Development and validation">
    <p className="text-xs text-muted">Each period applies the selected rule separately. Strategies start each period flat. Forward outcomes must finish inside the period.</p>
    {'baseline' in validation.holdout.result
      ? <StudyTable headers={['Period', 'Date range', 'Matched', 'Non-matched', 'Mean difference', '95% interval']}
        rows={sections.map(({ label, start, end, result }) => 'baseline' in result
          ? [label, `${start} to ${end}`, result.summary.n, result.nonmatched?.n ?? '—',
            decimal(result.effect?.mean_difference, ' pp'), interval(result.effect?.ci95 ?? null)]
          : [])} />
      : <StudyTable headers={['Period', 'Date range', 'Closed trades', 'Strategy', 'Passive', 'Excess', 'Max drawdown']}
        rows={sections.map(({ label, start, end, result }) => 'cumulative' in result
          ? [label, `${start} to ${end}`, result.summary.n, pct(result.cumulative), pct(result.benchmark?.cumulative),
            decimal(result.benchmark?.excess, ' pp'), pct(result.drawdown)]
          : [])} />}
    {validation.mode === 'walk_forward' ? <div className="space-y-2 border-t border-edge pt-3">
      <h3 className="text-xs font-semibold text-foreground">Walk-forward return forecasts</h3>
      <p className="text-xs text-muted">The condition-group mean and the unconditional baseline refit using only outcomes available at each signal date.</p>
      {forecast?.n ? <>
        <StudyTable headers={['Forecast', 'RMSE', 'Mean absolute error']} rows={[
          ['Condition-group mean', pct(forecast.model_rmse), pct(forecast.model_mae)],
          ['Unconditional mean', pct(forecast.baseline_rmse), pct(forecast.baseline_mae)],
        ]} />
        <p className="text-xs text-muted">
          {forecast.n} scored forecasts · {forecast.nonoverlap} non-overlapping windows · Mean squared error skill {pct(forecast.mse_skill == null ? null : 100 * forecast.mse_skill)}
          {forecast.loss_effect?.ci95 ? ` · 95% interval for benchmark minus model squared error ${interval(forecast.loss_effect.ci95, ' pp²')}` : ''}
        </p>
        {forecast.rows?.length ? <details className="space-y-2 text-xs text-muted">
          <summary className="cursor-pointer">Forecast observations</summary>
          <StudyTable paginate headers={['Signal date', 'Latest training outcome', 'Training rows', 'Entry', 'Exit', 'Forecast', 'Baseline', 'Realized']}
            rows={forecast.rows.slice().reverse().map(row => [
              row.signal, row.train_end, row.train_n, row.entry, row.exit, pct(row.prediction), pct(row.baseline), pct(row.actual),
            ])} />
        </details> : null}
      </> : <p className="text-xs text-muted">Insufficient matured training outcomes for a walk-forward comparison.
        {forecast?.minimum_training_per_group ? ` Each group needs ${forecast.minimum_training_per_group} non-overlapping outcomes.` : ''}
      </p>}
    </div> : null}
  </StudyPanel>
}

function FamilyPanel({ family }: { family: Family }) {
  return <StudyPanel title="Declared horizon comparisons">
    <p className="text-xs text-muted">Holm-adjusted p-values cover this horizon family. {family.scope === 'holdout' ? 'Results use the validation period.' : 'Results use the full exploratory period.'}</p>
    <StudyTable headers={['Sessions', 'Eligible windows', 'Non-overlapping', 'Mean difference', '95% interval', 'Raw p', 'Holm p']}
      rows={family.comparisons.map(item => [item.horizon, item.n, item.nonoverlap,
        decimal(item.mean_difference, ' pp'), interval(item.ci95), pValue(item.p), pValue(item.adjusted_p)])} />
  </StudyPanel>
}

function AnalogPanels({ result, horizon }: { result: ReleaseAnalogs; horizon: string }) {
  const unit = ` ${result.metric.unit}`
  const target = result.target
  return <>
    <StudyPanel title="Target release">
      {target ? <>
        <Metrics items={[[ 'Available on', target.date ], ['Reporting period', target.period], [result.metric.label, decimal(target.value, unit)]]} />
        <p className="text-xs text-muted">{target.basis}. Matches are ranked by distance on {result.metric.label.toLowerCase()}. Each comparison uses a completed outcome available before the target release{result.outcome_cutoff ? ` (through ${result.outcome_cutoff})` : ''}.</p>
      </> : <p className="text-sm text-muted">No eligible EIA observation for this selection.</p>}
    </StudyPanel>
    {target ? <StudyPanel title="Historical matches">
      <StudyTable headers={['Available on', 'Reporting period', result.metric.label, 'Difference from target', 'Publication evidence', 'Entry', 'Exit', `Return · ${horizon} sessions`, 'Episode']}
        rows={result.rows.map(row => [row.date, row.period, decimal(row.value, unit), decimal(row.difference, unit),
          row.basis, row.entry, row.exit, pct(row.result), row.episode])} />
      <p className="text-xs text-muted">{result.candidates} eligible comparisons · {result.overlap.windows} selected windows · {result.overlap.episodes} distinct episodes · {result.overlap.nonoverlap} non-overlapping windows</p>
      {result.summary.n ? <Metrics items={[
        ['Mean episode return', pct(result.summary.mean)], ['Median episode return', pct(result.summary.median)], ['Positive episodes', pct(result.summary.win)],
      ]} /> : null}
      {result.summary.n > 0 && result.summary.n < 10 ? <p className="text-xs text-amber">Few independent episodes. Use these returns as historical context.</p> : null}
    </StudyPanel> : null}
  </>
}

function MarketAnalogPanels({ result, horizon }: { result: MarketAnalogs; horizon: string }) {
  const { target, features, rows } = result
  const difference = (value: number, unit: string) => `${value > 0 ? '+' : ''}${decimal(value, unit)}`
  const paths = rows.length ? rows[0].path.map((_, session) => ({
    session, ...Object.fromEntries(rows.map(row => [row.date, row.path[session]])),
  })) : []
  return <>
    <StudyPanel title="Feature coverage">
      <Metrics items={[
        ['Verified releases', result.release_count], ['Comparable dates', result.comparable_count],
        ['Completed comparisons', result.candidates], ['Eligible non-overlapping windows', result.eligible_nonoverlap],
      ]} />
      <StudyTable headers={['Feature', 'Available releases', 'Normalized releases', 'First available', 'Last available']}
        rows={features.map(({ key, label }) => {
          const item = result.feature_coverage[key]
          return [label, item.available, item.normalized, item.first ?? '—', item.last ?? '—']
        })} />
      <p className="text-xs text-muted">Each percentile requires at least {result.min_history} distinct earlier feature periods, with a cutoff 1,095 days before the release date (inclusive). A date is comparable when every selected feature has a percentile.</p>
    </StudyPanel>
    <StudyPanel title="Target market state">
      {target ? <>
        <Metrics items={[[ 'Available on', target.date ], ['Reporting period', target.period]]} />
        {result.latest_release && result.latest_release !== target.date ? <p className="text-xs text-muted">Latest verified release {result.latest_release} has incomplete feature coverage.</p> : null}
        <StudyTable headers={['Feature', 'Value', 'Percentile', 'Observation', 'Available on', 'Source']}
          rows={features.map(({ key, label, unit }) => {
            const item = target.features[key]
            return [label, decimal(item.value, ` ${unit}`), decimal(item.percentile), item.period, item.available, item.basis]
          })} />
      </> : <p className="text-sm text-muted">
        {result.target_release_missing
          ? `No verified release observation was available on ${result.target_date}.`
          : result.target_date ? `No complete market state for ${result.target_date}.` : 'No release has enough verified history for all selected features.'}
      </p>}
      {Object.keys(result.target_feature_gaps ?? {}).length ? <StudyTable
        headers={['Feature', 'Eligibility gap']}
        rows={features.flatMap(({ key, label }) => {
          const reason = result.target_feature_gaps?.[key]
          return reason ? [[label, reason]] : []
        })} /> : null}
    </StudyPanel>
    {target ? <StudyPanel title="Historical matches">
      <p className="text-xs text-muted">Similarity is 100 minus the root mean square of the percentile differences, with equal weight per feature. Feature columns show signed changes from the target in original units and percentile points.</p>
      <StudyTable headers={['Available on', 'Similarity (0–100)', ...features.map(({ label }) => label), 'Entry', 'Exit', `Return · ${horizon} sessions`, 'Episode']}
        rows={rows.map(row => [row.date, decimal(row.similarity), ...features.map(({ key, unit }) => {
          const delta = row.differences[key]
          return `${difference(delta.raw, ` ${unit}`)} / ${difference(delta.percentile, ' pctile pts')}`
        }), row.entry, row.exit, pct(row.result), row.episode])} />
      <p className="text-xs text-muted">{result.overlap.windows} selected windows · {result.overlap.episodes} distinct episodes · {result.overlap.nonoverlap} non-overlapping windows. Listed futures returns start at the first close dated after each release. All outcome marks had to be available by {result.outcome_cutoff}.</p>
    </StudyPanel> : null}
    {rows.length ? <>
      <StudyPanel title="Subsequent price paths">
        <div className="h-56" role="img" aria-label="Cumulative futures return by session for each historical match"><RowsChart
                                                                                                                       rows={paths}
                                                                                                                       height={260}
                                                                                                                       x={{ kind: 'category', value: 'session' }}
                                                                                                                       formatAxis={{ left: v => `${v}%` }}
                                                                                                                       legend={false}
                                                                                                                       series={[
                                                                                                                         ...rows.map((row, i) => ({
                                                                                                                           id: String(row.date),
                                                                                                                           value: row.date,
                                                                                                                           label: String(row.date),
                                                                                                                           color: [cyan, '#f5bc63', '#ac9af4', '#5bc49e'][i % 4],
                                                                                                                         })),
                                                                                                                       ]}
                                                                                                                       tooltip={(row, label, entries) => (
                                                                                                                         <ChartRowTooltip
                                                                                                                           row={row}
                                                                                                                           label={label}
                                                                                                                           entries={entries}
                                                                                                                           format={v => pct(Number(v))}
                                                                                                                           formatLabel={v => `Session ${v} after entry`}
                                                                                                                         />
                                                                                                                       )}
                                                                                                                     /></div>
      </StudyPanel>
      <StudyPanel title="Outcome distribution">
        <Metrics items={[
          ['Mean episode return', pct(result.summary.mean)], ['Median episode return', pct(result.summary.median)], ['Positive episodes', pct(result.summary.win)],
        ]} />
        <p className="text-xs text-muted">Each episode contributes one observation, the average return of its overlapping windows.</p>
        <div className="h-52" role="img" aria-label="Distribution of average episode returns"><RowsChart
                                                                                                rows={histogram(result.distribution, 8)}
                                                                                                height={260}
                                                                                                x={{ kind: 'category', value: 'mid', tick: v => pct(Number(v)) }}
                                                                                                legend={false}
                                                                                                series={[
                                                                                                  {
                                                                                                    id: 'count',
                                                                                                    value: 'count',
                                                                                                    label: 'Episodes',
                                                                                                    kind: 'bar' as const,
                                                                                                    color: cyan,
                                                                                                  },
                                                                                                ]}
                                                                                                tooltip={(row, label, entries) => (
                                                                                                  <ChartRowTooltip
                                                                                                    row={row}
                                                                                                    label={label}
                                                                                                    entries={entries}
                                                                                                    formatLabel={v => pct(Number(v))}
                                                                                                  />
                                                                                                )}
                                                                                              /></div>
      </StudyPanel>
    </> : null}
  </>
}

export function ResultPanel({ result, form }: { result: Result; form: Form }) {
  if (result.study === 'cl_options') return <ClOptionsResults result={result} />
  const market = crossMarkets[form.market as keyof typeof crossMarkets]
  const other = crossMarkets[form.other as keyof typeof crossMarkets]
  const pricing = result.study === 'events' || result.study === 'cross' ? result.provenance : undefined
  return <div className="space-y-4">
    {pricing?.mode === 'strict' ? <p className="text-xs text-muted">
      Strict point-in-time prices through {pricing.price_cutoff} (New York time). Missing editions leave gaps.
    </p> : pricing?.mode === 'retrospective' ? <p className="text-xs text-amber">
      Retrospective pricing uses the latest stored history and can include revisions published after the study dates.
    </p> : null}
    <CoverageLine label={market} coverage={result.coverage} />
    {result.study === 'analogs' ? (
      result.comparison === 'market' ? <MarketAnalogPanels result={result} horizon={form.horizon} /> : <AnalogPanels result={result} horizon={form.horizon} />
    ) : result.study === 'cross' ? <>
      <CoverageLine label={other} coverage={result.other_coverage} />
      <StudyPanel title="Correlation and regression">
        <Metrics items={[[ 'Paired intervals', `${result.n} / ${result.expected}` ], ['Pearson r', decimal(result.r)], ['Slope', decimal(result.slope)]]} />
        <p className="text-xs text-muted">Changes use identical date intervals. Real yield changes are in basis points. Other changes are in percent. Closing
          times differ across markets. Bitcoin uses the last recorded price within five minutes of midnight UTC.</p>
        {result.pairs.length ? <div className="h-64" role="img" aria-label={`Changes in ${market} and ${other} with fitted regression`}><ScatterRowsChart
                                                                                                                                          title="Matched intervals and fitted regression"
                                                                                                                                          height={256}
                                                                                                                                          legend={false}
                                                                                                                                          x={{ value: 'x', label: market, format: value => decimal(value) }}
                                                                                                                                          y={{ value: 'y', label: other, format: value => decimal(value) }}
                                                                                                                                          series={[
                                                                                                                                            {
                                                                                                                                              label: 'Matched intervals',
                                                                                                                                              rows: result.pairs,
                                                                                                                                              color: cyan,
                                                                                                                                              opacity: 0.45,
                                                                                                                                            },
                                                                                                                                            {
                                                                                                                                              label: 'OLS fit',
                                                                                                                                              rows: result.fit,
                                                                                                                                              color: '#f5bc63',
                                                                                                                                              path: {},
                                                                                                                                              pathOnly: true,
                                                                                                                                            },
                                                                                                                                          ]}
                                                                                                                                        /></div> : <p className="text-sm text-muted">No matching intervals.</p>}
      </StudyPanel>
      <StudyPanel title={`Rolling correlation · ${form.window} matched calendar intervals`}>
        {pricing?.mode === 'strict' ? <p className="text-xs text-muted">Each window uses price editions available on its final date.</p> : null}
        <Path points={result.rolling} label="Rolling Pearson r" />
      </StudyPanel>
      <StudyPanel title="Lead and lag">
        <p className="text-xs text-muted">A positive offset compares the first market with later changes in the second. Correlations describe the selected history.</p>
        <StudyTable headers={['Offset (common intervals)', 'Pearson r', 'Pairs']} rows={result.lead.map(r => [r.lag, decimal(r.r), r.n])} />
      </StudyPanel>
    </> : result.study === 'events' ? <>
      <StudyPanel title="Reactions by horizon">
        <p className="text-xs text-muted">{result.releases} dated releases. Returns start at the last close dated before the release and end at each indicated session dated
          after it. Samples can differ between horizons. Regular-week EIA dates use the publisher’s schedule.</p>
        <StudyTable
          headers={[
            'Sessions after release',
            'Observations',
            'Average',
            'Median',
            'Positive'
          ]}
          rows={result.horizons.map(r => [
            r.horizon,
            ...statCells(r)
          ])}
        />
      </StudyPanel>
      <StudyPanel title="Release observations"><StudyTable paginate headers={['Release date', 'Calendar evidence', ...result.horizons.map(h => String(h.horizon))]}
        rows={result.rows.slice().reverse().map(r => [r.date, r.basis, ...result.horizons.map(h => pct(r.values[h.horizon]))])} /></StudyPanel>
    </> : <>
      <p className="text-xs text-muted">{result.signal_count.toLocaleString()} scored signals in range · {result.candidates.toLocaleString()} candidate entry sessions
        {result.signal_first ? ` · indicator history ${result.signal_first} to ${result.signal_last}` : ' · insufficient indicator history'}</p>
      {result.provenance ? <p className={result.provenance.later_vintage ? 'text-xs text-amber' : 'text-xs text-muted'}>
        {result.provenance.mode === 'strict' ? 'Strict point-in-time signals' : 'Reconstructed signals'}
        {result.provenance.pricing === 'verified_listed_contracts' ? ' · Listed futures with verified availability' : result.provenance.pricing === 'listed_contracts' ? ' · Listed futures contracts' : ' · Stored CL history may include EIA contract ranks'}
        {result.provenance.archive_editions != null ? ` · ${result.provenance.archive_editions} archived EIA editions` : ''}
        {result.provenance.eligible != null ? ` · ${result.provenance.eligible} eligible, ${result.provenance.excluded} excluded source observations across input history` : ''}
        {result.provenance.later_vintage ? ` · ${result.provenance.later_vintage} observations may carry later-vintage values or estimated release dates` : ''}
      </p> : null}
      {result.provenance?.excluded_periods && Object.keys(result.provenance.excluded_periods).length ? <details className="text-xs text-muted">
        <summary>Excluded storage observations</summary>
        <StudyTable paginate headers={['Week ending', 'Eligibility gap']}
          rows={Object.entries(result.provenance.excluded_periods).sort(([a], [b]) => b.localeCompare(a))} />
      </details> : null}
      {result.study === 'conditional' ? <>
        <StudyPanel title="Forward returns">
          <StudyTable headers={['Sample', 'Observations', 'Average', 'Median', 'Positive']} rows={[
            ['Condition matched', ...statCells(result.summary)],
            ...(result.nonmatched ? [['Condition did not match', ...statCells(result.nonmatched)]] : []),
            ['All eligible signal dates', ...statCells(result.baseline)],
          ]} />
          <p className="text-xs text-muted">{result.nonoverlap} non-overlapping matched windows
            {result.overlap ? ` · ${result.overlap.nonmatched} non-matched · ${result.overlap.eligible} across all eligible windows` : ''}
            {' · '}{result.matched - result.summary.n} matched entries lacked a complete outcome.
          </p>
          {result.effect ? <div className="space-y-2 border-t border-edge pt-3">
            <Metrics items={[
              ['Mean difference vs non-matched', decimal(result.effect.mean_difference, ' pp')],
              ['Standardized effect', decimal(result.effect.standardized_mean_difference)],
              ['95% interval', interval(result.effect.ci95)],
            ]} />
            <p className="text-xs text-muted">{result.effect.ci95
              ? `Dependence-adjusted interval using a ${result.effect.lag_sessions}-session lag.`
              : 'Insufficient independent windows for a dependence-adjusted interval.'}</p>
          </div> : null}
        </StudyPanel>
        {result.rows.length ? <StudyPanel title="Return distribution">
          <div className="h-52" role="img" aria-label="Distribution of conditional returns"><RowsChart
                                                                                              rows={histogram(result.rows.map(r => r.result))}
                                                                                              height={260}
                                                                                              x={{ kind: 'category', value: 'mid', tick: v => pct(Number(v)) }}
                                                                                              legend={false}
                                                                                              series={[
                                                                                                {
                                                                                                  id: 'count',
                                                                                                  value: 'count',
                                                                                                  label: 'Observations',
                                                                                                  kind: 'bar' as const,
                                                                                                  color: cyan,
                                                                                                },
                                                                                              ]}
                                                                                              tooltip={(row, label, entries) => (
                                                                                                <ChartRowTooltip
                                                                                                  row={row}
                                                                                                  label={label}
                                                                                                  entries={entries}
                                                                                                  formatLabel={v => pct(Number(v))}
                                                                                                />
                                                                                              )}
                                                                                            /></div>
        </StudyPanel> : null}
      </> : <StudyPanel title="Simulated performance">
        <Metrics items={[[ 'Cumulative return', pct(result.cumulative) ], ['Maximum drawdown', pct(result.drawdown)],
          ['Closed trades', result.summary.n], ['Win rate', pct(result.summary.win)], ['Average trade', pct(result.summary.mean)]]} />
        {result.status !== 'complete' ? <p className="text-xs text-amber">{{
          missing: 'The simulation stopped at a missing execution price or mark. Results cover the available prefix.',
          non_positive_price: 'The simulation stopped at a zero or negative futures mark. Daily percentage rebalancing requires positive prices. Results cover the available prefix.',
          open: 'The final position is marked to the last available close. Closed-trade statistics exclude it.',
          depleted: 'The position depleted the simulated account.',
        }[result.status]}</p> : null}
        {result.benchmark ? <>
          <Metrics items={[
            ['Passive futures return', pct(result.benchmark.cumulative)],
            ['Strategy excess', decimal(result.benchmark.excess, ' pp')],
            ['Passive maximum drawdown', pct(result.benchmark.drawdown)],
          ]} />
          <p className="text-xs text-muted">The passive benchmark uses the same price window, roll conventions, and trading costs.</p>
        </> : null}
        <Path points={result.curve} label="Strategy return" unit="%" benchmark={result.benchmark} />
      </StudyPanel>}
      <StudyPanel title={result.study === 'conditional' ? 'Historical observations' : 'Closed trades'}>
        <StudyTable paginate headers={['Signal date', 'Entry', 'Exit', ...(result.study === 'conditional' ? ['Indicator', 'Score'] : []), 'Return']}
          rows={result.rows.slice().reverse().map(r => [r.signal, r.entry, r.exit,
            ...(result.study === 'conditional' ? [decimal(r.value), decimal(r.score)] : []), pct(r.result)])} />
      </StudyPanel>
    </>}
    {result.validation ? <ValidationPanel validation={result.validation} /> : null}
    {result.family ? <FamilyPanel family={result.family} /> : null}
  </div>
}
