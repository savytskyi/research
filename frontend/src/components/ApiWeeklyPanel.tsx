import { Chip } from './Chip'
import { Fragment, useEffect, useState } from 'react'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'
import { type Tone } from '../lib/marketPulse'
import type { ApiNewsCandidate, ApiObservation, ApiStatus, ApiWeek, ApiWeeklyOverview } from '../types/apiWeekly'
import { fetchJson } from '../lib/http.ts'
import { signed } from '../lib/numbers.ts'

// API Weekly Statistical Bulletin vs EIA WPSR. Figures are entered by hand: no free source permits
// automated collection. Status, cross-checks and differences come from /api/events/api-weekly; this panel lays them out
// and posts new entries. A conflict is shown as a conflict, never resolved here. A single secondary source is shown
// as "reported / unverified"; news candidates from Hermes are listed for approval and never recorded on their own.

const ENDPOINT = '/api/events/api-weekly'
const STATUS_TONE: Record<ApiStatus, Tone> = { verified: 'positive', unverified: 'warning', conflict: 'negative', missing: 'muted' }
const STATUS_TITLE: Record<ApiStatus, string> = {
  verified: 'Confirmed by the API bulletin itself or by two sources that agree within rounding',
  unverified: 'Reported by one secondary source only. Shown and counted in this panel; Event Studies use verified values only',
  conflict: 'Sources disagree. No value is used until the incorrect observation is rejected. Use its numeric ID without # and give a reason. Run python -m backend.collectors.api_weekly.cli reject ID --reason "explanation"',
  missing: 'Nothing entered for this week'
}
const STATUS_LABEL: Record<ApiStatus, string> = { verified: 'verified', unverified: 'reported / unverified', conflict: 'conflict', missing: 'missing' }
const METRIC_SHORT: Record<string, string> = {
  crude_inventories: 'Crude', gasoline_inventories: 'Gasoline', distillate_inventories: 'Distillate', cushing_inventories: 'Cushing'
}
const input = 'w-full rounded border border-edge bg-ink px-2 py-1 text-xs text-foreground placeholder:text-muted focus:border-accent/60 focus:outline-none'


function digitsFor(precision: number | null) {
  if (precision == null || precision >= 1) return precision == null ? 2 : 0
  return Math.min(3, Math.max(1, Math.round(-Math.log10(precision))))
}

function newYork(iso: string | null) {
  if (!iso) return '—'
  return new Date(iso).toLocaleString(
    'en-US',
    {
      timeZone: 'America/New_York',
      weekday: 'short',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit'
    }
  ) + ' ET'
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  return fetchJson(path, { cache: 'no-store', headers: { 'content-type': 'application/json' }, signal: AbortSignal.timeout(60_000), ...init })
}

function Observations({ rows }: { rows: ApiObservation[] }) {
  if (!rows.length) return <p className="text-[11px] text-muted">No entries.</p>
  return (
    <ul className="space-y-1 text-[11px]">
      {rows.map(o => (
        <li key={o.id} className={o.state === 'current' ? 'text-foreground' : 'text-muted line-through decoration-line/60'}>
          <span className="font-mono">#{o.id}</span> {o.source}{o.source_kind === 'primary' ? ' (API bulletin)' : ''}: <span className="font-mono">
            {signed(
              o.value,
              3
            )}
          </span> mb
          <span className="text-muted"> · entered as “{o.raw_input}” · read {new Date(o.retrieved_at).toISOString().slice(0, 16).replace('T', ' ')}Z
            {o.released_at ? ` · source says released ${newYork(o.released_at)}` : ''}
            {o.state !== 'current' ? ` · ${o.state}` : ''}{o.rejected_reason ? `: ${o.rejected_reason}` : ''}{o.note ? ` · ${o.note}` : ''}</span>
          {o.source_url ? <> · <a href={o.source_url} target="_blank" rel="noreferrer" className="text-accent-text hover:underline">source ↗</a></> : null}
        </li>
      ))}
    </ul>
  )
}

