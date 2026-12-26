import { Fragment, memo, useState } from 'react'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { formatDate, formatOrdinal as ordinal } from '../../shared/lib/format'
import {
  calendarRows, CATEGORIES, CATEGORY_IDS, CORRELATION_WEEKS, LIVE_COLLECTION_MAX_DAYS, MARKETS, MIN_ROLLING_WEEKS, ROLLING_WEEKS,
  type Alignment, type CategoryId, type MarketPositioning, type MarketWeek
} from '../lib/positioningCategories'
import { LEGS, legReport, REPORTS, START_DATE, type Benchmark, type CotReport } from '../lib/specPositioning'
import { categoryMarkets, type LegResponses } from '../lib/positioningData'
import { DataFreshness } from './DataFreshness'
import { level, percent, signed } from '../lib/numbers'

// Trader-category section of the Speculative Oil Positioning panel: PMPU, swap dealers, managed money and other
// reportables for WTI and Brent, separately, side by side and aligned by report week. Arithmetic:
// lib/positioningCategories.ts. Reuses the panel's loaded COT histories; no extra requests.

type Mode = 'wti' | 'brent' | 'side'
type Metric = 'net' | 'longshort' | 'share' | 'percentile'
type Range = '2y' | '5y' | 'all'

const MODES: Array<{
  value: Mode;
  label: string
}> = [
    {
      value: 'wti',
      label: 'WTI'
    },
    {
      value: 'brent',
      label: 'Brent'
    },
    {
      value: 'side',
      label: 'Side by side'
    }
  ]
const METRICS: Array<{ value: Metric; label: string }> = [
  { value: 'net', label: 'Net by category' }, { value: 'longshort', label: 'Long / short' },
  { value: 'share', label: 'Share of OI' }, { value: 'percentile', label: `${ROLLING_WEEKS / 52}Y percentile` }
]
const RANGES: Array<{
  value: Range;
  label: string;
  years: number | null
}> = [
    {
      value: '2y',
      label: '2Y',
      years: 2
    },
    {
      value: '5y',
      label: '5Y',
      years: 5
    },
    {
      value: 'all',
      label: 'All',
      years: null
    }
  ]
/** Market identity in the cross-market chart; validated against the panel surface, distinct from the category hues. */
const MARKET_COLORS: Record<Benchmark, string> = { wti: '#9085e9', brent: '#c98500' }
const NEUTRAL = '#9aa5b4'

const share = (count: number, total: number) => total ? `${Math.round(count / total * 100)}%` : '—'
const shiftYears = (week: string, years: number) => `${Number(week.slice(0, 4)) - years}${week.slice(4)}`

function Radio<T extends string>({ label, options, value, onChange }: {
  label: string;
  options: Array<{
    value: T;
    label: string
  }>;
  value: T;
  onChange: (v: T) => void
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex rounded-md border border-edge p-0.5 text-[11px]">
      {options.map(o => (
        <button key={o.value} role="radio" aria-checked={o.value === value} onClick={() => onChange(o.value)}
          className={`rounded px-2 py-1 ${o.value === value ? 'bg-edge text-foreground' : 'text-muted hover:text-foreground'}`}>{o.label}</button>
      ))}
    </div>
  )
}

const Swatch = ({ c }: { c: CategoryId }) => (
  <svg
    width="14"
    height="6"
    className="mr-1.5 inline-block align-middle"
    aria-hidden
  >
    <line
      x1="0"
      y1="3"
      x2="14"
      y2="3"
      stroke={CATEGORIES[c].color}
      strokeWidth="2"
      strokeDasharray={CATEGORIES[c].dash}
    />
  </svg>
)

