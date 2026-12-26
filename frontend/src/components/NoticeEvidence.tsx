import { useState } from 'react'
import { EvidenceRows, PhysicalPanel, SourceHealth, PhysicalBadge } from './PhysicalEvidence'
import type { PhysicalRow, PhysicalSource, PhysicalResponse } from '../../shared/types/physical'

export function NoticeEvidence({ sources, history, now, conflicts = [] }: {
  sources: Record<string, PhysicalSource>;
  history: PhysicalRow[];
  now: number;
  conflicts?: PhysicalResponse['noticeConflicts']
}) {
  const [source, setSource] = useState('all')
  const [region, setRegion] = useState('all')
  const [event, setEvent] = useState('all')
  const rows = Object.values(sources).flatMap(s => s.rows)
  const select = (row: PhysicalRow) => (source === 'all' || row.source === source) && (region === 'all' || row.region_id === region || row.asset_id === region) && (event === 'all' || row.claim_type === event)
  const visible = rows.filter(select).sort((a, b) => (a.published_at || a.publication_date || '').localeCompare(b.published_at || b.publication_date || ''))
  const locations = [...new Set([...rows, ...history].flatMap(row => [row.region_id, row.asset_id]).filter(Boolean))].sort()
  const events = [...new Set([...rows, ...history].map(row => row.claim_type))].sort()
  const filter = (title: string, value: string, change: (value: string) => void, options: string[]) => <label className="text-xs text-muted">
    {title}
    <select
      className="ml-2 rounded border border-edge bg-panel p-2"
      value={value}
      onChange={e => change(e.target.value)}
    >
      <option value="all">All</option>
      {options.map(option => <option
        key={option}
        value={option}
      >
        {option.replaceAll(
          '_',
          ' '
        )}
      </option>)}
    </select>
  </label>
  return <PhysicalPanel sources={['official_notices', 'aramco']} id="notices" title="Official maritime security & infrastructure notices">
    <p className="text-sm text-muted">Attributed official statements. Incident, shutdown and force majeure mentions retain the source wording, including
      denials and contradictory claims. A security incident does not establish an infrastructure shutdown. Quantity
      mentions do not measure lost supply. Regional notices do not change the Saudi pipeline assessment above.</p>
    <p className="text-xs text-muted">Notice age uses publication time or the published calendar date; stale after 30 days. Unknown publication dates remain
      unknown. Retrieval does not renew a notice.</p>
    <div className="flex flex-wrap gap-4">
      {filter(
        'Source',
        source,
        setSource,
        Object.keys(sources)
      )}
      {filter(
        'Location / asset',
        region,
        setRegion,
        locations
      )}
      {filter(
        'Event',
        event,
        setEvent,
        events
      )}
    </div>
    <div className="grid gap-3 md:grid-cols-2">
      {Object.entries(sources).map(([name, data]) => <details
        key={name}
        className="min-w-0 break-words rounded border border-edge p-3"
      >
        <summary className="cursor-pointer text-sm">{name.replaceAll(
          '_',
          ' '
        )} · {data.health.poll_status || 'unavailable'} · {data.rows.length} claim excerpts</summary>
        <SourceHealth source={data} />
      </details>)}
    </div>
    {conflicts.filter(conflict => visible.some(row => conflict.revisionIds.includes(row.revision_id))).map(conflict => <div
      key={conflict.revisionIds.join(':')}
      className="rounded border border-amber-500/40 p-3 text-xs"
    >
      <PhysicalBadge kind="conflicting">Incompatible official statements</PhysicalBadge>
      <p className="mt-2">{conflict.assetId.replaceAll(
        '_',
        ' '
      )} · Overlapping publication times; operating conditions are not independently verified.</p>
      <p className="break-all text-muted">
        {conflict.revisionIds.join(' · ')}
      </p>
    </div>)}
    {visible.length ? <EvidenceRows
      key={[
        source,
        region,
        event
      ].join('|')}
      rows={visible}
      threshold={30}
      now={now}
      kind="official"
    /> : <p className="text-sm text-muted">No collected notices match these filters. Restricted or missing sources do not establish absence of incidents.</p>}
    {history.length ? <details>
      <summary className="cursor-pointer text-sm text-accent-text">Superseded notice revisions</summary>
      <EvidenceRows
        key={[
          source,
          region,
          event
        ].join('|')}
        rows={history.filter(select)}
        threshold={30}
        now={now}
        kind="official"
        historical
      />
    </details> : null}
    <p className="text-xs text-muted">UKMTO content: Crown copyright, Open Government Licence as stated in the UKMTO terms. JMIC is a Combined Maritime
      Forces product. Consult the linked original publication for current guidance.</p>
  </PhysicalPanel>
}
