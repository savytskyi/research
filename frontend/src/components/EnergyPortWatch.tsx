import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { formatValue } from '../../shared/lib/format'
import { chartPoints, collectionStatus, datasetSummary, eventsFor, fieldLabels, freshnessState, isOngoing, latestMovement, portwatchApi, seriesFields, unitFor } from '../lib/portwatch'
import type { PortWatchEntity, PortWatchEvent, PortWatchGroup, PortWatchOverview, PortWatchSeriesKind } from '../../shared/types/portwatch'
import { ErrorState, LoadingState } from './LoadingState'
import { PhysicalBadge, PhysicalChart, PhysicalPanel } from './PhysicalEvidence'
import { TimeSeriesChart } from './TimeSeriesChart'

type Selection = { dataset: PortWatchSeriesKind; id: string; name: string }
const RANGES = [[90, '3M'], [180, '6M'], [365, '1Y'], [1095, '3Y'], [1825, '5Y'], [0, 'MAX']] as const
const GROUP_KINDS = [
  [
    'country_export',
    'Crude export terminals by country'
  ],
  [
    'region',
    'Regions'
  ],
  [
    'country',
    'All monitored ports by country'
  ],
  [
    'role',
    'Totals by role'
  ],
  [
    'custom',
    'Custom groups'
  ]
] as const
const STATUS_TEXT: Record<string, string> = {
  ok: 'complete',
  gaps: 'missing days',
  lagging: 'behind latest day',
  no_data: 'no data',
  registry_mismatch: 'mapping changed'
}

const pct = (value: number | null) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(1)}%`
const z = (value: number | null) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}`
const yoyColor = (value: number | null) => value == null ? 'text-muted' : value <= -25 ? 'text-red-300' : value < -10 ? 'text-amber-200' : value >= 10 ? 'text-emerald-300' : 'text-foreground'
const statusKind = (status: string) => status === 'ok' ? 'observed' : status === 'no_data' ? 'unavailable' : 'stale'

function Th({ children }: { children: React.ReactNode }) {
  return <th className="whitespace-nowrap px-2 py-2 text-left text-[10px] font-semibold uppercase tracking-wide text-muted">{children}</th>
}

