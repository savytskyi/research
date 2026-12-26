import { CompactSegmented } from '../Controls'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../../lib/api'
import { useApi } from '../../hooks/useApi'
import { formatDate } from '../../../shared/lib/format'
import { CUMULATIVE_SPANS, DEFAULT_SPAN, cumulativeBalance, cumulativeRange, globalBalanceFromSteo, publishedRange, type CumulativeSpan } from '../../../shared/lib/globalBalance'
import type { GlobalBalance, GlobalBalanceMonth } from '../../../shared/types/marketPulse'

import { Chip, Panel, PulsePending, statusLabel, SURPLUS, DEFICIT } from './panel'
import { usePanelPulse } from '../../hooks/usePanelPulse'
import { signed } from '../../lib/numbers'

// Implied global balance (EIA STEO) ---------------------------------------------------------------------------------

function BalanceTooltip({ active, payload, cumulative }: {
  active?: boolean;
  payload?: Array<{ payload: GlobalBalanceMonth & { cumulative?: number } }>;
  cumulative?: boolean
}) {
  const month = active ? payload?.[0]?.payload : null
  if (!month) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{month.period} · <span className="font-normal text-muted">{statusLabel(month.status)}</span></p>
      {cumulative && month.cumulative != null ? <p>Accumulated: <b className="font-mono">{signed(month.cumulative, 1)} million bbl</b></p> : null}
      <p>{cumulative ? 'Monthly contribution' : 'Balance'}: <b className="font-mono">
        {cumulative ? `${signed(
          month.volume,
          1
        )} million bbl` : `${signed(
          month.balance,
          2
        )} mb/d`}
      </b>
        <span className="text-muted"> ({cumulative ? `${signed(month.balance, 2)} mb/d` : `${signed(month.volume, 1)} million bbl`} × {month.days} d)</span></p>
      <p className="text-muted">Production {month.production?.toFixed(2) ?? '—'} · consumption {month.consumption?.toFixed(2) ?? '—'} mb/d</p>
      <p className="text-muted">{month.balance >= 0 ? 'Surplus · implied build' : 'Deficit · implied draw'}</p>
    </div>
  )
}

