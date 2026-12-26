import { useState, type ReactNode } from 'react'
import { MultiInstrumentSelector } from '../../../components/MultiInstrumentSelector.tsx'
import { exactFuture, tickerKey, type InstrumentChoice } from '../../../lib/instrumentSelection.ts'
import { button, field } from '../../../components/ResearchControls.ts'
import { readEquityPreference, type EquityWatchlist } from '../../../lib/equityPreferences.ts'
import { optionTicker } from '../../../lib/optionTicker.ts'
import { optionsResearch, providerName } from '../../../lib/optionsResearch.ts'
import { modeName, type Instrument, type Mode, type Rule, type ScanKind, type Settings, type Setup } from './data.ts'

export const input = `${field} min-w-0 !px-2 !py-1 !text-xs`
export const action = `${button} !px-2.5 !py-1 !text-xs`
const disclosure = 'rounded-md border border-edge bg-panel px-3 py-2'
const summary = 'cursor-pointer text-xs font-medium text-accent-text'
const checks = 'flex flex-wrap gap-x-4 gap-y-1.5'
const check = 'inline-flex items-center gap-1.5 text-xs'
const controlGrid = 'grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5 xl:grid-cols-6'
const toggle = (values: string[], id: string) => values.includes(id) ? values.filter(value => value !== id) : [...values, id]

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="flex min-w-0 flex-col gap-1 text-xs text-muted"><span>{label}</span>{children}</label>
}

function NumberInput({ label, value, onChange, min, max, step = 1, optional = false }: {
  label: string; value: number | ''; onChange: (value: number | '') => void
  min?: number; max?: number; step?: number | 'any'; optional?: boolean
}) {
  return <Field label={label}><input className={input} type="number" value={value}
    min={min} max={max} step={step} required={!optional}
    onChange={event => onChange(event.target.value === '' ? '' : event.target.valueAsNumber)} /></Field>
}

function mergeInstruments(existing: Instrument[], keys: string[]) {
  const prior = new Map(existing.map(item => [item.key, item]))
  return keys.map(key => prior.get(key) ?? { key })
}

