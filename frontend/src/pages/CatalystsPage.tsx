import { Fragment, useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ErrorState, LoadingState, NoData } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { Help, ContentPanel } from '../components/ContentPanel'
import { useApi } from '../hooks/useApi'
import { countdown, formatMetricValue, formatZ } from '../lib/events'
import {
  catalystLink, CONFIRMATION_HELP, CONFIRMATION_LABEL, CONFIRMATION_STYLE, dayLabel, filterItems, groupByDay, IMPORTANCE_LABEL,
  IMPORTANCE_ORDER, IMPORTANCE_STYLE, plain, REACTION_STATUS, shortDate, STATUS_LABEL, STATUS_STYLE, UNIT_SHORT, unitDigits,
  whenText, zonedClock, zonedTime
} from '../lib/catalysts'
import type {
  CatalystCalendar, CatalystDetail, CatalystItem, CatalystRelease, CatalystReleases, Confirmation, Importance, ImportanceLevel,
  PastReaction, Reaction, TypeEvidence, WeeklyMetric, WpsrMetric
} from '../types/catalysts'
import { fetchJson } from '../lib/http.ts'
import { signed } from '../lib/numbers.ts'

// Events & Catalysts. A calendar of everything the app can date, release tracking, and one detail
// screen per event. Every value comes from /api/events/*; this page only formats it.
const API = '/api/events'
const LOCAL_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone
type Zone = 'America/New_York' | 'local' | 'UTC'
const ZONES: Array<{
  value: Zone;
  label: string
}> = [
    {
      value: 'America/New_York',
      label: 'ET'
    },
    {
      value: 'local',
      label: 'Local'
    },
    {
      value: 'UTC',
      label: 'UTC'
    }
  ]
const button = 'rounded border border-edge px-2.5 py-1 text-xs text-foreground hover:bg-hover'
const active = 'rounded border border-accent/60 bg-accent/10 px-2.5 py-1 text-xs font-medium text-accent-text'

async function call<T>(url: string, signal?: AbortSignal): Promise<T> {
  return fetchJson(url, { signal, cache: 'no-store' })
}

function useNow(interval = 30_000) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), interval)
    return () => window.clearInterval(timer)
  }, [interval])
  return now
}

const zoneName = (zone: Zone) => zone === 'local' ? LOCAL_ZONE : zone

// Badges ---------------------------------------------------------------------------------------------------------
function ImportanceBadge({ importance }: { importance: Importance }) {
  return <span
    title={`${importance.basis === 'measured' ? 'Measured' : 'Declared (not measured)'}: ${importance.reason}`}
    className={`inline-flex cursor-help items-center gap-1 whitespace-nowrap rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${IMPORTANCE_STYLE[importance.level]}`}
  >
    {IMPORTANCE_LABEL[importance.level]}{importance.basis === 'declared' ? <span className="font-normal normal-case text-muted">declared</span> : null}
  </span>
}

function ConfirmationBadge({ confirmation }: { confirmation: Confirmation }) {
  return <span
    title={CONFIRMATION_HELP[confirmation]}
    className={`cursor-help whitespace-nowrap rounded border px-1.5 py-0.5 text-[10px] ${CONFIRMATION_STYLE[confirmation]}`}
  >
    {CONFIRMATION_LABEL[confirmation]}
  </span>
}

function ExternalLink({ href, children }: { href: string | null; children: React.ReactNode }) {
  if (!href) return null
  return <a href={href} target="_blank" rel="noreferrer" className="text-accent-text hover:underline">{children} ↗</a>
}

// Calendar -------------------------------------------------------------------------------------------------------
function CalendarRow({ item, zone, now }: { item: CatalystItem; zone: Zone; now: number }) {
  const title = item.detail_available === false ? <span className="font-semibold text-foreground">{item.title}</span>
    : <Link to={catalystLink(item.id)} className="font-semibold text-foreground hover:text-accent-text">{item.title}</Link>
  return <li className="grid gap-x-4 gap-y-1 px-4 py-2.5 md:grid-cols-[150px_1fr_auto]">
    <div className="font-mono text-xs">
      <div className="text-foreground">{item.at ? zonedClock(item.at, zoneName(zone)) : whenText(item)}</div>
      {item.at && zone !== 'America/New_York' ? <div className="text-[10px] text-muted">{zonedClock(item.at, 'America/New_York')}</div> : null}
      {item.at && zone === 'America/New_York' && item.publisher_timezone !== 'America/New_York' && item.publisher_timezone !== 'UTC'
        ? <div
          className="text-[10px] text-muted"
          title={`Publisher time zone ${item.publisher_timezone}`}
        >
          {zonedClock(
            item.at,
            item.publisher_timezone
          )}
        </div> : null}
    </div>
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-2">
        <ImportanceBadge importance={item.importance} />
        {title}
        <span className="text-[11px] text-muted">{item.reference_period !== 'unscheduled' ? `· ${item.reference_period}` : ''}</span>
        <ConfirmationBadge confirmation={item.confirmation} />
      </div>
      <p className="mt-0.5 line-clamp-1 text-[11px] text-muted" title={item.expected_data ?? ''}>{item.expected_data}</p>
      {item.schedule_note && (item.confirmation === 'tentative' || item.confirmation === 'estimated' || item.status === 'overdue')
        ? <p className="mt-0.5 text-[10px] text-amber/90">{item.schedule_note}</p> : null}
      {item.notes.map(note => <p key={note} className="mt-0.5 text-[10px] text-muted">{note}</p>)}
    </div>
    <div className="text-right text-[11px]">
      <div className={`font-semibold ${STATUS_STYLE[item.status]}`}>{STATUS_LABEL[item.status]}</div>
      {item.at && item.status === 'upcoming' ? <div className="font-mono text-muted">{countdown(item.at, now)}</div> : null}
      <div className="mt-0.5 flex flex-wrap justify-end gap-1">
        {item.markets.slice(
          0,
          4
        ).map(m => <span
          key={m}
          className="rounded bg-white/5 px-1 text-[10px] text-subtle"
        >
          {m}
        </span>)}
      </div>
    </div>
  </li>
}

