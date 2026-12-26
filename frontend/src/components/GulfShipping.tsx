import { Chip } from './Chip'
import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { compactNumber, formatDate } from '../../shared/lib/format'
import {
  addDays, collectionIssue, flagFor, GAP_SUFFIX, GROUP, HORMUZ, incrementalRows, isTonnes, normalizedRows, reading, splitAtGap, type BaselineId, type EntityReading, type GulfShippingResponse,
  type ShippingEntity, type ShippingMetric
} from '../../shared/lib/gulfShipping'
import { ErrorState, LoadingState } from './LoadingState'

// Shared pieces of the Hormuz & Gulf Oil Flows page (pages/GulfFlowsPage.tsx) and its compact Market Pulse summary.
// Arithmetic: lib/gulfShipping.ts; data: /api/hormuz/shipping (server/gulfShipping.ts).

export const GULF_FLOWS_PATH = '/gulf-flows'
const COLORS: Record<string, string> = {
  chokepoint6: '#f5b942', chokepoint4: '#4cc9f0', chokepoint1: '#a78bfa',
  gulf_export: '#f5b942', saudi_red_sea: '#4cc9f0', uae_fujairah: '#5eead4', gulf_plus_yanbu: '#f8fafc',
  'gulf_export:SAU': '#fb923c', 'gulf_export:IRQ': '#f87171', 'gulf_export:KWT': '#e879f9', 'gulf_export:ARE': '#a3e635', 'gulf_export:IRN': '#94a3b8'
}
export const color = (id: string) => COLORS[id] ?? '#cbd5e1'

export const utc = (value: string) => value ? `${value.slice(0, 16).replace('T', ' ')} UTC` : '—'
export const pctText = (v: number | null | undefined) => v == null ? '—' : `${v.toFixed(v < 10 ? 1 : 0)}%`
const signed = (v: number, text: string) => `${v > 0 ? '+' : v < 0 ? '−' : '±'}${text}`
const signedPp = (v: number | null) => v == null ? '—' : signed(v, `${Math.abs(v).toFixed(Math.abs(v) < 10 ? 1 : 0)} pp`)
export const metricValue = (v: number | null | undefined, metric: ShippingMetric) => v == null ? '—'
  : isTonnes(metric) ? `${compactNumber(v)} t` : v.toFixed(v < 10 ? 1 : 0)
export const signedValue = (v: number | null | undefined, metric: ShippingMetric) => v == null ? '—'
  : signed(v, isTonnes(metric) ? `${compactNumber(Math.abs(v))} t` : Math.abs(v).toFixed(Math.abs(v) < 10 ? 1 : 0))
const pctTone = (r: EntityReading | null) => !r || r.pct == null || r.thin ? 'text-subtle' : r.pct < 50 ? 'text-negative' : r.pct < 85 ? 'text-amber' : 'text-foreground'
export const shortRange = (from: string, to: string) => `${from.slice(2, 7).replace('-', '/')}–${to.slice(2, 7).replace('-', '/')}`

/** Flags on one entity: thin baseline, missing days in the last 30, silent across all vessel classes, AIS-gap flag (server). */
export function EntityFlags({ entity, r, data }: { entity: ShippingEntity; r: EntityReading | null; data: GulfShippingResponse }) {
  const gap = flagFor(data.flags, entity.id, r?.date)
  return <>
    {r?.thin ? <span
      className="ml-1 text-[10px] text-amber"
      title="Baseline under 1 vessel/day (or 1,000 t/day): single vessels swing the percentage."
    >thin</span> : null}
    {entity.coverage.missing30 ? <span
      className="ml-1 text-[10px] text-amber"
      title="Days in the last 30 with no complete PortWatch observation. Shown as gaps, never as zero."
    >{entity.coverage.missing30}d missing</span> : null}
    {entity.coverage.silentSince ? <span
      className="ml-1 text-[10px] text-amber"
      title={`All vessel classes (not only tankers) near zero since about ${entity.coverage.silentSince}. PortWatch alone cannot tell a closure from an AIS coverage gap.`}
    >silent</span> : null}
    {gap ? <span
      className="ml-1 text-[10px] font-semibold text-negative"
      title={gap.detail}
    >
      {gap.kind === 'ais_undercoverage_suspected' ? 'AIS undercoverage suspected · not a flow %' : gap.inherited ? 'incl. Yanbu AIS gap · may be understated' : 'AIS gap suspected'}
    </span> : null}
  </>
}

