import { useState, type ReactNode } from 'react'

const link = 'text-accent-text hover:underline'

export function StudyTable({ headers, rows, paginate = false }: { headers: string[]; rows: ReactNode[][]; paginate?: boolean }) {
  const [page, setPage] = useState(0)
  const size = 25
  const shown = paginate ? rows.slice(page * size, (page + 1) * size) : rows
  if (!rows.length) return <p className="text-sm text-muted">No observations in this selection.</p>
  return <div className="space-y-2 overflow-x-auto">
    <table className="w-full whitespace-nowrap text-right text-xs">
      <thead className="text-muted"><tr>{headers.map(h => <th className="px-3 py-2 font-medium first:text-left" key={h}>{h}</th>)}</tr></thead>
      <tbody>{shown.map((row, i) => <tr key={i} className="border-t border-edge/60">
        {row.map((cell, j) => <td className="px-3 py-2 font-mono first:text-left" key={j}>{cell}</td>)}
      </tr>)}</tbody>
    </table>
    {paginate && rows.length > size ? <div className="flex items-center justify-end gap-3 text-xs text-muted">
      <button type="button" className={link} disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
      {page * size + 1}–{Math.min((page + 1) * size, rows.length)} of {rows.length}
      <button type="button" className={link} disabled={(page + 1) * size >= rows.length} onClick={() => setPage(page + 1)}>Next</button>
    </div> : null}
  </div>
}