function StructuralNote({ wti, brent }: { wti: MarketPositioning; brent: MarketPositioning }) {
  const card = (m: MarketPositioning, expected: 'short' | 'long') => {
    const s = m.signs.sd
    const latest = m.rows.at(-1)
    const typical = expected === 'short' ? s.netShort : s.netLong
    const recent = expected === 'short' ? s.recentNetShort : s.recentNetLong
    const holds = s.weeks > 0 && typical / s.weeks >= 0.5
    const now = latest?.categories.sd.net
    const nowMatches = now != null && (expected === 'short' ? now < 0 : now > 0)
    return (
      <div className={`rounded-lg border px-3 py-2 ${holds ? 'border-edge' : 'border-amber/40 bg-amber/5'}`}>
        <p className="text-[10px] uppercase tracking-[0.12em] text-muted"><Swatch c="sd" />{MARKETS[m.market].label} swap dealers</p>
        <p className="font-mono text-sm text-foreground">{now == null ? '—' : `${signed(now, 1)} mb net`} <span className="text-[11px] text-muted">({latest ? formatDate(latest.date) : '—'})</span></p>
        <p className="text-[11px] leading-4 text-subtle">
          Net {expected} in <b className="font-mono">{share(typical, s.weeks)}</b> of {s.weeks} weeks since {m.rows[0]?.week.slice(0, 4) ?? '—'},
          {' '}<b className="font-mono">{share(recent, s.recentWeeks)}</b> of {s.recentWeeks} observations in the last 52 weeks.
          {!holds ? ` The typical net-${expected} pattern does not hold in this history.` : !nowMatches && now != null ? ` The latest week is the exception: net ${now < 0 ? 'short' : 'long'}.` : ''}
        </p>
      </div>
    )
  }
  return (
    <div className="space-y-1.5">
      <div className="grid gap-2 sm:grid-cols-2">{card(wti, 'short')}{card(brent, 'long')}</div>
      <p className="text-[11px] leading-4 text-muted">
        Structural difference (Bouchouev): swap dealers are typically net short WTI futures and net long Brent
        futures, so the same category can sit on opposite sides of the two benchmarks.
        The counts above check that against the data shown. A dealer's futures position is the residual hedge of its
        swap book after internal netting: it does not show the size or direction of its, or its clients', OTC exposure.
      </p>
    </div>
  )
}

type Th = { children?: React.ReactNode; className?: string }
const H = ({ children, className = '' }: Th) => <th scope="col" className={`px-1.5 py-1 text-right font-normal ${className}`}>{children}</th>
const D = ({ children, className = '' }: Th) => <td className={`px-1.5 py-1 text-right font-mono ${className}`}>{children}</td>

function CategoryTable({ m, report }: { m: MarketPositioning; report: CotReport }) {
  const r = m.rows.at(-1)
  if (!r) return null
  return (
    <div className="min-w-0 overflow-x-auto">
      <table className="w-full min-w-[46rem] text-[11px] text-subtle">
        <caption className="pb-1 text-left text-muted">
          {MARKETS[m.market].label} ({m.legs.map(id => LEGS[id].label).join(' + ')}) · positions {formatDate(r.date)} · est. published {formatDate(r.release)}
          {r.available ? ` · first collected ${formatDate(r.available)}` : ''} · million bbl, {REPORTS[report].text}
        </caption>
        <thead className="text-muted">
          <tr className="border-b border-edge">
            <th scope="col" className="py-1 pr-2 text-left font-normal">Category</th>
            <H>Long</H><H>Short</H><H>Net</H><H>1w Δ</H><H>4w Δ</H><H>{ROLLING_WEEKS / 52}Y pct</H><H>Since {START_DATE.slice(0, 4)}</H>
            <H className="border-l border-edge">OI long</H><H>OI short</H><H>OI gross</H>
          </tr>
        </thead>
        <tbody>
          {CATEGORY_IDS.map(c => {
            const v = r.categories[c]
            const s = r.stats[c]
            return (
              <tr key={c} className="border-b border-edge/50">
                <th
                  scope="row"
                  className="py-1 pr-2 text-left font-normal"
                  title={CATEGORIES[c].definition}
                ><Swatch c={c} />{CATEGORIES[c].short} <span className="text-muted">
                    {CATEGORIES[c].label}
                  </span></th>
                <D>{level(v.long)}<span className="block text-[10px] text-muted">{signed(s.change1w.long, 1)}</span></D>
                <D>{level(v.short)}<span className="block text-[10px] text-muted">{signed(s.change1w.short, 1)}</span></D>
                <D className="text-foreground">{signed(v.net, 1)}</D>
                <D>{signed(s.change1w.net, 1)}</D>
                <D>{signed(s.change4w.net, 1)}</D>
                <D>{ordinal(s.pctRolling)}</D>
                <D>{ordinal(s.pctAll)}</D>
                <D className="border-l border-edge">{percent(v.longShare)}</D>
                <D>{percent(v.shortShare)}</D>
                <D>{percent(v.grossShare)}</D>
              </tr>
            )
          })}
          <tr className="text-muted">
            <th scope="row" className="py-1 pr-2 text-left font-normal">Non-reportables</th>
            <D>{level(r.nonreportable.long)}</D>
            <D>{level(r.nonreportable.short)}</D>
            <D>{signed(r.nonreportable.long - r.nonreportable.short, 1)}</D>
            <D />
            <D />
            <D />
            <D />
            <D className="border-l border-edge">
              {percent(r.nonreportable.longShare)}
            </D>
            <D>
              {percent(r.nonreportable.shortShare)}
            </D>
            <D>
              {percent(r.nonreportable.grossShare)}
            </D>
          </tr>
        </tbody>
      </table>
      <p className="mt-1 text-[10px] leading-4 text-muted">
        Small figures under long and short are their 1-week changes. Open interest {level(r.oiMb)} mb. OI shares count spreads on both sides; with non-reportables each column sums to 100%.
        {!r.sharesValid ? ' This week the categories do not add up to the reported open interest, so no shares are shown.' : ''}
      </p>
    </div>
  )
}

