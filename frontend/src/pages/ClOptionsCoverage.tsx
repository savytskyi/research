import { useState } from 'react'
import { fetchJson, postJson } from '../lib/http'
import { quantLabParameters, type QuantLabForm } from '../lib/quantlab'
import { clOptionsMetricLabels, type ClOptionsResult } from './ClOptionsResults'

type Row = {
  expiry: string; horizon: number; regime: string; metric: keyof typeof clOptionsMetricLabels
  eligible: number; independent: number; new_eligible: number | null; new_independent: number | null; ready: boolean
}
type Coverage = {
  id: string | null; last_study_at: string | null; start: string; end: string; validation_start: string; refreshed_from: string
  eligible: number; new_eligible: number | null; minimum: number; minimum_training: number
  ready: boolean; can_rerun: boolean; previous_exposure_method?: boolean; rows: Row[]
}
type SavedStudy = { id: string; created_at: string; parameters: Record<string, string>; result: ClOptionsResult }

const path = '/api/quantlab/cl-options'
const action = 'rounded border border-edge px-3 py-1.5 text-sm text-foreground hover:border-accent disabled:opacity-50'

export function ClOptionsCoverage({ id, form, disabled, onRerun }: {
  id?: string; form: QuantLabForm; disabled: boolean; onRerun: (run: SavedStudy) => void
}) {
  const [coverage, setCoverage] = useState<Coverage | null>(null)
  const [busy, setBusy] = useState<'coverage' | 'rerun' | null>(null)
  const [error, setError] = useState('')
  const [group, setGroup] = useState('monthly:1:all')

  async function check(studyId = id) {
    setBusy('coverage')
    setError('')
    try {
      const params = new URLSearchParams(studyId ? { id: studyId } : quantLabParameters('cl_options', form))
      setCoverage(await fetchJson<Coverage>(`${path}/coverage?${params}`, { cache: 'no-store' }))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setBusy(null)
    }
  }

  async function rerun(studyId: string) {
    setBusy('rerun')
    setError('')
    try {
      onRerun(await postJson<SavedStudy>(`${path}/rerun`, { id: studyId }))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setBusy(null)
    }
  }

  const rows = coverage?.rows.filter(row => `${row.expiry}:${row.horizon}:${row.regime}` === group) ?? []
  return <section className="space-y-3 rounded-lg border border-edge bg-panel p-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-sm font-semibold text-foreground">Research coverage</h2>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={action} disabled={disabled || !!busy} onClick={() => void check()}>
          {busy === 'coverage' ? 'Checking…' : 'Check coverage'}
        </button>
        {coverage?.id && coverage.can_rerun && <button type="button" className={action} disabled={disabled || !!busy}
          onClick={() => void rerun(coverage.id!)}>
          {busy === 'rerun' ? 'Rerunning…' : 'Rerun and save'}
        </button>}
      </div>
    </div>
    {error && <p className="text-sm text-amber" role="alert">{error}</p>}
    {coverage && <>
      <dl className="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
        <div><dt className="text-muted">Eligible historical windows</dt><dd>{coverage.eligible.toLocaleString()}</dd></div>
        <div><dt className="text-muted">New eligible windows</dt><dd>{coverage.new_eligible?.toLocaleString() ?? '—'}</dd></div>
        <div><dt className="text-muted">Minimum independent outcomes</dt><dd>{coverage.minimum} holdout · {coverage.minimum_training} forecast training</dd></div>
        <div><dt className="text-muted">Last saved study</dt><dd>{coverage.last_study_at?.slice(0, 10) ?? 'None'}</dd></div>
      </dl>
      <p className="text-sm text-foreground" role="status">{coverage.previous_exposure_method
        ? 'The saved study used earlier exposure matching rules. Rerun to update its gamma, vanna and charm forecasts.'
        : coverage.last_study_at
        ? coverage.ready ? 'Enough additional data for a rerun.' : 'Insufficient additional data to recommend a rerun.'
        : 'Save a study to track additional data and rerun its settings.'}</p>
      <p className="text-xs text-muted">
        {coverage.start} to {coverage.end} · Holdout starts {coverage.validation_start}.
        {coverage.id && !coverage.previous_exposure_method && ` Live coverage refreshed from ${coverage.refreshed_from}. Earlier counts use the saved inputs. A rerun extends the end date through today and keeps the holdout cutoff.`}
      </p>
      <details className="text-sm">
        <summary className="cursor-pointer">Independent holdout outcomes by test</summary>
        <label className="my-2 flex items-center gap-2 text-xs text-muted">Expiry, horizon and IV regime
          <select className={action} value={group} onChange={event => setGroup(event.target.value)}>
            {['monthly', 'weekly'].flatMap(expiry => [1, 3, 5].flatMap(horizon => ['all', 'lower', 'higher'].map(regime => {
              const key = `${expiry}:${horizon}:${regime}`
              return <option key={key} value={key}>{expiry} · {horizon} sessions · {regime} IV</option>
            })))}
          </select>
        </label>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="text-muted"><tr>{['Test', 'Eligible', 'Independent', 'New eligible', 'Independent gain', 'Rerun justified'].map(label =>
              <th className="p-2" key={label} scope="col">{label}</th>)}</tr></thead>
            <tbody>{rows.map(row => <tr key={row.metric} className="border-t border-edge">
              <th className="p-2 font-medium" scope="row">{clOptionsMetricLabels[row.metric]}</th>
              {[row.eligible, row.independent, coverage.id ? row.new_eligible ?? '—' : '—', coverage.id ? row.new_independent ?? '—' : '—',
                coverage.id && !coverage.previous_exposure_method ? row.ready ? 'Yes' : 'No' : '—'].map((value, i) => <td className="p-2 tabular-nums" key={i}>{value}</td>)}
            </tr>)}</tbody>
          </table>
        </div>
      </details>
    </>}
  </section>
}
