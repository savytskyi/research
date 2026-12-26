import { fetchJson } from '../../lib/http.ts'
import { withBase } from '../../lib/basePath.ts'
import { useState } from 'react'
import { quantLabModes as modes, type QuantLabMode as Mode } from '../../lib/quantlab'

import { useApi } from '../../hooks/useApi'
import { loadSavedStudies, savedQuery } from './savedStudyApi'
import { StudyTable } from './StudyTable'
import { crossMarkets } from './instruments'

const link = 'text-accent-text hover:underline'

type SavedStudiesProps = { generation: number; onOpen: (id: string) => void; loading: boolean }

export function SavedRuns({ generation, onOpen, loading }: SavedStudiesProps) {
  const [open, setOpen] = useState(false)
  return <details className="space-y-3 rounded-lg border border-edge bg-panel p-4" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer text-sm font-semibold text-foreground">Saved studies</summary>
    {open ? <SavedStudyList generation={generation} onOpen={onOpen} loading={loading} /> : null}
  </details>
}

function SavedStudyList({ generation, onOpen, loading }: SavedStudiesProps) {
  const { data, error, loading: pending } = useApi(loadSavedStudies, [generation])
  if (error) return <p className="text-sm text-amber" role="alert">{error}</p>
  if (pending) return <p className="text-sm text-muted" role="status">Reading saved studies…</p>
  if (!data) return null
  return <StudyTable paginate headers={['Study', 'Instrument', 'Period', 'Saved', '']}
      rows={data.runs.map(({ id, created_at, parameters, obsolete }) => [
        <>{modes[parameters.study as Mode] ?? parameters.study}{obsolete ? <span className="ml-2 text-amber">Obsolete methodology</span> : null}</>,
        crossMarkets[parameters.market as keyof typeof crossMarkets] ?? parameters.market,
        [parameters.start, parameters.end].filter(Boolean).join(' to '),
        new Date(created_at).toLocaleString(),
        <button type="button" className={link} disabled={loading} onClick={() => onOpen(id)}>Open study</button>,
      ])} />
}

export function SavedRunActions({ id }: { id: string }) {
  const [status, setStatus] = useState('')
  const [busy, setBusy] = useState(false)
  const verify = async () => {
    setBusy(true)
    setStatus('')
    try {
      const result = await fetchJson<{ replay: { matches: boolean } }>(savedQuery(id, true), {
        cache: 'no-store', failure: 'Replay could not be verified',
      })
      setStatus(result.replay.matches ? 'Replay matches the saved result.' : 'Replay differs from the saved result.')
    } catch (error) {
      setStatus(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }
  return <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-edge bg-panel p-3 text-xs">
    <span className="text-muted">Saved study <span className="font-mono">{id}</span></span>
    <a className={link} download={`quantlab-${id}.json`} href={withBase(savedQuery(id))}>Download inputs and result</a>
    <button className={link} type="button" disabled={busy} onClick={() => void verify()}>{busy ? 'Verifying replay…' : 'Verify replay'}</button>
    {status ? <span className="text-muted" role="status">{status}</span> : null}
  </div>
}
