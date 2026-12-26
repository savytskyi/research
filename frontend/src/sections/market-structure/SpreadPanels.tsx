import { Chip } from '../../components/Chip'
import { Panel } from '../../components/ResearchPanel'
import { Fragment, useState } from 'react'
import { RowsChart, ChartRowTooltip, parseChartDash } from '@savytskyi/charts/views/RowsChart'
import { api } from '../../lib/api'
import { useApi } from '../../hooks/useApi'
import { formatDate } from '../../../shared/lib/format'
import { BASIS_TAG, formatSpread, formatUsd, freshnessTone, GROUP_LABEL, histogramRows, MONTHS, ordinal, preferredChange, unitShort } from '../../lib/marketStructure'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import type { SpreadEntry, SpreadRow } from '../../../shared/types/marketStructure'

import { Fold, SERIES } from './presentation'

function BasisTag({ basis, primary }: { basis: SpreadRow['basis']; primary: boolean }) {
  const tag = BASIS_TAG[basis]
  return <span
    title={`${tag.title}${primary ? ' · this basis drives the reading' : ''}`}
    className={`inline-flex items-center rounded border px-1 text-[10px] font-semibold uppercase leading-4 tracking-wide ${tag.className} ${primary ? '' : 'opacity-75'}`}
  >
    {tag.label}{primary ? <span aria-label="primary" className="ml-0.5">•</span> : null}
  </span>
}

const stamp = (row: SpreadRow) => {
  const c = row.current
  if (!c) return '—'
  if (c.observed_at) return `${formatDate(c.date)} ${new Date(c.observed_at).toISOString().slice(11, 16)} UTC`
  return `${formatDate(c.date)} (date only)`
}

export function ChangeCell({ row, horizon }: { row: SpreadRow; horizon: 'daily' | 'weekly' }) {
  const c = preferredChange(row, horizon)
  // The marker slot has a fixed width whether or not it holds "sc"/"roll", so the numbers line up in the column.
  const slot = (marker: React.ReactNode) => <span className="inline-block w-7 text-left align-super text-[9px] leading-none">{marker}</span>
  if (c.value == null) return <span className="whitespace-nowrap"><span className="text-muted" title={c.reason ?? undefined}>—</span>{slot(null)}</span>
  const title = `${c.sameContracts ? 'Same contracts' : 'Series'} vs ${c.baseline}${c.roll && !c.sameContracts ? ' · roll between dates: compares different contracts' : ''}`
  return <span title={title} className={`whitespace-nowrap ${c.value > 0 ? 'text-foreground' : 'text-subtle'}`}>
    {formatSpread(
      c.value,
      row.unit,
      true
    )}
    {slot(c.roll && !c.sameContracts ? <span className="text-amber"> roll</span> : c.sameContracts ? <span className="text-muted"> sc</span> : null)}
  </span>
}

function PercentileCell({ row }: { row: SpreadRow }) {
  const p = row.percentiles
  const parts: string[] = []
  if (p) for (const k of ['1y', '5y', 'full'] as const) if (p[k].value != null) parts.push(`${k.toUpperCase()} ${ordinal(p[k].value)}`)
  if (row.seasonal_percentile?.value != null) parts.push(`season ${ordinal(row.seasonal_percentile.value)}`)
  const ref = row.reference_percentile
  return (
    <div className="space-y-0.5">
      <div>
        {parts.length ? parts.join(' · ') : <span
          className="text-muted"
          title={p ? `1Y needs ${p['1y'].minimum}, 5Y needs ${p['5y'].minimum} observations; ${p['1y'].n} available` : undefined}
        >no own history</span>}
      </div>
      {ref && ref.value != null ? <div className="text-[10px] text-amber/90" title={ref.note}>ref {ordinal(ref.value)} · archival {ref.window}</div> : null}
    </div>
  )
}

const NUM = 'px-2 py-1 text-right align-top tabular-nums whitespace-nowrap'
const CELL = 'px-2 py-1 align-top'

