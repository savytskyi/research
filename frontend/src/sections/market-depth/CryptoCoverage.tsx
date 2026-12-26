import { useEffect, useState } from 'react'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { useApi } from '../../hooks/useApi'
import { CoverageCalendar, type CoverageDay } from './CoverageCalendar'
import { get } from './HistorySelection'
import { milliseconds } from './depthViewport'

type Feed = { first: number | null; last: number | null; minutes: [number, number][]; resets: number }
type Day = CoverageDay & {
  start_ms: number; end_ms: number
  feeds: Record<'books' | 'incremental' | 'trades', Feed | null>
  index_pending?: boolean
  ready_book_hours: number; ready_trade_blocks: number
}
const labels = { books: 'Snapshots', incremental: 'Incremental updates', trades: 'Executed trades' } as const
const utc = (stamp: number) => new Date(stamp).toISOString().slice(0, 16).replace('T', ' ')
const date = (stamp: number) => new Date(stamp).toISOString().slice(0, 10)

export function CryptoCoverage({ contract, end, choose }: { contract: string; end: number; choose: (start: number, end: number, recorded?: boolean) => void }) {
  const [month, setMonth] = useState(date(end).slice(0, 7))
  const [selected, setSelected] = useState(date(end))
  const [refresh, setRefresh] = useState(0)
  const coverage = useApi(signal => get<{ days: Day[] }>('crypto-calendar', { instrument: contract, month }, signal),
    [contract, month], { refreshKey: refresh, retainOnError: true })
  const days = coverage.data?.days ?? []
  const indexing = days.some(day => day.index_pending)
  useEffect(() => {
    if (!indexing || coverage.refreshing || coverage.error) return
    const timer = window.setTimeout(() => setRefresh(previous => previous + 1), 60_000)
    return () => window.clearTimeout(timer)
  }, [indexing, coverage.refreshing, coverage.error])
  const active = days.find(day => day.session_date === selected && day.first_recorded_ns != null)
  const first = days.find(day => day.first_recorded_ns != null)?.first_recorded_ns
  const last = [...days].reverse().find(day => day.last_recorded_ns != null)?.last_recorded_ns
  return <div className="grid gap-3 lg:grid-cols-[minmax(245px,310px)_minmax(0,1fr)]">
    <CoverageCalendar month={month} days={days} selected={selected} changeMonth={setMonth} empty="No observations"
      choose={day => {
        setSelected(day)
        const entry = days.find(row => row.session_date === day)
        if (entry) choose(entry.start_ms, Math.min(entry.end_ms, Date.now()))
      }} />
    <div className="space-y-3 rounded-xl border border-edge bg-panel p-4 text-xs text-muted">
      {coverage.loading ? <LoadingState compact label="Loading retained coverage" /> : coverage.error
        ? <ErrorState message={coverage.error} /> : <>
          {indexing && <p role="status">Coverage indexing in progress. Indexed observations are shown as they become available.</p>}
          {first && last ? <p>Observed this month {utc(milliseconds(first))} to {utc(milliseconds(last))} UTC</p>
            : !indexing && <p>No retained observations found for this listing this month.</p>}
          {active && <>
            <h3 className="font-semibold text-foreground">{active.session_date} UTC</h3>
            {(Object.keys(labels) as (keyof typeof labels)[]).map(kind => {
              const feed = active.feeds[kind]
              return <div key={kind} className="space-y-1">
                <p>{labels[kind]} {feed?.first == null || feed.last == null ? active.index_pending ? '· Indexing' : '· No observations'
                  : `· ${utc(feed.first).slice(11)}–${utc(feed.last).slice(11)}${feed.resets ? ` · ${feed.resets} recorded resets` : ''}`}</p>
                {feed?.minutes.length ? <div className="flex h-4 overflow-hidden rounded border border-edge bg-ink" aria-label={`${labels[kind]} timeline`}>
                  {Array.from({ length: 24 }, (_, hour) => {
                    const captured = feed.minutes.some(([a, b]) => a < (hour + 1) * 60 && b > hour * 60)
                    const start = active.start_ms + hour * 3_600_000
                    return <button type="button" className={`w-[4.1667%] border-r border-edge last:border-r-0 ${captured ? 'bg-accent/50 hover:bg-accent' : ''}`}
                      key={hour} disabled={!captured} aria-label={`${labels[kind]} at ${String(hour).padStart(2, '0')}:00 UTC`}
                      onClick={() => {
                        if (kind === 'incremental') {
                          const minute = feed.minutes.find(([a, b]) => a < (hour + 1) * 60 && b > hour * 60)?.[0] ?? hour * 60
                          const replay = active.start_ms + Math.max(hour * 60, minute) * 60_000
                          choose(replay, Math.min(replay + 900_000, Date.now()), true)
                        } else choose(start, Math.min(start + 3_600_000, Date.now()))
                      }} />
                  })}
                </div> : null}
              </div>
            })}
            <p>{active.ready_book_hours} prepared book hours · {active.ready_trade_blocks} prepared 15-minute trade blocks</p>
          </>}
          <p>Complete means every UTC minute contains at least one sampled book. Highlighted hours can contain gaps.</p>
        </>}
    </div>
  </div>
}
