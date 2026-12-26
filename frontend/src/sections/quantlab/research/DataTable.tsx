import type { ReactNode } from 'react'
import { rowAction } from '../../../lib/rowAction'

export type Column = { label: ReactNode; title?: string; text?: boolean }

export function DataTable({ label, columns, rows, onRow, selected }: {
  label: string; columns: Column[]; rows: { key: string; cells: ReactNode[] }[]; onRow?: (key: string) => void; selected?: string
}) {
  return <div className="overflow-x-auto" role="region" aria-label={label} tabIndex={0}>
    <table className="w-full whitespace-nowrap text-xs">
      <thead className="text-muted"><tr className="border-b border-edge">
        {columns.map((column, i) => <th key={i} scope="col" title={column.title} className={`px-2 py-1.5 font-medium ${column.text ? 'text-left' : 'text-right'}`}>{column.label}</th>)}
      </tr></thead>
      <tbody>{rows.map(row => <tr key={row.key} aria-selected={onRow ? row.key === selected : undefined} {...(onRow && rowAction(() => onRow(row.key)))}
        className={`border-b border-edge/50 ${onRow ? 'cursor-pointer hover:bg-hover' : ''} ${row.key === selected ? 'bg-accent/10' : ''}`}>
        {row.cells.map((cell, i) => <td key={i} className={`px-2 py-1.5 ${columns[i]?.text ? 'text-left' : 'text-right font-mono'}`}>{cell}</td>)}
      </tr>)}</tbody>
    </table>
  </div>
}
