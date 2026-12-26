import { useMemo, useState } from 'react'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { OTHERS, SOURCE_LABELS, type MonthRow } from '../../shared/lib/southAmericaCrude'
import {
  countryName, DEFAULT_MODE, defaultReference, growth, MATERIAL_KBD, MODE_SPEC, MODES, referenceOptions, signed,
  type Contribution, type Exclusion, type GrowthMode
} from '../lib/southAmericaCrudeGrowth'
import type { SouthAmericaCrudeExports } from '../../shared/types/southAmericaCrude'
import { DataFreshness } from './DataFreshness'
import { monthLabel } from '../../shared/lib/format'

// South American Crude Export Growth. Reuses the rows of
// /api/south-america-crude-exports; every number comes from lib/southAmericaCrudeGrowth.ts (matched coverage).

const UP = '#37d39a'
const DOWN = '#ff6b6b'
const TOTAL = '#4cc9f0'
const TOTAL_KEY = 'TOTAL'

const windowLabel = (periods: string[]) => periods.length === 1 ? monthLabel(periods[0]) : `${monthLabel(periods[0]).slice(0, 3)}–${monthLabel(periods.at(-1))}`
const kbd = (v: number) => `${signed(v)} kb/d`
const names = (codes: string[]) => codes.map(countryName).join(', ')

/** Smallest 1/2/2.5/5 × 10^k at or above `v`, so the symmetric axis gets round ticks. */
function niceCeil(v: number) {
  const pow = 10 ** Math.floor(Math.log10(v))
  return ([1, 2, 2.5, 5, 10].find(m => m * pow >= v) ?? 10) * pow
}

/** Value label at the outer end of each bar: right of positive bars, left of negative ones. */