/**
 * Hormuz caveat for every place that shows the Hormuz tanker headline: PortWatch counts AIS-visible transits only.
 * The server flag (ais_undercoverage_suspected) adds the current reading; the warning itself is unconditional.
 */
export function HormuzAisWarning({ data }: { data: GulfShippingResponse }) {
  const flag = flagFor(data.flags, HORMUZ, undefined, 'ais_undercoverage_suspected')
  return (
    <p className="rounded border border-amber/40 bg-amber/5 px-2 py-1 text-[11px] leading-4 text-amber" title={flag?.detail}>
      <b>Hormuz: AIS-visible tanker transits only.</b> Dark transits (AIS switched off) are not observed, so low visible activity is not an equivalent % reduction in physical oil flows.
      {flag ? <> AIS undercoverage suspected; not a confirmed closure, and no corrected volume is estimated.</> : null}
    </p>
  )
}

/** Freshness of both PortWatch datasets, fetch time, provisional window, and the units caveat. */
export function FreshnessChips({ data, now }: { data: GulfShippingResponse; now: number }) {
  const choke = data.datasets.chokepoints.lastDate, ports = data.datasets.ports.lastDate
  const ageDays = (date: string) => date ? Math.floor((now - Date.parse(`${date}T00:00:00Z`)) / 86_400_000) : null
  const stale = (date: string) => (ageDays(date) ?? Infinity) > data.freshnessDays
  const failing = (['chokepoints', 'ports'] as const).map(d => [d, collectionIssue(data.datasets[d])] as const).filter(([, issue]) => issue)
  return <>
    <Chip
      label={`Chokepoints through ${formatDate(choke)} · ports ${formatDate(ports)}`}
      tone={stale(choke) || stale(ports) || failing.length ? 'outline-warning' : 'outline'}
      title={`Observation age: chokepoints ${ageDays(choke)}d, ports ${ageDays(ports)}d (stale after ${data.freshnessDays}d). PortWatch source edits ${utc(data.datasets.chokepoints.sourceUpdatedAt)} / ${utc(data.datasets.ports.sourceUpdatedAt)}.`}
    />
    <Chip tone="outline"
      label={`Fetched: chokepoints ${utc(data.datasets.chokepoints.lastSuccessAt)} · ports ${utc(data.datasets.ports.lastSuccessAt)}`}
      title="Latest successful PortWatch collection per dataset; PortWatch publishes weekly."
    />
    {failing.map(([d, issue]) => <Chip
      key={d}
      label={`${d === 'ports' ? 'Port and terminal' : 'Chokepoint'} data stale: collection failing`}
      tone="outline-warning"
      title={`${d}: ${issue}`}
    />)}
    <Chip tone="outline" label={`* = last ${data.provisionalDays} days provisional`} />
    <Chip
      label="Vessel counts & modelled t · not barrels, not exports"
      tone="outline-warning"
      title="PortWatch counts AIS transits and port calls by vessel class. Tanker = crude, product, chemical and gas carriers together. Loading/import tonnes are PortWatch's modelled payload change from AIS draught: an activity index, not cargo volume, customs exports or crude."
    />
  </>
}

type Row = Record<string, number | string | boolean | null>
function ChartTooltip({ active, payload, label, names, colors, format, note }: {
  active?: boolean; payload?: Array<{ dataKey: string; value: number | null; payload: Row }>; label?: string; names: Map<string, string>
  colors: Map<string, string>; format: (v: number | null) => string; note: string
}) {
  if (!active || !payload?.length) return null
  // The joining point before a gap carries both the solid and the dashed key: list it once.
  payload = payload.filter(p => !(p.dataKey.endsWith(GAP_SUFFIX) && payload!.some(q => q.dataKey === p.dataKey.slice(
    0,
    -GAP_SUFFIX.length
  ) && q.value != null)))
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(String(label))}{payload[0].payload.provisional ? ' · provisional' : ''}</p>
      {payload.map(p => <p key={p.dataKey}><span
        className="mr-1 inline-block h-2 w-2 rounded-sm"
        style={{ background: colors.get(p.dataKey) ?? color(p.dataKey) }}
      />{names.get(p.dataKey) ?? p.dataKey} <b className="font-mono">
          {p.value == null ? 'no data' : format(p.value)}
        </b></p>)}
      <p className="mt-1 text-muted">{note}</p>
    </div>
  )
}

/**
 * 7-day means of several entities on one chart, either as % of the chosen baseline (`pct`) or as the difference from
 * it (`incremental`, in the metric's unit). Gaps stay gaps: connectNulls is off.
 */
