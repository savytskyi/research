import { memo, useState } from 'react'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { formatDate, formatOrdinal as ordinal } from '../../shared/lib/format'
import { calendarRows, CATEGORIES } from '../lib/positioningCategories'
import { positioningAggregates, type LegResponses } from '../lib/positioningData'
import { AGGREGATE_IDS, AGGREGATES, divergenceText, EXCLUDED, levelExtreme, type AggregateId, type AggregateWeek, type Aggregates } from '../lib/positioningAggregates'
import { LEGS, REPORTS, type CotReport, type LegId } from '../lib/specPositioning'
import { positioningLabel } from '../../shared/lib/positioningTerms'
import { DataFreshness } from './DataFreshness'
import { level, percent, signed } from '../lib/numbers'

// Managed money vs managed money + other reportables, WTI + Brent, on the Speculative Oil Positioning panel.
// Arithmetic: lib/positioningAggregates.ts. Reuses the panel's loaded COT histories.

type Range = '2y' | '5y' | 'all'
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
/** Market identity, as in the trader-category cross-market chart (validated pair on rgb(var(--color-panel))). */
const MARKET = { wti: '#9085e9', brent: '#c98500' } as const
const NET = '#e2e8f0'
const GAP = '#9aa5b4'

const shiftYears = (week: string, years: number) => `${Number(week.slice(0, 4)) - years}${week.slice(4)}`
const yearTicks = (rows: Array<{ week: string }>) => {
  const seen = new Set<string>()
  return rows.filter(r => {
    const y = r.week.slice(0, 4)
    if (seen.has(y)) return false
    seen.add(y)
    return true
  }).map(r => r.week)
}
function niceDomain(values: number[]): { domain: [number, number]; ticks: number[] } {
  const lo = Math.min(0, ...values)
  const hi = Math.max(0, ...values)
  const raw = Math.max(hi - lo, 1) / 6
  const mag = Math.pow(10, Math.floor(Math.log10(raw)))
  const step = [1, 2, 2.5, 5, 10].map(f => f * mag).find(v => v >= raw)!
  const domain: [number, number] = [Math.floor(lo / step) * step, Math.ceil(hi / step) * step]
  const ticks: number[] = []
  for (let v = domain[0]; v <= domain[1] + step / 2; v += step) ticks.push(Math.round(v / step) * step)
  return { domain, ticks }
}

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

/** What each chart contains, in the report's own category names. */
function Composition({ legs, report }: { legs: LegId[]; report: CotReport }) {
  const wti = legs.filter(id => LEGS[id].benchmark === 'wti').map(id => `${LEGS[id].label} (${LEGS[id].code})`).join(' + ')
  const card = (id: AggregateId) => (
    <div key={id} className="rounded-lg border border-edge px-3 py-2">
      <p className="text-[10px] uppercase tracking-[0.12em] text-muted">
        <span className="mr-1 inline-block h-2 w-2 rounded-full align-middle" style={{ background: AGGREGATES[id].color }} />
        {AGGREGATES[id].label} {AGGREGATES[id].official ? '· official category' : '· analyst aggregate, not an official category'}
      </p>
      <p className="text-[11px] leading-4 text-subtle">
        {AGGREGATES[id].categories.map(c => CATEGORIES[c].label).join(' + ')} · long and short excluding spread positions · {wti} plus ICE Brent {report === 'combined' ? 'futures and options' : 'futures'} (ICE Futures Europe report) · disaggregated, {REPORTS[report].text}{report === 'combined' ? ' (options delta-adjusted; futures already included)' : ''}.
      </p>
      <p className="text-[11px] leading-4 text-muted">
        {id === 'mm'
          ? CATEGORIES.mm.definition
          : 'Adds Other Reportables, the residual category: every reportable trader not classified as PMPU, swap dealer or managed money (for example proprietary trading firms, family offices and some corporates). Neither the CFTC nor ICE calls this sum "speculative"; it is shown under its literal composition.'}
      </p>
    </div>
  )
  return <div className="grid gap-2 lg:grid-cols-2">{AGGREGATE_IDS.map(card)}</div>
}