function EntryForm({ data, onSaved }: { data: ApiWeeklyOverview; onSaved: (body: ApiWeeklyOverview) => void }) {
  const due = data.weeks.find(w => w.scheduled_at && Date.parse(w.scheduled_at) <= Date.now())?.reference_period ?? ''
  const [week, setWeek] = useState(due)
  const [kind, setKind] = useState<'actual' | 'consensus'>('actual')
  const [source, setSource] = useState('')
  const [sourceKind, setSourceKind] = useState<'secondary' | 'primary'>('secondary')
  const [url, setUrl] = useState('')
  const [values, setValues] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!week && due) setWeek(due)
  }, [due, week])
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    setSaving(true)
    setError(null)
    try {
      const filled = Object.fromEntries(Object.entries(values).filter(([, v]) => v.trim() !== ''))
      const body = await call<{ overview: ApiWeeklyOverview }>(`${ENDPOINT}/observations`, {
        method: 'POST',
        body: JSON.stringify({ week_ending: week, kind, source, source_kind: sourceKind, source_url: url || null, values: filled })
      })
      setValues({})
      onSaved(body.overview)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }
  return (
    <form onSubmit={submit} className="mt-3 rounded-lg border border-accent/30 bg-ink/60 p-3">
      <p className="mb-2 text-[11px] text-muted">One source per entry. Weekly change, + build / − draw, with units: <code>-1.2m</code>, <code>+450k</code>, <code>draw 1.2m</code>. Empty fields are skipped, never read as zero. Read time is recorded as now.</p>
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        <label className="flex flex-col gap-1 text-[11px] text-muted">Week ending (Friday)
          <input className={input} type="date" value={week} onChange={e => setWeek(e.target.value)} required />
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted">Figure
          <select className={input} value={kind} onChange={e => setKind(e.target.value as 'actual' | 'consensus')}>
            <option value="actual">API reported change</option>
            <option value="consensus">Consensus forecast</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted">Source
          <input className={input} value={source} onChange={e => setSource(e.target.value)} placeholder="Report or publisher name" required maxLength={80} />
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted">Source type
          <select className={input} value={sourceKind} onChange={e => setSourceKind(e.target.value as 'secondary' | 'primary')}>
            <option value="secondary">Secondary (news, calendar)</option>
            <option value="primary">API bulletin itself</option>
          </select>
        </label>
        {data.metrics.map(m => (
          <label key={m.metric} className="flex flex-col gap-1 text-[11px] text-muted">{METRIC_SHORT[m.metric] ?? m.label} (mb)
            <input className={input} value={values[m.metric] ?? ''} placeholder="not entered" aria-label={`${m.label} ${kind}`}
              onChange={e => setValues(v => ({ ...v, [m.metric]: e.target.value }))} />
          </label>
        ))}
        <label className="flex flex-col gap-1 text-[11px] text-muted sm:col-span-2 xl:col-span-4">Source URL (optional)
          <input className={input} type="url" value={url} onChange={e => setUrl(e.target.value)} placeholder="https://…" maxLength={500} />
        </label>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-3">
        <button
          type="submit"
          disabled={saving}
          className="rounded border border-accent/50 px-3 py-1 text-xs font-semibold text-accent-text hover:bg-accent/10 disabled:opacity-50"
        >
          {saving ? 'Saving…' : 'Save entry'}
        </button>
        {error ? <span role="alert" className="text-[11px] text-negative">{error}</span> : null}
      </div>
    </form>
  )
}

function NewsCandidates({ data, onSaved }: { data: ApiWeeklyOverview; onSaved: (body: ApiWeeklyOverview) => void }) {
  const news = data.news
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  if (!news) return null
  async function decide(item: ApiNewsCandidate, decision: 'approve' | 'dismiss') {
    setBusy(item.article_id)
    setError(null)
    try {
      const body = await call<{ overview: ApiWeeklyOverview }>(
        `${ENDPOINT}/news-review`,
        {
          method: 'POST',
          body: JSON.stringify({
            article_id: item.article_id,
            decision
          })
        }
      )
      onSaved(body.overview)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }
  return (
    <div className="mt-3 rounded-lg border border-edge bg-ink/40 p-3">
      <p className="text-[11px] text-muted">
        <span className="font-semibold text-foreground">News candidates</span> parsed by {news.extracted_by ?? 'headline pattern'} from items Hermes already received ({news.sources.map(s => s.feed).join(', ') || 'no allowed source'}).
        Nothing is published until you approve it; an approved candidate is recorded as a single secondary source.
        {news.excluded.length ? <> Not read for licence reasons: {news.excluded.map(e => e.source).join(', ')}.</> : null}
      </p>
      {!news.available ? <p className="mt-1 text-[11px] text-amber">Hermes news unavailable: {news.problem}</p> : null}
      {error ? <p role="alert" className="mt-1 text-[11px] text-negative">{error}</p> : null}
      {news.candidates.length ? (
        <ul className="mt-2 space-y-1 text-[11px]">
          {news.candidates.map(c => (
            <li key={c.article_id} className={c.review === 'pending' ? 'text-foreground' : 'text-muted'}>
              <span className="font-mono">
                {c.week_ending ?? '?'}
              </span> · {METRIC_SHORT[c.metric] ?? c.metric} <span className="font-mono">
                {signed(
                  c.value,
                  digitsFor(c.precision)
                )}
              </span> mb
              <span className="text-muted"> · {c.source}, published {newYork(c.published_at)} · “{c.title}”</span>
              {c.url ? <> · <a href={c.url} target="_blank" rel="noreferrer" className="text-accent-text hover:underline">source ↗</a></> : null}
              {c.issue ? <span className="text-amber"> · {c.issue}</span> : null}
              {c.review === 'pending' ? (
                <span className="ml-2 inline-flex gap-1">
                  <button
                    type="button"
                    disabled={busy !== null || Boolean(c.issue)}
                    onClick={() => decide(
                      c,
                      'approve'
                    )}
                    className="rounded border border-positive/50 px-1.5 text-[10px] text-positive hover:bg-positive/10 disabled:opacity-40"
                  >Approve</button>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => decide(
                      c,
                      'dismiss'
                    )}
                    className="rounded border border-edge px-1.5 text-[10px] text-muted hover:text-foreground disabled:opacity-40"
                  >Dismiss</button>
                </span>
              ) : <span className="ml-1">· {c.review}{c.observation_id ? ` as #${c.observation_id}` : ''}</span>}
            </li>
          ))}
        </ul>
      ) : <p className="mt-1 text-[11px] text-muted">No candidate headlines in the last 120 days.</p>}
    </div>
  )
}

