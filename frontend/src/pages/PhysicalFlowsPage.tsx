import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { NgaWarnings } from '../components/NgaWarnings'
import { NoticeEvidence } from '../components/NoticeEvidence'
import { SatelliteEvidence } from '../components/SatelliteEvidence'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { dailyPoints, freshness, tankerGroups, tankerObservations, observationTime, observationAgeReference, inferenceStaleReasons } from '../lib/physical'
import { PageHeader } from '../components/PageHeader'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { EvidenceRows, EvidenceReferences, PhysicalChart, ObservationDates, PhysicalBadge, PhysicalPanel, SourceHealth, SourceLink } from '../components/PhysicalEvidence'

const label = (value?: string) => value ? value.replaceAll('_', ' ') : 'unavailable'
export function PhysicalFlowsPage() {
  const [refresh, setRefresh] = useState(0)
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const timer = setInterval(() => {
      setNow(Date.now())
      if (!document.hidden) setRefresh(value => value + 1)
    }, 60_000)
    return () => clearInterval(timer)
  }, [])
  const { data, error, loading, refreshing } = useApi(api.physical, [], { refreshKey: refresh, retainOnError: true })
  if (!data && loading) return <LoadingState label="Loading physical observations and inference…" />
  if (!data) return <div className="space-y-3">
    <ErrorState message={error || 'Physical datasets unavailable'} />
    <button onClick={() => setRefresh(value => value + 1)}>Retry</button>
  </div>
  const status = data.inference
  const physicalDays = status?.rule_parameters.freshness_days ?? 14
  const officialDays = status?.rule_parameters.official_freshness_days ?? 30
  const { portwatch, gfw, copernicus, aramco, saudi_energy } = data.sources
  const latestPort = portwatch.rows.at(-1)
  const tankerRows = tankerObservations(gfw.rows)
  const otherGfwRows = gfw.rows.filter(row => !tankerRows.includes(row))
  const latestGfw = tankerRows.at(-1)
  const latestScene = copernicus.rows.at(-1)
  const activity = dailyPoints(portwatch.rows, { calls: 'value' })
  const baseline = dailyPoints(data.features, { average7: 'average_7d', average30: 'average_30d', baseline: 'baseline_mean' })
  const comparisons = dailyPoints(data.comparisons, { yanbu: 'left_value', rasTanura: 'right_value' })
  const tankers = tankerGroups(data.tankers)
  const latestPhysical = [
    observationTime(latestPort),
    observationTime(latestGfw),
    observationTime(latestScene),
    data.tankers.at(-1)?.observation_date
  ].filter(Boolean).sort().at(-1)
  const staleReasons = status ? inferenceStaleReasons(status, now) : []
  const sources = [
    { title: 'Yanbu port activity', ids: ['portwatch'], source: portwatch, row: latestPort, signal: status?.port_signal },
    { title: 'Tanker activity · GFW', ids: ['gfw'], source: gfw, row: latestGfw, signal: status?.tanker_signal },
    { title: 'Satellite observations', ids: ['copernicus', 'firms'], source: copernicus, row: latestScene, signal: status?.satellite_signal }
  ]
  return <div className="space-y-5">
    <PageHeader
      sources={[
        'nga',
        'gdacs',
        'official_notices',
        'portwatch',
        'copernicus',
        'firms',
        'gulf_disruptions'
      ]}
      eyebrow="Maritime security · Oil infrastructure · Physical evidence"
      title="PHYSICAL FLOWS & DISRUPTIONS"
      subtitle="Official claims, source observations and inferred status are separate evidence layers. Physical conditions do not imply an oil-price direction."
    />
    <div className="flex flex-wrap items-center gap-3 text-xs text-muted">
      <p>
        <Link
          className="text-accent-text underline"
          to="/gulf-flows"
        >Hormuz &amp; Gulf Oil Flows (chokepoints · Gulf terminals · Yanbu/Fujairah bypass) →</Link>
      </p>
    </div>
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
      <p>Local datasets loaded: {data.loadedAt} · Refresh every minute · All timestamps UTC</p>
      <button
        className="rounded-md border border-edge px-3 py-2 text-foreground disabled:opacity-50"
        disabled={refreshing}
        onClick={() => {
          setNow(Date.now())
          setRefresh(value => value + 1)
        }}
      >
        {refreshing ? 'Refreshing…' : 'Refresh data'}
      </button>
    </div>
    {error ? <p
      role="alert"
      className="rounded-xl border border-amber-500/40 p-4 text-amber-200"
    >Refresh failed. Showing the previous snapshot loaded at {data.loadedAt}. {error}</p> : null}
    <PhysicalPanel sources={['official_notices', 'aramco', 'portwatch', 'copernicus', 'gfw']} title={status?.asset || 'East-West Pipeline / Petroline'}>
      <div className="grid gap-5 md:grid-cols-3">
        <div className="space-y-3">
          <PhysicalBadge kind="inferred">Inferred · never official fact</PhysicalBadge>
          <p className="text-2xl font-semibold uppercase">
            {label(status?.inferred_status)}
          </p>
          <p>Confidence: <strong className="uppercase">
            {status?.confidence || 'unavailable'}
          </strong></p>
          <p className="text-xs text-muted">Inference as of: {status?.as_of_at || 'Unavailable'}</p>
          {staleReasons.length ? <div className="space-y-1">
            <PhysicalBadge kind="stale">Stale inference inputs</PhysicalBadge>
            {staleReasons.map(reason => <p
              key={reason}
              className="text-xs text-amber-200"
            >
              {reason}
            </p>)}
          </div> : null}
          <p className="text-sm text-muted">
            {status?.confidence_reason || data.inferenceError}
          </p>
        </div>
        <div className="space-y-3">
          <PhysicalBadge kind="official">Official</PhysicalBadge>
          <p className="text-xl uppercase">
            {label(status?.official_status)}
          </p>
          <p className="text-sm text-muted">Last recognized official status: {status?.official_status_date || 'No recognized status announcement'}</p>
          {status?.official_status_date ? <PhysicalBadge kind={freshness(
            status.official_status_date,
            officialDays,
            now
          )}>
            {freshness(
              status.official_status_date,
              officialDays,
              now
            )}
          </PhysicalBadge> : null}
          <p className="text-xs text-muted">Keyword mentions and project announcements are not operating-status confirmations.</p>
        </div>
        <div className="space-y-3">
          <h3 className="font-semibold">Evidence agreement</h3>
          <p>
            {status ? `${status.supporting_evidence.length} supporting · ${status.conflicting_evidence.length} conflicting` : 'Unavailable'}
          </p>
          {status?.disagreement || status?.conflicting_evidence.length ? <PhysicalBadge kind="conflicting">Conflicting evidence</PhysicalBadge> : null}
          <p className="text-xs text-muted">Counts are inference decision references, not independent sources.</p>
          <p className="text-sm">Last physical observation: {latestPhysical || 'Unavailable'}</p>
          <p className="text-xs text-muted">Latest input observation recorded by inference: {status?.latest_observation_at || 'Unavailable'} · Available: {status?.latest_available_at || 'Unknown'}</p>
        </div>
      </div>
    </PhysicalPanel>
    <div className="grid gap-4 xl:grid-cols-3">{sources.map(({ title, ids, source, row, signal }) => <PhysicalPanel key={title} title={title} sources={ids}>
      <PhysicalBadge kind={row ? freshness(
        observationAgeReference(row),
        physicalDays,
        now
      ) : 'unavailable'}>
        {row ? title.startsWith('Satellite') ? 'Scene metadata available' : 'Observations available' : 'Unavailable'}
      </PhysicalBadge>
      {title.includes('GFW') ? <p className="text-sm text-amber-200">Delayed data · not real-time. Incomplete AIS coverage; absent days are unknown.</p> : null}
      <p className="text-sm">Inference assessment: <span className="text-violet-200">
        {label(signal?.state)}
      </span></p>
      <p className="text-xs text-muted">
        {signal?.reason}
      </p>
      <ObservationDates row={row} threshold={physicalDays} now={now} />
      <SourceHealth source={source} />
    </PhysicalPanel>)}</div>
    <nav
      aria-label="Physical evidence details"
      className="flex flex-wrap gap-4 text-sm text-accent-text"
    >
      {[
        [
          'nga',
          'NGA navigation warnings'
        ],
        [
          'notices',
          'Security & disruption notices'
        ],
        [
          'thermal-disaster',
          'Thermal & disaster evidence'
        ],
        [
          'official',
          'Saudi official timeline'
        ],
        [
          'port',
          'Yanbu port activity'
        ],
        [
          'tankers',
          'Tanker activity'
        ],
        [
          'satellite',
          'Satellite observations'
        ],
        [
          'explanation',
          'Evidence / inference'
        ]
      ].map(([id, text]) => <a
        className="underline"
        key={id}
        href={`#${id}`}
      >
        {text}
      </a>)}
    </nav>
    <NoticeEvidence sources={data.noticeSources ?? {}} history={data.noticeHistory ?? []} now={now} conflicts={data.noticeConflicts} />
    <NgaWarnings coverage={data.ngaCoverage} source={data.ngaWarnings} history={data.ngaHistory ?? []} now={now} />
    <SatelliteEvidence data={data} now={now} />
    <PhysicalPanel sources={['aramco', 'official_notices']} id="official" title="Official timeline">
      <p className="text-sm text-muted">Aramco claims from the latest revision of each article concerning the pipeline or Yanbu, ordered by publication time.
        An official source does not make an extracted keyword a verified status claim. Effective times can be unknown.</p>
      <SourceHealth source={aramco} />
      <EvidenceRows rows={aramco.rows} threshold={officialDays} now={now} kind="official" />
      {data.officialHistory.length ? <details>
        <summary className="cursor-pointer text-sm text-accent-text">Superseded official claim revisions ({data.officialHistory.length})</summary>
        <p className="my-3 text-xs text-muted">Historical provenance only. These excerpts may have been changed or removed in the current article.</p>
        <EvidenceRows
          rows={data.officialHistory}
          threshold={officialDays}
          now={now}
          kind="official"
          historical
        />
      </details> : null}
      <h3 className="font-semibold">Saudi Ministry of Energy</h3>
      <p className="text-sm text-muted">The backend currently provides a verification gate; a Ministry announcement parser is not implemented.</p>
      <SourceHealth source={saudi_energy} />
      <ObservationDates
        row={{
          observation_date: saudi_energy.health.latest_observation_at || '',
          available_at: saudi_energy.health.latest_available_at || ''
        }}
        threshold={officialDays}
        now={now}
        official
      />
    </PhysicalPanel>
    <PhysicalPanel sources={['portwatch']} id="port" title="Yanbu port activity · King Fahd Port">
      <p className="text-sm text-muted">IMF PortWatch · Tanker port calls (calls/day). AIS-derived port proxy; tanker is not a crude-commodity classification.
        These are not separately measured arrivals/departures or pipeline throughput.</p>
      <ObservationDates row={latestPort} threshold={physicalDays} now={now} />
      <SourceLink url={latestPort?.source_url} />
      <PhysicalChart data={activity} unit="calls" series={[{ key: 'calls', name: 'Yanbu tanker port calls', color: '#4cc9f0' }]} />
      <h3 className="font-semibold">Yanbu 7d / 30d averages and historical baseline</h3>
      <PhysicalChart
        data={baseline}
        unit="calls"
        series={[
          {
            key: 'average7',
            name: '7-day average',
            color: '#4cc9f0'
          },
          {
            key: 'average30',
            name: '30-day average',
            color: '#f5b942'
          },
          {
            key: 'baseline',
            name: '365-day baseline mean',
            color: '#a78bfa',
            dashed: true
          }
        ]}
      />
      <p className="text-xs text-muted">Stored PortWatch features · calls/day · Derived, not additional observations. Computed / available: {data.features.at(-1)?.available_at || 'Unknown'}. This chart baseline differs from the inference rule’s baseline.</p>
      <h3 className="font-semibold">Yanbu vs Ras Tanura · tanker port calls</h3>
      <p className="text-xs text-muted">Ras Tanura source freshness:</p>
      <ObservationDates
        row={data.comparisonObservations.at(-1)}
        threshold={physicalDays}
        now={now}
      />
      <PhysicalChart
        data={comparisons}
        unit="calls"
        series={[
          {
            key: 'yanbu',
            name: 'Yanbu (King Fahd)',
            color: '#4cc9f0'
          },
          {
            key: 'rasTanura',
            name: 'Ras Tanura',
            color: '#f5b942'
          }
        ]}
      />
      <p className="text-xs text-muted">Same source field, vessel category, daily frequency and units. Up to 365 stored daily rows. Calendar gaps remain
        missing. Comparison computed / available: {data.comparisons.at(-1)?.available_at || 'Unknown'}.</p>
      <details>
        <summary className="cursor-pointer text-sm text-accent-text">Inspect chart source observations and provenance</summary>
        <h4 className="my-3 font-semibold">Yanbu</h4>
        <EvidenceRows
          rows={portwatch.rows}
          threshold={physicalDays}
          now={now}
          kind="observed"
        />
        <h4 className="my-3 font-semibold">Ras Tanura</h4>
        <EvidenceRows
          rows={data.comparisonObservations}
          threshold={physicalDays}
          now={now}
          kind="observed"
        />
      </details>
    </PhysicalPanel>
    <PhysicalPanel sources={['gfw']} id="tankers" title="Tanker activity · Global Fishing Watch">
      <p className="text-xs text-muted"><a
        className="text-accent-text underline"
        href="https://globalfishingwatch.org"
        target="_blank"
        rel="noreferrer"
      >Powered by Global Fishing Watch.</a> Non-commercial use · <a
        className="text-accent-text underline"
        href="https://creativecommons.org/licenses/by-nc/4.0/"
        target="_blank"
        rel="noreferrer"
      >CC BY-NC 4.0</a> · Apparent activity, provided as is.</p>
      <p className="text-sm text-amber-200">DELAYED · NOT REAL-TIME. Retrieval today does not mean observation today. Arrival and departure proxies require
        confidence 4 in the collector; incomplete coverage cannot establish no traffic.</p>
      <SourceHealth source={gfw} />
      {tankers.length ? tankers.map(group => <div key={group.hash}>
        <p className="break-all text-xs text-muted">Geography version: {group.hash || 'Unknown'}</p>
        <ObservationDates
          row={group.rows.at(-1)}
          threshold={physicalDays}
          now={now}
        />
        <p className="text-xs text-muted">Stored daily event proxies. Missing days are unknown; age is measured from UTC day start.</p>
        <PhysicalChart
          data={group.points}
          unit="events"
          series={[
            {
              key: 'arrivals',
              name: 'Tanker arrivals (delayed)',
              color: '#4cc9f0',
              type: 'bar'
            },
            {
              key: 'departures',
              name: 'Tanker departures (delayed)',
              color: '#f5b942',
              type: 'bar'
            }
          ]}
        />
      </div>) : <p className="text-sm text-muted">Arrival/departure chart unavailable: no comparable processed events. Missing credentials or observations are not zero traffic.</p>}
      <EvidenceRows rows={tankerRows} threshold={physicalDays} now={now} kind="observed" />
      {otherGfwRows.length ? <details>
        <summary className="cursor-pointer text-sm text-accent-text">Other GFW vessel / SAR observations (not confirmed tanker activity)</summary>
        <EvidenceRows
          rows={otherGfwRows}
          threshold={physicalDays}
          now={now}
          kind="observed"
        />
      </details> : null}
    </PhysicalPanel>
    <PhysicalPanel sources={['copernicus', 'firms']} id="satellite" title="Satellite observations · Copernicus">
      <p className="text-sm text-muted">Catalogue scene presence and footprint coverage do not measure vessel activity, pipeline operation or throughput.
        Imagery processing status is shown separately for each scene.</p>
      <SourceHealth source={copernicus} />
      {!copernicus.rows.length ? <p className="text-sm text-muted">No overlapping satellite scene available for the Yanbu regions.</p> : null}
      <EvidenceRows rows={copernicus.rows} threshold={physicalDays} now={now} kind="observed" />
    </PhysicalPanel>
    <PhysicalPanel id="explanation" title="Evidence / inference explanation">
      <p className="text-sm text-muted">The UI displays the stored backend decision without calculating an operating status. Source observations above may be
        newer than the inference snapshot. Confidence describes that snapshot, not a guarantee of current operation.</p>
      <p className="text-sm">Rule: {status?.rule_version || 'Unavailable'} · Triggered: {status?.rules_triggered.map(label).join(', ') || 'Unavailable'}</p>
      {status ? <>
        <p className="text-sm text-muted">
          {status.confidence_reason}
        </p>
        <EvidenceReferences
          title="Supporting decision evidence"
          references={status.supporting_evidence}
          records={data.evidenceRecords}
        />
        <EvidenceReferences
          title="Conflicting decision evidence"
          references={status.conflicting_evidence}
          records={data.evidenceRecords}
        />
        <EvidenceReferences
          title="Official status evidence"
          references={status.official_signal.evidence || []}
          records={data.evidenceRecords}
        />
        <details>
          <summary className="cursor-pointer text-sm text-accent-text">Inspect inference inputs, supporting / conflicting references and rule parameters</summary>
          <pre className="mt-3 max-h-[500px] overflow-auto whitespace-pre-wrap break-all rounded-lg bg-ink p-3 text-xs text-muted">
            {JSON.stringify(
              status,
              null,
              2
            )}
          </pre>
        </details>
      </> : null}
      <p className="text-xs text-muted">Age is recalculated every minute from observation time, never retrieval time. Physical freshness threshold: {physicalDays} days; official publication/status threshold: {officialDays} days. Thresholds use the stored inference rules, with 14/30-day display defaults if inference is unavailable.
        Collector health and data freshness are separate.</p>
    </PhysicalPanel>
  </div>
}
