import { useCallback, useEffect, useRef, useState } from 'react'
import { cancelJob, runResearch, type JobRunner, type JobState } from '../../../lib/quantlabResearch.ts'

type State<Result> = { job: JobState<Result> | null; result: Result | null; error: string | null; running: boolean }
const idle = { job: null, result: null, error: null, running: false }

/** One research job at a time. The previous result stays until the next one arrives. A study left behind by
 *  navigation finishes in the background, and asking for it again joins it or reads its cached result. */
export function useJob<Request, Result>(runner: JobRunner<Request, Result>) {
  const [state, setState] = useState<State<Result>>(idle)
  const active = useRef<{ controller: AbortController; id?: string } | null>(null)

  const stop = useCallback(() => {
    const { controller, id } = active.current ?? {}
    active.current = null
    controller?.abort()
    if (id) void cancelJob(id).catch(() => undefined)
  }, [])
  useEffect(() => () => {
    active.current?.controller.abort()
    active.current = null
  }, [])

  const start = useCallback((request: Request) => {
    stop()
    const run: { controller: AbortController; id?: string } = { controller: new AbortController() }
    active.current = run
    setState(previous => ({ ...previous, job: null, error: null, running: true }))
    void runner(request, run.controller.signal, job => {
      run.id = job.id
      if (active.current === run) setState(previous => ({ ...previous, job }))
    }).then(
      result => { if (active.current === run) setState(previous => ({ ...idle, result: result ?? previous.result })) },
      (reason: unknown) => {
        if (active.current !== run) return
        setState(previous => ({ ...previous, job: null, running: false, error: reason instanceof Error ? reason.message : 'The study failed' }))
      },
    ).finally(() => { if (active.current === run) active.current = null })
  }, [runner, stop])

  const cancel = useCallback(() => {
    stop()
    setState(previous => ({ ...previous, job: null, running: false }))
  }, [stop])

  return { ...state, start, cancel }
}

export const useResearchJob = () => useJob(runResearch)
