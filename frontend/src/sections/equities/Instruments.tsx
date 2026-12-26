import { useState } from 'react'
import { Link } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { kinds, searchInstruments } from './data.ts'

const control = 'rounded-md border border-edge bg-panel px-3 py-2 text-sm text-white'

export default function Instruments({ research = false }: { research?: boolean }) {
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const [kind, setKind] = useState('')
  const [page, setPage] = useState(1)
  const { data, error, loading } = useApi(signal => searchInstruments(query, kind, page, research, signal), [query, kind, page, research])
  const pages = data ? Math.ceil(data.total / data.page_size) : 0

  return <>
    <PageHeader
      eyebrow="Equities"
      title={research ? 'Company research' : 'Instruments'}
      subtitle={research ? 'Search companies with financial statements, valuation and filings.' : 'Search by symbol, company name, exchange or provider identifier.'}
      actions={<Link className="text-sm text-accent-text hover:underline" to={research ? '/equities/instruments' : '/equities/companies'}>
        {research ? 'Browse market prices' : 'Company research'}
      </Link>}
    />
    <form className="mb-4 flex flex-wrap items-end gap-3" onSubmit={event => {
      event.preventDefault()
      setQuery(text.trim())
      setPage(1)
    }}>
      <label className="grid grow gap-1 text-xs text-muted">
        {research ? 'Company' : 'Instrument'}
        <input className={control} type="search" value={text} maxLength={200} placeholder="AAPL, Apple or XNAS"
          onChange={event => setText(event.target.value)} />
      </label>
      {!research && <label className="grid gap-1 text-xs text-muted">
        Type
        <select className={control} value={kind} onChange={event => {
          setKind(event.target.value)
          setPage(1)
        }}>
          <option value="">All types</option>
          {Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      </label>}
      <button className="rounded-md border border-accent/40 bg-accent/10 px-4 py-2 text-sm font-semibold text-accent-text" type="submit">Search</button>
    </form>
    {data && pages > 1 && <nav aria-label="Instrument catalog pages" className="mb-3 flex items-center gap-3 text-xs text-muted">
      <button type="button" className={control} disabled={page === 1 || loading} onClick={() => setPage(page - 1)}>Previous</button>
      <span aria-live="polite">Page {page} of {pages} · {data.total} instruments</span>
      <button type="button" className={control} disabled={page >= pages || loading} onClick={() => setPage(page + 1)}>Next</button>
    </nav>}
    {loading ? <LoadingState compact label="Loading instruments…" /> : error ?
      <p className="text-sm text-negative" role="alert">{error}</p> : data?.instruments.length ?
        <div className="overflow-x-auto rounded-xl border border-edge bg-panel">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-edge text-xs text-muted">
              <tr>{['Symbol', 'Name', 'Type', 'Venue', 'Currency', ...(!research ? ['Research'] : [])].map(label =>
                <th scope="col" key={label} className="px-4 py-3 font-medium">{label}</th>)}</tr>
            </thead>
            <tbody>{data.instruments.map(item => <tr key={item.id} className="border-b border-edge last:border-b-0">
              <th scope="row" className="px-4 py-3"><Link className="font-mono font-semibold text-accent-text hover:underline"
                to={research ? `/equities/companies/${item.id}` : `/equities/instruments/${item.id}`}>{item.symbol}</Link></th>
              <td className="px-4 py-3 text-white">{item.name}</td>
              <td className="px-4 py-3 text-muted">{kinds[item.kind]}</td>
              <td className="px-4 py-3 font-mono text-muted">{item.venue}</td>
              <td className="px-4 py-3 font-mono text-muted">{item.currency}</td>
              {!research && <td className="px-4 py-3">{item.research && <Link className="text-accent-text hover:underline"
                to={`/equities/companies/${item.id}`} aria-label={`Research ${item.symbol}`}>Research</Link>}</td>}
            </tr>)}</tbody>
          </table>
        </div> : <p
          className="rounded-xl border border-edge bg-panel p-4 text-sm text-muted"
          role="status"
        >No {research ? 'companies' : 'instruments'} match this search.</p>}
  </>
}
