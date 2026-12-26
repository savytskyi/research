import type { BlockRow } from '../../../shared/types/supplyDemand'
import { formatMbd, formatShare } from '../../lib/supplyDemand'
import { signed } from './presentation'

export function BlocksTable({ rows, caption }: { rows: BlockRow[]; caption: string }) {
  const period = rows.find(row => row.period)?.period
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[520px] text-left text-[11px] [&_td]:whitespace-nowrap">
        <caption className="pb-1 text-left text-[10px] uppercase tracking-wider text-muted">{caption}</caption>
        <thead className="text-muted">
          <tr>
            {[
              '',
              period ?? 'Latest',
              'Δ m/m',
              'Share of world m/m',
              'Δ y/y',
              'Share of world y/y'
            ].map(h => <th
              key={h}
              className="px-2 py-1 font-semibold"
            >
              {h}
            </th>)}
          </tr>
        </thead>
        <tbody>{rows.map(r => (
          <tr key={r.id} className="border-t border-edge/50 text-subtle" title={r.note ?? undefined}>
            <td className="px-2 py-1 font-semibold text-foreground">{r.label}</td>
            <td className="px-2 py-1">{formatMbd(r.value)}</td>
            <td className="px-2 py-1">{signed(r.mom)}</td><td className="px-2 py-1 text-muted">{formatShare(r.mom_share)}</td>
            <td className="px-2 py-1">{signed(r.yoy)}</td><td className="px-2 py-1 text-muted">{formatShare(r.yoy_share)}</td>
          </tr>))}</tbody>
      </table>
    </div>
  )
}