function WeekRows({ week, metric, open, toggle }: { week: ApiWeek; metric: string; open: boolean; toggle: () => void }) {
  const m = week.metrics.find(x => x.metric === metric)
  if (!m) return null
  const digits = digitsFor(m.precision)
  const eiaPending = m.eia_actual == null
  return (
    <Fragment>
      <tr className="border-t border-edge/60 align-top">
        <td className="whitespace-nowrap py-1.5 pr-3 font-mono text-foreground">
          <button type="button" onClick={toggle} aria-expanded={open} className="hover:text-accent-text">{open ? '▾' : '▸'} {week.reference_period}</button>
        </td>
        <td className="whitespace-nowrap py-1.5 pr-3">
          <Chip label={STATUS_LABEL[m.status]} tone={STATUS_TONE[m.status]} title={STATUS_TITLE[m.status]} allowShrink />
          {m.revised ? <span
            className="ml-1 text-[10px] text-amber"
            title="A source changed its figure; the earlier entry is kept"
          >revised</span> : null}
        </td>
        <td className="py-1.5 pr-3 text-right font-mono text-foreground">{signed(m.value, digits)}</td>
        <td
          className="py-1.5 pr-3 text-right font-mono text-muted"
          title={m.expected_source ? `${m.expected_source}${m.expected_quality === 'backfilled' ? ' (recorded after the release)' : ''}` : 'No consensus entered'}
        >
          {signed(m.expected)}
        </td>
        <td
          className="py-1.5 pr-3 text-right font-mono text-foreground"
          title={eiaPending ? (week.eia?.scheduled_at ? `EIA due ${newYork(week.eia.scheduled_at)}` : 'EIA not yet published') : 'EIA first print'}
        >
          {eiaPending ? <span className="text-muted">pending</span> : signed(m.eia_actual)}
        </td>
        <td className="py-1.5 pr-3 text-right font-mono">{m.difference == null ? '—' : signed(m.difference)}</td>
        <td className="py-1.5 pr-3">
          {m.direction_match == null ? <span className="text-muted">—</span> : m.direction_match ? <span className="text-positive">same</span> : <span className="text-negative">opposite</span>}
        </td>
        <td className="py-1.5 text-muted">{m.sources.join(', ') || '—'}</td>
      </tr>
      {open ? (
        <tr><td colSpan={8} className="pb-2 pl-5">
          <p className="mb-1 text-[11px] text-muted">API scheduled {newYork(week.scheduled_at)}{week.schedule_basis === 'override' ? ' (API published calendar)' : week.schedule_basis === 'holiday_rule' ? ' (holiday-delayed)' : ''}
            {week.released_at ? ` · released ${newYork(week.released_at)} (${week.released_basis})` : ''}</p>
          <Observations rows={m.observations} />
          {m.consensus.observations.length ? <>
            <p className="mt-1 text-[11px] text-muted">Consensus entries{m.consensus.status === 'divergent' ? ' (sources differ)' : ''}:</p>
            <Observations rows={m.consensus.observations.map(o => ({
              ...o,
              state: 'current' as const
            }))} />
          </> : null}
        </td></tr>
      ) : null}
    </Fragment>
  )
}