function SideTable({ wti, brent, report }: { wti: MarketPositioning; brent: MarketPositioning; report: CotReport }) {
  const w = wti.rows.at(-1)
  const b = brent.rows.at(-1)
  if (!w || !b) return null
  const cells = (r: MarketWeek, c: CategoryId, first = false) => <>
    <D className={`${first ? 'border-l border-edge' : ''} text-foreground`}>{signed(r.categories[c].net, 1)}</D>
    <D>
      {signed(r.stats[c].change1w.net, 1)}
    </D>
    <D>
      {signed(r.stats[c].change4w.net, 1)}
    </D>
    <D>
      {ordinal(r.stats[c].pctRolling)}
    </D>
    <D>
      {percent(r.categories[c].grossShare)}
    </D>
  </>
  return (
    <div className="min-w-0 overflow-x-auto">
      <table className="w-full min-w-[46rem] text-[11px] text-subtle">
        <caption className="pb-1 text-left text-muted">
          WTI positions {formatDate(w.date)} (est. published {formatDate(w.release)}) · Brent positions {formatDate(b.date)} (est. published {formatDate(b.release)}) · million bbl, {REPORTS[report].text}
          {w.week !== b.week ? ' · the latest weeks differ: see the cross-market table for aligned weeks' : ''}
        </caption>
        <thead className="text-muted">
          <tr>
            <th />
            <th
              colSpan={5}
              className="border-l border-edge px-1.5 text-left font-normal text-subtle"
            >WTI</th>
            <th
              colSpan={5}
              className="border-l border-edge px-1.5 text-left font-normal text-subtle"
            >Brent</th>
          </tr>
          <tr className="border-b border-edge">
            <th scope="col" className="py-1 pr-2 text-left font-normal">Category</th>
            {[
              'wti',
              'brent'
            ].map(m => <Fragment key={m}>
              <H className="border-l border-edge">Net</H>
              <H>1w Δ</H>
              <H>4w Δ</H>
              <H>{ROLLING_WEEKS / 52}Y pct</H>
              <H>OI gross</H>
            </Fragment>)}
          </tr>
        </thead>
        <tbody>{CATEGORY_IDS.map(c => (
          <tr key={c} className="border-b border-edge/50">
            <th scope="row" className="py-1 pr-2 text-left font-normal" title={CATEGORIES[c].definition}><Swatch c={c} />{CATEGORIES[c].short}</th>
            {cells(w, c, true)}{cells(b, c, true)}
          </tr>
        ))}</tbody>
      </table>
    </div>
  )
}

type Series = { key: string; name: string; color: string; dash?: string; width?: number; get: (r: MarketWeek) => number | null }