function Universe({ setup, settings, change, defaults, onInstrumentBusy, onDiscovered }: {
  setup: Setup; settings: Settings; change: (patch: Partial<Settings>) => void; defaults: Settings
  onInstrumentBusy: (busy: boolean) => void
  onDiscovered: (rows: InstrumentChoice[]) => void
}) {
  const [omitted, setOmitted] = useState<string[]>([])
  const [product, setProduct] = useState(setup.futures[0] ?? '')
  const [delivery, setDelivery] = useState('')
  const [selectionKey, setSelectionKey] = useState('')
  const [lists] = useState(() => readEquityPreference('watchlists', { lists: [] as EquityWatchlist[] }).lists)
  const { instruments } = settings
  const universes = setup.universes ?? []
  const selected = instruments.find(item => item.key === selectionKey) ?? instruments[0]
  const byId = new Map(setup.instruments.map(item => [item.id, item.key]))
  const byKey = new Map(setup.instruments.map(item => [item.key, item]))
  const known = [...byKey.values()]
  const futures = [...new Set([...setup.exact_futures, ...instruments.filter(item => item.key.startsWith('future:')).map(item => item.key)])]
    .map(key => {
      const id = key.slice(7)
      return { key, id, symbol: id.replace(':', ' '), kind: 'future', name: 'Futures delivery',
        providers: [...(setup.futures.includes(id.split(':')[0]) ? ['ibkr'] : []), ...(setup.exact_futures.includes(key) ? ['saxo'] : [])] }
    })
  const legacy = instruments.flatMap(({ key }) => {
    const id = key.split(':')[1]
    const row = optionTicker(id)
    return row && !byKey.has(key) ? [{ key, id, ...row, name: 'US broker discovery', providers: setup.providers }] : []
  })
  const available = [...known, ...futures]
  const keys = instruments.map(item => item.key)
  const symbols = new Map([...available, ...legacy].map(item => [item.key, item.symbol]))
  const unsupported = available.filter(item => keys.includes(item.key) &&
    !item.providers?.some(id => id === settings.provider || id === settings.fallback))
  const update = (next: string[]) => change({ instruments: mergeInstruments(instruments, [...new Set(next)]) })

  function add(rows: InstrumentChoice[]) {
    onDiscovered(rows.filter(row => !byKey.has(row.key) && row.kind !== 'future'))
    // A verified listing replaces its old, synthetic US scan key, including any saved limits.
    const replacements = new Map(legacy.flatMap(row => {
      const matches = rows.filter(item => item.kind === row.kind && tickerKey(item.symbol) === tickerKey(row.symbol))
      return matches.length === 1 ? [[row.key, matches[0].key] as const] : []
    }))
    const prior = instruments.map(item => replacements.has(item.key) ? { ...item, key: replacements.get(item.key)! } : item)
    const next = new Map(prior.map(item => [item.key, item]))
    for (const row of rows) if (!next.has(row.key)) next.set(row.key, { key: row.key })
    change({ instruments: [...next.values()] })
  }

  function addWatchlist(list: EquityWatchlist) {
    const skipped: string[] = []
    const additions = list.instruments.flatMap(id => {
      const row = optionTicker(id)
      if (row && !byId.has(id)) {
        const matches = known.filter(item => item.kind === row.kind && tickerKey(item.symbol) === tickerKey(row.symbol))
        if (matches.length === 1) return [matches[0].key]
        if (matches.length === 0) return [`${row.kind}:${id}`]
      }
      const key = byId.get(id)
      if (key) return [key]
      skipped.push(row?.symbol ?? id)
      return []
    })
    update([...keys, ...additions])
    setOmitted(skipped)
  }

  const edit = (patch: Partial<Instrument>) => change({
    instruments: instruments.map(item => item.key === selected?.key ? { ...item, ...patch } : item)
  })
  return <details className={disclosure}>
    <summary className={summary}>Instruments & watchlists <span className="ml-1 text-muted">· {keys.length} selected</span></summary>
    <div className="mt-2 space-y-3">
      <MultiInstrumentSelector catalog={available} selected={keys} selectionLabels={symbols} onAdd={add}
        onRemove={removed => update(keys.filter(key => !removed.includes(key)))}
        resolveExtra={symbol => exactFuture(symbol, setup.futures)}
        discover={(symbol, signal, conId) => optionsResearch.discoverInstrument('scan', symbol, signal, conId)}
        onBusyChange={onInstrumentBusy} />
      <div className="flex flex-wrap items-end gap-2">
        {lists.length > 0 && <Field label="Add watchlist"><select className={input} value="" onChange={event => {
          const list = lists.find(item => item.name === event.target.value)
          if (list) addWatchlist(list)
        }}>
          <option value="">Equity watchlists</option>
          {lists.map(list => <option key={list.name}>{list.name}</option>)}
        </select></Field>}
        {universes.length > 0 && <Field label="Add instrument group"><select className={input} value="" onChange={event => {
          const group = universes.find(row => row.id === event.target.value)
          if (group) {
            update([...keys, ...group.instruments])
            setOmitted(group.unresolved)
          }
        }}>
          <option value="">Select a group</option>
          {universes.map(group => <option key={group.id} value={group.id}>{group.name} ({group.instruments.length})</option>)}
        </select></Field>}
        <button type="button" className={action} onClick={() => {
          change({ instruments: defaults.instruments })
          setOmitted([])
        }}>Default universe</button>
      </div>
      {omitted.length > 0 && <p className="text-xs text-amber">Group or watchlist entries that need an identified listing: {omitted.join(', ')}.</p>}
      {unsupported.length > 0 && <p className="text-xs text-amber">{unsupported.length} selected outside the chosen providers’ discovery scope.</p>}
      {setup.futures.length > 0 && <div className="flex flex-wrap items-end gap-2">
        <Field label="Futures product"><select className={input} value={product} onChange={event => setProduct(event.target.value)}>
          {setup.futures.map(item => <option key={item}>{item}</option>)}
        </select></Field>
        <Field label="Exact delivery month"><input className={input} type="month" value={delivery} onChange={event => setDelivery(event.target.value)} /></Field>
        <button type="button" className={action} disabled={!/^\d{4}-(0[1-9]|1[0-2])$/.test(delivery)}
          onClick={() => update([...keys, `future:${product}:${delivery.replace('-', '')}`])}>Add delivery</button>
      </div>}
      {selected && <details>
        <summary className={summary}>Per-instrument restrictions</summary>
        <p className="mt-1 text-xs text-muted">Wide IBKR scans may sample near the underlying price. Set strike and expiration limits for a targeted scan.</p>
        <div className={`mt-2 ${controlGrid}`}>
          <Field label="Instrument"><select className={input} value={selected.key} onChange={event => setSelectionKey(event.target.value)}>
            {instruments.map(item => <option key={item.key} value={item.key}>{symbols.get(item.key) ?? item.key}</option>)}
          </select></Field>
          <NumberInput label="Minimum strike" value={selected.min_strike ?? ''} step="any" optional onChange={value => edit({ min_strike: value === '' ? undefined : value })} />
          <NumberInput label="Maximum strike" value={selected.max_strike ?? ''} step="any" optional onChange={value => edit({ max_strike: value === '' ? undefined : value })} />
          <Field label="Next earnings"><input className={input} type="date" value={selected.next_earnings ?? ''} onChange={event => edit({ next_earnings: event.target.value || undefined })} /></Field>
          <Field label="Series IDs, comma-separated"><input className={input}
            key={`${selected.key}:${selected.series?.join(',') ?? ''}`} defaultValue={selected.series?.join(', ')}
            onBlur={event => edit({ series: event.target.value.split(',').map(value => value.trim()).filter(Boolean) })} /></Field>
        </div>
      </details>}
    </div>
  </details>
}

