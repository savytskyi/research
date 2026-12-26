import { Fragment, useEffect, useState } from 'react'
import { ErrorState, LoadingState, NoData } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { Help, ContentPanel } from '../components/ContentPanel'
import {
  countdown, formatMetricValue, formatPercentile, formatZ, liveStatus, newYorkTime, RELEASE_NOTE, SCHEDULE_NOTE,
  STATUS_LABEL, STATUS_STYLE, surpriseTone, unitHint
} from '../lib/events'
import type { EventList, EventMetric, MarketEvent, MarketEventDetail } from '../../shared/types/events'
import { useApi } from '../hooks/useApi'
import { fetchJson } from '../lib/http.ts'
import { rowAction } from '../lib/rowAction'

const API = '/api/events'
const input = 'w-full rounded border border-edge bg-ink px-2 py-1 font-mono text-xs text-foreground focus:border-accent focus:outline-none'
const button = 'rounded border border-edge px-2.5 py-1 text-xs text-foreground hover:bg-hover disabled:opacity-40'
const primary = 'rounded border border-accent/60 bg-accent/10 px-2.5 py-1 text-xs font-medium text-accent-text hover:bg-accent/20 disabled:opacity-40'
const HEADLINE = ['crude_inventories', 'gasoline_inventories', 'distillate_inventories', 'cushing_inventories']
const NO_CONSENSUS = 'No consensus recorded for this metric. Free consensus feeds are unreliable, so values are only ever entered by hand and never estimated.'

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  return fetchJson(
    url,
    {
      cache: 'no-store',
      ...init,
      headers: init?.body ? { 'Content-Type': 'application/json' } : undefined,
      failure: status => `Events request failed: ${status}`
    }
  )
}

function useNow(interval = 1000) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), interval)
    return () => window.clearInterval(timer)
  }, [interval])
  return now
}

function StatusBadge({ event, now }: { event: MarketEvent; now: number }) {
  const status = liveStatus(event.display_status, event.scheduled_at, now)
  return <span className={`whitespace-nowrap rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${STATUS_STYLE[status]}`}>
    {STATUS_LABEL[status]}
  </span>
}

function Unavailable({ label = 'n/a' }: { label?: string }) {
  return <span title={NO_CONSENSUS} className="cursor-help rounded border border-dashed border-amber/40 px-1 text-[10px] text-amber/90">{label}</span>
}

// Upcoming ----------------------------------------------------------------------------------------------
function ConsensusForm({ event, onSaved, onClose }: { event: MarketEvent; onSaved: (detail: MarketEventDetail) => void; onClose: () => void }) {
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(event.metrics.map(m => [
    m.metric,
    m.expected == null ? '' : String(m.expected)
  ])))
  const [source, setSource] = useState('')
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const changed = event.metrics.filter(m => values[m.metric].trim() !== (m.expected == null ? '' : String(m.expected)))
  const save = async () => {
    setSaving(true)
    setError(null)
    try {
      const body = {
        id: event.id,
        values: Object.fromEntries(changed.map(m => [
          m.metric,
          values[m.metric].trim() || null
        ])),
        source: source || null,
        note: note || null
      }
      onSaved(await call<MarketEventDetail>(`${API}/expectations`, { method: 'POST', body: JSON.stringify(body) }))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }
  return <div className="mt-3 rounded-lg border border-accent/30 bg-ink/60 p-3">
    <div className="grid gap-x-4 gap-y-2 sm:grid-cols-2 xl:grid-cols-3">
      {event.metrics.map(m => <label key={m.metric} className="flex flex-col gap-1 text-[11px] text-muted">
        <span><span className="text-foreground">{m.label}</span> · {unitHint(m)}</span>
        <input className={input} value={values[m.metric]} placeholder="not entered" inputMode="decimal" aria-label={`${m.label} consensus`}
          onChange={e => setValues(v => ({ ...v, [m.metric]: e.target.value }))} />
      </label>)}
    </div>
    <div className="mt-3 grid gap-3 sm:grid-cols-2">
      <label className="flex flex-col gap-1 text-[11px] text-muted">Source of the estimate
        <input className={input} value={source} maxLength={80} onChange={e => setSource(e.target.value)} /></label>
      <label className="flex flex-col gap-1 text-[11px] text-muted">Note
        <input className={input} value={note} maxLength={300} onChange={e => setNote(e.target.value)} /></label>
    </div>
    <p className="mt-2 text-[11px] text-muted">Leave a field empty to keep it unavailable; clearing a saved value removes it. Entries lock at the scheduled release
      time and are never overwritten afterwards. Every save is kept in the consensus log.</p>
    {error ? <p className="mt-2 text-xs text-negative">{error}</p> : null}
    <div className="mt-3 flex gap-2">
      <button
        className={primary}
        disabled={saving || !changed.length}
        onClick={save}
      >
        {saving ? 'Saving…' : `Save ${changed.length || ''} value${changed.length === 1 ? '' : 's'}`}
      </button>
      <button className={button} onClick={onClose}>Close</button>
    </div>
  </div>
}