function CalendarPanel({ calendar, zone, setZone, days, setDays }: {
  calendar: CatalystCalendar; zone: Zone; setZone: (z: Zone) => void; days: number; setDays: (d: number) => void
}) {
  const now = useNow()
  const [minImportance, setMinImportance] = useState<ImportanceLevel>('routine')
  const [types, setTypes] = useState<Set<string> | null>(null)
  const items = filterItems(calendar.items, { types, minImportance })
  const undated = filterItems(calendar.undated, { types, minImportance })
  const toggle = (type: string) => setTypes(current => {
    const next = new Set(current ?? calendar.types.map(t => t.type))
    if (next.has(type)) next.delete(type)
    else next.add(type)
    return next.size === calendar.types.length ? null : next
  })
  return <ContentPanel
    sources={[
      'eia_weekly',
      'cftc_cot',
      'baker_hughes',
      'steo',
      'opec',
      'jodi'
    ]}
    title="Upcoming events"
    subtitle={`Next ${calendar.horizon_days} days, plus anything due and not yet collected. Times in ${zone === 'local' ? `your time zone (${LOCAL_ZONE})` : zone === 'UTC' ? 'UTC' : 'New York (exchange) time'}; DST is applied per date.`}
    actions={<div className="flex flex-wrap items-center gap-1">
      {[7, 14, 45, 90].map(d => <button key={d} className={days === d ? active : button} onClick={() => setDays(d)}>{d}d</button>)}
      <span className="mx-1 h-4 w-px bg-edge" />
      {ZONES.map(z => <button key={z.value} className={zone === z.value ? active : button} onClick={() => setZone(z.value)}>{z.label}</button>)}
    </div>}
  >
    <div className="mt-3 flex flex-wrap items-center gap-1.5 text-xs">
      <span className="text-muted">Importance</span>
      {IMPORTANCE_ORDER.map(level => <button key={level} className={minImportance === level ? active : button} onClick={() => setMinImportance(level)}>
        {level === 'routine' ? 'All' : `${IMPORTANCE_LABEL[level]}${level === 'notable' ? '+' : ''}`}</button>)}
      <span className="mx-1 h-4 w-px bg-edge" />
      {calendar.types.map(t => <button
        key={t.type}
        className={!types || types.has(t.type) ? active : button}
        onClick={() => toggle(t.type)}
      >
        {t.short ?? t.title}
      </button>)}
    </div>
    {calendar.errors.length ? <div className="mt-3 rounded border border-amber/40 bg-amber/5 p-2 text-[11px] text-amber">
      {calendar.errors.map(e => <p key={e.source}>{e.source}: {e.error}</p>)}</div> : null}
    {items.length ? groupByDay(items).map(([day, group]) => <div key={day} className="mt-3 overflow-hidden rounded-lg border border-edge">
      <h3 className="border-b border-edge bg-white/[0.02] px-4 py-1.5 text-[11px] font-semibold uppercase tracking-wide text-subtle">{dayLabel(day)}</h3>
      <ul className="divide-y divide-edge/70">{group.map(item => <CalendarRow key={item.id} item={item} zone={zone} now={now} />)}</ul>
    </div>) : <div className="mt-3"><NoData label="No dated events match these filters." /></div>}
    {undated.length ? <div className="mt-4 rounded-lg border border-dashed border-edge p-3">
      <h3 className="text-[11px] font-semibold uppercase tracking-wide text-subtle">Not scheduled <Help text="Irregular or uncollected events. Dates are never generated for them; enter a confirmed or tentative date from the publisher in config/catalysts.json (manual_events)." /></h3>
      <ul className="mt-2 space-y-2">{undated.map(item => <li key={item.id} className="text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <ImportanceBadge importance={item.importance} />
          <span className="font-semibold text-foreground">
            {item.title}
          </span>
          <ConfirmationBadge confirmation={item.confirmation} />
        </div>
        <p className="mt-0.5 text-[11px] text-muted">{item.schedule_note} <ExternalLink href={item.schedule_url}>schedule</ExternalLink></p>
      </li>)}</ul>
    </div> : null}
  </ContentPanel>
}

