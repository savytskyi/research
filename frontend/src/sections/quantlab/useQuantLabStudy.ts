import { useEffect, useState } from 'react'
import { fetchJson, postJson } from '../../lib/http'
import { quantLabInitial as initial, quantLabParameters, quantLabSavedForm, type QuantLabForm as Form, type QuantLabMode as Mode } from '../../lib/quantlab'
import { markets } from './instruments'
import { savedPath, savedQuery, type OpenedRun } from './savedStudyApi'
import type { Result } from './types'

type Submission = { study: Mode; form: Form; save?: boolean } | { id: string }
type Displayed = { result: Result; form: Form; id?: string; obsoleteReasons?: string[] }

export function crossRequiresRetrospective(study: Mode, form: Form) {
  return study === 'cross' && form.price_provenance === 'strict'
    && (!Object.hasOwn(markets, form.market) || !Object.hasOwn(markets, form.other))
}

export function useQuantLabStudy(initialStudy: Mode) {
  const [study, setStudy] = useState<Mode>(initialStudy)
  const [form, setForm] = useState<Form>(initial)
  const [submission, setSubmission] = useState<Submission | null>(initialStudy === 'cl_options' ? null : { study: initialStudy, form: initial })
  const [completed, setCompleted] = useState(0)
  const [savedGeneration, setSavedGeneration] = useState(0)
  const [displayed, setDisplayed] = useState<Displayed | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(initialStudy !== 'cl_options')
  const set = (key: keyof Form, value: string) => setForm(f => ({ ...f, [key]: value }))
  const choose = (mode: Mode) => {
    if (mode === study) return
    const next = { ...form, market: mode !== 'cross' && !Object.hasOwn(markets, form.market) ? 'CL' : form.market }
    if (mode === 'cl_options') {
      next.market = 'CL'
      next.validation_start = ''
    }
    if (mode === 'cross' && next.market === next.other) next.other = next.market === 'CL' ? 'NG' : 'CL'
    if (mode === 'strategy') {
      next.exploratory = '0'
      if (next.indicator === 'cot') next.indicator = 'momentum'
    }
    if (mode === 'analogs') {
      next.indicator = next.indicator === 'gas' ? 'gas' : 'crude'
      next.market = next.indicator === 'gas' ? 'NG' : 'CL'
      next.analog_comparison = 'release'
      next.features = ''
    }
    setStudy(mode)
    setForm(next)
    setSubmission(mode === 'cl_options' || crossRequiresRetrospective(mode, next) ? null : { study: mode, form: next })
  }
  useEffect(() => {
    if (!submission) {
      setDisplayed(null)
      setError('')
      setLoading(false)
      return
    }
    const controller = new AbortController()
    const signal = controller.signal
    setLoading(true)
    setError('')
    setDisplayed(null)
    const load = async () => {
      if ('id' in submission) {
        const run = await fetchJson<OpenedRun>(savedQuery(submission.id), { signal, cache: 'no-store', failure: 'Saved study could not be opened' })
        const restored = quantLabSavedForm(run.parameters, run.result.study)
        if (!signal.aborted) {
          setStudy(run.result.study)
          setForm(restored)
          setDisplayed({ result: run.result, form: restored, id: run.id, obsoleteReasons: run.obsolete_reasons })
        }
      } else {
        const params = quantLabParameters(submission.study, submission.form)
        if (submission.save) {
          const run = await postJson<Pick<OpenedRun, 'id' | 'result'>>(savedPath, params, {
            signal, cache: 'no-store', failure: 'Study could not be saved',
          })
          if (!signal.aborted) {
            setDisplayed({ result: run.result, form: submission.form, id: run.id })
            setSavedGeneration(n => n + 1)
          }
        } else {
          const result = await fetchJson<Result>(`/api/quantlab?${new URLSearchParams(params)}`, { signal, failure: 'Study could not be loaded' })
          if (!signal.aborted) setDisplayed({ result, form: submission.form })
        }
      }
      if (!signal.aborted) setCompleted(n => n + 1)
    }
    load().catch(error => {
      if (!signal.aborted) setError(error instanceof Error ? error.message : String(error))
    }).finally(() => { if (!signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [submission])

  const acceptRerun = (run: OpenedRun) => {
    const restored = quantLabSavedForm(run.parameters, run.result.study)
    setForm(restored)
    setDisplayed({ result: run.result, form: restored, id: run.id, obsoleteReasons: run.obsolete_reasons })
    setSavedGeneration(n => n + 1)
    setCompleted(n => n + 1)
  }

  return { study, form, setForm, set, choose, setSubmission, acceptRerun, completed, displayed, error, loading, savedGeneration }
}
