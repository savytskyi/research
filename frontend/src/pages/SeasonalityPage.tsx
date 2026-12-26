import { useMemo, useState } from 'react'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { PageHeader } from '../components/PageHeader'
import { SegmentedControl } from '../components/Controls'
import { DataFreshness } from '../components/DataFreshness'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { Link } from 'react-router-dom'
import { panelPlacement, subjectPath } from '../config/navigation'
import {
  MONTHS, MONTH_CAP, NEUTRAL_BAND, WINDOW_KEYS, YEAR_CAP, cellTitle, chartPoints, heatColor, money, monthTicks, pct, share,
  pathLabel, pathShortfall, slotLabel, sortRows, windowLabel, windowRows, type ChartPoint, type SortState
} from '../lib/seasonality'
import type { MonthCell, Seasonality, SeasonalityComparison, SeasonalWindow, Stat, WindowKey, YearCell, YearRow } from '../types/seasonality'

// WTI (NYMEX CL) seasonality: calendar-day seasonal paths, a monthly-return
// heatmap and window statistics. Every number comes from /api/pricing/seasonality (pricing/seasonality.py); the
// browser only arranges it. Historical tendencies, not trading signals.

const panel = 'min-w-0 rounded-xl border border-edge bg-panel p-4 lg:p-5'
// Validated categorical order on the dark panel (adjacent CVD ΔE ≥ 8.4); dashes are the secondary encoding.
const LINE: Record<WindowKey, { color: string; dash?: string }> = {
  '5Y': { color: '#3987e5' }, '10Y': { color: '#d95926', dash: '7 3' }, '15Y': { color: '#199e70', dash: '2 3' },
  '30Y': { color: '#c98500', dash: '10 3 2 3' }, ALL: { color: '#d55181', dash: '4 4' }
}
const CURRENT = '#f1f5f9'
const YEAR_LINE = '#64748b'

export function SeasonalityPage() {
  const inventory = panelPlacement('inventory-build-draw')
  const loaded = useApi(signal => api.seasonality(signal))
  return (
    <div className="space-y-5">
      <PageHeader
        eyebrow="Pricing"
        title="WTI crude oil seasonality"
        subtitle="How NYMEX WTI (CL) front-contract futures have behaved by calendar month and through the year, from a roll-adjusted continuous series. Historical tendencies only: not a forecast and not a trading signal."
        sources={['ibkr_futures_history', 'pricing']}
        dataThrough={loaded.data?.data_through}
      />
      {loaded.loading ? <LoadingState /> : loaded.error ? <ErrorState message={loaded.error} /> : loaded.data ? <SeasonalityView data={loaded.data} /> : null}
      {inventory ? <p className="rounded-xl border border-edge bg-panel px-4 py-3 text-sm text-muted">Inventory build/draw seasonality is on <Link
        className="text-accent-text hover:underline"
        to={`${subjectPath(
          inventory.area,
          inventory.entry
        )}#${inventory.block.id}`}
      >
        {inventory.entry.label}
      </Link>.</p> : null}
    </div>
  )
}

function SeasonalityView({ data }: { data: Seasonality }) {
  const defaultKey = data.windows.find(w => w.key === '10Y' && w.available)?.key ?? data.windows.find(w => w.available)?.key ?? 'ALL'
  const [windowKey, setWindowKey] = useState<WindowKey>(defaultKey)
  const [exclude, setExclude] = useState<number | null>(null)
  const selected = data.windows.find(w => w.key === windowKey)!
  const comparisonLoad = useApi(signal => exclude == null ? Promise.resolve(null) : api.seasonalityExcluding(exclude, signal), [exclude])
  const comparison = exclude != null ? comparisonLoad.data : null
  const historicalYears = windowRows(data, selected).filter(r => r.year !== data.current_year).map(r => r.year)
  return (
    <>
      <div className="flex flex-wrap items-end gap-x-5 gap-y-3">
        <div>
          <p className="mb-1 text-[10px] uppercase tracking-wider text-muted">Historical window (table, statistics, band)</p>
          <SegmentedControl
            label="Historical window"
            value={windowKey}
            onChange={key => {
              setWindowKey(key)
              if (exclude != null && !windowRows(
                data,
                data.windows.find(w => w.key === key)!
              ).some(r => r.year === exclude && r.year !== data.current_year)) setExclude(null)
            }}
            options={data.windows.map(w => ({ value: w.key, label: w.label, disabled: !w.available, title: w.available ? windowLabel(w) : w.reason }))}
          />
        </div>
        <label className="text-[10px] uppercase tracking-wider text-muted">
          <span className="mb-1 block">Compare excluding one year</span>
          <select className="rounded border border-edge bg-ink px-2 py-1.5 text-xs normal-case tracking-normal text-foreground" value={exclude ?? ''}
            onChange={e => setExclude(e.target.value ? Number(e.target.value) : null)}>
            <option value="">No exclusion</option>
            {historicalYears.map(y => <option key={y} value={y}>Exclude {y}</option>)}
          </select>
        </label>
        <p className="min-w-0 flex-1 text-[11px] leading-5 text-muted">
          {windowLabel(selected)}: {selected.years} calendar years before {data.current_year}. Data through <b className="text-subtle">
            {data.data_through}
          </b>
          {' '}({data.series.latest.contract} {money(data.series.latest.price)}). History from {data.first_year}.
          {exclude != null ? <> Comparison leaves out <b className="text-amber">
            {exclude}
          </b>{comparisonLoad.loading ? ' (loading…)' : ''}; the stored data are unchanged.</> : null}
        </p>
      </div>
      {comparisonLoad.error && exclude != null ? <ErrorState message={comparisonLoad.error} /> : null}
      <SeasonalChart data={data} selected={selected} comparison={comparison} />
      <Summary data={data} selected={selected} comparison={comparison} />
      <Heatmap data={data} selected={selected} comparison={comparison} />
      <Methodology data={data} />
    </>
  )
}

