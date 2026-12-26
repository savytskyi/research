import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { PageHeader } from '../../components/PageHeader.tsx'
import { ContentPanel } from '../../components/ContentPanel.tsx'
import { LoadingState } from '../../components/LoadingState.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { loadCollection, loadLive, manageCollection, seriesLabel, type Backfill, type Interval, type LiveData, type Overview } from './data.ts'

import { OptionsCoverage } from './Options.tsx'

const button = 'rounded border border-edge px-3 py-1 text-sm text-accent-text disabled:opacity-50'
const field = 'rounded border border-edge bg-panel px-2 py-1'
const intervals: Interval[] = ['1d', '1m']
const intervalText = { '1d': 'Daily', '1m': 'One minute' }
const time = (value: string) => new Date(value).toLocaleString()

function Job({ job }: { job: Backfill }) {
  const state = job.status === 'scanned' ? 'Scan finished' : job.status
  return <li>{intervalText[job.interval]} · {state} · {job.cursor_date} through {job.end_date} (exclusive)
    {job.floor_date ? ` · Target starts ${job.floor_date}` : null}{job.error ? ` · ${job.error}` : null}</li>
}

export default function Collection() {
  const [revision, setRevision] = useState(0)
  const { data, error, loading } = useApi(loadCollection, [], { refreshKey: revision })
  return <>
    <PageHeader
      eyebrow="Administration"
      title="Equity collection"
      subtitle="Collection settings, backfill progress and provider status."
      actions={<button
        className={button}
        onClick={() => setRevision(value => value + 1)}
      >Refresh</button>}
    />
    {loading && <LoadingState label="Loading collection status…" />}
    {error && <p role="alert" className="text-negative">{error}</p>}
    {data && <div className="space-y-4">
      <OptionsCoverage />
      <ContentPanel title="Collection settings" sources={[]}>
        <p className="text-sm text-muted">Next scheduler attempt {data.next_collection ? time(data.next_collection) : 'unavailable'}.</p>
        <Link className="text-sm text-accent-text" to="/equities/instruments">Find an instrument</Link>
        <ul className="mt-2 space-y-3 text-sm">
          {data.settings.map(policy => <li key={policy.instrument_id}>
            <Link className="text-accent-text" to={`/equities/instruments/${policy.instrument_id}`}>{policy.symbol}</Link>
            {' · '}{policy.enabled ? policy.intervals.map(value => intervalText[value]).join(', ') || 'Quotes' : 'Paused'}
            {' · Priority '}{policy.priority}
            <ul className="ml-4 text-xs text-muted">
              {data.jobs.filter(job => job.instrument_id === policy.instrument_id).map(job => <Job key={job.interval} job={job} />)}
            </ul>
          </li>)}
        </ul>
      </ContentPanel>
      <ContentPanel title="Providers" sources={[]}>
        <ul className="space-y-1 text-sm">
          {Object.entries(data.providers).map(([name, row]) => <li key={name}>{name} · {row.status}{row.reason ? ` · ${row.reason}` : null}</li>)}
          {Object.entries(data.cooldowns).map(([name, until]) => <li key={name}>{name} cooldown until {time(new Date(until * 1000).toISOString())}</li>)}
          {Object.entries(data.fmp_probe).map(([series, row]) => <li key={series}>FMP {series} · {row.status}
            {row.reason ? ` · ${row.reason}` : null}{row.checked_at ? ` · ${time(row.checked_at)}` : null}</li>)}
          {Object.entries(data.provider_attempts).flatMap(([key, attempts]) => Object.entries(attempts)
            .filter(([, outcome]) => outcome.reason)
            .map(([provider, row]) => <li key={`${key}:${provider}`}>{key.split(':').slice(0, 2).join(' · ')} · {provider} · {row.reason}</li>))}
        </ul>
      </ContentPanel>
    </div>}
  </>
}

