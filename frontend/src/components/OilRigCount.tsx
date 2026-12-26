import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import { buildOilRigs, RIG_COLOR, START_DATE, TOLERANCE_DAYS, type OilRigs, type RigChange } from '../lib/oilRigs'
import { ErrorState, LoadingState } from './LoadingState'
import type { RigPoint, SeriesResponse } from '../../shared/types/data'
import { DataFreshness } from './DataFreshness'
import { useSourceFreshness } from '../hooks/useSourceFreshness'

// U.S. Oil-Directed Rig Count on Market Pulse. Baker Hughes weekly oil rigs from the
// existing /api/rigs endpoint, since 2023. Collapsed and loaded only when opened. Arithmetic: lib/oilRigs.ts. The full
// history, transforms and the production/WTI lag comparison stay on /rigs/oil and the Energy drilling tab.


const signed = (value: number | null) => value == null ? '—' : `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(value)} rigs`

function Stat({ label, value, note }: { label: string; value: string; note?: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <p className="text-[10px] uppercase tracking-[0.12em] text-muted">{label}</p>
      <p className="font-mono text-sm text-foreground">{value}</p>
      {note ? <p className="text-[10px] leading-4 text-muted">{note}</p> : null}
    </div>
  )
}

function ChangeStat({ change }: { change: RigChange }) {
  return <Stat
    label={`${change.weeks}-week change`}
    value={signed(change.change)}
    note={change.prior ? `vs ${change.prior.rigs} on ${formatDate(change.prior.date)}` : `no report within ±${TOLERANCE_DAYS} days of ${change.weeks} weeks earlier`}
  />
}

function RowTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: OilRigs['rows'][number] }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row || row.rigs == null) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">Week of {formatDate(row.date)}</p>
      <p><span className="mr-1 inline-block h-2 w-2 rounded-full" style={{ background: RIG_COLOR }} />Oil rigs <b className="font-mono">{row.rigs}</b></p>
    </div>
  )
}

// One tick per half-year (first report in January and July).
const halfYearTicks = (rows: OilRigs['rows']) => {
  const seen = new Set<string>()
  return rows.filter(r => {
    const month = Number(r.date.slice(5, 7))
    const key = `${r.date.slice(0, 4)}-${month <= 6 ? 1 : 2}`
    if (r.rigs == null || (month !== 1 && month !== 7) || seen.has(key)) return false
    seen.add(key)
    return true
  }).map(r => r.date)
}
const tickLabel = (date: string) => `${date.slice(5, 7) === '01' ? 'Jan' : 'Jul'} ${date.slice(0, 4)}`

function Chart({ rigs }: { rigs: OilRigs }) {
  const latest = rigs.latest!
  const values = rigs.rows.flatMap(r => r.rigs == null ? [] : [r.rigs])
  const domain: [number, number] = [Math.floor((Math.min(...values) - 20) / 50) * 50, Math.ceil((Math.max(...values) + 20) / 50) * 50]
  return (
    <div className="h-[20rem]">
      <RowsChart
        axisLabels={{ left: 'Active oil-directed rigs' }}
        rows={rigs.rows}
        height={'100%'}
        x={{ kind: 'category', value: 'date', tick: tickLabel, ticks: halfYearTicks(rigs.rows) }}
        domain={{ left: domain }}
        yTicks={{ left: Array.from({ length: (domain[1] - domain[0]) / 50 + 1 }, (_, i) => domain[0] + i * 50) }}
        legend={false}
        points={[
          {
            at: latest.date,
            value: latest.rigs,
            radius: 4,
            fill: RIG_COLOR,
            stroke: 'rgb(var(--color-panel))',
            width: 2,
            label: String(latest.rigs),
          },
        ]}
        series={[{ id: 'rigs', value: 'rigs', label: 'U.S. oil-directed rigs', color: RIG_COLOR, width: 2 }]}
        tooltip={(row, _label, entries) => <RowTooltip active payload={rowTooltipEntries(row, entries)} />}
      />
    </div>
  )
}