function SourceStatus({ data }: { data: PortWatchOverview }) {
  const ongoing = data.events.filter(event => isOngoing(event) && (event.monitored_chokepoints || event.monitored_ports))
  // The manifest describes the last committed run; health reflects the latest attempt, including
  // runs that intentionally did not collect (permission_required, disabled, unavailable).
  const poll = typeof data.health.poll_status === 'string' ? data.health.poll_status : ''
  const notCollecting = ['permission_required', 'disabled', 'unavailable', 'failed'].includes(poll)
  return <div className="space-y-3">
    {notCollecting ? <p className="rounded border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-100">Latest collection attempt ({String(data.health.last_attempt_at || 'unknown time')}): <strong>
      {poll.replace(
        '_',
        ' '
      )}
    </strong>. {String(data.health.detail || '')} Showing the last committed data; it is not being refreshed.</p> : null}
    <div className="grid gap-3 md:grid-cols-3">
      {datasetSummary(data).map(item => <div key={item.dataset} className="space-y-1 rounded border border-edge p-3 text-xs">
        <p className="flex flex-wrap items-center gap-2 text-sm font-medium capitalize">
          {item.dataset}
          <PhysicalBadge kind={item.state === 'fresh' ? 'observed' : 'stale'}>
            {item.state}
          </PhysicalBadge>
          <PhysicalBadge kind={item.collector === 'ok' ? 'observed' : item.collector === 'failed' ? 'stale' : 'unavailable'}>collector {item.collector}</PhysicalBadge>
        </p>
        <p className="text-muted">Latest observation: <span className="text-foreground">
          {item.last || 'none'}
        </span>{item.age != null ? ` · ${item.age} days old` : ''}</p>
        <p className="text-muted">Source edited: {item.status?.source_updated_at?.slice(
          0,
          16
        ) || 'unknown'} · Last success: {item.status?.last_success_at?.slice(
          0,
          16
        ) || 'never'}</p>
        {item.collector !== 'ok' && item.status?.detail ? <p className="break-words text-amber-200">{item.status.detail}</p> : null}
      </div>)}
      <div className="space-y-1 rounded border border-edge p-3 text-xs">
        <p className="text-sm font-medium">Disruptions <PhysicalBadge kind={collectionStatus(
          data,
          'disruptions'
        ) === 'ok' ? 'observed' : 'stale'}>collector {collectionStatus(
          data,
          'disruptions'
        )}</PhysicalBadge></p>
        <p className="text-muted">{data.events.length} events · {data.events.filter(e => isOngoing(e)).length} ongoing · Source edited {data.datasets.disruptions?.source_updated_at?.slice(
          0,
          10
        ) || 'unknown'}</p>
      </div>
    </div>
    {ongoing.length ? <div className="space-y-1 rounded border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-100">
      <p className="font-semibold">Ongoing disruptions affecting monitored assets</p>
      {ongoing.map(event => <p key={event.event_id}>{event.alert_level} · {event.title || event.event_name} · since {event.from_at.slice(
        0,
        10
      )}{event.to_at ? ` until ${event.to_at.slice(
        0,
        10
      )}` : ' · no end date'}</p>)}
    </div> : null}
    <p className="text-xs text-muted">Daily UTC observations, published roughly weekly; exact release timing and lag are unverified. The last {data.provisional_days} days of each series are provisional and may be revised; revisions are kept in the ledger. Stale after {data.freshness_days} days. {data.attribution}. Usage: {data.usage.basis || 'unknown'}{data.usage.written_permission ? '' : ' (no written IMF permission recorded for this generation)'}.</p>
  </div>
}

function ChokepointTable({ rows, events, selected, onSelect }: {
  rows: PortWatchEntity[];
  events: PortWatchEvent[];
  selected?: string;
  onSelect: (s: Selection) => void
}) {
  const sorted = [...rows].sort((a, b) => (latestMovement(b.latest, 'n_tanker').avg7 ?? -1) - (latestMovement(a.latest, 'n_tanker').avg7 ?? -1))
  return <div className="overflow-x-auto"><table className="w-full text-xs"><thead><tr className="border-b border-edge">
    <Th>Chokepoint</Th>
    <Th>Latest</Th>
    <Th>Tanker transits/day (7D)</Th>
    <Th>YoY</Th>
    <Th>z vs 1Y</Th>
    <Th>Tanker volume t/day (7D, est.)</Th>
    <Th>YoY</Th>
    <Th>All transits (7D)</Th>
    <Th>Status</Th>
  </tr></thead><tbody>{sorted.map(row => {
    const transits = latestMovement(
      row.latest,
      'n_tanker'
    ), volume = latestMovement(
      row.latest,
      'capacity_tanker'
    ), total = latestMovement(
      row.latest,
      'n_total'
    )
    const active = eventsFor(events, [row.entity_id]).filter(e => isOngoing(e))
    return <tr
      key={row.entity_id}
      onClick={() => onSelect({
        dataset: 'chokepoints',
        id: row.entity_id,
        name: row.entity_name
      })}
      className={`cursor-pointer border-b border-edge/50 hover:bg-hover ${selected === row.entity_id ? 'bg-accent/10' : ''}`}
    >
      <td className="px-2 py-1.5 font-medium">
        {row.entity_name}
        {active.length ? <span className="ml-2 rounded bg-red-500/20 px-1.5 py-0.5 text-[10px] text-red-200">{active[0].alert_level} event</span> : null}
      </td>
      <td className="px-2 py-1.5 text-muted">{row.last_date}</td>
      <td className="px-2 py-1.5 font-mono">{transits.avg7?.toFixed(1) ?? '—'}</td>
      <td className={`px-2 py-1.5 font-mono ${yoyColor(transits.yoy)}`}>{pct(transits.yoy)}</td>
      <td className="px-2 py-1.5 font-mono">{z(transits.z)}</td>
      <td className="px-2 py-1.5 font-mono">{formatValue(volume.avg7, 'metric_tonnes')}</td>
      <td className={`px-2 py-1.5 font-mono ${yoyColor(volume.yoy)}`}>{pct(volume.yoy)}</td>
      <td className="px-2 py-1.5 font-mono">{total.avg7?.toFixed(1) ?? '—'}</td>
      <td className="px-2 py-1.5"><PhysicalBadge kind={statusKind(row.status)}>{STATUS_TEXT[row.status] || row.status}</PhysicalBadge></td>
    </tr>
  })}</tbody></table></div>
}