// Release tracking -----------------------------------------------------------------------------------------------
function ReleasesPanel({ releases }: { releases: CatalystReleases }) {
  return <ContentPanel
    sources={[
      'eia_weekly',
      'cftc_cot',
      'baker_hughes',
      'steo',
      'opec',
      'jodi'
    ]}
    title="Release tracking"
    subtitle={`Releases in the last ${releases.days} days: expected vs actual publication, headline values against consensus or an explicitly labelled baseline, and significant deviations.`}
  >
    {releases.errors.length ? <p className="mt-2 text-[11px] text-amber">{releases.errors.map(e => `${e.source}: ${e.error}`).join(' · ')}</p> : null}
    {releases.releases.length ? <div className="mt-3 overflow-x-auto"><table className="w-full min-w-[880px] text-xs">
      <thead className="text-muted"><tr>
        <th className="py-1 pr-2 text-left font-medium">Release</th>
        <th className="px-2 text-left font-medium">Expected <Help text="Scheduled publication (rule, override or exchange calendar), New York time." /></th>
        <th className="px-2 text-left font-medium">Actual publication <Help text="Observed publication time when known; otherwise the basis says what is known (source release date, collection time)." /></th>
        <th className="px-2 text-left font-medium">Values</th>
        <th className="pl-2 text-left font-medium">Deviations</th>
      </tr></thead>
      <tbody>{releases.releases.map(r => <ReleaseRow key={r.id} release={r} />)}</tbody>
    </table></div> : <div className="mt-3"><NoData label="No releases collected in this window." /></div>}
  </ContentPanel>
}

function ReleaseRow({ release }: { release: CatalystRelease }) {
  return <tr className="border-t border-edge/60 align-top">
    <td className="py-2 pr-2"><Link to={release.link} className="font-semibold text-foreground hover:text-accent-text">{release.short ?? release.title}</Link>
      <div className="text-[10px] text-muted">{release.reference_period}{release.first_hand ? '' : ' · backfilled vintage'}</div></td>
    <td className="px-2 font-mono text-[11px] text-subtle">
      {release.expected_at ? zonedTime(
        release.expected_at,
        'America/New_York'
      ) : release.released_date ?? '—'}
    </td>
    <td className="px-2 text-[11px] text-muted">
      {release.released_at ? <span className="font-mono text-foreground">
        {zonedTime(
          release.released_at,
          'America/New_York'
        )}
      </span> : release.released_date && !release.expected_at ? <span className="font-mono text-foreground">
        {release.released_date}
      </span> : 'time not observed'}
      <div className="text-[10px]">{release.released_basis?.replaceAll('_', ' ')}</div>
      {release.attached_at ? <div className="text-[10px]">collected {zonedTime(release.attached_at, 'America/New_York')}</div> : null}
    </td>
    <td className="px-2 text-[11px] text-foreground">{release.headline.map(h => <div key={h}>{h}</div>)}
      {release.picture.slice(0, 2).map(p => <div key={p.metric} className="text-[10px] text-muted">{p.text}</div>)}</td>
    <td className="pl-2 text-[11px]">
      {release.deviations.length ? release.deviations.map(d => <div
        key={d.metric}
        className={d.level === 'high' ? 'text-negative' : 'text-amber'}
      >
        {d.text}
      </div>)
      : <span className="text-muted">none beyond 2σ</span>}
    </td>
  </tr>
}

// Importance evidence --------------------------------------------------------------------------------------------
function EvidencePanel({ calendar }: { calendar: CatalystCalendar }) {
  return <ContentPanel sources={['pricing']} title="How importance is set" subtitle={calendar.caveat}>
    <ul className="mt-3 divide-y divide-edge/60 text-xs">{calendar.types.map(t => <li key={t.type} className="flex flex-wrap items-baseline gap-2 py-1.5">
      <span className="w-48 shrink-0 font-semibold text-foreground">{t.short ?? t.title}</span>
      <ImportanceBadge importance={t.importance} />
      <span className="min-w-0 flex-1 text-[11px] text-muted">{t.importance.reason}</span>
    </li>)}</ul>
  </ContentPanel>
}

// Detail ---------------------------------------------------------------------------------------------------------
function TimeCard({ item }: { item: CatalystItem }) {
  const now = useNow(1000)
  const zones = [...new Set(['America/New_York', item.publisher_timezone, LOCAL_ZONE, 'UTC'])]
  return <div className="rounded-lg border border-edge bg-ink p-3 text-xs">
    {item.at ? <>
      <div className="font-mono text-lg text-white">{countdown(item.at, now)}</div>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
        {zones.map(zone => <Fragment key={zone}>
          <dt className="text-muted">
            {zone === 'America/New_York' ? 'Exchange (New York)' : zone === LOCAL_ZONE ? `You (${zone})` : zone === item.publisher_timezone ? `Publisher (${zone})` : zone}
          </dt>
          <dd className="font-mono text-foreground">{zonedTime(item.at!, zone)}</dd>
        </Fragment>)}
      </dl>
    </> : <div className="text-foreground">
      {item.window ? <>Estimated window <span className="font-mono">{shortDate(item.window[0])} – {shortDate(item.window[1])}</span>{item.date ? <> (median day <span className="font-mono">
        {shortDate(item.date)}
      </span>)</> : null}. No time is stated.</>
      : item.date ? <>Date <span className="font-mono">{item.date}</span>; time not announced.</> : 'No date can be stated.'}
    </div>}
    <p className="mt-2 text-[11px] text-muted"><ConfirmationBadge confirmation={item.confirmation} /> {item.schedule_note}</p>
    <p className="mt-1 text-[11px]">
      <ExternalLink href={item.source_url}>Source</ExternalLink>
      {item.schedule_url && item.schedule_url !== item.source_url ? <> · <ExternalLink href={item.schedule_url}>Publisher schedule</ExternalLink></> : null}
    </p>
  </div>
}

function isWpsr(metric: WpsrMetric | WeeklyMetric): metric is WpsrMetric {
  return 'basis' in metric
}

