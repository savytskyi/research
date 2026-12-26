import { Panel } from '../../components/ResearchPanel'
import { useMemo, useState } from 'react'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../../lib/api'
import { useApi } from '../../hooks/useApi'
import { formatDate } from '../../../shared/lib/format'
import { calendarRows, formatSpread, ordinal } from '../../lib/marketStructure'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import type { CalendarPoint, CalendarSeries } from '../../../shared/types/marketStructure'
import type { CalendarRow } from '../../lib/marketStructure'
import { RangeControl, SegmentedControl } from '../../components/Controls'
import { filterRange, type RangeKey } from '../../../shared/lib/stats'

import { DASH, Fold, SERIES } from './presentation'

// WTI vs Brent calendar spreads from IBKR historical daily TRADES closes (/api/market-structure/calendar). Each product
// keeps its own sessions and contracts; a missing or unproven session is a gap, never filled or joined to settlements.
const CALENDAR_PRODUCTS = [
  { id: 'CL', name: 'WTI', color: SERIES[0], dash: undefined },
  { id: 'BZ', name: 'Brent (NYMEX BZ)', color: SERIES[1], dash: DASH[1] },
] as const
const CALENDAR_RANKS = [2, 6, 12] as const

function CalendarLeg({ product, point }: { product: (typeof CALENDAR_PRODUCTS)[number]; point?: CalendarPoint }) {
  if (!point) return <p
    style={{ color: product.color }}
    className="font-semibold"
  >{product.name}: <span className="font-normal text-muted">no session</span></p>
  const near = point.legs[0], far = point.legs.at(-1)
  return (
    <div>
      <p
        style={{ color: product.color }}
        className="font-semibold"
      >{product.name}: <span className="font-mono">
          {formatSpread(
            point.value,
            'USD/barrel',
            true
          )}
        </span></p>
      {point.value != null ? <p className="text-[10px] text-muted">{near} {formatUsd2(point.m1)} (exp {point.expirations[0]}) − {far} {formatUsd2(point.far)} (exp {point.expirations.at(-1)})</p>
        : <p className="text-[10px] text-amber">{point.reason}</p>}
      {point.roll ? <p className="text-[10px] text-amber">Front rolled{point.rolledFrom ? ` from ${point.rolledFrom}` : ''}</p> : null}
    </div>
  )
}
const formatUsd2 = (v: number | null | undefined) => (v == null ? '—' : `$${v.toFixed(2)}`)

function CalendarTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: CalendarRow }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="max-w-[360px] space-y-1.5 rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(row.date)} · IBKR daily close</p>
      {CALENDAR_PRODUCTS.map(p => <CalendarLeg key={p.id} product={p} point={row.points[p.id]} />)}
    </div>
  )
}

function coverageText(s: CalendarSeries | undefined) {
  if (!s) return 'not published'
  if (!s.firstDate) return s.reason ?? 'no proven session yet'
  return `${formatDate(s.firstDate)} – ${formatDate(s.latestDate ?? s.firstDate)} · ${s.sessions.toLocaleString()} sessions`
}