function Body({ response }: { response: SeriesResponse<RigPoint> }) {
  // Holiday-aware Baker Hughes release instants from the backend calendar (the freshness line's "Next expected").
  const calendar = useSourceFreshness()?.sources.baker_hughes?.publication ?? null
  const rigs = useMemo(() => buildOilRigs(response.points, Date.now(), START_DATE, calendar), [response, calendar])
  const [showTable, setShowTable] = useState(false)
  if (!rigs.latest || !rigs.rows.some(r => r.rigs != null)) return <div className="p-4">
    <ErrorState message={`No oil rig observations since ${START_DATE.slice(
      0,
      4
    )}.`} />
  </div>
  const latest = rigs.latest
  const status = rigs.status
  const reported = rigs.rows.filter(r => r.rigs != null)
  const recent = reported.slice(-8).reverse().map((r, i, all) => {
    const prior = all[i + 1] ?? reported.at(-9)
    return { date: r.date, rigs: r.rigs!, wow: prior && Date.parse(r.date) - Date.parse(prior.date) <= 10 * 86_400_000 ? r.rigs! - prior.rigs! : null }
  })
  return (
    <div className="space-y-3 px-4 py-3">
      <h3 className="text-sm font-semibold text-foreground">U.S. Oil-Directed Rig Count ({rigs.rows[0]?.date.slice(
        0,
        4
      )}–Present)</h3>
      <DataFreshness sources={[
        'baker_hughes',
        'pricing'
      ]} />
      {status && status.state !== 'current' ? <p className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
        {status.state === 'overdue' ? `The ${formatDate(status.nextObservation)} report is overdue; the latest count is from ${formatDate(latest.date)}.` : `The ${formatDate(status.nextObservation)} report is due and not collected yet.`}
      </p> : null}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Current oil rigs" value={`${latest.rigs} rigs`} note={`week of ${formatDate(latest.date)}`} />
        {rigs.changes.map(c => <ChangeStat key={c.weeks} change={c} />)}
      </div>
      <Chart rigs={rigs} />
      <p className="text-[11px] text-subtle">Oil rigs are a slow, medium-term indicator of future U.S. supply: changes typically reach crude output months later,
        and rig productivity, DUC drawdowns and completion activity weaken the link. Context only; no signal is derived from the rig count alone.</p>
      <p className="text-[11px] text-muted">Source: Baker Hughes (historical data via AOGR), weekly U.S. rotary rig count, oil-directed rigs. Full history, transforms and the production/WTI lag comparison: <Link
        className="text-accent-text"
        to="/rigs/oil"
      >Oil rigs →</Link></p>
      <details className="text-[11px] leading-4 text-muted" onToggle={e => setShowTable((e.currentTarget as HTMLDetailsElement).open)}>
        <summary className="cursor-pointer font-semibold text-accent-text">Series, method and latest reports</summary>
        <div className="mt-2 space-y-1.5">
          <p><b className="text-subtle">Series:</b> {response.meta.source} · {response.meta.sourceCode} · column oil_rigs (U.S. land + offshore rotary rigs drilling for oil). Stored history {rigs.first ? formatDate(rigs.first) : '—'} – {formatDate(latest.date)}; this chart starts at the first report of {START_DATE.slice(
            0,
            4
          )}.</p>
          <p><b className="text-subtle">Changes:</b> latest report minus the report closest to 4, 13 and 52 weeks (28, 91, 364 days) earlier, within ±{TOLERANCE_DAYS} days so holiday-shifted releases still pair. Without a match the change is left empty. Points sit on the actual
            report date; gaps over ten days break the line instead of being interpolated.</p>
          <p><b className="text-subtle">Vintage:</b> values are the current stored Baker Hughes vintage.</p>
          {showTable ? <table className="w-full max-w-xs text-left">
            <thead className="text-muted">
              <tr>
                <th className="pr-3 font-normal">Report</th>
                <th className="pr-3 font-normal">Oil rigs</th>
                <th className="font-normal">WoW</th>
              </tr>
            </thead>
            <tbody className="font-mono">{recent.map(r => (
              <tr key={r.date}><td className="pr-3">{r.date}</td><td className="pr-3">{r.rigs}</td><td>{signed(r.wow)}</td></tr>
            ))}</tbody>
          </table> : null}
        </div>
      </details>
    </div>
  )
}

/** Collapsed by default; the first open loads the Baker Hughes history. */
export function OilRigCountPanel() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? api.rigs(signal) : Promise.resolve(null), [requested])
  return (
    <details id="oil-rigs" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>U.S. Oil-Directed Rig Count</h2>
        <span className="text-[11px] text-muted">Baker Hughes weekly oil rigs since 2023 · supply response</span>
      </summary>
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Loading Baker Hughes rig history…" /> : <Body response={result.data} />}
      </div>
    </details>
  )
}
