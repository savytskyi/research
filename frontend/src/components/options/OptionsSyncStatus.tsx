import { fetchJson, postJson } from '../../lib/http.ts'
import { useCallback, useEffect, useRef, useState } from 'react'
import { ErrorState, LoadingState } from '../LoadingState'
import { LabelBadge } from '../SignalBadge'
import {
  attemptMeta, calendarRows, localTime, slotCause, slotMeta, slotRows, todayIn, triggerLabel, windowLabel, type CoverageDay, type CoverageRun,
  type OptionsSyncStatus as Status, type QuoteQuality
} from '../../lib/optionsSync'
import { share } from '../../lib/numbers.ts'

// Options Flow -> Data & Sync: which trading days have stored CL option snapshots, every sync attempt (scheduled,
// manual, skipped because TWS was unreachable) and a manual "Sync options now". Data: /api/options/sync-status.

const IDLE_REFRESH_MS = 60_000
const COMPLETE_HELP = 'Contracts across every listed CL expiry (whole chain) with every field present: a bid AND an ask, IV, greeks, open interest and volume. Far out-of-the-money contracts often show only one side of the quote, yet still carry usable IV, gamma and open interest, so they count as partial here and are still used by the analytics.'
const RUNNING_REFRESH_MS = 10_000

export function OptionsSyncStatus() {
  const [data, setData] = useState<Status | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const [days, setDays] = useState(30)
  const retryTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const activeRequest = useRef<AbortController | null>(null)
  const mounted = useRef(true)

  const load = useCallback(async () => {
    activeRequest.current?.abort()
    const controller = new AbortController()
    activeRequest.current = controller
    try {
      const next = await fetchJson<Status>('/api/options/sync-status', { cache: 'no-store', signal: controller.signal })
      if (!controller.signal.aborted && mounted.current) {
        setData(next)
        setError(null)
      }
    } catch (reason) {
      if (!controller.signal.aborted && mounted.current) {
        setError(reason instanceof Error ? reason.message : 'Could not load the options sync status')
      }
    }
  }, [])

  useEffect(() => {
    mounted.current = true
    void load()
    return () => {
      mounted.current = false
      activeRequest.current?.abort()
      if (retryTimer.current) clearTimeout(retryTimer.current)
    }
  }, [load])

  const running = Boolean(data?.running)
  useEffect(() => {
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      void load()
    }, running ? RUNNING_REFRESH_MS : IDLE_REFRESH_MS)
    return () => clearInterval(timer)
  }, [load, running])

  async function syncNow() {
    setStarting(true)
    setMessage(null)
    try {
      await postJson('/api/options/sync', {})
      if (!mounted.current) return
      setMessage('Snapshot started. A full CL chain takes several minutes; this page refreshes every 10 s while it runs.')
      if (retryTimer.current) clearTimeout(retryTimer.current)
      retryTimer.current = setTimeout(() => {
        void load()
      }, 2000)
    } catch (reason) {
      if (mounted.current) setMessage(reason instanceof Error ? reason.message : 'Could not start the snapshot')
    } finally {
      if (mounted.current) setStarting(false)
    }
  }

  if (!data) return error ? <ErrorState message={error} /> : <LoadingState label="Loading options sync history…" />
  const zone = data.local_timezone
  const rows = calendarRows(data.coverage, todayIn(zone), days)
  const tws = data.tws
  const last = data.last_success
  const lastAttempt = data.attempts[0]

  return (
    <div className="space-y-5">
      {error ? <p
        role="alert"
        className="text-xs text-negative"
      >Refresh failed: {error}. Showing the status from {localTime(
        data.generated_at,
        zone
      )}.</p> : null}

      <section className="grid gap-3 rounded-xl border border-edge bg-panel p-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat
          label="Last successful sync"
          value={last ? localTime(last.at, zone) : 'never'}
          note={last ? `${triggerLabel(last.trigger)} · run ${last.run_id ?? '—'}${last.complete != null ? ` · ${last.complete.toLocaleString('en-US')} complete quotes (whole chain)` : ''}` : 'no usable snapshot stored'}
        />
        <Stat label="Last attempt" value={lastAttempt ? localTime(lastAttempt.at, zone) : '—'}
          note={lastAttempt ? `${attemptMeta(lastAttempt.status).label} · ${triggerLabel(lastAttempt.trigger)}` : 'no attempt logged yet'}
          tone={lastAttempt ? attemptMeta(lastAttempt.status).tone : undefined} />
        <Stat
          label="IBKR TWS"
          value={tws?.expected_offline ? 'Outside connection hours' : tws?.reachable == null ? 'Awaiting preflight' : tws.reachable ? 'Reachable' : 'Unreachable'}
          note={tws?.expected_offline ? 'Scheduled pause' : tws?.reachable != null ? (tws.reachable ? `checked ${localTime(
            tws.checked_at,
            zone
          )}` : `since ${localTime(
            tws.unreachable_since,
            zone
          )} · scheduler's check`) : 'the scheduler has not checked TWS yet'}
          tone={tws?.expected_offline || tws?.reachable == null ? undefined : tws.reachable ? 'positive' : 'negative'}
        />
        <div className="flex flex-col justify-between gap-2">
          <button
            type="button"
            onClick={() => { void syncNow() }}
            disabled={running || starting}
            className="rounded-md border border-accent/40 bg-accent/10 px-3 py-2 text-xs font-semibold text-accent-text hover:bg-accent/20 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {running ? 'Snapshot running…' : starting ? 'Starting…' : 'Sync options now'}
          </button>
          <p className="text-[11px] leading-4 text-muted">
            {data.running ? `${triggerLabel(data.running.trigger)} snapshot running since ${localTime(data.running.started_at, zone, false)}.`
              : message ?? 'Collects one full CL options chain now, outside the schedule. Read-only: no orders.'}
          </p>
        </div>
      </section>

      <section className="rounded-xl border border-edge bg-panel p-4">
        <h2 className="mb-2 text-xs font-bold uppercase tracking-[0.16em] text-muted">Schedule (weekdays)</h2>
        <div className="flex flex-wrap gap-2 text-xs">
          {data.schedule.windows.map(w => <span key={w.name} className="rounded-md border border-edge px-2 py-1 text-foreground">{windowLabel(w, zone)}</span>)}
        </div>
        <p className="mt-2 text-[11px] text-muted">
          Next windows (local time): {data.schedule.upcoming.slice(
            0,
            4
          ).map(w => `${localTime(
            w.start,
            zone
          )}–${localTime(
            w.end,
            zone,
            false
          )}`).join(' · ') || '—'}
        </p>
      </section>

      {data.slots?.length ? <section className="rounded-xl border border-edge bg-panel p-4">
        <h2 className="mb-2 text-xs font-bold uppercase tracking-[0.16em] text-muted">Scheduled slots (local time)</h2>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-left text-xs">
            <thead><tr className="text-muted">
              <th className="py-1 pr-3 font-medium">Slot</th><th className="pr-3 font-medium">Window</th><th className="pr-3 font-medium">State</th>
              <th className="pr-3 font-medium">Started</th><th className="pr-3 font-medium">Finished</th><th className="pr-3 font-medium">Run</th>
              <th className="text-right font-medium" title={COMPLETE_HELP}>Complete quotes (whole chain) / requested</th>
            </tr></thead>
            <tbody>{slotRows(data.slots).map(slot => {
              const meta = slotMeta(slot.state)
              const cause = slotCause(slot)
              return <tr key={`${slot.date}-${slot.name}`} className="border-t border-edge/60 align-top">
                <td className="py-1.5 pr-3 font-mono text-foreground">{slot.date.slice(5)} {slot.name.replaceAll('_', ' ')}</td>
                <td className="pr-3 font-mono text-subtle">{localTime(slot.start, zone, false)}–{localTime(slot.end, zone, false)}</td>
                <td className="pr-3"><LabelBadge label={meta.label} tone={meta.tone} />{cause ? <span className="ml-1 text-muted">{cause}</span> : null}</td>
                <td className="pr-3 font-mono text-subtle">
                  {localTime(
                    slot.started_at,
                    zone,
                    false
                  )}
                  {slot.start_delay_seconds != null ? <span className="text-muted"> (+{Math.round(slot.start_delay_seconds / 60)} min)</span> : null}
                </td>
                <td className="pr-3 font-mono text-subtle">{localTime(slot.finished_at, zone, false)}</td>
                <td className="pr-3 text-subtle">
                  {slot.run_id ?? '—'}
                  {slot.trigger ? <span className="text-muted"> · {triggerLabel(slot.trigger)}</span> : null}
                </td>
                <td className="text-right font-mono text-subtle">
                  {slot.complete != null && slot.contracts ? `${slot.complete.toLocaleString('en-US')} / ${slot.contracts.toLocaleString('en-US')} (${Math.round(slot.complete / slot.contracts * 100)}%)` : '—'}
                </td>
              </tr>
            })}</tbody>
          </table>
        </div>
        <p className="mt-2 text-[11px] text-muted">A slot is marked failed or missed only after its window closes: failed = attempted without a usable chain, missed = no attempt at all.</p>
        <QuoteCoverageNote />
      </section> : null}

      <section className="rounded-xl border border-edge bg-panel p-4">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xs font-bold uppercase tracking-[0.16em] text-muted">Stored options data by trading day</h2>
          <div role="radiogroup" aria-label="Days shown" className="flex rounded-md border border-edge p-0.5 text-[11px]">
            {[30, 60, 120].map(n => (
              <button key={n} type="button" role="radio" aria-checked={days === n} onClick={() => setDays(n)}
                className={`rounded px-2 py-0.5 ${days === n ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}>{n} weekdays</button>
            ))}
          </div>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] text-left text-xs">
            <thead><tr className="text-muted">
              <th className="py-1 pr-3 font-medium">Trading day</th><th className="pr-3 font-medium">Snapshots</th>
              <th className="pr-3 font-medium">Collected at (local)</th><th className="text-right font-medium">Quotes stored</th>
            </tr></thead>
            <tbody>{rows.map(day => (
              <tr key={day.date} className="border-t border-edge/60 align-top">
                <td className="py-1.5 pr-3 font-mono text-foreground">{day.weekday} {day.date}</td>
                <td className="pr-3">{day.gap
                  ? <LabelBadge label={day.runs.length ? 'none usable' : 'no data'} tone="negative" />
                  : day.usable === 0 ? <LabelBadge label="in progress" tone="warning" />
                  : <span className="text-positive">{day.usable} usable{day.runs.length > day.usable ? <span className="text-muted"> / {day.runs.length}</span> : null}</span>}</td>
                <td className="pr-3">{day.runs.length ? day.runs.map(r => (
                  <span
                    key={r.id}
                    title={`run ${r.id} · ${r.status}${r.error ? ` · ${r.error}` : ''}`}
                    className={`mr-2 inline-block font-mono ${r.usable ? 'text-foreground' : r.status === 'running' ? 'text-amber' : 'text-negative line-through'}`}
                  >
                    {localTime(
                      r.started_at,
                      zone,
                      false
                    )}
                    {r.status === 'running' ? ' …' : ''}
                  </span>
                )) : <span className="text-muted">—</span>}</td>
                <td className="text-right font-mono text-subtle">{day.observations ? day.observations.toLocaleString('en-US') : '—'}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
        <p className="mt-2 text-[11px] text-muted">Weekdays only; exchange holidays show as “no data”. A struck-through time is a stored run that failed validation; an amber time is still collecting.</p>
      </section>

      <QuoteQualityTable coverage={data.coverage} zone={zone} />

      <section className="rounded-xl border border-edge bg-panel p-4">
        <h2 className="mb-2 text-xs font-bold uppercase tracking-[0.16em] text-muted">Sync attempts</h2>
        {data.attempts.length ? <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-left text-xs">
            <thead><tr className="text-muted">
              <th className="py-1 pr-3 font-medium">When (local)</th>
              <th className="pr-3 font-medium">Result</th>
              <th className="pr-3 font-medium">Trigger</th>
              <th className="pr-3 font-medium">Run</th>
              <th
                className="pr-3 text-right font-medium"
                title={COMPLETE_HELP}
              >Complete (whole chain) / requested</th>
              <th className="pr-3 text-right font-medium">Duration</th>
              <th className="font-medium">Detail</th>
            </tr></thead>
            <tbody>{data.attempts.map((a, i) => {
              const meta = attemptMeta(a.status)
              return (
                <tr key={`${a.at}-${i}`} className="border-t border-edge/60 align-top">
                  <td className="py-1.5 pr-3 font-mono text-foreground">{localTime(a.at, zone)}</td>
                  <td className="pr-3"><LabelBadge label={meta.label} tone={meta.tone} /></td>
                  <td className="pr-3 text-subtle">{triggerLabel(a.trigger)}{a.window ? <span className="text-muted"> · {a.window}</span> : null}</td>
                  <td className="pr-3 font-mono text-subtle">{a.run_id ?? '—'}</td>
                  <td className="pr-3 text-right font-mono text-subtle">
                    {a.contracts != null ? `${(a.complete ?? 0).toLocaleString('en-US')} / ${a.contracts.toLocaleString('en-US')}` : '—'}
                  </td>
                  <td className="pr-3 text-right font-mono text-subtle">
                    {a.duration_seconds != null ? `${Math.round(a.duration_seconds / 60)} min` : '—'}
                  </td>
                  <td className="max-w-[320px] truncate text-muted" title={a.error ?? undefined}>{a.error ?? ''}</td>
                </tr>
              )
            })}</tbody>
          </table>
        </div> : <p className="text-xs text-muted">No attempts logged yet. Every scheduled, manual and skipped snapshot is recorded from now on.</p>}
        {data.slots?.length ? null : <QuoteCoverageNote />}
      </section>
    </div>
  )
}

const QUALITY_LABEL = {
  ok: { label: 'meets minimum', tone: 'positive' },
  inactive_listings: { label: 'below minimum · inactive listings', tone: 'warning' },
  degraded: { label: 'below minimum · degraded', tone: 'negative' }
} as const

const expiryText = (expiry: string) => `${expiry.slice(0, 4)}-${expiry.slice(4, 6)}-${expiry.slice(6, 8)}`

/** All-listed (the acceptance rule, unchanged) and active-market near-money quote coverage of the newest usable runs. */
function QuoteQualityTable({ coverage, zone }: { coverage: CoverageDay[]; zone: string }) {
  const runs = coverage.flatMap(d => d.runs).filter((r): r is CoverageRun & { quote_quality: QuoteQuality } =>
    !!r.quote_quality && !('error' in r.quote_quality)).sort((a, b) => b.started_at.localeCompare(a.started_at))
  if (!runs.length) return null
  const rule = runs[0].quote_quality.rule, minimum = runs[0].quote_quality.minimum
  return (
    <section className="rounded-xl border border-edge bg-panel p-4">
      <h2 className="mb-2 text-xs font-bold uppercase tracking-[0.16em] text-muted">Near-money quote coverage</h2>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-left text-xs">
          <thead><tr className="text-muted">
            <th className="py-1 pr-3 font-medium">Run</th><th className="pr-3 font-medium">Status</th>
            <th className="pr-3 text-right font-medium">All listed</th><th className="pr-3 text-right font-medium">Active market</th>
            <th className="pr-3 font-medium">Assessment</th><th className="font-medium">Excluded as inactive (expiry · class · near-money / all)</th>
          </tr></thead>
          <tbody>{runs.map(r => {
            const q = r.quote_quality
            const label = q.quality ? QUALITY_LABEL[q.quality] : null
            return (
              <tr key={r.id} className="border-t border-edge/60 align-top">
                <td className="py-1.5 pr-3 font-mono text-foreground">{r.id} · {localTime(r.started_at, zone)}</td>
                <td className="pr-3 text-subtle">{r.status}</td>
                <td
                  className="pr-3 text-right font-mono text-foreground"
                  title={`${q.all_listed.quotes} of ${q.all_listed.contracts} near-money contracts with a bid and ask`}
                >
                  {share(q.all_listed.share)}
                </td>
                <td
                  className="pr-3 text-right font-mono text-subtle"
                  title={`${q.active_market.quotes} of ${q.active_market.contracts}`}
                >
                  {share(q.active_market.share)}
                </td>
                <td className="pr-3">{label ? <LabelBadge label={label.label} tone={label.tone} /> : '—'}</td>
                <td className="text-muted">{q.active_market.excluded.length ? q.active_market.excluded.map(e => (
                  <span
                    key={`${e.expiry}-${e.trading_class}`}
                    className="mr-3 inline-block font-mono"
                    title={`first listed ${e.first_seen}: ${e.reasons.join('; ')}`}
                  >
                    {expiryText(e.expiry)} · {e.trading_class} · {e.near_money_contracts}/{e.contracts}</span>)) : 'none'}</td>
              </tr>
            )
          })}</tbody>
        </table>
      </div>
      <p className="mt-2 text-[11px] leading-4 text-muted">
        <span className="text-subtle">All listed</span> is the acceptance rule and decides ok / partial, unchanged: near-money contracts with a bid and an
        ask, minimum {Math.round(minimum * 100)}%. <span className="text-subtle">Active market</span> is a diagnostic beside it (rule {rule}): it leaves out only
        whole expiries where every contract returned market data, no strike has a bid or ask, open interest and volume were received and are 0 for every
        contract, there is no last trade, the expiry was never active in an earlier snapshot, and other expiries of the run are quoted. Missing OI or volume,
        a failed request, an interrupted run or an expiry that lost its quotes is never excluded. Statuses of stored runs are not changed.
      </p>
    </section>
  )
}

function QuoteCoverageNote() {
  return <p className="mt-1 text-[11px] leading-4 text-muted">
    <span className="text-subtle">Complete quotes (whole chain)</span> counts contracts across every listed expiry with every field present:
    both a bid and an ask, IV, greeks, open interest and volume. It is a quote-quality measure, not analytics coverage: far out-of-the-money
    contracts often have only one side quoted, so they count as partial here, yet still carry usable IV, gamma and open interest.{' '}
    <span className="text-subtle">Selected-expiry analytics coverage</span> is the separate “Data completeness” badge on the analytics
    panels: the share of the selected expiry’s contracts with OI, volume, IV and greeks, which does not require a two-sided quote.
  </p>
}

function Stat({ label, value, note, tone }: { label: string; value: string; note?: string; tone?: 'positive' | 'negative' | 'warning' | 'neutral' }) {
  const color = tone === 'positive' ? 'text-positive' : tone === 'negative' ? 'text-negative' : tone === 'warning' ? 'text-amber' : 'text-foreground'
  return (
    <div className="min-w-0">
      <div className="text-[10px] font-bold uppercase tracking-[0.14em] text-muted">{label}</div>
      <div className={`mt-1 text-sm font-semibold ${color}`}>{value}</div>
      {note ? <div className="mt-0.5 text-[11px] leading-4 text-muted">{note}</div> : null}
    </div>
  )
}
