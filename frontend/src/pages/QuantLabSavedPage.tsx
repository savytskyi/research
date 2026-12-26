import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ContentPanel } from '../components/ContentPanel'
import { ErrorState, LoadingState, NoData } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { button, field, link } from '../components/ResearchControls'
import { useApi } from '../hooks/useApi'
import { researchLink, utc, type SavedResearch } from '../lib/quantlabResearch.ts'
import { ComparisonView } from '../sections/quantlab/research/Comparison'
import { describeConfig } from '../sections/quantlab/research/Results'
import { createSaved, deleteSaved, loadSaved, renameSaved } from '../sections/quantlab/research/savedApi.ts'

const maxCompared = 4

export default function QuantLabSavedPage() {
  const [revision, setRevision] = useState(0)
  const { data, error, loading } = useApi(loadSaved, undefined, { refreshKey: revision, retainOnError: true })
  const [chosen, setChosen] = useState<string[]>([])
  const [compared, setCompared] = useState<{ items: SavedResearch[]; pinned: boolean }>()
  const [editing, setEditing] = useState<{ id: string; name: string }>()
  const [removing, setRemoving] = useState<string>()
  const [failure, setFailure] = useState<string>()
  const act = (task: Promise<unknown>) => {
    setFailure(undefined)
    void task.then(() => {
      setEditing(undefined)
      setRemoving(undefined)
      setRevision(value => value + 1)
    }, (reason: unknown) => setFailure(reason instanceof Error ? reason.message : 'The change was not saved'))
  }
  const selected = data?.filter(item => chosen.includes(item.id)) ?? []
  return <div className="space-y-4">
    <PageHeader eyebrow="QuantLab" title="Saved Research" subtitle="Configurations with the cutoff and hash of the result they gave. They stay on this installation." />
    {error || failure ? <ErrorState message={(failure ?? error)!} /> : null}
    {loading ? <LoadingState label="Loading saved research…" /> : null}
    {data ? <ContentPanel title="Configurations" subtitle={`Choose up to ${maxCompared} to compare.`} actions={<>
      <button type="button" className={button} disabled={!selected.length} onClick={() => setCompared({ items: selected, pinned: true })}>Reproduce as saved</button>
      <button type="button" className={button} disabled={!selected.length} onClick={() => setCompared({ items: selected, pinned: false })}>{selected.length > 1 ? 'Compare' : 'Run'} with latest data</button>
    </>}>
      {data.length ? <ul>{data.map(item => <li key={item.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-edge/60 py-2 text-xs first:border-0">
        <input type="checkbox" aria-label={`Select ${item.name}`} checked={chosen.includes(item.id)} disabled={!chosen.includes(item.id) && selected.length >= maxCompared}
          onChange={event => setChosen(event.target.checked ? [...chosen, item.id] : chosen.filter(id => id !== item.id))} />
        <div className="min-w-0 flex-1 basis-72">
          {editing?.id === item.id ? <form className="flex flex-wrap gap-2" onSubmit={event => {
            event.preventDefault()
            act(renameSaved(item.id, editing.name))
          }}>
            <input className={`${field} min-w-0 flex-1`} aria-label="New name" maxLength={120} required autoFocus value={editing.name} onChange={event => setEditing({ id: item.id, name: event.target.value })} />
            <button type="submit" className={button}>Rename</button>
            <button type="button" className={button} onClick={() => setEditing(undefined)}>Cancel</button>
          </form> : <>
            <Link className={`${link} break-words text-sm`} to={researchLink(item.config)}>{item.name}</Link>
            <p className="break-words text-muted">{describeConfig(item.config)} · {item.config.instruments.join(', ')}</p>
            <p className="text-muted">Saved {utc(item.created_at)} UTC · data as of {utc(item.provenance.as_of)} UTC · result {item.provenance.result_sha256?.slice(0, 12) ?? '—'}</p>
          </>}
        </div>
        {removing === item.id ? <>
          <span className="text-amber">Delete this configuration?</span>
          <button type="button" className={button} onClick={() => act(deleteSaved(item.id))}>Delete</button>
          <button type="button" className={button} onClick={() => setRemoving(undefined)}>Keep</button>
        </> : <>
          <button type="button" className={link} onClick={() => setEditing({ id: item.id, name: item.name })}>Rename</button>
          <button type="button" className={link} onClick={() => act(createSaved(`${item.name.slice(0, 113)} (copy)`, item.config, item.provenance))}>Duplicate</button>
          <button type="button" className={link} onClick={() => setRemoving(item.id)}>Delete</button>
        </>}
      </li>)}</ul> : <NoData label="Nothing saved yet. Run a study in Signal Research and choose Save." />}
    </ContentPanel> : null}
    {compared ? <ComparisonView key={`${compared.pinned}:${compared.items.map(item => item.id).join()}`} {...compared} onClose={() => setCompared(undefined)} /> : null}
  </div>
}
