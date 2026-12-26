import { useId, useState, type ReactNode } from 'react'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { getJson } from '../../charts/data/adapters'
import { useApi } from '../../hooks/useApi'
import {
  contractRange, dateState, defaultInstrument, instrumentKey, rangeLength, shiftDate, validDate,
  type CoverageDay, type DateRange, type DateState, type SavedRange,
} from './depthSelection'
import { useDepthPreferences } from './useDepthPreferences'

type Source = { id: string; label: string }
type History = {
  recorded_dates: number; complete_dates: number; partial_dates: number; quarantined_dates: number
  observed_ns: number | string; usable_ns: number | string; missing_ns: number | string
}
export type Contract = {
  id: string; root: string; symbol: string; exchange: string; latest_date: string | null; earliest_date: string
  asset_class?: string; instrument_type?: string; delivery_code: string | null; expires_at: string | null; expired: boolean
  current_date: string; from_date: string; through: string; aliases: string[]; last_trading_date?: string | null
  history?: History
}
type Catalog = { sources: Source[]; contracts: Contract[]; source: Source; automatic: Record<string, string> }
export type Coverage = {
  days: (CoverageDay & { session_start_ns?: string; session_end_ns?: string; observed_ns?: string; usable_ns?: string })[]
  closed_dates?: string[]
}
export type Selection = {
  source: string; contract: Contract; contracts: Contract[]; range: DateRange; all: boolean
  setRange: (range?: SavedRange) => void; coverage: Coverage | null; key: string
}
type LinkSelection = { source?: string | null; contract?: string | null; date?: string | null }

export const input = 'rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground'
export const button = 'rounded-md border border-edge px-3 py-2 text-sm text-foreground hover:border-accent disabled:opacity-40'
export function get<T>(name: string, params: Record<string, string> = {}, signal?: AbortSignal): Promise<T> {
  return getJson<T>(`${import.meta.env.BASE_URL}api/market-depth/history/${name}?${new URLSearchParams(params)}`, signal)
}

export function RangeControls({ range, all = false, setRange, limit = 367, allowAll = true, utc = false }: {
  range: DateRange; all?: boolean; setRange: (range?: SavedRange) => void; limit?: number; allowAll?: boolean; utc?: boolean
}) {
  const [form, setForm] = useState(range)
  const tooLong = rangeLength(form) > limit
  return <form className="flex flex-wrap items-end gap-3" onSubmit={event => {
    event.preventDefault()
    if (!tooLong && validDate(form.from) && validDate(form.through) && form.from <= form.through) setRange(form)
  }}>
    <label className="grid gap-1 text-xs text-muted">From {utc ? '(UTC)' : 'trading date'}
      <input className={input} type="date" required value={form.from} max={form.through}
        onChange={event => setForm({ ...form, from: event.target.value })} />
    </label>
    <label className="grid gap-1 text-xs text-muted">Through {utc ? '(UTC)' : 'trading date'}
      <input className={input} type="date" required value={form.through} min={form.from}
        onChange={event => setForm({ ...form, through: event.target.value })} />
    </label>
    <button className={button} type="submit" disabled={tooLong}>Apply dates</button>
    <button className={button} type="button" onClick={() => setRange()}>Latest week</button>
    {allowAll && <button className={button} type="button" aria-pressed={all} onClick={() => setRange('all')}>All history</button>}
    {tooLong && <span className="self-center text-xs text-muted">Choose up to {limit} dates for a custom range.</span>}
  </form>
}

function stamp(ns: string) {
  return new Date(Number(BigInt(ns) / 1_000_000n)).toISOString().slice(0, 16).replace('T', ' ')
}

const hours = (ns: string | number) => `${(Number(ns) / 3.6e12).toFixed(1)} h`
const plural = (count: number, noun: string) => `${count} ${noun}${count === 1 ? '' : 's'}`
const DATE_LABELS: Record<DateState, string> = {
  complete: 'complete', partial: 'partial', quarantined: 'quarantined', indexing: 'indexing',
  closed: 'closed', expired: 'after the last trading date', missing: 'missing',
}
const UNRECORDED: Partial<Record<DateState, string>> = {
  closed: 'Scheduled closure', indexing: 'Coverage indexing', expired: 'After the last trading date',
  quarantined: 'Recorded but quarantined',
}

