import { CompactSegmented } from './Controls'
import { useMemo, useState } from 'react'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { AVERAGE_COLOR } from '../lib/usInventoryDetail'
import { currentYear, defaultYears, euRows, euStats, formatMb, gapSummary, isolated, pickWindow, windowOptions, yearStroke, type EuRow } from '../lib/euCrude'
import type { EuCrude, EuCrudeScope } from '../../shared/types/inventoryIntel'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'
import { StatsStrip } from './StatsStrip'
import { monthLabel } from '../../shared/lib/format'

// EU-27 crude oil inventories: monthly Eurostat stocks summed over the 27 member states, on a
// month-of-year axis with the window average and min–max range. Everything comes from /api/inventory-intel/eu_crude.


function EuTooltip({ active, payload, years, current, oldest, window }: {
  active?: boolean; payload?: Array<{ payload: EuRow }>; years: number[]; current: number; oldest: number; window: number | null
}) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="max-w-xs rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.label} · end of month</p>
      {[...years].reverse().map(y => (
        <p key={y} className={`flex justify-between gap-3 ${y === current ? 'font-semibold text-foreground' : ''}`}>
          <span><span className="mr-1 inline-block h-2 w-2 rounded-sm align-middle" style={{ background: yearStroke(y, current, oldest).color }} />{y}</span>
          <b className="font-mono font-normal">{typeof row[`y${y}`] === 'number' ? `${formatMb(row[`y${y}`] as number)} mb` : 'not complete'}</b>
        </p>
      ))}
      {window ? <>
        <p className="mt-1 text-muted">{window}-yr average: {row.average == null ? '—' : `${formatMb(row.average)} mb`} ({row.n} yrs{row.missingYears.length ? `; no ${row.missingYears.join(', ')}` : ''})</p>
        <p className="text-muted">{window}-yr range: {row.range ? `${formatMb(row.range[0])} – ${formatMb(row.range[1])} mb` : '—'}</p>
      </> : null}
    </div>
  )
}

