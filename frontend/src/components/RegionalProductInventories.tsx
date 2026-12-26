import { storePreference } from '../lib/browserPreferences.ts'
import { useState } from 'react'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import { DEFAULT_HISTORY, HISTORY_PRESETS, isHistoryPreset, referenceLabel, type HistoryPreset } from '../lib/usInventoryDetail'
import { cellText, defaultSelection, displayUnit, positionText, summaryLines, tableHead, tableRows, toggleSelection, type Tone } from '../lib/regionalProducts'
import type { RegionalProductRegion, RegionalProducts } from '../../shared/types/inventoryIntel'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'
import { SeasonalChart } from './UsInventoryDetail'

// Regional weekly product inventories on Market Pulse: the tracked storage hubs (US, ARA, Singapore, Fujairah, Japan) plus China.
// Only weekly data we may store is drawn (EIA for the US, the existing Mysteel survey for China). ARA, Singapore,
// Fujairah and Japan show their official source, licence and alternatives instead of a substitute. The weekly summary is
// a fixed basket of the collected regions, never global inventories. Collapsed by default; loaded when opened.

const TONE: Record<Tone | 'muted', string> = { low: 'text-amber', high: 'text-cyan', neutral: 'text-subtle', muted: 'text-muted' }

function RegionTabs({ regions, value, onChange }: { regions: RegionalProductRegion[]; value: string; onChange: (id: string) => void }) {
  return (
    <div role="tablist" aria-label="Region" className="inline-flex flex-wrap rounded-lg border border-edge bg-ink/40 p-0.5">
      {regions.map(r => (
        <button
          key={r.id}
          type="button"
          role="tab"
          aria-selected={value === r.id}
          onClick={() => onChange(r.id)}
          className={`rounded-md px-2.5 py-1 text-[11px] font-semibold transition ${value === r.id ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
        >
          {r.name}{r.status === 'collected' ? '' : <span className="ml-1 font-normal text-amber/80">· not collected</span>}
        </button>
      ))}
    </div>
  )
}

function HistoryPicker({ value, onChange }: { value: HistoryPreset; onChange: (v: HistoryPreset) => void }) {
  return (
    <div role="group" aria-label="Historical years drawn" className="inline-flex rounded-lg border border-edge bg-ink/40 p-0.5">
      {HISTORY_PRESETS.map(o => <button
        key={o.id}
        type="button"
        title={o.title}
        aria-pressed={value === o.id}
        onClick={() => onChange(o.id)}
        className={`rounded-md px-2 py-0.5 text-[11px] font-semibold transition ${value === o.id ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
      >
        {o.label}
      </button>)}
    </div>
  )
}

function SourceFacts({ region }: { region: RegionalProductRegion }) {
  const s = region.source
  const facts: Array<[string, string]> = [
    [
      'Publisher',
      s.publisher
    ],
    [
      'Product',
      s.product
    ],
    [
      'Release',
      s.release
    ],
    [
      'Unit',
      `${region.unit_label} (${region.unit})`
    ],
    ['Frequency', region.frequency],
    ['Scope', region.scope],
    ['Licence', s.licence],
    ['Access', s.access]
  ]
  return (
    <dl className="grid gap-x-4 gap-y-1 text-[11px] sm:grid-cols-[8rem_1fr]">
      {facts.map(([k, v]) => <div key={k} className="contents"><dt className="font-semibold text-muted">{k}</dt><dd className="text-subtle">{v}</dd></div>)}
      <dt className="font-semibold text-muted">Source page</dt>
      <dd><a href={s.url} target="_blank" rel="noreferrer" className="break-all text-accent-text hover:underline">{s.url}</a></dd>
    </dl>
  )
}

function GapRegion({ region, data }: { region: RegionalProductRegion; data: RegionalProducts }) {
  return (
    <div className="space-y-3">
      <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
        <p className="font-semibold">{region.name}: no weekly data collected</p>
        <p>{region.gap}</p>
      </div>
      <SourceFacts region={region} />
      <div className="text-[11px]">
        <p className="font-semibold text-muted">Categories the official source publishes</p>
        <ul className="mt-1 space-y-0.5">{(region.native_categories ?? []).map(c => (
          <li
            key={c}
            className="text-subtle"
          ><b>
              {data.categories[c]?.label ?? c}
            </b> <span className="text-muted">— {data.categories[c]?.definition}</span></li>
        ))}</ul>
      </div>
      <div className="overflow-x-auto rounded-lg border border-edge">
        <table className="w-full min-w-[30rem] text-left text-[11px]">
          <caption className="px-2 pt-1.5 text-left text-[10px] text-muted">Alternatives considered (none implemented without approval)</caption>
          <thead>
            <tr className="text-[10px] uppercase tracking-[0.08em] text-muted">
              {[
                'Option',
                'Frequency',
                'Why it is not used'
              ].map(h => <th
                key={h}
                className="px-2 py-1 font-semibold"
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>{(region.alternatives ?? []).map(a => (
            <tr
              key={a.name}
              className="border-t border-edge align-top text-subtle"
            >
              <td className="px-2 py-1 font-semibold">
                {a.name}
              </td>
              <td className="px-2 py-1">
                {a.frequency}
              </td>
              <td className="px-2 py-1">
                {a.note}
              </td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </div>
  )
}

function CollectedRegion({ region }: { region: RegionalProductRegion }) {
  const [selected, setSelected] = useState<string[]>(() => defaultSelection(region))
  const [history, setHistory] = useState<HistoryPreset>(() => {
    try {
      const v = window.localStorage.getItem('regional-products:history')
      return isHistoryPreset(v) ? v : DEFAULT_HISTORY
    } catch {
      return DEFAULT_HISTORY
    }
  })
  const chooseHistory = (v: HistoryPreset) => {
    setHistory(v)
    try {
      storePreference('regional-products:history', v)
    } catch { /* storage unavailable */ }
  }
  const panels = region.panels
  const rows = tableRows(panels)
  const first = panels.find(p => p.available)
  const reference = first ? referenceLabel(first) : ''
  const latest = first?.latest
  const sameYears = first?.seasonal?.same_week.map(w => w.year) ?? []
  const head = tableHead(reference)
  const shown = panels.filter(p => selected.includes(p.id))
  const sources = [...new Set(panels.flatMap(p => p.sources))]
  return (
    <div className="space-y-3">
      <DataFreshness sources={sources} />
      {panels.some(p => p.warnings?.length) ? (
        <ul className="space-y-0.5 rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
          {panels.filter(p => p.warnings?.length).map(p => <li key={p.id}><b>{p.category_label}:</b> {p.warnings!.join(' ')}</li>)}
        </ul>) : null}
      <div className="overflow-x-auto rounded-lg border border-edge">
        <table className="w-full min-w-[56rem] text-right text-[11px] tabular-nums">
          <caption className="px-2 pt-1.5 text-left text-[10px] text-muted">
            {region.week_basis ? <>{region.week_basis}: </> : 'Week ending '}<b className="font-mono text-subtle">
              {latest?.period}
            </b>{latest?.released_at ? <> (released {formatDate(latest.released_at.slice(
              0,
              10
            ))})</> : null}
            {' · '}{displayUnit(region.unit)} · low/high = min/max of the aligned week in {reference}; position 0% = at the low, 100% = at the high; pct = seasonal percentile (aligned week ± 2 weeks, {reference}) and among the aligned week of every stored year
          </caption>
          <thead>
            <tr className="text-[10px] uppercase tracking-[0.08em] text-muted">
              <th className="px-2 py-1 text-left font-semibold">Category</th>
              {head.map(h => <th key={h} className="px-2 py-1 font-semibold">{h}</th>)}
              {sameYears.map(y => <th key={y} className="px-2 py-1 font-semibold" title={`The aligned week ending in ${y}`}>{y}</th>)}
            </tr>
          </thead>
          <tbody>{rows.map(r => (
            <tr key={r.id} className={`border-t border-edge ${TONE[r.tone]}`}>
              <th scope="row" className="px-2 py-1 text-left font-semibold text-foreground" title={panels.find(p => p.id === r.id)?.definition}>
                {r.category} <span className="font-mono text-[10px] font-normal text-muted">{r.seriesId}</span>
              </th>
              {r.cells.length === 1
                ? <td colSpan={head.length + sameYears.length} className="px-2 py-1 text-left text-amber">{r.cells[0].value}</td>
                : r.cells.map(c => <td key={c.key} className="px-2 py-1 font-mono" title={c.title}>{c.value}</td>)}
              {r.cells.length === 1 ? null : r.sameWeek.map(w => <td
                key={w.year}
                className="px-2 py-1 font-mono text-muted"
                title={w.title}
              >
                {w.value}
              </td>)}
            </tr>
          ))}</tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-muted">Side by side</span>
        <div role="group" aria-label="Categories drawn" className="flex flex-wrap gap-1">
          {panels.map(p => (
            <button
              key={p.id}
              type="button"
              disabled={!p.available}
              aria-pressed={selected.includes(p.id)}
              onClick={() => setSelected(toggleSelection(
                region,
                selected,
                p.id
              ))}
              title={p.available ? p.definition : p.reason}
              className={`rounded-md border px-2 py-0.5 text-[11px] font-semibold transition disabled:opacity-40 ${selected.includes(p.id) ? 'border-accent/50 bg-accent/15 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}
            >
              {p.category_label}
            </button>
          ))}
        </div>
        <HistoryPicker value={history} onChange={chooseHistory} />
        <span className="text-[10px] text-muted">avg · range · pct: {reference} (fixed)</span>
      </div>
      <div className="grid gap-x-4 gap-y-5 md:grid-cols-2 xl:grid-cols-3">
        {shown.map(p => (
          <div key={p.id} className="min-w-0 space-y-1">
            {/* The shared seasonal chart reads thousand barrels as million barrels and keeps thousand tonnes as kt. */}
            <SeasonalChart
              chart={{
                ...p,
                title: `${region.name} · ${p.category_label}: ${p.title} (${p.unit === 'kb' ? 'mb' : 'kt'})`
              }}
              height="h-52"
              history={history}
            />
            {p.available ? <p className="text-[10px] leading-4 text-muted">{positionText(p)}. {p.definition}</p> : null}
          </div>
        ))}
      </div>
      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer font-semibold text-accent-text">Source, scope and definitions</summary>
        <div className="mt-2 space-y-2">
          <SourceFacts region={region} />
          <ul className="space-y-0.5">{panels.map(p => (
            <li key={p.id}><a
              href={p.source_url ?? undefined}
              target="_blank"
              rel="noreferrer"
              className="font-mono text-accent-text hover:underline"
            >
              {p.series_id}
            </a>{' '}
              <b className="text-subtle">
                {p.category_label}
              </b>: {p.definition} {p.available ? <span className="font-mono">({p.history_start} – {p.latest?.period})</span> : <span className="text-amber">
                {p.reason}
              </span>}</li>
          ))}</ul>
        </div>
      </details>
    </div>
  )
}

function Comparison({ data }: { data: RegionalProducts }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-edge">
      <table className="w-full min-w-[34rem] text-left text-[11px]">
        <caption className="px-2 pt-1.5 text-left text-[10px] text-muted">Across regions: seasonal percentile · position vs the 5-yr range. Only the same category is compared; broader regional
          aggregates are never shown as a narrower product, and kb and kt levels are never set against each other.</caption>
        <thead><tr className="text-[10px] uppercase tracking-[0.08em] text-muted">
          <th className="px-2 py-1 font-semibold">Category</th>
          {data.regions.map(r => <th
            key={r.id}
            className="px-2 py-1 font-semibold"
          >{r.name} <span className="font-normal normal-case">({r.unit})</span></th>)}
        </tr></thead>
        <tbody>{data.comparison.map(row => (
          <tr key={row.category} className="border-t border-edge align-top">
            <th scope="row" className="px-2 py-1 font-semibold text-foreground" title={row.definition}>{row.label}</th>
            {row.cells.map(cell => {
              const panel = data.regions.find(r => r.id === cell.region)?.panels.find(p => p.id === cell.panel)
              const t = cellText(cell, panel)
              return <td key={cell.region} className={`px-2 py-1 ${TONE[t.tone]}`} title={t.title}>{t.value}</td>
            })}
          </tr>
        ))}</tbody>
      </table>
    </div>
  )
}

const DIRECTION: Record<string, string> = { build: 'bg-accent/60', draw: 'bg-amber/70', flat: 'bg-line', unknown: 'bg-edge' }

/** Cross-region weekly builds/draws by product: each region in its own unit and reporting week; the bar is the
 * unit-free w/w % change so barrels and tonnes share one axis without conversion. */
function WeeklySummary({ data }: { data: RegionalProducts }) {
  const s = data.weekly_summary
  const lines = summaryLines(s).filter(l => l.members.length)
  const names = (ids: string[]) => ids.map(id => data.regions.find(r => r.id === id)?.name ?? id).join(', ')
  return (
    <section aria-label="Weekly change summary" className="space-y-2">
      <div className="rounded-lg border border-edge bg-ink/40 px-3 py-2 text-[11px] text-subtle">
        <p><b className="text-foreground">Tracked-hub basket, not global inventories.</b> Collected: {names(s.collected)}. Not collected (licence): {s.not_collected.map(r => r.name).join(', ')}.</p>
        <p className="text-muted">{s.note}</p>
      </div>
      <div className="overflow-x-auto rounded-lg border border-edge">
        <table className="w-full min-w-[52rem] text-[11px] tabular-nums">
          <caption className="px-2 pt-1.5 text-left text-[10px] text-muted">Latest weekly build (+) / draw (−) by product and region. Each row keeps its own reporting week and unit; bars show w/w % of the prior week's level.</caption>
          <thead><tr className="text-[10px] uppercase tracking-[0.08em] text-muted">
            {[
              'Product',
              'Region',
              'Week',
              'Level',
              'w/w',
              'w/w %',
              '',
              'vs last year',
              'Seasonal'
            ].map((h, i) => <th
              key={i}
              className={`px-2 py-1 font-semibold ${i < 3 ? 'text-left' : 'text-right'}`}
            >
              {h}
            </th>)}
          </tr></thead>
          {lines.map(l => (
            <tbody key={l.category} className="border-t border-edge">
              {l.members.map((m, i) => (
                <tr key={m.region} className={m.stale ? 'text-amber' : 'text-subtle'}>
                  {i === 0 ? <th
                    scope="rowgroup"
                    rowSpan={l.members.length}
                    className="px-2 py-1 text-left align-top font-semibold text-foreground"
                  >
                    {l.label}
                  </th> : null}
                  <td className="px-2 py-1 text-left">
                    {m.name}
                    {m.stale ? <span className="ml-1 rounded bg-amber/15 px-1 text-[9px] font-bold uppercase">stale</span> : null}
                  </td>
                  <td className="whitespace-nowrap px-2 py-1 text-left font-mono" title={m.weekBasis}>{m.period}</td>
                  <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{m.level}</td>
                  <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{m.change}</td>
                  <td className="px-2 py-1 text-right font-mono">{m.changePct}</td>
                  <td className="w-32 px-2 py-1" aria-hidden>
                    <div className="relative h-2.5 rounded-sm bg-ink/60">
                      <div className="absolute inset-y-0 left-1/2 w-px bg-edge" />
                      {m.bar == null ? null : <div className={`absolute inset-y-0 ${DIRECTION[m.direction]}`}
                        style={m.bar >= 0 ? { left: '50%', width: `${m.bar * 50}%` } : { right: '50%', width: `${-m.bar * 50}%` }} />}
                    </div>
                  </td>
                  <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{m.yearChange}</td>
                  <td className="px-2 py-1 text-right" title={m.positionTitle}>{m.position}</td>
                </tr>
              ))}
              <tr className="text-[10px] text-muted">
                <td />
                <td colSpan={8} className="px-2 pb-1.5 text-left">
                  <span className={l.basketAvailable ? 'text-subtle' : ''}>{l.basket}</span>
                  {l.missing ? <span className="text-amber/80"> · Missing hubs: {l.missing}</span> : null}
                </td>
              </tr>
            </tbody>
          ))}
        </table>
      </div>
    </section>
  )
}

function Body({ data }: { data: RegionalProducts }) {
  const [regionId, setRegionId] = useState(data.regions.find(r => r.status === 'collected')?.id ?? data.regions[0]?.id)
  const region = data.regions.find(r => r.id === regionId) ?? data.regions[0]
  return (
    <div className="space-y-4 px-4 py-3">
      <WeeklySummary data={data} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <RegionTabs regions={data.regions} value={region.id} onChange={setRegionId} />
        <span className="text-[10px] text-muted">{region.name}: {region.frequency} · {region.unit_label} · {region.status === 'collected' ? region.source.publisher : 'not collected'}</span>
      </div>
      {region.status === 'collected' ? <CollectedRegion key={region.id} region={region} /> : <GapRegion region={region} data={data} />}
      <Comparison data={data} />
      <p className="text-[10px] leading-4 text-muted">
        Each panel is one native weekly series, unchanged: no sums, conversions or interpolation. Seasonal statistics
        use the same alignment as the US Petroleum Inventory Detail charts (each year's week ending nearest the same calendar date, ± 3 days) and the {data.average_years} calendar years before the latest week; a week without all {data.average_years} years has no range. Monthly JODI, Eurostat and METI stocks are never used as weekly inventories, and no hub that is
          not collected is estimated. Values are the currently stored vintage, so revised weeks can differ from first-release figures.
      </p>
    </div>
  )
}

/** Collapsed by default; the first open loads the endpoint. */
export function RegionalProductInventoriesPanel() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? api.regionalProducts(signal) : Promise.resolve(null), [requested])
  return (
    <details id="regional-product-inventories" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>Regional Product Inventories</h2>
        <span className="text-[11px] text-muted">Weekly stocks by hub and product vs the 5-yr seasonal range · US (EIA) and China (survey) collected; ARA, Singapore,
          Fujairah, Japan licence-restricted</span>
      </summary>
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Aligning weekly product stocks by season…" /> : <Body data={result.data} />}
      </div>
    </details>
  )
}