function seriesFor(metric: Metric, category: CategoryId): { series: Series[]; unit: string; ticks?: number[]; refs: number[] } {
  if (metric === 'net') return {
    unit: 'million bbl',
    refs: [0],
    series: CATEGORY_IDS.map(c => ({
      key: c,
      name: CATEGORIES[c].short,
      color: CATEGORIES[c].color,
      dash: CATEGORIES[c].dash,
      get: r => r.categories[c].net
    }))
  }
  if (metric === 'share') return {
    unit: '% of open interest (gross)',
    refs: [],
    series: CATEGORY_IDS.map(c => ({
      key: c,
      name: CATEGORIES[c].short,
      color: CATEGORIES[c].color,
      dash: CATEGORIES[c].dash,
      get: r => r.categories[c].grossShare
    }))
  }
  if (metric === 'percentile') return {
    unit: `${ROLLING_WEEKS / 52}-year rolling percentile of net`,
    refs: [
      10,
      50,
      90
    ],
    ticks: [
      0,
      10,
      25,
      50,
      75,
      90,
      100
    ],
    series: [{
      key: category,
      name: `${CATEGORIES[category].short} net, ${ROLLING_WEEKS / 52}Y percentile`,
      color: CATEGORIES[category].color,
      get: r => r.stats[category].pctRolling
    }]
  }
  return {
    unit: 'million bbl', refs: [0], series: [
      { key: 'long', name: `${CATEGORIES[category].short} long`, color: 'rgb(var(--color-subtle))', width: 1.5, get: r => r.categories[category].long },
      { key: 'short', name: `${CATEGORIES[category].short} short`, color: 'rgb(var(--color-subtle))', dash: '4 3', width: 1.5, get: r => r.categories[category].short },
      { key: 'net', name: `${CATEGORIES[category].short} net`, color: CATEGORIES[category].color, get: r => r.categories[category].net }
    ]
  }
}

const yearTicks = (rows: Array<{ week: string }>) => {
  const seen = new Set<string>()
  return rows.filter(r => {
    const y = r.week.slice(0, 4)
    if (seen.has(y)) return false
    seen.add(y)
    return true
  }).map(r => r.week)
}

/** Domain and ticks on a 1-2-5 step, about five intervals, always covering `refs`. */
function niceScale(values: number[], refs: number[]): { domain: [number, number]; ticks: number[] } {
  const all = [...values, ...refs]
  const lo = all.length ? Math.min(...all) : 0
  const hi = all.length ? Math.max(...all) : 1
  const raw = Math.max(hi - lo, 1e-9) / 5
  const magnitude = Math.pow(10, Math.floor(Math.log10(raw)))
  const step = [1, 2, 2.5, 5, 10].map(f => f * magnitude).find(v => v >= raw)!
  const domain: [number, number] = [Math.floor(lo / step) * step, Math.ceil(hi / step) * step]
  const ticks: number[] = []
  for (let v = domain[0]; v <= domain[1] + step / 2; v += step) ticks.push(Math.round(v / step) * step)
  return { domain, ticks }
}

type ChartRow = { week: string; date: string | null; [key: string]: number | string | null }

function SeriesTooltip({ active, payload, unit }: {
  active?: boolean;
  payload?: Array<{
    name: string;
    value: number | null;
    color: string;
    payload: ChartRow
  }>;
  unit: string
}) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="mb-1 font-semibold text-foreground">
        {row.date ? `Positions ${formatDate(String(row.date))}` : `Week of ${formatDate(row.week)}: no complete report`}
      </p>
      {row.date ? payload!.map(p => <p key={p.name}><span
        className="mr-1 inline-block h-2 w-2 rounded-full"
        style={{ background: p.color }}
      />{p.name} <b className="font-mono">
          {p.value == null ? '—' : unit.startsWith('million') ? `${(/ (long|short)$/.test(p.name) ? level : signed)(p.value, 1)} mb` : unit.includes('percentile') ? ordinal(p.value) : percent(p.value)}
        </b></p>) : null}
    </div>
  )
}