function GroupTable({ groups, lastDate, selected, onSelect }: {
  groups: PortWatchGroup[];
  lastDate: string;
  selected?: string;
  onSelect: (s: Selection) => void
}) {
  const [kind, setKind] = useState<string>('country_export')
  const rows = groups.filter(g => g.kind === kind).sort((a, b) => (latestMovement(
    b.latest,
    'export_tanker'
  ).avg7 ?? -1) - (latestMovement(
    a.latest,
    'export_tanker'
  ).avg7 ?? -1))
  return <div className="space-y-3">
    <div className="flex flex-wrap gap-2">
      {GROUP_KINDS.map(([key, label]) => <button
        key={key}
        onClick={() => setKind(key)}
        className={`rounded px-3 py-1.5 text-xs ${kind === key ? 'bg-accent/10 text-accent-text' : 'bg-hover text-muted'}`}
      >
        {label}
      </button>)}
    </div>
    <div className="overflow-x-auto"><table className="w-full text-xs"><thead><tr className="border-b border-edge">
      <Th>Group</Th>
      <Th>Last complete day</Th>
      <Th>Tanker exports t/day (7D, est.)</Th>
      <Th>YoY</Th>
      <Th>Tanker imports t/day (7D, est.)</Th>
      <Th>YoY</Th>
      <Th>Tanker calls/day (7D)</Th>
      <Th>Ports</Th>
    </tr></thead><tbody>{rows.map(g => {
      const exp = latestMovement(
        g.latest,
        'export_tanker'
      ), imp = latestMovement(
        g.latest,
        'import_tanker'
      ), calls = latestMovement(
        g.latest,
        'portcalls_tanker'
      )
      const behind = g.last_complete_date && g.last_complete_date < lastDate
      return <tr
        key={g.group_id}
        onClick={() => onSelect({
          dataset: 'groups',
          id: g.group_id,
          name: g.name
        })}
        className={`cursor-pointer border-b border-edge/50 hover:bg-hover ${selected === g.group_id ? 'bg-accent/10' : ''}`}
      >
        <td className="px-2 py-1.5 font-medium">{g.name}</td>
        <td className={`px-2 py-1.5 ${behind || !g.last_complete_date ? 'text-amber-200' : 'text-muted'}`}>
          {g.last_complete_date || 'never complete'}
          {behind ? ' · incomplete after' : ''}
        </td>
        <td className="px-2 py-1.5 font-mono">{formatValue(exp.avg7, 'metric_tonnes')}</td>
        <td className={`px-2 py-1.5 font-mono ${yoyColor(exp.yoy)}`}>{pct(exp.yoy)}</td>
        <td className="px-2 py-1.5 font-mono">{formatValue(imp.avg7, 'metric_tonnes')}</td>
        <td className={`px-2 py-1.5 font-mono ${yoyColor(imp.yoy)}`}>{pct(imp.yoy)}</td>
        <td className="px-2 py-1.5 font-mono">{calls.avg7?.toFixed(1) ?? '—'}</td>
        <td className="px-2 py-1.5 text-muted">{g.members_with_data.length}/{g.members.length}</td>
      </tr>
    })}</tbody></table></div>
    <p className="text-xs text-muted">Sums of monitored ports only, never national totals. A day is blank when any member that has started reporting is
      missing it, so the latest complete day can trail the dataset. Tonnes are modelled vessel payload, not customs
      volumes; tanker is a vessel class (crude, products, chemicals and LPG/LNG carriers are not separated).</p>
  </div>
}

