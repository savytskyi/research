import { useMemo, useState } from 'react'
import { type RowSeries, RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { SegmentedControl } from './Controls'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'
import {
  DEFAULT_SELECTION, MAX_MULTIPLES, MONTHS, amount, buildDrawColor, buildWord, cellText, chartPoints, heatCap, percentileText, periodLabel, presetYears,
  rangeLabel, resolveSelection, slotTicks, slotTitle, sortTableRows, tableColumns, tableRows, tickLabel, weekGroups,
  type Metric, type Point, type Selection, type TableCell, type TableSort, type TableView
} from '../lib/buildDraw'
import type { BuildDrawDataset, BuildDrawDescriptor, BuildDrawIndex, ColumnStats, PatternMonth } from '../types/buildDraw'

// Inventory build/draw seasonality (/seasonality): when stocks usually build or draw,
// and how the latest change compares. Every number comes from /api/inventory-intel/build_draw
// (inventory_intel/build_draw.py); this component only arranges it. Separate from the WTI price seasonality above.

const panel = 'min-w-0 rounded-xl border border-edge bg-panel p-4 lg:p-5'
const AVG: Record<string, { color: string; dash?: string }> = { '5Y': { color: '#3987e5' }, '10Y': { color: '#d95926', dash: '7 3' } }
const CURRENT = '#f1f5f9'
const YEAR_LINE = '#64748b'
const BUILD = 'rgba(55, 211, 154, 0.75)'
const DRAW = 'rgba(255, 107, 107, 0.75)'
// Freshness ids per dataset (config/data_sources.json); literal lists so the change-dot map can see them.
const FRESHNESS: Record<string, { sources: string[] }> = {
  eia_weekly: { sources: ['eia_weekly'] }, eia_petroleum: { sources: ['eia_petroleum'] },
  eurostat: { sources: ['eurostat'] }, jodi: { sources: ['jodi'] }
}
const METRICS: Array<{ value: Metric; label: string; title: string }> = [
  { value: 'change', label: 'Build/Draw', title: 'Change from the previous reporting period (positive = build)' },
  { value: 'level', label: 'Inventory level', title: 'Stock level by week or month of the year' },
  { value: 'deviation', label: 'vs Seasonal avg', title: 'Latest year\'s change minus the historical average for the same calendar period' }
]

export function InventoryBuildDraw() {
  const index = useApi(signal => api.buildDrawIndex(signal))
  return (
    <section id="inventory-build-draw" className="space-y-4 scroll-mt-20" aria-label="Inventory build/draw seasonality">
      <div className="border-t border-edge pt-6">
        <p className="text-[10px] uppercase tracking-wider text-accent-text">Inventories</p>
        <h2 className="text-xl font-semibold text-foreground">Inventory build/draw seasonality</h2>
        <p className="mt-1 max-w-4xl text-sm text-muted">
          When crude and product stocks usually build or draw through the year, and whether the latest change is seasonally unusual.
          Each chart is one stored stock series in its own geography, unit and frequency; sources are never added together.
          Separate from the price seasonality above.
        </p>
      </div>
      {index.loading ? <LoadingState /> : index.error ? <ErrorState message={index.error} /> : index.data ? <BuildDrawView index={index.data} /> : null}
    </section>
  )
}

function BuildDrawView({ index }: { index: BuildDrawIndex }) {
  const [wanted, setWanted] = useState<Selection>(DEFAULT_SELECTION)
  const r = useMemo(() => resolveSelection(index, wanted), [index, wanted])
  const set = (patch: Partial<Selection>) => setWanted({ ...r.selection, ...patch })
  const countries = r.geographies.filter(g => g.group === 'country')
  const others = r.geographies.filter(g => g.group !== 'country')
  return (
    <>
      <div
        className={`${panel} grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-2 xl:grid-cols-[auto_auto_minmax(0,1fr)_auto]`}
        role="group"
        aria-label="Inventory selection"
      >
        <Control label="Frequency">
          <SegmentedControl
            label="Frequency"
            value={r.selection.frequency}
            options={r.frequencies}
            onChange={frequency => set({ frequency })}
          />
        </Control>
        <Control label="Source">
          <SegmentedControl
            label="Source"
            value={r.selection.source}
            options={r.sources}
            onChange={source => set({ source })}
          />
        </Control>
        <Control label="Geography">
          <select
            aria-label="Geography"
            className="w-full rounded border border-edge bg-ink px-2 py-1.5 text-xs text-foreground sm:max-w-xs"
            value={r.selection.geography}
            onChange={e => set({ geography: e.target.value })}
          >
            {others.map(g => <option key={g.value} value={g.value}>{g.label}</option>)}
            {countries.length ? <optgroup label={`Countries (JODI, ${countries.length})`}>
              {countries.map(g => <option
                key={g.value}
                value={g.value}
              >
                {g.label}
              </option>)}
            </optgroup> : null}
          </select>
        </Control>
        <Control label="Metric"><SegmentedControl label="Metric" value={r.selection.metric} options={METRICS} onChange={metric => set({ metric })} /></Control>
        <div className="sm:col-span-2 xl:col-span-4">
          <Control label="Product">
            <SegmentedControl
              label="Product"
              value={r.selection.product}
              options={r.products}
              onChange={product => set({ product })}
            />
          </Control>
        </div>
      </div>
      {r.datasets.length === 1 ? <SingleDataset key={r.datasets[0].id} id={r.datasets[0].id} metric={r.selection.metric} />
        : r.datasets.length > 1 ? <Multiples
          datasets={r.datasets}
          metric={r.selection.metric}
          onOpen={d => set({
            geography: d.geography,
            source: d.source
          })}
        />
          : <p className={`${panel} text-sm text-muted`}>No stored dataset matches this selection.</p>}
      <Coverage index={index} />
    </>
  )
}

function Control({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="min-w-0"><p className="mb-1 text-[10px] uppercase tracking-wider text-muted">{label}</p>{children}</div>
}

// Single dataset -----------------------------------------------------------------------------------------------------
function SingleDataset({ id, metric }: { id: string; metric: Metric }) {
  const loaded = useApi(signal => api.buildDraw(id, signal), [id])
  if (loaded.loading) return <LoadingState />
  if (loaded.error) return <ErrorState message={loaded.error} />
  return loaded.data ? <DatasetView ds={loaded.data} metric={metric} /> : null
}

function DatasetView({ ds, metric }: { ds: BuildDrawDataset; metric: Metric }) {
  const available = ds.windows.filter(w => w.available).map(w => w.key)
  const [averages, setAverages] = useState<string[]>(available)
  const [showBand, setShowBand] = useState(true)
  const [years, setYears] = useState<number[]>(() => presetYears(ds, 1))
  const [windowKey, setWindowKey] = useState<string>(available.includes(ds.default_window) ? ds.default_window : available[0] ?? ds.default_window)
  const bandWindow = ds.windows.find(w => w.available && w.change?.lo.some(v => v != null))?.key ?? null
  const points = useMemo(() => chartPoints(ds, { metric, averages, band: showBand ? bandWindow : null, years, window: windowKey }),
    [ds, metric, averages, showBand, bandWindow, years, windowKey])
  const pastYears = ds.years.map(y => y.year).filter(y => y < ds.current_year).reverse()
  const toggleAvg = (k: string) => setAverages(list => list.includes(k) ? list.filter(x => x !== k) : [...list, k])
  const [lo, hi] = ds.band_percentiles
  const title = metric === 'change' ? `${ds.label}: ${ds.frequency} build (+) / draw (−)` : metric === 'level' ? `${ds.label}: inventory level` : `${ds.label}: ${ds.current_year} change minus the ${windowKey} seasonal average`
  return (
    <>
      <section className={panel} aria-label="Inventory seasonal chart">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="font-semibold text-foreground">{title}</h3>
          <p className="text-[11px] text-muted">{ds.source} · {ds.change_unit} · {ds.first?.slice(0, 7)} → {ds.last}</p>
        </div>
        <div className="mt-3 flex flex-wrap gap-2 text-xs" role="group" aria-label="Chart series">
          {metric === 'deviation' ? (
            <SegmentedControl
              label="Seasonal average"
              value={windowKey}
              onChange={setWindowKey}
              options={ds.windows.map(w => ({
                value: w.key,
                label: `vs ${w.key} avg (${w.first}–${w.last})`,
                disabled: !w.available,
                title: w.reason ?? `${w.years_used.length} years`
              }))}
            />
          ) : <>
            {ds.windows.map(w => (
              <Toggle
                key={w.key}
                on={averages.includes(w.key)}
                disabled={!w.available}
                onClick={() => toggleAvg(w.key)}
                title={w.available ? `Average of ${w.years_used.join(', ')}${w.years_missing.length ? `; ${w.years_missing.join(', ')} lack coverage` : ''}` : w.reason ?? ''}
              >
                <svg
                  width="22"
                  height="6"
                  aria-hidden
                >
                  <line
                    x1="0"
                    y1="3"
                    x2="22"
                    y2="3"
                    stroke={AVG[w.key]?.color ?? '#94a3b8'}
                    strokeWidth="2"
                    strokeDasharray={AVG[w.key]?.dash}
                  />
                </svg>
                {w.key} avg{w.available ? ` (${w.first}–${w.last}${w.years_missing.length ? `, ${w.years_used.length} yrs` : ''})` : ''}
              </Toggle>
            ))}
            <Toggle
              on={showBand && bandWindow != null}
              disabled={bandWindow == null}
              onClick={() => setShowBand(v => !v)}
              title={bandWindow ? `${lo}th–${hi}th percentile of the ${bandWindow} years at each ${ds.frequency === 'weekly' ? 'week' : 'month'}` : 'Needs at least 8 years per period'}
            >
              <i className="inline-block h-2.5 w-5 rounded-sm bg-muted/30" aria-hidden />{lo}–{hi}th pct{bandWindow ? ` · ${bandWindow}` : ''}
            </Toggle>
            <details className="relative" data-print-closed>
              <summary className="cursor-pointer list-none rounded-md border border-edge px-2.5 py-1 text-muted hover:text-foreground [&::-webkit-details-marker]:hidden">
                Years{years.length ? ` (${years.length})` : ''} ▾
              </summary>
              <div className="absolute left-0 z-20 mt-1 w-72 max-w-[calc(100vw-3rem)] rounded-lg border border-edge bg-panel p-2 shadow-panel">
                <div className="mb-1 flex flex-wrap gap-2 text-[10px] text-muted">
                  <span>Gray lines · {ds.current_year} is always drawn</span>
                  <button type="button" className="hover:text-accent-text" onClick={() => setYears(presetYears(ds, 5))}>Last 5</button>
                  <button type="button" className="hover:text-accent-text" onClick={() => setYears(presetYears(ds, 10))}>Last 10</button>
                  <button type="button" className="hover:text-accent-text" onClick={() => setYears([])}>Clear</button>
                </div>
                <div className="grid max-h-56 grid-cols-4 gap-1 overflow-y-auto">
                  {pastYears.map(y => {
                    const row = ds.years.find(r => r.year === y)!
                    return (
                      <label
                        key={y}
                        className="flex items-center gap-1 text-[11px] text-subtle"
                        title={row.coverage < 0.8 ? `${Math.round(row.coverage * 100)}% of periods have a change` : undefined}
                      >
                        <input
                          type="checkbox"
                          checked={years.includes(y)}
                          onChange={() => setYears(list => list.includes(y) ? list.filter(v => v !== y) : [
                            ...list,
                            y
                          ].sort())}
                        />
                        {y}
                        {row.coverage < 0.8 ? '*' : ''}
                      </label>
                    )
                  })}
                </div>
                <p className="mt-1 text-[10px] text-muted">* partial year; drawn only where data exist</p>
              </div>
            </details>
          </>}
        </div>
        <div className="mt-3 h-[320px] sm:h-[400px]">
          <SeasonChart ds={ds} points={points} metric={metric} averages={averages} years={years} band={showBand ? bandWindow : null} windowKey={windowKey} />
        </div>
        <ChartNote ds={ds} metric={metric} />
        <DataFreshness sources={FRESHNESS[ds.freshness]?.sources ?? []} dataThrough={ds.last ?? undefined} className="mt-2" />
      </section>
      <Summary ds={ds} windowKey={windowKey} setWindowKey={setWindowKey} />
      <HeatTableView ds={ds} windowKey={windowKey} setWindowKey={setWindowKey} />
      <Pattern ds={ds} />
      <DatasetNotes ds={ds} />
    </>
  )
}

function Toggle({ on, disabled, onClick, title, children }: {
  on: boolean;
  disabled?: boolean;
  onClick: () => void;
  title?: string;
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      aria-pressed={on}
      disabled={disabled}
      onClick={onClick}
      title={title}
      className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1 ${on ? 'border-line bg-hover text-foreground' : 'border-edge text-muted hover:text-foreground'} disabled:cursor-not-allowed disabled:opacity-40`}
    >
      {children}
    </button>
  )
}

function SeasonChart({ ds, points, metric, averages, years, band, windowKey, compact = false }: {
  ds: BuildDrawDataset; points: Point[]; metric: Metric; averages: string[]; years: number[]; band: string | null; windowKey: string; compact?: boolean
}) {
  const unit = ds.unit
  const fmtAxis = (v: number) => unit === 'kt' ? Number(v).toLocaleString(
    'en-US',
    { maximumFractionDigits: 0 }
  ) : Number(v).toFixed(Number.isInteger(Number(v)) || Math.abs(Number(v)) >= 10 ? 0 : 1)
  const latestSlot = metric === 'level' || metric === 'change' ? ds.latest.slot : null
  const series: RowSeries<Point>[] = metric === 'deviation' ? [
    { id: 'deviation', value: 'deviation', label: 'Deviation', kind: 'bar', maxBarWidth: 16,
      bars: row => ({ fill: Number(row.deviation ?? 0) >= 0 ? BUILD : DRAW }) },
    ...(!compact ? [{ id: 'ytd_deviation', value: 'ytd_deviation', label: 'Year to date vs average', axis: 'right' as const, color: '#f5b942', width: 2 }] : []),
  ] : [
    ...(band ? [{ id: 'band', value: 'band', label: 'Historical band', kind: 'area' as const, fill: '#94a3b8', fillOpacity: 0.16 }] : []),
    ...years.filter(y => y !== ds.current_year).map(y => ({ id: `y${y}`, value: `y${y}`, label: String(y), color: YEAR_LINE, width: 1 })),
    ...averages.map(k => ({
      id: `avg_${k}`, value: `avg_${k}`, label: `${k} average`,
      color: AVG[k]?.color ?? '#94a3b8', width: 2, dash: parseChartDash(AVG[k]?.dash),
    })),
    metric === 'change' ? {
      id: 'current', value: 'current', label: String(ds.current_year), kind: 'bar', maxBarWidth: 16,
      bars: row => ({ fill: Number(row.current ?? 0) >= 0 ? BUILD : DRAW }),
    } : { id: 'current', value: 'current', label: String(ds.current_year), color: CURRENT, width: 2.75 },
  ]
  return (
    <RowsChart
      rows={points}
      height={'100%'}
      x={{ kind: 'category', value: 'slot', tick: v => tickLabel(ds, Number(v)), ticks: slotTicks(ds) }}
      formatAxis={{ left: fmtAxis, right: fmtAxis }}
      domain={{ left: metric === 'level' ? ['auto', 'auto'] : undefined }}
      legend={false}
      references={[...(metric !== 'level' ? [{ value: 0, color: 'rgb(var(--color-muted))', label: '' }] : [])]}
      vertical={[
        ...(latestSlot && !compact ? [{ at: latestSlot, color: '#f5b942', dash: parseChartDash('3 3'), label: '' }] : []),
      ]}
      series={series}
      tooltip={(row, _label, entries) => (
        <PointTooltip
          ds={ds}
          metric={metric}
          windowKey={windowKey}
          band={band}
          active
          payload={rowTooltipEntries(row, entries)}
        />
      )}
    />
  )
}

function PointTooltip({ active, payload, ds, metric, windowKey, band }: {
  active?: boolean;
  payload?: Array<{ payload: Point }>;
  ds: BuildDrawDataset;
  metric: Metric;
  windowKey: string;
  band: string | null
}) {
  const p = active ? payload?.[0]?.payload : null
  if (!p) return null
  const u = ds.unit
  const rows: Array<[string, string, string | undefined]> = []
  if (metric === 'deviation') {
    rows.push([`${ds.current_year} change − ${windowKey} avg`, amount(p.deviation as number | null, u), undefined])
    rows.push(['Year to date vs avg', amount(p.ytd_deviation as number | null, u), '#f5b942'])
  } else {
    const signed = metric === 'change'
    rows.push([`${ds.current_year}`, amount(p.current as number | null, u, signed), CURRENT])
    for (const k of Object.keys(AVG)) if (`avg_${k}` in p) rows.push([`${k} avg`, amount(p[`avg_${k}`] as number | null, u, signed), AVG[k].color])
    if (Array.isArray(p.band) && band) rows.push([
      `${ds.band_percentiles[0]}–${ds.band_percentiles[1]}th pct (${band})`,
      `${amount(
        p.band[0],
        u,
        signed
      )} … ${amount(
        p.band[1],
        u,
        signed
      )}`,
      undefined
    ])
    for (const [k, v] of Object.entries(p)) if (/^y\d{4}$/.test(k)) rows.push([k.slice(1), amount(v as number | null, u, signed), YEAR_LINE])
  }
  return (
    <div className="max-w-xs rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="mb-1 font-semibold text-foreground">{slotTitle(ds, p.slot)}</p>
      {rows.map(([label, value, color]) => (
        <p key={label} className="flex justify-between gap-4">
          <span>{color ? <i className="mr-1.5 inline-block h-0 w-3 align-middle" style={{ borderTop: `2px solid ${color}` }} /> : null}{label}</span>
          <b className="font-mono">{value}</b>
        </p>
      ))}
      {ds.frequency === 'weekly' && p.slot === 53 ? <p className="mt-1 text-[10px] text-muted">Week 53 exists only in years with 53 week endings.</p> : null}
    </div>
  )
}

function ChartNote({ ds, metric }: { ds: BuildDrawDataset; metric: Metric }) {
  const period = ds.frequency === 'weekly' ? 'week' : 'month'
  return (
    <p className="mt-2 text-[11px] leading-5 text-muted">
      {metric === 'change' ? <>Bars: {ds.current_year} change from the previous {period} (green build, red draw). </>
        : metric === 'level' ? <>White: {ds.current_year} stock level ({ds.unit_label}). </>
          : <>Bars: {ds.current_year} change minus the average change for the same {period}; amber line (right axis): year-to-date change minus the average year-to-date change. </>}
      {ds.frequency === 'weekly' ? 'Week n = the n-th week ending in the calendar year (Jan–Dec ticks are approximate). ' : ''}
      Averages use the N calendar years before {ds.current_year}; a {period} needs {ds.windows[0]?.min_years} of 5 or {ds.windows[1]?.min_years} of 10 years. A change across a missing {period} is left blank, never zero.
      {metric !== 'deviation' ? ` Amber dashed line: the latest ${period}.` : ''}
    </p>
  )
}

// Summary --------------------------------------------------------------------------------------------------------------
function Summary({ ds, windowKey, setWindowKey }: { ds: BuildDrawDataset; windowKey: string; setWindowKey: (k: string) => void }) {
  const l = ds.latest
  const w = l.windows[windowKey]
  const u = ds.unit
  const period = ds.frequency === 'weekly' ? 'week' : 'month'
  const pctWindow = Object.entries(l.windows).find(([, x]) => x.available && x.percentile != null)
  const pctReason = Object.values(l.windows).map(x => x.percentile_reason).find(Boolean)
  const diffColor = (v: number | null | undefined) => v == null ? '' : v > 0 ? 'text-positive' : v < 0 ? 'text-negative' : ''
  return (
    <section className={panel} aria-label="Latest change against the season">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-foreground">Latest {period}: {periodLabel(ds)}</h3>
        <SegmentedControl label="Compare with" value={windowKey} onChange={setWindowKey}
          options={ds.windows.map(x => ({ value: x.key, label: `vs ${x.key}`, disabled: !x.available, title: x.reason ?? `${x.first}–${x.last}` }))} />
      </div>
      <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
        <Card label={`${ds.current_year} ${period} change`}>
          <p className={`font-mono text-lg font-semibold ${diffColor(l.change)}`}>{amount(l.change, u)}</p>
          <p className="text-[10px] text-muted">{l.change == null ? l.change_reason : `${buildWord(l.change)} · level ${amount(l.level, u, false)}`}</p>
        </Card>
        <Card label={`${windowKey} average, same ${period}`}>
          <p className="font-mono text-lg font-semibold text-foreground">{w?.available ? amount(w.mean, u) : '—'}</p>
          <p className="text-[10px] text-muted">
            {!w?.available ? w?.reason : w.mean == null ? w.mean_reason : `n=${w.n} years · usually a ${buildWord(w.mean)}`}
          </p>
        </Card>
        <Card label={`Difference vs ${windowKey} average`}>
          <p className={`font-mono text-lg font-semibold ${diffColor(w?.difference)}`}>{amount(w?.difference, u)}</p>
          <p className="text-[10px] text-muted">
            {w?.difference == null ? 'needs both values' : w.difference > 0 ? 'more build / less draw than usual' : w.difference < 0 ? 'more draw / less build than usual' : 'in line with the average'}
          </p>
        </Card>
        <Card label={`Historical percentile${pctWindow ? ` (${pctWindow[0]})` : ''}`}>
          <p className="font-mono text-lg font-semibold text-foreground">{pctWindow ? percentileText(pctWindow[1].percentile) : '—'}</p>
          <p className="text-[10px] text-muted">
            {pctWindow ? `of ${pctWindow[1].n} same-${period} changes; 0 = largest draw` : pctReason ?? 'not enough history'}
          </p>
        </Card>
        <Card label={`Year to date vs ${windowKey} average`}>
          <p className={`font-mono text-lg font-semibold ${diffColor(w?.ytd_difference)}`}>{amount(w?.ytd_difference, u)}</p>
          <p className="text-[10px] text-muted">{ds.current_year} YTD {amount(l.ytd, u)} · avg {amount(w?.ytd_mean, u)}</p>
        </Card>
      </div>
    </section>
  )
}

function Card({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2">
    <p className="text-[10px] uppercase tracking-wider text-muted">
      {label}
    </p>
    {children}
  </div>
}

// Heat table -------------------------------------------------------------------------------------------------------------
// Like the WTI monthly-returns table above: one row per year, one column per week or month plus the year total, green
// builds and red draws, statistics of the selected window underneath. Values come from the API; missing stays "—".
function HeatTableView({ ds, windowKey, setWindowKey }: { ds: BuildDrawDataset; windowKey: string; setWindowKey: (k: string) => void }) {
  const [view, setView] = useState<TableView>(ds.frequency)
  const [rowsMode, setRowsMode] = useState<string>('window')
  const [sort, setSort] = useState<TableSort>({ key: 'year', desc: true })
  const u = ds.unit
  const rows = useMemo(() => tableRows(ds, view, rowsMode === 'window' ? windowKey : 'all'), [ds, view, rowsMode, windowKey])
  const columns = tableColumns(view, rows)
  const sorted = sortTableRows(rows, sort, ds.current_year)
  const stats: ColumnStats | undefined = ds.table.stats[view][windowKey]
  const deviation = ds.table.deviation[view][windowKey]
  const history = rows.filter(r => r.year !== ds.current_year)
  const cap = heatCap(history.flatMap(r => r.cells.filter(c => c.status === 'complete').map(c => c.value)))
  const totalCap = heatCap(history.map(r => r.total.status === 'complete' ? r.total.value : null))
  const win = ds.windows.find(w => w.key === windowKey)
  const periodUnit = view === 'weekly' ? `${u}/week` : `${u}/month`
  const colLabel = (i: number) => view === 'weekly' ? `W${i + 1}` : MONTHS[i]
  const colTitle = (i: number) => view === 'weekly' ? slotTitle(ds, i + 1) : MONTHS[i]
  const header = (label: string, key: TableSort['key'], title?: string, extra = '') => {
    const on = sort.key === key
    return (
      <th key={String(key)} scope="col" title={title} aria-sort={on ? (sort.desc ? 'descending' : 'ascending') : 'none'}
        className={`px-1 py-1.5 font-medium ${key === 'year' ? 'sticky left-0 z-10 bg-panel text-left' : 'text-right'} ${extra}`}>
        <button
          type="button"
          className={`whitespace-nowrap ${on ? 'text-accent-text' : 'hover:text-foreground'}`}
          onClick={() => setSort(s => ({
            key,
            desc: s.key === key ? !s.desc : true
          }))}
        >
          {label}{on ? (sort.desc ? ' ↓' : ' ↑') : ''}
        </button>
      </th>
    )
  }
  const cellTitle = (year: number, i: number | 'total', c: TableCell) => {
    const where = i === 'total' ? `${year} year` : `${year} ${colTitle(i as number)}`
    if (c.value == null) return `${where}: no ${i === 'total' ? 'year-end' : view === 'weekly' ? 'weekly change (week or the previous week not reported)' : 'month-end level for this month or the previous one'}`
    const span = c.weeks ? ` over ${c.weeks} weeks` : ''
    return `${where}: ${amount(c.value, u)} ${buildWord(c.value)}${span}${c.status === 'provisional' ? ' (in progress, not in the statistics)' : ''}`
  }
  const cell = (year: number, i: number | 'total', c: TableCell, current: boolean) => {
    const total = i === 'total'
    const provisional = c.status === 'provisional'
    return (
      <td
        key={String(i)}
        title={cellTitle(year, i, c)}
        className={`px-1 py-1 text-right font-mono tabular-nums ${total ? 'border-l border-edge font-semibold' : ''} ${provisional ? 'italic outline-dashed outline-1 -outline-offset-2 outline-amber/80' : ''} ${c.value == null ? 'text-muted' : current ? 'text-foreground' : ''}`}
        style={{ background: buildDrawColor(c.value, total ? totalCap : cap) }}
      >
        {c.value == null ? (total ? '—' : '·') : cellText(c.value, u)}
      </td>
    )
  }
  const pctText = (v: number | null | undefined) => v == null ? '—' : `${Math.round(v * 100)}%`
  const statRows: Array<[string, (i: number) => { text: string; color?: number | null; title?: string }]> = stats ? [
    ['Average', i => ({ text: cellText(stats.mean[i], u), color: stats.mean[i] })],
    ['Median', i => ({ text: cellText(stats.median[i], u), color: stats.median[i] })],
    ['Builds', i => ({ text: pctText(stats.build_share[i]), title: 'share of years with a build' })],
    ['Draws', i => ({ text: pctText(stats.draw_share[i]), title: 'share of years with a draw' })],
    [
      'Largest build',
      i => ({
        text: cellText(
          stats.largest_build[i]?.value,
          u
        ),
        color: stats.largest_build[i]?.value,
        title: stats.largest_build[i] ? `${stats.largest_build[i]!.year}` : 'no build in the window'
      })
    ],
    [
      'Largest draw',
      i => ({
        text: cellText(
          stats.largest_draw[i]?.value,
          u
        ),
        color: stats.largest_draw[i]?.value,
        title: stats.largest_draw[i] ? `${stats.largest_draw[i]!.year}` : 'no draw in the window'
      })
    ],
    ['N', i => ({ text: String(stats.n[i]), title: `years with a value (average needs ${win?.min_years})` })]
  ] : []
  const totalIndex = view === 'weekly' ? 53 : 12
  return (
    <section className={panel} aria-label="Builds and draws table">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-foreground">{view === 'weekly' ? 'Weekly' : 'Monthly'} builds and draws · {ds.label} ({periodUnit})</h3>
        <div className="flex flex-wrap gap-2">
          <SegmentedControl
            label="Table period"
            value={view}
            onChange={setView}
            options={[
              {
                value: 'weekly',
                label: 'Weekly',
                disabled: ds.frequency !== 'weekly',
                title: ds.frequency !== 'weekly' ? 'This dataset is reported monthly' : undefined
              },
              {
                value: 'monthly',
                label: 'Monthly'
              }
            ]}
          />
          <SegmentedControl label="Statistics window" value={windowKey} onChange={setWindowKey}
            options={ds.windows.map(w => ({ value: w.key, label: `${w.key} stats`, disabled: !w.available, title: w.reason ?? `${w.first}–${w.last}` }))} />
          <SegmentedControl label="Rows" value={rowsMode} onChange={setRowsMode}
            options={[{ value: 'window', label: `${windowKey} years` }, { value: 'all', label: `All years (${ds.years.length})` }]} />
        </div>
      </div>
      <div className="mt-3 overflow-x-auto">
        <table className={`w-full border-separate border-spacing-0 text-[11px] text-foreground ${view === 'weekly' ? 'min-w-[2300px] text-[10px]' : 'min-w-[860px]'}`}>
          <thead className="text-muted">
            {view === 'weekly' ? (
              <tr>
                <th className="sticky left-0 z-10 bg-panel" />
                {weekGroups(
                  ds,
                  columns.length
                ).map(g => <th
                  key={g.label}
                  colSpan={g.span}
                  className="border-l border-edge/50 px-1 text-left text-[10px] font-medium uppercase tracking-wider"
                >
                  {g.label}
                </th>)}
                <th className="border-l border-edge" />
              </tr>
            ) : null}
            <tr>
              {header('Year', 'year')}
              {columns.map(i => header(colLabel(i), i, colTitle(i)))}
              {header('Year', 'total', 'Change from the previous year-end; current year: year to date', 'border-l border-edge')}
            </tr>
          </thead>
          <tbody>
            {sorted.map(r => {
              const current = r.year === ds.current_year
              return (
                <tr key={r.year}>
                  <th
                    scope="row"
                    className={`sticky left-0 z-10 whitespace-nowrap bg-panel px-2 py-1 text-left font-medium ${current ? 'text-amber' : 'text-subtle'}`}
                  >
                    {r.year}{current ? <span className="ml-1 text-[9px] font-normal uppercase tracking-wider">YTD</span> : null}
                  </th>
                  {columns.map(i => cell(r.year, i, r.cells[i], current))}
                  {cell(r.year, 'total', r.total, current)}
                </tr>
              )
            })}
          </tbody>
          <tfoot>
            <tr><td colSpan={columns.length + 2} className="h-2 border-b border-edge" /></tr>
            {stats ? statRows.map(([label, get]) => (
              <tr key={label}>
                <th scope="row" className="sticky left-0 z-10 whitespace-nowrap bg-panel px-2 py-1 text-left font-medium text-subtle">{label}</th>
                {[...columns, totalIndex].map(i => {
                  const v = get(i)
                  return <td key={i} title={v.title} className={`px-1 py-1 text-right font-mono tabular-nums ${i === totalIndex ? 'border-l border-edge' : ''}`}
                    style={{ background: v.color !== undefined ? buildDrawColor(v.color, i === totalIndex ? totalCap : cap) : undefined }}>{v.text}</td>
                })}
              </tr>
            )) : <tr><td colSpan={columns.length + 2} className="px-2 py-2 text-muted">{win?.reason ?? 'No statistics for this window.'}</td></tr>}
            {deviation ? (
              <tr className="text-amber">
                <th scope="row" className="sticky left-0 z-10 whitespace-nowrap bg-panel px-2 py-1 text-left font-medium">{ds.current_year} vs avg</th>
                {columns.map(i => <td
                  key={i}
                  className="px-1 py-1 text-right font-mono tabular-nums"
                  title="current year's change minus the window average (complete periods only)"
                  style={{ background: buildDrawColor(deviation[i], cap) }}
                >{cellText(deviation[i], u)}</td>)}
                <td
                  className="border-l border-edge px-1 py-1 text-right font-mono tabular-nums"
                  title="year to date minus the average year to date at the latest period"
                  style={{ background: buildDrawColor(
                      ds.latest.windows[windowKey]?.ytd_difference,
                      totalCap
                    ) }}
                >
                  {cellText(
                    ds.latest.windows[windowKey]?.ytd_difference,
                    u
                  )}
                </td>
              </tr>
            ) : null}
          </tfoot>
        </table>
      </div>
      <p className="mt-2 text-[11px] leading-5 text-muted">
        {view === 'weekly' ? 'Week n = the n-th week ending of the year; cells are the change from the previous week. ' : `Month = ${ds.table.month_basis}. `}
        Year = change from the previous year-end ({ds.current_year}: year to date). Green build, red draw; colour saturates at the 90th percentile of the shown history.
        {' '}<span className="rounded border border-dashed border-amber/70 px-1 text-amber">dashed</span> = period in progress, not in the statistics;
        {' '}<span className="text-muted">· / —</span> = not reported (never zero). Statistics: {win ? `${win.key} = ${win.first}–${win.last}` : windowKey}; average and median need {win?.min_years} years.
        Click a column to sort; {ds.current_year} stays on top.
      </p>
    </section>
  )
}

// Typical months -------------------------------------------------------------------------------------------------------
function Pattern({ ds }: { ds: BuildDrawDataset }) {
  const p = ds.pattern
  if (!p.available) return <p className={`${panel} text-sm text-muted`}>Typical build/draw months: {p.reason}</p>
  const unit = ds.frequency === 'weekly' ? `${ds.unit}/week` : `${ds.unit}/month`
  const color = (m: PatternMonth) => m.class === 'build' ? 'bg-positive/25 border-positive/50' : m.class === 'draw' ? 'bg-negative/25 border-negative/50' : 'border-edge'
  return (
    <section className={panel} aria-label="Typical build and draw months">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="font-semibold text-foreground">Typical build/draw months · {p.window} {p.years?.[0]}–{p.years?.at(-1)}</h3>
        <p className="text-[11px] text-muted">{p.unit_basis} ({unit})</p>
      </div>
      {p.declared ? (
        <p className="mt-2 text-sm text-foreground">
          Usually builds: <b className="text-positive">{p.builds.length ? p.builds.map(rangeLabel).join(', ') : 'no month qualifies'}</b>
          <span className="text-muted"> · </span>
          Usually draws: <b className="text-negative">{p.draws.length ? p.draws.map(rangeLabel).join(', ') : 'no month qualifies'}</b>
        </p>
      ) : <p className="mt-2 text-[11px] text-amber">{p.reason}</p>}
      <div className="mt-3 grid grid-cols-4 gap-1.5 sm:grid-cols-6 xl:grid-cols-12">
        {p.months.map(m => (
          <div
            key={m.month}
            className={`rounded border px-1.5 py-1 text-center ${color(m)}`}
            title={`${m.label}: mean ${amount(
              m.mean,
              unit
            )}, median ${amount(
              m.median,
              unit
            )}, ${m.build_share == null ? '—' : Math.round(m.build_share * 100)}% of ${m.n} years built${m.current != null ? `; ${ds.current_year}: ${amount(
              m.current,
              unit
            )}` : ''}`}
          >
            <p className="text-[10px] uppercase tracking-wider text-muted">{m.label}</p>
            <p className="font-mono text-xs font-semibold text-foreground">{amount(m.mean, ds.unit).replace(` ${ds.unit}`, '')}</p>
            <p className="text-[10px] text-muted">{m.build_share == null ? '—' : `${Math.round(m.build_share * 100)}% up`} · n{m.n}</p>
            <p className="font-mono text-[10px] text-muted">
              {m.current != null ? `${String(ds.current_year).slice(2)}: ${amount(
                m.current,
                ds.unit
              ).replace(
                ` ${ds.unit}`,
                ''
              )}` : ' '}
            </p>
          </div>
        ))}
      </div>
      <p className="mt-2 text-[11px] leading-5 text-muted">
        A month is called a build (draw) month only when the 10-year window is available, at least {Math.round((p.share ?? 0.7) * 100)}% of its years agree in sign and the mean has that sign;
        otherwise it is mixed. Weekly data: a month counts only in years where every week ending in it is reported. Last row: {ds.current_year} so far (complete months only).
      </p>
    </section>
  )
}

function DatasetNotes({ ds }: { ds: BuildDrawDataset }) {
  return (
    <details className={`${panel} text-[11px] leading-5 text-muted`}>
      <summary className="cursor-pointer text-xs font-medium text-subtle">Definition, coverage and data quality · {ds.label}</summary>
      <ul className="mt-2 list-disc space-y-1 pl-4">
        <li>{ds.scope}</li>
        <li>Source: {ds.source_url ? <a
          className="text-accent-text hover:underline"
          href={ds.source_url}
          target="_blank"
          rel="noreferrer"
        >
          {ds.source}
        </a> : ds.source} · {ds.frequency} · {ds.unit_label} · {ds.observations.toLocaleString()} observations {ds.first} → {ds.last}</li>
        <li>
          {ds.gaps.count ? `${ds.gaps.count} reporting period(s) missing in the history (${ds.gaps.in_windows} inside the last 10 years${ds.gaps.recent.length ? `; latest: ${ds.gaps.recent.join(', ')}` : ''}). Changes next to them are blank.` : 'No missing reporting period between the first and latest observation.'}
        </li>
        <li>Data age: {ds.freshness.age_days} days since the end of the latest period{ds.freshness.stale ? <b className="text-amber"> (older than the usual {ds.freshness.stale_after_days}-day lag)</b> : ` (usual lag up to ${ds.freshness.stale_after_days} days)`}.</li>
        {ds.windows.filter(w => w.years_missing.length).map(w => <li key={w.key}>{w.key}: {w.years_missing.join(', ')} lack coverage and are left out{w.available ? '' : ` — ${w.reason}`}.</li>)}
        {ds.notes.map(n => <li key={n}>{n}</li>)}
      </ul>
    </details>
  )
}

// Small multiples --------------------------------------------------------------------------------------------------------
function Multiples({ datasets, metric, onOpen }: { datasets: BuildDrawDescriptor[]; metric: Metric; onOpen: (d: BuildDrawDescriptor) => void }) {
  const shown = datasets.slice(0, MAX_MULTIPLES)
  return (
    <section aria-label="Inventory datasets side by side">
      <p className="mb-2 text-[11px] text-muted">
        {datasets.length} separate datasets, each on its own scale and unit; they are never added together.
        {datasets.some(d => d.geography_group === 'us_region') ? ' Cushing is part of PADD 2, and PADD 2 and 3 are part of the US total.' : ''}
        {datasets.length > shown.length ? ` Showing the first ${shown.length}.` : ''} Open one for years, percentiles and typical months.
      </p>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {shown.map(d => <MultipleCard key={d.id} d={d} metric={metric} onOpen={() => onOpen(d)} />)}
      </div>
    </section>
  )
}

function MultipleCard({ d, metric, onOpen }: { d: BuildDrawDescriptor; metric: Metric; onOpen: () => void }) {
  const loaded = useApi(signal => api.buildDraw(d.id, signal), [d.id])
  const ds = loaded.data
  const windowKey = ds?.windows.find(w => w.key === ds.default_window && w.available)?.key ?? ds?.windows.find(w => w.available)?.key ?? '5Y'
  const band = ds?.windows.find(w => w.available && w.change?.lo.some(v => v != null))?.key ?? null
  const points = useMemo(() => ds ? chartPoints(ds, { metric, averages: [windowKey], band, years: [], window: windowKey }) : [], [ds, metric, windowKey, band])
  const lw = ds?.latest.windows[windowKey]
  return (
    <article className={`${panel} !p-3`}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="truncate text-sm font-semibold text-foreground" title={d.scope}>{d.label}</h3>
          <p className="text-[10px] text-muted">{d.source} · {d.frequency} · {d.unit_label}</p>
        </div>
        <button type="button" onClick={onOpen} className="shrink-0 rounded border border-edge px-2 py-0.5 text-[11px] text-muted hover:text-accent-text">Open</button>
      </div>
      {loaded.loading ? <p className="py-12 text-center text-xs text-muted">Loading…</p> : loaded.error ? <p className="py-6 text-xs text-negative">
        {loaded.error}
      </p> : ds ? <>
        <p className="mt-1 text-[11px] text-subtle">
          {periodLabel(ds)}: <b className={`font-mono ${(ds.latest.change ?? 0) > 0 ? 'text-positive' : (ds.latest.change ?? 0) < 0 ? 'text-negative' : ''}`}>
            {amount(
              ds.latest.change,
              ds.unit
            )}
          </b>
          {lw?.available ? <span className="text-muted"> · {windowKey} avg {amount(lw.mean, ds.unit)} · diff {amount(lw.difference, ds.unit)}</span> : null}
        </p>
        <div className="mt-1 h-40">
          <SeasonChart
            ds={ds}
            points={points}
            metric={metric}
            averages={metric === 'deviation' ? [] : [windowKey]}
            years={[]}
            band={metric === 'deviation' ? null : band}
            windowKey={windowKey}
            compact
          />
        </div>
        <DataFreshness sources={FRESHNESS[ds.freshness]?.sources ?? []} dataThrough={ds.last ?? undefined} className="mt-1" />
      </> : null}
    </article>
  )
}

// Coverage ---------------------------------------------------------------------------------------------------------------
function Coverage({ index }: { index: BuildDrawIndex }) {
  const products = new Map(index.products.map(p => [p.id, p.label]))
  const nonCountry = index.datasets.filter(d => d.geography_group !== 'country')
  const countries = index.datasets.filter(d => d.geography_group === 'country')
  const byProduct = new Map<string, string[]>()
  for (const d of countries) byProduct.set(d.product, [...(byProduct.get(d.product) ?? []), d.geography_label])
  return (
    <details className={`${panel} text-[11px] leading-5 text-muted`}>
      <summary className="cursor-pointer text-xs font-medium text-subtle">Supported datasets ({index.datasets.length}) and remaining gaps</summary>
      <div className="mt-3 overflow-x-auto">
        <table className="w-full min-w-[640px] text-left">
          <thead className="text-[10px] uppercase tracking-wider">
            <tr>
              <th className="py-1 pr-3">Source</th>
              <th className="pr-3">Geography</th>
              <th className="pr-3">Product</th>
              <th className="pr-3">Frequency</th>
              <th className="pr-3">Unit</th>
              <th>Coverage</th>
            </tr>
          </thead>
          <tbody className="text-subtle">
            {nonCountry.map(d => (
              <tr key={d.id} className="border-t border-edge/60" title={d.scope}>
                <td className="py-1 pr-3">
                  {d.source}
                </td>
                <td className="pr-3">
                  {d.geography_label}
                </td>
                <td className="pr-3">
                  {products.get(d.product) ?? d.product}
                </td>
                <td className="pr-3">{d.frequency}</td>
                <td className="pr-3">{d.unit_label}</td>
                <td className="font-mono">{d.first?.slice(0, 7)} → {d.last}</td>
              </tr>
            ))}
            {[...byProduct].map(([p, names]) => (
              <tr key={p} className="border-t border-edge/60">
                <td className="py-1 pr-3">JODI</td>
                <td
                  className="pr-3"
                  title={names.join(', ')}
                >{names.length} countries</td>
                <td className="pr-3">
                  {products.get(p) ?? p}
                </td>
                <td className="pr-3">monthly</td>
                <td className="pr-3">million barrels</td>
                <td>see the Geography list</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h4 className="mt-3 text-xs font-medium text-subtle">Not shown, and why</h4>
      <ul className="mt-1 list-disc space-y-1 pl-4">{index.gaps.map(g => <li key={g.scope}><b className="text-subtle">{g.scope}:</b> {g.reason}</li>)}</ul>
      <details className="mt-2">
        <summary className="cursor-pointer">JODI country series below the coverage rule ({index.jodi_unlisted.length})</summary>
        <p className="mt-1">Listed only with non-zero stocks in ≥ 80% of the months of the 5 years before the newest JODI year, and at most 12 months behind it.</p>
        <ul className="mt-1 max-h-60 list-disc overflow-y-auto pl-4">
          {index.jodi_unlisted.filter(u => u.country).map(u => <li key={`${u.country}-${u.product}`}>{u.name} · {products.get(u.product) ?? u.product}: {u.reason}</li>)}
        </ul>
      </details>
    </details>
  )
}

