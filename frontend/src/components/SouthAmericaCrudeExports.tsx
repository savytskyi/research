import { useMemo, useState } from 'react'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { inRange, NAMED, OTHERS, RANGES, SERIES, type MonthRow, type Range, type SourceKey } from '../../shared/lib/southAmericaCrude'
import { DataFreshness } from './DataFreshness'
import { SouthAmericaCrudeGrowthPanel } from './SouthAmericaCrudeGrowth'
import type { SouthAmericaCrudeExports } from '../../shared/types/southAmericaCrude'
import { monthLabel } from '../../shared/lib/format'

// South American crude oil exports by country, on the Supply & Demand page.
// Everything is computed by /api/south-america-crude-exports; this panel only lays it out in mb/d.

/** Incomplete months stay readable but visibly lighter than complete ones. */
const INCOMPLETE_OPACITY = 0.55
const NAME: Record<string, string> = Object.fromEntries([...SERIES.map(s => [s.iso2, s.name]), ...OTHERS.members.map(m => [m.iso2, m.name])])
const SOURCE_SHORT: Record<SourceKey, string> = { jodi: 'JODI', comtrade_volume: 'Comtrade vol.', comtrade_mass: 'Comtrade mass×factor' }

const mbd = (kbd: number | null | undefined, digits = 2) => kbd == null ? '—' : (kbd / 1000).toFixed(digits)
const signedKbd = (kbd: number) => `${kbd > 0 ? '+' : kbd < 0 ? '−' : ''}${Math.abs(Math.round(kbd)).toLocaleString('en-US')} kb/d`
const names = (codes: string[]) => codes.map(c => NAME[c] ?? c).join(', ')