const ruleGroups: { name: string; keys: string[] }[] = [
  { name: 'Expiration, delta and result limits', keys: ['min_dte', 'max_dte', 'far_min_dte', 'far_max_dte', 'min_delta', 'max_delta', 'max_far_delta', 'limit', 'size', 'ratio', 'select_by', 'require_otm', 'min_otm'] },
  { name: 'Liquidity and volatility', keys: ['max_spread_fraction', 'min_volume', 'min_open_interest', 'max_quote_age_seconds', 'live_only',
    'min_iv_rank', 'max_iv_rank', 'min_iv_percentile', 'max_iv_percentile', 'min_near_iv', 'min_far_iv', 'max_far_iv', 'min_realized_volatility', 'max_realized_volatility'] },
  { name: 'Premium, width and risk', keys: ['pricing', 'premium_side', 'cash_currency', 'min_credit', 'max_debit', 'max_loss', 'min_return_on_risk',
    'min_credit_on_width', 'min_debit_roi', 'max_gross_width', 'min_expiry_ratio', 'min_credit_on_loss', 'min_width', 'max_width',
    'min_strangle_width', 'max_strangle_width', 'min_credit_fraction', 'max_debit_fraction', 'min_leg_credit',
    'min_breakeven_move', 'max_breakeven_move', 'min_price_ratio', 'max_price_ratio', 'require_natural_sign'] },
  { name: 'Historical, technical and diagnostic filters', keys: ['use_technical_filters', 'require_history', 'avoid_earnings', 'earnings_buffer_days',
    'ma_tolerance', 'recent_high_discount', 'projected_band_move', 'min_projected_roi', 'max_strike_below', 'max_strike_above', 'max_bullish_center',
    'move_percentile', 'move_buffer', 'history_min_samples', 'max_band_tightness', 'aggressive_delta', 'risky_ma_distance',
    'min_price_edge', 'min_relative_price_edge', 'round_trip_cost'] }
]
const integers = new Set(['min_dte', 'max_dte', 'far_min_dte', 'far_max_dte', 'limit', 'size', 'ratio',
  'min_volume', 'min_open_interest', 'max_quote_age_seconds', 'history_min_samples', 'earnings_buffer_days'])
