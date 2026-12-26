import { CompactSegmented } from './Controls'
import { useState } from 'react'
import { RowsChart, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { AVERAGE_COLOR, CURRENT_COLOR, PREVIOUS_YEAR_COLOR } from '../lib/usInventoryDetail'
import {
  LEVEL_COLORS, LEVEL_LABEL, deviationBars, fmtMb, fmtPct, isEstimated, isObserved, miniRows, observationLine, tableRow,
  type Cell, type DeviationMode, type StockKind
} from '../lib/regionalCrude'
import type { RegionalCrude, RegionalRegion } from '../../shared/types/inventoryIntel'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'

// Regional Crude Inventories: US, EU-27, Japan and China side by side, each against its
// own five-year same-season history, at its native frequency. Regions are never summed; China has no observed level.
// Separate from the Inventory Tightness score. Everything comes from /api/inventory-intel/regional_crude.

const COLUMNS = ['Region', 'Level', 'Period change', 'Year to date', 'vs 5-yr avg', 'Seasonal pctl', 'Trend', 'Observation', 'Source', 'Data quality'] as const
const KIND_LABEL: Record<StockKind, string> = { commercial: 'Commercial', strategic: 'Strategic / emergency' }

function Td({ c, mono = true, clamp = false }: { c: Cell; mono?: boolean; clamp?: boolean }) {
  const tone = c.tone === 'warn' ? 'text-amber' : c.tone === 'muted' ? 'text-muted italic' : 'text-foreground'
  return (
    <td className="px-2 py-1.5 align-top">
      <span className={`${mono ? 'font-mono' : ''} text-[12px] ${tone}`}>{c.text}</span>
      {c.detail ? <span
        title={clamp ? c.detail : undefined}
        className={`block max-w-[16rem] text-[10px] leading-4 text-muted [overflow-wrap:anywhere] ${clamp ? 'line-clamp-3' : ''}`}
      >
        {c.detail}
      </span> : null}
    </td>
  )
}

function RegionTable({ data, kind }: { data: RegionalCrude; kind: StockKind }) {
  const rows = data.regions.map(r => tableRow(r, kind))
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[980px] text-left">
        <caption className="sr-only">{KIND_LABEL[kind]} crude inventories by region against each region's own five-year seasonal average</caption>
        <thead className="text-[10px] uppercase tracking-wider text-muted">
          <tr>
            {COLUMNS.map(h => <th
              key={h}
              scope="col"
              className="px-2 py-1 font-semibold"
            >
              {h}
            </th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr key={r.id} className="border-t border-edge/60">
              <th scope="row" className="px-2 py-1.5 align-top text-left">
                <span className="flex items-center gap-1.5 text-[12px] font-semibold text-foreground">
                  <span aria-hidden className="inline-block h-2 w-2 rounded-sm" style={{ background: LEVEL_COLORS[r.levelClass] }} />{r.region}
                </span>
                <span className="block text-[10px] font-normal text-muted">{r.label}{r.kind === 'estimated' ? ' · estimate' : ''}</span>
              </th>
              <Td c={r.level} /><Td c={r.change} /><Td c={r.ytd} /><Td c={r.deviation} /><Td c={r.percentile} />
              <Td c={r.trend} mono={false} /><Td c={r.observed} /><Td c={r.source} mono={false} clamp /><Td c={r.quality} mono={false} clamp />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function DeviationChart({ data, kind }: { data: RegionalCrude; kind: StockKind }) {
  const [mode, setMode] = useState<DeviationMode>('latest')
  // Phone widths: short region ticks and extra domain headroom so a negative bar's value label clears the axis labels.
  const { bars, excluded, month } = deviationBars(data, kind, mode)
  const max = Math.ceil(Math.max(5, ...bars.map(b => Math.abs(b.pct))) * 1.3 / 10) * 10
  return (
    <figure className="min-w-0 rounded-lg border border-edge bg-ink/20 p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <figcaption className="text-[12px] font-semibold text-foreground">Distance from own 5-yr same-season average · {KIND_LABEL[kind].toLowerCase()}</figcaption>
        <CompactSegmented variant="roomy-outline" label="Observation alignment" value={mode} onChange={setMode}
          options={[['latest', 'Latest of each'], ['common', data.common[kind] ? `Common month ${data.common[kind]!.month}` : 'Common month']]} />
      </div>
      {bars.length ? (
        <div style={{ height: 34 * bars.length + 30 }}>
          <RowsChart
            rows={bars}
            height="100%"
            legend={false}
            horizontalBars
            x={{ kind: 'category', value: 'label' }}
            fixedAxis={{ left: [-max, max] }}
            yTicks={{ left: [-max, -max / 2, 0, max / 2, max] }}
            formatAxis={{ left: value => `${Math.round(value)}%` }}
            references={[{ value: 0, label: '', color: '#64748b' }]}
            series={[
              {
                id: 'pct',
                value: 'pct',
                label: 'Deviation from the seasonal average',
                kind: 'bar',
                maxBarWidth: 16,
                bars: row => ({ fill: LEVEL_COLORS[row.levelClass], label: fmtPct(row.pct) }),
              },
            ]}
            tooltip={row => (
              <div className="rounded border border-edge bg-panel p-2 text-[11px]">
                <p>
                  {row.label} · {row.period} ({row.frequency})
                </p>
                <p>
                  {fmtPct(row.pct)} · {LEVEL_LABEL[row.levelClass]}
                </p>
              </div>
            )}
          />
        </div>
      ) : <p className="text-[11px] text-muted">No region has a seasonal comparison for this selection.</p>}
      <ul className="mt-1 space-y-0.5 text-[10px] leading-4 text-muted">
        {bars.map(b => <li key={b.id}>{b.label}: {b.period} ({b.frequency}){b.percentile != null ? ` · ${Math.round(b.percentile)}th percentile` : ''}</li>)}
        {excluded.map(e => <li key={e.label} className="text-amber/90">{e.label}: not shown — {e.reason}</li>)}
      </ul>
      <p className="mt-1 text-[10px] leading-4 text-muted">
        {mode === 'common' && month ? `All regions at ${month}: the latest month every region has reached; the US uses its week ending nearest month end. ` : 'Each region at its own latest observation; dates differ. '}
        Bars compare relative tightness; levels are never added across regions.
      </p>
    </figure>
  )
}

function MiniChart({ region, kind }: { region: RegionalRegion; kind: StockKind }) {
  const s = region[kind]
  const head = <h3 className="text-[12px] font-semibold text-foreground">{region.label} <span className="font-normal text-muted">· {s.label}</span></h3>
  if (!isObserved(s) && !isEstimated(s)) return (
    <article className="min-w-0 rounded-lg border border-dashed border-edge p-3">
      {head}
      <p className="mt-2 text-[11px] text-muted">Unavailable: {s.reason}</p>
    </article>
  )
  const rows = miniRows(s.chart.rows)
  const unit = isObserved(s) ? 'mb' : 'mb/d'
  const year = s.chart.year
  const fmt = (v: number) => isObserved(s) ? fmtMb(v, false, 0) : fmtMb(v, true, 2)
  return (
    <article className="min-w-0 rounded-lg border border-edge bg-ink/20" aria-label={`${region.label} ${s.label} seasonal chart`}>
      <header className="border-b border-edge px-3 py-2">
        {head}
        <p className="text-[10px] text-muted">
          {isObserved(s) ? `${s.frequency}, million barrels · latest ${s.latest.period_label}` : `implied stock change, mb/d (estimate, not a level) · latest ${s.latest.period}`}
          {s.freshness.stale ? <span className="text-amber"> · stale</span> : null}
        </p>
      </header>
      <figure className="px-1 pb-2 pt-1">
        <figcaption className="sr-only">{region.label} {s.label}: {year} and {year - 1} against the {s.chart.window}-year average and range</figcaption>
        <div className="h-36">
          <RowsChart
            rows={rows}
            height={'100%'}
            x={{ kind: 'category', value: 'label' }}
            formatAxis={{ left: fmt }}
            domain={{ left: ['auto', 'auto'] }}
            legend={false}
            references={[...(isEstimated(s) ? [{ value: 0, color: '#64748b', label: '' }] : [])]}
            series={[
              {
                id: 'range',
                value: 'range',
                label: `${s.chart.window}-yr range`,
                kind: 'area' as const,
                fill: AVERAGE_COLOR,
                fillOpacity: 0.12,
              },
              {
                id: 'average',
                value: 'average',
                label: `${s.chart.window}-yr avg`,
                color: AVERAGE_COLOR,
                width: 1.5,
                dash: parseChartDash('3 3'),
              },
              { id: 'previous', value: 'previous', label: String(year - 1), color: PREVIOUS_YEAR_COLOR, width: 1.5 },
              {
                id: 'current',
                value: 'current',
                label: String(year),
                color: CURRENT_COLOR,
                width: 2.25,
                dots:
                  !isObserved(s) || s.frequency === 'monthly'
                    ? {
                        radius: 2,
                        fill: CURRENT_COLOR,
                        width: 0,
                      }
                    : undefined,
              },
            ]}
            tooltip={(row, label, entries) => (
              <ChartRowTooltip
                row={row}
                label={label}
                entries={entries}
                format={(v: unknown, name) => [
                  Array.isArray(v) ? `${fmt(v[0])} – ${fmt(v[1])} ${unit}` : typeof v === 'number' ? `${fmt(v)} ${unit}` : '—',
                  String(name),
                ]}
              />
            )}
          />
        </div>
        <p className="px-2 text-[10px] text-muted">
          <span style={{ color: CURRENT_COLOR }}>━</span> {year} · <span style={{ color: PREVIOUS_YEAR_COLOR }}>━</span> {year - 1} · <span style={{ color: AVERAGE_COLOR }}>┅</span> {s.chart.window}-yr avg and range
          {isEstimated(s) ? ` (${s.chart.min_years} of ${s.chart.window} years ${s.chart.reference_years[0]}–${s.chart.reference_years.at(-1)} required; Jan–Feb combined)` : ` (${year - s.chart.window}–${year - 1})`}
        </p>
      </figure>
    </article>
  )
}

export function RegionalCrudeInventories({ asOf }: { asOf: string | null }) {
  const [kind, setKind] = useState<StockKind>('commercial')
  const res = useApi(signal => api.regionalCrude(signal), [])
  const data = res.data
  return (
    <section aria-labelledby="regional-crude" className="rounded-xl border border-edge bg-panel">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-edge px-4 py-3">
        <div className="min-w-0">
          <h2 id="regional-crude" className="text-sm font-semibold text-white">Regional crude inventories</h2>
          <p className="mt-0.5 max-w-3xl text-[11px] leading-5 text-muted">
            Is crude tightening broad or regional? Each region against its own five-year same-season history, at its native frequency.
            Scopes differ, so regions are compared by relative position, never added together. Separate from the Inventory Tightness score.
          </p>
          <DataFreshness sources={['eia_weekly', 'eurostat', 'asian_oil', 'anre', 'gacc']} className="mt-1" />
        </div>
        <CompactSegmented variant="roomy-outline" label="Stock type" value={kind} onChange={setKind} options={[['commercial', 'Commercial'], ['strategic', 'Strategic / emergency']]} />
      </header>
      {asOf ? <p
        role="status"
        className="mx-4 mt-3 rounded border border-amber/30 bg-amber/5 px-3 py-1.5 text-[11px] text-amber"
      >Shows the latest stored data: Eurostat, METI and ANRE keep no vintages, so this section has no as-of view.</p> : null}
      {res.loading && !data ? <div className="p-4"><LoadingState label="Comparing regional crude stocks…" /></div>
        : res.error || !data ? <div className="p-4"><ErrorState message={res.error || 'No regional crude data returned'} /></div> : (
        <div className="space-y-4 p-4">
          <p className="text-[11px] text-muted">
            Latest observations: {observationLine(
                data,
                kind
              ).map((o, i) => <span key={o.label}>{i ? ' · ' : ''}{o.label} <span className={o.stale ? 'text-amber' : o.period ? 'text-foreground' : 'italic'}>
                {o.period ?? 'none'}
                {o.estimated ? ' (estimate)' : ''}
                {o.stale ? ' (stale)' : ''}
              </span></span>)}
          </p>
          <RegionTable data={data} kind={kind} />
          {data.oecd.available ? (
            <p className="rounded border border-dashed border-edge px-3 py-2 text-[11px] leading-5 text-muted">
              <span className="font-semibold text-subtle">
                  {data.oecd.label}
                </span> ({data.oecd.source}, {data.oecd.latest.period_label}): {fmtMb(
                  data.oecd.latest.value,
                  false,
                  0
                )} mb,
              {' '}{fmtPct(data.oecd.latest.deviation_pct)} vs 5-yr avg. {data.oecd.note}
            </p>
          ) : null}
          <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
            <DeviationChart data={data} kind={kind} />
            <div className="rounded-lg border border-edge bg-ink/20 p-3">
              <h3 className="text-[12px] font-semibold text-foreground">Physical-market reading</h3>
              <ul className="mt-1.5 space-y-2">
                {data.interpretation.map(n => <li
                    key={n.kind}
                    className="text-[11px] leading-5 text-subtle"
                  ><span className="font-semibold text-foreground">
                      {/[.?]$/.test(n.title) ? n.title : `${n.title}.`}
                    </span> {n.text}</li>)}
              </ul>
              <h4 className="mt-3 text-[10px] font-semibold uppercase tracking-wider text-muted">Benchmark relevance</h4>
              <ul className="mt-1 space-y-1">
                {data.regions.map(r => <li
                    key={r.id}
                    className="text-[11px] leading-5 text-subtle"
                  ><span className="font-semibold text-foreground">{r.label} → {r.benchmark}:</span> {r.relevance}</li>)}
              </ul>
              <p className="mt-2 text-[10px] text-muted">Descriptive only: physical stocks are one input to prices, not a trading signal.</p>
            </div>
          </div>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
            {data.regions.map(r => <MiniChart key={r.id} region={r} kind={kind} />)}
          </div>
          <details className="text-[11px] leading-5 text-muted">
            <summary className="cursor-pointer font-semibold text-subtle">Method, scopes and comparisons not possible with free data</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5">{data.method.map(m => <li key={m}>{m}</li>)}</ul>
            <p className="mt-2 font-semibold text-subtle">Not possible</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">{data.not_possible.map(m => <li key={m}>{m}</li>)}</ul>
          </details>
        </div>
      )}
    </section>
  )
}