export function UpcomingCard({ event, onChange }: { event: MarketEvent; onChange: (event: MarketEvent) => void }) {
  const now = useNow()
  const [editing, setEditing] = useState(false)
  const locked = event.expectations_locked || (event.scheduled_at != null && now >= Date.parse(event.scheduled_at))
  const entered = event.metrics.filter(m => m.expected != null)
  return <div className="rounded-lg border border-edge bg-ink p-3">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <div className="flex items-center gap-2">
          <StatusBadge
            event={event}
            now={now}
          />
          <span className="text-sm font-semibold text-white">
            {event.title}
          </span>
        </div>
        <p className="mt-1 text-xs text-muted">Week ending {event.reference_period} · {event.source}</p>
      </div>
      <div className="text-right">
        <p className="font-mono text-sm text-foreground">{countdown(event.scheduled_at, now)}</p>
        <p
          className="text-[11px] text-muted"
          title={SCHEDULE_NOTE[event.schedule_basis]}
        >
          {newYorkTime(event.scheduled_at)}
          {event.schedule_basis === 'holiday_rule' ? <span className="text-amber"> · holiday-delayed</span> : null}
        </p>
        <p className="text-[10px] text-muted">
          {event.scheduled_at ? new Date(event.scheduled_at).toLocaleString(
            undefined,
            {
              weekday: 'short',
              hour: '2-digit',
              minute: '2-digit'
            }
          ) + ' local' : ''}
        </p>
      </div>
    </div>
    <div className="mt-3 flex flex-wrap gap-1.5">
      {entered.length ? entered.map(m => <span
        key={m.metric}
        className="rounded border border-edge px-1.5 py-0.5 text-[11px]"
        title={`${m.expected_source ?? 'no source given'} · entered ${m.expected_entered_at}`}
      >
        <span className="text-muted">
          {m.label.replace(
            / \(.*\)$/,
            ''
          )}
        </span> <span className="font-mono text-foreground">
          {formatMetricValue(
            m.expected,
            m
          )}
        </span></span>)
        : <span className="text-xs text-amber" title={NO_CONSENSUS}>Consensus not entered: expected values are unavailable</span>}
      {entered.length && entered.length < event.metrics.length ? <span className="text-[11px] text-muted">{event.metrics.length - entered.length} other metrics unavailable</span> : null}
    </div>
    <div className="mt-2">
      {locked ? <p className="text-[11px] text-muted">Consensus locked at the scheduled release time.</p>
        : !editing ? <button className={primary} onClick={() => setEditing(true)}>{entered.length ? 'Edit consensus' : 'Enter consensus'}</button> : null}
    </div>
    {editing && !locked ? <ConsensusForm event={event} onClose={() => setEditing(false)} onSaved={detail => {
      onChange(detail)
      setEditing(false)
    }} /> : null}
  </div>
}