function DevBadge({ level }: { level: 'notable' | 'high' | null }) {
  if (!level) return <span className="text-muted">—</span>
  return <span className={`rounded border px-1 text-[10px] font-semibold ${level === 'high' ? 'border-negative/60 text-negative' : 'border-amber/50 text-amber'}`}>
    {level === 'high' ? '≥3σ' : '≥2σ'}
  </span>
}

function WpsrTable({ metrics, released }: { metrics: WpsrMetric[]; released: boolean }) {
  return <div className="overflow-x-auto"><table className="w-full min-w-[1080px] text-xs">
    <thead className="text-muted"><tr>
      <th className="py-1 pr-2 text-left font-medium">Metric</th>
      <th className="px-2 text-right font-medium">Consensus <Help text="Hand-entered on /events before the release. Never estimated." /></th>
      <th className="px-2 text-right font-medium">5y same week <Help text="Baseline, not a consensus: the average of the same week in the previous five years (current EIA vintage), with its range." /></th>
      <th className="px-2 text-right font-medium">156-week distribution <Help text="p10 / median / p90 of the metric's prior 156 weekly values; no look-ahead." /></th>
      {released ? <>
        <th className="px-2 text-right font-medium">Actual</th>
        <th className="px-2 text-right font-medium">Surprise <Help text="Actual minus consensus when one was entered; otherwise actual minus the labelled 5-year baseline." /></th>
        <th className="px-2 text-right font-medium">Move z <Help text="How unusual the actual is versus the prior 156 weeks (demeaned)." /></th>
        <th className="px-2 text-right font-medium">Prev. → revised</th>
        <th className="px-2 text-center font-medium">Deviation</th>
      </> : null}
      <th className="pl-2 text-right font-medium">Chart</th>
    </tr></thead>
    <tbody>{metrics.map(m => <tr key={m.metric} className="border-t border-edge/60">
      <td className="py-1.5 pr-2 text-foreground">{m.label}<span className="ml-1 text-[10px] text-muted">{m.basis === 'change' ? 'w/w Δ' : 'level'}</span></td>
      <td className="px-2 text-right font-mono">
        {m.expected == null ? <span className="text-[10px] text-amber/80">not entered</span> : formatMetricValue(
          m.expected,
          m
        )}
      </td>
      <td className="px-2 text-right font-mono text-subtle">
        {m.seasonal ? <>
          {formatMetricValue(
            m.seasonal.mean,
            m
          )}
          <div className="text-[10px] text-muted">{formatMetricValue(
            m.seasonal.min,
            m
          )} … {formatMetricValue(
            m.seasonal.max,
            m
          )}</div>
        </> : '—'}
      </td>
      <td className="px-2 text-right font-mono text-[11px] text-subtle">
        {m.distribution.n ? `${formatMetricValue(
          m.distribution.p10,
          m
        )} / ${formatMetricValue(
          m.distribution.median,
          m
        )} / ${formatMetricValue(
          m.distribution.p90,
          m
        )}` : '—'}
      </td>
      {released ? <>
        <td className="px-2 text-right font-mono text-foreground">
          {formatMetricValue(
            m.actual,
            m
          )}
          {m.actual_quality === 'current_vintage' ? <div className="text-[10px] text-muted">current vintage</div> : null}
        </td>
        <td className="px-2 text-right font-mono">
          {m.surprise_abs != null ? <>
            {formatMetricValue(
              m.surprise_abs,
              m,
              true
            )}
            <div className="text-[10px] text-muted">vs consensus{m.surprise_z != null ? ` · ${formatZ(m.surprise_z)}` : ''}</div>
          </>
          : m.vs_baseline != null ? <>{formatMetricValue(m.vs_baseline, m, true)}<div className="text-[10px] text-muted">vs 5y baseline</div></> : '—'}
        </td>
        <td className="px-2 text-right font-mono">{formatZ(m.move_z)}</td>
        <td className="px-2 text-right font-mono text-[11px] text-subtle">{formatMetricValue(m.previous, m)} → {formatMetricValue(m.revised_previous, m)}
          {m.previous_revision ? <div className="text-[10px] text-amber">rev {formatMetricValue(m.previous_revision, m, true)}</div> : null}</td>
        <td className="px-2 text-center"><DevBadge level={m.deviation} /></td>
      </> : null}
      <td className="pl-2 text-right">{m.chart ? <Link to={m.chart} className="text-accent-text">chart</Link> : null}</td>
    </tr>)}</tbody>
  </table></div>
}

function weeklyValue(value: number | null, units: string, sign = false) {
  return value == null ? '—' : `${sign ? signed(value, unitDigits(units)) : plain(value, unitDigits(units))} ${UNIT_SHORT[units] ?? units}`
}