function SummaryTable({ data, report, basket }: { data: Aggregates; report: CotReport; basket: string }) {
  const r = data.rows.at(-1)!
  const years = data.rollingWeeks / 52
  const row = (id: AggregateId) => {
    const v = r.values[id]
    const label = positioningLabel(v.net, levelExtreme(v.pctRolling.net))
    return (
      <tr key={id} className="border-b border-edge/50">
        <th
          scope="row"
          className="py-1 pr-2 text-left font-normal"
        >
          <span
            className="mr-1 inline-block h-2 w-2 rounded-full"
            style={{ background: AGGREGATES[id].color }}
          />
          {AGGREGATES[id].short}
        </th>
        <td className="px-1.5 py-1 text-right font-mono">{level(v.long)}<span className="block text-[10px] text-muted">{signed(v.change1w.long, 1)}</span></td>
        <td className="px-1.5 py-1 text-right font-mono">{level(v.short)}<span className="block text-[10px] text-muted">{signed(v.change1w.short, 1)}</span></td>
        <td className="px-1.5 py-1 text-right font-mono text-foreground">{signed(v.net, 1)}</td>
        <td className="px-1.5 py-1 text-right font-mono">{signed(v.change1w.net, 1)}</td>
        <td className="px-1.5 py-1 text-right font-mono">{signed(v.change4w.net, 1)}</td>
        <td className="px-1.5 py-1 text-right font-mono">{ordinal(v.pctRolling.net)}</td>
        <td className="px-1.5 py-1 text-right font-mono">{ordinal(v.pctAll.net)}</td>
        <td className="px-1.5 py-1 text-right font-mono">{percent(v.netPctOi)}</td>
        <td className="px-1.5 py-1 text-left">{label}</td>
      </tr>
    )
  }
  return (
    <div className="min-w-0 overflow-x-auto">
      <table className="w-full min-w-[52rem] text-[11px] text-subtle">
        <caption className="pb-1 text-left text-muted">
          {basket} · positions WTI {formatDate(r.wtiDate)}, Brent {formatDate(r.brentDate)} · est. published {formatDate(r.release)}{r.available ? ` · first collected ${formatDate(r.available)}` : ''} · million bbl (= thousand contracts), {REPORTS[report].text}
        </caption>
        <thead className="text-muted">
          <tr className="border-b border-edge">
            <th scope="col" className="py-1 pr-2 text-left font-normal">Series</th>
            {[
              'Long',
              'Short',
              'Net',
              '1w Δ net',
              '4w Δ net',
              `${years}Y pct`,
              `Since ${data.since.slice(
                0,
                4
              )}`,
              'Net % OI'
            ].map(h => <th
              key={h}
              scope="col"
              className="px-1.5 py-1 text-right font-normal"
            >
              {h}
            </th>)}
            <th scope="col" className="px-1.5 py-1 text-left font-normal">Positioning ({years}Y)</th>
          </tr>
        </thead>
        <tbody>
          {AGGREGATE_IDS.map(row)}
          <tr className="text-muted">
            <th
              scope="row"
              className="py-1 pr-2 text-left font-normal"
            ><span
                className="mr-1 inline-block h-0.5 w-3 align-middle"
                style={{ background: GAP }}
              />Difference = OTH</th>
            <td />
            <td />
            <td className="px-1.5 py-1 text-right font-mono">{signed(r.gap.net, 1)}</td>
            <td className="px-1.5 py-1 text-right font-mono">{signed(r.gap.change1w, 1)}</td>
            <td className="px-1.5 py-1 text-right font-mono">{signed(r.gap.change4w, 1)}</td>
            <td colSpan={4} className="px-1.5 py-1 text-left">other-reportables net, {basket}</td>
          </tr>
        </tbody>
      </table>
      <p className="mt-1 text-[10px] leading-4 text-muted">
        Small figures under long and short are their 1-week changes. Percentiles: share of weeks with a lower net, using only weeks up to this one; "{years}Y" is aligned reports in the trailing {data.rollingWeeks} weeks
        (needs {data.minRollingWeeks}). Positioning words: direction from the sign of net, level from the {years}Y percentile (≥ 90th high, ≤ 10th low). Net % OI divides by WTI + Brent open interest, which includes every category.
      </p>
    </div>
  )
}

type Row = { week: string; date: string | null; [k: string]: number | string | null }

function StackTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: Row }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  if (!row.date) return <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-amber shadow-panel">Week of {formatDate(row.week)}: no complete WTI + Brent report</div>
  const line = (color: string, name: string, v: unknown) => <p><span
    className="mr-1 inline-block h-2 w-2 rounded-full"
    style={{ background: color }}
  />{name} <b className="font-mono">{signed(v as number, 1)} mb</b></p>
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="mb-1 font-semibold text-foreground">Positions {formatDate(String(row.date))}</p>
      {line(MARKET.wti, 'WTI long', row.wtiLong)}{line(MARKET.brent, 'Brent long', row.brentLong)}
      {line(MARKET.wti, 'WTI short', row.wtiShortNeg)}{line(MARKET.brent, 'Brent short', row.brentShortNeg)}
      {line(NET, 'Net', row.net)}
    </div>
  )
}

function StackChart({ id, rows, domain, ticks, basket }: {
  basket: string;
  id: AggregateId;
  rows: Array<{
    week: string;
    row: AggregateWeek | null
  }>;
  domain: [number, number];
  ticks: number[]
}) {
  const data: Row[] = rows.map(({ week, row }) => {
    const v = row?.values[id]
    return {
      week,
      date: row?.date ?? null,
      wtiLong: v?.wti.long ?? null,
      brentLong: v?.brent.long ?? null,
      wtiShortNeg: v ? -v.wti.short : null,
      brentShortNeg: v ? -v.brent.short : null,
      net: v?.net ?? null
    }
  })
  const areas = [
    { key: 'wtiLong', name: 'WTI long', color: MARKET.wti, opacity: 0.75 },
    { key: 'brentLong', name: 'Brent long', color: MARKET.brent, opacity: 0.75 },
    { key: 'wtiShortNeg', name: 'WTI short', color: MARKET.wti, opacity: 0.4 },
    { key: 'brentShortNeg', name: 'Brent short', color: MARKET.brent, opacity: 0.4 }
  ]
  return (
    <figure className="min-w-0">
      <figcaption className="text-[11px] text-subtle">
        <span className="mr-1 inline-block h-2 w-2 rounded-full" style={{ background: AGGREGATES[id].color }} />
        <b>{AGGREGATES[id].label}</b> <span className="text-muted">· {basket} · million bbl</span>
      </figcaption>
      <ul className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-subtle" aria-label="Legend">
        {areas.map(a => <li key={a.key}>
          <span
            className="mr-1 inline-block h-2.5 w-2.5 rounded-sm align-middle"
            style={{
              background: a.color,
              opacity: a.opacity
            }}
          />
          {a.name}
          {a.key.endsWith('Neg') ? ' (below 0)' : ''}
        </li>)}
        <li><span className="mr-1 inline-block h-0.5 w-3 align-middle" style={{ background: NET }} />Net (long − short)</li>
      </ul>
      <div className="h-72">
        <RowsChart
          rows={data}
          height="100%"
          legend={false}
          x={{ kind: 'category', value: 'week', ticks: yearTicks(data), tick: value => value.slice(0, 4) }}
          fixedAxis={{ left: domain }}
          yTicks={{ left: ticks }}
          formatAxis={{ left: value => value.toLocaleString('en-US') }}
          references={[{ value: 0, label: '', color: 'rgb(var(--color-edge))' }]}
          series={[
            ...areas.map(a => ({
              id: a.key,
              value: a.key,
              label: a.name,
              kind: 'area' as const,
              stack: 'pos',
              fill: a.color,
              fillOpacity: a.opacity,
            })),
            { id: 'net', value: 'net', label: 'Net (long − short)', color: NET },
          ]}
          tooltip={(row, _, entries) => <StackTooltip active payload={rowTooltipEntries(row, entries)} />}
        />
      </div>
    </figure>
  )
}

function NetTooltip({ active, payload }: { active?: boolean; payload?: Array<{ name: string; value: number | null; color: string; payload: Row }> }) {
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
      />{p.name} <b className="font-mono">{signed(p.value, 1)} mb</b></p>) : null}
    </div>
  )
}