const requiredRules = new Set([
  'min_dte', 'max_dte', 'limit', 'size', 'ratio', 'far_min_dte', 'far_max_dte', 'history_min_samples', 'earnings_buffer_days',
  'move_buffer', 'ma_tolerance', 'recent_high_discount', 'projected_band_move', 'risky_ma_distance',
  'min_price_edge', 'min_relative_price_edge', 'round_trip_cost'
])
const ruleLabels: Record<string, string> = {
  limit: 'Candidates per ticker and currency', size: 'Contracts per unit', min_dte: 'Minimum DTE', max_dte: 'Maximum DTE',
  far_min_dte: 'Far leg minimum DTE', far_max_dte: 'Far leg maximum DTE', min_delta: 'Minimum |delta|',
  max_delta: 'Maximum |delta|', max_far_delta: 'Far leg maximum |delta|', min_iv_rank: 'Min IV rank', max_iv_rank: 'Max IV rank',
  min_iv_percentile: 'Min IV percentile', max_iv_percentile: 'Max IV percentile', max_spread_fraction: 'Maximum bid–ask spread fraction',
  min_near_iv: 'Minimum near IV', min_far_iv: 'Minimum far IV', max_far_iv: 'Maximum far IV', require_otm: 'Require OTM',
  select_by: 'Strike selection', live_only: 'Live quotes only', use_technical_filters: 'Use technical filters'
}
const options: Record<string, string[]> = {
  pricing: ['midpoint', 'bid_ask'], select_by: ['delta', 'strike', 'both', 'either'], premium_side: ['', 'credit', 'debit']
}

function RuleEditor({ mode, settings, change }: { mode: Mode; settings: Settings; change: (patch: Partial<Settings>) => void }) {
  const initial = { ...mode.rules, ...mode.regimes[settings.regime] }
  const override = settings.overrides[mode.id] ?? {}
  function update(key: string, value: Rule | undefined) {
    const next = { ...override }
    if (value === initial[key] || value === undefined) delete next[key]
    else next[key] = value
    change({ overrides: { ...settings.overrides, [mode.id]: next } })
  }
  function editor(key: string) {
    const label = ruleLabels[key] ?? modeName(key)
    const value = Object.hasOwn(override, key) ? override[key] : initial[key]
    if (typeof value === 'boolean') return <label key={key} className={check}><input type="checkbox" checked={value}
      onChange={event => update(key, event.target.checked)} />{label}</label>
    if (options[key]) return <Field key={key} label={label}><select className={input} value={String(value ?? '')}
      onChange={event => update(key, event.target.value || null)}>
      {options[key].map(item => <option key={item} value={item}>{item ? modeName(item) : 'Either'}</option>)}
    </select></Field>
    if (typeof value === 'string') return <Field key={key} label={label}><input className={input} value={value} required maxLength={3}
      onChange={event => update(key, event.target.value.toUpperCase())} /></Field>
    return <NumberInput key={key} label={label} value={typeof value === 'number' ? value : ''} optional={!requiredRules.has(key)}
      step={integers.has(key) ? 1 : 'any'} onChange={next => update(key, next === '' ? null : next)} />
  }
  return <div className="mt-2 space-y-2">
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
      <span>Use fractions for delta, IV and ratios. Enter rank and percentile thresholds on a 0–100 scale.</span>
      <button type="button" className={action} disabled={!Object.keys(override).length}
        onClick={() => change({ overrides: { ...settings.overrides, [mode.id]: {} } })}>Restore strategy defaults</button>
    </div>
    {ruleGroups.map(group => <details className="border-t border-edge pt-2" key={group.name}>
      <summary className={summary}>{group.name}</summary>
      <div className={`mt-2 ${controlGrid}`}>
        {group.keys.filter(key => !key.startsWith('far_') || initial[key] != null).map(editor)}
      </div>
    </details>)}
  </div>
}