// Released ----------------------------------------------------------------------------------------------
function SurpriseCell({ m }: { m: EventMetric }) {
  if (m.expected == null) return <Unavailable label="no consensus" />
  return <span className={`font-mono ${surpriseTone(m)}`}>
    {formatMetricValue(
      m.surprise_abs,
      m,
      true
    )}
    {m.surprise_pct != null ? <span className="text-muted"> ({m.surprise_pct > 0 ? '+' : ''}{m.surprise_pct.toFixed(1)}%)</span> : null}
  </span>
}

function MetricTable({ event }: { event: MarketEvent }) {
  return <div className="overflow-x-auto">
    <table className="w-full min-w-[960px] text-xs">
      <thead className="text-muted"><tr>
        <th className="py-1 pr-2 text-left font-medium">Metric</th>
        <th className="px-2 text-right font-medium">Expected</th>
        <th className="px-2 text-right font-medium">Actual</th>
        <th className="px-2 text-right font-medium">Surprise</th>
        <th className="px-2 text-right font-medium">Surprise z <Help text="Surprise divided by the standard deviation of earlier surprises for this metric (only releases before this one). Needs at least 8 earlier surprises; the percentile ranks |surprise| among them." /></th>
        <th className="px-2 text-right font-medium">Previous <Help text="Prior week as originally reported (captured at its own release). Unknown for history backfilled from today's data." /></th>
        <th className="px-2 text-right font-medium">Revised prev. <Help text="Prior week as shown in this release." /></th>
        <th className="pl-2 text-right font-medium">Move z <Help text="Not a surprise: how unusual the actual is versus the prior 156 weekly values of the same metric (demeaned), with its percentile." /></th>
      </tr></thead>
      <tbody>{event.metrics.map(m => <tr key={m.metric} className="border-t border-edge/60">
        <td className="py-1.5 pr-2 text-foreground">{m.label}<span className="ml-1 text-[10px] text-muted">{m.basis === 'change' ? 'w/w Δ' : 'level'}</span></td>
        <td className="px-2 text-right">
          {m.expected == null ? <Unavailable /> : <span
            className="font-mono text-foreground"
            title={`${m.expected_source ?? 'no source'} · ${m.expected_entered_at}`}
          >
            {formatMetricValue(
              m.expected,
              m
            )}
            {m.expected_quality === 'backfilled' ? <span
              className="text-amber"
              title="Recorded after the release (backfilled)"
            > *</span> : null}
          </span>}
        </td>
        <td className="px-2 text-right font-mono text-foreground">
          {m.actual == null ? <span
            className="text-muted"
            title="Not reported or not collected"
          >—</span> : formatMetricValue(
            m.actual,
            m
          )}
          {m.actual_latest != null && m.actual != null && m.actual_latest !== m.actual ? <div className="text-[10px] text-amber">now {formatMetricValue(
            m.actual_latest,
            m
          )}</div> : null}
          {m.actual_quality === 'current_vintage' ? <div
            className="text-[10px] text-muted"
            title="Backfilled from the current data vintage, not captured at release"
          >vintage</div> : null}
        </td>
        <td className="px-2 text-right"><SurpriseCell m={m} /></td>
        <td className="px-2 text-right font-mono">
          {m.surprise_z != null ? <>
            {formatZ(m.surprise_z)}
            <div className="text-[10px] text-muted">{formatPercentile(m.surprise_percentile)} · n={m.surprise_history_n}</div>
          </>
          : <span className="text-[10px] text-muted">{m.expected == null ? '—' : `history ${m.surprise_history_n ?? 0}/8`}</span>}
        </td>
        <td className="px-2 text-right font-mono text-subtle">{formatMetricValue(m.previous, m)}</td>
        <td className="px-2 text-right font-mono text-subtle">{formatMetricValue(m.revised_previous, m)}
          {m.previous_revision ? <div className="text-[10px] text-amber">rev {formatMetricValue(m.previous_revision, m, true)}</div> : null}</td>
        <td className="pl-2 text-right font-mono text-subtle">
          {formatZ(m.move_z)}
          {m.move_percentile != null ? <div className="text-[10px] text-muted">
            {formatPercentile(m.move_percentile)}
          </div> : null}
        </td>
      </tr>)}</tbody>
    </table>
  </div>
}

