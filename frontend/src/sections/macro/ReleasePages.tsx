import { dateInZone } from '../../../shared/lib/format.ts'
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { SourceLink } from '../../components/PhysicalEvidence'
import { getJson } from '../../charts/data/adapters'
import { useApi } from '../../hooks/useApi'
import { chartLink, countries, type CalendarPage, type Release, type ReleaseEvent } from '../../../shared/macro/calendar'

const input = 'mt-1 block w-full rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground'
const link = 'text-accent-text hover:underline'
const button = 'rounded-md border border-edge px-3 py-1.5 text-sm disabled:opacity-40'
const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 8 })
const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
const displayValue = (value: number | null | undefined) => value == null ? '—' : number.format(value)

function readingUnit(row: Release, event: ReleaseEvent) {
  return row.value_unit || event.unit
}

function releaseTime(row: Release, zone: string) {
  return row.scheduled_at ? new Intl.DateTimeFormat(undefined, {
    timeZone: zone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(new Date(row.scheduled_at)) : 'Time unconfirmed'
}

function ReleaseTable({ data, zone, detail = false, calendarSearch = '' }: {
  data: CalendarPage
  zone: string
  detail?: boolean
  calendarSearch?: string
}) {
  if (!data.releases.length) return <NoData label={detail ? 'No historical dates have been collected for this event.' : 'No releases match these filters.'} />
  return <div className="overflow-x-auto rounded-xl border border-edge bg-panel">
    <table className="w-full border-collapse text-left text-sm">
      <thead className="border-b border-edge bg-ink/60 text-xs text-muted">
        <tr>{['Release date', detail ? 'Reference / source' : 'Event', 'Actual', 'Previous', 'Latest revision', 'Forecast', 'Surprise']
          .map((header, index) => <th scope="col" className={`whitespace-nowrap px-3 ${index >= 2 ? 'text-right' : ''}`} key={header}>{header}</th>)}</tr>
      </thead>
      <tbody className="divide-y divide-edge">
        {data.releases.map(row => {
          const event = data.events[row.event]
          const unit = readingUnit(row, event)
          const revisions = row.revisions ?? []
          const latest = row.latest_revision ?? revisions.at(-1)
          const day = row.scheduled_at ? dateInZone(row.scheduled_at, zone) : row.date
          return <tr key={`${row.event}/${row.date}`} className="align-top">
            <td className="whitespace-nowrap px-4 py-3">
              <div className="font-mono">{day}</div>
              <div className="text-xs text-muted">{releaseTime(row, zone)}{row.tentative ? ' · Tentative' : ''}</div>
              {row.meeting_start && row.meeting_start !== row.date && <div className="text-xs text-muted">Meeting starts {row.meeting_start}</div>}
            </td>
            <td className="min-w-52 px-4 py-3">
              {detail ? <>
                <div>{row.title || row.reference || event.name}</div>
                {row.title && row.reference ? <div className="text-xs text-muted">{row.reference}</div> : null}
                <SourceLink url={row.source_url} label={row.source} />
              </> : <>
                <Link className={link} to={`/macro/releases/${row.event}`} state={{ calendarSearch }}>
                  {row.title || event.name}
                </Link>
                <div className="mt-1 text-xs text-muted">{countries[event.country]} · {event.importance}{row.reference ? ` · ${row.reference}` : ''}</div>
              </>}
            </td>
            <td className="px-3 text-right">
              <span className="font-mono">{displayValue(row.actual)}</span>
              {row.actual != null && <div className="text-xs text-muted">
                {unit}{row.actual_basis ? ` · ${row.actual_basis}` : ''}
              </div>}
            </td>
            <td className="px-3 text-right tabular-nums">{displayValue(row.previous)}</td>
            <td className="px-3 text-right">
              {revisions.length > 0 ? <details>
                <summary className="cursor-pointer whitespace-nowrap font-mono">{displayValue(latest?.value)} <span className="text-xs text-muted">({revisions.length})</span></summary>
                <ul className="mt-2 space-y-1 whitespace-nowrap text-xs">
                  {[...revisions].reverse().map(revision => <li key={revision.date}>
                    {revision.date} · {displayValue(revision.value)} · {revision.unit}
                  </li>)}
                </ul>
              </details> : <span className="font-mono">{displayValue(latest?.value)}</span>}
              {latest && <div className="whitespace-nowrap text-xs text-muted">{latest.date}</div>}
            </td>
            <td className="px-3 text-right">
              <span className="font-mono">{displayValue(row.forecast?.value)}</span>
              {row.forecast && <div className="text-xs text-muted" title={row.forecast.captured_at}>{row.forecast.source} · Pre-release</div>}
            </td>
            <td className="whitespace-nowrap px-3 text-right tabular-nums">
              {row.surprise == null ? '—' : `${row.surprise > 0 ? '+' : ''}${displayValue(row.surprise)} pp`}
            </td>
          </tr>
        })}
      </tbody>
    </table>
  </div>
}

function Pagination({ total, offset, change }: { total: number; offset: number; change: (offset: number) => void }) {
  if (total <= 50 && !offset) return null
  return <nav aria-label="Release pages" className="flex flex-wrap items-center justify-between gap-3 text-xs text-muted">
    <span>{total && offset < total ? `${offset + 1}–${Math.min(offset + 50, total)} of ${total}` : `${total} releases`}</span>
    <div className="flex gap-2">
      <button type="button" className={button} disabled={!offset} onClick={() => change(Math.max(0, offset - 50))}>Previous</button>
      <button type="button" className={button} disabled={offset + 50 >= total} onClick={() => change(offset + 50)}>Next</button>
    </div>
  </nav>
}

const shownZone = (params: URLSearchParams) => params.get('zone') === 'UTC' ? 'UTC' : localZone

export default function ReleasesPage() {
  const [params, setParams] = useSearchParams()
  const zone = shownZone(params)
  const offset = Number(params.get('offset')) || 0
  const search = new URLSearchParams(params)
  search.set('zone', zone)
  search.delete('event')
  const query = search.toString()
  const { data, error, loading } = useApi((signal) => getJson<CalendarPage>(`/api/macro/calendar?${query}`, signal), [query])
  const update = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (key !== 'offset') next.delete('offset')
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { preventScrollReset: true })
  }
  const options = (field: 'category' | 'importance') =>
    [...new Set(Object.values(data?.events ?? {}).map(item => item[field]))].sort()

  return <div className="space-y-4">
    <PageHeader eyebrow="Macro · Macroeconomics" title="Economic calendar"
      subtitle="Track economic releases and central bank decisions. Open an event to see its release history." />
    <div className="flex flex-wrap gap-2" aria-label="Release window">
      {[['upcoming', 'Upcoming'], ['history', 'History'], ['all', 'All releases']].map(([value, name]) =>
        <button type="button" key={value} aria-pressed={(params.get('view') || 'upcoming') === value}
          className={`${button} ${(params.get('view') || 'upcoming') === value ? 'bg-accent/15 text-accent-text' : 'bg-panel text-muted'}`}
          onClick={() => update('view', value === 'upcoming' ? '' : value)}>{name}</button>)}
    </div>
    <div className="grid gap-3 rounded-xl border border-edge bg-panel p-4 sm:grid-cols-3 xl:grid-cols-6">
      <label className="text-xs text-muted">Economy
        <select className={input} value={params.get('country') ?? ''} onChange={event => update('country', event.target.value)}>
          <option value="">All economies</option>
          {Object.entries(countries).map(([code, name]) => <option value={code} key={code}>{name}</option>)}
        </select>
      </label>
      {(['category', 'importance'] as const).map(field => <label className="text-xs capitalize text-muted" key={field}>{field}
        <select className={input} value={params.get(field) ?? ''} onChange={event => update(field, event.target.value)}>
          <option value="">All</option>
          {options(field).map(value => <option value={value} key={value}>{value}</option>)}
        </select>
      </label>)}
      {([['from', 'From'], ['to', 'Through']] as const).map(([key, name]) =>
        <label key={key} className="text-xs text-muted">{name}
          <input type="date" className={input} value={params.get(key) ?? ''} onChange={event => update(key, event.target.value)} />
        </label>)}
      <label className="text-xs text-muted">Time zone
        <select className={input} value={params.get('zone') === 'UTC' ? 'UTC' : ''} onChange={event => update('zone', event.target.value)}>
          <option value="">Local · {localZone}</option><option value="UTC">UTC</option>
        </select>
      </label>
    </div>
    {loading && <LoadingState compact label="Loading the economic calendar…" />}
    {error && <ErrorState message={error} />}
    {!loading && !error && data && (data.updated_at ? <>
      <ReleaseTable data={data} zone={zone} calendarSearch={params.toString()} />
      <Pagination total={data.total} offset={offset} change={value => update('offset', value ? String(value) : '')} />
      <p className="text-xs text-muted">
        Importance is assigned by event type. A dash indicates missing evidence. Times are scheduled. Date-only entries use the publisher’s date.
      </p>
      {data.unavailable.length > 0 && <p className="text-xs text-amber-300">Some sources could not refresh. Prior records remain visible.</p>}
    </> : <NoData label="The calendar will appear after the first successful collection." />)}
  </div>
}

