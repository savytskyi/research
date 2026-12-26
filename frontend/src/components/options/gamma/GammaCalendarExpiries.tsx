import { useState } from 'react'
import { CALENDAR_SIGNS, expiryBars, expiryLabel, fmtDay, fmtEt, nextMajorExpiry, type CalendarSign, type ExpiryBar } from '../../../lib/optionsGammaCalendar'
import { fmtExposure } from '../../../lib/optionsGammaHeatmap'
import type { GammaCalendarExpiry, GammaCalendarResponse } from '../../../../shared/types/optionsGamma'
import { TipRow, tooltipBox } from './GammaShared'
import { share } from '../../../lib/numbers'

// Panel 11, above the surface: CURRENT gross gamma by option expiration (observed OI and IV, each future at its own
// reference price), from the same engine evaluation as column 0 of the surface. Not a forecast of the gamma that will
// disappear at expiry: positions can change before then. The projected (frozen-OI) step is shown apart.

const MONTHLY = '#f5b942', WEEKLY = '#64748b'
const PLOT_H = 84
const WEEKDAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
const isoDate = (yyyymmdd: string) => `${yyyymmdd.slice(0, 4)}-${yyyymmdd.slice(4, 6)}-${yyyymmdd.slice(6, 8)}`
const weekday = (date: string) => WEEKDAY[new Date(`${date}T00:00:00Z`).getUTCDay()]

type Selected = { expiry: string; tradingClass: string } | null
type Props = {
  data: GammaCalendarResponse; sign: CalendarSign; selected: Selected; days: number
  onExpiry: (e: GammaCalendarExpiry) => void; code: (l: string | null | undefined) => string
}

export function GammaCalendarExpiries({ data, sign, selected, days, onExpiry, code }: Props) {
  const [hover, setHover] = useState<{ bar: ExpiryBar; x: number; y: number } | null>(null)
  const bars = expiryBars(data)
  if (!bars.length) return null
  const unit = data.model?.unit ?? 'usd_1pct'
  const max = Math.max(...bars.map(b => b.gross), 0) || 1
  const total = bars.reduce((t, b) => t + b.gross, 0)
  const next = nextMajorExpiry(data)
  const isSelected = (e: GammaCalendarExpiry) => !!selected && selected.expiry === e.option_expiry && selected.tradingClass === e.trading_class
  return <div className="space-y-1.5">
    <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
      <p className="text-xs text-foreground">Current gross gamma by expiration <span className="text-muted">· observed OI and IV, each future at its current reference price · {unit === 'usd_1pct' ? 'USD /1%' : 'futures /$1'} · Σ {fmtExposure(
        total,
        unit
      )}</span></p>
      <span className="flex items-center gap-3 text-[11px] text-muted">
        <span className="inline-flex items-center gap-1"><span className="inline-block h-2 w-3 rounded-sm" style={{ background: MONTHLY }} />Monthly (LO)</span>
        <span className="inline-flex items-center gap-1"><span className="inline-block h-2 w-3 rounded-sm" style={{ background: WEEKLY }} />Weekly</span>
        {sign !== 'gross' ? <span title={CALENDAR_SIGNS.find(s => s.value === sign)?.hint}>Gross (unsigned): scenario {sign} applies to the surface only</span> : null}
      </span>
    </div>
    {next ? <p className="text-[11px] text-muted">
      <span className="text-foreground">Next {next.monthly ? 'monthly expiration' : 'expiration'}: {expiryLabel(next.expiry)} ({fmtDay(
        isoDate(next.expiry.option_expiry),
        weekday(isoDate(next.expiry.option_expiry))
      )}, {fmtEt(next.expiry.cutoff)})
        {' '}carries <span className="font-mono">{share(next.share)}</span> of current gross gamma ({fmtExposure(next.gross, unit)})</span>
      {' '}— attached to that expiry today; positions can change before it expires.
      {next.step ? <> <span title="Surface model at the reference price, open interest frozen: the reference column on its last live day vs the next day (includes one day of decay of the rest).">Modeled, frozen OI: {fmtExposure(
        next.step.before,
        unit
      )} → {fmtExposure(
        next.step.after,
        unit
      )} the next day (a what-if, not a forecast of the gamma that will disappear).</span></>
        : <> Beyond the {days}-day horizon, so no modeled step.</>}
    </p> : null}
    <div className="overflow-x-auto rounded-lg border border-edge bg-ink/40">
      <div className="px-2 pt-2" style={{ minWidth: Math.max(320, bars.length * 34) }}>
        <div
          className="relative flex items-end gap-[3px]"
          style={{ height: PLOT_H }}
          role="group"
          aria-label="Current gross gamma by option expiration; click a bar segment to show only that expiration on the surface"
        >
          {bars.map(bar => <div key={bar.date} className="flex h-full min-w-0 flex-1 flex-col justify-end"
            onMouseMove={event => setHover({ bar, x: event.clientX, y: event.clientY })} onMouseLeave={() => setHover(null)}>
            {bar.segments.map(s => {
              const active = isSelected(s.expiry)
              const dim = selected && !active
              return <button
                key={s.expiry.index}
                type="button"
                onClick={() => onExpiry(s.expiry)}
                onFocus={event => {
                  const r = event.currentTarget.getBoundingClientRect()
                  setHover({
                    bar,
                    x: r.right,
                    y: r.top
                  })
                }}
                onBlur={() => setHover(null)}
                aria-pressed={active}
                aria-label={`${expiryLabel(s.expiry)}: ${fmtExposure(s.gross, unit)}, ${share(s.share)} of current gross gamma`}
                className={`w-full rounded-[1px] ${active ? 'ring-1 ring-accent' : ''}`}
                style={{
                  height: Math.max(
                    1.5,
                    (s.gross / max) * PLOT_H
                  ),
                  background: active ? 'rgb(var(--color-accent))' : s.expiry.monthly ? MONTHLY : WEEKLY,
                  opacity: dim ? 0.35 : 1
                }}
              />
            })}
          </div>)}
        </div>
        <div className="flex gap-[3px] border-t border-edge pb-1 pt-0.5">
          {bars.map(bar => <span
            key={bar.date}
            className={`min-w-0 flex-1 truncate text-center font-mono text-[9px] ${bar.monthly ? 'text-[#f5b942]' : 'text-muted'}`}
          >
            {bar.date.slice(5)}
          </span>)}
        </div>
      </div>
    </div>
    <p className="text-[11px] text-muted">Each bar is one expiration date (segments: series on that date, e.g. a monthly and a weekly on different futures).
      Click a segment to show only that expiration on the surface; click it again for all. Bars sum to the model's current gross at the reference ({fmtExposure(
      data.current?.gross ?? null,
      unit
    )}).</p>
    {hover ? <div className={`${tooltipBox} pointer-events-none fixed z-50 w-80`}
      style={{ left: Math.min(hover.x + 16, window.innerWidth - 336), top: Math.min(hover.y + 16, window.innerHeight - 320) }}>
      <BarTip bar={hover.bar} unit={unit} data={data} code={code} />
    </div> : null}
  </div>
}