export function SpreadTable({ spreads, select, selected }: { spreads: SpreadEntry[]; select: (id: string, basis: string) => void; selected: string }) {
  const groups = [...new Set(spreads.map(s => s.group))]
  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-edge/60 px-3 py-2 text-[10px] text-muted">
        <span className="inline-flex items-center gap-1.5"><BasisTag basis="listed" primary={false} /> listed futures contracts</span>
        <span className="inline-flex items-center gap-1.5"><BasisTag basis="spot" primary={false} /> Spot rows are EIA price assessments, not futures</span>
        <span className="inline-flex items-center gap-1.5"><BasisTag basis="archival" primary={false} /> archival rows end 2024-04-05</span>
        <span>• = basis the reading comes from</span>
        <span>Positive calendar spread = backwardation.</span>
        <span><b className="text-subtle">sc</b> = same-contracts change; <b className="text-amber">roll</b> = compares different contracts</span>
      </div>
      <div className="overflow-x-auto">
      <table className="w-full min-w-[1020px] text-left text-xs">
        <thead className="text-[10px] uppercase tracking-wider text-muted">
          <tr className="border-b border-edge">
            <th className="px-3 py-1.5">Spread</th><th className="px-2 py-1.5">Basis · contracts</th><th className="px-2 py-1.5 text-right">Current</th>
            <th className="py-1.5 pr-2 normal-case tracking-normal">unit</th>
            <th className="px-2 py-1.5 text-right">1D chg</th><th className="px-2 py-1.5 text-right">1W chg</th><th className="px-2 py-1.5">Percentile</th>
            <th className="px-2 py-1.5">Trend (20 obs)</th><th className="px-2 py-1.5">Observed</th><th className="px-2 py-1.5">Freshness</th>
            <th className="px-2 py-1.5 text-right">Per lot (USD)</th>
          </tr>
        </thead>
        <tbody>
          {groups.map(g => (
            <Fragment key={g}>
              <tr><td colSpan={11} className="bg-ink/40 px-3 py-1 text-[10px] font-bold uppercase tracking-[0.16em] text-muted">{GROUP_LABEL[g] ?? g}</td></tr>
              {spreads.filter(s => s.group === g).map(s => s.rows.map((r, i) => {
                const active = selected === `${s.id}:${r.basis}`
                const last = i === s.rows.length - 1
                // Archival values are dimmed: they are a historical reference series, not a current observation.
                const valueTone = r.basis === 'archival' ? 'text-muted' : r.basis === 'spot' ? 'text-foreground' : 'text-white'
                return (
                  <tr
                      key={`${s.id}:${r.basis}`}
                      onClick={() => r.current && select(s.id, r.basis)}
                    className={`${last ? 'border-b border-edge/60' : ''} ${r.current ? 'cursor-pointer hover:bg-white/[0.03]' : ''} ${active ? 'bg-accent/[0.06]' : ''}`}
                    >
                    <td className="px-3 py-1 align-top">
                      {i === 0 ? <div className="font-semibold leading-4 text-white" title={s.meaning}>{s.label}</div> : null}
                      {i === 0 ? <div className="text-[10px] leading-4 text-muted">
                          {unitShort(s.unit)}
                          {s.primary ? ` · reading from ${s.primary}` : ''}
                        </div> : null}
                    </td>
                    <td className={CELL}>
                      <div className="flex flex-wrap items-center gap-x-1.5 leading-4">
                        <span title={r.construction}><BasisTag basis={r.basis} primary={r.basis === s.primary} /></span>
                        {r.current?.legs ? <span
                            className="text-[10px] text-muted"
                            title={r.current.legs.filter(Boolean).join(' − ')}
                          >
                            {r.current.legs.filter(Boolean).join('−')}
                          </span> : null}
                        {r.current && r.current.price_type !== 'settlement' && r.basis === 'listed' ? <span className="text-[10px] text-accent-text">
                            {r.current.price_type}
                          </span> : null}
                      </div>
                    </td>
                    {r.current ? <>
                      <td className={`${NUM} font-semibold ${valueTone}`} title={r.current.legs?.filter(Boolean).join(' − ') ?? r.name ?? undefined}>
                        {formatSpread(r.current.value, r.unit, true)}
                      </td>
                      <td className="py-1 pr-2 align-top text-[10px] text-muted">{unitShort(r.unit)}</td>
                      <td className={NUM}><ChangeCell row={r} horizon="daily" /></td>
                      <td className={NUM}><ChangeCell row={r} horizon="weekly" /></td>
                      <td className={`${CELL} text-[11px]`}><PercentileCell row={r} /></td>
                      <td
                          className={`${CELL} text-[11px]`}
                          title={r.trend?.reason ?? (r.trend?.t != null ? `t ${r.trend.t.toFixed(1)}, ${r.trend.n} obs${r.trend.rolls ? `, ${r.trend.rolls} roll(s) in window` : ''}` : undefined)}
                        >
                        {r.trend?.direction === 'insufficient' ? <span className="text-muted">insufficient</span> : r.trend?.direction}
                          {r.trend?.rolls ? <sup className="text-amber"> roll</sup> : null}
                      </td>
                      <td className={`${CELL} whitespace-nowrap text-[11px] text-subtle`}>{stamp(r)}</td>
                      <td className={CELL}>
                          <Chip
                            label={r.freshness.status}
                            tone={freshnessTone(r.freshness.status)}
                            title={r.freshness.rule ?? undefined}
                          />
                        </td>
                      <td className={NUM} title={r.lot?.basis}>
                        {r.basis === 'spot' || r.basis === 'archival' ? <span
                            className="text-muted"
                            title="Not a tradable contract spread"
                          >n/a</span> : formatUsd(r.lot?.usd)}
                        {r.lot?.mcl_usd != null && r.basis === 'listed' ? <div className="text-[10px] text-muted">MCL {formatUsd(r.lot.mcl_usd)}</div> : null}
                      </td>
                    </> : <td colSpan={9} className={`${CELL} text-[11px] text-muted`}>{r.reason ?? 'Unavailable'}</td>}
                  </tr>
                )
              }))}
            </Fragment>
          ))}
        </tbody>
      </table>
      </div>
      <Fold className="px-3 py-2" label="How changes, percentiles and per-lot values are computed">
        <p>
          Positive calendar spread = backwardation. <b>sc</b> = same-contracts change (the identical legs at the baseline, roll-safe); <b className="text-amber">roll</b> = the rank pair changed contracts between the dates, so the change compares different contracts.
          Spot rows are EIA price assessments, not futures; archival rows end 2024-04-05. Percentiles use each basis alone; <span className="text-amber">ref</span> ranks a listed value against the comparable archival series and is labelled as such.
          Per lot = spread × contract size (CL/BZ 1,000 bbl, MCL 100 bbl, HO/RB 42,000 gal; a crack is 1 product vs 1 CL contract).
        </p>
        <p>Hover a value for its contract legs, a change for its baseline date, a basis tag for how the row is built, and a freshness chip for its rule.</p>
      </Fold>
    </div>
  )
}

