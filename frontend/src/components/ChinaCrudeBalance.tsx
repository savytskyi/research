import { CompactSegmented } from './Controls'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, rowTooltipEntries, parseChartDash } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { chartRows, LABELS, latest, missingText, periodLabel, SPANS, spanRows, windowTotal, type ChartRow, type Span } from '../lib/chinaBalance'
import { ErrorState, LoadingState } from './LoadingState'
import type { ChinaBalance, ChinaBalanceRow } from '../../shared/types/inventoryIntel'
import { grouped, type Reading } from '../lib/numbers'

// China Crude Balance drill-down inside the International Oil Inventories panel. Loaded only when
// opened from /api/inventory-intel/china_balance. Two views: the flows (mb/d) and the implied stock change, a model
// residual with its cumulative volume. No signal, score or vote.

const IMPORTS = '#3987e5', PRODUCTION = '#d9a426', THROUGHPUT = '#2ea043', MODELED = '#9085e9', BUILD = '#37d39a', DRAW = '#ff6b6b'

const fmt = (value: Reading, digits = 2) => grouped(value, digits)
const signed = (value: number | null | undefined, digits = 2) => value == null ? '—' : `${value > 0 ? '+' : value < 0 ? '−' : ''}${fmt(
  Math.abs(value),
  digits
)}`

function Chip({ label, title }: { label: string; title: string }) {
  return <span
    title={title}
    className="rounded border border-violet-400/40 bg-violet-400/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-violet-200"
  >
    {label}
  </span>
}

function Swatch({ color, label, bar, dashed }: { color: string; label: string; bar?: boolean; dashed?: boolean }) {
  return <span>{bar ? <i className="mr-1 inline-block h-2 w-3 rounded-sm align-middle" style={{ background: color, opacity: 0.6 }} />
    : <i className="mr-1 inline-block h-0 w-4 align-middle" style={{ borderTop: `2px ${dashed ? 'dashed' : 'solid'} ${color}` }} />}{label}</span>
}

type TipProps = { active?: boolean; payload?: Array<{ payload: ChartRow }> }

function FlowTip({ active, payload, byPeriod }: TipProps & { byPeriod: Map<string, ChinaBalanceRow> }) {
  const row = active ? payload?.[0]?.payload : undefined
  const source = row ? byPeriod.get(row.period) : undefined
  if (!row || !source) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.label}{row.combined ? ' · combined release, rate over ' + source.days + ' days' : ''}</p>
      <p>Imports {fmt(row.imports)} · production {fmt(row.production)} · processing {fmt(row.throughput)} · exports {fmt(row.exports)} mb/d</p>
      {Object.keys(source.missing).length ? <p className="text-amber">Missing: {missingText(source.missing)}</p> : null}
    </div>
  )
}

function ResidualTip({ active, payload, byPeriod }: TipProps & { byPeriod: Map<string, ChinaBalanceRow> }) {
  const row = active ? payload?.[0]?.payload : undefined
  const source = row ? byPeriod.get(row.period) : undefined
  if (!row || !source) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.label}{row.combined ? ` · combined, ${source.days} days` : ''}</p>
      {row.residual == null ? <p className="text-amber">No residual: {missingText(source.missing)}</p> : <>
        <p>Model residual {signed(row.residual)} mb/d ({signed(source.residual_mb, 1)} million bbl)</p>
        <p>Cumulative in window {signed(row.cumulative, 1)} million bbl{row.restarted ? ' · restarted after a gap' : ''}</p>
        <p className="text-muted">Available {source.available_date} (latest input)</p>
      </>}
    </div>
  )
}

