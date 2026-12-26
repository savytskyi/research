import { fetchJson } from '../lib/http.ts'
import type { Catalog } from '../config/navigation'
import { useEffect, useState } from 'react'
import { useSourceFreshness } from '../hooks/useSourceFreshness'
import { useReadStore } from '../hooks/useChartRead'
import { usePluginChanges } from '../plugins/context'
import { NavShell } from './NavShell'


/** Outstanding manual recovery actions (docs/data-recovery.md), for the navigation badge. */
function useRecoveryActions() {
  const [count, setCount] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    const load = () => fetchJson<{ actions: number }>('/api/recovery/summary', {
      cache: 'no-store', signal: controller.signal,
    }).then((summary) => { if (!controller.signal.aborted && summary) setCount(summary.actions) }).catch(() => {})
    void load()
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      void load()
    }, 60_000)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [])
  return count
}

function useManualAttention() {
  const [count, setCount] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    const load = () => fetchJson<{ attention: number }>('/api/recovery/manual?summary=1', {
      cache: 'no-store', signal: controller.signal,
    }).then(summary => { if (!controller.signal.aborted) setCount(summary.attention) }).catch(() => {})
    const update = (event: Event) => setCount((event as CustomEvent<number>).detail)
    void load()
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      void load()
    }, 60_000)
    window.addEventListener('manual-source-attention', update)
    return () => {
      controller.abort()
      clearInterval(timer)
      window.removeEventListener('manual-source-attention', update)
    }
  }, [])
  return count
}

export function Layout({ catalog, children }: { catalog: Catalog; children: React.ReactNode }) {
  const recoveryActions = useRecoveryActions()
  const manualAttention = useManualAttention()
  const { freshness, reads } = usePluginChanges(useSourceFreshness(), useReadStore())
  const sourceUrl = import.meta.env.VITE_SOURCE_URL
  const content = <>{children}{sourceUrl && <p className="mt-6 text-sm">
    <a className="underline" href={sourceUrl}>Source code (AGPL-3.0-only)</a>
  </p>}</>
  return <NavShell catalog={catalog} freshness={freshness} reads={reads} recoveryActions={recoveryActions} manualAttention={manualAttention}>{content}</NavShell>
}