function PortTable({ ports, regions, selected, onSelect }: {
  ports: PortWatchEntity[];
  regions: Record<string, string>;
  selected?: string;
  onSelect: (s: Selection) => void
}) {
  const [search, setSearch] = useState('')
  const [role, setRole] = useState('')
  const query = search.toLowerCase()
  const rows = ports.filter(p => (!role || p.role === role) && `${p.entity_name} ${p.iso3} ${regions[p.region_id] || ''} ${p.entity_id}`.toLowerCase().includes(query))
    .sort((a, b) => (latestMovement(b.latest, 'portcalls_tanker').avg7 ?? -1) - (latestMovement(a.latest, 'portcalls_tanker').avg7 ?? -1))
  return <div className="space-y-3">
    <div className="flex flex-wrap gap-3 text-sm">
      <input
        className="rounded border border-edge bg-ink p-2"
        placeholder="Search port, country, region"
        value={search}
        onChange={event => setSearch(event.target.value)}
      />
      <select
        className="rounded border border-edge bg-ink p-2"
        value={role}
        onChange={event => setRole(event.target.value)}
      >
        <option value="">All roles</option>
        {[
          'crude_export',
          'crude_import',
          'product_hub',
          'mixed'
        ].map(r => <option
          key={r}
          value={r}
        >
          {r.replace(
            '_',
            ' '
          )}
        </option>)}
      </select>
      <span className="self-center text-xs text-muted">{rows.length} of {ports.length} ports</span>
    </div>
    <div className="max-h-[520px] overflow-auto">
      <table className="w-full text-xs">
        <thead className="sticky top-0 bg-panel">
          <tr className="border-b border-edge">
      <Th>Port</Th>
            <Th>Country</Th>
            <Th>Role</Th>
            <Th>Region</Th>
            <Th>Latest</Th>
            <Th>Tanker calls (7D)</Th>
            <Th>YoY</Th>
            <Th>Exports t/day (7D, est.)</Th>
            <Th>YoY</Th>
            <Th>Imports t/day (7D, est.)</Th>
            <Th>Status</Th>
    </tr>
        </thead>
        <tbody>{rows.map(p => {
      const calls = latestMovement(
            p.latest,
            'portcalls_tanker'
          ), exp = latestMovement(
            p.latest,
            'export_tanker'
          ), imp = latestMovement(
            p.latest,
            'import_tanker'
          )
      return <tr
            key={p.entity_id}
            onClick={() => onSelect({
              dataset: 'ports',
              id: p.entity_id,
              name: p.entity_name
            })}
            className={`cursor-pointer border-b border-edge/50 hover:bg-hover ${selected === p.entity_id ? 'bg-accent/10' : ''}`}
          >
        <td className="px-2 py-1.5 font-medium">{p.entity_name}</td>
            <td className="px-2 py-1.5">{p.iso3}</td>
        <td className="px-2 py-1.5 text-muted">{p.role.replace('_', ' ')}</td>
            <td className="px-2 py-1.5 text-muted">{regions[p.region_id] || p.region_id}</td>
        <td className="px-2 py-1.5 text-muted">{p.last_date || '—'}</td>
        <td className="px-2 py-1.5 font-mono">
              {calls.avg7?.toFixed(1) ?? '—'}
            </td>
            <td className={`px-2 py-1.5 font-mono ${yoyColor(calls.yoy)}`}>
              {pct(calls.yoy)}
            </td>
        <td className="px-2 py-1.5 font-mono">
              {formatValue(
                exp.avg7,
                'metric_tonnes'
              )}
            </td>
            <td className={`px-2 py-1.5 font-mono ${yoyColor(exp.yoy)}`}>
              {pct(exp.yoy)}
            </td>
        <td className="px-2 py-1.5 font-mono">{formatValue(imp.avg7, 'metric_tonnes')}</td>
        <td className="px-2 py-1.5" title={p.registry_note}><PhysicalBadge kind={statusKind(p.status)}>{STATUS_TEXT[p.status] || p.status}</PhysicalBadge></td>
      </tr>
    })}</tbody>
      </table>
    </div>
  </div>
}

