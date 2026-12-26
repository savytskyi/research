import { StudyPanel } from '../sections/quantlab/StudyPanel'
import { forecastRegions } from '../lib/weather.ts'
import { type FormEvent, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ClOptionsCoverage } from './ClOptionsCoverage'
import { PageHeader } from '../components/PageHeader'
import { quantLabModes as modes, type QuantLabForm as Form, type QuantLabMode as Mode } from '../lib/quantlab'

import { ResultPanel } from '../sections/quantlab/StudyResults'
import { SavedRunActions, SavedRuns } from '../sections/quantlab/SavedStudies'
import { crossRequiresRetrospective, useQuantLabStudy } from '../sections/quantlab/useQuantLabStudy'
import { markets, crossMarkets } from '../sections/quantlab/instruments'

const forecasts = Object.fromEntries([7, 14].flatMap(days => Object.entries({
  temperature: 'temperature (°F)', hdd: 'HDD (°F-days)', cdd: 'CDD (°F-days)'
}).flatMap(([metric, label]) => [
  [`gfs_${days}d_${metric}`, `GFS ${days}-day ${label}`],
  [`gfs_${days}d_${metric}_anomaly`, `GFS ${days}-day ${label} vs normal`],
  [`gfs_${days}d_${metric}_revision`, `GFS ${days}-day ${label} change vs prior cycle`]
])))
const indicators = {
  ...forecasts,
  momentum: 'Instrument return over 5 sessions (%)',
  crude: 'WTI inventory deviation from 5-year seasonal average (million barrels)',
  gas: 'Natural gas storage change magnitude (Bcf)',
  real: 'Real yield change (percentage points)',
  usd: 'Broad dollar change (%)',
  ratio: 'Gold-to-silver futures price ratio',
  cot: 'WTI CFTC managed-money net position (% of open interest)',
}
const eventTypes = { eia_wpsr: 'EIA crude inventories', eia_wngsr: 'EIA natural gas storage' }
const horizons = { 1: '1 session', 3: '3 sessions', 5: '5 sessions', 10: '10 sessions', 20: '20 sessions' }

const presets = [
  {
    title: 'WTI inventory below normal',
    start: '2015-01-01',
    market: 'CL',
    indicator: 'crude',
    op: 'below',
    mode: 'threshold',
    threshold: '0',
    exploratory: '1'
  },
  { title: 'Gas storage move ≥ 70 Bcf', market: 'NG', indicator: 'gas', op: 'above', mode: 'threshold', threshold: '70' },
  { title: 'Gold after real yields fall', market: 'GC', indicator: 'real', op: 'below', mode: 'threshold', threshold: '0', exploratory: '0' },
  { title: 'Gold after the dollar falls', market: 'GC', indicator: 'usd', op: 'below', mode: 'threshold', threshold: '0', exploratory: '0' },
  { title: 'Elevated gold-to-silver ratio', market: 'SI', indicator: 'ratio', op: 'above', mode: 'percentile', threshold: '90', exploratory: '0' },
  { title: 'Extreme WTI positioning', start: '2010-01-01', market: 'CL', indicator: 'cot', op: 'above', mode: 'percentile', threshold: '90', exploratory: '1' },
]
const input = 'min-w-0 max-w-full rounded border border-edge bg-panel px-2 py-1.5 text-sm text-foreground'
const link = 'text-accent-text hover:underline'
const tools = [
  ['/quantlab/signals', 'Signal Research', 'What followed a signal or feature value, by instrument, timeframe and horizon.'],
  ['/quantlab/strategies', 'Strategies', 'Trading rules built from signals, tested on stored prices after costs.'],
  ['/quantlab/backtests', 'Backtests', 'Completed runs, and strategies side by side across markets and timeframes.'],
  ['/quantlab/library', 'Signal Library', 'Every available signal and outcome, with its parameters and data needs.'],
  ['/quantlab/saved', 'Saved Research', 'Saved configurations to rerun and compare.'],
] as const
function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="flex min-w-0 max-w-full flex-col gap-1 text-xs text-muted">{label}{children}</label>
}

function Select({ label, value, options, onChange }: { label: string; value: string; options: Record<string, string>; onChange: (value: string) => void }) {
  return <Field label={label}><select className={input} value={value} onChange={e => onChange(e.target.value)}>
    {Object.entries(options).map(([v, name]) => <option value={v} key={v}>{name}</option>)}
  </select></Field>
}