function WeeklyTable({ metrics }: { metrics: WeeklyMetric[] }) {
  return <div className="overflow-x-auto"><table className="w-full min-w-[820px] text-xs">
    <thead className="text-muted"><tr>
      <th className="py-1 pr-2 text-left font-medium">Metric</th>
      <th className="px-2 text-right font-medium">Value</th>
      <th className="px-2 text-right font-medium">Previous week <Help text="The explicit baseline: no consensus exists for this release." /></th>
      <th className="px-2 text-right font-medium">Change</th>
      <th className="px-2 text-right font-medium">Change z <Help text="Weekly change against the prior 156 weekly changes (demeaned)." /></th>
      <th className="px-2 text-right font-medium">Weekly-change p10 / p90</th>
      <th className="pl-2 text-center font-medium">Deviation</th>
    </tr></thead>
    <tbody>{metrics.map(m => <tr key={m.metric} className="border-t border-edge/60">
      <td className="py-1.5 pr-2 text-foreground">{m.label}</td>
      <td className="px-2 text-right font-mono text-foreground">
        {weeklyValue(
          m.value,
          m.units
        )}
        {m.positioning_z3y != null ? <div className="text-[10px] text-muted">3-year z {signed(
          m.positioning_z3y,
          1
        )}</div> : null}
      </td>
      <td className="px-2 text-right font-mono text-subtle">{weeklyValue(m.previous, m.units)}</td>
      <td className="px-2 text-right font-mono">{weeklyValue(m.change, m.units, true)}</td>
      <td className="px-2 text-right font-mono">{formatZ(m.change_z)}</td>
      <td className="px-2 text-right font-mono text-[11px] text-subtle">{weeklyValue(
        m.distribution.p10,
        m.units,
        true
      )} / {weeklyValue(
        m.distribution.p90,
        m.units,
        true
      )}</td>
      <td className="pl-2 text-center"><DevBadge level={m.deviation} /></td>
    </tr>)}</tbody>
  </table></div>
}

function ReactionCells({ r }: { r: Reaction }) {
  return <>
    <td className="px-2 font-mono text-[11px] text-muted">{r.cl_window ? `${r.cl_window[0]} → ${r.cl_window[1]}` : '—'}</td>
    <td className="px-2 font-mono text-[11px] text-subtle">{r.contract ?? (r.basis?.startsWith('eia') ? 'M1 (EIA)' : '—')}</td>
    <td className="px-2 text-right font-mono">
      {r.cl_status === 'ok' ? <>{signed(r.cl)} <span className="text-muted">({signed(
        r.cl_pct,
        2,
        '%'
      )})</span></> : <span className="text-[10px] text-muted">
        {REACTION_STATUS[r.cl_status]}
      </span>}
    </td>
    <td className="px-2 text-right font-mono">{r.cl_status === 'ok' ? signed(r.spread) : '—'}</td>
    <td className="pl-2 text-right font-mono">
      {r.ovx_status === 'ok' ? signed(r.ovx) : <span className="text-[10px] text-muted">
        {REACTION_STATUS[r.ovx_status]}
      </span>}
    </td>
  </>
}

function ReactionsPanel({ detail }: { detail: CatalystDetail }) {
  const rows: Array<{ key: string; label: React.ReactNode; timing: string; r: Reaction }> = []
  if (detail.reaction) rows.push({
    key: 'this',
    label: <span className="font-semibold text-white">This release</span>,
    timing: 'scheduled time',
    r: detail.reaction
  })
  for (const p of detail.previous_reactions) rows.push({
    key: p.id,
    label: <Link
      to={catalystLink(p.id)}
      className="text-foreground hover:text-accent-text"
    >
      {p.reference_period}
    </Link>,
    timing: p.timing,
    r: p as PastReaction
  })
  return <ContentPanel
    sources={['pricing']}
    title="Previous release reactions"
    subtitle="Settlement-to-settlement change over the CME session containing the event time (14:30 ET settlement; a 15:30 ET release is measured over the next session). OVX uses its close. Association only: the session contains everything else that happened."
  >
    {rows.length ? <div className="mt-3 overflow-x-auto"><table className="w-full min-w-[820px] text-xs">
      <thead className="text-muted"><tr>
        <th className="py-1 pr-2 text-left font-medium">Release</th>
        <th className="px-2 text-left font-medium">Event time (ET) <Help text="The instant the window is aligned to and how it is known (observed, calendar rule or approximate)." /></th>
        <th className="px-2 text-left font-medium">Settlements</th>
        <th className="px-2 text-left font-medium">Contract</th>
        <th className="px-2 text-right font-medium">CL M1 $ (%)</th>
        <th className="px-2 text-right font-medium">CL1−CL2 $</th>
        <th className="pl-2 text-right font-medium">OVX pts</th>
      </tr></thead>
      <tbody>{rows.map(row => <tr key={row.key} className="border-t border-edge/60">
        <td className="py-1.5 pr-2">{row.label}</td>
        <td className="px-2 font-mono text-[11px] text-subtle">
          {zonedTime(
            row.r.at,
            'America/New_York'
          )}
          <div className="text-[10px] text-muted">
            {row.timing}
          </div>
        </td>
        <ReactionCells r={row.r} />
      </tr>)}</tbody>
    </table></div> : <div className="mt-3"><NoData label="No release history for this event type." /></div>}
    {detail.intraday && !detail.intraday.available ? <p className="mt-2 text-[11px] text-muted">Intraday (1-minute) reactions: {detail.intraday.reason} <Link
      to="/event-studies"
      className="text-accent-text"
    >Event studies</Link></p> : null}
  </ContentPanel>
}

// Catalyst types -> config/data_sources.json ids for the freshness line (the type's collected data).
const CATALYST_SOURCES: Record<string, string[]> = {
  eia_wpsr: ['eia_weekly'], cftc_cot: ['cftc_cot'], baker_hughes: ['baker_hughes'], eia_steo: ['steo'],
  opec_momr: ['opec'], jodi: ['jodi'], cl_expiry: ['ibkr_futures'], lo_expiry: ['options']
}

function catalystSources(type: string) {
  return CATALYST_SOURCES[type] ?? []
}