function YearPicker({ years, shown, current, oldest, onChange }: {
  years: number[];
  shown: number[];
  current: number;
  oldest: number;
  onChange: (y: number[]) => void
}) {
  const set = new Set(shown)
  const toggle = (y: number) => onChange(set.has(y) ? shown.filter(v => v !== y) : [...shown, y].sort())
  return (
    <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Years drawn">
      <span className="mr-1 text-[10px] uppercase tracking-wider text-muted">Years</span>
      {[...years].reverse().map(y => {
        const s = yearStroke(y, current, oldest)
        const on = set.has(y)
        return <button
          key={y}
          type="button"
          aria-pressed={on}
          disabled={y === current}
          onClick={() => toggle(y)}
          title={y === current ? 'The current year is always drawn' : on ? `Hide ${y}` : `Show ${y}`}
          className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] ${on ? 'border-line text-foreground' : 'border-edge text-muted hover:text-subtle'} disabled:cursor-default`}
        >
          <span
            aria-hidden
            className="inline-block h-0.5 w-3 rounded"
            style={{
              background: on ? s.color : 'transparent',
              outline: on ? undefined : `1px solid ${s.color}`
            }}
          />
          {y}
        </button>
      })}
      <button type="button" onClick={() => onChange(years)} className="ml-1 text-[10px] font-semibold text-accent-text hover:underline">all</button>
      <button
        type="button"
        onClick={() => onChange([
          current - 2,
          current - 1,
          current
        ].filter(y => years.includes(y)))}
        className="text-[10px] font-semibold text-accent-text hover:underline"
      >last 3</button>
    </div>
  )
}

function Body({ data }: { data: EuCrude }) {
  const scopes = data.scopes
  const [scopeId, setScopeId] = useState(scopes.find(s => s.available)?.id ?? scopes[0]?.id)
  const scope: EuCrudeScope = scopes.find(s => s.id === scopeId) ?? scopes[0]
  const [wanted, setWanted] = useState(data.default_window)
  const [chosen, setChosen] = useState<number[] | null>(null)
  const available = scope.available && scope.latest
  const current = available ? currentYear(scope) : 0
  const years = useMemo(() => scope.years ?? [], [scope.years])
  const oldest = years[0] ?? current
  const shown = (chosen ?? (available ? defaultYears(scope) : [])).filter(y => years.includes(y))
  const drawn = shown.includes(current) ? shown : [...shown, current]
  const window = available ? pickWindow(data, scope, wanted) : null
  const win = window ? scope.windows?.[String(window)] : undefined
  const rows = useMemo(() => available ? euRows(scope, win, years) : [], [available, scope, win, years])
  const scopeToggle = (
    <CompactSegmented wrap label="Stock scope" value={scope.id} onChange={id => setScopeId(id)}
      options={scopes.map(s => ({ value: s.id, label: s.label, title: s.definition, disabled: !s.available }))} />
  )
  if (!available) return <div className="space-y-2 p-4">
    {scopeToggle}
    <p className="rounded border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">{scope.label} unavailable: {scope.reason}</p>
  </div>
  const l = scope.latest!
  const gaps = gapSummary(scope)
  return (
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2 text-[10px] font-bold uppercase tracking-wide">
        <span className="rounded border border-accent/40 bg-accent/5 px-1.5 py-0.5 text-accent-text" title={data.membership}>EU-27 · all 27 members each month</span>
        <span className="rounded border border-edge px-1.5 py-0.5 text-subtle" title={scope.definition}>{scope.label}: {scope.short}</span>
        <span className="rounded border border-edge px-1.5 py-0.5 text-muted">Monthly · month of year</span>
        <span className="rounded border border-edge px-1.5 py-0.5 text-muted" title={data.factor_source}>Million barrels · {data.barrels_per_tonne} bbl/t</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {scopeToggle}
        <CompactSegmented wrap label="Historical window" value={window ?? wanted} onChange={setWanted}
          options={windowOptions(data, scope).map(o => ({ value: o.window, label: `${o.window}y`, disabled: !o.available, title: o.title }))} />
      </div>
      <StatsStrip items={euStats(data, scope, win)} columns="grid-cols-2 sm:grid-cols-3 xl:grid-cols-6" />
      <YearPicker years={years} shown={drawn} current={current} oldest={oldest} onChange={setChosen} />
      <figure className="space-y-1">
        <figcaption className="sr-only">EU-27 crude oil inventories by month of year, million barrels: {drawn.join(', ')} against the {window}-year average and range</figcaption>
        <div className="h-80">
          <RowsChart
            rows={rows}
            height={'100%'}
            x={{ kind: 'category', value: 'label' }}
            formatAxis={{ left: v => Number(v).toLocaleString('en-US', { maximumFractionDigits: 0 }) }}
            domain={{ left: ['auto', 'auto'] }}
            legend={false}
            series={[
              {
                id: 'range',
                value: 'range',
                label: `${window}-year range`,
                kind: 'area' as const,
                fill: AVERAGE_COLOR,
                fillOpacity: 0.12,
              },
              { id: 'average', value: 'average', label: `${window}-year average`, color: AVERAGE_COLOR, width: 2 },
              ...drawn
                .filter(y => y !== current)
                .map(y => {
                  const s = yearStroke(y, current, oldest)
                  return {
                    id: `y${y}`,
                    value: `y${y}`,
                    label: String(y),
                    color: s.color,
                    width: s.width,
                    dash: parseChartDash(s.dash),
                    dots: (_row: EuRow, index: number) =>
                      isolated(rows, `y${y}`, index) ? { radius: 3, fill: s.color } : undefined,
                    opacity: s.opacity,
                  }
                }),
              {
                id: `y${current}`,
                value: `y${current}`,
                label: String(current),
                color: yearStroke(current, current, oldest).color,
                width: 2.5,
                dots: {
                  radius: 2.5,
                  fill: yearStroke(current, current, oldest).color,
                  width: 0,
                },
              },
            ]}
            tooltip={(row, _label, entries) => (
              <EuTooltip
                years={drawn}
                current={current}
                oldest={oldest}
                window={window}
                active
                payload={rowTooltipEntries(row, entries)}
              />
            )}
          />
        </div>
        <ul className="flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-muted">
          {[...drawn].reverse().map(y => {
            const s = yearStroke(y, current, oldest)
            return (
            <li key={y} className={y === current ? 'font-semibold text-foreground' : ''}>
              <svg
                  width="16"
                  height="6"
                  aria-hidden
                  className="mr-1 inline-block align-middle"
                >
                  <line
                    x1="0"
                    y1="3"
                    x2="16"
                    y2="3"
                    stroke={s.color}
                    strokeOpacity={s.opacity}
                    strokeWidth={Math.max(
                      s.width,
                      1.25
                    )}
                    strokeDasharray={s.dash ? '4 2' : undefined}
                  />
                </svg>
                {y}
            </li>)
          })}
          <li><svg
            width="16"
            height="6"
            aria-hidden
            className="mr-1 inline-block align-middle"
          >
            <line
              x1="0"
              y1="3"
              x2="16"
              y2="3"
              stroke={AVERAGE_COLOR}
              strokeWidth={2}
            />
          </svg>{window}-yr avg ({win?.reference_years[0]}–{win?.reference_years.at(-1)})</li>
          <li><span
            aria-hidden
            className="mr-1 inline-block h-2 w-4 rounded-sm align-middle"
            style={{
              background: AVERAGE_COLOR,
              opacity: 0.25
            }}
          />{window}-yr min–max</li>
        </ul>
      </figure>
      <DataFreshness sources={['eurostat']} dataThrough={l.period} />
      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer font-semibold text-accent-text">Member states, {monthLabel(l.period)} ({scope.label.toLowerCase()})</summary>
        <div className="mt-2 max-h-80 overflow-auto">
          <table className="w-full min-w-[30rem] text-right tabular-nums">
            <thead className="sticky top-0 bg-panel">
              <tr className="text-[10px] uppercase tracking-wider">
                {[
                  'Member',
                  'kt',
                  'mb',
                  'm/m kt',
                  'Share',
                  scope.next_period ? monthLabel(scope.next_period) : ''
                ].map((h, i) => <th
                  key={i}
                  className={`px-2 py-1 font-semibold ${i === 0 ? 'text-left' : ''}`}
                >
                  {h}
                </th>)}
              </tr>
            </thead>
            <tbody>{[...(scope.members ?? [])].sort((a, b) => b.kt - a.kt).map(m => (
              <tr key={m.geo} className="border-t border-edge/60 text-subtle">
                <th
                  scope="row"
                  className="px-2 py-0.5 text-left font-normal"
                >{m.name} <span className="font-mono text-muted">
                    {m.geo}
                  </span>{m.status ? <span
                    className="ml-1 text-amber/80"
                    title="Eurostat status flag (p = provisional)"
                  >
                    {m.status}
                  </span> : null}</th>
                <td className="px-2 py-0.5 font-mono">{Math.round(m.kt).toLocaleString('en-US')}</td>
                <td className="px-2 py-0.5 font-mono">{formatMb(m.mb)}</td>
                <td className="px-2 py-0.5 font-mono">
                  {m.change_kt == null ? '—' : `${m.change_kt > 0 ? '+' : m.change_kt < 0 ? '−' : ''}${Math.abs(Math.round(m.change_kt)).toLocaleString('en-US')}`}
                </td>
                <td className="px-2 py-0.5 font-mono">{m.share == null ? '—' : `${m.share.toFixed(1)}%`}</td>
                <td className="px-2 py-0.5 font-mono">
                  {scope.next_period ? (m.next_kt == null ? <span className="text-amber/80">missing</span> : Math.round(m.next_kt).toLocaleString('en-US')) : ''}
                </td>
              </tr>))}</tbody>
          </table>
        </div>
      </details>
      <div className="space-y-1 text-[10px] leading-4 text-muted">
        <p><span className="font-semibold text-subtle">{scope.label}.</span> {scope.definition}</p>
        <p><span className="font-semibold text-subtle">Geography.</span> {data.membership}. The total is the sum of the 27 member states' Eurostat <span className="font-mono">
          {data.dataset}
        </span> crude oil (<span className="font-mono">
            {data.product}
          </span>, <span className="font-mono">
            {scope.stk_flow}
          </span>) closing stocks for the same month. A month is drawn only when all 27 report it; a missing member is never counted as
            zero. Eurostat's own EU27_2020 figure is the partial sum in such months, so it is not used (where all 27
            report, it equals this sum exactly). Norway, the UK, Türkiye and other non-members are excluded.</p>
        <p><span className="font-semibold text-subtle">Units.</span> Eurostat reports thousand tonnes; million barrels = kt × {data.barrels_per_tonne} / 1,000 (<a
          className="text-accent-text hover:underline"
          href={data.factor_url}
          target="_blank"
          rel="noreferrer"
        >
          {data.factor_source}
        </a>). One factor for every month, so the seasonal shape, percentile and % from average do not depend on it. JODI's barrel
          figures for the same stocks imply about 7.37 bbl/t, so levels here run about 0.7 % (≈3 mb) below a barrel-reported basis.</p>
        <p><span className="font-semibold text-subtle">Frequency.</span> End-of-month stocks on a month-of-year axis, published about two to three months after the month. Nothing is
          interpolated into weeks. Eurostat reports national stocks. Weekly vessel or tank surveys can have different coverage.</p>
        <p><span className="font-semibold text-subtle">Seasonal statistics.</span> The {window}-year average and range use the calendar years {win?.reference_years[0]}–{win?.reference_years.at(-1)}; a month needs at least {win?.required_years} of {window} years, and the tooltip names any year left out. Complete EU-27 history starts {scope.history_start}.{gaps.length ? ` Months without all 27 members, left out: ${gaps.join('; ')}.` : ''}{scope.pending?.length ? ` Not yet complete: ${scope.pending.map(p => `${monthLabel(p.period)} (${p.reported} of 27)`).join(', ')}.` : ''}{l.provisional.length ? ` ${monthLabel(l.period)} is provisional for ${l.provisional.join(', ')}.` : ''} No point-in-time view: Eurostat keeps only the latest dataset version.</p>
      </div>
    </div>
  )
}

/** EU-27 crude oil inventories panel. Not shown point in time (Eurostat publishes no vintages or release times). */
export function EuCrudeInventories({ asOf }: { asOf: string | null }) {
  const result = useApi(signal => asOf ? Promise.resolve(null) : api.euCrude(signal), [asOf])
  return (
    <section id="eu-crude" className="min-w-0 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-edge px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">EU-27 crude oil inventories</h2>
        <span className="text-[11px] text-muted">Eurostat member-state stocks · monthly · million barrels</span>
      </div>
      {asOf ? <p className="p-4 text-[11px] text-muted">Not available in the point-in-time view: Eurostat keeps only the latest dataset version and publishes no release times. Clear “As of” to see it.</p>
        : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
        : !result.data ? <LoadingState label="Summing EU member-state crude stocks…" /> : <Body data={result.data} />}
    </section>
  )
}
