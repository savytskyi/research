import { storePreference } from '../../../lib/browserPreferences.ts'
import { useEffect, useMemo, useRef, useState } from 'react'
import { ErrorState, LoadingState } from '../../../components/LoadingState.tsx'
import { PageHeader } from '../../../components/PageHeader.tsx'
import { useApi } from '../../../hooks/useApi.ts'
import { postJson } from '../../../lib/http.ts'
import type { InstrumentChoice } from '../../../lib/instrumentSelection.ts'
import { words } from '../../../lib/optionsResearch.ts'
import { defaults, loadSetup, modeName, scanPreset, scanStream, type InstrumentResult, type Progress,
  type ScanKind, type Settings, type Setup } from './data.ts'
import { action, Field, input, ScanSettings } from './ScanSettings.tsx'
import { ScanResults } from './ScanResults.tsx'

const titles: Record<ScanKind, string> = { strategy: 'Strategy Finder', margin: 'Margin Comparison' }
const subtitles: Record<ScanKind, string> = {
  strategy: 'Screen listed options for strategy candidates and compare capital requirements.',
  margin: 'Find short puts and calls by expiration and delta, then compare broker margin previews.'
}
type Preset = { name: string; settings: Settings }
type Preferences = { settings: Settings; presets: Preset[] }
type Run = {
  id: string; total: number; brokers: string[]; selectedModes: string[]; side: string
  state: 'starting' | 'running' | 'stopping' | 'complete' | 'cancelled' | 'failed'
  progress?: Progress; error?: string; ranking: string; resultLimit: number | ''
}

function readPreferences(key: string, initial: Settings): Preferences {
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? 'null') as Preferences | null
    if (saved && saved.settings && Array.isArray(saved.presets)) return {
      settings: { ...initial, ...saved.settings }, presets: saved.presets
    }
  } catch {
    // A missing or unreadable local preference falls back to the current defaults.
  }
  return { settings: initial, presets: [] }
}