/** Monthly and cumulative implied global balance from one STEO release (steo/build.py balance()); never stitched across releases. */
function GlobalBalancePanel({ initial }: { initial: GlobalBalance | null }) {
  const [view, setView] = useState<'monthly' | 'cumulative'>('monthly')
  const [span, setSpan] = useState<CumulativeSpan | 'custom'>(DEFAULT_SPAN)
  const [custom, setCustom] = useState<{ start: string; end: string } | null>(null)
  const [vintage, setVintage] = useState<string | null>(null)
  const requested = vintage && vintage !== initial?.vintage ? vintage : null
  const selected = useApi(signal => requested ? api.steoRelease(requested, signal) : Promise.resolve(null), [requested])
  const vintages = initial?.vintages
  const historical = useMemo(() => selected.data && selected.data.vintage === requested && vintages
    ? globalBalanceFromSteo(selected.data, { vintages }) : null, [requested, selected.data, vintages])
  const title = 'Global Oil Supply/Demand Balance'
  if (!initial) return <Panel
    sources={['steo']}
    id="global-balance"
    title={title}
  >
    <p className="px-4 py-6 text-sm text-muted">No STEO release with world production and consumption is available. Run python steo/sync.py.</p>
  </Panel>
  const data = historical ?? initial
  const available = !requested || historical != null
  const forecastStart = data.months.find(m => m.status !== 'historical' && (!data.observationMonth || m.period > data.observationMonth))?.period ?? null
  const preset = cumulativeBalance(data, span === 'custom' ? DEFAULT_SPAN : span)
  // The custom interval starts as the preset window and is kept as typed across release switches; a release that
  // does not publish it shows an error instead of a clamped interval.
  const range = custom ?? { start: preset.start ?? data.months[0]?.period ?? '', end: preset.end ?? data.months.at(-1)?.period ?? '' }
  const ranged = span === 'custom' ? cumulativeRange(data, range.start, range.end) : null
  const window = ranged ? (ranged.ok ? ranged : { start: null, end: null, rows: [], missing: [] }) : preset
  const published = publishedRange(data)
  const cumulativeRows = window.rows.map((row, i, rows) => ({ ...row,
    historical: row.status === 'historical' ? row.cumulative : null,
    // The dashed segment starts at the last reported month so the line stays continuous across the boundary.
    forecast: row.status !== 'historical' || rows[i + 1]?.status === 'estimate_forecast' ? row.cumulative : null }))
  const total = window.rows.at(-1)?.cumulative ?? null
  const aside = (
    <div className="flex flex-wrap items-center gap-2">
      <CompactSegmented variant="roomy"
        label="Balance view"
        value={view}
        onChange={setView}
        options={[
          {
            value: 'monthly',
            label: 'Monthly'
          },
          {
            value: 'cumulative',
            label: 'Cumulative'
          }
        ]}
      />
      {view === 'cumulative' ? <CompactSegmented variant="roomy"
        label="Cumulative period"
        value={span}
        onChange={setSpan}
        options={[
          ...CUMULATIVE_SPANS.map(value => ({
            value,
            label: `${value}M`
          })),
          {
            value: 'custom' as const,
            label: 'Custom range'
          }
        ]}
      /> : null}
      {available && view === 'cumulative' && span === 'custom' ? (
        <span className="inline-flex items-center gap-1 text-[11px] text-muted">
          {(['start', 'end'] as const).map((key, i) => <label key={key} className="inline-flex items-center gap-1">
            {i ? <span aria-hidden>to</span> : null}
            <span className="sr-only">{key === 'start' ? 'Start month (inclusive)' : 'End month (inclusive)'}</span>
            <input type="month" value={range[key]} min={published.first ?? undefined} max={published.last ?? undefined} placeholder="YYYY-MM"
              onChange={event => setCustom({ ...range, [key]: event.target.value })}
              className="w-[8.5rem] rounded-md border border-edge bg-panel px-2 py-1 font-mono text-[11px] text-foreground [color-scheme:dark]" />
          </label>)}
        </span>
      ) : null}
      <label className="inline-flex items-center gap-1">
        <span className="sr-only">STEO release</span>
        <select value={vintage ?? initial.vintage} onChange={event => setVintage(event.target.value === initial.vintage ? null : event.target.value)}
          className="rounded-md border border-edge bg-panel px-2 py-1 font-mono text-[11px] text-foreground">
          {initial.vintages.map(v => <option key={v} value={v}>STEO {v}{v === initial.vintage ? ' (current)' : ''}</option>)}
        </select>
      </label>
    </div>
  )
  return (
    <Panel sources={['steo']} id="global-balance" title={title} aside={aside}>
      {!available ? <p role={selected.loading ? 'status' : 'alert'} className="px-4 py-6 text-sm text-muted">
        {selected.loading ? `Loading STEO ${requested}…` : selected.error ?? `STEO ${requested} is unavailable.`}
      </p> : <>
      <div className="space-y-2 px-4 py-3">
        <p className="text-[11px] text-muted">
          <Chip label="Implied" tone="neutral" title="World production minus world consumption; not measured inventory change" />{' '}
          Implied global balance (world production − consumption, total liquids), not measured inventory changes.
          Report vintage <b className="font-mono text-foreground">STEO {data.vintage}</b>{data.released ? ` (released ${formatDate(data.released)})` : ''} ·
          observation month <b className="font-mono text-foreground">{data.observationMonth ?? '—'}</b> (last reported-history month) ·
          {forecastStart ? <> estimate / forecast from <b className="font-mono text-foreground">{forecastStart}</b></> : ' no forecast months'}.
        </p>
        {data.warnings.map(w => <p key={w} className="text-[11px] text-amber">{w}</p>)}
        {view === 'monthly' ? (
          <figure className="min-w-0">
            <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
              <span>Monthly balance · mb/d</span>
              <span><i className="mr-1 inline-block h-2 w-2 rounded-sm align-middle" style={{ background: SURPLUS }} />Surplus (implied build)</span>
              <span><i className="mr-1 inline-block h-2 w-2 rounded-sm align-middle" style={{ background: DEFICIT }} />Deficit (implied draw)</span>
              <span><i className="mr-1 inline-block h-2 w-2 rounded-sm border border-dashed border-muted align-middle opacity-60" />Faded, dashed = estimate / forecast</span>
            </figcaption>
            <div className="h-64">
              <RowsChart
                rows={data.months}
                height={'100%'}
                x={{ kind: 'category', value: 'period' }}
                formatAxis={{ left: value => signed(Number(value), 1) }}
                legend={false}
                references={[{ value: 0, color: 'rgb(var(--color-muted))', label: '' }]}
                shading={[
                  ...(forecastStart
                    ? [
                        {
                          from: forecastStart,
                          to: data.months.at(-1)!.period,
                          fill: 'rgb(var(--color-muted))',
                          opacity: 0.06,
                          label: 'Estimate / forecast',
                        },
                      ]
                    : []),
                ]}
                series={[
                  {
                    id: 'balance',
                    value: 'balance',
                    label: 'balance',
                    kind: 'bar',
                    bars: m => ({
                      fill: m.balance >= 0 ? SURPLUS : DEFICIT,
                      opacity: m.status === 'historical' ? 0.9 : 0.35,
                      stroke: m.status === 'historical' ? 'none' : m.balance >= 0 ? SURPLUS : DEFICIT,
                      dash: parseChartDash('2 2'),
                    }),
                  },
                ]}
                tooltip={(row, _label, entries) => <BalanceTooltip active payload={rowTooltipEntries(row, entries)} />}
              />
            </div>
          </figure>
        ) : (
          <figure className="min-w-0">
            <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
              <span>Cumulative balance · million bbl · {window.start ?? '—'} to {window.end ?? '—'}, reset to 0 at start of {window.start ?? '—'}</span>
              {total != null ? <span className="font-mono normal-case text-foreground">{signed(
                total,
                1
              )} million bbl {total >= 0 ? 'accumulated surplus' : 'accumulated deficit'}</span> : null}
            </figcaption>
            {ranged && !ranged.ok ? <p role="alert" className="text-[11px] text-amber">{ranged.error}</p> : null}
            {ranged?.ok ? (
              <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 rounded-lg border border-edge bg-ink/40 px-3 py-2">
                <span className="text-[10px] uppercase tracking-wider text-muted">{ranged.start} to {ranged.end} inclusive · STEO {data.vintage}</span>
                <b className={`font-mono text-2xl ${ranged.total == null ? 'text-muted' : ranged.total >= 0 ? 'text-cyan' : 'text-amber'}`}>
                  {ranged.total == null ? '—' : `${signed(ranged.total, 1)} million bbl`}</b>
                <span className="text-[11px] text-muted">
                  {ranged.total == null ? 'no published months' : ranged.total >= 0 ? 'accumulated surplus (implied build)' : 'accumulated deficit (implied draw)'} ·
                  {' '}{ranged.rows.length} of {ranged.months} months, {ranged.days} calendar days · {ranged.historical} reported history, {ranged.forecast} estimate / forecast
                </span>
              </div>
            ) : null}
            {window.missing.length ? <p className="text-[11px] text-amber">STEO {data.vintage} does not publish {window.missing.join(', ')}; the total covers {window.rows.length} of {ranged?.ok ? ranged.months : span} months and nothing is filled in.</p> : null}
            <div className="h-64">
              <RowsChart
                rows={cumulativeRows}
                height={'100%'}
                x={{ kind: 'category', value: 'period' }}
                formatAxis={{ left: value => signed(Number(value), 0) }}
                legend={false}
                references={[{ value: 0, color: 'rgb(var(--color-muted))', label: '' }]}
                series={[
                  {
                    id: 'historical',
                    value: 'historical',
                    label: 'Reported history',
                    kind: 'area',
                    color: SURPLUS,
                    width: 2,
                    fill: SURPLUS,
                    fillOpacity: 0.12,
                  },
                  {
                    id: 'forecast',
                    value: 'forecast',
                    label: 'Estimate / forecast',
                    kind: 'area',
                    color: SURPLUS,
                    width: 2,
                    dash: parseChartDash('4 3'),
                    fill: SURPLUS,
                    fillOpacity: 0.05,
                  },
                ]}
                tooltip={(row, _label, entries) => <BalanceTooltip cumulative active payload={rowTooltipEntries(row, entries)} />}
              />
            </div>
          </figure>
        )}
      </div>
      <p className="border-t border-edge px-4 py-2 text-[10px] text-muted">
        Source: EIA Short-Term Energy Outlook, one release only (no cross-release stitching). Monthly volume = balance
        × calendar days. Above zero = supply surplus (implied build);
        below zero = deficit (implied draw). Definition fingerprints: production {data.definitions.production ?? '—'}, consumption {data.definitions.consumption ?? '—'}.
        Reported history can include EIA estimates and later revisions. <Link
          to="/eia/global-balance"
          className="text-accent-text hover:underline"
        >Full STEO balance table &amp; revisions</Link> · <Link
          to="/supply-demand"
          className="text-accent-text hover:underline"
        >Supply &amp; Demand</Link>
      </p>
      </>}
    </Panel>
  )
}

export function PulseGlobalBalancePanel() {
  const pulse = usePanelPulse()
  if (pulse.loading) return <PulsePending title="Global Oil Supply/Demand Balance" id="global-balance" error={null} />
  if (pulse.error) return <PulsePending title="Global Oil Supply/Demand Balance" id="global-balance" error={pulse.error} />
  return <GlobalBalancePanel initial={pulse.data?.globalBalance ?? null} />
}