function MarketChart({ title, rows, series, unit, domain, ticks, refs }: {
  title: string;
  rows: Array<{
    week: string;
    row: MarketWeek | null
  }>;
  series: Series[];
  unit: string;
  domain: [number, number];
  ticks?: number[];
  refs: number[]
}) {
  const data: ChartRow[] = rows.map(({ week, row }) => ({
    week,
    date: row?.date ?? null,
    ...Object.fromEntries(series.map(s => [
      s.key,
      row ? s.get(row) : null
    ]))
  }))
  return (
    <figure className="min-w-0">
      <figcaption className="text-[11px] text-subtle">{title} <span className="text-muted">· {unit}</span></figcaption>
      <div className="h-64">
        <RowsChart
          rows={data}
          height="100%"
          x={{ kind: 'category', value: 'week', ticks: yearTicks(data), tick: value => value.slice(0, 4) }}
          fixedAxis={{ left: domain }}
          yTicks={{ left: ticks }}
          formatAxis={{ left: value => value.toLocaleString('en-US') }}
          references={refs.map(value => ({ value, label: '', color: 'rgb(var(--color-edge))', dash: value === 0 ? [] : [3, 3] }))}
          series={series.map(line => ({
            id: line.key,
            value: line.key,
            label: line.name,
            color: line.color,
            dash: parseChartDash(line.dash),
            endLabel: line.name,
            width: line.width ?? 2,
          }))}
          tooltip={(row, _, entries) => (
            <SeriesTooltip
              unit={unit}
              active
              payload={rowTooltipEntries(row, entries).map(entry => ({
                ...entry,
                value: typeof entry.value === 'number' ? entry.value : null,
                color: entry.color ?? 'rgb(var(--color-subtle))',
              }))}
            />
          )}
        />
      </div>
    </figure>
  )
}

