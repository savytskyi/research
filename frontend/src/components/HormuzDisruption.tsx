import { CompactSegmented } from './Controls'
import { Chip } from './Chip'
import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { compactNumber, formatDate } from '../../shared/lib/format'
import { geometryPath, loadNgaBasemap, type FeatureCollection } from '../lib/ngaGeo'
import {
  addDays, classifyWarning, COLLECTOR_STALE_DAYS, DAMAGE, DAY, KIND_LABEL, OUTCOME_COLOR, OUTCOME_LABEL, OUTCOME_RANK, transitFreshness, transitSummary, VESSEL_CLASSES, vesselEvents,
  weeklyCounts, type Comparison, type HormuzResponse, type TransitRow, type VesselEvent, type WeekRow
} from '../../shared/lib/hormuz'
import { ErrorState, LoadingState } from './LoadingState'
import { DataFreshness } from './DataFreshness'
import { GulfShippingSummary } from './GulfShipping'

// Hormuz Supply Disruption on Market Pulse: the data-backed parts of the UKMTO Transit Overview and Maritime
// Incidents dashboards. Arithmetic and classes: lib/hormuz.ts;
// data: /api/hormuz (server/hormuz.ts). Full PortWatch and NGA views stay
// on Energy → Shipping and Physical Flows.

const TANKER = '#f5b942'
const MAP = { west: 47.5, east: 60.5, north: 30.6, south: 22.4 }

const signedPct = (value: number | null) => value == null ? '—' : `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(value).toFixed(Math.abs(value) >= 10 ? 0 : 1)}%`
const perDay = (value: number | null) => value == null ? '—' : value.toFixed(value < 10 ? 1 : 0)
const utc = (value: string) => value ? `${value.slice(0, 16).replace('T', ' ')} UTC` : '—'
const daysLabel = (n: number | null) => n == null ? '—' : `${n}d`

function Stat({ label, value, note, tone }: { label: string; value: string; note?: React.ReactNode; tone?: 'negative' | 'positive' }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge/70 px-3 py-2">
      <p className="text-[10px] uppercase tracking-[0.12em] text-muted">{label}</p>
      <p className={`font-mono text-base ${tone === 'negative' ? 'text-negative' : tone === 'positive' ? 'text-positive' : 'text-foreground'}`}>{value}</p>
      {note ? <p className="text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

function CompareStat({ label, c, unit = 'tankers/day', format = perDay }: {
  label: string;
  c: Comparison;
  unit?: string;
  format?: (v: number | null) => string
}) {
  return <Stat
    label={label}
    value={`${format(c.value)} ${unit}`}
    tone={c.pct != null && c.pct <= -25 ? 'negative' : undefined}
    note={c.reference == null ? `no complete ${c.referenceLabel}` : <><b className="font-mono text-subtle">
      {signedPct(c.pct)}
    </b> vs {format(c.reference)} ({c.referenceLabel})</>}
  />
}

// ---------------------------------------------------------------------------------------------------------------
// Transit overview (PortWatch proxy)

function DailyTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: TransitRow }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">
        {formatDate(row.date)}
        {row.provisional ? ' · provisional' : ''}
        {row.revised ? ' · revised' : ''}
        {row.observed ? '' : ' · no PortWatch row (missing, not zero)'}
      </p>
      {row.observed && row.n_total === 0 ? <p className="text-amber">0 vessels of every class: a published zero. PortWatch does not separate no traffic from an AIS gap.</p> : null}
      {VESSEL_CLASSES.map(c => <p key={c.key}><span
        className="mr-1 inline-block h-2 w-2 rounded-sm"
        style={{ background: c.color }}
      />{c.label} <b className="font-mono">
          {row[c.key] ?? '—'}
        </b></p>)}
      <p className="mt-1 border-t border-edge pt-1">All vessels <b className="font-mono">
        {row.n_total ?? '—'}
      </b> · tanker 7d mean <b className="font-mono">
          {perDay(row.n_tanker_7d)}
        </b></p>
    </div>
  )
}

function TrendTooltip({ active, payload, baseline }: { active?: boolean; payload?: Array<{ payload: TransitRow }>; baseline: number | null }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(row.date)}{row.provisional ? ' · provisional' : ''}</p>
      <p>Tanker transits that day <b className="font-mono">{row.n_tanker ?? '—'}</b></p>
      <p>7-day mean <b className="font-mono">{perDay(row.n_tanker_7d)}</b> · 30-day mean <b className="font-mono">{perDay(row.n_tanker_30d)}</b></p>
      {baseline ? <p>vs pre-disruption mean <b className="font-mono">
        {signedPct(row.n_tanker_7d == null ? null : (row.n_tanker_7d / baseline - 1) * 100)}
      </b></p> : null}
    </div>
  )
}