function Strategies({ setup, settings, change }: { setup: Setup; settings: Settings; change: (patch: Partial<Settings>) => void }) {
  const [editorId, setEditorId] = useState('')
  const selected = setup.modes.filter(mode => settings.strategies.includes(mode.id))
  const editor = selected.find(mode => mode.id === editorId) ?? selected[0]
  const groups = [
    ['Single legs & verticals', (mode: Mode) => ['naked', 'long', 'credit', 'debit'].includes(mode.family)],
    ['Straddles, strangles & condors', (mode: Mode) => ['short_strangle', 'long_strangle', 'short_straddle', 'long_straddle', 'iron_condor'].includes(mode.family)],
    ['Calendars & diagonals', (mode: Mode) => mode.rules.far_min_dte != null],
    ['Ratios & butterflies', (mode: Mode) => !mode.diagnostic && mode.rules.far_min_dte == null && /ratio|butterfly/.test(mode.family)],
    ['Diagnostics', (mode: Mode) => mode.diagnostic]
  ] as const
  return <details className={disclosure}>
    <summary className={summary}>Strategies & filters <span className="ml-1 text-muted">· {selected.length} selected</span></summary>
    <div className="mt-2 space-y-2">
      {groups.map(([name, matches]) => <fieldset className="border-b border-edge pb-2" key={name}>
        <legend className="mb-1 text-xs font-medium text-muted">{name}</legend>
        <div className={checks}>{setup.modes.filter(matches).map(mode => <label key={mode.id} className={check}>
          <input type="checkbox" checked={settings.strategies.includes(mode.id)}
            onChange={() => change({ strategies: toggle(settings.strategies, mode.id) })} />{modeName(mode.id)}
        </label>)}</div>
      </fieldset>)}
      <div className="flex flex-wrap items-end gap-2">
        <Field label="Volatility regime"><select className={input} value={settings.regime} onChange={event => change({ regime: event.target.value })}>
          <option value="low_iv">Low IV</option><option value="mid_iv">Mid IV</option><option value="high_iv">High IV</option>
        </select></Field>
        {editor && <Field label="Edit parameters for"><select className={input} value={editor.id} onChange={event => setEditorId(event.target.value)}>
          {selected.map(mode => <option value={mode.id} key={mode.id}>{modeName(mode.id)}{Object.keys(settings.overrides[mode.id] ?? {}).length ? ' (edited)' : ''}</option>)}
        </select></Field>}
      </div>
      {editor && <RuleEditor key={editor.id} mode={editor} settings={settings} change={change} />}
    </div>
  </details>
}

function MarginSettings({ setup, settings, change, kind }: {
  setup: Setup; settings: Settings; change: (patch: Partial<Settings>) => void; kind: ScanKind
}) {
  return <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
    <Field label="Capital calculation"><select className={input} value={settings.marginMode}
      onChange={event => change({ marginMode: event.target.value as Settings['marginMode'] })}>
      <option value="theoretical">Theoretical only</option>
      <option value="automatic" disabled={!setup.brokers.length}>Automatic</option>
      <option value="broker_comparison" disabled={!setup.brokers.length}>Broker previews</option>
    </select></Field>
    <fieldset className="min-w-0 pb-1" disabled={settings.marginMode === 'theoretical'}>
      <legend className="mb-1 text-xs text-muted">Actual broker previews</legend>
      {setup.brokers.length ? <div className={checks}>{setup.brokers.map(id => <label key={id} className={check}>
        <input type="checkbox" checked={settings.brokers.includes(id)} onChange={() => change({ brokers: toggle(settings.brokers, id) })} />{providerName(id)}
      </label>)}</div> : <p className="text-xs text-muted">No preview brokers configured.</p>}
    </fieldset>
    {kind === 'strategy' && settings.marginMode !== 'theoretical' && <p className="pb-1 text-xs text-muted">IBKR What-If is unavailable with read-only TWS. Saxo can preview eligible strategies when configured.</p>}
  </div>
}