export function EventDetail({ id }: { id: string }) {
  const { data: detail, error } = useApi(signal =>
    call<MarketEventDetail>(`${API}/detail?id=${encodeURIComponent(id)}`, { signal }), [id])
  if (error) return <ErrorState message={error} />
  if (!detail) return <LoadingState label="Loading event…" />
  return <div className="space-y-3">
    <p className="text-[11px] text-muted">Scheduled {newYorkTime(detail.scheduled_at)} ({SCHEDULE_NOTE[detail.schedule_basis]}) · released {detail.released_at ? newYorkTime(detail.released_at) : 'time unknown'}{detail.released_basis ? ` (${RELEASE_NOTE[detail.released_basis] ?? detail.released_basis})` : ''}{detail.first_seen_at ? ` · first collected ${newYorkTime(detail.first_seen_at)}` : ''}</p>
    <MetricTable event={detail} />
    {detail.expectation_log.length ? <div>
      <h4 className="text-[11px] font-semibold text-subtle">Consensus log</h4>
      <ul className="mt-1 space-y-0.5 text-[11px] text-muted">{detail.expectation_log.map((e, i) => {
        const metric = detail.metrics.find(m => m.metric === e.metric)
        return <li key={i}><span className="font-mono">
          {e.entered_at}
        </span> · {metric?.label ?? e.metric}: <span className="font-mono text-foreground">
            {metric ? formatMetricValue(
              e.value,
              metric
            ) : e.value}
          </span>
          {e.raw_input ? ` (typed "${e.raw_input}")` : ''}{e.source ? ` · ${e.source}` : ''}{e.note ? ` · ${e.note}` : ''}{e.quality === 'backfilled' ? <span className="text-amber"> · backfilled after release</span> : null}</li>
      })}</ul>
    </div> : null}
    {detail.revisions.length ? <div>
      <h4 className="text-[11px] font-semibold text-subtle">Revisions and exclusions</h4>
      <ul className="mt-1 space-y-0.5 text-[11px] text-muted">{detail.revisions.map((r, i) => {
        const metric = detail.metrics.find(m => m.metric === r.metric)
        const change = metric ? `${formatMetricValue(r.old_value, metric)} → ${formatMetricValue(r.new_value, metric)}` : `${r.old_value} → ${r.new_value}`
        return <li key={i}><span className="font-mono">{r.observed_at}</span> · {metric?.label ?? r.metric}: {r.field === 'expected_excluded'
          ? <span className="text-amber">consensus entered after the data existed was excluded ({change})</span> : change}</li>
      })}</ul>
    </div> : null}
  </div>
}

function ReleasedTable({ events }: { events: MarketEvent[] }) {
  const [open, setOpen] = useState<string | null>(events[0]?.id ?? null)
  const headline = HEADLINE.map(name => events[0]?.metrics.find(m => m.metric === name)).filter((m): m is EventMetric => !!m)
  return <div className="overflow-x-auto">
    <table className="w-full min-w-[900px] text-xs">
      <thead className="text-muted"><tr>
        <th className="py-1 pr-2 text-left font-medium">Week ending</th>
        <th className="px-2 text-left font-medium">Released</th>
        {headline.map(m => <th
          key={m.metric}
          className="px-2 text-right font-medium"
        >
          {m.label.replace(
            / \(.*\)$/,
            ''
          )}
          <div className="text-[10px] font-normal">actual · surprise</div>
        </th>)}
        <th className="pl-2 text-right font-medium">Consensus</th>
      </tr></thead>
      <tbody>{events.map(event => {
        const byName = Object.fromEntries(event.metrics.map(m => [m.metric, m]))
        const isOpen = open === event.id
        return <Fragment key={event.id}>
          <tr
            className={`cursor-pointer border-t border-edge/60 hover:bg-white/[0.03] ${isOpen ? 'bg-white/[0.03]' : ''}`}
            {...rowAction(() => setOpen(isOpen ? null : event.id), isOpen)}
          >
            <td className="py-1.5 pr-2 font-mono text-foreground"><span className="mr-1 text-muted">{isOpen ? '▾' : '▸'}</span>{event.reference_period}</td>
            <td className="px-2 text-muted">{event.released_at ? newYorkTime(event.released_at) : 'time unknown'}</td>
            {headline.map(h => {
              const m = byName[h.metric]
              return <td key={h.metric} className="px-2 text-right font-mono">
                <span className="text-foreground">{formatMetricValue(m?.actual, h)}</span>
                <div className="text-[10px]">
                  {m?.expected == null ? <span className="text-muted">no consensus</span> : <span className={surpriseTone(m)}>
                    {formatMetricValue(
                      m.surprise_abs,
                      h,
                      true
                    )}
                    {m.surprise_z != null ? ` · ${formatZ(m.surprise_z)}` : ''}
                  </span>}
                </div>
              </td>
            })}
            <td className="pl-2 text-right">
              {event.consensus_entered ? <span className="text-foreground">{event.consensus_entered}/{event.metrics.length}</span> : <Unavailable label="none" />}
            </td>
          </tr>
          {isOpen ? <tr><td colSpan={headline.length + 3} className="bg-ink/50 p-3"><EventDetail id={event.id} /></td></tr> : null}
        </Fragment>
      })}</tbody>
    </table>
  </div>
}

