import { useState } from 'react'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import { monthTicks, pct, pp, startNote, tickLabel, unadjustedNote, yTicks } from '../lib/wtiXop'
import { ErrorState, LoadingState } from './LoadingState'
import { DataFreshness } from './DataFreshness'
import type { WtiXop, WtiXopKey, WtiXopPeriod, WtiXopPoint } from '../types/wtiXop'

// WTI futures vs XOP (oil & gas E&P ETF) on Market Pulse. Both series start at 0 %
// on a common start date, so the chart needs no second dollar axis. Collapsed and loaded only when opened
// (/api/pricing/wti-xop, pricing/wti_xop.py).

const WTI_LINE = '#d95926', XOP_LINE = '#3b82c4'
const KEYS: WtiXopKey[] = ['1W', '1M', '3M', '6M', '1Y']

function PointTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: WtiXopPoint }> }) {
  const p = active ? payload?.[0]?.payload : null
  if (!p) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(p.date)}</p>
      <p style={{ color: WTI_LINE }}>WTI futures: <b className="font-mono">{p.wti == null ? 'no CME session' : pct(p.wti, 2)}</b></p>
      <p style={{ color: XOP_LINE }}>XOP ETF: <b className="font-mono">{p.xop == null ? 'no NYSE session' : pct(p.xop, 2)}</b></p>
      {p.wti != null && p.xop != null ? <p className="text-muted">XOP − WTI <span className="font-mono">{pp(p.xop - p.wti, 2)}</span></p> : null}
    </div>
  )
}

function Stat({ label, value, detail, color }: { label: string; value: string; detail?: string; color?: string }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2">
      <p className="text-[10px] uppercase tracking-wider text-muted">
        {color ? <i
          className="mr-1.5 inline-block h-0 w-3 align-middle"
          style={{ borderTop: `2px solid ${color}` }}
        /> : null}
        {label}
      </p>
      <p className="font-mono text-lg font-semibold text-foreground">{value}</p>
      {detail ? <p className="truncate text-[10px] text-muted" title={detail}>{detail}</p> : null}
    </div>
  )
}

function PeriodView({ data, period }: { data: WtiXop; period: WtiXopPeriod }) {
  const w = period.wti, x = period.xop
  const notes = [unadjustedNote(period), startNote(period)].filter(Boolean) as string[]
  const ticks = yTicks(period)
  const monthly = period.key === '6M' || period.key === '1Y'
  const lagging = data.wti.last_session && data.xop.last_session && data.wti.last_session !== data.xop.last_session
    ? `Common end ${period.end}: WTI bars run through ${data.wti.last_session}, XOP closes through ${data.xop.last_session}; the newer session waits for the other series.` : null
  return (
    <>
      <div className="grid gap-2 sm:grid-cols-3">
        <Stat label="WTI futures (CL, roll-adjusted)" color={WTI_LINE} value={w.return_pct == null ? '—' : pct(w.return_pct)}
          detail={w.start ? `${w.start} → ${w.end} · ${w.contract_end ?? ''}${w.cl1_end != null ? ` $${w.cl1_end.toFixed(2)}` : ''}` : w.reason} />
        <Stat
          label="XOP ETF (adjusted close)"
          color={XOP_LINE}
          value={x.return_pct == null ? '—' : pct(x.return_pct)}
          detail={x.start ? `${x.start} → ${x.end}${data.xop.latest && data.xop.latest.date === x.end ? ` · $${data.xop.latest.close.toFixed(2)}` : ''}` : x.reason}
        />
        <Stat label="Relative: XOP − WTI" value={pp(period.relative_pp)} detail={period.reading ?? 'Unavailable for this period'} />
      </div>
      {period.points.length ? (
        <figure className="min-w-0">
          <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
            <span>Return since the {formatDate([w.start, x.start].filter(Boolean).sort()[0] ?? period.anchor)} close · %</span>
            <span><i className="mr-1 inline-block h-0 w-4 align-middle" style={{ borderTop: `2px solid ${WTI_LINE}` }} />WTI futures (NYMEX CL)</span>
            <span><i className="mr-1 inline-block h-0 w-4 align-middle" style={{ borderTop: `2px solid ${XOP_LINE}` }} />XOP ETF (NYSE Arca)</span>
          </figcaption>
          <div className="h-56">
            <RowsChart
              rows={period.points}
              height={'100%'}
              x={{
                kind: 'category',
                value: 'date',
                tick: value => tickLabel(String(value), monthly),
                ticks: monthly ? monthTicks(period) : undefined,
              }}
              formatAxis={{ left: value => `${Number(value) % 1 ? Number(value).toFixed(1) : Number(value).toFixed(0)}%` }}
              domain={{ left: [ticks[0], ticks.at(-1)!] }}
              yTicks={{ left: ticks }}
              legend={false}
              references={[{ value: 0, color: 'rgb(var(--color-muted))', label: '' }]}
              series={[
                {
                  id: 'wti',
                  value: 'wti',
                  label: 'WTI futures',
                  color: WTI_LINE,
                  width: 2,
                  dots: period.points.length <= 30 ? { radius: 2.5 } : undefined,
                  splitMissing: false,
                },
                {
                  id: 'xop',
                  value: 'xop',
                  label: 'XOP ETF',
                  color: XOP_LINE,
                  width: 2,
                  dots: period.points.length <= 30 ? { radius: 2.5 } : undefined,
                  splitMissing: false,
                },
              ]}
              tooltip={(row, _label, entries) => <PointTooltip active payload={rowTooltipEntries(row, entries)} />}
            />
          </div>
        </figure>
      ) : <p className="text-[11px] text-amber">No comparison for {period.key}: {w.reason ?? x.reason ?? 'insufficient data'}.</p>}
      {[...notes, lagging].filter(Boolean).map(note => <p key={note} className="text-[11px] text-muted">{note}</p>)}
      {w.rolls?.length ? w.rolls.length <= 2
        ? <p className="text-[11px] text-muted">WTI roll{w.rolls.length === 1 ? '' : 's'} in the window: {w.rolls.map(r => `${r.date} ${r.from} → ${r.to}`).join(' · ')}</p>
        : <details className="text-[11px] text-muted"><summary className="cursor-pointer">{w.rolls.length} WTI rolls in the window</summary>
          <p className="mt-1">{w.rolls.map(r => `${r.date} ${r.from} → ${r.to}`).join(' · ')}</p></details> : null}
    </>
  )
}