export function ScanSettings({ setup, settings, defaults, change, kind, onInstrumentBusy, onDiscovered }: {
  setup: Setup; settings: Settings; defaults: Settings; change: (patch: Partial<Settings>) => void; kind: ScanKind
  onInstrumentBusy: (busy: boolean) => void
  onDiscovered: (rows: InstrumentChoice[]) => void
}) {
  const setNum = (key: 'targetDelta' | 'targetDte' | 'tolerance' | 'quantity' | 'rvReturns' | 'timeout' | 'previewLimit' | 'marginShortlist') =>
    (value: number | '') => change({ [key]: value })
  return <div className="space-y-2">
    <div className="flex flex-wrap items-end gap-3">
      <Field label="Market data provider"><select className={input} value={settings.provider} onChange={event => change({
        provider: event.target.value, fallback: event.target.value === settings.fallback ? '' : settings.fallback
      })}>
        {setup.providers.map(id => <option value={id} key={id}>{providerName(id)}</option>)}
      </select></Field>
      {kind === 'margin' && <>
        <Field label="Option side"><select className={input} value={settings.side} onChange={event => change({ side: event.target.value as Settings['side'] })}>
          <option value="both">Puts and calls</option><option value="P">Short puts</option><option value="C">Short calls</option>
        </select></Field>
        <NumberInput label="Target |delta|" value={settings.targetDelta} min={0.001} max={0.999} step={0.001} onChange={setNum('targetDelta')} />
        <Field label="Exact expiration (optional)"><input className={input} type="date" value={settings.expiration} onChange={event => change({ expiration: event.target.value })} /></Field>
        {!settings.expiration && <>
          <NumberInput label="Target DTE" value={settings.targetDte} min={1} max={3650} onChange={setNum('targetDte')} />
          <NumberInput label="DTE tolerance ±" value={settings.tolerance} min={0} max={365} onChange={setNum('tolerance')} />
        </>}
        <NumberInput label="Quantity" value={settings.quantity} min={1} max={10000} onChange={setNum('quantity')} />
      </>}
      <MarginSettings {...{ setup, settings, change, kind }} />
    </div>
    <Universe {...{ setup, settings, change, defaults, onInstrumentBusy, onDiscovered }} />
    {kind === 'strategy' && <Strategies {...{ setup, settings, change }} />}
    <details className={disclosure}>
      <summary className={summary}>Data, ranking & capital filters</summary>
      <div className={`mt-2 ${controlGrid}`}>
        <Field label="Fallback data provider"><select className={input} value={settings.fallback} onChange={event => change({ fallback: event.target.value })}>
          <option value="">None</option>{setup.providers.filter(id => id !== settings.provider).map(id => <option value={id} key={id}>{providerName(id)}</option>)}
        </select></Field>
        {kind === 'strategy' && <>
          <Field label="Default result ranking"><select className={input} value={settings.ranking}
            onChange={event => change({ ranking: event.target.value })}>
            <option value="ranking">Strategy score</option><option value="ticker">Ticker</option>
            <option value="premium">Net premium</option><option value="capital">Lowest theoretical capital</option>
            <option value="rank">IV rank</option><option value="percentile">IV percentile</option>
          </select></Field>
          <NumberInput label="Maximum displayed candidates" value={settings.resultLimit} min={1} max={250000}
            optional onChange={value => change({ resultLimit: value })} />
        </>}
        <Field label="IV lookback"><select className={input} value={settings.lookback} onChange={event => change({ lookback: event.target.value })}>
          {setup.lookbacks.map(item => <option key={item}>{item}</option>)}
        </select></Field>
        <NumberInput label="RV return observations" value={settings.rvReturns} min={2} max={252} onChange={setNum('rvReturns')} />
        <NumberInput label={kind === 'strategy' ? 'Collection timeout (seconds, blank for automatic)' : 'Collection timeout (seconds)'}
          value={settings.timeout} min={1} max={3600} optional={kind === 'strategy'} onChange={setNum('timeout')} />
        {settings.marginMode !== 'theoretical' && <>
          <NumberInput label="Preview budget per broker" value={settings.previewLimit} min={1} max={200} onChange={setNum('previewLimit')} />
          {kind === 'strategy' && <NumberInput label="Shortlist per strategy" value={settings.marginShortlist} min={1} max={100} onChange={setNum('marginShortlist')} />}
        </>}
        <Field label="Comparison currency"><input className={input} maxLength={3} pattern="[A-Z]{3}" placeholder="Contract currency"
          value={settings.comparisonCurrency} onChange={event => change({ comparisonCurrency: event.target.value.toUpperCase() })} /></Field>
        <NumberInput label="Maximum initial capital" value={settings.maxCapital} min={0} step="any" optional onChange={value => change({ maxCapital: value })} />
        <NumberInput label="Minimum ROM (%)" value={settings.minRom} min={0} step="any" optional onChange={value => change({ minRom: value })} />
        {kind === 'margin' && <>
          <Field label="Premium pricing"><select className={input} value={settings.pricing} onChange={event => change({ pricing: event.target.value })}>
            <option value="bid_ask">Bid / ask</option><option value="midpoint">Midpoint</option>
          </select></Field>
          <label className={check}><input type="checkbox" checked={settings.strikeFallback}
            onChange={event => change({ strikeFallback: event.target.checked })} />Allow strike fallback</label>
        </>}
      </div>
    </details>
  </div>
}