function Body({ data }: { data: ChinaBalance }) {
  const [span, setSpan] = useState<Span>('36M')
  const shown = useMemo(() => spanRows(data.rows, span), [data.rows, span])
  const rows = useMemo(() => chartRows(shown), [shown])
  const byPeriod = useMemo(() => new Map(data.rows.map(r => [r.period, r])), [data.rows])
  const { complete, flows } = latest(data.rows)
  const total = windowTotal(shown)
  const restarts = rows.filter(r => r.restarted).map(r => r.label)
  const shownGaps = data.gaps.filter(g => shown.some(r => r.period === g.period))
  const combined = shown.filter(r => r.kind === 'jan_feb_combined').map(periodLabel)
  if (!data.available) return <p className="text-[11px] text-amber">China crude balance unavailable: {data.reason}</p>
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-muted">
          Latest residual <b className="text-foreground">
            {complete ? periodLabel(complete) : '—'}
          </b>: <b className="font-mono text-foreground">{signed(complete?.residual)} mb/d</b>
          {complete ? <> ({signed(complete.residual_mb, 1)} million bbl), available {complete.available_date}</> : null}.
          {flows ? <> {periodLabel(flows)} flows are in, residual waiting for {missingText(flows.missing)}.</> : null}
        </p>
        <CompactSegmented label="Window" options={SPANS} value={span} onChange={setSpan} />
      </div>

      <figure className="min-w-0 space-y-1">
        <figcaption className="text-[11px] font-semibold text-foreground">Imports, domestic production and refinery processing · mb/d</figcaption>
        <div className="h-60">
          <RowsChart
            rows={rows}
            height={'100%'}
            x={{ kind: 'category', value: 'label' }}
            formatAxis={{ left: (v: number) => fmt(v, 0) }}
            domain={{ left: ['auto', 'auto'] }}
            legend={false}
            series={[
              { id: 'throughput', value: 'throughput', label: LABELS.throughput, color: THROUGHPUT, width: 2 },
              { id: 'imports', value: 'imports', label: LABELS.imports, color: IMPORTS, width: 2 },
              { id: 'production', value: 'production', label: LABELS.production, color: PRODUCTION, width: 1.5 },
            ]}
            tooltip={(row, _label, entries) => <FlowTip byPeriod={byPeriod} active payload={rowTooltipEntries(row, entries)} />}
          />
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-muted">
          <Swatch
            color={IMPORTS}
            label={LABELS.imports}
          />
          <Swatch
            color={PRODUCTION}
            label={LABELS.production}
          />
          <Swatch
            color={THROUGHPUT}
            label={LABELS.throughput}
          />
          <span>Exports (tooltip only, {fmt(complete?.exports)} mb/d latest) · {LABELS.exports}</span>
        </div>
      </figure>

      <figure className="min-w-0 space-y-1">
        <figcaption className="flex flex-wrap items-center gap-2 text-[11px] font-semibold text-foreground">
          <Chip label={LABELS.chip} title={data.identity ?? ''} /> {LABELS.residual} · mb/d, and {LABELS.cumulative.toLowerCase()} · million bbl
        </figcaption>
        <div className="h-60">
          <RowsChart
            rows={rows}
            height={'100%'}
            x={{ kind: 'category', value: 'label' }}
            formatAxis={{ left: (v: number) => fmt(v, 1), right: (v: number) => fmt(v, 0) }}
            legend={false}
            references={[{ value: 0, color: '#475569', label: '' }]}
            series={[
              {
                id: 'residual',
                value: 'residual',
                label: LABELS.residual,
                kind: 'bar',
                bars: r => ({
                  fill: (r.residual ?? 0) >= 0 ? BUILD : DRAW,
                  opacity: r.combined ? 0.35 : 0.6,
                  stroke: r.combined ? MODELED : undefined,
                  dash: parseChartDash(r.combined ? '3 2' : undefined),
                }),
              },
              { id: 'cumulative', value: 'cumulative', label: LABELS.cumulative, axis: 'right', color: MODELED, width: 2 },
            ]}
            tooltip={(row, _label, entries) => (
              <ResidualTip byPeriod={byPeriod} active payload={rowTooltipEntries(row, entries)} />
            )}
          />
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-muted">
          <Swatch color={BUILD} bar label="Implied build" /><Swatch color={DRAW} bar label="Implied draw" />
          <Swatch color={MODELED} label={`${LABELS.cumulative} (right axis, from zero at the window start)`} />
          <span>Hatched outline: combined January–February release</span>
        </div>
        <p className="text-[10px] text-muted">
          {total.total != null ? <>Window total {signed(total.total, 0)} million bbl over {shown.length} periods.</>
            : <>No window total: {total.missing.length} period{total.missing.length === 1 ? '' : 's'} without a residual ({total.missing.join(', ')}).</>}
          {restarts.length ? <> The cumulative line restarts from zero after a gap at {restarts.join(', ')}.</> : null}
        </p>
      </figure>

      <div className="rounded border border-violet-400/30 bg-violet-400/5 px-3 py-2 text-[11px] text-subtle">
        <p className="font-semibold text-violet-200">{data.identity}. This is a model residual, not a reported inventory change.</p>
        <ul className="mt-1 list-disc space-y-0.5 pl-4 text-muted">
          {(data.caveats ?? []).slice(1).map(c => <li key={c}>{c}</li>)}
        </ul>
      </div>

      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer font-semibold text-accent-text">Gaps, combined periods and excluded series ({shownGaps.length} gap{shownGaps.length === 1 ? '' : 's'} in window)</summary>
        <ul className="mt-1 space-y-0.5">
          {shownGaps.map(g => <li key={g.period}><span className="font-mono">{g.period}</span>: {missingText(g.missing)}</li>)}
          {combined.length ? <li>Combined January–February releases (NBS publishes no separate months; never split): {combined.join(', ')}.</li> : null}
          {data.conflicts.map(c => <li
            key={`${c.flow}${c.period}`}
            className="text-amber"
          >{c.source} {c.flow} {c.period}: {c.reason} ({c.values.join(' vs ')})</li>)}
          {(data.excluded_series ?? []).map(x => <li key={x.series}>Not used: {x.source} <span className="font-mono">{x.series}</span>. {x.reason}</li>)}
          {data.rejected.length ? <li>Input rows rejected (no value or unexpected unit): {data.rejected.map(r => `${r.source} ${r.period}`).join(', ')}.</li> : null}
        </ul>
      </details>
      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer font-semibold text-accent-text">Inputs and availability by period</summary>
        <div className="mt-1 max-h-64 overflow-auto">
          <table className="w-full text-left font-mono text-[10px]">
            <thead>
              <tr className="text-muted">
                <th className="pr-2">Period</th>
                <th className="pr-2">GACC posted</th>
                <th className="pr-2">NBS released</th>
                <th className="pr-2">JODI (est.)</th>
                <th className="pr-2">Available</th>
                <th>Residual mb/d</th>
              </tr>
            </thead>
            <tbody>
              {[...shown].reverse().map(r => {
                const dates = (flow: 'imports' | 'throughput' | 'exports') => r.inputs[flow]?.map((i, n) => <span key={i.period}>{n ? ' + ' : ''}{i.source_url
                  ? <a
                    href={i.source_url}
                    target="_blank"
                    rel="noreferrer"
                    className="hover:text-accent-text"
                  >
                    {i.available_date}
                  </a> : i.available_date}</span>) ?? '—'
                return <tr key={r.period}>
                  <td className="pr-2">
                    {r.period}
                  </td>
                  <td className="pr-2">
                    {dates('imports')}
                  </td>
                  <td className="pr-2">
                    {dates('throughput')}
                  </td>
                  <td className="pr-2">{dates('exports')}</td>
                  <td className="pr-2">{r.available_date ?? '—'}</td>
                  <td>{signed(r.residual)}</td>
                </tr>
              })}
            </tbody>
          </table>
        </div>
      </details>
      <p className="text-[10px] text-muted">
        Sources: {(data.sources ?? []).map(s => <span key={s.flow}><a
          href={s.url}
          target="_blank"
          rel="noreferrer"
          className="text-accent-text hover:underline"
        >
          {s.source}
        </a> {s.series} ({s.native_unit}; {s.availability}) </span>)}
        Tonnes × {data.barrels_per_tonne} bbl/t ({data.factor_source}), divided by calendar days. {data.values_note} <Link
          to="/china-trade"
          className="text-accent-text hover:underline"
        >China petroleum trade</Link>
      </p>
    </div>
  )
}

/** Collapsed drill-down; nothing is requested until it is opened. */
export function ChinaCrudeBalance() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? api.chinaBalance(signal) : Promise.resolve(null), [requested])
  return (
    <details id="china-crude-balance" className="group min-w-0 rounded-lg border border-edge/70"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-3 py-2">
        <span className="text-[11px] font-semibold text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>China Crude Balance</span>
        <span className="text-[10px] text-muted">GACC imports · NBS production and processing · implied stock change (model residual) · China reports no crude stocks</span>
      </summary>
      <div className="border-t border-edge/70 px-3 py-2">
        {!requested ? null : result.error ? <ErrorState message={result.error} />
          : !result.data ? <LoadingState label="Loading China crude balance…" /> : <Body data={result.data} />}
      </div>
    </details>
  )
}