function Body({ data }: { data: WtiXop }) {
  const [key, setKey] = useState<WtiXopKey>('1W')
  const period = data.periods.find(p => p.key === key)
  return (
    <div className="space-y-3 px-4 py-3">
      <DataFreshness sources={['ibkr_equities', 'ibkr_futures_history']} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-muted">Did oil equities fall (or rise) more than oil? Both series start at 0 % on the same date.</p>
        <div role="group" aria-label="Comparison period" className="inline-flex rounded-md border border-edge p-0.5">
          {KEYS.map(k => <button key={k} type="button" aria-pressed={k === key} onClick={() => setKey(k)}
            className={`rounded px-2 py-0.5 text-[11px] font-semibold ${k === key ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}>{k}</button>)}
        </div>
      </div>
      {data.xop.collection.status && !['ok', 'not_due'].includes(data.xop.collection.status)
        ? <p className="text-[11px] text-amber">Latest XOP collection {data.xop.collection.status}{data.xop.collection.error ? `: ${data.xop.collection.error}` : ''}. Stored closes are shown.</p> : null}
      {!data.available || !period ? <p className="text-[11px] text-amber">
        {data.reason ?? 'No comparison available.'}
      </p> : <PeriodView
        data={data}
        period={period}
      />}
      <details className="text-[10px] leading-4 text-muted">
        <summary className="cursor-pointer">Method and caveats</summary>
        <div className="mt-1 space-y-1">
          <p><b className="text-subtle">{data.wti.label}:</b> {data.wti.basis}</p>
          <p><b className="text-subtle">{data.xop.label}:</b> {data.xop.basis}</p>
          <p><b className="text-subtle">Periods:</b> 1W is 7 calendar days, the others calendar months, back from a common end date (the earlier of the two latest
            sessions). Each series starts at its own last session on or before that date; CME and NYSE holidays
            differ, and the closes differ in time (CL settlement 14:30, XOP close 16:00 New York). Lines are joined
            across a market&apos;s holiday; a missing bar is never filled and makes the period unavailable.</p>
          <p><b className="text-subtle">Bases differ:</b> XOP is a total return (distributions reinvested); WTI is a futures excess return (no collateral interest). Over long
            periods the CL roll yield can be large, so the plain CL1 level change is shown beside it when a roll falls in the window.</p>
          <p><b className="text-subtle">Reading:</b> descriptive only. Equities also move with the broad stock market, rates, costs and hedging, so XOP under- or
            outperformance is not a valuation or timing signal and is not read as a buy or sell indication.</p>
        </div>
      </details>
    </div>
  )
}

/** Collapsed by default; the first open loads the endpoint and later toggles keep the result. */
export function WtiXopPanel() {
  const [requested, setRequested] = useState(false)
  const result = useApi(signal => requested ? api.wtiXop(signal) : Promise.resolve(null), [requested])
  return (
    <details id="wti-xop" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>WTI vs Oil Equities (XOP)</h2>
        <span className="text-[11px] text-muted">WTI futures and the XOP E&amp;P ETF from a common start: 1W to 1Y returns and the gap in percentage points</span>
      </summary>
      <div className="border-t border-edge">
        {!requested ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Comparing WTI futures with XOP…" /> : <Body data={result.data} />}
      </div>
    </details>
  )
}