function Stat({ label, value, note }: { label: string; value: React.ReactNode; note?: React.ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge/70 px-3 py-2">
      <p className="text-[10px] uppercase tracking-wider text-muted">{label}</p>
      <p className="mt-0.5 text-sm font-semibold text-foreground">{value}</p>
      {note ? <p className="mt-0.5 text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

type ChartRow = Record<string, number | string | boolean | null> & { period: string; complete: boolean }

function TooltipBody({ row }: { row: MonthRow }) {
  return (
    <div className="max-w-[280px] rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{monthLabel(row.period)} · {row.days} days</p>
      <p className="mt-0.5">{row.total != null
        ? <>Regional total <span className="font-mono font-semibold text-foreground">{mbd(row.total)} mb/d</span></>
        : <span className="text-amber">Incomplete: no total. Reported sum {mbd(row.reportedSum)} mb/d is a lower bound.</span>}</p>
      <table className="mt-1 w-full">
        <tbody>
          {SERIES.map(s => {
            const cell = row.values[s.iso2]
            return (
              <tr key={s.iso2}>
                <td className="pr-2"><span className="mr-1 inline-block h-2 w-2 rounded-sm" style={{ background: s.color }} aria-hidden="true" />{s.name}</td>
                <td className="text-right font-mono text-foreground">{cell ? mbd(cell.kbd) : <span className="text-amber">n/r</span>}</td>
                <td className="pl-2 text-[10px] text-muted">{cell ? SOURCE_SHORT[cell.source] : ''}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {row.othersMissing.length ? <p className="mt-1 text-[10px] text-muted">Others not reported: {names(row.othersMissing)}</p> : null}
      {row.placeholderZeros.length ? <p className="mt-0.5 text-[10px] text-amber">JODI placeholder zero ignored: {names(row.placeholderZeros)}</p> : null}
    </div>
  )
}

/** One row per named exporter: a cell per month, filled when reported (dimmer when not from JODI). */
function CoverageStrip({ rows }: { rows: MonthRow[] }) {
  return (
    <div className="mt-2" aria-label="Reporting coverage by country and month">
      {NAMED.map(c => (
        <div key={c.iso2} className="flex items-center gap-2">
          <span className="w-16 shrink-0 truncate text-[10px] text-muted">{c.name}</span>
          <div className="flex h-2 min-w-0 flex-1">
            {rows.map(r => {
              const cell = r.values[c.iso2]
              return <span
                key={r.period}
                className="h-full flex-1"
                title={`${c.name} ${monthLabel(r.period)}: ${cell ? `${mbd(cell.kbd)} mb/d · ${SOURCE_SHORT[cell.source]}` : 'not reported'}`}
                style={{ background: cell ? c.color : 'rgb(var(--color-edge))', opacity: cell ? (cell.source === 'jodi' ? 0.9 : 0.5) : 1 }}
              />
            })}
          </div>
        </div>
      ))}
      <p className="mt-1 text-[10px] text-muted">Coverage: bright = JODI, dim = UN Comtrade fallback, dark = not reported.</p>
    </div>
  )
}

type Loaded = { data: SouthAmericaCrudeExports | null; error: string | null; loading: boolean }

/** The stacked exports chart and, immediately below it, the export-growth chart, from one request. */
export function SouthAmericaCrudeSection() {
  const loaded = useApi(signal => api.southAmericaCrude(signal), [])
  return (
    <>
      <SouthAmericaCrudeExportsPanel loaded={loaded} />
      <SouthAmericaCrudeGrowthPanel data={loaded.data} loading={loaded.loading} error={loaded.error} />
    </>
  )
}

export function SouthAmericaCrudeExportsPanel({ loaded }: { loaded: Loaded }) {
  const [range, setRange] = useState<Range>('ALL')
  const [hidden, setHidden] = useState<Set<string>>(new Set())
  const [completeOnly, setCompleteOnly] = useState(false)
  const data = loaded.data
  const rows = useMemo(() => data ? inRange(data.rows, range) : [], [data, range])
  const chartRows = useMemo<ChartRow[]>(() => rows.map(r => {
    const out: ChartRow = { period: r.period, complete: r.complete }
    for (const s of SERIES) {
      const cell = r.values[s.iso2]
      out[s.iso2] = cell && !hidden.has(s.iso2) && (r.complete || !completeOnly) ? cell.kbd / 1000 : null
    }
    return out
  }), [rows, hidden, completeOnly])
  const byPeriod = useMemo(() => new Map(rows.map(r => [r.period, r])), [rows])
  // One tick per year (January), thinned to every other year on long ranges.
  const yearTicks = useMemo(() => {
    const januaries = rows.filter(r => r.period.endsWith('-01')).map(r => r.period)
    return januaries.length > 8 ? januaries.filter((_, k) => k % 2 === (januaries.length - 1) % 2) : januaries
  }, [rows])

  const title = data?.title ?? 'South American Crude Oil Exports'
  const shell = (body: React.ReactNode) => (
    <section id="south-america-crude-exports" className="min-w-0 scroll-mt-4 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-edge px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">{title} <span className="normal-case tracking-normal text-muted">(mb/d)</span></h2>
        <div className="text-[11px] text-muted">Monthly · crude oil only · all transport modes (not seaborne-only)</div>
        <DataFreshness sources={['jodi', 'comtrade']} className="basis-full" />
      </div>
      {body}
    </section>
  )
  if (loaded.loading && !data) return shell(<p role="status" className="px-4 py-6 text-xs text-muted">Loading South American crude exports…</p>)
  if (loaded.error || !data) return shell(<p className="px-4 py-6 text-xs text-negative">Could not load South American crude exports{loaded.error ? `: ${loaded.error}` : ''}.</p>)
  if (!data.rows.length) return shell(<p className="px-4 py-6 text-xs text-muted">No JODI or Comtrade crude export data is stored for South American countries.</p>)

  const s = data.summary
  const lc = s.latestComplete
  const la = s.latestAvailable
  const incompleteInView = rows.filter(r => !r.complete).length
  const toggle = (iso2: string) => setHidden(prev => {
    const next = new Set(prev)
    if (next.has(iso2)) next.delete(iso2)
    else next.add(iso2)
    return next
  })

  return shell(
    <div className="space-y-3 p-4">
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        <Stat label="Latest complete month" value={lc ? monthLabel(lc.period) : 'None'}
          note={`${s.completeMonths} of ${s.months} months have all seven named exporters`} />
        <Stat
          label="Regional total"
          value={lc ? `${mbd(lc.total)} mb/d` : '—'}
          note={lc ? `${monthLabel(lc.period)}, seven exporters + Others` : 'No complete month'}
        />
        <Stat label="MoM · YoY" value={lc ? <>{lc.mom ? signedKbd(lc.mom.value) : '—'} · {lc.yoy ? signedKbd(lc.yoy.value) : '—'}</> : '—'}
          note="Only against complete months; otherwise —" />
        <Stat
          label="Newest month with data"
          value={la ? monthLabel(la.period) : '—'}
          note={la ? (la.missing.length ? <span className="text-amber">Lower bound {mbd(la.reportedSum)} mb/d · not yet reported: {names(la.missing)}</span> : `${mbd(la.reportedSum)} mb/d`) : undefined}
        />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Time range" className="inline-flex overflow-hidden rounded border border-edge">
          {RANGES.map(r => <button
            key={r}
            type="button"
            aria-pressed={r === range}
            onClick={() => setRange(r)}
            className={`px-2 py-1 text-[11px] font-semibold ${r === range ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
          >
            {r === 'ALL' ? 'All' : r}
          </button>)}
        </div>
        <label className="inline-flex items-center gap-1 text-[11px] text-muted">
          <input type="checkbox" checked={completeOnly} onChange={e => setCompleteOnly(e.target.checked)} /> Complete months only
        </label>
        <div role="group" aria-label="Countries shown" className="flex flex-wrap gap-1">
          {SERIES.map(c => (
            <button
              key={c.iso2}
              type="button"
              aria-pressed={!hidden.has(c.iso2)}
              onClick={() => toggle(c.iso2)}
              className={`inline-flex items-center gap-1 rounded border border-edge px-1.5 py-0.5 text-[11px] ${hidden.has(c.iso2) ? 'text-muted line-through opacity-60' : 'text-foreground'}`}
            >
              <span className="inline-block h-2 w-2 rounded-sm" style={{ background: c.color }} aria-hidden="true" />{c.name}
            </button>
          ))}
        </div>
      </div>

      {incompleteInView ? (
        <p role="note" className="rounded border border-amber/30 bg-amber/5 px-2.5 py-1.5 text-[11px] text-amber">
          {incompleteInView} of {rows.length} months in view are incomplete (faded): at least one named exporter has not reported. Their stacks are lower bounds. A
            shorter faded bar is missing data, not a decline.
        </p>
      ) : null}

      <div className="h-72">
        <RowsChart
          rows={chartRows}
          height={'100%'}
          x={{ kind: 'category', value: 'period', tick: (p: string) => p.slice(0, 4), ticks: yearTicks }}
          formatAxis={{ left: (v: number) => `${v.toFixed(1)}` }}
          legend={false}
          series={[
            ...SERIES.map(c => ({
              id: String(c.iso2),
              value: c.iso2,
              label: c.name,
              kind: 'bar' as const,
              color: c.color,
              stack: String('exports'),
              bars: (r: ChartRow) => ({ opacity: r.complete ? 1 : INCOMPLETE_OPACITY }),
            })),
          ]}
          tooltip={(_row, label) => {
            const active = true
            const row = active && typeof label === 'string' ? byPeriod.get(label) : undefined
            return row ? <TooltipBody row={row} /> : null
          }}
        />
      </div>
      <CoverageStrip rows={rows} />

      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer font-semibold text-subtle">Coverage and sources by country</summary>
        <table className="mt-2 w-full text-left">
          <thead>
            <tr className="text-[10px] uppercase tracking-wider">
              <th className="py-1">Country</th>
              <th>Latest</th>
              <th className="text-right">mb/d</th>
              <th className="pl-2">Source</th>
              <th className="text-right">Months since {monthLabel(s.firstPeriod)}</th>
              <th className="pl-2">By source</th>
            </tr>
          </thead>
          <tbody>
            {s.countries.map(c => (
              <tr key={c.iso2} className="border-t border-edge/50 text-subtle">
                <td className="py-1">{c.name}</td>
                <td>{monthLabel(c.latest?.period)}</td>
                <td className="text-right font-mono">{mbd(c.latest?.kbd, 3)}</td>
                <td className="pl-2">{c.latest ? SOURCE_SHORT[c.latest.source] : '—'}</td>
                <td className="text-right">{c.reported} / {s.months}</td>
                <td className="pl-2">{Object.entries(c.sources).map(([k, n]) => `${SOURCE_SHORT[k as SourceKey]} ${n}`).join(' · ')}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <ul className="mt-2 space-y-0.5">{data.notes.map(n => <li key={n}>• {n}</li>)}</ul>
        <p className="mt-1">Others = {names(OTHERS.members.map(m => m.iso2))} (UN M49 South America; Trinidad and Tobago is Caribbean and excluded).</p>
      </details>
    </div>
  )
}
