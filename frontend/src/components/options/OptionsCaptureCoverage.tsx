import { useState } from 'react'
import { isUnavailable, useOptions, type OptionsParams } from '../../hooks/useOptions'
import { fmtCount, utcMinute } from '../../lib/optionsFlow'
import type { OptionsChainResponse } from '../../../shared/types/optionsAnalytics'
import { ErrorState, LoadingState } from '../LoadingState'

export function OptionsCaptureCoverage({ data }: { data: OptionsChainResponse }) {
  const snapshot = data.snapshots.current.snapshot
  if (!snapshot) return null
  const rows = data.contracts
  const coverage = [
    ['Bid + ask', rows.filter(row => row.bid != null && row.ask != null).length],
    ['IV', rows.filter(row => row.iv != null).length],
    ['Delta', rows.filter(row => row.delta != null).length],
    ['Gamma', rows.filter(row => row.gamma != null).length],
    ['Theta', rows.filter(row => row.theta != null).length],
    ['Vega', rows.filter(row => row.vega != null).length],
    ['OI', rows.filter(row => row.open_interest != null).length],
    ['Volume', rows.filter(row => row.volume != null).length]
  ] as const
  const captured = Date.parse(snapshot.captured_at)
  const limit = data.quote_age_limit_seconds
  const staleTicks = limit == null ? null : rows.filter(row =>
    row.last_tick_at && Math.abs(captured - Date.parse(row.last_tick_at)) > limit * 1000).length
  const unknownTicks = rows.filter(row => !row.last_tick_at).length
  const delayed = rows.filter(row => row.market_data_type === 3 || row.market_data_type === 4).length
  const frozen = rows.filter(row => row.market_data_type === 2 || row.market_data_type === 4).length
  return <div className="space-y-1 text-xs text-muted">
    <p>
      Captured {utcMinute(snapshot.captured_at)} · run #{snapshot.run_id}
      {data.oi_trading_date && ` · exchange OI session ${data.oi_trading_date}`}
      {data.freshness?.replay && ' · historical selection'}
      {data.freshness?.stale && !data.freshness.replay && <strong className="text-amber"> · latest capture predates the scheduled window</strong>}
    </p>
    <dl className="flex flex-wrap gap-x-4 gap-y-1" aria-label="Fields present in captured contracts">
      {coverage.map(([field, count]) => <div key={field} className="flex gap-1">
        <dt>{field}</dt><dd className={count < rows.length ? 'text-amber' : 'text-foreground'}>{count}/{rows.length}</dd>
      </div>)}
    </dl>
    <p>
      {delayed} delayed · {frozen} frozen · {unknownTicks} without a tick timestamp
      {staleTicks != null && ` · ${staleTicks} with a tick more than ${limit}s from capture end`}.
      {' '}Tick time is recorded per contract. Greeks, IV and OI have no separate tick timestamps.
    </p>
  </div>
}

export function OptionsCaptureHistory({ base, onReplay }: { base: OptionsParams; onReplay: (timestamp: string) => void }) {
  const [open, setOpen] = useState(false)
  const [cursors, setCursors] = useState<string[]>([])
  const query = useOptions('snapshots', open ? {
    ...base, include_incomplete: 'true', limit: 12, cursor: cursors.at(-1)
  } : null)
  const data = query.data
  const older = data && !isUnavailable(data) ? data.next_cursor : null
  const count = (value: number | null | undefined, row: { contracts: number }) =>
    value == null ? '—' : `${fmtCount(value)} / ${fmtCount(row.contracts)}`

  return <details onToggle={event => setOpen(event.currentTarget.open)} className="text-xs text-muted">
    <summary className="cursor-pointer">Stored capture history for this expiry</summary>
    {open && <div className="mt-2 space-y-2">
      {query.error ? <ErrorState message={query.error} /> : query.loading ? <LoadingState compact label="Loading capture history…" />
        : isUnavailable(data) ? <p>{data.detail}</p> : !data?.snapshots.length ? <p>No stored capture records for this selection.</p> : <>
          <p>{fmtCount(data.history.captures)} usable captures across {fmtCount(data.history.sessions)} trading dates
            {data.history.first_session && ` · ${data.history.first_session} to ${data.history.last_session}`}.
            {' '}Each field count is relative to the stored contract records for that expiry and run.</p>
          <div className="overflow-auto">
            <table className="w-full whitespace-nowrap text-left">
              <thead><tr className="border-b border-edge">
                {['Captured (UTC)', 'Trading date', 'Run', 'Status', 'Data', 'OI', 'Volume', 'IV', 'Gamma'].map(item =>
                  <th scope="col" key={item} className="px-2 py-1 font-medium">{item}</th>)}
              </tr></thead>
              <tbody>{data.snapshots.map(row => <tr key={row.run_id} className="border-b border-edge/60">
                <th scope="row" className="px-2 py-1 font-normal">
                  {row.usable ? <button className="text-accent-text hover:underline" onClick={() => onReplay(row.captured_at)}
                    aria-label={`Replay capture from ${utcMinute(row.captured_at)}`}>{utcMinute(row.captured_at)}</button> : utcMinute(row.captured_at)}
                </th>
                <td className="px-2">{row.trading_date}</td>
                <td className="px-2">{row.run_id}</td>
                <td className="px-2" title={row.run.error ?? undefined}>{row.usable ? row.run.status : `${row.run.status} · unusable`}</td>
                {[row.with_data, row.with_oi, row.with_volume, row.with_iv, row.with_gamma].map((value, i) =>
                  <td className="px-2 font-mono" key={i}>{count(value, row)}</td>)}
              </tr>)}</tbody>
            </table>
          </div>
          <div className="flex gap-3">
            {cursors.length > 0 && <button className="text-accent-text hover:underline" onClick={() => setCursors(cursors.slice(0, -1))}>Newer captures</button>}
            {older && <button className="text-accent-text hover:underline" onClick={() => setCursors([...cursors, older])}>Older captures</button>}
          </div>
        </>}
    </div>}
  </details>
}