export function ApiWeeklyPanel() {
  const [data, setData] = useState<ApiWeeklyOverview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [metric, setMetric] = useState('crude_inventories')
  const [open, setOpen] = useState<string | null>(null)
  const [entering, setEntering] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    call<ApiWeeklyOverview>(`${ENDPOINT}?limit=12`, { signal: controller.signal }).then(body => {
      if (!controller.signal.aborted) setData(body)
    })
      .catch(e => {
        if (controller.signal.aborted) return
        setError(e instanceof Error ? e.message : String(e))
      })
    return () => {
      controller.abort()
    }
  }, [])
  const summary = data?.summary.find(s => s.metric === metric)
  return (
    <section className="min-w-0 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-edge px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">API vs EIA weekly inventories</h2>
        <div className="text-[11px] text-muted">
          {data?.next_release ? `Next API: ${newYork(data.next_release.scheduled_at)} · week ending ${data.next_release.reference_period}` : 'Entered by hand'}
        </div>
        <DataFreshness sources={['api_weekly', 'eia_weekly']} className="basis-full" />
      </div>
      <div className="px-4 py-3">
        {error ? <ErrorState message={error} /> : !data ? <LoadingState /> : (
          <>
            <p className="text-[11px] text-muted">Entered by hand. {data.collection.reason} API publishes {data.collection.schedule}. Changes in million barrels, + build / − draw. EIA is the first print of the same week (commercial crude ex-SPR).</p>
            <div className="mt-2 flex flex-wrap items-center gap-1" role="tablist" aria-label="Metric">
              {data.metrics.map(m => (
                <button
                  key={m.metric}
                  role="tab"
                  aria-selected={metric === m.metric}
                  type="button"
                  onClick={() => setMetric(m.metric)}
                  className={`rounded border px-2 py-0.5 text-[11px] ${metric === m.metric ? 'border-accent/60 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}
                >
                  {METRIC_SHORT[m.metric] ?? m.label}
                </button>
              ))}
              <button
                type="button"
                onClick={() => setEntering(v => !v)}
                className="ml-auto rounded border border-edge px-2 py-0.5 text-[11px] text-foreground hover:border-accent/60"
              >
                {entering ? 'Close entry' : 'Enter API figures'}
              </button>
            </div>
            {entering ? <EntryForm data={data} onSaved={setData} /> : null}
            <NewsCandidates data={data} onSaved={setData} />
            {summary && summary.n ? (
              <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-4">
                <div>
                  <dt className="text-[10px] uppercase tracking-wider text-muted">Weeks compared</dt>
                  <dd
                    className="text-foreground"
                    title={summary.n_conflict_excluded ? `${summary.n_conflict_excluded} week(s) with unresolved conflicts are left out` : undefined}
                  >{summary.n} ({summary.n_verified} verified, {summary.n_reported} reported){summary.n_conflict_excluded ? <span className="text-negative"> · {summary.n_conflict_excluded} conflict excluded</span> : null}</dd>
                </div>
                <div>
                  <dt className="text-[10px] uppercase tracking-wider text-muted">Same direction</dt>
                  <dd className="text-foreground">{summary.direction_matches}/{summary.n}</dd>
                </div>
                <div>
                  <dt className="text-[10px] uppercase tracking-wider text-muted">Mean |EIA − API|</dt>
                  <dd className="text-foreground">{summary.mean_abs_difference?.toFixed(2)} mb</dd>
                </div>
                <div>
                  <dt className="text-[10px] uppercase tracking-wider text-muted">Correlation</dt>
                  <dd
                    className="text-foreground"
                    title="Shown from 8 weeks"
                  >
                    {summary.correlation == null ? `— (${summary.n}/8 weeks)` : summary.correlation.toFixed(2)}
                  </dd>
                </div>
              </dl>
            ) : <p className="mt-3 text-[11px] text-muted">No week has both an API figure and an EIA release yet.</p>}
            {data.weeks.length ? (
              <div className="mt-3 overflow-x-auto">
                <table className="w-full min-w-[640px] text-xs">
                  <thead><tr className="text-left text-[10px] uppercase tracking-wider text-muted">
                    <th className="pb-1 pr-3 font-normal">Week ending</th><th className="pb-1 pr-3 font-normal">API status</th>
                    <th className="pb-1 pr-3 text-right font-normal">API</th><th className="pb-1 pr-3 text-right font-normal">Consensus</th>
                    <th className="pb-1 pr-3 text-right font-normal">EIA</th><th className="pb-1 pr-3 text-right font-normal">EIA − API</th>
                    <th className="pb-1 pr-3 font-normal">Direction</th><th className="pb-1 font-normal">Sources</th>
                  </tr></thead>
                  <tbody>
                    {data.weeks.map(w => <WeekRows key={w.reference_period} week={w} metric={metric} open={open === w.reference_period}
                      toggle={() => setOpen(o => o === w.reference_period ? null : w.reference_period)} />)}
                  </tbody>
                </table>
              </div>
            ) : <p className="mt-3 text-[11px] text-muted">No API week is due or entered yet.</p>}
          </>
        )}
      </div>
    </section>
  )
}
