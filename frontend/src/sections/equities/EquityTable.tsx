import { compareTableValues } from '../../lib/tableSort.ts'
import { Link } from 'react-router-dom'
import { upcomingLabel } from './earningsData.ts'
import { link } from './MarketCharts.tsx'
import { changeColor, periods, valueText, type MarketRow } from './marketData.ts'

type Cell = string | number | null | undefined
type Column = {
  id: string;
  needsPositioning?: boolean;
  label: string;
  type: 'text' | 'percent' | 'compact' | 'number' | 'level' | 'points' | 'ratio';
  value: (row: MarketRow) => Cell
}

export const columns: Column[] = [
  { id: 'name', label: 'Company / instrument', type: 'text', value: row => row.name },
  { id: 'sector', label: 'Sector', type: 'text', value: row => row.sector },
  { id: 'industry', label: 'Industry', type: 'text', value: row => row.industry },
  { id: 'upcoming_earnings', label: 'Next earnings', type: 'text', value: row => row.upcoming_earnings && upcomingLabel(row.upcoming_earnings) },
  { id: 'date', label: 'Close date', type: 'text', value: row => row.date },
  { id: 'short_shares', needsPositioning: true, label: 'Shares short', type: 'compact', value: row => row.positioning?.short_shares },
  { id: 'days_to_cover', needsPositioning: true, label: 'Days to cover', type: 'number', value: row => row.positioning?.days_to_cover },
  { id: 'short_settlement', needsPositioning: true, label: 'Short settlement', type: 'text', value: row => row.positioning?.short_settlement },
  { id: 'insider_purchases', needsPositioning: true, label: 'Insider P-code value (90D)', type: 'compact', value: row => row.positioning?.insider_purchases },
  { id: 'insider_sales', needsPositioning: true, label: 'Insider S-code value (90D)', type: 'compact', value: row => row.positioning?.insider_sales },
  { id: 'insider_through', needsPositioning: true, label: 'Insider window end', type: 'text', value: row => row.positioning?.insider_through },
  { id: 'price', label: 'Close', type: 'number', value: row => row.price },
  { id: 'volume', label: 'Volume', type: 'compact', value: row => row.volume },
  ...periods.map((period): Column => ({ id: period, label: `${period} return`, type: 'percent', value: row => row.returns?.[period] })),
  { id: 'high_distance', label: 'From 52W high', type: 'percent', value: row => row.high_distance },
  { id: 'low_distance', label: 'From 52W low', type: 'percent', value: row => row.low_distance },
  { id: 'iv_date', label: 'IV session', type: 'text', value: row => row.volatility?.date },
  { id: 'iv', label: 'Implied vol.', type: 'level', value: row => row.volatility?.iv },
  { id: 'iv_percentile', label: 'IV percentile', type: 'level', value: row => row.volatility?.iv_percentile },
  { id: 'iv_rank', label: 'IV rank', type: 'level', value: row => row.volatility?.iv_rank },
  { id: 'iv_high', label: 'IV close high', type: 'level', value: row => row.volatility?.iv_high },
  { id: 'iv_low', label: 'IV close low', type: 'level', value: row => row.volatility?.iv_low },
  { id: 'change_1d', label: 'IV 1D change', type: 'points', value: row => row.volatility?.change_1d },
  { id: 'change_5d', label: 'IV 5D change', type: 'points', value: row => row.volatility?.change_5d },
  { id: 'change_20d', label: 'IV 20D change', type: 'points', value: row => row.volatility?.change_20d },
  { id: 'rv20', label: 'RV 20D', type: 'level', value: row => row.volatility?.rv20 },
  { id: 'rv30', label: 'RV 30D', type: 'level', value: row => row.volatility?.rv30 },
  { id: 'iv_rv', label: 'IV / RV30', type: 'ratio', value: row => row.volatility?.iv_rv },
  { id: 'vrp', label: 'IV − RV30', type: 'points', value: row => row.volatility?.vrp },
  { id: 'iv_observations', label: 'IV observations', type: 'number', value: row => row.volatility?.observations },
  ...([
    ['market_cap', 'Market cap', 'compact'], ['pe', 'P/E', 'number'], ['ps', 'P/S', 'number'],
    ['pb', 'P/B', 'number'], ['ev_ebitda', 'EV/EBITDA', 'number'],
    ['revenue_growth', 'Revenue growth YoY', 'percent'], ['earnings_growth', 'Net income growth YoY', 'percent'],
    ['gross_margin', 'Gross margin', 'percent'], ['operating_margin', 'Operating margin', 'percent'],
    ['net_margin', 'Net margin', 'percent'], ['roe', 'ROE', 'percent'], ['roa', 'ROA', 'percent'],
    ['roic', 'ROIC', 'percent'], ['dividend_yield', 'Dividend yield', 'percent'],
  ] as const).map(([id, label, type]): Column => ({ id, label, type, value: row => row.fundamentals[id] })),
]

