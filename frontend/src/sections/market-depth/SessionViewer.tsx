import { useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { useApi } from '../../hooks/useApi'
import { CoverageCalendar, type CoverageDay } from './CoverageCalendar'
import { ContractSelection, get, type Selection } from './HistorySelection'
import HistoricalHeatmap from './HistoricalHeatmap'
import { percent } from '../../lib/numbers'

type Capture = {
  id: string; source: string; alias: string; tick_size: number; size_multiplier: number
  first_event_ns: string; last_event_ns: string; default_start_ns: string; default_end_ns: string
  replay_unavailable: string | null; native_counts: Record<string, number> | null; capture_status: string
}
type Gap = { start_ns: string; end_ns: string; reason: string; confidence: number; source: string | null }
type Session = {
  session_date: string; session_rule: string; session_status: string; coverage_pct: number | null
  session_start_ns: string; session_end_ns: string; observed_ns: string; missing_ns: string; closed_ns: string
  event_count: number | null; native_counts: Record<string, number> | null; captures: Capture[]; gaps: Gap[]
}

const fields = 'rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground'
const button = 'rounded-md border border-edge px-3 py-2 text-xs font-medium text-foreground hover:border-accent/50 disabled:opacity-40'
const TIME = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'medium', timeZone: 'UTC' })
const DAY = new Intl.DateTimeFormat('en-GB', { dateStyle: 'long', timeZone: 'UTC' })
const number = new Intl.NumberFormat()
const instant = (ns: string) => new Date(Number(BigInt(ns) / 1_000_000n))
const clock = (ns: string) => TIME.format(instant(ns))
const hours = (ns: string) => `${(Number(ns) / 3.6e12).toFixed(2)} h`
const readable = (value: string) => value.replaceAll('_', ' ')

function SessionDetails({ data }: { data: Session }) {
  const [selectedCapture, setSelectedCapture] = useState('')
  const capture = data.captures.find((item) => item.id === selectedCapture) ??
    data.captures.find((item) => !item.replay_unavailable) ?? data.captures[0]
  return (
    <article className="min-w-0 space-y-4 rounded-xl border border-edge bg-panel p-4" aria-label="Session details">
      <div>
        <h2 className="text-base font-semibold text-foreground">{DAY.format(new Date(`${data.session_date}T00:00:00Z`))}</h2>
        <p className="mt-1 text-xs text-muted">
          {readable(data.session_status)} · {percent(data.coverage_pct)} of open trading time observed
        </p>
      </div>
      <dl className="grid gap-3 text-xs sm:grid-cols-2">
        <div><dt className="text-muted">Trading session (UTC)</dt><dd>{clock(data.session_start_ns)} → {clock(data.session_end_ns)}</dd></div>
        <div>
          <dt className="text-muted">Session rule</dt>
          <dd>
            {data.session_rule === 'globex_regular_17_00_america_chicago' ? '17:00 America/Chicago roll' : readable(data.session_rule)}
          </dd>
        </div>
        <div><dt className="text-muted">Open time missing</dt><dd>{hours(data.missing_ns)} · {hours(data.closed_ns)} scheduled closed</dd></div>
        <div><dt className="text-muted">Canonical events</dt><dd>{data.event_count === null ? 'Unavailable' : number.format(data.event_count)}</dd></div>
      </dl>
      {data.native_counts && <details className="text-xs">
        <summary className="cursor-pointer">Recorded event types</summary>
        <dl className="mt-2 grid max-w-sm grid-cols-2 gap-1 text-muted">
          {Object.entries(data.native_counts).map(([type, count]) => (
            <div className="contents" key={type}><dt>{readable(type)}</dt><dd className="text-right tabular-nums">{number.format(count)}</dd></div>
          ))}
        </dl>
      </details>}
      <details className="text-xs">
        <summary className="cursor-pointer">Known gaps ({data.gaps.length})</summary>
        <ul className="mt-2 max-h-48 space-y-1 overflow-auto text-muted">
          {data.gaps.length ? data.gaps.map((gap, i) => (
            <li key={i}>{clock(gap.start_ns)} → {clock(gap.end_ns)} UTC · {readable(gap.reason)} · {percent(gap.confidence * 100)} confidence</li>
          )) : <li>No gaps in the published coverage metadata.</li>}
        </ul>
      </details>
      {capture ? (
        <div className="space-y-4 border-t border-edge pt-4">
          <label className="grid gap-1 text-xs text-muted">Capture
            <select className={`${fields} max-w-full`} value={capture.id} onChange={(event) => setSelectedCapture(event.target.value)}>
              {data.captures.map((item) => <option key={item.id} value={item.id}>{item.source} · {item.alias}</option>)}
            </select>
          </label>
          <p className="text-xs text-muted">
            {clock(capture.first_event_ns)} → {clock(capture.last_event_ns)} UTC · Tick size {capture.tick_size} · File {capture.capture_status}
          </p>
        </div>
      ) : <p className="text-xs text-muted">No retained capture is available to replay on this trading date.</p>}
    </article>
  )
}

