import { CompactSegmented } from './Controls'
import { useState } from 'react'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'
import { coverageText, etTime, pct, usd, weekdayShort, type WeekBar, type WeekData, type WeeklyPriceResponse, } from '../../shared/lib/weeklyPrice'

// Oil Price This Week (Market Pulse): the front CL or BZ contract's 15-min bars for This Week / Last Week, with the
// week's high and low, a front-month roll marker and the previous week's close of the same contract.
// Source: pricing/futures_intraday.py via /api/pricing/week-price (server/weeklyPrice.ts). Each instrument loads on
// its own, so one failing never blocks the other or the rest of Market Pulse.

type WeekKey = 'this' | 'last'
type Instrument = 'CL' | 'BZ'

const NAME: Record<Instrument, string> = { CL: 'WTI', BZ: 'Brent' }
const LINE = '#2a9fc9'
const PREV = '#b87c14'
const HIGH = '#34d399'
const LOW = '#fb7185'

function Tile({ label, value, detail, tone }: { label: string; value: string; detail?: string; tone?: 'up' | 'down' | null }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2">
      <p className="truncate text-[10px] uppercase tracking-wider text-muted">{label}</p>
      <p className={`font-mono text-base font-semibold ${tone === 'up' ? 'text-emerald-300' : tone === 'down' ? 'text-rose-300' : 'text-foreground'}`}>
        {value}
      </p>
      {detail ? <p className="truncate text-[10px] text-muted" title={detail}>{detail}</p> : null}
    </div>
  )
}

type Row = WeekBar & { i: number }

function when(week: WeekData, t: string) {
  return week.basis === 'daily' ? `${weekdayShort(t.slice(0, 10))} ${t.slice(5, 10)} close` : `${etTime(t)} ET`
}

function WeekChart({ week, instrument }: { week: WeekData; instrument: Instrument }) {
  const rows: Row[] = week.bars.map((b, i) => ({ ...b, i }))
  const index = new Map(rows.map(r => [r.t, r.i]))
  const dayStarts = rows.filter((r, i) => i === 0 || r.session !== rows[i - 1].session)
  const values = rows.flatMap(r => [r.h ?? r.c, r.l ?? r.c])
  if (week.previousClose) values.push(week.previousClose.price)
  const span = Math.max(...values) - Math.min(...values)
  const pad = Math.max(span * 0.08, 0.1)
  const domain: [number, number] = [Math.min(...values) - pad, Math.max(...values) + pad]
  const tone = week.change == null ? null : week.change > 0 ? 'up' : week.change < 0 ? 'down' : null
  const daily = week.basis === 'daily'
  const rollAt = week.roll ? index.get(week.roll.at) : undefined
  return (
    <div className="space-y-3 px-4 py-3">
      {daily ? <p role="note" className="rounded border border-amber/40 bg-amber/10 px-2.5 py-1.5 text-[11px] text-amber">
        Daily closes only — no 15-min bars were collected for this week. Points are one close per session, not intraday prices.
      </p> : null}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Tile label={`Latest · ${week.latest?.contract ?? ''}`} value={usd(week.latest?.price)} detail={week.latest ? when(week, week.latest.t) : undefined} />
        <Tile
          label={daily ? 'Week high (daily bars)' : 'Week high'}
          value={usd(week.high?.price)}
          detail={week.high ? `${when(
            week,
            week.high.t
          )} · ${week.high.contract}` : undefined}
        />
        <Tile
          label={daily ? 'Week low (daily bars)' : 'Week low'}
          value={usd(week.low?.price)}
          detail={week.low ? `${when(
            week,
            week.low.t
          )} · ${week.low.contract}` : undefined}
        />
        <Tile label={week.changeBasis === 'settlement' ? 'Week change (settlements)' : 'Change vs last week settle'} tone={tone}
          value={week.change == null ? '—' : `${usd(week.change, true)} (${pct(week.changePct)})`}
          detail={!week.previousClose ? 'same-contract close not stored'
            : week.changeBasis === 'settlement' && week.sessionClose ? `${week.sessionClose.session.slice(5)} ${usd(week.sessionClose.price)} vs ${week.previousClose.session.slice(5)} ${usd(week.previousClose.price)} · ${week.previousClose.contract}`
            : `latest bar vs ${week.previousClose.contract} ${usd(week.previousClose.price)} on ${week.previousClose.session}`} />
      </div>
      <figure className="min-w-0">
        <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
          <span>{NAME[instrument]} front month · {daily ? 'daily closes' : '15-min bar closes'} · USD/bbl · {week.monday} to {week.friday}</span>
          <span className="ml-auto normal-case tracking-normal">{week.contracts.map(c => `${c.contract} (last trade ${c.expirationDate})`).join(' → ')}</span>
        </figcaption>
        <div
          className="h-60"
          role="img"
          aria-label={`${NAME[instrument]} front-month ${daily ? 'daily closes' : '15-minute prices'} for the week of ${week.monday}; high ${usd(week.high?.price)}, low ${usd(week.low?.price)}, latest ${usd(week.latest?.price)}`}
        >
          <RowsChart
            rows={rows}
            height="100%"
            legend={false}
            x={{
              kind: 'numeric',
              value: 'i',
              domain: [0, Math.max(rows.length - 1, 1)],
              ticks: dayStarts.map(d => d.i),
              tick: i => (rows[i] ? `${weekdayShort(rows[i].session)} ${rows[i].session.slice(8)}` : ''),
            }}
            fixedAxis={{ left: domain }}
            formatAxis={{ left: value => `$${value.toFixed(domain[1] - domain[0] < 6 ? 1 : 0)}` }}
            references={
              week.previousClose
                ? [
                    {
                      value: week.previousClose.price,
                      color: PREV,
                      dash: [6, 3],
                      label: `${week.previousClose.contract} ${week.previousClose.session.slice(5)} close ${usd(week.previousClose.price)}`,
                    },
                  ]
                : []
            }
            vertical={[
              ...dayStarts.slice(1).map(d => ({ at: d.i - 0.5, label: '', color: '#2d3748', dash: [] })),
              ...(rollAt == null
                ? []
                : [{ at: rollAt - 0.5, color: '#a78bfa', dash: [3, 3], label: `roll ${week.roll!.from}→${week.roll!.to}` }]),
            ]}
            points={[
              ...(week.high
                ? [
                    {
                      at: index.get(week.high.t),
                      value: week.high.price,
                      label: `H ${usd(week.high.price)}`,
                      radius: 3.5,
                      fill: HIGH,
                    },
                  ]
                : []),
              ...(week.low
                ? [
                    {
                      at: index.get(week.low.t),
                      value: week.low.price,
                      label: `L ${usd(week.low.price)}`,
                      radius: 3.5,
                      fill: LOW,
                    },
                  ]
                : []),
            ]}
            series={[{ id: 'c', value: 'c', label: 'Close', color: LINE, width: 1.6, dots: daily }]}
            tooltip={r => (
              <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
                <p className="font-semibold text-foreground">{when(week, r.t)}</p>
                <p>
                  {r.contract} · close <span className="font-mono">{usd(r.c)}</span>
                </p>
                {r.h != null && r.l != null ? (
                  <p>
                    H <span className="font-mono">{usd(r.h)}</span> · L <span className="font-mono">{usd(r.l)}</span>
                  </p>
                ) : null}
                {r.v != null ? <p className="text-muted">Volume {r.v.toLocaleString()}</p> : null}
              </div>
            )}
          />
        </div>
      </figure>
      <div className="space-y-0.5 text-[10px] text-muted">
        <p>{coverageText(week)}.</p>
        {week.notes.filter(n => !daily || !n.startsWith('No 15-min')).map(n => <p key={n} className="text-amber">{n}</p>)}
      </div>
    </div>
  )
}

