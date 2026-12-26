import { useState } from 'react'
import { useCryptoPoll } from '../hooks/useCryptoPoll'
import { instrumentQuery } from '../lib/cryptoMarketData'
import { ResearchChart, type Line } from '../sections/crypto/ResearchChart'
import type { LiveDepthPoint, LiveDepthReading } from '../../shared/lib/liveDepth'

export type LiveDepthData = {
  diagnostics?: LiveDepthReading | null
}

const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 7 })
const fmt = (value: number | null | undefined, unit = '') =>
  value == null ? '—' : `${number.format(value)}${unit ? ` ${unit}` : ''}`
const time = (value: number) => new Date(value).toISOString().slice(11, 19) + ' UTC'
const cyan = '#5ddaf4'
const buy = '#6ee7b7'
const sell = '#fda4af'

function History({ instrument, unit }: { instrument: string; unit: string }) {
  const { data, error } = useCryptoPoll<{ points: LiveDepthPoint[] }>(
    `flow-live?${instrumentQuery(instrument)}&history=1`, 4000,
  )
  if (!data) return <p className="text-sm text-muted">{error ?? 'Loading diagnostic history…'}</p>
  const history = data.points
  const line = (
    id: Exclude<keyof LiveDepthPoint, 'time_ms'>, label: string, unit: string, color = cyan,
  ): Line => ({
    id, label, unit, color, step: 3500,
    points: history.flatMap(point => point[id] == null ? [] : [[point.time_ms, point[id]]]),
  })
  const common = { height: 190, formatTime: time }
  return <div className="grid gap-3 xl:grid-cols-2">
    <ResearchChart {...common} title="Normalized OFI" lines={[line('normalized_ofi', 'OFI', 'ratio')]} />
    <ResearchChart {...common} title="Realized midprice volatility"
      lines={[line('realized_volatility_bps', 'Volatility', 'bps')]} />
    <ResearchChart {...common} title="Trade intensity and volume pace"
      lines={[line('trades_per_second', 'Fills', 'fills/s'),
        { ...line('volume_per_second', 'Volume', `${unit}/s`, '#f5b942'), axis: 'right' }]} />
    <ResearchChart {...common} title="Aggressive buying and selling pressure"
      lines={[line('buy_volume', 'Buy volume', unit, buy), line('sell_volume', 'Sell volume', unit, sell)]} />
    <ResearchChart {...common} title="Displayed liquidity walls"
      lines={[line('active_walls', 'Visible walls', 'levels'),
        { ...line('oldest_wall_seconds', 'Oldest wall', 's', '#f5b942'), axis: 'right' }]} />
    <ResearchChart {...common} title="Wall withdrawals and reappearances"
      lines={[line('withdrawals', 'Withdrawals', 'levels', sell),
        line('reappearances', 'Reappearances', 'levels', buy)]} />
  </div>
}

export function LiveDepthDiagnostics({ instrument, data, sizeUnit, priceUnit, snapshotOnly }: {
  instrument: string; data?: LiveDepthData; sizeUnit: string; priceUnit: string; snapshotOnly?: boolean
}) {
  const [chartOpen, setChartOpen] = useState(false)
  const reading = data?.diagnostics
  const fresh = reading && Date.now() - reading.time_ms < 10_000 ? reading : undefined
  return <section className="space-y-3 rounded-xl border border-edge bg-panel p-4" aria-label="Live depth diagnostics">
    <div>
      <h2 className="font-semibold">Live depth diagnostics</h2>
      <p className="text-xs text-muted">
        {fresh ? `Through ${time(fresh.time_ms)} · ` : ''}30-second windows · Last 5 minutes of live history
      </p>
    </div>
    {!fresh && <p className="text-sm text-muted">Waiting for live observations.</p>}
    {fresh && <>
      {fresh.book_observed_seconds != null && <p className="text-xs text-muted">
        Book coverage {fresh.book_observed_seconds}/30 sampled seconds
        {fresh.book_longest_gap_seconds ? ` · longest gap ${fresh.book_longest_gap_seconds} s` : ''}
        {!fresh.book_window_complete ? ' · book window incomplete' : ''}
        {fresh.trade_window_complete === false ? ' · trade feed coverage unverified' : ''}
      </p>}
      <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-3 xl:grid-cols-6">
        {[
          ['Normalized OFI', snapshotOnly ? 'Snapshot feed' : fmt(fresh.normalized_ofi)],
          ['Trade intensity', fmt(fresh.trades_per_second, 'fills/s')],
          ['Volume pace', fmt(fresh.volume_per_second, `${sizeUnit}/s`)],
          ['Realized midprice volatility', fmt(fresh.realized_volatility_bps, 'bps')],
          ['Aggressive buy volume', fmt(fresh.buy_volume, sizeUnit)],
          ['Aggressive sell volume', fmt(fresh.sell_volume, sizeUnit)],
        ].map(([label, value]) => <div key={label}>
          <dt className="text-xs text-muted">{label}</dt><dd className="font-mono">{value}</dd>
        </div>)}
      </dl>
      <p className="text-xs text-muted">
        OFI is summed best-quote OFI divided by summed displayed best bid and ask sizes at the same updates.
        Volatility uses sampled midprice log returns. Rolling readings need 30 seconds of continuous capture.
      </p>
      <div className="space-y-1">
        <h3 className="text-sm font-semibold">Liquidity walls</h3>
        <p className="text-sm">
          {fmt(fresh.active_walls)} visible · {fmt(fresh.withdrawals)} withdrawals · {fmt(fresh.reappearances)} reappearances
        </p>
        <p className="text-xs text-muted">
          Sampled among the best 20 levels per side. A wall starts at 3× the side’s median size.
          Withdrawal means displayed size fell to half its observed peak or less at a still-visible price.
          The feed does not confirm cancellations. Reappearances are tracked for 60 seconds while the price remains observable.
        </p>
      </div>
      {fresh.walls.length > 0 && <div className="overflow-auto">
        <table className="text-left text-sm">
          <thead className="text-xs text-muted"><tr>
            {['Side', `Price (${priceUnit})`, `Size (${sizeUnit})`, 'Observed age'].map(label =>
              <th className="pr-5 font-medium" scope="col" key={label}>{label}</th>)}
          </tr></thead>
          <tbody>{fresh.walls.map(wall => <tr key={`${wall.side}:${wall.price}`} className="font-mono">
            <td className="pr-5">{wall.side}</td><td className="pr-5">{fmt(wall.price)}</td>
            <td className="pr-5">{fmt(wall.size)}</td><td>{fmt(wall.age_seconds, 's')}</td>
          </tr>)}</tbody>
        </table>
      </div>}
      {fresh.wall_changes.length > 0 && <ul className="space-y-1 text-xs text-muted" aria-label="Recent wall changes">
        {fresh.wall_changes.map(change => <li key={`${change.time_ms}:${change.side}:${change.price}`}>
          {time(change.time_ms)} · {change.side} {change.kind} at {fmt(change.price, priceUnit)}
          {' · '}{fmt(change.previous_size)} → {fmt(change.size, sizeUnit)}
        </li>)}
      </ul>}
    </>}
    <details open={chartOpen}
      onToggle={event => setChartOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-sm font-medium">Diagnostic charts</summary>
      {chartOpen && <div className="mt-3">
        <History instrument={instrument} unit={sizeUnit} />
      </div>}
    </details>
  </section>
}