function BarTip({ bar, unit, data, code }: {
  bar: ExpiryBar;
  unit: 'usd_1pct' | 'futures_1usd';
  data: GammaCalendarResponse;
  code: (l: string | null | undefined) => string
}) {
  const futures = new Map<string, number>()
  for (const s of bar.segments) futures.set(s.expiry.contract, (futures.get(s.expiry.contract) ?? 0) + s.gross)
  return <>
    <p className="mb-1 font-semibold text-foreground">Expiration {weekday(bar.date)} {bar.date} · {bar.monthly && bar.weekly ? 'monthly + weekly' : bar.monthly ? 'monthly (LO)' : 'weekly'}</p>
    <p className="mb-1 text-[11px] text-muted">Cut-off {fmtEt(bar.cutoff)}</p>
    <TipRow label="Current gross gamma" value={fmtExposure(bar.gross, unit)} />
    <TipRow label="Share of current gross" value={share(bar.share)} />
    <TipRow label="Options (with OI and IV)" value={bar.options.toLocaleString('en-US')} />
    <TipRow label="Open interest" value={Math.round(bar.openInterest).toLocaleString('en-US')} />
    <div className="my-1 border-t border-edge" />
    {bar.segments.map(s => <TipRow
      key={s.expiry.index}
      label={<span style={{ color: s.expiry.monthly ? MONTHLY : '#a3b1c2' }}>{s.expiry.trading_class} {code(s.expiry.contract)}</span>}
      value={`${fmtExposure(s.gross, unit)} · ${s.expiry.contracts} opt · OI ${Math.round(s.expiry.open_interest).toLocaleString('en-US')}`}
    />)}
    {futures.size > 1 ? <p className="text-[11px] text-muted">By futures contract: {[...futures].map(([c, v]) => `${code(c)} ${fmtExposure(
      v,
      unit
    )}`).join(' · ')}</p> : null}
    <div className="mt-1 border-t border-edge pt-1 text-[11px] text-muted">
      <p>Current, not projected: observed OI and IV, gross (calls + puts, unsigned). Positions can change before expiration.</p>
      <p>Snapshot run {data.snapshot?.run_id}, captured {bar.capturedAt ? `${bar.capturedAt.slice(0, 16).replace('T', ' ')}Z` : '—'}.</p>
    </div>
  </>
}