function SeriesPanel({ selection, data }: { selection: Selection; data: PortWatchOverview }) {
  const [field, setField] = useState(seriesFields[selection.dataset][0])
  const [range, setRange] = useState(365)
  const [mode, setMode] = useState('daily')
  const { data: series, loading, error } = useApi(signal => portwatchApi.series(selection.dataset, selection.id, signal), [selection.dataset, selection.id])
  const activeField = seriesFields[selection.dataset].includes(field) ? field : seriesFields[selection.dataset][0]
  const points = useMemo(() => series ? chartPoints(series.rows, activeField, range) : [], [series, activeField, range])
  const entity = data.entities.find(e => e.entity_id === selection.id)
  const group = data.groups.find(g => g.group_id === selection.id)
  const related = eventsFor(data.events, group ? group.members : [selection.id])
  const unit = unitFor(activeField)
  const provisionalFrom = points.find(p => p.provisional)?.date
  const incomplete = points.filter(p => p.complete === false).length
  return <PhysicalPanel sources={['portwatch']} title={`${selection.name} · ${fieldLabels[activeField]}`} id="portwatch-series">
    <div className="flex flex-wrap items-end gap-4 text-sm">
      <label>Metric<select
        className="mt-1 block rounded border border-edge bg-ink p-2"
        value={activeField}
        onChange={e => setField(e.target.value)}
      >
        {seriesFields[selection.dataset].map(f => <option
          key={f}
          value={f}
        >
          {fieldLabels[f]}
        </option>)}
      </select></label>
      <label>History<select
        className="mt-1 block rounded border border-edge bg-ink p-2"
        value={range}
        onChange={e => setRange(Number(e.target.value))}
      >
        {RANGES.map(([value, name]) => <option
          key={value}
          value={value}
        >
          {name}
        </option>)}
      </select></label>
      <label>View<select
        className="mt-1 block rounded border border-edge bg-ink p-2"
        value={mode}
        onChange={e => setMode(e.target.value)}
      >
        <option value="daily">Daily + 7D / 30D + prior year</option>
        <option value="yoy">7D YoY %</option>
      </select></label>
    </div>
    {loading ? <LoadingState label="Loading series…" /> : error || !series ? <ErrorState message={error || 'Series unavailable'} /> : <>
      {mode === 'yoy'
        ? <TimeSeriesChart
          data={points}
          unit="%"
          series={[{
            key: 'yoy',
            name: '7D avg vs same weekday last year',
            color: '#4cc9f0'
          }]}
          height={300}
          lineType="linear"
          zeroLine
        />
        : <PhysicalChart data={points} unit={unit} series={[
          { key: 'value', name: 'Daily', color: '#4cc9f0', type: 'bar' },
          { key: 'avg7', name: '7D average', color: '#f5b942' },
          { key: 'avg30', name: '30D average', color: '#b48aff' },
          { key: 'prior', name: '7D average · previous year', color: '#94a3b8', dashed: true }
        ]} />}
      <p className="text-xs text-muted">
        {entity ? <>Coverage {entity.first_date} → {entity.last_date} · {entity.missing_days} missing days · {entity.revised_values} revised days · status {STATUS_TEXT[entity.status] || entity.status}{entity.registry_note ? ` (${entity.registry_note})` : ''}. </> : null}
        {group ? <>Members with data {group.members_with_data.length}/{group.members.length} · last complete day {group.last_complete_date || 'never'}{incomplete ? ` · ${incomplete} incomplete days in view are blank` : ''}. </> : null}
        {provisionalFrom ? `Provisional from ${provisionalFrom}. ` : ''}Missing days are gaps, never zero. Averages need complete 7/30-day windows.
        {selection.dataset === 'chokepoints' ? ' Transits at adjacent chokepoints can be the same voyage; do not add chokepoints together.' : ''}
      </p>
    </>}
    {related.length ? <details
      className="text-sm"
      open={related.some(e => isOngoing(e))}
    >
      <summary className="cursor-pointer text-accent-text">Disruption events affecting this selection ({related.length})</summary>
      <ul className="mt-2 space-y-1 text-xs">
        {related.map(e => <li key={e.event_id}><PhysicalBadge kind={isOngoing(e) ? 'stale' : 'unavailable'}>
          {isOngoing(e) ? 'ongoing' : 'ended'}
        </PhysicalBadge> {e.alert_level} · {e.event_type_label} · {e.title || e.event_name} · {e.from_at.slice(
          0,
          10
        )} → {e.to_at ? e.to_at.slice(
          0,
          10
        ) : 'no end date'}</li>)}
      </ul>
    </details> : null}
  </PhysicalPanel>
}