export function FlowChart({ entities, metric, baseline, from, data, mode = 'pct', height = 'h-56', series }: {
  entities: ShippingEntity[]; metric: ShippingMetric; baseline: BaselineId; from: string; data: GulfShippingResponse
  mode?: 'pct' | 'incremental'; height?: string
  /** Optional precomputed rows (e.g. one entity, several metrics); `entities` then only names the lines. */
  series?: { rows: Row[]; lines: Array<{ key: string; name: string; color: string }> }
}) {
  // Only the Yanbu gap is dashed; the Hormuz undercoverage flag qualifies the reading in text (HormuzAisWarning).
  const lines = useMemo(() => {
    const gapSince = (id: string) => flagFor(data.flags, id, undefined, 'ais_gap_suspected')?.since ?? null
    return series?.lines.map(l => ({ ...l, since: gapSince(entities[0]?.id ?? '') }))
      ?? entities.map(e => ({ key: e.id, name: e.label, color: color(e.id), since: gapSince(e.id) }))
  }, [series, entities, data.flags])
  // Flagged stretches (suspected AIS gap) are drawn dashed: the same published values under a second key.
  const rows = useMemo(() => {
    let out = series?.rows ?? (mode === 'pct' ? normalizedRows : incrementalRows)(entities, metric, baseline, from)
    for (const since of new Set(lines.map(l => l.since).filter((d): d is string => !!d))) out = splitAtGap(
      out,
      lines.filter(l => l.since === since).map(l => l.key),
      since
    )
    return out
  }, [series, entities, metric, baseline, from, mode, lines])
  const gapped = lines.filter(l => l.since && rows.some(r => r[`${l.key}${GAP_SUFFIX}`] != null))
  const names = useMemo(
    () => new Map(lines.flatMap(l => [
      [
        l.key,
        l.name
      ],
      [
        `${l.key}${GAP_SUFFIX}`,
        `${l.name} · AIS gap suspected`
      ]
    ] as Array<[string, string]>)),
    [lines]
  )
  const colors = useMemo(() => new Map(lines.flatMap(l => [[l.key, l.color], [`${l.key}${GAP_SUFFIX}`, l.color]] as Array<[string, string]>)), [lines])
  const last = String(rows.at(-1)?.date ?? '')
  const provisionalFrom = last ? addDays(last, -data.provisionalDays + 1) : ''
  const pct = mode === 'pct'
  const format = (v: number | null) => pct ? pctText(v) : signedValue(v, metric)
  return (
    <div className="space-y-1">
    <div className={height}>
      <RowsChart
        rows={rows}
        height={'100%'}
        x={{ kind: 'category', value: 'date', tick: d => `${String(d).slice(5, 7)}/${String(d).slice(2, 4)}` }}
        legend={true}
        references={[{ value: pct ? 100 : 0, color: 'rgb(var(--color-muted))', dash: parseChartDash('4 3'), label: 'normal' }]}
        vertical={[
          ...data.windows
            .filter(w => w.eventStart >= from)
            .map(w => ({ at: w.eventStart, color: '#f87171', opacity: 0.5, dash: parseChartDash('2 3'), label: w.event })),
        ]}
        shading={[
          ...(last
            ? [
                {
                  from: rows.find(r => String(r.date) >= provisionalFrom)?.date as string,
                  to: last,
                  fill: 'rgb(var(--color-muted))',
                  opacity: 0.07,
                },
              ]
            : []),
        ]}
        series={[
          ...lines.map(l => ({
            id: String(l.key),
            value: l.key,
            label: l.name,
            color: l.color,
            width: l.key === 'chokepoint6' || l.key === GROUP.gulf || l.key === GROUP.combined ? 2 : 1.5,
          })),
          ...gapped.map(l => ({
            id: `${l.key}${GAP_SUFFIX}`,
            value: `${l.key}${GAP_SUFFIX}`,
            label: `${l.name} · AIS gap suspected`,
            color: l.color,
            width: 1.5,
            dash: parseChartDash('5 4'),
            legend: 'none' !== 'none',
          })),
        ]}
        tooltip={(row, label, entries) => (
          <ChartTooltip
            names={names}
            colors={colors}
            format={format}
            note={
              pct
                ? '7-day mean as % of the baseline daily mean'
                : `7-day mean minus the baseline daily mean (${isTonnes(metric) ? 'modelled t/day' : 'calls/day'})`
            }
            active
            label={String(label)}
            payload={rowTooltipEntries(row, entries).filter(
              (entry): entry is typeof entry & { value: number } => typeof entry.value === 'number'
            )}
          />
        )}
      />
    </div>
    {gapped.length ? <p className="text-[10px] leading-4 text-amber">
      Dashed from ~{formatDate(gapped[0].since!)}: Yanbu AIS coverage gap suspected{gapped.some(l => l.key !== GROUP.yanbu) ? '; combined Gulf + Yanbu activity may be understated' : ''}. Values as published by PortWatch, not adjusted.
    </p> : null}
    </div>
  )
}