// Seasonal chart ------------------------------------------------------------------------------------------------------
function SeasonalChart({ data, selected, comparison }: { data: Seasonality; selected: SeasonalWindow; comparison: SeasonalityComparison | null }) {
  const available = data.windows.filter(w => w.available && w.path?.mean)
  const [averages, setAverages] = useState<WindowKey[]>(() => available.filter(w => w.key === '5Y' || w.key === '30Y').map(w => w.key))
  const [showCurrent, setShowCurrent] = useState(true)
  const [showBand, setShowBand] = useState(false)
  const [years, setYears] = useState<number[]>([])
  const bandOk = Boolean(selected.path?.p25)
  const compare = useMemo(
    () => comparison?.windows.filter(w => w.applies && averages.includes(w.key)).map(w => ({ key: w.key, mean: w.path?.mean ?? null })) ?? [],
    [comparison, averages]
  )
  const shortfalls = data.windows.filter(w => averages.includes(w.key)).map(pathShortfall).filter((s): s is string => s != null)
  const points = useMemo(
    () => chartPoints(data, { averages, bandKey: showBand && bandOk ? selected.key : null, years, comparison: compare }),
    [data, averages, showBand, bandOk, selected.key, years, compare]
  )
  const toggle = (key: WindowKey) => setAverages(list => list.includes(key) ? list.filter(k => k !== key) : [...list, key])
  const pathYears = data.rows.filter(r => r.path && r.year !== data.current_year)
  const current = data.rows.find(r => r.year === data.current_year)
  const currentValue = current?.path?.filter(v => v != null).at(-1) ?? null
  return (
    <section className={panel} aria-label="Seasonal chart">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold text-foreground">Seasonal path: cumulative return since the previous year's last settlement</h2>
        <p className="text-[11px] text-muted">{data.current_year} so far <b className="font-mono text-foreground">
          {pct(
            currentValue,
            1
          )}
        </b> through {data.data_through} (provisional)</p>
      </div>
      <div className="mt-3 flex flex-wrap gap-2 text-xs" role="group" aria-label="Chart series">
        {data.windows.map(w => {
          const on = averages.includes(w.key)
          const ok = w.available && Boolean(w.path?.mean)
          return (
            <button
              key={w.key}
              type="button"
              disabled={!ok}
              aria-pressed={on}
              onClick={() => toggle(w.key)}
              title={ok ? `${windowLabel(w)} average of ${w.path!.n} of ${w.years} years${w.path!.excluded.length ? `; without ${w.path!.excluded.map(e => e.year).join(', ')} (incomplete path)` : ''}` : w.reason}
              className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1 ${on ? 'border-line bg-hover text-foreground' : 'border-edge text-muted hover:text-foreground'} disabled:cursor-not-allowed disabled:opacity-40`}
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
                  stroke={LINE[w.key].color}
                  strokeWidth="2"
                  strokeDasharray={LINE[w.key].dash}
                />
              </svg>
              {ok ? pathLabel(w) : w.key === 'ALL' ? 'All' : w.key}
            </button>
          )
        })}
        <button
          type="button"
          aria-pressed={showCurrent}
          onClick={() => setShowCurrent(v => !v)}
          className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1 ${showCurrent ? 'border-line bg-hover text-foreground' : 'border-edge text-muted'}`}
        >
          <svg width="22" height="6" aria-hidden><line x1="0" y1="3" x2="22" y2="3" stroke={CURRENT} strokeWidth="3" /></svg>{data.current_year}
        </button>
        <button
          type="button"
          aria-pressed={showBand}
          disabled={!bandOk}
          onClick={() => setShowBand(v => !v)}
          title={bandOk ? `25th–75th percentile of the ${windowLabel(selected)} years at each date` : `Needs at least 5 complete years in ${windowLabel(selected)}`}
          className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1 ${showBand ? 'border-line bg-hover text-foreground' : 'border-edge text-muted'} disabled:opacity-40`}
        >
          <i className="inline-block h-2.5 w-5 rounded-sm bg-muted/30" aria-hidden />25–75th pct · {selected.key === 'ALL' ? 'All' : selected.key}
        </button>
        <details className="relative" data-print-closed>
          <summary className="cursor-pointer list-none rounded-md border border-edge px-2.5 py-1 text-muted hover:text-foreground [&::-webkit-details-marker]:hidden">
            Individual years{years.length ? ` (${years.length})` : ''} ▾
          </summary>
          <div className="absolute left-0 z-20 mt-1 w-72 rounded-lg border border-edge bg-panel p-2 shadow-panel">
            <div className="mb-1 flex justify-between text-[10px] text-muted"><span>Off by default · gray lines</span>
              {years.length ? <button type="button" className="hover:text-accent-text" onClick={() => setYears([])}>Clear</button> : null}</div>
            <div className="grid max-h-56 grid-cols-4 gap-1 overflow-y-auto">
              {pathYears.map(r => (
                <label
                  key={r.year}
                  className="flex items-center gap-1 text-[11px] text-subtle"
                  title={r.path_complete ? undefined : r.path_reason ?? 'Incomplete path'}
                >
                  <input
                    type="checkbox"
                    checked={years.includes(r.year)}
                    onChange={() => setYears(list => list.includes(r.year) ? list.filter(y => y !== r.year) : [
                      ...list,
                      r.year
                    ].sort())}
                  />
                  {r.year}
                  {r.path_complete ? '' : '*'}
                </label>
              ))}
            </div>
            <p className="mt-1 text-[10px] text-muted">* incomplete path, drawn only where data exist</p>
          </div>
        </details>
      </div>
      {shortfalls.length ? <p className="mt-2 text-[11px] text-amber">Averages use complete years only: {shortfalls.join(' · ')}.</p> : null}
      <div className="mt-3 h-[380px] lg:h-[440px]">
        <RowsChart
          rows={points}
          height={'100%'}
          x={{
            kind: 'category',
            value: 'slot',
            tick: v => MONTHS[Number(String(v).slice(0, 2)) - 1],
            ticks: monthTicks(data.slots),
          }}
          formatAxis={{ left: v => `${Number(v).toFixed(0)}%` }}
          legend={false}
          references={[{ value: 0, color: 'rgb(var(--color-muted))', label: '' }]}
          vertical={[
            { at: data.today_slot, color: '#f5b942', dash: parseChartDash('3 3'), label: `Today ${slotLabel(data.today_slot)}` },
          ]}
          series={[
            ...(showBand && bandOk
              ? [{ id: 'band', value: 'band', label: 'band', kind: 'area' as const, fill: '#94a3b8', fillOpacity: 0.16 }]
              : []),
            ...years.map(y => ({ id: `y${y}`, value: `y${y}`, label: `y${y}`, color: YEAR_LINE, width: 1 })),
            ...averages.map(k => ({
              id: `avg_${k}`,
              value: `avg_${k}`,
              label: `avg_${k}`,
              color: LINE[k].color,
              width: 2,
              dash: parseChartDash(LINE[k].dash),
            })),
            ...compare.map(c => ({
              id: `ex_${c.key}`,
              value: `ex_${c.key}`,
              label: `ex_${c.key}`,
              color: LINE[c.key].color,
              width: 2,
              dash: parseChartDash('1 3'),
              opacity: 0.55,
            })),
            ...(showCurrent ? [{ id: 'current', value: 'current', label: 'current', color: CURRENT, width: 2.75 }] : []),
          ]}
          tooltip={(row, _label, entries) => (
            <ChartTooltip
              data={data}
              bandKey={showBand && bandOk ? selected.key : null}
              comparison={comparison}
              active
              payload={rowTooltipEntries(row, entries)}
            />
          )}
        />
      </div>
      <p className="mt-2 text-[11px] leading-5 text-muted">
        Each year starts at 0 % on the previous year's final settlement, so 31 Dec equals the table's annual return.
        Weekends and holidays carry the last settlement (no interpolation); Feb 29 slot carries Feb 28 in non-leap
        years. Averages are arithmetic means of the cumulative returns of complete years only
        {comparison ? <>; dotted lines repeat the enabled averages without {comparison.exclude}</> : null}.
      </p>
      <DataFreshness sources={['ibkr_futures_history', 'pricing']} dataThrough={data.data_through} className="mt-2" />
    </section>
  )
}

function ChartTooltip({ active, payload, data, bandKey, comparison }: {
  active?: boolean;
  payload?: Array<{ payload: ChartPoint }>;
  data: Seasonality;
  bandKey: WindowKey | null;
  comparison: SeasonalityComparison | null
}) {
  const p = active ? payload?.[0]?.payload : null
  if (!p) return null
  const windows = new Map(data.windows.map(w => [w.key, w]))
  const rows: Array<[string, string, string | undefined]> = []
  if (p.current != null) rows.push([`${data.current_year}`, pct(p.current as number, 2), CURRENT])
  for (const key of WINDOW_KEYS) {
    const v = p[`avg_${key}`]
    if (v != null) rows.push([`${pathLabel(windows.get(key)!)} avg`, pct(v as number, 2), LINE[key].color])
    const ex = p[`ex_${key}`]
    if (ex != null) rows.push([
      `  excl. ${comparison?.exclude} (${comparison?.windows.find(w => w.key === key)?.path?.n} years)`,
      pct(
        ex as number,
        2
      ),
      LINE[key].color
    ])
  }
  if (Array.isArray(p.band) && bandKey) rows.push([
    `25–75th pct (${bandKey === 'ALL' ? 'All' : bandKey})`,
    `${pct(
      p.band[0],
      1
    )} … ${pct(
      p.band[1],
      1
    )}`,
    undefined
  ])
  for (const [k, v] of Object.entries(p)) if (/^y\d{4}$/.test(k) && v != null) rows.push([k.slice(1), pct(v as number, 2), YEAR_LINE])
  return (
    <div className="max-w-xs rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="mb-1 font-semibold text-foreground">{slotLabel(p.slot)} <span className="font-normal text-muted">· cumulative since prior year-end</span></p>
      {rows.map(([label, value, color]) => (
        <p key={label} className="flex justify-between gap-4">
          <span className="whitespace-pre">
            {color ? <i
              className="mr-1.5 inline-block h-0 w-3 align-middle"
              style={{ borderTop: `2px solid ${color}` }}
            /> : null}
            {label}
          </span>
          <b className="font-mono">{value}</b>
        </p>
      ))}
    </div>
  )
}

// Summary -------------------------------------------------------------------------------------------------------------
function Summary({ data, selected, comparison }: { data: Seasonality; selected: SeasonalWindow; comparison: SeasonalityComparison | null }) {
  const r = selected.ranking
  const cm = selected.months?.[data.current_month - 1]
  const ex = comparison?.windows.find(w => w.key === selected.key && w.applies)
  const exMonth = ex?.months?.[data.current_month - 1]
  const card = (label: string, m: {
    month: number;
    mean: number;
    median: number;
    positive_pct: number;
    negative_pct: number;
    n: number
  } | undefined, main: 'mean' | 'positive' | 'negative', exKey?: 'strongest' | 'weakest' | 'most_positive' | 'most_negative') => {
    const exm = exKey && ex?.ranking ? ex.ranking[exKey] : null
    return (
      <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2">
        <p className="text-[10px] uppercase tracking-wider text-muted">{label}</p>
        {m ? <>
          <p className="text-lg font-semibold text-foreground">{MONTHS[m.month - 1]} <span className="font-mono text-base">
            {main === 'mean' ? pct(m.mean) : main === 'positive' ? `${share(m.positive_pct)} up` : `${share(m.negative_pct)} down`}
          </span></p>
          <p className="text-[10px] text-muted">mean {pct(m.mean)} · median {pct(m.median)} · {share(m.positive_pct)} up · n={m.n}</p>
          {exm ? <p className="text-[10px] text-amber">excl. {comparison!.exclude}: {MONTHS[exm.month - 1]} {main === 'mean' ? pct(exm.mean) : main === 'positive' ? `${share(exm.positive_pct)} up` : `${share(exm.negative_pct)} down`} (n={exm.n})</p> : null}
        </> : <p className="text-sm text-muted">—</p>}
      </div>
    )
  }
  const bars = (selected.months ?? []).map(m => ({ month: MONTHS[m.month - 1], mean: m.mean, median: m.median, n: m.n }))
  return (
    <section className={panel} aria-label="Seasonality summary">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold text-foreground">Summary · {windowLabel(selected)}</h2>
        <p className="text-[11px] text-muted">Complete months only. Small samples: a month ranks first by a few points or a single year.</p>
      </div>
      <div className="mt-3 grid gap-4 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
        <div className="grid content-start gap-2 sm:grid-cols-2">
          {card('Strongest month (mean)', r?.strongest, 'mean', 'strongest')}
          {card('Weakest month (mean)', r?.weakest, 'mean', 'weakest')}
          {card('Most consistently positive', r?.most_positive, 'positive', 'most_positive')}
          {card('Most consistently negative', r?.most_negative, 'negative', 'most_negative')}
          <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2 sm:col-span-2">
            <p className="text-[10px] uppercase tracking-wider text-muted">Current month · {MONTHS[data.current_month - 1]} history</p>
            {cm ? <p className="mt-0.5 text-sm text-foreground">mean <b className="font-mono">
              {pct(cm.mean)}
            </b> · median <b className="font-mono">
                {pct(cm.median)}
              </b> · positive <b className="font-mono">
                {share(cm.positive_pct)}
              </b> · n={cm.n}
              {cm.best && cm.worst ? <span className="text-muted"> · best {pct(cm.best.value)} ({cm.best.year}) · worst {pct(cm.worst.value)} ({cm.worst.year})</span> : null}</p> : null}
            {exMonth ? <p className="text-[11px] text-amber">excl. {comparison!.exclude}: mean {pct(exMonth.mean)} · median {pct(exMonth.median)} · positive {share(exMonth.positive_pct)} · n={exMonth.n}</p> : null}
            <p className="mt-1 text-[10px] text-muted">{MONTHS[data.current_month - 1]} {data.current_year} so far: {pct(data.rows.find(row => row.year === data.current_year)?.months[data.current_month - 1]?.value ?? null)} (provisional)</p>
          </div>
        </div>
        <figure className="min-w-0">
          <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
            <span>Monthly return · {windowLabel(selected)}</span>
            <span><i className="mr-1 inline-block h-2 w-2.5 rounded-sm bg-positive/70 align-middle" /><i className="mr-1 inline-block h-2 w-2.5 rounded-sm bg-negative/70 align-middle" />mean</span>
            <span><i className="mr-1 inline-block h-2 w-2 rounded-full bg-foreground align-middle" />median</span>
          </figcaption>
          <div className="h-52">
            <RowsChart
              rows={bars}
              height={'100%'}
              x={{ kind: 'category', value: 'month' }}
              formatAxis={{ left: v => `${Number(v).toFixed(0)}%` }}
              legend={false}
              references={[{ value: 0, color: 'rgb(var(--color-muted))', label: '' }]}
              series={[
                {
                  id: 'mean',
                  value: 'mean',
                  label: 'mean',
                  kind: 'bar' as const,
                  maxBarWidth: 22,
                  barRadius: [3, 3, 0, 0],
                  bars: b => ({ fill: (b.mean ?? 0) >= 0 ? 'rgba(55, 211, 154, 0.7)' : 'rgba(255, 107, 107, 0.7)' }),
                },
                {
                  id: 'median',
                  value: 'median',
                  label: 'median',
                  dots: { radius: 3.5, fill: '#f1f5f9', stroke: 'rgb(var(--color-panel))', width: 2 },
                  pointsOnly: true,
                },
              ]}
              tooltip={(point, _label, entries) => {
                const active = true
                const payload = rowTooltipEntries(point, entries)
                const b = active ? (payload?.[0]?.payload as (typeof bars)[number] | undefined) : undefined
                return b ? (
                  <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
                    <p className="font-semibold text-foreground">
                      {b.month} · {windowLabel(selected)}
                    </p>
                    <p>
                      Mean <b className="font-mono">{pct(b.mean, 2)}</b>
                    </p>
                    <p>
                      Median <b className="font-mono">{pct(b.median, 2)}</b>
                    </p>
                    <p className="text-muted">n={b.n}</p>
                  </div>
                ) : null
              }}
            />
          </div>
          <p className="text-[10px] text-muted">Where the dot sits far from the bar, a few large years drive the mean.</p>
        </figure>
      </div>
      <p className="mt-3 rounded border border-edge/70 bg-ink/30 px-3 py-2 text-[11px] leading-5 text-muted">
        These are historical tendencies of one continuous futures series. With n ≈ {selected.annual?.n ?? '—'} observations per month in this window, month-to-month differences are mostly within sampling noise; no month is a
          bullish or bearish signal on its own.
      </p>
    </section>
  )
}

// Heatmap -------------------------------------------------------------------------------------------------------------
type Hover = { kind: 'month'; cell: MonthCell } | { kind: 'year'; cell: YearCell } | { kind: 'stat'; label: string; stat: Stat; month: string }

function Heatmap({ data, selected, comparison }: { data: Seasonality; selected: SeasonalWindow; comparison: SeasonalityComparison | null }) {
  const [sort, setSort] = useState<SortState>({ key: 'year', desc: true })
  const [hover, setHover] = useState<{ item: Hover; x: number; y: number } | null>(null)
  const rows = windowRows(data, selected)
  const current = rows.filter(r => r.year === data.current_year)
  const history = sortRows(rows.filter(r => r.year !== data.current_year), sort)
  const ex = comparison?.windows.find(w => w.key === selected.key && w.applies)
  const show = (item: Hover) => (e: React.MouseEvent | React.FocusEvent) => {
    const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
    setHover({ item, x: rect.left + rect.width / 2, y: rect.bottom })
  }
  const hide = () => setHover(null)
  const header = (label: string, key: SortState['key']) => {
    const on = sort.key === key
    return (
      <th
        key={label}
        scope="col"
        aria-sort={on ? (sort.desc ? 'descending' : 'ascending') : 'none'}
        className={`px-1 py-1.5 font-medium ${key === 'year' ? 'sticky left-0 z-10 bg-panel text-left' : 'text-right'}`}
      >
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
  const statRows: Array<[string, (s: Stat) => string, boolean]> = [
    ['Average', s => pct(s.mean), true],
    ['Median', s => pct(s.median), true],
    ['Positive', s => share(s.positive_pct), false],
    [
      'Negative',
      s => share(s.negative_pct),
      false
    ],
    [
      'Best',
      s => pct(s.best?.value),
      true
    ],
    [
      'Worst',
      s => pct(s.worst?.value),
      true
    ],
    [
      'N',
      s => String(s.n),
      false
    ]
  ]
  const statLine = (label: string, months: Stat[] | undefined, annual: Stat | undefined, fmt: (s: Stat) => string, colored: boolean, accent = false) => (
    <tr key={label} className={accent ? 'text-amber' : ''}>
      <th
        scope="row"
        className={`sticky left-0 z-10 whitespace-nowrap bg-panel px-2 py-1 text-left font-medium ${accent ? 'text-amber' : 'text-subtle'}`}
      >
        {label}
      </th>
      {[...(months ?? []), annual].map((s, i) => {
        const value = s && colored ? (label.startsWith('Best') ? s.best?.value : label.startsWith('Worst') ? s.worst?.value : label.startsWith('Median') ? s.median : s.mean) : null
        return (
          <td
            key={i}
            tabIndex={s ? 0 : -1}
            onMouseEnter={s ? show({
              kind: 'stat',
              label,
              stat: s,
              month: i < 12 ? MONTHS[i] : 'Year'
            }) : undefined}
            onMouseLeave={hide}
            onFocus={s ? show({ kind: 'stat', label, stat: s, month: i < 12 ? MONTHS[i] : 'Year' }) : undefined}
            onBlur={hide}
            className={`px-1.5 py-1 text-right font-mono tabular-nums ${i === 12 ? 'border-l border-edge' : ''}`}
            style={{ background: colored ? heatColor(
                value,
                i === 12 ? YEAR_CAP : MONTH_CAP
              ) : undefined }}
          >
            {s ? fmt(s) : '—'}
          </td>
        )
      })}
    </tr>
  )
  return (
    <section className={panel} aria-label="Monthly returns heatmap">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold text-foreground">Monthly returns · {windowLabel(selected)}</h2>
        <HeatLegend />
      </div>
      <div className="mt-3 overflow-x-auto">
        <table className="w-full min-w-[860px] border-separate border-spacing-0 text-[11px] text-foreground">
          <thead className="text-muted">
            <tr>{header('Year', 'year')}{MONTHS.map((m, i) => header(m, i))}{header('Year', 'annual')}</tr>
          </thead>
          <tbody>
            {current.map(row => <YearLine key={row.year} row={row} current show={show} hide={hide} />)}
            {history.map(row => <YearLine key={row.year} row={row} show={show} hide={hide} />)}
          </tbody>
          <tfoot className="border-t border-edge">
            <tr><td colSpan={14} className="h-2 border-b border-edge" /></tr>
            {statRows.map(([label, fmt, colored]) => statLine(label, selected.months, selected.annual, fmt, colored))}
            {ex ? <>
              <tr><td colSpan={14} className="h-1" /></tr>
              {statRows.filter(([l]) => ['Average', 'Median', 'Positive', 'N'].includes(l)).map(([label, fmt, colored]) =>
                statLine(`${label} excl. ${comparison!.exclude}`, ex.months, ex.annual, fmt, colored, true))}
            </> : null}
          </tfoot>
        </table>
      </div>
      <p className="mt-2 text-[11px] leading-5 text-muted">
        Month = last settlement of the month ÷ last settlement of the previous month − 1 on the roll-adjusted series;
        Year = from the previous year's final settlement (not a sum of months).
        {' '}<span className="rounded border border-dashed border-amber/70 px-1 text-amber">dashed</span> = provisional (month or year in progress, excluded from statistics);
        {' '}<span className="text-muted">n/a</span> = no complete data (hover for the reason; never treated as 0). Sort by clicking a column; {data.current_year} stays on top.
      </p>
      {hover ? <HoverCard hover={hover} /> : null}
    </section>
  )
}

function YearLine({ row, current = false, show, hide }: {
  row: YearRow;
  current?: boolean;
  show: (h: Hover) => (e: React.MouseEvent | React.FocusEvent) => void;
  hide: () => void
}) {
  const cell = (c: MonthCell | YearCell | null, i: number) => {
    const annual = i === 12
    const empty = !c || c.status === 'missing'
    const provisional = c?.status === 'provisional'
    const item: Hover | null = c ? (annual ? { kind: 'year', cell: c as YearCell } : { kind: 'month', cell: c as MonthCell }) : null
    const flagged = !annual && c && ((c as MonthCell).front_nonpositive?.length || (c as MonthCell).end_note)
    return (
      <td
        key={i}
        tabIndex={item ? 0 : -1}
        onMouseEnter={item ? show(item) : undefined}
        onMouseLeave={hide}
        onFocus={item ? show(item) : undefined}
        onBlur={hide}
        className={`relative px-1.5 py-1 text-right font-mono tabular-nums ${annual ? 'border-l border-edge font-semibold' : ''} ${provisional ? 'italic outline-dashed outline-1 -outline-offset-2 outline-amber/80' : ''} ${empty ? 'text-muted' : ''}`}
        style={{ background: empty ? undefined : heatColor(c!.value, annual ? YEAR_CAP : MONTH_CAP) }}
      >
        {!c ? '' : empty ? 'n/a' : pct(c.value, 1)}
        {flagged ? <span className="absolute right-0.5 top-0 text-[8px] not-italic text-amber" aria-label="note">◆</span> : null}
      </td>
    )
  }
  return (
    <tr className={current ? 'text-foreground' : ''}>
      <th scope="row" className={`sticky left-0 z-10 whitespace-nowrap bg-panel px-2 py-1 text-left font-medium ${current ? 'text-amber' : 'text-subtle'}`}>
        {row.year}{current ? <span className="ml-1 text-[9px] font-normal uppercase tracking-wider">YTD</span> : null}
      </th>
      {row.months.map((c, i) => cell(c, i))}
      {cell(row.annual, 12)}
    </tr>
  )
}

function HeatLegend() {
  const steps = [-MONTH_CAP, -10, -5, -2, 0, 2, 5, 10, MONTH_CAP]
  return (
    <div className="flex flex-wrap items-center gap-2 text-[10px] text-muted" aria-label="Heatmap color scale">
      <span>Scale (months):</span>
      <span className="flex">
        {steps.map(v => <span
          key={v}
          className="w-7 py-0.5 text-center font-mono text-foreground"
          style={{ background: heatColor(v) }}
        >
          {v > 0 ? `+${v}` : v}
        </span>)}
      </span>
      <span>% · saturates at ±{MONTH_CAP}% (Year column ±{YEAR_CAP}%) · gray within ±{NEUTRAL_BAND}</span>
    </div>
  )
}

function HoverCard({ hover }: { hover: { item: Hover; x: number; y: number } }) {
  const { item } = hover
  const left = Math.max(8, Math.min(hover.x - 150, (typeof window !== 'undefined' ? window.innerWidth : 1200) - 316))
  return (
    <div
      role="tooltip"
      className="pointer-events-none fixed z-50 w-[300px] rounded border border-edge bg-panel px-3 py-2 text-[11px] leading-5 text-subtle shadow-panel"
      style={{
        left,
        top: hover.y + 6
      }}
    >
      {item.kind === 'stat' ? <StatCard {...item} /> : item.kind === 'year' ? <YearCard cell={item.cell} /> : <MonthCard cell={item.cell} />}
    </div>
  )
}

function MonthCard({ cell }: { cell: MonthCell }) {
  return <>
    <p className="font-semibold text-foreground">{cellTitle(cell)}</p>
    {cell.status === 'provisional' ? <p className="text-amber">Month in progress, through {cell.end}. Not in the statistics.</p> : null}
    {cell.status === 'missing' ? <p className="text-amber">{cell.reason}</p> : null}
    {cell.start ? <>
      <p>From <b>{cell.start}</b> {cell.start_contract} {money(cell.start_price)}</p>
      <p>To <b>{cell.end}</b> {cell.end_contract} {money(cell.end_price)}</p>
      <p className="text-muted">Adjusted close {cell.start_adjusted?.toFixed(2) ?? '—'} → {cell.end_adjusted?.toFixed(2) ?? '—'} · {cell.sessions} sessions · {cell.source?.map(s => s === 'eia' ? 'EIA RCLC' : 'IBKR bars').join(' + ')}</p>
      {cell.rolls?.map(r => <p key={r.date} className="text-muted">Roll at {r.date} close: {r.from} → {r.to} (no price gap)</p>)}
      {cell.front_nonpositive?.map(f => <p
        key={f.date}
        className="text-amber"
      >Front contract settled {money(f.price)} on {f.date}; the series held the next contract (positive), so this return is defined.</p>)}
      {cell.end_note ? <p className="text-amber">{cell.end_note}</p> : null}
    </> : null}
  </>
}

function YearCard({ cell }: { cell: YearCell }) {
  return <>
    <p className="font-semibold text-foreground">{cell.year}: {cell.status === 'missing' ? 'no annual value' : `${pct(
      cell.value,
      2
    )}${cell.status === 'provisional' ? ' YTD (provisional)' : ''}`}</p>
    {cell.status === 'missing' ? <p className="text-amber">{cell.reason}; an annual return needs every month.</p> : null}
    {cell.start ? <p>From <b>{cell.start}</b> {cell.start_contract} {money(cell.start_price)}</p> : null}
    {cell.end && cell.status !== 'missing' ? <p>To <b>{cell.end}</b> {cell.end_contract} {money(cell.end_price)}</p> : null}
    <p className="text-muted">Compounded from year-end to year-end settlements of the roll-adjusted series.</p>
  </>
}

function StatCard({ label, stat, month }: { label: string; stat: Stat; month: string }) {
  return <>
    <p className="font-semibold text-foreground">{month} · {label}</p>
    <p>Mean {pct(stat.mean, 2)} · median {pct(stat.median, 2)}</p>
    <p>Positive {share(stat.positive_pct)} · negative {share(stat.negative_pct)} · n={stat.n}</p>
    {stat.best ? <p>Best {pct(stat.best.value, 2)} ({stat.best.year}) · worst {pct(stat.worst?.value, 2)} ({stat.worst?.year})</p> : null}
    {stat.missing_years.length ? <p className="text-amber">Without {stat.missing_years.join(', ')} (incomplete)</p> : null}
  </>
}

// Methodology ---------------------------------------------------------------------------------------------------------
function Methodology({ data }: { data: Seasonality }) {
  const s = data.series
  const check = s.calendar_check
  const april2020 = data.rows.find(r => r.year === 2020)?.months[3]
  const rate = (r?: { rate: number | null; matched: number; checked: number }) => r ? `${Math.round((r.rate ?? 0) * 100)}% (${r.matched}/${r.checked})` : '—'
  return (
    <details className={`${panel} group`}>
      <summary className="cursor-pointer list-none font-semibold text-foreground [&::-webkit-details-marker]:hidden">
        <span aria-hidden className="mr-1 inline-block transition-transform group-open:rotate-90">›</span>Methodology, data and limitations
      </summary>
      <div className="mt-3 grid gap-4 text-[12px] leading-6 text-subtle lg:grid-cols-2">
        <div className="space-y-2">
          <h3 className="font-semibold text-foreground">Series</h3>
          <p>{s.label}. One return series built from two price sources, never spliced as price levels:</p>
          <ul className="list-disc space-y-1 pl-5">
            {s.segments.map(g => <li key={g.source}>{g.label}: returns {g.first ?? '—'} → {g.last ?? '—'} ({g.sessions?.toLocaleString() ?? 0} sessions).</li>)}
          </ul>
          <h3 className="font-semibold text-foreground">Roll and adjustment</h3>
          <p>Contracts are ranked by delivery month; the NYMEX rule sets each last trade day (3 business days before the 25th of
            the month before delivery, 4 when the 25th is not a business day). The series holds the front contract until the close {s.roll_days} sessions before its last trade day, then the second contract. Every daily return compares the <i>same</i> contract on two consecutive settlements, so a roll adds no price gap. Chaining these returns equals a ratio
            (proportional) back-adjusted continuous series; the "adjusted close" in tooltips is that series, anchored
            at the held contract's actual settlement at the end of each unbroken segment. Excess return: no collateral interest.</p>
          <p>The EIA roll calendar is checked against the prices: after an inferred expiry the new front spread continues the old second spread in {rate(check.spread_rule)} of checkable rolls, versus {rate(check.spread_shifted_earlier)} and {rate(check.spread_shifted_later)} for a calendar shifted one session earlier or later. The remaining rolls were audited: none is a contract-mapping
            error. They are expiry-day dislocations of the expiring contract (e.g. CLG09 on 2009-01-20) or curves too
            uniform for the test to discriminate, and a four-contract version of the test confirms 92 % of rolls. IBKR
            bar closes equal CME settlements on every shared contract-session; IBKR contracts carry their own last trade days.</p>
          <h3 className="font-semibold text-foreground">Negative and zero prices</h3>
          <p>A percentage return is defined only when the held contract's price is positive on both sessions; otherwise that
            session has no return and the month is shown as incomplete (never clipped or zeroed). Front settlements at or below zero: {s.front_nonpositive.length ? s.front_nonpositive.map(f => `${f.date} ${money(f.front)} (series held ${f.held} at ${money(f.held_price)})`).join('; ') : 'none'}. Because the roll happens {s.roll_days} sessions before expiry, the series never held an expiring contract through a delivery squeeze; the lowest held settlement is {money(s.held_min?.price)} ({s.held_min?.date}). {april2020?.value != null ? <> April 2020 therefore shows {pct(
            april2020.value,
            1
          )} from real CLK20/CLM20 settlements, not the −306 % one-day move of a raw front-month series on 2020-04-20.</> : null}</p>
        </div>
        <div className="space-y-2">
          <h3 className="font-semibold text-foreground">Calculations</h3>
          <ul className="list-disc space-y-1 pl-5">
            <li>Monthly return = last settlement of the month ÷ last settlement of the previous month − 1 (adjusted series). Annual =
              previous year-end to year-end, compounded, never summed.</li>
            <li>Statistics use complete months and years only. The current month and year are provisional, shown with a dashed outline, and excluded.</li>
            <li>Windows are the N calendar years before {data.current_year} (e.g. 10Y = {data.current_year - 10}–{data.current_year - 1}); "All" starts {data.first_year}. N is the actual count per month, shown in every statistic.</li>
            <li>Seasonal paths: each year is set to 0 % at the previous year's final settlement and indexed by calendar date (Jan 1 …
              Dec 31, 366 slots). Non-trading days and Feb 29 in non-leap years carry the last settlement. Averages
              and percentile bands (linear interpolation, at least 5 years) use complete years only, so the set of years never changes within the year.</li>
            <li>Exclusion compares the same statistics without one year; the data are not altered.</li>
          </ul>
          <h3 className="font-semibold text-foreground">Missing data and limitations</h3>
          <ul className="list-disc space-y-1 pl-5">
            {s.gaps.filter(g => g.start >= `${data.first_year}`).map(g => <li key={g.start}><b>{g.start} → {g.end}</b> ({g.sessions} sessions): {g.reason}</li>)}
            <li>History before {data.first_year}: EIA's second and third contracts start in 1985, so 1983–84 roll windows have no price.</li>
            <li>The EIA file omits a few open sessions (e.g. some days after Thanksgiving at month end); those months end at the
              source's last session and are marked ◆.</li>
            <li>Settlement-to-settlement only (no intraday highs or lows). Spot WTI is not substituted anywhere.</li>
            <li>Seasonality is descriptive. A handful of years (1986, 1990, 2008, 2020, 2022) dominate many monthly means; compare
              mean with median and % positive, inspect individual years, and use the exclusion control before reading anything into a month.</li>
          </ul>
        </div>
      </div>
    </details>
  )
}