function ImportancePanel({ evidence }: { evidence: TypeEvidence }) {
  const rows = (['cl_pct', 'spread', 'ovx'] as const).map(key => [key, evidence.instruments[key]] as const)
  return <ContentPanel
    sources={[
      'pricing'
    ]}
    title="Event importance"
    subtitle="Median absolute session move on release sessions vs every other session in the same years, with a rank-based (Mann-Whitney) z. Fixed thresholds set the level; nothing is model-generated."
  >
    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
      <ImportanceBadge importance={evidence} />
      <span className="text-muted">
        {evidence.reason}
      </span>
    </div>
    <div className="mt-3 overflow-x-auto"><table className="w-full min-w-[640px] text-xs">
      <thead className="text-muted"><tr>
        <th className="py-1 pr-2 text-left font-medium">Instrument</th><th className="px-2 text-right font-medium">Release sessions</th>
        <th className="px-2 text-right font-medium">Other sessions</th><th className="px-2 text-right font-medium">Ratio</th>
        <th className="px-2 text-right font-medium">z</th><th className="pl-2 text-right font-medium">Period</th>
      </tr></thead>
      <tbody>{rows.map(([key, v]) => <tr key={key} className={`border-t border-edge/60 ${evidence.decided_by === key ? 'bg-white/[0.03]' : ''}`}>
        <td className="py-1.5 pr-2 text-foreground">{v.label}</td>
        <td className="px-2 text-right font-mono">{v.event_median_abs == null ? '—' : plain(
          v.event_median_abs,
          2
        )} <span className="text-muted">n={v.n_event}</span></td>
        <td className="px-2 text-right font-mono">{v.base_median_abs == null ? '—' : plain(
          v.base_median_abs,
          2
        )} <span className="text-muted">n={v.n_base}</span></td>
        <td className="px-2 text-right font-mono">{v.ratio == null ? '—' : `${v.ratio.toFixed(2)}×`}</td>
        <td className="px-2 text-right font-mono">{v.z == null ? '—' : signed(v.z, 1)}</td>
        <td className="pl-2 text-right font-mono text-[11px] text-muted">{v.period ? `${v.period[0].slice(0, 4)}–${v.period[1].slice(0, 4)}` : '—'}</td>
      </tr>)}</tbody>
    </table></div>
  </ContentPanel>
}

function ImplicationsPanel({ detail }: { detail: CatalystDetail }) {
  const channels = Object.entries(detail.implications.channels).filter(([, text]) => text)
  const label: Record<string, string> = { cl: 'CL (outright)', spreads: 'Calendar spreads', volatility: 'Volatility & options' }
  return <ContentPanel title="Potential implications" subtitle={detail.implications.caveat} sources={catalystSources(detail.type)}>
    <dl className="mt-3 grid gap-2 text-xs sm:grid-cols-3">{channels.map(([key, text]) => <div key={key} className="rounded border border-edge p-2">
      <dt className="text-[10px] font-semibold uppercase tracking-wide text-muted">
        {label[key] ?? key}
      </dt>
      <dd className="mt-1 text-foreground">
        {text}
      </dd>
    </div>)}</dl>
    {detail.association ? <div className="mt-4">
      <h4 className="text-[11px] font-semibold text-subtle">Historical association: split by {detail.association.split}</h4>
      <div className="mt-2 overflow-x-auto"><table className="w-full min-w-[720px] text-xs">
        <thead className="text-muted"><tr>
          <th className="py-1 pr-2 text-left font-medium">Group</th>
          <th className="px-2 text-right font-medium">n</th>
          <th className="px-2 text-right font-medium">CL M1 % median (p10 / p90)</th>
          <th className="px-2 text-right font-medium">CL1−CL2 $ median</th>
          <th className="pl-2 text-right font-medium">OVX median</th>
        </tr></thead>
        <tbody>{detail.association.groups.map(g => <tr key={g.key} className="border-t border-edge/60">
          <td className="py-1.5 pr-2 text-foreground">{g.label}</td>
          <td className="px-2 text-right font-mono">{g.n}</td>
          <td className="px-2 text-right font-mono">{signed(
            g.cl_pct.median,
            2,
            '%'
          )} <span className="text-muted">({signed(
            g.cl_pct.p10,
            2
          )} / {signed(
            g.cl_pct.p90,
            2
          )})</span></td>
          <td className="px-2 text-right font-mono">{signed(g.spread.median, 3)}</td>
          <td className="pl-2 text-right font-mono">{signed(g.ovx.median, 2)}</td>
        </tr>)}</tbody>
      </table></div>
      <p className="mt-1 text-[11px] text-muted">Difference between groups (Mann-Whitney z): CL {signed(
        detail.association.tests.cl_pct,
        1
      )}, spread {signed(
        detail.association.tests.spread,
        1
      )}, OVX {signed(
        detail.association.tests.ovx,
        1
      )}. |z| below 2 is not a detectable difference. {detail.association.caveat}</p>
    </div> : null}
  </ContentPanel>
}