function ContractCalendar({ source, contract, range, all, setRange }: Omit<Selection, 'key'>) {
  const date = range.through
  const singleDay = !all && range.from === date
  const [month, setMonth] = useState(date.slice(0, 7))
  const [exact, setExact] = useState(false)
  const calendarMenu = useRef<HTMLDetailsElement>(null)
  const query = { source, contract: contract.id, date }
  const calendar = useApi(signal => get<{ days: CoverageDay[]; earliest_ns?: string; latest_ns?: string; session_rule?: string }>('calendar', { source, contract: contract.id, month }, signal),
    [source, contract.id, month])
  const details = useApi(signal => exact ? get<Session>('session', query, signal) : Promise.resolve(null),
    [source, contract.id, date, exact])

  return (
    <div className="min-w-0 space-y-3">
      <details className="relative w-fit" ref={calendarMenu}>
        <summary className={`${button} cursor-pointer`}>Coverage calendar · {date}</summary>
        <div className="absolute left-0 z-30 mt-1 w-[min(21rem,82vw)] rounded-xl border border-edge bg-panel shadow-xl">
          <CoverageCalendar month={month} days={calendar.loading || calendar.error ? [] : calendar.data?.days ?? []} selected={date}
            weekdaysOnly={calendar.data?.session_rule === 'globex_regular_17_00_america_chicago'}
            empty="No published observations" changeMonth={setMonth} choose={day => {
              setRange({ from: day, through: day })
              if (calendarMenu.current) calendarMenu.current.open = false
            }} />
          {calendar.loading ? <LoadingState compact label="Loading capture coverage" /> : calendar.error ? <ErrorState message={calendar.error} />
            : !calendar.data?.days.length ? <p className="p-3 text-xs text-muted">No published coverage this month.</p> : null}
          {calendar.data?.earliest_ns && calendar.data.latest_ns && <p className="p-3 text-xs text-muted">
            Retained {clock(calendar.data.earliest_ns)} to {clock(calendar.data.latest_ns)} UTC.
            {calendar.data.session_rule === 'globex_regular_17_00_america_chicago' && ' Calendar dates follow the Chicago trading session.'}
          </p>}
        </div>
      </details>
        <HistoricalHeatmap source={source} contract={contract.id} {...(all ? {} : range)} research={`depth:${contract.exchange}:${contract.root}`} />
        {singleDay && <button className={button} type="button" aria-expanded={exact}
          onClick={() => setExact(!exact)}>{exact ? 'Hide session details' : 'Capture details'}</button>}
        {exact && (details.loading ? <LoadingState compact label="Reading session metadata and event counts" /> :
          details.error ? <ErrorState message={details.error} /> :
            details.data?.session_date === date ? <SessionDetails key={date} data={details.data} /> : null)}
    </div>
  )
}

export default function SessionViewer({ asset, heading = "Market Depth" }: { asset?: "equities" | "commodities"; heading?: string }) {
  const [query, setQuery] = useSearchParams()
  return <div className="space-y-3">
    <PageHeader title={heading} />
    <ContractSelection compact asset={asset} link={{ source: query.get('source'), contract: query.get('contract'), date: query.get('date') }}
      clearLink={() => {
        if (query.has('contract') || query.has('source') || query.has('date')) {
          const next = new URLSearchParams(query)
          for (const key of ['source', 'contract', 'date']) next.delete(key)
          setQuery(next, { replace: true })
        }
      }}>{({ key, ...selection }) => {
        return <ContractCalendar key={key} {...selection} />
      }}</ContractSelection>
  </div>
}