function Body({ result, instrument, week }: {
  result: {
    data: WeeklyPriceResponse | null;
    error: string | null;
    loading: boolean
  };
  instrument: Instrument;
  week: WeekKey
}) {
  if (result.error) return <div className="p-4"><ErrorState message={result.error} /></div>
  if (!result.data) return <LoadingState label={`Loading ${NAME[instrument]} weekly prices…`} />
  if (result.data.error) return <div className="p-4"><ErrorState message={result.data.error} /></div>
  const data = week === 'this' ? result.data.thisWeek : result.data.lastWeek
  if (!data) return <p className="px-4 py-6 text-[12px] text-muted">No {NAME[instrument]} prices stored for {week === 'this' ? 'this' : 'last'} week yet (neither 15-min nor daily bars).</p>
  return <WeekChart week={data} instrument={instrument} />
}

export function WeeklyPricePanel() {
  const [instrument, setInstrument] = useState<Instrument>('CL')
  const [week, setWeek] = useState<WeekKey>('this')
  const cl = useApi(signal => api.weeklyPrice('CL', signal), [])
  const bz = useApi(signal => api.weeklyPrice('BZ', signal), [])
  const result = instrument === 'CL' ? cl : bz
  return (
    <section aria-labelledby="weekly-price" className="min-w-0 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-edge px-4 py-2.5">
        <h2 id="weekly-price" className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">Oil Price This Week</h2>
        <CompactSegmented variant="outline" label="Instrument" value={instrument} onChange={setInstrument} options={[
          { value: 'CL', label: 'WTI', title: 'NYMEX CL front month' }, { value: 'BZ', label: 'Brent', title: 'NYMEX BZ (Brent last day financial) front month' }]} />
        <CompactSegmented variant="outline" label="Week" value={week} onChange={setWeek} options={[{ value: 'this', label: 'This Week' }, { value: 'last', label: 'Last Week' }]} />
        <span className="ml-auto text-[11px] text-muted">NYMEX {instrument} M+0 · 15-min bars · New York time</span>
        <DataFreshness sources={['ibkr_futures_intraday']} className="basis-full" dataThrough={result.data?.dataThrough ?? undefined} />
      </div>
      <Body result={result} instrument={instrument} week={week} />
    </section>
  )
}