function TrackingPanel({ detail }: { detail: CatalystDetail }) {
  const t = detail.tracking
  const ny = (iso?: string | null) => iso ? zonedTime(iso, 'America/New_York') : null
  const rows: Array<[string, React.ReactNode]> = [
    [
      'Expected publication',
      ny(t.expected_at) ?? (t.expected_window ? `${t.expected_window[0]} – ${t.expected_window[1]} (estimated)` : t.expected_date ?? '—')
    ],
    ['Schedule basis', t.schedule_basis ?? '—'],
    [
      'Actual publication',
      ny(t.released_at) ?? t.released_date ?? (detail.event_status === 'released' ? 'time not observed' : 'not published / not collected yet')
    ],
    ['Publication basis', t.released_basis?.replaceAll('_', ' ') ?? '—']
  ]
  if (t.days_vs_expected != null) rows.push(['Versus estimate', `${signed(t.days_vs_expected, 0)} days`])
  if (t.first_seen_at) rows.push(['First collected', ny(t.first_seen_at)])
  if (t.attached_at) rows.push(['Values attached', ny(t.attached_at)])
  if (t.quality?.length) rows.push(['Value vintage', t.quality.join(', ').replaceAll('_', ' ')])
  return <ContentPanel title="Release tracking" sources={catalystSources(detail.type)}>
    <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
      {rows.map(([k, v]) => <Fragment key={k}>
        <dt className="text-muted">
          {k}
        </dt>
        <dd className="font-mono text-foreground">
          {v}
        </dd>
      </Fragment>)}
    </dl>
    <h4 className="mt-3 text-[11px] font-semibold text-subtle">Revisions</h4>
    {t.revisions.length ? <ul className="mt-1 space-y-0.5 text-[11px] text-muted">
      {t.revisions.map((r, i) => <li key={i}><span className="font-mono">
        {r.observed_at}
      </span> · {r.metric} {r.field === 'expected_excluded' ? 'late consensus excluded' : 'revised'}: {r.old_value} → {r.new_value}</li>)}
    </ul>
      : <p className="mt-1 text-[11px] text-muted">
        {t.revisions_note ?? 'No revision of this release observed yet. Revisions of the prior week are in the Prev. → revised column.'}
      </p>}
  </ContentPanel>
}

function PostRelease({ detail }: { detail: CatalystDetail }) {
  const post = detail.post_release
  if (!post) return null
  return <ContentPanel
    title="Post-release analysis"
    sources={catalystSources(detail.type)}
    subtitle="Deviations of at least 2σ against the metric's own history or a hand-entered consensus, and how the stock picture moved against the 5-year same-week average."
  >
    {post.deviations.length ? <ul className="mt-2 space-y-1 text-xs">
      {post.deviations.map(d => <li
        key={d.metric}
        className="flex flex-wrap items-baseline gap-2"
      >
      <DevBadge level={d.level} />
        <span className="text-foreground">
          {d.text}
        </span>
        {d.chart ? <Link
          to={d.chart}
          className="text-accent-text"
        >chart</Link> : null}
      </li>)}
    </ul>
      : <p className="mt-2 text-xs text-muted">No metric deviated by 2σ or more.</p>}
    {post.picture.length ? <div className="mt-3">
      <h4 className="text-[11px] font-semibold text-subtle">What changed in the stock picture</h4>
      <ul className="mt-1 space-y-0.5 text-xs">
        {post.picture.map(p => <li key={p.metric}>
          <Link
            to={p.chart}
            className="text-foreground hover:text-accent-text"
          >
            {p.text}
          </Link>
        <span className="ml-1 text-muted">({signed(p.change_pp, 1)} pp; level {plain(p.level, 1)} {UNIT_SHORT[p.units] ?? p.units})</span>
        </li>)}
      </ul>
    </div> : null}
    {post.values_note ? <p className="mt-2 text-[11px] text-muted">{post.values_note} {post.values_link ? <Link
      to={post.values_link}
      className="text-accent-text"
    >Open</Link> : null}</p> : null}
    <p className="mt-2 text-[11px] text-muted">Confirmed releases also appear on <Link to="/" className="text-accent-text">Market Pulse</Link>.</p>
  </ContentPanel>
}

