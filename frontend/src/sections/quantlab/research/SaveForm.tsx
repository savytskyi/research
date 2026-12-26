import { useState } from 'react'
import { button, field, link, panel } from '../../../components/ResearchControls'
import { Link } from 'react-router-dom'
import type { ResearchResult } from '../../../lib/quantlabResearch.ts'
import { describeConfig } from './Results'
import { createSaved, savedParts } from './savedApi.ts'

export function SaveForm({ result, onClose }: { result: ResearchResult; onClose: () => void }) {
  const [name, setName] = useState(() => describeConfig(result.config).slice(0, 120))
  const [state, setState] = useState<{ saved?: boolean; busy?: boolean; error?: string }>({})
  if (state.saved) return <p role="status" className={`${panel} flex flex-wrap gap-3 text-xs`}>Saved. <Link className={link} to="/quantlab/saved">Open saved research</Link></p>
  return <form className={`${panel} flex flex-wrap items-end gap-3`} onSubmit={event => {
    event.preventDefault()
    setState({ busy: true })
    createSaved(name, ...savedParts(result)).then(() => setState({ saved: true }),
      (reason: unknown) => setState({ error: reason instanceof Error ? reason.message : 'Could not save' }))
  }}>
    <label className="grid min-w-0 flex-1 basis-72 gap-1 text-xs text-muted">Name
      <input className={field} value={name} maxLength={120} required autoFocus onChange={event => setName(event.target.value)} /></label>
    <button type="submit" className={button} disabled={state.busy || !name.trim()}>Save configuration</button>
    <button type="button" className={button} onClick={onClose}>Close</button>
    {state.error ? <p role="alert" className="w-full text-xs text-amber">{state.error}</p> : null}
    <p className="w-full text-xs text-muted">Saves the configuration, cutoff and result hash. Prices and results are not copied.</p>
  </form>
}
