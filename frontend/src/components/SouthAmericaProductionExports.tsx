import { useMemo, useState } from 'react'
import { RowsChart, parseChartDash } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { inRange, RANGES, type Range } from '../../shared/lib/southAmericaCrude'
import { chartRows, isYoy, ratioDetail, type ChartRow, type CountryMonth, type Missing, type Yoy } from '../../shared/lib/southAmericaProductionExports'
import type { SouthAmericaProductionExports } from '../../shared/types/southAmericaProductionExports'
import { DataFreshness } from './DataFreshness'
import { monthLabel } from '../../shared/lib/format'

// South America: crude production vs. exports, on the Supply & Demand page.
// Everything is computed by /api/south-america-production-exports; this panel only lays it out.

type Country = SouthAmericaProductionExports['countries'][number]

const PRODUCTION = '#4cc9f0'
const EXPORTS = '#f5b942'
const CROSS = '#8b98a8'
const SOURCE_SHORT: Record<string, string> = { jodi: 'JODI', eia: 'EIA', comtrade_volume: 'Comtrade vol.', comtrade_mass: 'Comtrade mass×factor' }

const mbd = (kbd: number | null | undefined, digits = 2) => kbd == null ? '—' : (kbd / 1000).toFixed(digits)
const signed = (kbd: number) => `${kbd > 0 ? '+' : kbd < 0 ? '−' : ''}${Math.abs(Math.round(kbd)).toLocaleString('en-US')}`
const shiftYear = (period: string) => `${Number(period.slice(0, 4)) + 1}${period.slice(4)}`
const yoyText = (y: Yoy | Missing | null | undefined) => isYoy(y) ? `${signed(y.value)} kb/d` : '—'
const yoyNote = (y: Yoy | Missing | null | undefined) => isYoy(y)
  ? <>{y.pct == null ? '' : `${y.pct > 0 ? '+' : ''}${y.pct.toFixed(1)}% · `}{monthLabel(shiftYear(y.from))} vs {monthLabel(y.from)}{y.mixedSources ? <span className="text-amber"> · source changes</span> : null}</>
  : <span className="text-amber">{y?.reason ?? 'no common month'}</span>