export function InstrumentCollection({ data, reload }: { data: Overview; reload: () => void }) {
  const [live, setLive] = useState<LiveData>(data)
  const streaming = data.collection.enabled && (data.collection.stream_quotes || data.collection.stream_minutes)
  const instrumentId = data.instrument.id
  useEffect(() => {
    if (!streaming) return
    const controller = new AbortController()
    let pending = false
    const timer = window.setInterval(async () => {
      if (pending || document.hidden) return
      pending = true
      try {
        const status = await loadLive(instrumentId, controller.signal)
        if (!controller.signal.aborted) setLive(status)
      } catch {
        // Keep the last delivered quote and mark it stale when its receipt time ages.
        if (!controller.signal.aborted) setLive(previous => ({
          ...previous, stream: previous.stream ? { ...previous.stream, status: 'unavailable' } : null
        }))
      } finally { pending = false }
    }, 5000)
    return () => {
      window.clearInterval(timer)
      controller.abort()
    }
  }, [streaming, instrumentId])
  const [policy, setPolicy] = useState(data.collection)
  const [interval, setInterval] = useState<Interval>('1d')
  const [from, setFrom] = useState('')
  const [through, setThrough] = useState('')
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  async function submit(action: Record<string, unknown>) {
    setSaving(true)
    setMessage('')
    try {
      await manageCollection({ id: data.instrument.id, ...action })
      reload()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Collection update failed')
    } finally { setSaving(false) }
  }
  const { instrument_id: _id, ...settings } = policy
  return <ContentPanel title="Collection" sources={[]} actions={<button className={button} onClick={reload}>Refresh</button>}>
    <dl className="space-y-1 text-sm">
      {data.series.map(series => <div key={`${series.interval}:${series.key}`}>
        <dt>{intervalText[series.interval]} · {seriesLabel(series)}</dt>
        <dd className="text-muted">{series.bar_count?.toLocaleString()} bars · {series.first_date} to {series.last_date}
          {series.last_collected_at ? ` · Stored ${time(series.last_collected_at)}` : null}</dd>
      </div>)}
      {data.gaps.map(gap => <div key={`${gap.provider}:${gap.interval}`}>
        <dt>{gap.provider} · {intervalText[gap.interval]} missing</dt>
        <dd className="text-muted">{gap.missing.toLocaleString()} expected bars across {gap.sessions} sessions · {gap.first} to {gap.last}</dd>
      </div>)}
    </dl>
    {Boolean(data.gap_dates?.length) && <details className="mt-2 text-sm text-muted">
      <summary>Recent missing sessions</summary>
      <ul>{data.gap_dates?.map(row => <li key={`${row.provider}:${row.interval}:${row.date}`}>
        {row.date} · {row.provider} · {intervalText[row.interval]} · {row.missing} missing</li>)}</ul>
    </details>}
    {live.stream && <p className="my-2 text-sm">Stream {live.stream.status} · {live.stream.feed} · {live.stream.session} session · {time(live.stream.checked_at)}
      {live.stream.error ? ` · ${live.stream.error}` : null}</p>}
    {live.quote && <div className="my-2 text-sm">
      <p>Bid {live.quote.bid ?? '—'} · Ask {live.quote.ask ?? '—'} · Last {live.quote.last ?? '—'}</p>
      <p className="text-muted">{live.quote.feed} · Received {time(live.quote.received_at)}
        {' · '}{Date.now() - new Date(live.quote.received_at).getTime() > 30_000 ? 'Stale' : 'Recent'}
        {live.quote.trade_at ? ` · Last trade ${time(live.quote.trade_at)}` : null}</p>
    </div>}
    {(data.instrument.references.ibkr || data.instrument.references.fmp) && <form className="my-4 space-y-2 text-sm" onSubmit={event => {
        event.preventDefault()
        void submit({ action: 'settings', ...settings })
      }}>
        <fieldset className="flex flex-wrap gap-3" disabled={saving}>
          <label><input type="checkbox" checked={policy.enabled} onChange={event => setPolicy({ ...policy, enabled: event.target.checked })} /> Enabled</label>
          {intervals.map(value => <label key={value}><input type="checkbox" checked={policy.intervals.includes(value)} onChange={event => {
            const selected = event.target.checked
            setPolicy({ ...policy, intervals: selected ? [...policy.intervals, value] : policy.intervals.filter(i => i !== value),
              stream_minutes: value === '1m' && !selected ? false : policy.stream_minutes })
          }} /> {intervalText[value]}</label>)}
          {data.instrument.references.ibkr && <>
          <label><input
            type="checkbox"
            checked={policy.stream_quotes}
            onChange={event => setPolicy({
              ...policy,
              stream_quotes: event.target.checked
            })}
          /> Stream quotes</label>
          <label><input type="checkbox" checked={policy.stream_minutes} disabled={!policy.intervals.includes('1m')}
            onChange={event => setPolicy({ ...policy, stream_minutes: event.target.checked })} /> Stream minutes</label>
        </>}
          <label>Priority <input className={`${field} w-20`} type="number" min={0} max={100} required value={policy.priority}
            onChange={event => setPolicy({ ...policy, priority: event.target.valueAsNumber })} /></label>
          <button type="submit" className={button}>Save settings</button>
        </fieldset>
      </form>}
    {data.instrument.references.ibkr && <>
      <form className="flex flex-wrap items-end gap-3 text-sm" onSubmit={event => {
        event.preventDefault()
        void submit({ action: 'backfill', interval, from, through })
      }}>
        <label>Backfill interval <select className={field} value={interval} onChange={event => setInterval(event.target.value as Interval)}>
          {intervals.map(value => <option key={value} value={value}>{intervalText[value]}</option>)}
        </select></label>
        <label>From (optional) <input className={field} type="date" value={from} onChange={event => setFrom(event.target.value)} /></label>
        <label>Through (optional) <input className={field} type="date" value={through} onChange={event => setThrough(event.target.value)} /></label>
        <button
          type="submit"
          className={button}
          disabled={saving || !data.collection.enabled || !data.collection.intervals.includes(interval)}
        >Queue backfill</button>
      </form>
      <p className="mt-1 text-xs text-muted">Leave dates blank to scan from the most recent closed session back to IBKR’s reported history boundary.</p>
    </>}
    {message && <p className="text-sm text-negative" role="alert">{message}</p>}
    <ul className="mt-3 text-sm text-muted">{data.jobs.map(job => <Job key={job.interval} job={job} />)}</ul>
    <Link className="mt-2 block text-sm text-accent-text" to="/equities/collection">All equity collection activity</Link>
  </ContentPanel>
}