// Page --------------------------------------------------------------------------------------------------
export function EventsPage() {
  const [limit, setLimit] = useState(12)
  const [edits, setEdits] = useState<Record<string, MarketEvent>>({})
  const upcomingLoad = useApi(signal => call<EventList>(`${API}/upcoming?type=eia_wpsr&limit=5`, { signal }))
  const { data: released, error: releasedError } = useApi(signal =>
    call<EventList>(`${API}/historical?type=eia_wpsr&limit=${limit}`, { signal }), [limit])
  const error = upcomingLoad.error ?? releasedError
  const upcoming = upcomingLoad.data && {
    ...upcomingLoad.data,
    events: upcomingLoad.data.events.map(event => edits[event.id] ? { ...event, ...edits[event.id] } : event),
  }
  const replace = (changed: MarketEvent) => setEdits(previous => ({ ...previous, [changed.id]: changed }))

  return <div className="space-y-5">
    <PageHeader
      eyebrow="Event database"
      title="Scheduled releases"
      subtitle="Scheduled releases with hand-entered consensus, the official actuals attached after each sync, and the surprise. This page tracks the EIA Weekly Petroleum Status Report."
    />
    {error ? <ErrorState message={`${error}. Run python events/sync.py (also part of python sync_fast.py).`} /> : null}

    <ContentPanel
      sources={['eia_weekly']}
      title="Upcoming"
      subtitle="Enter consensus before the release. It locks at the scheduled time; the official numbers attach automatically on the next sync."
    >
      {!upcoming && !error ? <LoadingState label="Loading upcoming events…" /> : null}
      {upcoming && !upcoming.events.length ? <NoData label="No scheduled events. Run python events/sync.py." /> : null}
      {upcoming ? <div className="grid gap-3 lg:grid-cols-2">{upcoming.events.map(e => <UpcomingCard key={e.id} event={e} onChange={replace} />)}</div> : null}
    </ContentPanel>

    <ContentPanel
      sources={['eia_weekly']}
      title="Released"
      subtitle="Expected vs actual. A missing consensus stays unavailable and never becomes a zero surprise. Click a week for every metric, previous vs revised values and the consensus log."
      actions={<div className="flex items-center gap-1 text-xs">
        {[
          12,
          26,
          52
        ].map(n => <button
          key={n}
          className={limit === n ? primary : button}
          onClick={() => setLimit(n)}
        >{n}w</button>)}
      </div>}
    >
      {!released && !error ? <LoadingState label="Loading released events…" /> : null}
      {released && !released.events.length ? <NoData label="No released events yet." /> : null}
      {released?.events.length ? <ReleasedTable key={limit} events={released.events} /> : null}
    </ContentPanel>
  </div>
}