export function QuantLabPage() {
  const [params] = useSearchParams()
  const initialStudy = params.get('study') === 'cl_options' ? 'cl_options' : 'conditional'
  const { study, form, setForm, set, choose, setSubmission, acceptRerun, completed, displayed, error, loading, savedGeneration } = useQuantLabStudy(initialStudy)
  const run = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const submitter = (event.nativeEvent as SubmitEvent).submitter
    setSubmission({ study, form, save: submitter instanceof HTMLButtonElement && submitter.value === 'save' })
  }
  const select = (label: string, key: keyof Form, options: Record<string, string>) =>
    <Select label={label} value={form[key]} options={options} onChange={v => set(key, v)} />
  const numeric = (label: string, key: keyof Form, min?: number, max?: number) => <Field label={label}>
    <input className={input} type="number" step="any" min={min} max={max} required value={form[key]} onChange={e => set(key, e.target.value)} />
  </Field>
  const condition = study === 'conditional' || study === 'strategy'
  const percentile = form.mode === 'percentile'
  const reconstructedAvailable = study === 'conditional' && (!form.validation_start || form.validation_mode === 'fixed')
  const { cot: _, ...verifiedIndicators } = indicators
  const marketAnalogs = study === 'analogs' && form.analog_comparison === 'market'
  const selectedFeatures = form.features.split(',').filter(Boolean)
  const analogFeatures = {
    inventory: 'Weekly inventory change',
    seasonal: 'Deviation from 5-year seasonal average',
    curve: 'Front minus second futures close',
    ...(form.market === 'CL' ? { positioning: 'Managed-money net futures position' } : {}),
    volatility: '20-session realized futures volatility',
  }
  const requiresRetrospective = crossRequiresRetrospective(study, form)
  const canRun = !loading && (!marketAnalogs || selectedFeatures.length >= 2) && !requiresRetrospective
  return <div className="space-y-4">
    <PageHeader
      eyebrow="Overview"
      title="QuantLab"
      subtitle="Evaluate historical conditions, release reactions, cross-market relationships and trade rules using stored market and publication data."
    />
    <ul className="grid gap-3 sm:grid-cols-3">
      {tools.map(([to, title, text]) => <li key={to} className="rounded-panel border border-edge bg-panel p-panel">
        <Link className={`${link} text-sm font-medium`} to={to}>{title}</Link>
        <p className="mt-0.5 text-xs text-muted">{text}</p>
      </li>)}
    </ul>
    <nav aria-label="Related studies" className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
      <Link className={link} to="/event-studies">Intraday WPSR studies</Link>
      <Link className={link} to="/macro/event-studies">Fed and economic release studies</Link>
      <Link className={link} to="/signals/research">Candidate signal research</Link>
      <Link className={link} to="/model/features">Feature explorer</Link>
      <Link className={link} to="/desk/research/positioning-studies">Positioning studies</Link>
    </nav>
    <div className="flex flex-wrap gap-2" aria-label="Study type">
      {(Object.entries(modes) as Array<[Mode, string]>).map(([mode, label]) =>
        <button
          key={mode}
          type="button"
          aria-pressed={study === mode}
          onClick={() => choose(mode)}
          className={`rounded border px-3 py-2 text-sm ${study === mode ? 'border-accent/50 bg-accent/10 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}
        >
          {label}
        </button>)}
    </div>
    <StudyPanel title={modes[study]}>
      {study === 'conditional' ? <div className="flex flex-wrap gap-2">
        {presets.map(({ title, ...preset }) => <button
          key={title}
          type="button"
          className="rounded border border-edge px-2 py-1 text-xs text-muted hover:text-accent-text"
          onClick={() => {
            const next = { ...form, ...preset }
            setForm(next)
            setSubmission({ study, form: next })
          }}
        >{title}</button>)}
      </div> : null}
      <form className="flex flex-wrap items-end gap-3" onSubmit={run}>
        {study === 'analogs' ? <>
          <Select label="Compare by" value={form.analog_comparison}
            options={{ release: 'Single release metric', market: 'Multiple market features' }}
            onChange={analog_comparison => setForm(f => ({ ...f, analog_comparison, market: f.indicator === 'gas' ? 'NG' : 'CL', target_date: '' }))} />
          {marketAnalogs ? <Select label="Instrument" value={form.market} options={{ CL: markets.CL, NG: markets.NG }}
            onChange={market => setForm(f => ({ ...f, market, target_date: '', features: f.features.split(',').filter(key => key !== 'positioning' || market === 'CL').join(',') }))} />
            : <Select label="Release and market" value={form.indicator}
              options={{ crude: 'EIA crude inventories · WTI (CL)', gas: 'EIA natural gas storage · NG' }}
              onChange={indicator => setForm(f => ({ ...f, indicator, market: indicator === 'gas' ? 'NG' : 'CL', target_date: '' }))} />}
          {marketAnalogs ? <fieldset className="min-w-0 w-full">
            <legend className="mb-1 text-xs text-muted">Market features (choose 2–4)</legend>
            <div className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
              {Object.entries(analogFeatures).map(([key, label]) => {
                const checked = selectedFeatures.includes(key)
                return <label key={key} className="flex items-center gap-1.5">
                  <input type="checkbox" checked={checked} disabled={!checked && selectedFeatures.length >= 4}
                    onChange={e => set('features', (e.target.checked ? [...selectedFeatures, key] : selectedFeatures.filter(item => item !== key)).join(','))} />
                  {label}
                </label>
              })}
            </div>
          </fieldset> : null}
        </> : select('Instrument', 'market', study === 'cl_options' ? { CL: markets.CL } : study === 'cross' ? crossMarkets : markets)}
        {study === 'cross' ? <>
          {select(
            'Compare with',
            'other',
            crossMarkets
          )}
          {select(
            'Rolling window',
            'window',
            {
              20: '20 intervals',
              60: '60 intervals',
              120: '120 intervals'
            }
          )}
        </> : null}
        {study === 'events' ? select('Release', 'event', eventTypes) : null}
        {study === 'events' || study === 'cross' ? select('Pricing', 'price_provenance', {
          strict: 'Strict point-in-time', retrospective: 'Retrospective',
        }) : null}
        <Field label={study === 'analogs' ? 'Search from' : 'From'}><input type="date" className={input} value={form.start} onChange={e => set('start', e.target.value)} /></Field>
        <Field label={study === 'analogs' ? 'As of (optional)' : 'Through'}><input type="date" className={input} min={form.start || undefined} value={form.end} onChange={e => set('end', e.target.value)} /></Field>
        {study === 'analogs' ? <>
          <Field label="Target availability date (optional)"><input type="date" className={input} min={form.start || undefined}
            max={form.end || undefined} value={form.target_date} onChange={e => set('target_date', e.target.value)} /></Field>
          {select('Forward horizon', 'horizon', horizons)}
        </> : null}
        {study === 'cl_options' ? <Field label="Holdout starts (optional)">
          <input type="date" className={input} min={form.start || undefined} max={form.end || undefined}
            value={form.validation_start} onChange={e => set('validation_start', e.target.value)} />
        </Field> : null}
        {condition ? <>
          <Select label="Indicator"
            value={form.indicator === 'cot' && !reconstructedAvailable ? 'momentum' : form.indicator}
            options={reconstructedAvailable ? indicators : verifiedIndicators}
            onChange={value => set('indicator', value)} />
          {form.indicator.startsWith('gfs_') ? select('Forecast region', 'forecast_region', forecastRegions) : null}
          {select('Comparison basis', 'mode', { threshold: 'Indicator value', percentile: 'Trailing percentile' })}
          {select('Entry condition', 'op', { below: 'At or below', above: 'At or above' })}
          {numeric('Threshold', 'threshold', percentile ? 0 : undefined, percentile ? 100 : undefined)}
          {select(study === 'strategy' ? 'Maximum hold' : 'Forward horizon', 'horizon', horizons)}
        </> : null}
        {study === 'strategy' ? <>
          {select('Direction', 'side', { long: 'Long', short: 'Short' })}
          {numeric('Cost per side (bp)', 'bps', 0, 1000)}
          {select('Exit condition', 'exit_op', { hold: 'Hold for the selected period', below: 'Indicator at or below', above: 'Indicator at or above' })}
          {form.exit_op !== 'hold' ? numeric('Exit threshold', 'exit_threshold', percentile ? 0 : undefined, percentile ? 100 : undefined) : null}
        </> : null}
        {condition ? <details className="min-w-0 w-full space-y-3 rounded border border-edge px-3 py-2 text-xs">
          <summary className="cursor-pointer text-muted">Validation{study === 'conditional' ? ' and horizon comparisons' : ''}{form.validation_start ? ` · starts ${form.validation_start}` : ''}</summary>
          <div className="flex flex-wrap items-end gap-3">
            <Field label="Validation starts"><input type="date" className={input} min={form.start || undefined} max={form.end || undefined}
              value={form.validation_start} onChange={e => set('validation_start', e.target.value)} /></Field>
            {form.validation_start && study === 'conditional' ? select('Validation method', 'validation_mode', {
              fixed: 'Fixed condition', walk_forward: 'Fixed condition and walk-forward forecast',
            }) : null}
          </div>
          <p className="text-muted">Use the development period to choose the rule, then keep it fixed when checking validation. Leave the date blank to explore the full period.</p>
          {study === 'conditional' ? <fieldset className="flex min-w-0 flex-wrap items-center gap-3 text-muted">
            <legend className="mb-1">Additional horizons in the same comparison family</legend>
            {Object.entries(horizons).filter(([h]) => h !== form.horizon).map(([h, label]) => {
              const selected = form.family_horizons.split(',').filter(Boolean)
              return <label key={h} className="flex items-center gap-1">
                <input type="checkbox" checked={selected.includes(h)} onChange={event => set('family_horizons', (
                  event.target.checked ? [...selected, h] : selected.filter(item => item !== h)
                ).join(','))} />{label}
              </label>
            })}
          </fieldset> : null}
        </details> : null}
        <button type="submit" className="rounded border border-accent/50 bg-accent/10 px-4 py-1.5 text-sm font-medium text-accent-text disabled:opacity-50" disabled={!canRun}>Run study</button>
        <button type="submit" value="save" className="rounded border border-edge px-4 py-1.5 text-sm text-muted hover:text-foreground disabled:opacity-50" disabled={!canRun}>Run and save</button>
      </form>
      {reconstructedAvailable ? <label className="flex items-center gap-2 text-xs text-amber">
        <input type="checkbox" checked={form.exploratory === '1'} onChange={e => {
          const checked = e.target.checked
          setForm(f => ({ ...f, exploratory: checked ? '1' : '0', indicator: !checked && f.indicator === 'cot' ? 'momentum' : f.indicator }))
        }} />
        Include historical values that may contain revisions and release dates inferred from publisher schedules
      </label> : null}
      {condition ? <p className="text-xs text-muted">Entry uses the first close dated after the signal. Percentiles require observations on at least 26 distinct signal dates, 1 to 1,095 days before the current signal.</p> : null}
      {study === 'strategy' ? <p className="text-xs text-muted">One futures position at a time with daily exposure reset and costs on entry, exit and each roll leg. This simulator uses underlying futures.</p> : null}
      {study === 'cl_options' ? <p className="text-xs text-muted">The default holdout uses the last third of eligible capture dates. Every run includes the 1-, 3- and 5-session tests.</p> : null}
      {requiresRetrospective ? <p className="text-xs text-amber">This pair requires retrospective pricing. Strict pricing is available for listed futures pairs.</p> : null}
      {study === 'analogs' ? <p className="text-xs text-muted">Leave the target blank to use the latest eligible release as of the selected date.</p> : null}
    </StudyPanel>
    <SavedRuns generation={savedGeneration} onOpen={id => setSubmission({ id })} loading={loading} />
    {loading ? <p className="text-sm text-muted" role="status">Reading historical observations…</p> : null}
    {error ? <p className="rounded border border-amber/40 p-3 text-sm text-amber" role="alert">{error}</p> : null}
    {study === 'cl_options' ? <ClOptionsCoverage
      key={displayed?.id ?? 'latest'}
      id={displayed?.result.study === 'cl_options' ? displayed.id : undefined}
      form={form}
      disabled={loading}
      onRerun={acceptRerun}
    /> : null}
    {displayed?.obsoleteReasons?.length ? <div className="rounded border border-amber/40 p-3 text-sm text-amber" role="status">
      <strong>Obsolete methodology</strong>
      <ul className="list-disc pl-5">{displayed.obsoleteReasons.map(reason => <li key={reason}>{reason}</li>)}</ul>
      <p>Run a new study to use the corrected availability rules and save it as a new result.</p>
    </div> : null}
    {displayed?.id && !displayed.obsoleteReasons?.length ? <SavedRunActions key={displayed.id} id={displayed.id} /> : null}
    {displayed ? <ResultPanel key={completed} result={displayed.result} form={displayed.form} /> : null}
    <p className="text-xs text-muted">Historical futures returns use changes within the held contract. Coverage depends on stored bars and publication records.</p>
  </div>
}