export function RangeCoverage({ data, range, historical, lastTradingDate }: {
  data: Coverage; range: DateRange; historical: boolean; lastTradingDate?: string | null
}) {
  const closed = new Set(data.closed_dates)
  const byDay = new Map(data.days.map(day => [day.session_date, day]))
  const dates = Array.from({ length: rangeLength(range) }, (_, index) => {
    const date = shiftDate(range.from, index)
    return { date, day: byDay.get(date), state: dateState(date, byDay.get(date), closed, lastTradingDate) }
  })
  const count = (...states: DateState[]) => dates.filter(item => states.includes(item.state)).length
  const summary = [
    `${plural(count('complete', 'partial'), 'date')} observed`,
    ...(['partial', 'quarantined', 'indexing', 'missing', 'closed'] as const)
      .filter(state => count(state)).map(state => `${count(state)} ${DATE_LABELS[state]}`),
  ]
  return <details className="text-xs text-muted">
    <summary className="cursor-pointer">
      {historical ? 'Historical data' : 'Recent archive'} · {range.from} to {range.through} · {summary.join(' · ')}
    </summary>
    <ul className="mt-2 grid gap-1">
      {dates.map(({ date, day, state }) => <li key={date}>{date} · {day?.first_recorded_ns && day.last_recorded_ns
        ? [DATE_LABELS[state], day.coverage_pct == null ? '' : `${day.coverage_pct.toFixed(1)}% observed`,
          day.observed_ns && day.usable_ns ? `${hours(day.observed_ns)} observed, ${hours(day.usable_ns)} with a verified book` : '',
          `${stamp(day.first_recorded_ns)} to ${stamp(day.last_recorded_ns)} UTC`].filter(Boolean).join(' · ')
        : UNRECORDED[state] ?? 'No archived observations'}</li>)}
    </ul>
  </details>
}

function AvailableHistory({ contract }: { contract: Contract }) {
  const history = contract.history
  if (!history || !contract.latest_date) return null
  return <p className="text-xs text-muted" aria-label="Available history">
    Available history · {contract.earliest_date} to {contract.latest_date} · {plural(history.recorded_dates, 'date')} recorded
    {' '}({history.complete_dates} complete, {history.partial_dates} partial{history.quarantined_dates > 0 && `, ${history.quarantined_dates} quarantined`})
    {' '}· {hours(history.observed_ns)} observed · {hours(history.usable_ns)} with a verified book
  </p>
}

function SelectedRange({ source, contract, contracts, saved, setRange, children, allowAll, selectors }: {
  source: string; contract: Contract; contracts: Contract[]; saved?: SavedRange; setRange: Selection['setRange']
  children: (selection: Selection) => ReactNode; allowAll: boolean; selectors?: ReactNode
}) {
  const { all, ...range } = contractRange(contract, saved, allowAll)
  const key = JSON.stringify([source, contract.id, range.from, range.through, all])
  const bounded = rangeLength(range) <= 367
  const coverage = useApi(signal => bounded
    ? get<Coverage>('calendar', { source, contract: contract.id, ...range }, signal)
    : Promise.resolve(null), [key, bounded])
  const historical = contract.expired || range.through < contract.current_date
  return <>
    <div className={selectors ? 'flex flex-wrap items-end gap-3 rounded-xl border border-edge bg-panel p-2 sm:p-3' : undefined}>
      {selectors}
      <RangeControls key={key} range={range} all={all} setRange={setRange} allowAll={allowAll} />
    </div>
    <AvailableHistory contract={contract} />
    {coverage.data ? <RangeCoverage data={coverage.data} range={range} historical={historical} lastTradingDate={contract.last_trading_date} /> :
      coverage.error ? <ErrorState message={coverage.error} /> :
        <p className="text-xs text-muted" role="status">{historical ? 'Historical data' : 'Recent archive'} · {
          bounded ? 'Loading archive coverage…' : `Archive dates ${range.from} to ${range.through}`}</p>}
    {children({ source, contract, contracts, range, all, setRange, coverage: coverage.data, key })}
  </>
}