function DisruptionTable({ data }: { data: PortWatchOverview }) {
  const [scope, setScope] = useState('monitored')
  const names = new Map([...data.entities.map(e => [e.entity_id, e.entity_name] as const)])
  const rows = data.events.filter(e => scope === 'all' || (scope === 'ongoing' ? isOngoing(e) : Boolean(e.monitored_ports || e.monitored_chokepoints)))
  return <div className="space-y-3">
    <div className="flex gap-2">
      {[
        [
          'monitored',
          'Affecting monitored assets'
        ],
        [
          'ongoing',
          'Ongoing'
        ],
        [
          'all',
          'All events'
        ]
      ].map(([key, label]) => <button
        key={key}
        onClick={() => setScope(key)}
        className={`rounded px-3 py-1.5 text-xs ${scope === key ? 'bg-accent/10 text-accent-text' : 'bg-hover text-muted'}`}
      >
        {label}
      </button>)}
    </div>
    <div className="max-h-[420px] overflow-auto">
      <table className="w-full text-xs">
        <thead className="sticky top-0 bg-panel">
          <tr className="border-b border-edge">
            <Th>Status</Th>
            <Th>Alert</Th>
            <Th>Type</Th>
            <Th>Event</Th>
            <Th>From</Th>
            <Th>To</Th>
            <Th>Monitored assets affected</Th>
            <Th>Countries</Th>
          </tr>
        </thead>
      <tbody>{rows.map(e => <tr key={e.event_id} className="border-b border-edge/50 align-top">
        <td className="px-2 py-1.5"><PhysicalBadge kind={isOngoing(e) ? 'stale' : 'unavailable'}>{isOngoing(e) ? 'ongoing' : 'ended'}</PhysicalBadge></td>
        <td className={`px-2 py-1.5 font-semibold ${e.alert_level === 'RED' ? 'text-red-300' : e.alert_level === 'ORANGE' ? 'text-amber-200' : 'text-emerald-300'}`}>
            {e.alert_level}
          </td>
        <td className="px-2 py-1.5 text-muted">{e.event_type_label}</td>
        <td className="px-2 py-1.5"><p className="font-medium">{e.title || e.event_name}</p><p className="text-muted">{e.severity}</p></td>
        <td className="px-2 py-1.5 text-muted">
            {e.from_at.slice(
              0,
              10
            )}
          </td>
          <td className="px-2 py-1.5 text-muted">
            {e.to_at ? e.to_at.slice(
              0,
              10
            ) : 'no end date'}
          </td>
        <td className="px-2 py-1.5">
            {[
              ...e.monitored_chokepoints.split(';'),
              ...e.monitored_ports.split(';')
            ].filter(Boolean).map(id => names.get(id) || id).join(', ') || '—'}
          </td>
        <td className="px-2 py-1.5 text-muted">{e.countries || '—'}</td>
      </tr>)}</tbody>
      </table>
    </div>
    <p className="text-xs text-muted">IMF PortWatch disruption layer (natural-hazard alerts via GDACS plus curated events such as conflict or trade
      disruptions). An event listing does not establish that flows were affected; compare with the activity series.</p>
  </div>
}

