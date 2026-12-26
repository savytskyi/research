import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { shareUnchanged } from '../lib/pulseShare'
import type { MarketPulseResponse, PulseHorizon } from '../../shared/types/marketPulse'

export type PulseSummary = {
  /** The summary to show: the fresh one once it arrived, else the last-known-good one, else null. */
  data: MarketPulseResponse | null
  /** `data` is the last-known-good summary, not this page load's fresh computation. */
  stale: boolean
  /** A fresh summary for this horizon is still being computed. */
  refreshing: boolean
  /** The fresh computation failed (the last-known-good summary, if any, stays). */
  error: string | null
  /** Neither a fresh nor a last-known-good summary is available yet. */
  loading: boolean
}

type State = { horizon: PulseHorizon; fresh: MarketPulseResponse | null; cached: MarketPulseResponse | null; error: string | null; done: boolean }

/**
 * Market Pulse summary with stale-while-revalidate: the last-known-good summary of the selected horizon
 * shows at once, the fresh one replaces it in one step when it arrives, and a failed refresh keeps the old one with
 * its error. State is per horizon: a summary of another horizon is never shown, not even while switching.
 */
export function useMarketPulse(horizon: PulseHorizon): PulseSummary {
  const [state, setState] = useState<State>(() => ({ horizon, fresh: null, cached: null, error: null, done: false }))
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setState({ horizon, fresh: null, cached: null, error: null, done: false })
    const update = (patch: (current: State) => Partial<State>) => {
      if (!signal.aborted) setState(current => current.horizon === horizon ? { ...current, ...patch(current) } : current)
    }
    api.marketPulseCached(horizon, signal)
      // A cached summary never replaces a fresh one that arrived first, and must be of this horizon.
      .then(body => update(() => ({ cached: body.pulse && body.pulse.horizon === horizon ? body.pulse : null })))
      .catch(() => undefined)  // no last-known-good summary: the fresh request decides
    api.marketPulse(horizon, signal)
      .then(pulse => update(current => ({ fresh: current.cached ? shareUnchanged(current.cached, pulse) : pulse, error: null, done: true })))
      .catch((reason: unknown) => update(() => ({ error: reason instanceof Error ? reason.message : 'Could not load data', done: true })))
    return () => controller.abort()
  }, [horizon])
  const current = state.horizon === horizon ? state : { horizon, fresh: null, cached: null, error: null, done: false }
  const data = current.fresh ?? current.cached
  return { data, stale: !current.fresh && !!current.cached, refreshing: !current.done, error: current.error,
    loading: !data && !current.done }
}