export const columnById = new Map(columns.map(column => [column.id, column]))
export type Sort = { id: string; ascending: boolean }

export function sortRows<T extends MarketRow>(rows: T[], sort: Sort) {
  const value = columnById.get(sort.id)?.value ?? ((row: MarketRow) => row.symbol)
  return [...rows].sort((a, b) => {
    return compareTableValues(value(a), value(b), sort.ascending) || a.symbol.localeCompare(b.symbol)
  })
}

export function EquityTable({ rows, visible, sort, onSort, onRemove }: {
  rows: MarketRow[]; visible: string[]; sort?: Sort; onSort?: (column: string) => void; onRemove?: (id: string) => void
}) {
  const selected = columns.filter(column => visible.includes(column.id))
  const header = (id: string, label: string, side: 'left' | 'right') => <th scope="col" key={id}
    aria-sort={sort?.id === id ? sort.ascending ? 'ascending' : 'descending' : undefined}
    className={`px-3 py-2 ${side === 'left' ? 'text-left' : 'text-right'}`}>
    {onSort ? <button className="text-inherit hover:text-accent-text" type="button" onClick={() => onSort(id)}>
      {label}{sort?.id === id ? sort.ascending ? ' ↑' : ' ↓' : ''}
    </button> : label}
  </th>

  return <div className="overflow-x-auto rounded-panel border border-edge bg-panel">
    <table className="w-full whitespace-nowrap text-left text-table tabular-nums">
      <thead className="border-b border-edge text-xs text-muted">
        <tr>{header('symbol', 'Symbol', 'left')}
          {selected.map(column => header(column.id, column.label, column.type === 'text' ? 'left' : 'right'))}
          <th className="px-3 py-2" scope="col">Research</th>
          {onRemove && <th className="px-3 py-2" scope="col">Watchlist</th>}
        </tr>
      </thead>
      <tbody>{rows.map(row => <tr key={row.id} className="border-b border-edge last:border-0">
        <th scope="row" className="px-3 py-2">
          <Link className={`font-mono ${link}`} title={row.name} to={`/equities/instruments/${row.id}`}>{row.symbol}</Link>
        </th>
        {selected.map(column => {
          const value = column.value(row)
          if (column.id === 'upcoming_earnings' && row.upcoming_earnings) return <td className="px-3 py-2 whitespace-nowrap" key={column.id}>
            <Link className={link} to={`/equities/earnings?company=${row.id}`}>{value}</Link>
            <span className="ml-1 text-xs text-muted">{row.upcoming_earnings.status === 'confirmed' ? 'Confirmed' : 'Est.'}</span>
          </td>
          if (column.type === 'text') return <td className="px-3 py-2 text-muted" key={column.id}>{value ?? '—'}</td>
          const number = typeof value === 'number' ? value : null
          return <td className={`px-3 py-2 text-right ${['percent', 'points'].includes(column.type) ? changeColor(number) : 'text-white'}`}
            key={column.id}>{valueText(number, column.type === 'number' ? undefined : column.type)}</td>
        })}
        <td className="px-3 py-2 text-muted">{row.research ?
          <Link className={link} to={`/equities/companies/${row.id}`} aria-label={`Research ${row.symbol}`}>Company</Link> : '—'}</td>
        {onRemove && <td className="px-3 py-2">
          <button type="button" className={link} aria-label={`Remove ${row.symbol}`} onClick={() => onRemove(row.id)}>Remove</button>
        </td>}
      </tr>)}</tbody>
    </table>
  </div>
}