function NetChart({ rows, basket }: { rows: Array<{ week: string; row: AggregateWeek | null }>; basket: string }) {
  const data: Row[] = rows.map(({ week, row }) => ({
    week,
    date: row?.date ?? null,
    mm: row?.values.mm.net ?? null,
    mmOth: row?.values.mm_oth.net ?? null,
    gap: row?.gap.net ?? null
  }))
  const { domain, ticks } = niceDomain(data.flatMap(d => [d.mm, d.mmOth, d.gap]).filter((v): v is number => typeof v === 'number'))
  return (
    <figure className="min-w-0">
      <figcaption className="text-[11px] text-subtle">Net positions compared · {basket} · million bbl · the gap between the two lines is the other-reportables net</figcaption>
      <div className="h-64">
        <RowsChart
          rows={data}
          height="100%"
          x={{ kind: 'category', value: 'week', ticks: yearTicks(data), tick: value => value.slice(0, 4) }}
          fixedAxis={{ left: domain }}
          yTicks={{ left: ticks }}
          formatAxis={{ left: value => value.toLocaleString('en-US') }}
          references={[{ value: 0, label: '', color: 'rgb(var(--color-edge))' }]}
          series={[
            { id: 'mmOth', value: 'mmOth', label: 'MM + OTH net', endLabel: 'MM + OTH', color: AGGREGATES.mm_oth.color },
            { id: 'mm', value: 'mm', label: 'MM net', endLabel: 'MM', color: AGGREGATES.mm.color },
            { id: 'gap', value: 'gap', label: 'Difference (OTH net)', endLabel: 'OTH', color: GAP, dash: [5, 3], width: 1.5 },
          ]}
          tooltip={(row, _, entries) => (
            <NetTooltip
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

function Notes({ data, report }: { data: Aggregates; report: CotReport }) {
  const iceWti = data.legs.includes('ice_wti')
  const recent = data.rows.slice(-8).reverse()
  return (
    <details className="text-[11px] leading-4 text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">Composition, units and dates</summary>
      <div className="mt-2 space-y-1.5">
        <p><b className="text-subtle">Excluded from both series:</b> {EXCLUDED.map(e => `${e.label} (${e.reason})`).join('; ')}.</p>
        <p><b className="text-subtle">CFTC vs ICE:</b> the CFTC classifies NYMEX and ICE WTI traders; ICE Futures Europe classifies its Brent traders under the same four
          category definitions. Managed Money and Other Reportables therefore mean the same thing in both reports, but
          each body classifies from its own trader information and sets its own reporting thresholds, so the same firm
          can sit in different categories in the two reports. Only like categories are summed: WTI MM with Brent MM, WTI OTH with Brent OTH.</p>
        <p><b className="text-subtle">Units and signs:</b> every leg's contract unit is parsed from the report and is 1,000 barrels, so million barrels equal thousand
          contracts; a change in contract size stops the panel with an error. Long and short are gross positions; net
          = long − short; shorts are drawn below zero. Spread positions are left out, so long + spread totals in the reports are larger than the longs shown.</p>
        <p><b className="text-subtle">Dates:</b> Weekly comparisons use final scheduled positions. CFTC normally releases Monday and Wednesday positions on Wednesday and Friday at 15:30 ET. ICE normally releases Tuesday positions on Friday at 18:30 London time. Holidays can change these dates. WTI and Brent are summed only within the same report week (a holiday-shifted Monday report meets
          the Tuesday one); a week either market lacks is left empty, never filled.</p>
        <p><b className="text-subtle">Why one net can fall while the other holds:</b> MM + OTH net = MM net + OTH net, exactly. When managed money sells while other reportables buy (or cover shorts), the
          managed-money line falls and the wider line stays flat; the dashed difference line shows the
          other-reportables net that made up the gap. In Brent, other reportables have been net short in about 95% of
          report weeks since 2011, and their positions occasionally move by more than 20 million barrels in a week, so
          the two series can diverge sharply in a single report. Neither series is a forecast: positioning describes who holds exposure, not where price goes.</p>
        <p><b className="text-subtle">This view:</b> {report === 'combined' ? 'futures-and-options combined reports' : 'futures-only reports'}, {iceWti ? 'including ICE Futures Europe WTI (All Oil Markets)' : 'NYMEX WTI + ICE Brent, without ICE WTI'}. Values are the current stored COT vintage.</p>
        <table className="w-full max-w-2xl text-left">
          <caption className="pb-1 text-left text-muted">Latest aligned weeks · net, million bbl</caption>
          <thead className="text-muted">
            <tr>
              <th className="pr-3 font-normal">WTI / Brent positions</th>
              <th className="pr-3 font-normal">MM net</th>
              <th className="pr-3 font-normal">1w Δ</th>
              <th className="pr-3 font-normal">MM + OTH net</th>
              <th className="pr-3 font-normal">1w Δ</th>
              <th className="font-normal">OTH net</th>
            </tr>
          </thead>
          <tbody className="font-mono">{recent.map(r => (
            <tr key={r.week}>
              <td className="pr-3">{r.wtiDate}{r.brentDate !== r.wtiDate ? ` / ${r.brentDate}` : ''}</td>
              <td className="pr-3">{signed(r.values.mm.net, 1)}</td>
              <td className="pr-3">{signed(r.values.mm.change1w.net, 1)}</td>
              <td className="pr-3">
                {signed(r.values.mm_oth.net, 1)}
              </td>
              <td className="pr-3">
                {signed(r.values.mm_oth.change1w.net, 1)}
              </td>
              <td>
                {signed(r.gap.net, 1)}
              </td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </details>
  )
}

/** Memoized: re-renders only when its legs, coverage, report or basket change (the WTI / Brent split does not apply). */
export const ManagedVsBroad = memo(function ManagedVsBroad({ legs, includeIceWti, report = 'futures', basket }: {
  legs: LegResponses;
  includeIceWti: boolean;
  report?: CotReport;
  basket: string
}) {
  const [range, setRange] = useState<Range>('all')
  // Built once per loaded report and coverage, shared with the other sections and both pages (lib/positioningData.ts).
  const built = positioningAggregates(legs, includeIceWti)
  if (!built.value) return <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">Managed money vs MM + other reportables unavailable: {built.error}</div>
  const data = built.value
  if (!data.rows.length) return <div className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">No week with complete WTI and Brent reports including other reportables. Re-run {report === 'combined' ? 'cftc/43_sync_combined.py' : 'cftc/41_cl_nymex.py'} and cftc/42_brent_ice.py.</div>
  const latest = data.rows.at(-1)!
  const years = RANGES.find(r => r.value === range)!.years
  const from = years ? shiftYears(latest.week, years) : data.rows[0].week
  const rows = calendarRows(data.rows.filter(r => r.week >= from))
  // Both stacked charts share one y-scale so their sizes compare directly.
  const extent = rows.flatMap(({ row }) => row ? AGGREGATE_IDS.flatMap(id => [row.values[id].long, -row.values[id].short]) : [])
  const { domain, ticks } = niceDomain(extent)
  const texts = [divergenceText(latest, 'change1w'), divergenceText(latest, 'change4w')].filter(Boolean)
  return (
    <section className="space-y-3 border-t border-edge pt-3" aria-label="Managed money vs managed money plus other reportables">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">Managed money vs managed money + other reportables</h3>
          <DataFreshness sources={REPORTS[report].sources} />
          <p className="text-[11px] text-muted">{basket} (whole basket; the WTI / Brent split above does not apply here) · gross long, gross short and net · {REPORTS[report].text}{report === 'combined' ? ' (futures-equivalent)' : ''} · million barrels. The wider series (managed money + other reportables) is a dashboard aggregate, not an official CFTC category.</p>
        </div>
        <Radio label="Range" options={RANGES} value={range} onChange={setRange} />
      </div>
      {data.ahead.length ? <p className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
        {data.ahead.map(a => `${a.market === 'wti' ? 'WTI' : 'Brent'} already reported positions of ${formatDate(a.date)}`).join('; ')}; the latest {basket} week below is {formatDate(latest.week)} (positions WTI {formatDate(latest.wtiDate)}, Brent {formatDate(latest.brentDate)}). The newer week is added once the other market reports.
      </p> : null}
      <Composition legs={data.legs} report={report} />
      <SummaryTable data={data} report={report} basket={basket} />
      {texts.length ? <div className="rounded-lg border border-edge bg-ink/40 px-3 py-2 text-[11px] leading-4 text-subtle">
        <b className="text-foreground">Why the two nets differ this week:</b> {texts.join(' ')} <span className="text-muted">Arithmetic decomposition, not a signal.</span>
      </div> : null}
      <div className="grid gap-3 xl:grid-cols-2">
        {AGGREGATE_IDS.map(id => <StackChart key={id} id={id} rows={rows} domain={domain} ticks={ticks} basket={basket} />)}
      </div>
      <NetChart rows={rows} basket={basket} />
      <Notes data={data} report={report} />
    </section>
  )
})