export function EnergyPortWatch() {
  const [refresh, setRefresh] = useState(0)
  const { data, loading, error } = useApi(portwatchApi.overview, [], { refreshKey: refresh })
  const [selection, setSelection] = useState<Selection>({ dataset: 'chokepoints', id: 'chokepoint6', name: 'Strait of Hormuz' })
  if (loading) return <LoadingState label="Loading PortWatch ports and chokepoints…" />
  if (error || !data) return <ErrorState message={error || 'PortWatch unavailable'} />
  const nav = <nav
    aria-label="Shipping views"
    className="flex gap-4 text-sm"
  >
    <span className="text-accent-text">Ports &amp; chokepoints</span>
    <Link
      className="text-accent-text underline"
      to="/energy/shipping/tanker-activity"
    >GFW tanker activity</Link>
    <Link
      className="text-accent-text underline"
      to="/physical"
    >Saudi terminal evidence</Link>
    <button
      className="ml-auto rounded border border-edge px-3 py-1 text-xs"
      onClick={() => setRefresh(v => v + 1)}
    >Reload</button>
  </nav>
  if (!data.available) return <PhysicalPanel
    sources={['portwatch']}
    title="Ports & Chokepoints"
  >
    {nav}
    <p className="rounded border border-edge p-3 text-sm text-amber-200">
      {data.error}
    </p>
  </PhysicalPanel>
  const chokepoints = data.entities.filter(e => e.dataset === 'chokepoints')
  const ports = data.entities.filter(e => e.dataset === 'ports')
  const stale = freshnessState(data.dataset_dates.ports.last_date, data.freshness_days) !== 'fresh'
  return <div className="space-y-5">
    <PhysicalPanel
      sources={['portwatch']}
      title="Ports & Chokepoints · IMF PortWatch"
    >
      {nav}
      <SourceStatus data={data} />
      {stale ? <p className="text-sm text-amber-200">Port observations are older than the freshness window; treat latest values as stale.</p> : null}
    </PhysicalPanel>
    <PhysicalPanel
      sources={['portwatch']}
      title="Chokepoint transits"
      id="chokepoints"
    >
      <ChokepointTable
        rows={chokepoints}
        events={data.events}
        selected={selection.id}
        onSelect={setSelection}
      />
    </PhysicalPanel>
    <SeriesPanel key={`${selection.dataset}:${selection.id}`} selection={selection} data={data} />
    <PhysicalPanel
      sources={['portwatch']}
      title="Who exports / imports · monitored port groups"
      id="groups"
    >
      <GroupTable
        groups={data.groups}
        lastDate={data.dataset_dates.ports.last_date}
        selected={selection.id}
        onSelect={setSelection}
      />
    </PhysicalPanel>
    <PhysicalPanel
      sources={['portwatch']}
      title="Ports"
      id="ports"
    >
      <PortTable
        ports={ports}
        regions={data.regions}
        selected={selection.id}
        onSelect={setSelection}
      />
    </PhysicalPanel>
    <PhysicalPanel sources={['portwatch']} title="Disruptions" id="disruptions"><DisruptionTable data={data} /></PhysicalPanel>
  </div>
}