export function ReleaseDetail() {
  const { event } = useParams()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const offset = Number(params.get('offset')) || 0
  const zone = shownZone(new URLSearchParams(location.state?.calendarSearch ?? ''))
  const search = new URLSearchParams({ event: event ?? '', zone, offset: String(offset) })
  const { data, error, loading } = useApi((signal) => getJson<CalendarPage>(`/api/macro/calendar?${search}`, signal), [event, zone, offset])
  const definition = event ? data?.events[event] : undefined
  const chart = definition && chartLink(definition)
  const previous = location.state?.calendarSearch
  return <div className="space-y-4">
    <Link className={`${link} text-sm`} to={`/macro/releases${previous ? `?${previous}` : ''}`}>← Economic calendar</Link>
    <PageHeader eyebrow="Macro · Release history" title={definition?.name ?? 'Economic release'}
      subtitle={definition ? [countries[definition.country], definition.category, `${definition.importance} importance`].join(' · ') : ''} />
    {chart && <Link className={`${link} inline-block rounded-md border border-edge bg-panel px-3 py-2 text-sm`} to={chart}>
      {definition?.indicator ? 'Open indicator chart' : 'See related indicators'}
    </Link>}
    {loading && <LoadingState compact label="Loading release history…" />}
    {error && <ErrorState message={error} />}
    {!loading && !error && data && definition && <>
      <ReleaseTable data={data} zone={zone} detail />
      <Pagination total={data.total} offset={offset} change={value => setParams(value ? { offset: String(value) } : {},
        { state: location.state, preventScrollReset: true })} />
      <p className="text-xs text-muted">
        Publisher actuals come from the dated release. The availability precision is retained with the edition.
        Later revisions carry their own vintage dates and units. Surprise is actual minus the pre-release forecast.
      </p>
    </>}
    {!loading && !error && data && !definition && <NoData label="This event’s release history is unavailable." />}
  </div>
}