export function DistributionPanel({ spreads, selected, setSelected }: {
  spreads: SpreadEntry[];
  selected: {
    id: string;
    basis: string | null
  };
  setSelected: (id: string, basis: string | null) => void
}) {
  const detail = useApi(signal => api.marketStructureSpread(selected.id, selected.basis, signal), [selected.id, selected.basis])
  const [window, setWindow] = useState('5y')
  const d = detail.data
  const unit = d?.spread.unit ?? 'USD/barrel'
  const current = d?.row.current?.value
  const dist = d?.distributions[window]
  const bins = histogramRows(dist, current)
  const season = (d?.seasonality ?? []).map(m => ({ month: MONTHS[m.month - 1], band: [m.p10, m.p90], median: m.median, n: m.n,
    current: m.month === d?.seasonal_position.month ? current : null }))
  return (
    <Panel className="scroll-mt-4" sources={['pricing', 'ibkr_futures_history']} id="distribution" title="Historical distribution" aside={d ? d.note : undefined}>
      <div className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={selected.id}
            onChange={e => setSelected(
              e.target.value,
              null
            )}
            className="rounded border border-edge bg-ink px-2 py-1 text-xs text-foreground"
          >
            {spreads.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
          </select>
          {d?.bases.map(b => <button
            key={b}
            type="button"
            onClick={() => setSelected(selected.id, b)}
            className={`rounded border px-2 py-1 text-[11px] ${d.basis === b ? 'border-accent/50 bg-accent/10 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}
          >
            {b}
          </button>)}
          <span className="ml-auto" />
          {Object.keys(d?.distributions ?? {}).map(w => <button
            key={w}
            type="button"
            onClick={() => setWindow(w)}
            className={`rounded border px-2 py-1 text-[11px] ${window === w ? 'border-accent/50 bg-accent/10 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}
          >
            {w}
          </button>)}
        </div>
        {detail.loading && !d ? <LoadingState label="Loading spread history…" /> : detail.error ? <ErrorState message={detail.error} /> : !d || !d.row.current ? <NoData label={d?.row.reason ?? 'No observations for this basis.'} /> : (
          <>
            <p className="text-xs text-subtle">
              <b className="text-white">
                {d.spread.label}
              </b> · {d.row.basis_label} · current {formatSpread(
                current,
                unit,
                true
              )} {unitShort(unit)} ({formatDate(d.row.current.date)})
              {dist?.summary ? <> · {window} range {formatSpread(
                dist.summary.min,
                unit,
                true
              )} to {formatSpread(
                dist.summary.max,
                unit,
                true
              )}, median {formatSpread(
                dist.summary.median,
                unit,
                true
              )}, n {dist.summary.n.toLocaleString()} ({dist.start ? formatDate(dist.start) : '—'} – {formatDate(dist.end)})</> : <> · no {window} sample</>}
            </p>
            <Fold label={`How the ${d.row.basis_label} series is built`}><p className="text-[11px] leading-5">{d.row.construction}</p></Fold>
            <div className="grid gap-4 lg:grid-cols-3">
              <div className="h-[220px]" role="img" aria-label={`${window} histogram; the highlighted bar holds the current value`}>
                <RowsChart
                  rows={bins}
                  height={'100%'}
                  x={{ kind: 'category', value: 'mid', tick: v => formatSpread(Number(v), unit) }}
                  legend={false}
                  series={[
                    {
                      id: 'count',
                      value: 'count',
                      label: 'count',
                      kind: 'bar',
                      barRadius: [2, 2, 0, 0],
                      bars: b => ({ fill: b.current ? SERIES[0] : '#475569' }),
                    },
                  ]}
                  tooltip={(row, label, entries) => (
                    <ChartRowTooltip
                      row={row}
                      label={label}
                      entries={entries}
                      format={v => [v, 'Observations']}
                      formatLabel={(_, p) => {
                        const b = p?.[0]?.payload
                        return b
                          ? `${formatSpread(b.low, unit)} to ${formatSpread(b.high, unit)}${b.current ? ' (current)' : ''}`
                          : ''
                      }}
                    />
                  )}
                />
              </div>
              <div className="h-[220px]" role="img" aria-label="Monthly seasonality: P10–P90 band, median and the current value">
                <RowsChart
                  rows={season}
                  height={'100%'}
                  x={{ kind: 'category', value: 'month' }}
                  formatAxis={{ left: v => formatSpread(Number(v), unit) }}
                  domain={{ left: ['auto', 'auto'] }}
                  legend={false}
                  series={[
                    { id: 'band', value: 'band', label: 'P10–P90', kind: 'area', fill: '#64748b', fillOpacity: 0.25 },
                    {
                      id: 'median',
                      value: 'median',
                      label: 'Median',
                      color: 'rgb(var(--color-muted))',
                      width: 1.5,
                      dash: parseChartDash('2 3'),
                    },
                    { id: 'current', value: 'current', label: 'Current', kind: 'scatter', color: SERIES[0] },
                  ]}
                  tooltip={(row, label, entries) => (
                    <ChartRowTooltip
                      row={row}
                      label={label}
                      entries={entries}
                      format={(v, name) => [
                        Array.isArray(v)
                          ? `${formatSpread(Number(v[0]), unit)} – ${formatSpread(Number(v[1]), unit)}`
                          : formatSpread(Number(v), unit),
                        name,
                      ]}
                    />
                  )}
                />
                <p className="text-center text-[10px] text-muted">Seasonality (all {d.basis} history) · current month {ordinal(d.seasonal_position.percentile)} percentile</p>
              </div>
              <div className="h-[220px]" role="img" aria-label="Spread history">
                <RowsChart
                  rows={d.history}
                  height={'100%'}
                  x={{ kind: 'category', value: 'date', tick: v => String(v).slice(0, 7) }}
                  formatAxis={{ left: v => formatSpread(Number(v), unit) }}
                  domain={{ left: ['auto', 'auto'] }}
                  legend={false}
                  references={[{ value: 0, color: '#475569', label: '' }]}
                  series={[
                    {
                      id: 'value',
                      value: 'value',
                      label: 'value',
                      color: SERIES[0],
                      width: 1.5,
                      dots: d.history.length < 60 ? { radius: 2 } : undefined,
                    },
                  ]}
                  tooltip={(row, label, entries) => (
                    <ChartRowTooltip
                      row={row}
                      label={label}
                      entries={entries}
                      format={(v, _, p) => [
                        `${formatSpread(
                          Number(v),
                          unit,
                          true
                        )}${p?.payload?.legs ? ` · ${p.payload.legs.filter(Boolean).join('−')}` : ''}${p?.payload?.roll ? ' · roll' : ''}`,
                        d.spread.label,
                      ]}
                    />
                  )}
                />
                <p className="text-center text-[10px] text-muted">History · {d.history.length.toLocaleString()} points{d.downsampled ? ' (thinned for display)' : ''}</p>
              </div>
            </div>
          </>
        )}
      </div>
    </Panel>
  )
}