function SetupAndResults({ kind, setup: initialSetup }: { kind: ScanKind; setup: Setup }) {
  const [discovered, setDiscovered] = useState<InstrumentChoice[]>([])
  const setup = useMemo(() => ({ ...initialSetup, instruments: [...initialSetup.instruments, ...discovered] }), [initialSetup, discovered])
  const key = `options.${kind}.v1`
  const initial = useMemo(() => defaults(initialSetup, kind), [initialSetup, kind])
  const [preferences, setPreferences] = useState(() => readPreferences(key, initial))
  const [instrumentBusy, setInstrumentBusy] = useState(false)
  const [storageError, setStorageError] = useState(false)
  const [presetName, setPresetName] = useState('')
  const [pickedPreset, setPickedPreset] = useState('')
  const [run, setRun] = useState<Run>()
  const [results, setResults] = useState<InstrumentResult[]>([])
  const [cancelError, setCancelError] = useState('')
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])
  const { settings, presets } = preferences
  const knownModes = settings.strategies.filter(id => setup.modes.some(mode => mode.id === id))
  const brokers = settings.marginMode === 'theoretical' ? [] : setup.brokers.filter(id => settings.brokers.includes(id))
  const busy = run?.state === 'starting' || run?.state === 'running' || run?.state === 'stopping'
  const canRun = settings.instruments.length > 0 && setup.providers.includes(settings.provider) &&
    (kind === 'margin' || knownModes.length > 0) && (settings.marginMode === 'theoretical' || brokers.length > 0)

  function save(next: Preferences) {
    setPreferences(next)
    try {
      storePreference(key, JSON.stringify(next))
      setStorageError(false)
    } catch { setStorageError(true) }
  }
  function change(patch: Partial<Settings>) {
    save({ presets, settings: { ...settings, ...patch } })
  }
  async function start() {
    if (controller.current || instrumentBusy || !canRun) return
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('')
    const active = new AbortController()
    controller.current = active
    const current: Run = {
      id, total: settings.instruments.length, brokers, selectedModes: knownModes, side: settings.side,
      ranking: settings.ranking, resultLimit: settings.resultLimit, state: 'starting'
    }
    setRun(current)
    setResults([])
    setCancelError('')
    function update(patch: Partial<Run>) {
      if (!active.signal.aborted) setRun(run => run?.id === id ? { ...run, ...patch } : run)
    }
    try {
      await scanStream(id, kind, scanPreset({ ...settings, strategies: knownModes }, kind, brokers), active.signal,
        () => update({ state: 'running' }), event => {
          if (event.type === 'instrument') setResults(rows => [...rows, event.result])
          else if (event.type === 'progress') update({ progress: event })
          else if (event.type === 'end') update({ state: event.status })
        })
    } catch (error) {
      update({ state: 'failed', error: error instanceof Error ? error.message : 'The Options scan failed.' })
    } finally {
      if (controller.current === active) controller.current = null
    }
  }

  async function cancel() {
    if (!run || run.state !== 'running') return
    setRun({ ...run, state: 'stopping' })
    setCancelError('')
    try {
      await postJson('/api/options/research/scan-cancel', { id: run.id })
    } catch {
      setRun(current => current?.id === run.id && current.state === 'stopping' ? { ...current, state: 'running' } : current)
      setCancelError('Cancellation could not be sent. Try again.')
    }
  }

  const progress = run?.progress
  const symbol = progress?.instrument ? setup.instruments.find(item => item.key === progress.instrument)?.symbol ??
    progress.instrument.replace(/^future:/, '').replace(':', ' ') : ''
  const stage = progress ? words(progress.stage) : 'starting'
  const finishedText = run?.state === 'complete' ? 'Scan complete' : run?.state === 'cancelled' ? 'Scan cancelled'
    : run?.state === 'failed' ? 'Scan failed' : run?.state === 'stopping' ? 'Cancelling scan' : `Scan ${stage}`
  const restore = () => {
    save({ presets, settings: initial })
    setPickedPreset('')
  }
  return <>
    <form className="space-y-2" onSubmit={event => {
      event.preventDefault()
      void start()
    }} onInvalid={event => {
      if (!(event.target instanceof HTMLElement)) return
      let disclosure = event.target.closest('details')
      while (disclosure) {
        disclosure.open = true
        disclosure = disclosure.parentElement?.closest('details') ?? null
      }
    }}>
      <fieldset disabled={busy || instrumentBusy} className="space-y-2">
        <ScanSettings setup={setup} settings={settings} defaults={initial} change={change} kind={kind} onInstrumentBusy={setInstrumentBusy}
          onDiscovered={rows => { if (rows.length) setDiscovered(previous => [...previous, ...rows]) }} />
        <div className="flex flex-wrap items-end gap-2">
          <Field label="Saved preset"><select className={input} value={pickedPreset} onChange={event => {
            const name = event.target.value
            setPickedPreset(name)
            const item = presets.find(preset => preset.name === name)
            if (item) {
              save({ presets, settings: { ...initial, ...item.settings } })
              setPresetName(name)
            }
          }}>
            <option value="">Select preset</option>{presets.map(item => <option key={item.name}>{item.name}</option>)}
          </select></Field>
          <Field label="Preset name"><input className={input} value={presetName} maxLength={70} onChange={event => setPresetName(event.target.value)} /></Field>
          <button type="button" className={action} disabled={!presetName.trim()} onClick={() => {
            const name = presetName.trim()
            save({ settings, presets: [...presets.filter(item => item.name !== name), { name, settings }] })
            setPickedPreset(name)
          }}>{presets.some(item => item.name === presetName.trim()) ? 'Update preset' : 'Save preset'}</button>
          <button type="button" className={action} disabled={!pickedPreset} onClick={() => {
            save({ settings, presets: presets.filter(item => item.name !== pickedPreset) })
            setPickedPreset('')
            setPresetName('')
          }}>Delete preset</button>
          <button type="button" className={action} onClick={restore}>Restore defaults</button>
        </div>
      </fieldset>
      <div className="flex flex-wrap items-center gap-2 border-y border-edge py-2">
        <button type="submit" className={`${action} bg-accent/10 font-semibold`} disabled={busy || instrumentBusy || !canRun}>
          {kind === 'margin' ? 'Compare margin' : 'Run scan'}
        </button>
        {busy && <button type="button" className={action} disabled={run?.state !== 'running'} onClick={() => void cancel()}>Cancel scan</button>}
        <span className="text-xs text-muted">{settings.instruments.length} instruments{kind === 'strategy' ? ` · ${knownModes.length} strategies and diagnostics` : ''}</span>
        {!busy && !canRun && <span className="text-xs text-amber">Select instruments and the required strategies or brokers to start.</span>}
        {storageError && <p role="status" className="text-xs text-amber">Browser storage is unavailable. Changes last until you leave this page.</p>}
      </div>
    </form>
    {run && <>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs" role="status">
        <span className={run.state === 'failed' ? 'text-amber' : 'font-medium'}>{finishedText}</span>
        <span className="text-muted">{results.length} / {run.total} instruments</span>
        {busy && <>
          <progress className="h-1.5 w-28 accent-accent" aria-label="Instruments processed" value={results.length} max={run.total} />
          {symbol && <span className="text-muted">{symbol}{progress?.strategy ? ` · ${modeName(progress.strategy)}` : ''}</span>}
        </>}
        {run.state !== 'complete' && results.length > 0 && <span className="text-muted">Partial results</span>}
      </div>
      {(run.error || cancelError) && <p className="text-sm text-amber" role="alert">{run.error || cancelError}</p>}
      <ScanResults key={run.id} results={results} setup={setup} kind={kind} brokers={run.brokers} selectedModes={run.selectedModes} side={run.side}
        initialRanking={run.ranking} resultLimit={run.resultLimit} />
    </>}
  </>
}

export function OptionsScanPage({ kind }: { kind: ScanKind }) {
  const [retry, setRetry] = useState(0)
  const { data, error, loading } = useApi(loadSetup, [], { refreshKey: retry })
  return <div className="min-w-0 space-y-3">
    <PageHeader eyebrow="Options" title={titles[kind]} subtitle={subtitles[kind]} />
    {loading && <LoadingState compact label="Loading scan setup…" />}
    {error && <ErrorState message={error} context="Options scan setup" retry={() => setRetry(value => value + 1)} />}
    {data && <SetupAndResults key={kind} setup={data} kind={kind} />}
  </div>
}