export function ReadingTable({ entities, metric, baseline, data, selected, onToggle, incremental = false }: {
  entities: ShippingEntity[]; metric: ShippingMetric; baseline: BaselineId; data: GulfShippingResponse
  selected?: Set<string>; onToggle?: (id: string) => void; incremental?: boolean
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[560px] text-[11px]">
        <thead><tr className="border-b border-edge text-left text-[10px] uppercase tracking-wide text-muted">
          <th className="py-1 pr-2 font-semibold">{entities[0]?.kind === 'ports' ? 'Terminal group' : 'Chokepoint'}</th>
          <th className="pr-2 font-semibold">Through</th>
          <th className="pr-2 text-right font-semibold">Day</th>
          <th className="pr-2 text-right font-semibold">7-day</th>
          <th className="pr-2 text-right font-semibold">Normal</th>
          <th className="pr-2 text-right font-semibold">% normal</th>
          {incremental ? <th className="pr-2 text-right font-semibold">vs normal</th> : null}
          <th className="text-right font-semibold">vs prior wk</th>
        </tr></thead>
        <tbody>{entities.map(e => {
          const r = reading(e, metric, baseline)
          const on = selected?.has(e.id)
          const members = e.members.map(m => m.name).join(', ')
          return (
            <tr
              key={e.id}
              className={`border-b border-edge/40 ${onToggle ? 'cursor-pointer hover:bg-hover' : ''}`}
              onClick={onToggle ? () => onToggle(e.id) : undefined}
            >
              <td className="py-1 pr-2 text-foreground" title={`${members}${e.note ? `. ${e.note}` : ''}`}>
                {onToggle ? <input
                  type="checkbox"
                  readOnly
                  checked={!!on}
                  aria-label={`Show ${e.label} on chart`}
                  className="mr-1.5 align-middle"
                /> : null}
                <span className="mr-1 inline-block h-2 w-2 rounded-sm" style={{ background: color(e.id) }} />
                {e.label}
                {e.kind === 'ports' ? <span className="ml-1 text-muted">({e.members.length})</span> : null}
                <EntityFlags entity={e} r={r} data={data} />
              </td>
              <td
                className={`pr-2 font-mono ${r?.provisional ? 'text-muted' : 'text-subtle'}`}
                title={r?.provisional ? 'Provisional: PortWatch can still revise this day' : undefined}
              >
                {r ? r.date.slice(5) : '—'}
                {r?.provisional ? '*' : ''}
              </td>
              <td className="pr-2 text-right font-mono">{metricValue(r?.daily, metric)}</td>
              <td className="pr-2 text-right font-mono text-foreground">{metricValue(r?.mean7, metric)}</td>
              <td
                className="pr-2 text-right font-mono text-muted"
                title={r?.baseline ? `${r.baseline.days}/${r.baseline.expected} days observed` : 'Baseline window under 90% observed'}
              >
                {metricValue(
                  r?.baseline?.mean,
                  metric
                )}
              </td>
              <td className={`pr-2 text-right font-mono font-semibold ${pctTone(r)}`}>{pctText(r?.pct)}</td>
              {incremental ? <td className="pr-2 text-right font-mono">{signedValue(r?.incremental, metric)}</td> : null}
              <td
                className="text-right font-mono"
                title={r?.change != null ? `7-day mean ${metricValue(
                  r.prior7,
                  metric
                )} → ${metricValue(
                  r.mean7,
                  metric
                )}` : undefined}
              >
                {signedPp(r?.pctChangePp ?? null)}
              </td>
            </tr>
          )
        })}</tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------------------------
// Compact summary for the Market Pulse Hormuz panel

const SUMMARY: Array<{ id: string; metric: ShippingMetric; kind: 'chokepoints' | 'ports' }> = [
  { id: 'chokepoint6', metric: 'tanker', kind: 'chokepoints' },
  { id: GROUP.gulf, metric: 'calls', kind: 'ports' },
  { id: GROUP.yanbu, metric: 'calls', kind: 'ports' },
  { id: GROUP.fujairah, metric: 'calls', kind: 'ports' },
  { id: GROUP.combined, metric: 'calls', kind: 'ports' }
]

export function GulfShippingSummary() {
  const result = useApi(signal => api.hormuzShipping('summary', signal), [])
  const data = result.data
  const baseline: BaselineId = 'pre_hormuz'
  if (result.error) return <div className="border-t border-edge p-4"><ErrorState message={result.error} /></div>
  if (!data) return <div className="border-t border-edge"><LoadingState label="Loading PortWatch chokepoints and Gulf terminals…" /></div>
  if (data.error) return <div className="border-t border-edge p-4"><ErrorState message={`PortWatch: ${data.error}`} /></div>
  const win = data.windows.find(w => w.id === baseline)
  const yanbuFlags = data.flags.filter(f => f.kind === 'ais_gap_suspected')
  return (
    <div className="space-y-2 border-t border-edge px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-foreground">Hormuz &amp; Gulf oil flows vs normal</h3>
        <FreshnessChips data={data} now={Date.now()} />
        <Link className="ml-auto text-[11px] font-semibold text-accent-text" to={GULF_FLOWS_PATH}>Full page: charts, both baselines, Yanbu cross-check →</Link>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[520px] text-[11px]">
          <thead><tr className="border-b border-edge text-left text-[10px] uppercase tracking-wide text-muted">
            <th className="py-1 pr-2 font-semibold">Series</th><th className="pr-2 font-semibold">Through</th>
            <th className="pr-2 text-right font-semibold">7-day/day</th><th className="pr-2 text-right font-semibold">Normal</th>
            <th className="pr-2 text-right font-semibold">% normal</th><th className="text-right font-semibold">vs normal</th>
          </tr></thead>
          <tbody>{SUMMARY.map(s => {
            const e = data[s.kind].find(x => x.id === s.id)
            if (!e) return null
            const r = reading(e, s.metric, baseline)
            return (
              <tr key={s.id} className="border-b border-edge/40">
                <td className="py-1 pr-2 text-foreground" title={e.members.map(m => m.name).join(', ')}>
                  <span className="mr-1 inline-block h-2 w-2 rounded-sm" style={{ background: color(e.id) }} />{e.label}
                  <span className="ml-1 text-muted">· {s.metric === 'tanker' ? 'AIS-visible tanker transits, both directions' : 'tanker calls'}</span>
                  <EntityFlags entity={e} r={r} data={data} />
                </td>
                <td className={`pr-2 font-mono ${r?.provisional ? 'text-muted' : 'text-subtle'}`}>{r ? r.date.slice(5) : '—'}{r?.provisional ? '*' : ''}</td>
                <td className="pr-2 text-right font-mono text-foreground">{metricValue(r?.mean7, s.metric)}</td>
                <td className="pr-2 text-right font-mono text-muted">{metricValue(r?.baseline?.mean, s.metric)}</td>
                <td className={`pr-2 text-right font-mono font-semibold ${pctTone(r)}`}>{pctText(r?.pct)}</td>
                <td className="text-right font-mono">{signedValue(r?.incremental, s.metric)}</td>
              </tr>
            )
          })}</tbody>
        </table>
      </div>
      <HormuzAisWarning data={data} />
      {yanbuFlags.length ? <p className="rounded border border-amber/40 bg-amber/5 px-2 py-1 text-[11px] leading-4 text-amber">
        <b>Yanbu AIS coverage gap suspected</b> since ~{formatDate(yanbuFlags[0].since)}: Yanbu near zero is not a confirmed stop, and{' '}
        {yanbuFlags.filter(f => f.inherited).map(f => data.ports.find(p => p.id === f.entityId)?.label ?? f.entityId).join(', ') || 'combined'} activity may be understated. Values as published.
      </p> : null}
      <p className="text-[11px] leading-4 text-muted">
        Normal = daily mean over {win ? `${formatDate(win.from)}–${formatDate(win.to)}, the year before PortWatch event ${win.event}` : 'the pre-Hormuz year'}; the pre-Red Sea year is on the full page.
        Combined = the {data.ports.find(p => p.id === GROUP.gulf)?.members.length ?? '—'} Gulf crude terminals plus Yanbu (no shared terminal). {data.crossCheck?.status === 'ais_gap_suspected' ? <span>
          {data.crossCheck.detail}
        </span> : null}
      </p>
    </div>
  )
}