function DetailView({ id }: { id: string }) {
  const { data, error, loading } = useApi(signal => call<CatalystDetail>(`${API}/catalyst?id=${encodeURIComponent(id)}`, signal), [id])
  if (loading && !data) return <LoadingState label="Loading event detail…" />
  if (error || !data) return <ErrorState message={error ?? 'No detail returned'} />
  const { item } = data
  const metrics = data.metrics ?? []
  const wpsr = metrics.filter(isWpsr)
  const weekly = metrics.filter((m): m is WeeklyMetric => !isWpsr(m))
  const released = data.event_status === 'released'
  return <div className="space-y-4">
    <Link to="/catalysts" className="text-xs text-accent-text">← Events & Catalysts</Link>
    <PageHeader
      eyebrow={`${item.source} · ${item.category ?? 'event'}`}
      title={item.title}
      subtitle={`${item.reference_period} · ${item.expected_data ?? ''}`}
      actions={<div className="flex flex-wrap items-center justify-end gap-2">
        <ImportanceBadge importance={item.importance} />
        <ConfirmationBadge confirmation={item.confirmation} />
        <span className={`text-xs font-semibold ${STATUS_STYLE[data.event_status]}`}>{STATUS_LABEL[data.event_status]}</span>
      </div>}
    />
    <div className="grid gap-4 lg:grid-cols-3">
      <TimeCard item={item} />
      <div className="rounded-lg border border-edge bg-ink p-3 text-xs lg:col-span-2">
        <h3 className="text-[11px] font-semibold uppercase tracking-wide text-subtle">Previous observation</h3>
        {data.previous_observation ? <p className="mt-1 text-foreground">
          {data.previous_observation.reference_period}
          {data.previous_observation.id ? <> · <Link
            to={catalystLink(data.previous_observation.id)}
            className="text-accent-text"
          >open</Link></> : null}
          {data.previous_observation.released_date ? ` · published ${data.previous_observation.released_date}` : ''}
        </p> : <p className="mt-1 text-muted">None collected.</p>}
        {data.previous_observation?.values ? <ul className="mt-1 grid gap-x-4 gap-y-0.5 sm:grid-cols-2">{data.previous_observation.values.map(v => {
          const value = 'actual' in v ? v.actual : (v as WeeklyMetric).value
          const text = 'basis' in v && v.basis ? formatMetricValue(
            value as number | null,
            {
              units: v.units,
              basis: v.basis
            }
          ) : weeklyValue(
            value as number | null,
            v.units
          )
          return <li
            key={v.metric}
            className="flex justify-between gap-2"
          >
            <span className="text-muted">
              {v.label}
            </span>
            <span className="font-mono text-foreground">
              {text}
            </span>
          </li>
        })}</ul> : null}
        <h3 className="mt-3 text-[11px] font-semibold uppercase tracking-wide text-subtle">Consensus</h3>
        <p className="mt-1 text-subtle">
          {data.consensus.entered ? `${data.consensus.entered}/${data.consensus.total} metrics entered${data.consensus.locked ? ' (locked)' : ''}.` : data.consensus.note}
          {data.consensus.entry_link && !data.consensus.locked ? <> <Link
            to={data.consensus.entry_link}
            className="text-accent-text"
          >Enter consensus</Link></> : null}
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          {data.links.map(l => <Link
            key={l.to}
            to={l.to}
            className="rounded border border-edge px-2 py-0.5 text-[11px] text-foreground hover:border-accent/50 hover:text-accent-text"
          >
            {l.label}
          </Link>)}
        </div>
      </div>
    </div>
    {item.notes.length ? <div className="rounded border border-amber/40 bg-amber/5 p-2 text-[11px] text-amber">
      {item.notes.map(n => <p key={n}>
        {n}
      </p>)}
    </div> : null}
    {wpsr.length ? <ContentPanel
      sources={catalystSources(data.type)}
      title={released ? 'Reported values' : 'What to expect'}
      subtitle={released ? 'Actual against consensus (when entered) or the labelled 5-year baseline, with the historical distribution and revisions.' : 'Previous observation, any entered consensus, the seasonal baseline and the historical distribution for each metric.'}
    >
      <div className="mt-3"><WpsrTable metrics={wpsr} released={released} /></div></ContentPanel> : null}
    {weekly.length ? <ContentPanel
      sources={catalystSources(data.type)}
      title="Reported values"
      subtitle="No consensus exists for this release; the previous week is the explicit baseline."
    >
      <div className="mt-3">
        <WeeklyTable metrics={weekly} />
      </div>
    </ContentPanel> : null}
    {data.errors?.length ? <p className="text-[11px] text-amber">{data.errors.map(e => `${e.metric}: ${e.error}`).join(' · ')}</p> : null}
    <PostRelease detail={data} />
    <div className="grid gap-4 xl:grid-cols-2">
      <TrackingPanel detail={data} />
      <ImportancePanel evidence={data.importance} />
    </div>
    <ReactionsPanel detail={data} />
    <ImplicationsPanel detail={data} />
  </div>
}

// Page -----------------------------------------------------------------------------------------------------------
export function CatalystsPage() {
  const { id } = useParams()
  const [days, setDays] = useState(45)
  const [zone, setZone] = useState<Zone>('America/New_York')
  const calendar = useApi(signal => call<CatalystCalendar>(`${API}/calendar?days=${days}`, signal), [days])
  const releases = useApi(signal => call<CatalystReleases>(`${API}/releases`, signal), [])
  const next = useMemo(() => calendar.data?.items.find(i => i.status === 'upcoming' && i.importance.level !== 'routine' && i.at), [calendar.data])
  if (id) return <DetailView id={id} />
  return <div className="space-y-5">
    <PageHeader
      eyebrow="Events & Catalysts"
      title="Oil market calendar"
      subtitle="Scheduled releases and exchange dates that can move WTI futures, calendar spreads and volatility, with release tracking and evidence-based importance. Irregular events appear only with a date entered from the publisher; estimated dates are shown as windows."
      actions={next ? <Link
        to={catalystLink(next.id)}
        className="block rounded-lg border border-edge bg-panel px-3 py-2 text-right text-xs hover:border-accent/50"
      >
        <div className="text-muted">Next notable</div><div className="font-semibold text-white">{next.short}</div>
        <div className="font-mono text-accent-text">{zonedTime(next.at!, 'America/New_York')}</div></Link> : null}
    />
    {calendar.error ? <ErrorState message={`${calendar.error}. Run python events/sync.py (part of python sync_fast.py).`} /> : null}
    {calendar.loading && !calendar.data ? <LoadingState label="Building the calendar…" /> : null}
    {calendar.data ? <CalendarPanel calendar={calendar.data} zone={zone} setZone={setZone} days={days} setDays={setDays} /> : null}
    {releases.error ? <ErrorState message={releases.error} /> : releases.data ? <ReleasesPanel releases={releases.data} /> : <LoadingState label="Loading recent releases…" />}
    {calendar.data ? <EvidencePanel calendar={calendar.data} /> : null}
  </div>
}