export function CalendarSpreadPanel() {
  const result = useApi(signal => api.marketStructureCalendar(signal), [])
  const [ranks, setRanks] = useState<(typeof CALENDAR_RANKS)[number]>(2)
  const [range, setRange] = useState<RangeKey>('All')
  const series = useMemo(() => result.data?.series ?? [], [result.data?.series])
  const all = useMemo(() => calendarRows(series, ranks), [series, ranks])
  const kept = new Set(filterRange(all.map(r => ({ date: r.date })), range).map(r => r.date))
  const rows = all.filter(r => kept.has(r.date))
  const of = (product: string) => series.find(s => s.product === product && s.ranks === ranks)
  const rolls = rows.filter(r => r.points.CL?.roll).length
  return (
    <Panel className="scroll-mt-4" sectionId="calendar-spreads" sources={['ibkr_futures_history']} title="WTI vs Brent calendar spreads"
      aside={<span>IBKR historical daily TRADES close · not settlements · USD/bbl</span>}>
      <div className="space-y-2 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <SegmentedControl
            label="Calendar spread"
            value={String(ranks)}
            onChange={v => setRanks(Number(v) as 2 | 6 | 12)}
            options={CALENDAR_RANKS.map(n => ({
              value: String(n),
              label: `M1−M${n}`,
              title: `Front contract minus the ${ordinal(n)} contract, each product's own delivery months`
            }))}
          />
          <RangeControl value={range} onChange={setRange} />
        </div>
        {result.error ? <ErrorState message={result.error} /> : !result.data ? <LoadingState label="Loading calendar spreads…" /> : <>
          <div className="flex flex-wrap gap-x-5 gap-y-1 text-[11px] text-subtle" data-testid="calendar-coverage">
            {CALENDAR_PRODUCTS.map(p => {
              const s = of(p.id)
              return <span key={p.id} className={s?.firstDate ? '' : 'text-muted'}>
                <svg
                  width="18"
                  height="6"
                  className="mr-1 inline-block align-middle"
                  aria-hidden
                >
                  <line
                    x1="0"
                    y1="3"
                    x2="18"
                    y2="3"
                    stroke={p.color}
                    strokeWidth="2"
                    strokeDasharray={p.dash}
                  />
                </svg>
                <b>{p.id}1 − {p.id}{ranks}</b> <span className="text-muted">· {coverageText(s)}</span>
              </span>
            })}
          </div>
          {rows.length ? <div className="h-72" role="img" aria-label={`WTI and Brent M1 minus M${ranks} calendar spreads, IBKR daily closes`}>
            <RowsChart
              rows={rows}
              height={'100%'}
              x={{ kind: 'category', value: 'date', tick: (d: string) => d.slice(0, 7) }}
              formatAxis={{ left: v => `$${Number(v).toFixed(Math.abs(Number(v)) < 10 ? 1 : 0)}` }}
              domain={{ left: ['auto', 'auto'] }}
              legend={false}
              references={[{ value: 0, color: '#64748b', dash: parseChartDash('4 4'), label: '' }]}
              series={[
                ...CALENDAR_PRODUCTS.filter(p => of(p.id)?.firstDate).map(p => ({
                  id: String(p.id),
                  value: p.id,
                  label: `${p.id}1 − ${p.id}${ranks}`,
                  color: p.color,
                  width: 1.75,
                  dash: parseChartDash(p.dash),
                })),
              ]}
              tooltip={(row, _label, entries) => <CalendarTooltip active payload={rowTooltipEntries(row, entries)} />}
            />
          </div> : <NoData label={`No M1−M${ranks} history published.`} />}
          {CALENDAR_PRODUCTS.map(p => of(p.id)).filter(s => s && !s.firstDate).map(s =>
            <p key={s!.id} className="text-[11px] text-amber">{s!.label}: {s!.reason ?? 'no proven session yet'}.</p>)}
          <p className="text-[10px] leading-4 text-muted">
            Positive = backwardation (M1 above M{ranks}). Each line is that product&apos;s own front contract minus its own {ordinal(ranks)} contract by delivery month, ranked per CME session
            among contracts not past their last trade day; a session counts only when the ranking is proven and both contracts have a bar, otherwise it is a gap.
            {rolls ? ` CL fronts roll ${rolls} times in this window; hover a session for its contracts, expiries and rolls.` : ' Hover a session for its contracts, expiries and rolls.'}
          </p>
          <Fold label="Basis and coverage">
            <p>{result.data.note}</p>
            <p>These are IBKR historical daily TRADES closes (full Globex session), not exchange settlements; the spread table and
              distributions above use retained settlements and are a separate basis. Nothing is interpolated or filled.</p>
            {series.filter(s => s.ranks === ranks).map(s => <p key={s.id}><span className="text-subtle">{s.label}:</span> {coverageText(s)}{s.firstDate && s.points.length > s.sessions ? ` (${s.points.length - s.sessions} sessions inside the span are gaps)` : ''}.</p>)}
          </Fold>
        </>}
      </div>
    </Panel>
  )
}