function CrossMarket({ alignment, category, range, onCategory }: {
  alignment: Alignment;
  category: CategoryId;
  range: Range;
  onCategory: (c: CategoryId) => void
}) {
  const [unit, setUnit] = useState<'mb' | 'pct'>('mb')
  const aligned = alignment.aligned
  const lastWeek = aligned.at(-1)?.week
  const years = RANGES.find(r => r.value === range)!.years
  const from = lastWeek && years ? shiftYears(lastWeek, years) : aligned[0]?.week
  const visible = aligned.filter(a => !from || a.week >= from)
  const value = (r: MarketWeek) => unit === 'mb' ? r.categories[category].net : r.categories[category].netPctOi
  const data: ChartRow[] = calendarRows(visible).map(({ week, row }) => ({
    week, date: row ? row.wti.date : null,
    wti: row ? value(row.wti) : null, brent: row ? value(row.brent) : null,
    diff: row ? value(row.wti) - value(row.brent) : null
  }))
  const nums = data.flatMap(d => [d.wti, d.brent, d.diff]).filter((v): v is number => typeof v === 'number')
  const lines: Array<{ key: string; name: string; color: string; dash?: string }> = [
    { key: 'wti', name: `WTI ${CATEGORIES[category].short}`, color: MARKET_COLORS.wti },
    { key: 'brent', name: `Brent ${CATEGORIES[category].short}`, color: MARKET_COLORS.brent },
    { key: 'diff', name: 'WTI − Brent', color: NEUTRAL, dash: '5 3' }
  ]
  const { domain, ticks } = niceScale(nums, [0])
  const corr = alignment.correlation[category]
  const recent = aligned.slice(-8).reverse()
  const unitLabel = unit === 'mb' ? 'million bbl' : '% of open interest'
  return (
    <section className="space-y-2" aria-label="WTI–Brent cross-market positioning">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-xs font-semibold text-foreground">WTI–Brent cross-market positioning (aligned report weeks)</h4>
        <div className="flex flex-wrap gap-2">
          <Radio label="Category" options={CATEGORY_IDS.map(c => ({ value: c, label: CATEGORIES[c].short }))} value={category} onChange={onCategory} />
          <Radio label="Unit" options={[{ value: 'mb', label: 'mb' }, { value: 'pct', label: '% OI' }]} value={unit} onChange={setUnit} />
        </div>
      </div>
      <figure className="min-w-0">
        <figcaption className="text-[11px] text-subtle">{CATEGORIES[category].label}, net · {unitLabel} · only weeks both markets reported</figcaption>
        <div className="h-64">
          <RowsChart
            rows={data}
            height="100%"
            x={{ kind: 'category', value: 'week', ticks: yearTicks(data), tick: value => value.slice(0, 4) }}
            fixedAxis={{ left: domain }}
            yTicks={{ left: ticks }}
            formatAxis={{ left: value => value.toLocaleString('en-US') }}
            references={[0].map(value => ({
              value,
              label: '',
              color: 'rgb(var(--color-edge))',
              dash: value === 0 ? [] : [3, 3],
            }))}
            series={lines.map(line => ({
              id: line.key,
              value: line.key,
              label: line.name,
              color: line.color,
              dash: parseChartDash(line.dash),
              endLabel: line.name,
            }))}
            tooltip={(row, _, entries) => (
              <SeriesTooltip
                unit={unitLabel}
                active
                payload={rowTooltipEntries(row, entries).map(entry => ({
                  ...entry,
                  value: typeof entry.value === 'number' ? entry.value : null,
                  color: entry.color ?? 'rgb(var(--color-subtle))',
                }))}
              />
            )}
          />
        </div>
      </figure>
      <p className="text-[11px] leading-4 text-muted">
        Correlation of weekly net changes, {corr.n} paired changes in the last {CORRELATION_WEEKS} weeks: <b className="font-mono text-subtle">
          {corr.r == null ? '— (too few weeks)' : corr.r.toFixed(2)}
        </b>.
        {' '}% OI divides each net by its own market's open interest, so different market sizes compare.
        {' '}Weeks reported by one market only (not paired): WTI {alignment.wtiOnly.length ? alignment.wtiOnly.slice(-6).join(', ') : 'none'}{alignment.wtiOnly.length > 6 ? ` and ${alignment.wtiOnly.length - 6} earlier` : ''};
        {' '}Brent {alignment.brentOnly.length ? alignment.brentOnly.slice(-6).join(', ') : 'none'}{alignment.brentOnly.length > 6 ? ` and ${alignment.brentOnly.length - 6} earlier` : ''}.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[40rem] text-[11px] text-subtle">
          <caption className="pb-1 text-left text-muted">Latest aligned weeks · {CATEGORIES[category].short} net, million bbl</caption>
          <thead className="text-muted"><tr className="border-b border-edge">
            <th
              scope="col"
              className="py-1 pr-2 text-left font-normal"
            >WTI positions</th>
            <th
              scope="col"
              className="py-1 pr-2 text-left font-normal"
            >Brent positions</th>
            <th scope="col" className="py-1 pr-2 text-left font-normal">Est. published (WTI / Brent)</th>
            <H>WTI net</H>
            <H>1w Δ</H>
            <H>Brent net</H>
            <H>1w Δ</H>
            <H>WTI − Brent</H>
          </tr></thead>
          <tbody>{recent.map(a => (
            <tr key={a.week} className="border-b border-edge/50">
              <td className="py-1 pr-2 font-mono">{a.wti.date}</td>
              <td className="py-1 pr-2 font-mono">
                {a.brent.date}
                {a.dateGapDays ? <span className="text-amber"> ({a.dateGapDays > 0 ? '+' : ''}{a.dateGapDays}d)</span> : null}
              </td>
              <td className="py-1 pr-2 font-mono">{a.wti.release} / {a.brent.release}</td>
              <D>{signed(a.wti.categories[category].net, 1)}</D>
              <D>{signed(a.wti.stats[category].change1w.net, 1)}</D>
              <D>{signed(a.brent.categories[category].net, 1)}</D>
              <D>{signed(a.brent.stats[category].change1w.net, 1)}</D>
              <D>{signed(a.wti.categories[category].net - a.brent.categories[category].net, 1)}</D>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </section>
  )
}

function Notes({ wti, brent, report }: { wti: MarketPositioning; brent: MarketPositioning; report: CotReport }) {
  const lag = (m: MarketPositioning) => {
    const { estimated, firstSeen } = m.publicationLag
    return `${MARKETS[m.market].label}: estimated publication ${estimated.medianDays ?? '—'} days after the position date (up to ${estimated.maxDays ?? '—'});`
      + (firstSeen.weeks ? ` first collected a median ${firstSeen.medianDays} days after it (max ${firstSeen.maxDays}) over ${firstSeen.weeks} live-collected weeks.` : ' no live-collected weeks yet.')
  }
  const gapText = (m: MarketPositioning) => m.gaps.length
    ? `${m.gaps.length} week(s): ${m.gaps.slice(-5).map(g => `${g.week} (${g.reason})`).join('; ')}${m.gaps.length > 5 ? '; …' : ''}`
    : 'none'
  return (
    <details className="text-[11px] leading-4 text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">Categories, CFTC vs ICE classification, dates and caveats</summary>
      <div className="mt-2 space-y-1.5">
        <ul className="space-y-1">
          {CATEGORY_IDS.map(c => <li key={c}><Swatch c={c} /><b className="text-subtle">{CATEGORIES[c].short} · {CATEGORIES[c].label}:</b> {CATEGORIES[c].definition}</li>)}
        </ul>
        <p><b className="text-subtle">Same report type on both sides:</b> {report === 'combined'
          ? <>every leg is the disaggregated <i>futures-and-options combined</i> report: {[
            ...wti.legs,
            ...brent.legs
          ].map(id => legReport(
            id,
            report
          )).join('; ')}. Options are converted to futures equivalents by delta and already include the futures positions, so they are never
            added to the futures-only report. Delta-adjusted option positions change with price, so combined shares of open interest also move without trading.</>
          : <>every leg is the disaggregated <i>futures-only</i> report. WTI is NYMEX WTI (CFTC 067651){wti.legs.includes('ice_wti') ? ' plus ICE Futures Europe WTI (CFTC 067411), summed in barrels within the report week' : ''}; Brent is ICE Brent futures from ICE Futures Europe's own report, using its futures-only rows (the
            futures-and-options rows in the same file are shown under Futures + Options). No options are included, so
            the shares of open interest compare like with like.</>}
          {' '}WTI legs are summed in barrels within the report week. Contract size: {[
            ...wti.legs,
            ...brent.legs
          ].map(id => `${LEGS[id].label} ${(wti.barrelsPerContract[id] ?? brent.barrelsPerContract[id])?.toLocaleString('en-US') ?? '—'} bbl`).join(', ')}.</p>
        <p><b className="text-subtle">CFTC and ICE classifications differ:</b> the CFTC classifies traders in markets reported to it (NYMEX WTI and ICE WTI); ICE Futures Europe classifies traders
          for its Brent report, applying the same four category definitions. Each assigns categories from its own
          trader information, and the same firm can be classified differently in the two reports. Reporting thresholds
          are set separately, so the non-reportable share is not directly comparable between WTI and Brent. ICE Brent
          is cash-settled against the ICE Brent Index while NYMEX WTI is physically delivered at Cushing, which affects who holds PMPU positions in each.</p>
        <p><b className="text-subtle">Dates and publication lag:</b> Weekly comparisons use final scheduled positions. CFTC normally releases Monday and Wednesday positions on Wednesday and Friday at 15:30 ET. ICE normally releases Tuesday positions on Friday at 18:30 London time. Holidays can change these dates. {lag(wti)} {lag(brent)} First-collected dates more than {LIVE_COLLECTION_MAX_DAYS} days after the position date come from a historical backfill and are left out.</p>
        <p><b className="text-subtle">Changes and percentiles:</b> 1-week and 4-week changes need a complete report exactly 7 or 28 days earlier, so they are blank after a gap. The {ROLLING_WEEKS / 52}-year percentile is the share of the trailing {ROLLING_WEEKS} report weeks with a lower net (at least {MIN_ROLLING_WEEKS} weeks needed); the second is the same over every week since {START_DATE.slice(
          0,
          4
        )}. Both use only weeks up to the one described.</p>
        <p><b className="text-subtle">Reporting gaps:</b> WTI {gapText(wti)}. Brent {gapText(brent)}. A gap is never filled or interpolated. {wti.identityBreaks.length || brent.identityBreaks.length ? `Weeks where categories do not add up to open interest (no shares shown): ${[
          ...wti.identityBreaks,
          ...brent.identityBreaks
        ].join(', ')}.` : 'Categories add up exactly to the reported open interest in every week.'}</p>
        <p><b className="text-subtle">What this does not show:</b> PMPU is not "producers": it also holds merchants, refiners and consumers, whose hedges point in opposite directions.
          Futures and listed options positions are not OTC exposure; nothing here infers swap or OTC positions from
          them. Categories describe who holds the positions, not why.</p>
      </div>
    </details>
  )
}

/** Memoized: re-renders only when its legs, coverage or report change (the WTI / Brent split and chart mode do not apply). */
export const PositioningCategories = memo(function PositioningCategories({ legs, includeIceWti, report = 'futures' }: {
  legs: LegResponses;
  includeIceWti: boolean;
  report?: CotReport
}) {
  const [mode, setMode] = useState<Mode>('side')
  const [metric, setMetric] = useState<Metric>('net')
  const [category, setCategory] = useState<CategoryId>('sd')
  const [range, setRange] = useState<Range>('all')
  // Built once per loaded report and coverage, shared with the other sections and both pages (lib/positioningData.ts).
  const built = categoryMarkets(legs, includeIceWti)
  if (!built.value) return <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">Trader categories unavailable: {built.error}</div>
  const { wti, brent, alignment } = built.value
  if (!wti.rows.length || !brent.rows.length) {
    const reason = [...wti.gaps, ...brent.gaps].at(-1)?.reason ?? 'no reports'
    return <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">Trader categories need other reportables, spreads and non-reportables in the derived COT files ({reason}). Re-run {report === 'combined' ? 'cftc/43_sync_combined.py' : 'cftc/41_cl_nymex.py'} and cftc/42_brent_ice.py.</div>
  }
  const markets = mode === 'side' ? [wti, brent] : [mode === 'wti' ? wti : brent]
  const { series, unit, ticks, refs } = seriesFor(metric, category)
  const years = RANGES.find(r => r.value === range)!.years
  const lastWeek = [wti.rows.at(-1)!.week, brent.rows.at(-1)!.week].sort().at(-1)!
  const from = years ? shiftYears(lastWeek, years) : [wti.rows[0].week, brent.rows[0].week].sort()[0]
  const chartRows = markets.map(m => calendarRows(m.rows.filter(r => r.week >= from), undefined, m.rows.at(-1)!.week))
  // Side by side shares one y-scale so the two markets read against the same axis.
  const values = chartRows.flatMap(rows => rows.flatMap(({ row }) => row ? series.map(s => s.get(row)).filter((v): v is number => v != null) : []))
  const scale = metric === 'percentile' ? { domain: [0, 100] as [number, number], ticks: ticks! } : niceScale(values, refs)
  const stale = markets.flatMap(m => m.gaps.filter(g => g.week > m.rows.at(-1)!.week).map(g => `${MARKETS[m.market].label} week of ${formatDate(g.week)}: ${g.reason}`))
  const recentGaps = markets.flatMap(m => m.gaps.filter(g => g.week >= shiftYears(lastWeek, 1)).map(g => `${MARKETS[m.market].label} ${g.week}`))
  return (
    <section className="space-y-3 border-t border-edge pt-3" aria-label="Positioning by trader category">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">Positioning by trader category</h3><DataFreshness sources={REPORTS[report].sources} />
          <p className="text-[11px] text-muted">PMPU, swap dealers, managed money and other reportables · {REPORTS[report].text} · million barrels</p>
        </div>
        <Radio label="Market" options={MODES} value={mode} onChange={setMode} />
      </div>
      {stale.length || recentGaps.length ? (
        <ul className="space-y-0.5 rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
          {stale.map(s => <li key={s}>{s}</li>)}
          {recentGaps.length ? <li>Reporting gaps in the last year (not filled): {recentGaps.join(', ')}</li> : null}
        </ul>
      ) : null}
      <StructuralNote wti={wti} brent={brent} />
      {mode === 'side' ? <SideTable wti={wti} brent={brent} report={report} /> : <CategoryTable m={markets[0]} report={report} />}
      <div className="flex flex-wrap items-center gap-2">
        <Radio label="Chart" options={METRICS} value={metric} onChange={setMetric} />
        {metric === 'longshort' || metric === 'percentile'
          ? <Radio
            label="Category"
            options={CATEGORY_IDS.map(c => ({
              value: c,
              label: CATEGORIES[c].short
            }))}
            value={category}
            onChange={setCategory}
          /> : null}
        <Radio label="Range" options={RANGES} value={range} onChange={setRange} />
      </div>
      <div className={`grid gap-3 ${markets.length > 1 ? 'lg:grid-cols-2' : ''}`}>
        {markets.map((m, i) => <MarketChart
          key={m.market}
          title={`${MARKETS[m.market].label}${metric === 'longshort' || metric === 'percentile' ? ` · ${CATEGORIES[category].label}` : ''}`}
          rows={chartRows[i]}
          series={series}
          unit={unit}
          domain={scale.domain}
          ticks={scale.ticks}
          refs={refs}
        />)}
      </div>
      <CrossMarket alignment={alignment} category={category} range={range} onCategory={setCategory} />
      <Notes wti={wti} brent={brent} report={report} />
    </section>
  )
})