function Stat({ label, value, note, tone }: { label: string; value: React.ReactNode; note?: React.ReactNode; tone?: 'up' | 'down' }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge/70 px-3 py-2">
      <p className="text-[10px] uppercase tracking-wider text-muted">{label}</p>
      <p className={`mt-0.5 text-sm font-semibold ${tone === 'up' ? 'text-positive' : tone === 'down' ? 'text-negative' : 'text-foreground'}`}>{value}</p>
      {note ? <p className="mt-0.5 text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

function exclusionReason(e: Exclusion) {
  const parts: string[] = []
  if (e.missingCurrent.length) parts.push(`${e.kind === 'lag' ? 'not yet reported' : 'no data'} for ${e.missingCurrent.map(monthLabel).join(', ')}`)
  if (e.missingBase.length) parts.push(`no data for ${e.missingBase.map(monthLabel).join(', ')}`)
  return parts.join('; ')
}

type BarRow = { key: string; name: string; change: number; total: boolean; c?: Contribution }

function TooltipBody({ row, current, base }: { row: BarRow; current: string; base: string }) {
  const c = row.c
  return (
    <div className="max-w-[280px] rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.name} <span className="font-mono">{kbd(row.change)}</span></p>
      {c ? (
        <>
          <p className="mt-0.5">{base}: <span className="font-mono text-foreground">
            {Math.round(c.base).toLocaleString('en-US')}
          </span> kb/d → {current}: <span className="font-mono text-foreground">
              {Math.round(c.current).toLocaleString('en-US')}
            </span> kb/d{c.pct != null ? ` (${c.pct > 0 ? '+' : ''}${c.pct}%)` : ''}</p>
          <p className="mt-0.5 text-[10px] text-muted">Source: {c.sources.base.map(s => SOURCE_LABELS[s]).join(' + ')}{c.sourceChange ? ` → ${c.sources.current.map(s => SOURCE_LABELS[s]).join(' + ')}` : ''}</p>
          {c.sourceChange ? <p className="mt-0.5 text-[10px] text-amber">Source changes between periods: part of the change may be a level difference between sources.</p> : null}
          {c.members ? <p className="mt-0.5 text-[10px] text-muted">Matched members: {names(c.members)}</p> : null}
        </>
      ) : <p className="mt-0.5 text-[10px] text-muted">Sum of the country bars above (matched coverage only).</p>}
    </div>
  )
}

export function SouthAmericaCrudeGrowthPanel({ data, loading, error }: { data: SouthAmericaCrudeExports | null; loading: boolean; error: string | null }) {
  const [mode, setMode] = useState<GrowthMode>(DEFAULT_MODE)
  /** null = automatic (best coverage in the newest 12 months). */
  const [chosen, setChosen] = useState<string | null>(null)
  const rows: MonthRow[] = useMemo(() => data?.rows ?? [], [data])
  const options = useMemo(() => referenceOptions(rows, mode), [rows, mode])
  const auto = useMemo(() => defaultReference(rows, mode), [rows, mode])
  const reference = chosen ?? auto
  const result = useMemo(() => reference ? growth(rows, mode, reference) : null, [rows, mode, reference])

  const shell = (body: React.ReactNode) => (
    <section id="south-america-crude-growth" className="min-w-0 scroll-mt-4 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-edge px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">South American Crude Export Growth <span className="normal-case tracking-normal text-muted">(kb/d)</span></h2>
        <div className="text-[11px] text-muted">Contribution by country · matched coverage only · all transport modes</div>
        <DataFreshness sources={['jodi', 'comtrade']} className="basis-full" />
      </div>
      {body}
    </section>
  )
  if (loading && !data) return shell(<p role="status" className="px-4 py-6 text-xs text-muted">Loading South American crude export growth…</p>)
  if (error || !data) return shell(<p className="px-4 py-6 text-xs text-negative">Could not load South American crude exports{error ? `: ${error}` : ''}.</p>)
  if (!result) return shell(<p className="px-4 py-6 text-xs text-muted">No South American crude export data is stored.</p>)

  const { comparison: c, largestPositive: pos, largestNegative: neg, momentum: mo } = result
  const currentLabel = windowLabel(c.current)
  const baseLabel = windowLabel(c.base)
  const bars: BarRow[] = [
    ...c.contributions.map(x => ({
      key: x.iso2,
      name: `${x.iso2 === OTHERS.iso2 && x.members ? `Others (${names(x.members)})` : x.name}${x.change === 0 ? ' ±0' : ''}`,
      change: x.change,
      total: false,
      c: x
    })),
    { key: TOTAL_KEY, name: 'Net change', change: c.total.change, total: true }
  ]
  const byKey = new Map(bars.map(b => [b.key, b]))
  // Symmetric round axis with room for the end labels.
  const extent = niceCeil(Math.max(MATERIAL_KBD, ...bars.map(b => Math.abs(b.change))) * 1.3)
  const ticks = [-extent, -extent / 2, 0, extent / 2, extent]
  const named = 7
  const historyKnown = result.history.filter(h => h.change != null).length

  return shell(
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Comparison period" className="inline-flex overflow-hidden rounded border border-edge">
          {MODES.map(m => <button key={m} type="button" aria-pressed={m === mode} onClick={() => {
            setMode(m)
            setChosen(null)
          }}
            className={`px-2 py-1 text-[11px] font-semibold ${m === mode ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}>{m}</button>)}
        </div>
        <label className="inline-flex items-center gap-1 text-[11px] text-muted">
          Reference month
          <select
            value={chosen ?? ''}
            onChange={e => setChosen(e.target.value || null)}
            className="rounded border border-edge bg-panel px-1.5 py-0.5 text-[11px] text-foreground"
          >
            <option value="">Auto: {monthLabel(auto)} (best coverage)</option>
            {options.map(o => <option key={o.period} value={o.period}>{monthLabel(o.period)} · {o.namedCompared}/{named} comparable</option>)}
          </select>
        </label>
        <span className="text-[11px] text-muted">{c.mode}: {MODE_SPEC[c.mode].describe}</span>
      </div>

      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        <Stat
          label="Regional net export change"
          value={kbd(c.total.change)}
          tone={c.total.change >= MATERIAL_KBD ? 'up' : c.total.change <= -MATERIAL_KBD ? 'down' : undefined}
          note={<>{currentLabel} vs {baseLabel}{c.total.pct != null ? ` · ${c.total.pct > 0 ? '+' : ''}${c.total.pct}%` : ''} · matched total {Math.round(c.total.base).toLocaleString('en-US')} → {Math.round(c.total.current).toLocaleString('en-US')} kb/d</>}
        />
        <Stat
          label="Largest positive contributor"
          value={pos ? <>{pos.name} {kbd(pos.change)}</> : 'None'}
          tone={pos ? 'up' : undefined}
          note={pos ? `${Math.round(pos.base).toLocaleString('en-US')} → ${Math.round(pos.current).toLocaleString('en-US')} kb/d` : 'No included country rose'}
        />
        <Stat
          label="Largest negative contributor"
          value={neg ? <>{neg.name} {kbd(neg.change)}</> : 'None'}
          tone={neg ? 'down' : undefined}
          note={neg ? `${Math.round(neg.base).toLocaleString('en-US')} → ${Math.round(neg.current).toLocaleString('en-US')} kb/d` : 'No included country fell'}
        />
        <Stat label="Reference · coverage" value={<>{monthLabel(c.reference)} · {c.namedCompared}/{named} exporters</>}
          note={<span className={c.excluded.length ? 'text-amber' : undefined}>
            {result.coverageShare != null ? `≈${result.coverageShare}% of regional exports by latest reported levels. ` : ''}
            {c.excluded.length ? `Excluded: ${c.excluded.map(e => e.name).join(', ')}` : 'All exporters comparable'}
            {chosen == null ? ' · auto-selected: most exporters comparable in the newest 12 months' : ''}
          </span>} />
      </div>

      <p className="text-xs leading-5 text-foreground">{result.narrative}</p>
      {mo ? (
        <p className="text-[11px] text-muted">
          Momentum: <span className="font-semibold text-foreground">
            {mo.verdict}
          </span> — {kbd(mo.current)} vs {kbd(mo.prior)} for the {c.mode} comparison to {monthLabel(mo.priorReference)}
          {mo.series.length < c.contributions.flatMap(x => x.members ?? [x.iso2]).length ? ` (on the countries comparable in both: ${names(mo.series)})` : ''}.
        </p>
      ) : <p className="text-[11px] text-muted">Momentum: not available — no country is comparable at the prior {c.mode} reference too.</p>}

      <div style={{ height: 32 + bars.length * 30 }}>
        <RowsChart
          rows={bars}
          height="100%"
          legend={false}
          horizontalBars
          x={{ kind: 'category', value: 'key', tick: key => byKey.get(key)?.name ?? key }}
          fixedAxis={{ left: [-extent, extent] }}
          yTicks={{ left: ticks }}
          formatAxis={{ left: value => signed(Math.round(value)) }}
          references={[{ value: 0, label: '', color: 'rgb(var(--color-muted))' }]}
          series={[
            {
              id: 'change',
              value: 'change',
              label: 'Change',
              kind: 'bar',
              bars: row => ({
                fill: row.total ? TOTAL : row.change >= 0 ? UP : DOWN,
                opacity: row.c?.sourceChange ? 0.6 : 1,
                label: signed(row.change),
              }),
            },
          ]}
          tooltip={row => <TooltipBody row={row} current={currentLabel} base={baseLabel} />}
        />
      </div>
      <p className="text-[10px] text-muted">
        Green adds export supply, red removes it; Net change = sum of the bars. Faded bar: the source changes between the two periods.
        Included: {c.contributions.flatMap(x => x.members ?? [x.iso2]).map(countryName).join(', ')}.
      </p>

      {c.excluded.length || c.othersExcluded.length ? (
        <div role="note" className="rounded border border-amber/30 bg-amber/5 px-2.5 py-1.5 text-[11px] text-amber">
          <p className="font-semibold">Not in the total (missing data, not a supply change):</p>
          <ul className="mt-0.5 space-y-0.5">
            {c.excluded.map(e => <li key={e.iso2}>{e.name}: {exclusionReason(e)}</li>)}
            {c.othersExcluded.length ? <li>Others members with no report in both periods: {names(c.othersExcluded)}</li> : null}
          </ul>
        </div>
      ) : null}

      <div>
        <p className="text-[11px] text-muted">Net {c.mode} change, last 12 reference months, on the same countries ({historyKnown} of 12 computable; blank = one of them missing):</p>
        <div className="h-24">
          <RowsChart
            rows={result.history}
            height={'100%'}
            x={{ kind: 'category', value: 'reference', tick: (p: string) => monthLabel(p).replace(' 20', " '") }}
            formatAxis={{ left: (v: number) => signed(Math.round(v)) }}
            domain={{ left: [(lo: number) => Math.min(0, lo), (hi: number) => Math.max(0, hi)] }}
            legend={false}
            references={[{ value: 0, color: 'rgb(var(--color-muted))', label: '' }]}
            series={[
              {
                id: 'change',
                value: 'change',
                label: 'change',
                kind: 'bar' as const,
                bars: h => ({ fill: h.reference === c.reference ? TOTAL : (h.change ?? 0) >= 0 ? UP : DOWN }),
              },
            ]}
            tooltip={(point, label, entries) => {
              const active = true
              const payload = rowTooltipEntries(point, entries)
              if (!active || typeof label !== 'string') return null
              const v = payload?.[0]?.value
              return (
                <div className="rounded border border-edge bg-panel px-2 py-1 text-[11px] text-subtle shadow-panel">
                  {monthLabel(label)}: {typeof v === 'number' ? kbd(v) : 'not computable (a country is missing)'}
                </div>
              )
            }}
          />
        </div>
      </div>

      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer font-semibold text-subtle">Table and method</summary>
        <table className="mt-2 w-full text-left">
          <thead>
            <tr className="text-[10px] uppercase tracking-wider">
              <th className="py-1">Country</th>
              <th className="text-right">
                {baseLabel}
              </th>
              <th className="text-right">
                {currentLabel}
              </th>
              <th className="text-right">Change</th>
              <th className="text-right">%</th>
              <th className="pl-2">Source</th>
            </tr>
          </thead>
          <tbody>
            {c.contributions.map(x => (
              <tr key={x.iso2} className="border-t border-edge/50 text-subtle">
                <td className="py-1">{x.name}{x.members ? ` (${names(x.members)})` : ''}</td>
                <td className="text-right font-mono">{x.base.toLocaleString('en-US')}</td>
                <td className="text-right font-mono">{x.current.toLocaleString('en-US')}</td>
                <td className="text-right font-mono">{signed(x.change)}</td>
                <td className="text-right font-mono">{x.pct == null ? '—' : `${x.pct > 0 ? '+' : ''}${x.pct}`}</td>
                <td className="pl-2">
                  {x.sourceChange ? <span className="text-amber">{x.sources.base.map(s => SOURCE_LABELS[s]).join(' + ')} → {x.sources.current.map(s => SOURCE_LABELS[s]).join(' + ')}</span> : x.sources.current.map(s => SOURCE_LABELS[s]).join(' + ')}
                </td>
              </tr>
            ))}
            <tr className="border-t border-edge font-semibold text-foreground">
              <td className="py-1">Net change (matched)</td>
              <td className="text-right font-mono">{c.total.base.toLocaleString('en-US')}</td>
              <td className="text-right font-mono">{c.total.current.toLocaleString('en-US')}</td>
              <td className="text-right font-mono">{signed(c.total.change)}</td>
              <td className="text-right font-mono">{c.total.pct == null ? '—' : `${c.total.pct > 0 ? '+' : ''}${c.total.pct}`}</td>
              <td />
            </tr>
          </tbody>
        </table>
        <ul className="mt-2 space-y-0.5">
          <li>• Same data, sources and kb/d units as the stacked chart above (JODI → Comtrade volume → Comtrade mass × JODI factor).</li>
          <li>• A country counts only if it has a value in every month of both periods; 3M YoY averages three months on each side.
            Others is matched member by member.</li>
          <li>• Country changes are rounded to whole kb/d and the net change is their sum. Countries missing data are listed above and never counted as zero.</li>
          <li>• Momentum compares with the previous {c.mode === '3M YoY' ? 'three-month block' : 'month'} on the countries comparable in both. Changes under {MATERIAL_KBD} kb/d are called steady and not named in the reading.</li>
          <li>• Exports in all transport modes, not seaborne-only; customs (Comtrade) months are lumpier than JODI.</li>
        </ul>
      </details>
    </div>
  )
}
