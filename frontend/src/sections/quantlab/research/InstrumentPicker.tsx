import { useMemo, useState } from 'react'
import { MultiInstrumentSelector } from '../../../components/MultiInstrumentSelector'
import { readEquityPreference, type EquityWatchlist } from '../../../lib/equityPreferences.ts'
import type { InstrumentChoice } from '../../../lib/instrumentSelection.ts'
import type { ResearchInstrument } from '../../../lib/quantlabResearch.ts'

/** The shared instrument selector over the markets with stored bars. */
export function InstrumentPicker({ instruments, selected, onAdd, onRemove }: {
  instruments: ResearchInstrument[]; selected: string[]; onAdd: (ids: string[]) => void; onRemove: (ids: string[]) => void
}) {
  const [lists] = useState(() => readEquityPreference('watchlists', { lists: [] as EquityWatchlist[] }).lists)
  const choices = useMemo<InstrumentChoice[]>(() => instruments.map(item => ({
    key: item.id, id: item.id.replace(/^equity:/, ''), symbol: item.alias ?? item.symbol, name: item.name, venue: item.asset_class,
  })), [instruments])
  return <MultiInstrumentSelector catalog={choices} selected={selected} watchlists={lists.map(item => ({ name: item.name, symbols: item.instruments }))}
    onAdd={rows => onAdd(rows.map(row => row.key))} onRemove={onRemove} />
}
