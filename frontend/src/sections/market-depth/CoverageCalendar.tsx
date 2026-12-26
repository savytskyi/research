import { dateState, type DateState } from './depthSelection'
import { percent } from '../../lib/numbers'

export type CoverageDay = {
  session_date: string
  session_status: string
  coverage_pct: number | null
  first_recorded_ns: string | null
  last_recorded_ns?: string | null
  tiles?: { ready: number; preparing: number; unavailable: number }
}
const button = 'rounded-md border border-edge px-3 py-2 text-xs font-medium text-foreground hover:border-accent/50'
const MONTH = new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' })
const DAY_STYLES: Partial<Record<DateState, string>> = {
  complete: 'border-positive/30 bg-positive/10 text-positive hover:border-positive',
  partial: 'border-amber/30 bg-amber/10 text-amber hover:border-amber',
  quarantined: 'border-negative/30 bg-negative/10 text-negative hover:border-negative',
}

export const monthAt = (value: string, offset: number) => {
  const day = new Date(`${value}-01T00:00:00Z`)
  day.setUTCMonth(day.getUTCMonth() + offset)
  return day.toISOString().slice(0, 7)
}

export function CoverageCalendar({ month, days, selected, changeMonth, choose, empty = "No published session", weekdaysOnly = false, closedDates = [], lastTradingDate }: {
  month: string; days: CoverageDay[]; selected: string; changeMonth: (month: string) => void; choose: (day: string) => void; empty?: string; weekdaysOnly?: boolean
  closedDates?: string[]; lastTradingDate?: string | null
}) {
  const first = new Date(`${month}-01T00:00:00Z`)
  const offset = (first.getUTCDay() + 6) % 7
  const length = new Date(Date.parse(`${monthAt(month, 1)}-01T00:00:00Z`) - 86_400_000).getUTCDate()
  const coverage = new Map(days.map((day) => [day.session_date, day]))
  const closed = new Set(closedDates)
  return (
    <section aria-label="Coverage calendar" className="min-w-0 rounded-xl border border-edge bg-panel p-4">
      <div className="mb-4 flex items-center justify-between gap-2">
        <button type="button" className={button} onClick={() => changeMonth(monthAt(month, -1))} aria-label="Previous month">‹</button>
        <h2 className="text-sm font-semibold text-foreground">{MONTH.format(first)}</h2>
        <button type="button" className={button} onClick={() => changeMonth(monthAt(month, 1))} aria-label="Next month">›</button>
      </div>
      <div className="grid grid-cols-7 gap-1 text-center text-xs">
        {['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((day) => <span key={day} className="pb-2 text-muted">{day}</span>)}
        {Array.from({ length: offset }, (_, i) => <span key={`offset-${i}`} />)}
        {Array.from({ length }, (_, i) => {
          const day = `${month}-${String(i + 1).padStart(2, '0')}`
          const item = coverage.get(day)
          const weekday = (first.getUTCDay() + i) % 7
          const state = dateState(day, item, closed, lastTradingDate)
          const status = item?.session_status ?? (state === 'expired' ? 'After the last trading date'
            : state === 'closed' || (weekdaysOnly && (weekday === 0 || weekday === 6)) ? 'No regular trading session' : empty)
          const marked = DAY_STYLES[state] !== undefined
          return (
            <button key={day} type="button" disabled={!marked} aria-pressed={selected === day}
              aria-label={`${day}, ${status}${item?.coverage_pct == null ? '' : `, ${percent(item.coverage_pct)} observed`}${item?.tiles?.preparing ? ', archive preparation pending' : ''}`}
              onClick={() => choose(day)}
              className={`min-h-9 rounded-md border tabular-nums ${selected === day ? 'border-accent bg-accent/20 text-accent-text' :
                DAY_STYLES[state] ?? 'border-transparent text-muted opacity-60'}`}>
              {i + 1}{Boolean(item?.tiles?.preparing) && <span aria-hidden="true"> ·</span>}
            </button>
          )
        })}
      </div>
      <p className="mt-4 flex flex-wrap gap-4 text-xs text-muted">
        <span><span className="mr-1 text-accent-text">●</span>Complete</span>
        <span><span className="mr-1 text-amber">●</span>Partial</span>
        <span><span className="mr-1 text-negative">●</span>Quarantined</span>
      </p>
    </section>
  )
}
