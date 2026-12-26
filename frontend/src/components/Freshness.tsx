import type { Frequency, SeriesMeta } from '../../shared/types/data'
import { ageInDays } from '../../shared/lib/stats'
import { formatDate } from '../../shared/lib/format'
import { releaseStatus, SCHEDULE_SOURCE } from '../../shared/lib/releaseSchedule'
import { LabelBadge } from './SignalBadge'
import { useSyncStatus } from '../hooks/useSyncStatus'
import { sourceProblems } from '../../shared/lib/syncStatus'
import { DataFreshness } from './DataFreshness'
import { useSourceFreshness } from '../hooks/useSourceFreshness'

// Fallback only for series without a known publication calendar.
const staleThresholds: Record<Frequency, number> = { hourly: 3, daily: 7, weekly: 14, monthly: 60 }

function formatInstant(value: string) {
  return new Date(value).toLocaleString(undefined, { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', timeZoneName: 'short' })
}

/** ``source`` (optional): the registry id of the collector behind this series when it differs from the release schedule's
 *  default source (COT combined reports share the futures-only calendar but have their own collector). */
export function Freshness({ meta, observationDate, source }: { meta: SeriesMeta; observationDate: string; source?: string }) {
  const age = ageInDays(observationDate, meta.frequency)
  // The release instant comes from the backend calendar (holiday shifts included), the same one the
  // freshness line below shows as "Next expected"; the plain weekday rule is only the fallback.
  const sources = useSourceFreshness()
  const sourceId = source ?? (meta.releaseSchedule ? SCHEDULE_SOURCE[meta.releaseSchedule] : null)
  const calendar = sourceId ? sources?.sources[sourceId]?.publication : null
  const release = meta.releaseSchedule ? releaseStatus(meta.releaseSchedule, observationDate, Date.now(), calendar) : null
  const ruleTitle = release ? `${release.rule}${release.basis === 'calendar' ? '. Expected time from the publisher calendar (holiday shifts applied).' : '. Estimated from the weekday rule: the publisher calendar is unavailable, so holiday shifts are not applied.'}` : undefined
  const estimated = release?.basis === 'rule'
  const stale = release ? false : age > staleThresholds[meta.frequency]
  const available = meta.availableDate ? String(meta.availableDate).slice(0, 10) : null
  const firstSeen = meta.reportFirstSeenDate === undefined ? available : meta.reportFirstSeenDate
  const editionSeen = meta.reportFirstSeenDate !== undefined && available !== firstSeen ? available : null
  const nextLabel = release ? formatDate(release.nextObservation, meta.frequency === 'monthly') : ''
  // A failed collector leaves the previous file in place; without this the old value
  // reads as current until the release calendar eventually marks it overdue.
  const problems = sourceProblems(useSyncStatus() ?? null, meta.releaseSchedule, meta.id)
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
      <span>Observation: <strong className="font-medium text-subtle">{formatDate(observationDate, meta.frequency === 'monthly')}</strong></span>
      <span>{age} days old</span>
      {firstSeen ? <span title={meta.availabilityQuality || undefined}>First seen: {formatDate(firstSeen)}</span> : <span title={meta.availabilityQuality || undefined}>{meta.reportFirstSeenDate === undefined ? 'Publication date not recorded' : 'First seen date not recorded'}</span>}
      {editionSeen ? <span title={meta.availabilityQuality || undefined}>Current edition first seen: {formatDate(editionSeen)}</span> : null}
      {meta.checkedAt ? <span>Last checked: {formatDate(String(meta.checkedAt).slice(0, 10))}</span> : null}
      {meta.licenseNote ? <span className="basis-full">{meta.licenseNote}</span> : null}
      {release?.state === 'current' ? <span title={ruleTitle}>Next ({nextLabel}) {estimated ? 'estimated ≈' : 'expected'} {formatInstant(release.expectedAt)}{estimated ? ' (weekday rule)' : ''}</span> : null}
      {release?.state === 'awaiting' ? <span title={ruleTitle}>
        <LabelBadge
          label={`${nextLabel} release due — not yet collected`}
          tone="neutral"
        />
      </span> : null}
      {release?.state === 'overdue' ? <span title={ruleTitle}>
        <LabelBadge
          label={`Overdue: ${nextLabel} ${estimated ? 'estimated ≈' : 'expected'} ${formatInstant(release.expectedAt)}`}
          tone="warning"
        />
      </span> : null}
      {stale ? <LabelBadge label="Stale data" tone="warning" /> : null}
      {problems.map((problem) => <span key={problem.detail} title={problem.detail}><LabelBadge label={problem.label} tone="negative" /></span>)}
      {problems.length ? <span className="basis-full text-negative">{problems.map((problem) => problem.detail).join(' ')}</span> : null}
      <DataFreshness sources={sourceId ? [sourceId] : []} catalog={!source && meta.source ? [meta.source] : []} className="basis-full" />
    </div>
  )
}