export function ContractSelection({ children, link, clearLink, allowAll = true, asset, compact }: {
  children: (selection: Selection) => ReactNode
  link?: LinkSelection; clearLink?: () => void; allowAll?: boolean; asset?: string; compact?: boolean
}) {
  const { value, save, error } = useDepthPreferences()
  const id = useId()
  const directory = useApi(signal => get<Catalog>('catalog', { selection: '1' }, signal))
  const preferred = link?.source || value.source
  const source = directory.data?.sources.find(item => item.id === preferred)?.id ?? directory.data?.source.id ?? ''
  const alternate = source && source !== directory.data?.source.id ? source : ''
  const inventory = useApi(signal => alternate
    ? get<Catalog>('catalog', { source: alternate, selection: '1' }, signal) : Promise.resolve(null), [alternate])
  const catalog = alternate ? inventory.data : directory.data
  const available = catalog?.contracts ?? []
  const linked = available.find(item => item.id === link?.contract)
  const instrument = linked ? instrumentKey(linked) : value.instrument ?? defaultInstrument
  const instruments = new Map(available.filter(item => !asset || item.asset_class === asset || instrumentKey(item) === instrument)
    .map(item => [instrumentKey(item), `${item.root} · ${item.exchange}`]))
  const contracts = available.filter(item => instrumentKey(item) === instrument)
  const manual = linked ?? contracts.find(item => item.id === value.contract)
  const automatic = contracts.find(item => item.id === catalog?.automatic?.[instrument] && !item.expired)
    ?? contracts.find(item => !item.delivery_code && (item.asset_class === 'crypto' || /^(STK|STOCK|EQUITY|INDEX)\b/i.test(item.instrument_type ?? '')))
  const contract = manual ?? automatic
  const scope = `${source}:${contract?.id}`
  const linkedDate = linked && link?.date && validDate(link.date) && linked.latest_date && link.date <= linked.latest_date
    ? link.date : undefined
  function select(next: typeof value) {
    save(next)
    clearLink?.()
  }
  function changeRange(range?: SavedRange) {
    const ranges = { ...value.ranges, [scope]: range ?? 'latest' as const }
    select({ ...value, source, instrument, contract: manual?.id, ranges })
  }

  const selectors = <div className="flex flex-wrap gap-3">
      <div className="grid gap-1 text-xs text-muted">
        <label htmlFor={`${id}-connector`}>Connector</label>
        <select id={`${id}-connector`} className={input} value={source} onChange={event =>
          select({ ...value, source: event.target.value, instrument, contract: undefined })}>
          {directory.data?.sources.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
      </div>
      <div className="grid gap-1 text-xs text-muted">
        <label htmlFor={`${id}-instrument`}>Instrument</label>
        <select id={`${id}-instrument`} className={input} value={instrument} onChange={event =>
          select({ ...value, source, instrument: event.target.value, contract: undefined })}>
          {!instruments.has(instrument) && <option value={instrument}>{instrument === defaultInstrument ? 'ES · CME' : instrument}</option>}
          {[...instruments].map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </div>
      <div className="grid gap-1 text-xs text-muted">
        <label htmlFor={`${id}-contract`}>Contract</label>
        <select id={`${id}-contract`} className={input} value={manual?.id ?? ''} onChange={event =>
          select({ ...value, source, instrument, contract: event.target.value || undefined })}>
          <option value="">{automatic ? `Automatic · ${automatic.symbol}` : 'Automatic · none available'}</option>
          {contracts.map(item => <option key={item.id} value={item.id}>{item.symbol}{item.expired ? ' · Historical' : ''}</option>)}
        </select>
      </div>
    </div>
  return <>
    {(!compact || !contract) && selectors}
    {error && <p role="status" className="text-xs text-muted">{error}</p>}
    {directory.loading || (alternate && inventory.loading) ? <LoadingState compact label="Loading archive contracts" /> :
      directory.error || (alternate && inventory.error) ? <ErrorState message={directory.error ?? inventory.error ?? ''} /> :
        contract ? <SelectedRange source={source} contract={contract} contracts={available} setRange={changeRange}
          saved={linkedDate ? { from: linkedDate, through: linkedDate } : value.ranges?.[scope]} allowAll={allowAll} selectors={compact ? selectors : undefined}>{children}</SelectedRange>
          : <p className="text-sm text-muted">{contracts.length ? 'No tradeable contract is verified in this connector. Choose a contract to view its archive.'
            : 'No archived contracts for this instrument.'}</p>}
  </>
}