type DailyWindow = '30' | '90'
type TrendRange = '1y' | '2y' | 'all'

function TransitSection({ data, now }: { data: HormuzResponse['transits']; now: number }) {
  const [daily, setDaily] = useState<DailyWindow>('30')
  const [range, setRange] = useState<TrendRange>('2y')
  const summary = useMemo(() => transitSummary(data.rows, data.disruption?.from ?? null), [data])
  const fresh = useMemo(() => transitFreshness(data, now), [data, now])
  if (data.error) return <div className="p-4"><ErrorState message={`PortWatch: ${data.error}`} /></div>
  if (!summary) return <p className="px-4 py-3 text-sm text-muted">No observed PortWatch Hormuz transits. Missing data do not mean zero traffic.</p>
  const last = summary.latest.date
  const provisionalFrom = fresh.provisionalFrom
  const dailyRows = data.rows.filter(r => r.date > addDays(last, -Number(daily)))
  const trendFrom = range === 'all' ? data.firstDate : addDays(last, range === '1y' ? -365 : -730)
  const trendRows = data.rows.filter(r => r.date >= trendFrom)
  const baseline = summary.tankerBaseline.reference
  const disruption = data.disruption
  return (
    <div className="space-y-3 px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-foreground">Strait of Hormuz transits</h3>
        <DataFreshness sources={['portwatch']} />
        <Chip
          label="PortWatch proxy · not UKMTO"
          tone="proxy"
          title="IMF PortWatch AIS-derived daily transit estimates for the Strait of Hormuz chokepoint. UKMTO counts its own reported transits; the two are not interchangeable."
        />
        <Chip
          label={`Latest observation ${formatDate(data.lastDate)} · ${daysLabel(fresh.observationAgeDays)} old`}
          tone={fresh.state === 'current' ? 'outline' : 'outline-warning'}
          title={`PortWatch source edit ${utc(data.sourceUpdatedAt)}. Publication lag at collection: ${daysLabel(fresh.sourceLagDays)} between the newest published day and our fetch.`}
        />
        <Chip label={`Fetched ${utc(data.lastSuccessAt)}`} tone={fresh.state === 'collector_stale' ? 'outline-warning' : 'outline'}
          title="Latest successful PortWatch collection. PortWatch publishes weekly (Tuesday, data through the previous weekend)." />
        {fresh.state === 'collector_stale' ? <Chip
          label={`Collector stale · ${daysLabel(fresh.collectorAgeDays)} since fetch`}
          tone="outline-warning"
          title={`No successful collection within ${COLLECTOR_STALE_DAYS} days: newer PortWatch days may exist upstream. Historical values are kept as published.`}
        /> : null}
        {fresh.state === 'source_lag' ? <Chip
          label={`PortWatch publication lag · ${daysLabel(fresh.observationAgeDays)}`}
          tone="outline-warning"
          title={`Recent collection succeeded, but PortWatch's newest day is older than ${data.freshnessDays} days. Missing days are not filled or treated as zero.`}
        /> : null}
        <Chip tone="outline"
          label={`Last ${data.provisionalDays} days provisional${fresh.revisedDays ? ` · ${fresh.revisedDays} revised` : ''}`}
          title={`Days from ${formatDate(provisionalFrom)} can still be restated as PortWatch revises AIS draught imputation. Revised = a day PortWatch has restated since we first collected it (last 90 days). Provisional days are shown as published, never interpolated.`}
        />
        <Chip
          label="Tanker = vessel class, not crude"
          tone="outline-warning"
          title="PortWatch's tanker class mixes crude, product, chemical and gas carriers. Crude tankers are not separated, and no direction is published."
        />
        <Chip
          label="AIS-visible only · dark transits not observed"
          tone="outline-warning"
          title="Tankers crossing with AIS switched off are not counted. Low visible activity is not an equivalent percentage reduction in physical oil flows and is not a confirmed closure."
        />
      </div>
      {disruption ? <p className="text-[11px] text-muted">PortWatch event <b className="text-subtle">
        {disruption.name}
      </b>: “{disruption.description.trim()}” Baseline = mean of the 365 days before {formatDate(disruption.from)} ({formatDate(summary.baseline?.from ?? '')} – {formatDate(summary.baseline?.to ?? '')}).</p> : null}
      <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
        <CompareStat label="AIS-visible tankers · 7-day mean" c={summary.tanker7d} />
        <CompareStat label="AIS-visible tankers · 30-day mean" c={summary.tanker30d} />
        <CompareStat label="AIS-visible · 7-day vs pre-disruption" c={summary.tankerBaseline} />
        <CompareStat label="AIS-visible · 7-day vs year ago" c={summary.tankerYoy} />
        <CompareStat label="All vessels · 7-day" c={summary.total7d} unit="vessels/day" />
        <CompareStat label="Tanker capacity · 7-day" c={summary.capacityBaseline} unit="t/day" format={v => v == null ? '—' : compactNumber(v)} />
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        <div className="min-w-0">
          <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
            <p className="text-[11px] font-semibold text-subtle">Daily transits by vessel class · last {daily} days to {formatDate(last)}</p>
            <CompactSegmented variant="outline" label="Daily window" value={daily} onChange={setDaily} options={[['30', '30D'], ['90', '90D']]} />
          </div>
          <div className="h-56">
            <RowsChart
              rows={dailyRows}
              height={'100%'}
              x={{ kind: 'category', value: 'date', tick: d => d.slice(5) }}
              legend={true}
              shading={[
                ...(provisionalFrom <= last
                  ? [
                      {
                        from: dailyRows.find(r => r.date >= provisionalFrom)?.date,
                        to: last,
                        fill: 'rgb(var(--color-muted))',
                        opacity: 0.07,
                      },
                    ]
                  : []),
              ]}
              series={[
                ...VESSEL_CLASSES.map(c => ({
                  id: String(c.key),
                  value: c.key,
                  label: c.label,
                  kind: 'bar' as const,
                  color: c.color,
                  stack: String('v'),
                })),
                {
                  id: 'n_tanker_7d',
                  value: 'n_tanker_7d',
                  label: 'Tanker 7-day mean',
                  color: '#fde68a',
                  width: 1.5,
                  dash: parseChartDash('3 2'),
                },
              ]}
              tooltip={(row, _label, entries) => <DailyTooltip active payload={rowTooltipEntries(row, entries)} />}
            />
          </div>
        </div>
        <div className="min-w-0">
          <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
            <p className="text-[11px] font-semibold text-subtle">Tanker transits · 7- and 30-day means vs pre-disruption baseline</p>
            <CompactSegmented variant="outline"
              label="Trend range"
              value={range}
              onChange={setRange}
              options={[
                [
                  '1y',
                  '1Y'
                ],
                [
                  '2y',
                  '2Y'
                ],
                [
                  'all',
                  `Since ${data.firstDate.slice(
                    0,
                    4
                  )}`
                ]
              ]}
            />
          </div>
          <div className="h-56">
            <RowsChart
              rows={trendRows}
              height={'100%'}
              x={{ kind: 'category', value: 'date', tick: d => `${d.slice(5, 7)}/${d.slice(2, 4)}` }}
              legend={true}
              references={[
                ...(baseline
                  ? [
                      {
                        value: baseline,
                        color: 'rgb(var(--color-muted))',
                        dash: parseChartDash('4 3'),
                        label: `pre-disruption ${baseline.toFixed(1)}/day`,
                      },
                    ]
                  : []),
              ]}
              shading={[
                ...(disruption && disruption.from >= trendFrom
                  ? [{ from: disruption.from, to: last, fill: '#f87171', opacity: 0.06, label: disruption.name }]
                  : []),
              ]}
              series={[
                { id: 'n_tanker_30d', value: 'n_tanker_30d', label: '30-day mean', color: '#4cc9f0', width: 1.5 },
                { id: 'n_tanker_7d', value: 'n_tanker_7d', label: '7-day mean', color: TANKER, width: 1.75 },
              ]}
              tooltip={(row, _label, entries) => (
                <TrendTooltip baseline={baseline} active payload={rowTooltipEntries(row, entries)} />
              )}
            />
          </div>
        </div>
      </div>
      <p className="text-[11px] leading-4 text-muted">
        Last 90 days: {fresh.missingDays.length ? <b className="text-amber">{fresh.missingDays.length} day(s) with no PortWatch row ({fresh.missingDays.slice(-3).join(', ')}), shown as gaps, not zero</b> : 'no missing days'}
        {' · '}{fresh.allZeroDays.length ? <b className="text-subtle">{fresh.allZeroDays.length} day(s) published as 0 vessels of every class ({fresh.allZeroDays.slice(-3).join(', ')})</b> : 'no all-class zero days'}.
        {' '}A published zero counts in the means; PortWatch does not say whether it is no traffic or a local AIS gap.
      </p>
      <p className="text-[11px] leading-4 text-muted">Means are PortWatch-derived columns, blank unless all 7 or 30 days were observed; the shaded tail is provisional.
        Tanker capacity is PortWatch's modelled transit tonnage from AIS draught and deadweight. It is not cargo, not
        crude-only, and is not converted to barrels. Adjacent chokepoints can count the same voyage. AIS gaps,
        spoofing and dark transits are not corrected, so a near-zero count shows an observed AIS collapse, not a
        verified count of every transit, and its % of normal is not an equivalent reduction in physical oil flows.</p>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------------------------
// Maritime incidents (NGA)

function IncidentMap({ events, warnings }: { events: VesselEvent[]; warnings: HormuzResponse['incidents']['warnings'] }) {
  const [land, setLand] = useState<FeatureCollection | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    loadNgaBasemap().then(v => {
      if (active) setLand(v)
    }).catch(e => {
      if (active) setError(e instanceof Error ? e.message : 'Basemap unavailable')
    })
    return () => {
      active = false
    }
  }, [])
  const paths = useMemo(() => land?.features.map(f => geometryPath(f.geometry)) ?? [], [land])
  const hazards = warnings.filter(w => w.coordinates.length && ['security_warning', 'hazard'].includes(classifyWarning(w)))
  const width = MAP.east - MAP.west, height = MAP.north - MAP.south
  const r = width * 0.008
  return (
    <div className="min-w-0">
      <svg
        viewBox={`${MAP.west} ${-MAP.north} ${width} ${height}`}
        role="img"
        aria-label="Map of NGA-notified vessel incidents in the Persian Gulf, Strait of Hormuz and Gulf of Oman"
        className="h-72 w-full rounded border border-edge bg-ink"
        preserveAspectRatio="xMidYMid meet"
      >
        {paths.map((d, i) => <path key={i} d={d} fill="rgb(var(--color-hover))" stroke="rgb(var(--color-line))" strokeWidth={0.4} vectorEffect="non-scaling-stroke" fillRule="evenodd" />)}
        {hazards.map(w => <rect key={w.record_id} x={w.coordinates[0][0] - r * 0.6} y={-w.coordinates[0][1] - r * 0.6} width={r * 1.2} height={r * 1.2}
          fill="none" stroke={classifyWarning(w) === 'security_warning' ? '#e879f9' : '#8b98a8'} strokeWidth={1} vectorEffect="non-scaling-stroke">
          <title>{w.warning_identifier} · {KIND_LABEL[classifyWarning(w)]} · {w.published_at.slice(0, 10)}</title></rect>)}
        {events.filter(e => e.positions.length > 1).map(e => <polyline key={`${e.id}-track`} points={e.positions.map(([x, y]) => `${x},${-y}`).join(' ')}
          fill="none" stroke={OUTCOME_COLOR[e.outcome]} strokeOpacity={0.5} strokeDasharray="3 2" strokeWidth={1} vectorEffect="non-scaling-stroke" />)}
        {events.filter(e => e.position).map(e => <circle
          key={e.id}
          cx={e.position![0]}
          cy={-e.position![1]}
          r={r}
          fill={e.security ? OUTCOME_COLOR[e.outcome] : 'none'}
          stroke={OUTCOME_COLOR[e.outcome]}
          strokeWidth={1.5}
          vectorEffect="non-scaling-stroke"
          fillOpacity={e.active ? 1 : 0.75}
        >
          <title>{e.vessel ?? 'Unnamed vessel'} · {e.firstNotice.slice(
            0,
            10
          )} · {e.security ? 'security incident' : 'casualty, cause not stated'} · {OUTCOME_LABEL[e.outcome]}</title>
        </circle>)}
      </svg>
      <p className="mt-1 text-[10px] leading-4 text-muted">
        Filled: stated security incident · hollow: casualty with no stated cause · colour: worst stated outcome ·
        dashed: later NGA positions (drift, wreck) · squares: mine/GNSS/hazardous-operations (violet) and other hazard
        (grey) warnings. First NGA position; not for navigation. {error ? <span className="text-amber">{error}.</span> : null} <a
          className="text-accent-text"
          href="https://www.naturalearthdata.com/about/terms-of-use/"
          target="_blank"
          rel="noreferrer"
        >Natural Earth</a> land.
      </p>
    </div>
  )
}

function WeekTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: WeekRow }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">Week of {formatDate(row.week)}{row.retained ? ' · before collection' : ''}</p>
      <p>Security incident, damage stated <b className="font-mono">{row.securityDamage}</b></p>
      <p>Security incident, damage not stated <b className="font-mono">{row.securityOther}</b></p>
      <p>Casualty, cause not stated <b className="font-mono">{row.casualty}</b></p>
      <p>Mine / GNSS / hazardous-ops warnings <b className="font-mono">{row.warnings}</b></p>
    </div>
  )
}

function IncidentSection({ data, now }: { data: HormuzResponse['incidents']; now: number }) {
  const events = useMemo(() => vesselEvents(data.warnings), [data])
  const end = new Date(now).toISOString().slice(0, 10)
  const weeks = useMemo(() => weeklyCounts(events, data.warnings, end, 13, data.collectedFrom), [events, data, end])
  if (data.error) return <div className="p-4"><ErrorState message={`NGA: ${data.error}`} /></div>
  const windowStart = weeks[0]?.week ?? end
  const inWindow = events.filter(e => e.firstNotice.slice(0, 10) >= windowStart)
  const security = inWindow.filter(e => e.security)
  const last30 = events.filter(e => e.security && Date.parse(e.firstNotice) >= now - 30 * DAY)
  const prior30 = events.filter(e => e.security && Date.parse(e.firstNotice) < now - 30 * DAY && Date.parse(e.firstNotice) >= now - 60 * DAY)
  const collected = data.collectedFrom?.slice(0, 10) ?? null
  const retainedWeek = weeks.filter(w => w.retained).at(-1)?.week
  const outcomeCounts = OUTCOME_RANK.map(o => ({ outcome: o, count: security.filter(e => e.outcome === o).length })).filter(o => o.count)
  const max = Math.max(1, ...outcomeCounts.map(o => o.count))
  return (
    <div className="space-y-3 border-t border-edge px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-foreground">Maritime incidents · Persian Gulf, Hormuz, Gulf of Oman</h3>
        <DataFreshness sources={[
          'nga',
          'official_notices'
        ]} />
        <Chip
          label="NGA navigational warnings · not UKMTO"
          tone="proxy"
          title="Official NGA HYDROPAC warnings whose own area heading is one of the three areas. Classes come from the warning wording; NGA does not attribute, rate threat level or verify cause."
        />
        <Chip label={`NGA poll ${data.pollStatus}${data.checkedAt ? ` · ${utc(data.checkedAt)}` : ''}`} tone={data.pollStatus === 'ok' ? 'outline' : 'outline-warning'}
          title="Latest collector attempt. A failed poll keeps the last committed warnings; new notices since then are missing." />
        <Chip label={`Last successful fetch ${utc(data.lastSuccessAt)}`} tone={data.stale ? 'outline-warning' : 'outline'} />
        {data.stale ? <Chip
          label="Stale · last good warnings shown"
          tone="outline-warning"
          title={`${data.failure ? `${data.failure.message}${data.failure.http_status ? ` (HTTP ${data.failure.http_status})` : ''}${data.failure.retry_after ? `, Retry-After ${data.failure.retry_after}` : ''} at ${utc(data.failure.at)}. ` : ''}${data.failingSince ? `Failing since ${utc(data.failingSince)}. ` : ''}Warnings issued after the last successful fetch are missing; none are inferred.`}
        /> : null}
        <Chip tone="outline" label={`Latest notice ${data.latestPublication.slice(0, 10) || '—'}`} />
      </div>
      {data.stale && data.failure ? <p className="text-[11px] text-amber">
        NGA unavailable: {data.failure.message}{data.failure.http_status ? ` (HTTP ${data.failure.http_status})` : ''} at {utc(data.failure.at)}. Showing the last good snapshot from {utc(data.lastSuccessAt)}; counts below exclude anything NGA issued since.
      </p> : null}
      <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
        <Stat
          label="Security incidents · 30 days"
          value={String(last30.length)}
          note={`${prior30.length} in the preceding 30 days`}
          tone={last30.length > prior30.length ? 'negative' : undefined}
        />
        <Stat
          label={`Security incidents · ${weeks.length} weeks`}
          value={String(security.length)}
          note={`vessels with a stated security incident since ${formatDate(windowStart)}`}
        />
        <Stat
          label="Damage or loss stated"
          value={String(security.filter(e => DAMAGE.has(e.outcome)).length)}
          note="sank, on fire, disabled/adrift or abandoned"
        />
        <Stat label="Sank" value={String(inWindow.filter(e => e.outcome === 'sank').length)} note={`incl. casualties without stated cause`} />
        <Stat label="Casualty, cause not stated" value={String(inWindow.filter(e => !e.security).length)} note="fire, sinking or drift; no security wording" />
        <Stat label="Active vessel warnings" value={String(events.filter(e => e.active).length)} note="NGA notices for these vessels still in force" />
      </div>
      <div className="grid gap-4 xl:grid-cols-5">
        <div className="xl:col-span-2">
          <IncidentMap
            events={inWindow}
            warnings={data.warnings.filter(w => w.published_at.slice(
              0,
              10
            ) >= windowStart && w.status !== 'cancelled')}
          />
        </div>
        <div className="min-w-0 space-y-3 xl:col-span-3">
          <div>
            <p className="mb-1 text-[11px] font-semibold text-subtle">Vessel events per week by first NGA notice</p>
            <div className="h-44">
              <RowsChart
                rows={weeks}
                height={'100%'}
                x={{ kind: 'category', value: 'week', tick: d => d.slice(5) }}
                legend={true}
                shading={[
                  ...(retainedWeek
                    ? [
                        {
                          from: weeks[0].week,
                          to: retainedWeek,
                          fill: 'rgb(var(--color-muted))',
                          opacity: 0.08,
                          label: 'before collection: may undercount',
                        },
                      ]
                    : []),
                ]}
                series={[
                  {
                    id: 'securityDamage',
                    value: 'securityDamage',
                    label: 'Security · damage stated',
                    kind: 'bar' as const,
                    color: OUTCOME_COLOR.fire,
                    stack: String('e'),
                  },
                  {
                    id: 'securityOther',
                    value: 'securityOther',
                    label: 'Security · damage not stated',
                    kind: 'bar' as const,
                    color: OUTCOME_COLOR.anchored,
                    stack: String('e'),
                  },
                  {
                    id: 'casualty',
                    value: 'casualty',
                    label: 'Casualty · no cause stated',
                    kind: 'bar' as const,
                    color: '#475569',
                    stack: String('e'),
                  },
                  {
                    id: 'warnings',
                    value: 'warnings',
                    label: 'Mine/GNSS/hazardous-ops warnings',
                    kind: 'bar' as const,
                    color: '#e879f9',
                    opacity: 0.6,
                  },
                ]}
                tooltip={(row, _label, entries) => <WeekTooltip active payload={rowTooltipEntries(row, entries)} />}
              />
            </div>
          </div>
          <div>
            <p className="mb-1 text-[11px] font-semibold text-subtle">Worst stated outcome · vessels with a security incident, {weeks.length} weeks</p>
            {outcomeCounts.length ? <ul className="space-y-1">{outcomeCounts.map(o => (
              <li key={o.outcome} className="flex items-center gap-2 text-[11px]">
                <span className="w-44 shrink-0 text-subtle">{OUTCOME_LABEL[o.outcome]}</span>
                <span className="h-2.5 rounded-sm" style={{ width: `${(o.count / max) * 60}%`, background: OUTCOME_COLOR[o.outcome] }} />
                <span className="font-mono text-foreground">{o.count}</span>
              </li>))}</ul> : <p className="text-[11px] text-muted">
              {inWindow.length ? 'No stated security incidents in the window.' : 'No vessel events in the window.'}
            </p>}
          </div>
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[640px] text-left text-[11px]">
          <thead className="text-muted"><tr className="border-b border-edge">
            <th className="py-1 pr-3 font-normal">First notice</th>
            <th className="pr-3 font-normal">Vessel</th>
            <th className="pr-3 font-normal">Area</th>
            <th className="pr-3 font-normal">Class</th>
            <th className="pr-3 font-normal">Worst stated outcome</th>
            <th className="pr-3 font-normal">NGA notices</th>
            <th className="font-normal">Status</th>
          </tr></thead>
          <tbody>{inWindow.slice(0, 12).map(e => (
            <tr key={e.id} className="border-b border-edge/40 align-top">
              <td className="py-1 pr-3 font-mono">
                {e.firstNotice.slice(
                  0,
                  10
                )}
                {e.statedDate && e.statedDate < e.firstNotice.slice(
                  0,
                  10
                ) ? <span className="block text-muted">stated {e.statedDate}</span> : null}
              </td>
              <td className="pr-3 text-foreground">{e.vessel ?? <span className="text-muted">unnamed</span>}</td>
              <td className="pr-3">{e.area}</td>
              <td className="pr-3">{e.security ? 'Security incident' : <span className="text-muted">Casualty, cause not stated</span>}</td>
              <td className="pr-3">
                <span
                  className="mr-1 inline-block h-2 w-2 rounded-full"
                  style={{ background: OUTCOME_COLOR[e.outcome] }}
                />
                {OUTCOME_LABEL[e.outcome]}
                {e.spill ? ' · oil spill stated' : ''}
              </td>
              <td
                className="pr-3 font-mono"
                title={e.notices.map(n => `${n.warning_identifier}: ${n.text.replace(
                  /\s+/g,
                  ' '
                )}`).join('\n\n')}
              >
                {e.notices.map(n => n.warning_identifier.replace(
                  'HYDROPAC ',
                  ''
                )).join(', ')}
              </td>
              <td className={e.active ? 'text-amber' : 'text-muted'}>{e.active ? 'active' : 'cancelled'}</td>
            </tr>))}</tbody>
        </table>
      </div>
      <p className="text-[11px] leading-4 text-muted">
        One event per named vessel across all its notices (no IMO in NGA text). <b className="text-subtle">Security incident</b> means the warning says the vessel suffered a security incident, was attacked, struck, boarded or seized; NGA does not
          state the weapon, attacker or verification, so no incident type or threat level is shown. Navigation
          warnings (mines, GNSS interference, hazardous operations, debris) are counted separately and are not attacks. Retained ledger from {collected ? formatDate(collected) : '—'}; earlier weeks come from NGA's cancelled-warning list, whose retention is not documented. NGA's own ASAM incident
          archive stopped in June 2024. Tanker status and cargo are not established from vessel names.
      </p>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------------------------
// Coverage of the UKMTO dashboard panels

const COVERAGE: Array<{ panel: string; status: 'shown' | 'proxy' | 'missing'; source: string; gap: string }> = [
  { panel: 'Transits · 7-day trend', status: 'proxy', source: 'PortWatch chokepoint6 n_* daily, 2019→', gap: 'UKMTO-reported transit counts (403)' },
  { panel: 'Transits · 30-day trend', status: 'proxy', source: 'PortWatch n_tanker_30d', gap: 'UKMTO-reported transit counts' },
  { panel: 'Comparison with preceding period', status: 'proxy', source: 'PortWatch 7d/30d, pre-disruption year, YoY', gap: '—' },
  { panel: 'Vessel-type breakdown', status: 'proxy', source: 'PortWatch tanker/container/dry bulk/general cargo/ro-ro', gap: 'LNG/LPG, other classes' },
  {
    panel: 'Tanker classification (crude/product/size)',
    status: 'missing',
    source: 'PortWatch tanker = all liquid carriers',
    gap: 'Per-vessel type + AIS in a Hormuz geofence'
  },
  { panel: 'Inbound / outbound', status: 'missing', source: 'none: PortWatch publishes no direction', gap: 'Per-vessel AIS tracks across a gate line' },
  { panel: 'Flag state / beneficial owner', status: 'missing', source: 'none', gap: 'Vessel registry (IMO, flag, owner) per transit' },
  { panel: 'Incident map', status: 'shown', source: 'NGA HYDROPAC positions', gap: 'Events NGA does not broadcast' },
  { panel: 'Recent / cumulative counts', status: 'shown', source: 'NGA vessel events', gap: 'Retention before first collection' },
  { panel: 'Monthly incident trend', status: 'proxy', source: 'NGA, weekly, 13 weeks', gap: 'Complete history before collection; UKMTO archive' },
  {
    panel: 'Incident type (missile, drone, mine, boarding)',
    status: 'missing',
    source: 'NGA says only "security incident"',
    gap: 'UKMTO/JMIC incident type field'
  },
  { panel: 'Threat severity / level', status: 'missing', source: 'none', gap: 'JMIC threat level' },
  { panel: 'Recent event records', status: 'shown', source: 'NGA notices, original wording', gap: '—' },
  { panel: 'Incident outcomes', status: 'shown', source: 'NGA wording: sank/fire/adrift/abandoned/anchored', gap: 'Casualties, cargo lost' },
  { panel: 'Confirmed vs unverified reports', status: 'missing', source: 'NGA only (official notices)', gap: 'UKMTO "reported" vs "confirmed" status' }
]
const STATUS_STYLE = { shown: 'text-positive', proxy: 'text-violet-300', missing: 'text-negative' } as const
const STATUS_LABEL = { shown: 'Shown', proxy: 'Proxy', missing: 'Not supported' } as const

function Coverage({ gated }: { gated: HormuzResponse['gated'] }) {
  return (
    <details className="border-t border-edge px-4 py-2.5 text-[11px] text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">UKMTO coverage, sources and reliability</summary>
      <div className="mt-2 space-y-2">
        <div className="overflow-x-auto"><table className="w-full min-w-[560px] text-left">
          <thead>
            <tr className="border-b border-edge">
              <th className="py-1 pr-3 font-normal">UKMTO panel</th>
              <th className="pr-3 font-normal">Here</th>
              <th className="pr-3 font-normal">Series</th>
              <th className="font-normal">Not available here</th>
            </tr>
          </thead>
          <tbody>{COVERAGE.map(c => <tr key={c.panel} className="border-b border-edge/40">
            <td className="py-1 pr-3 text-subtle">
              {c.panel}
            </td>
            <td className={`pr-3 font-semibold ${STATUS_STYLE[c.status]}`}>
              {STATUS_LABEL[c.status]}
            </td>
            <td className="pr-3">
              {c.source}
            </td>
            <td>
              {c.gap}
            </td>
          </tr>)}</tbody>
        </table></div>
        <p><b className="text-subtle">Access-gated publishers:</b> {gated.map(g => `${g.label} ${g.status.replaceAll(
          '_',
          ' '
        )}${g.lastSuccess ? `, last success ${g.lastSuccess.slice(
          0,
          10
        )}` : ', never collected'}`).join(' · ')}. Robots checks return HTTP 403 and no bypass is attempted, so no UKMTO or JMIC record appears here.</p>
        <p><b className="text-subtle">Reliability:</b> PortWatch is a modelled AIS estimate (IMF, personal non-commercial use), published roughly weekly with recent days
          revised. NGA warnings are official broadcasts relayed from NAVAREA IX coordinators: authoritative for what
          was broadcast, silent on cause and attribution, and not every incident is broadcast. Neither source measures
          lost barrels, and none are estimated here.</p>
        <p>Full views: <Link
          className="text-accent-text"
          to="/energy/shipping"
        >Energy → Shipping (PortWatch)</Link> · <Link
          className="text-accent-text"
          to="/physical"
        >Physical Flows (NGA warnings and security archive)</Link></p>
      </div>
    </details>
  )
}

/** Loads eagerly so the closed summary can show the headline; charts and the basemap render only when opened. */
export function HormuzDisruptionPanel() {
  const result = useApi(signal => api.hormuz(signal), [])
  const [open, setOpen] = useState(false)
  const now = Date.now()
  const headline = useMemo(() => {
    if (!result.data) return null
    const s = transitSummary(result.data.transits.rows, result.data.transits.disruption?.from ?? null)
    const recent = vesselEvents(result.data.incidents.warnings).filter(e => e.security && Date.parse(e.firstNotice) >= now - 30 * DAY).length
    const transitState = transitFreshness(result.data.transits, now).state
    const flags = [transitState === 'collector_stale' ? 'PortWatch collector stale' : transitState === 'source_lag' ? 'PortWatch publication lag' : '',
      result.data.incidents.stale ? 'NGA stale' : ''].filter(Boolean)
    return `${s ? `tankers ${perDay(s.tanker7d.value)}/day 7d (${signedPct(s.tankerBaseline.pct)} vs pre-disruption, to ${s.latest.date.slice(5)})` : 'no transit data'} · ${recent} vessel security incidents in 30 days${flags.length ? ` · ${flags.join(' · ')}` : ''}`
  }, [result.data, now])
  return (
    <details id="hormuz" className="group min-w-0 rounded-xl border border-edge bg-panel" onToggle={e => setOpen((e.currentTarget as HTMLDetailsElement).open)}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>Hormuz Supply Disruption</h2>
        <span className="text-[11px] text-muted">{headline ?? (result.error ? 'unavailable' : 'PortWatch transits · NGA incidents')}</span>
      </summary>
      {open ? <div className="border-t border-edge">
        {result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Loading PortWatch Hormuz transits and NGA warnings…" />
          : <>
            <TransitSection data={result.data.transits} now={now} />
            <GulfShippingSummary />
            <IncidentSection data={result.data.incidents} now={now} />
            <Coverage gated={result.data.gated} />
          </>}
      </div> : null}
    </details>
  )
}