function Stat({ label, value, note }: { label: string; value: React.ReactNode; note?: React.ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge/70 px-2.5 py-1.5">
      <p className="truncate text-[10px] uppercase tracking-wider text-muted">{label}</p>
      <p className="mt-0.5 text-sm font-semibold text-foreground">{value}</p>
      {note ? <p className="mt-0.5 text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

/** A dot only where a line has a single isolated point (it would otherwise be invisible). */
function isolatedDot(data: ChartRow[], key: keyof ChartRow, color: string) {
  return (_: ChartRow, index: number) => data[index]?.[key] != null && data[index - 1]?.[key] == null && data[index + 1]?.[key] == null
    ? { radius: 2.5, fill: color } : undefined
}

function TooltipBody({ row, crossLabel }: { row: CountryMonth; crossLabel: string }) {
  const ratio = ratioDetail(row)
  return (
    <div className="max-w-[260px] rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{monthLabel(row.period)}</p>
      <table className="mt-1 w-full"><tbody>
        <tr><td className="pr-2"><span className="mr-1 inline-block h-0.5 w-3 align-middle" style={{ background: PRODUCTION }} />Production</td>
          <td className="text-right font-mono text-foreground">{row.production ? mbd(row.production.kbd, 3) : <span className="text-amber">n/r</span>}</td>
          <td className="pl-2 text-[10px] text-muted">{row.production ? SOURCE_SHORT[row.production.source] : ''}</td></tr>
        <tr>
          <td className="pr-2"><span className="mr-1 inline-block h-0.5 w-3 align-middle" style={{ background: EXPORTS }} />Exports</td>
          <td className="text-right font-mono text-foreground">
            {row.exports ? mbd(
              row.exports.kbd,
              3
            ) : <span className="text-amber">
              {row.exportPlaceholder ? 'placeholder 0' : 'n/r'}
            </span>}
          </td>
          <td className="pl-2 text-[10px] text-muted">{row.exports ? SOURCE_SHORT[row.exports.source] : ''}</td>
        </tr>
        <tr><td className="pr-2 text-muted">{crossLabel}</td><td className="text-right font-mono">{mbd(row.crossCheck, 3)}</td><td /></tr>
      </tbody></table>
      {ratio ? <p className="mt-1">Exports ÷ production <span className="font-mono text-foreground">
        {ratio.value.toFixed(2)}
      </span>{ratio.flag ? <span className="block text-[10px] text-amber">
        {ratio.flag}
      </span> : null}</p> : null}
      <p className="mt-0.5 text-[10px] text-muted">mb/d. Solid = JODI; dashed = fallback source.</p>
    </div>
  )
}

function CountryCard({ country, range }: { country: Country; range: Range }) {
  const rows = useMemo(() => inRange(country.rows, range), [country.rows, range])
  const data = useMemo(() => chartRows(rows), [rows])
  const byPeriod = useMemo(() => new Map(rows.map(r => [r.period, r])), [rows])
  const yearTicks = useMemo(() => {
    const januaries = rows.filter(r => r.period.endsWith('-01')).map(r => r.period)
    return januaries.length > 6 ? januaries.filter((_, k) => k % 2 === (januaries.length - 1) % 2) : januaries
  }, [rows])
  const c = country.common
  const lp = country.latestProduction
  const lx = country.latestExports
  const hasCross = data.some(r => r.cross != null)
  const prodSources = Object.keys(country.coverage.productionBySource).map(s => SOURCE_SHORT[s]).join(' + ')
  const expSources = Object.keys(country.coverage.exportsBySource).map(s => SOURCE_SHORT[s]).join(' + ')

  return (
    <article className="min-w-0 rounded-lg border border-edge/70 p-3" aria-label={`${country.name} crude production and exports`}>
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="text-xs font-bold uppercase tracking-[0.14em] text-foreground">{country.name}</h3>
        <span className="text-[10px] text-muted">Common month <span className="font-semibold text-foreground">{monthLabel(c?.period)}</span></span>
      </div>
      <div className="mt-2 grid content-start grid-cols-2 gap-1.5 sm:grid-cols-3 xl:min-h-[192px]">
        <Stat label="Production" value={lp ? `${mbd(lp.kbd)} mb/d` : '—'} note={lp ? `${monthLabel(lp.period)} · ${SOURCE_SHORT[lp.source]}` : undefined} />
        <Stat
          label="Exports"
          value={lx ? `${mbd(lx.kbd)} mb/d` : '—'}
          note={lx ? <span className={country.datesDiffer ? 'text-amber' : undefined}>{monthLabel(lx.period)} · {SOURCE_SHORT[lx.source]}</span> : undefined}
        />
        <Stat
          label="Exports ÷ prod."
          value={c?.ratio?.comparable ? c.ratio.value.toFixed(2) : '—'}
          note={c?.ratio ? (c.ratio.flag ? <span className="text-amber">{c.ratio.comparable ? '' : `${c.ratio.value.toFixed(2)}, mixed sources · `}{c.ratio.value > 1 ? 'exports > production' : 'not comparable'} (see notes)</span> : `${monthLabel(c.period)}, both JODI`) : 'no comparable month'}
        />
        <Stat label="Prod. YoY" value={yoyText(c?.productionYoy)} note={yoyNote(c?.productionYoy)} />
        <Stat label="Export YoY" value={yoyText(c?.exportsYoy)} note={yoyNote(c?.exportsYoy)} />
        <Stat label="Cross-check" value={yoyText(c?.crossCheck?.yoy)}
          note={<>YoY · {country.crossCheckLabel}{c?.crossCheck?.kbd != null ? ` · ${mbd(c.crossCheck.kbd)} mb/d` : ''}</>} />
      </div>

      <div className="mt-2 h-48">
        <RowsChart
          rows={data}
          height="100%"
          legend={false}
          x={{ kind: 'category', value: 'period', ticks: yearTicks, tick: value => value.slice(0, 4) }}
          domain={{ left: [0, 'auto'] }}
          formatAxis={{ left: value => value.toFixed(1) }}
          series={[
            ...(hasCross
              ? [
                  {
                    id: 'cross',
                    value: 'cross',
                    label: country.crossCheckLabel,
                    color: CROSS,
                    width: 1,
                    dash: parseChartDash('2 3'),
                  },
                ]
              : []),
            {
              id: 'prodAlt',
              value: 'prodAlt',
              label: 'Production (EIA)',
              color: PRODUCTION,
              width: 1.5,
              dash: parseChartDash('4 3'),
              dots: isolatedDot(data, 'prodAlt', PRODUCTION),
            },
            {
              id: 'prod',
              value: 'prod',
              label: 'Production (JODI)',
              color: PRODUCTION,
              width: 1.75,
              dots: isolatedDot(data, 'prod', PRODUCTION),
            },
            {
              id: 'expAlt',
              value: 'expAlt',
              label: 'Exports (Comtrade)',
              color: EXPORTS,
              width: 1.5,
              dash: parseChartDash('4 3'),
              dots: isolatedDot(data, 'expAlt', EXPORTS),
            },
            {
              id: 'exp',
              value: 'exp',
              label: 'Exports (JODI)',
              color: EXPORTS,
              width: 1.75,
              dots: isolatedDot(data, 'exp', EXPORTS),
            },
          ]}
          tooltip={(_, label) => {
            const row = byPeriod.get(String(label))
            return row ? <TooltipBody row={row} crossLabel={country.crossCheckLabel} /> : null
          }}
        />
      </div>
      <p className="mt-1 text-[10px] leading-4 text-muted">
        <span style={{ color: PRODUCTION }}>━</span> Production ({prodSources || '—'}) · <span style={{ color: EXPORTS }}>━</span> Exports ({expSources || '—'}){hasCross ? <> · <span style={{ color: CROSS }}>┅</span> {country.crossCheckLabel}</> : null}. Dashed = non-JODI fallback; gaps = not reported.
      </p>
      {country.flags.length ? (
        <ul className="mt-1.5 space-y-0.5 text-[10px] leading-4 text-amber">{country.flags.map(f => <li key={f}>• {f}</li>)}</ul>
      ) : null}
    </article>
  )
}

export function SouthAmericaProductionExportsPanel() {
  const loaded = useApi(signal => api.southAmericaProductionExports(signal), [])
  const [range, setRange] = useState<Range>('10Y')
  const data = loaded.data
  const title = data?.title ?? 'South America: Crude Production vs. Exports'
  const shell = (body: React.ReactNode) => (
    <section id="south-america-production-exports" className="min-w-0 scroll-mt-4 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-edge px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">{title} <span className="normal-case tracking-normal text-muted">(mb/d)</span></h2>
        <div className="text-[11px] text-muted">Monthly · crude oil incl. lease condensate · exports all transport modes</div>
        <DataFreshness sources={['jodi', 'eia_international', 'opec', 'comtrade']} className="basis-full" />
      </div>
      {body}
    </section>
  )
  if (loaded.loading && !data) return shell(<p role="status" className="px-4 py-6 text-xs text-muted">Loading South American crude production and exports…</p>)
  if (loaded.error || !data) return shell(<p className="px-4 py-6 text-xs text-negative">Could not load South American crude production and exports{loaded.error ? `: ${loaded.error}` : ''}.</p>)

  return shell(
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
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
        <p className="text-[11px] text-muted">Each country is compared in its latest month with both production and exports.</p>
      </div>

      <div className="grid gap-3 xl:grid-cols-3">
        {data.countries.map(c => <CountryCard key={c.iso2} country={c} range={range} />)}
      </div>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[560px] text-left text-[11px]">
          <caption className="pb-1 text-left text-[10px] uppercase tracking-wider text-muted">Incremental supply: year-on-year change at each country's latest common month (kb/d)</caption>
          <thead><tr className="text-[10px] uppercase tracking-wider text-muted">
            <th className="py-1">Country</th>
            <th>Month</th>
            <th className="text-right">Production YoY</th>
            <th className="text-right">Export YoY</th>
            <th className="text-right">Export change − production change</th>
            <th className="pl-3">Note</th>
          </tr></thead>
          <tbody>
            {data.countries.map(({ iso2, name, common: c, lastFullComparison }) => (
              <tr key={iso2} className="border-t border-edge/50 text-subtle">
                <td className="py-1 font-semibold text-foreground">{name}</td>
                <td>{monthLabel(c?.period)}</td>
                <td className="text-right font-mono">{isYoy(c?.productionYoy) ? signed(c.productionYoy.value) : '—'}</td>
                <td className="text-right font-mono">{isYoy(c?.exportsYoy) ? signed(c.exportsYoy.value) : '—'}</td>
                <td className={`text-right font-mono ${c?.exportMinusProduction == null ? '' : c.exportMinusProduction < 0 ? 'text-amber' : 'text-foreground'}`}>
                  {c?.exportMinusProduction == null ? '—' : signed(c.exportMinusProduction)}
                </td>
                <td className="pl-3 text-[10px] text-muted">
                  {!isYoy(c?.exportsYoy) ? <span className="text-amber">Export YoY unavailable: {c?.exportsYoy?.reason}{lastFullComparison ? `; last month with both changes ${monthLabel(lastFullComparison)}` : ''}.</span>
                    : !isYoy(c?.productionYoy) ? <span className="text-amber">Production YoY unavailable: {c?.productionYoy?.reason}.</span>
                      : c?.exportMinusProduction != null && c.exportMinusProduction < 0 ? 'Exports grew less than production.' : 'Exports grew at least as much as production.'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="mt-1 text-[10px] leading-4 text-muted">
          A negative difference means exports grew less than production in that month. It is not domestic consumption: refinery intake, stock changes,
          imports, lifting timing and source definitions all sit between the two series. Single-month changes in customs and JODI export data are noisy.
        </p>
      </div>

      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer font-semibold text-subtle">Sources, coverage and limitations</summary>
        <table className="mt-2 w-full text-left">
          <thead>
            <tr className="text-[10px] uppercase tracking-wider">
              <th className="py-1">Country</th>
              <th>Production months (by source)</th>
              <th>Export months (by source)</th>
              <th className="text-right">Both</th>
            </tr>
          </thead>
          <tbody>
            {data.countries.map(c => (
              <tr key={c.iso2} className="border-t border-edge/50 text-subtle">
                <td className="py-1">{c.name}</td>
                <td>{c.coverage.production} / {c.coverage.months} ({Object.entries(c.coverage.productionBySource).map(([k, n]) => `${SOURCE_SHORT[k]} ${n}`).join(' · ')})</td>
                <td>{c.coverage.exports} / {c.coverage.months} ({Object.entries(c.coverage.exportsBySource).map(([k, n]) => `${SOURCE_SHORT[k]} ${n}`).join(' · ') || 'none'})</td>
                <td className="text-right">{c.coverage.both}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <ul className="mt-2 space-y-0.5">{data.notes.map(n => <li key={n}>• {n}</li>)}</ul>
        <ul className="mt-2 space-y-0.5">
          {data.inputs.map(i => <li key={i.name}>{i.name}: data to {monthLabel(i.newestPeriod)} <span className="font-mono text-[10px]">({i.path})</span></li>)}
        </ul>
        <p className="mt-1">Months since {monthLabel(data.firstPeriod)}.</p>
      </details>
    </div>
  )
}
