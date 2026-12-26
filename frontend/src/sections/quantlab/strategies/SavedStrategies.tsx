import { useState } from 'react'
import { ContentPanel } from '../../../components/ContentPanel'
import { NoData } from '../../../components/LoadingState'
import { button, link } from '../../../components/ResearchControls'
import { horizonLabel, utc } from '../../../lib/quantlabResearch.ts'
import type { SavedStrategy } from '../../../lib/quantlabStrategies.ts'

export function SavedStrategies({ items, open, names, onOpen, onDuplicate, onDelete }: {
  items: SavedStrategy[]; open?: { id: string; version: number }; names: (instrument: string) => string
  onOpen: (item: SavedStrategy, version: number) => void; onDuplicate: (item: SavedStrategy) => void; onDelete: (item: SavedStrategy) => void
}) {
  const [removing, setRemoving] = useState<string>()
  return <ContentPanel title="Saved strategies" subtitle="Saving a changed strategy adds a version. They stay on this installation.">
    {items.length ? <ul>{items.map(item => {
      const latest = item.versions.at(-1)!
      return <li key={item.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-edge/60 py-2 text-xs first:border-0">
        <div className="min-w-0 flex-1 basis-60">
          <button type="button" className={`${link} break-words text-left text-sm`} onClick={() => onOpen(item, latest.version)}>{item.name}</button>
          <p className="text-muted">{names(latest.strategy.instrument)} · {horizonLabel(latest.strategy.timeframe)} · changed {utc(item.updated_at)} UTC</p>
        </div>
        <label className="flex items-center gap-1 text-muted">Version
          <select className="research-control rounded-panel border border-line bg-elevated px-2 text-foreground" value={open?.id === item.id ? open.version : latest.version} onChange={event => onOpen(item, Number(event.target.value))}>
            {[...item.versions].reverse().map(({ version }) => <option key={version} value={version}>{version}</option>)}
          </select></label>
        {removing === item.id ? <>
          <span className="text-amber">Delete every version?</span>
          <button type="button" className={button} onClick={() => onDelete(item)}>Delete</button>
          <button type="button" className={button} onClick={() => setRemoving(undefined)}>Keep</button>
        </> : <>
          <button type="button" className={link} onClick={() => onDuplicate(item)}>Duplicate</button>
          <button type="button" className={link} onClick={() => setRemoving(item.id)}>Delete</button>
        </>}
      </li>
    })}</ul> : <NoData label="Nothing saved yet. Build a strategy and choose Save." />}
  </ContentPanel>
}
