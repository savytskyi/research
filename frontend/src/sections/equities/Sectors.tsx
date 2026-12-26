import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { EquityTable } from './EquityTable.tsx'
import { field, link, MarketHistory, panel, ReturnHeatmap } from './MarketCharts.tsx'
import { changeColor, loadMarket, periods, valueText, type MarketRow } from './marketData.ts'

const valuations = [['pe', 'P/E'], ['ps', 'P/S'], ['pb', 'P/B'], ['ev_ebitda', 'EV/EBITDA']] as const

function median(rows: MarketRow[], key: string) {
  const values = rows.flatMap(row => {
    const value = row.fundamentals[key]
    return typeof value === 'number' ? [value] : []
  }).sort((a, b) => a - b)
  const midpoint = Math.floor(values.length / 2)
  const value = values.length ? (values[midpoint] + values[Math.floor((values.length - 1) / 2)]) / 2 : null
  return { value, count: values.length }
}

export default function Sectors() {
  const { data, error, loading } = useApi(loadMarket)
  const [selected, setSelected] = useState('')
  const [industry, setIndustry] = useState('')
  const symbols = useMemo(() => selected ? [selected] : Object.keys(data?.sectors ?? {}), [data, selected])
  const priceSymbols = useMemo(() => ['SPY', ...symbols], [symbols])
  const bySymbol = useMemo(() => new Map(data?.instruments.map(row => [row.symbol, row])), [data])
  const companies = useMemo(() => data?.instruments.filter(row => row.kind === 'stock') ?? [], [data])
  const sector = selected ? data?.sectors[selected] ?? '' : ''
  const sectorCompanies = companies.filter(row => !sector || row.sector === sector)
  const industries = [...new Set(sectorCompanies.flatMap(row => row.industry ?? []))].sort()
  const listing = sectorCompanies.filter(row => !industry || row.industry === industry)
  const query = new URLSearchParams()
  if (sector) query.set('sector', sector)
  if (industry) query.set('industry', industry)

  return <>
    <PageHeader eyebrow="Equities" title="Sectors & industries"
      subtitle="Follow the 11 Select Sector SPDR ETFs against SPY and compare SEC fundamentals across covered companies." />
    {loading && <LoadingState compact label="Loading sectors…" />}
    {error && <p className="text-sm text-negative" role="alert">{error}</p>}
    {data && <div className="grid gap-4">
      <section className={panel}>
        <h2 className="font-semibold text-white">Sector ETF returns</h2>
        <p className="mt-1 text-xs text-muted">Price changes through the listed close date. Relative history uses shared ETF and SPY sessions.</p>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full whitespace-nowrap text-left text-sm">
            <thead className="border-b border-edge text-xs text-muted"><tr>
              <th className="py-2 pr-3" scope="col">Sector ETF</th><th className="px-3 py-2" scope="col">Close date</th>
              {periods.map(period => <th className="px-3 py-2 text-right" key={period} scope="col">{period}</th>)}
            </tr></thead>
            <tbody>{Object.entries({ SPY: 'S&P 500 benchmark', ...data.sectors }).map(([symbol, name]) => {
              const row = bySymbol.get(symbol)
              return <tr key={symbol} className="border-b border-edge last:border-0">
                <th scope="row" className="py-2 pr-3 font-medium text-white">{row ?
                  <Link className={link} to={`/equities/instruments/${row.id}`}>{symbol}</Link> : symbol} <span className="text-muted">{name}</span></th>
                <td className="px-3 py-2 font-mono text-muted">{row?.date ?? '—'}</td>
                {periods.map(period => {
                  const value = row?.returns?.[period]
                  return <td className={`px-3 py-2 text-right font-mono ${changeColor(value)}`} key={period}>{valueText(value, 'percent')}</td>
                })}
              </tr>
            })}</tbody>
          </table>
        </div>
      </section>
      <label className="flex flex-wrap items-center gap-2 text-sm text-muted">Sector for charts and company listings
        <select className={field} value={selected} onChange={event => {
          setSelected(event.target.value)
          setIndustry('')
        }}>
          <option value="">All sectors</option>{Object.entries(data.sectors).map(([symbol, name]) => <option key={symbol} value={symbol}>{name}</option>)}
        </select>
      </label>
      <div className="grid gap-4 xl:grid-cols-2">
        <MarketHistory title="Historical sector prices" note="Cumulative price change with SPY as a benchmark."
          history={data.history} symbols={priceSymbols} />
        <MarketHistory title="Relative performance vs SPY" note="Cumulative change in each ETF-to-SPY closing price ratio."
          history={data.history} symbols={symbols} mode="relative" />
      </div>
      <MarketHistory title="Sector rotation vs SPY" note="Rolling change in each ETF-to-SPY price ratio over 20 shared trading sessions."
        history={data.history} symbols={symbols} mode="rotation" />
      <ReturnHeatmap title="Sector ETF performance heatmap" rows={bySymbol} labels={data.sectors} />
      <section className={panel}>
        <h2 className="font-semibold text-white">Sector valuations</h2>
        <p className="mt-1 text-xs text-muted">Median multiples from covered companies. Each cell reports the number of usable values.</p>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full whitespace-nowrap text-left text-sm">
            <thead className="border-b border-edge text-xs text-muted"><tr><th className="py-2 pr-3" scope="col">Sector</th>
              {valuations.map(([key, label]) => <th className="px-3 py-2 text-right" key={key} scope="col">{label}</th>)}</tr></thead>
            <tbody>{Object.values(data.sectors).map(name => {
              const rows = companies.filter(row => row.sector === name)
              return <tr key={name} className="border-b border-edge last:border-0">
                <th scope="row" className="py-2 pr-3 font-medium text-white">{name} <span className="text-muted">({rows.length})</span></th>
                {valuations.map(([key]) => {
                  const { value, count } = median(rows, key)
                  return <td className="px-3 py-2 text-right font-mono text-muted" key={key}>{valueText(value)}{count ? ` (${count})` : ''}</td>
                })}
              </tr>
            })}</tbody>
          </table>
        </div>
      </section>
      <section>
        <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="font-semibold text-white">{sector || 'Sector'} companies</h2>
            <p className="mt-1 text-xs text-muted">Showing up to 20 of {listing.length} listings.</p>
          </div>
          <label className="grid gap-1 text-xs text-muted">Industry (SEC SIC)
            <select className={field} value={industry} onChange={event => setIndustry(event.target.value)}>
              <option value="">All industries</option>{industries.map(name => <option key={name}>{name}</option>)}
            </select>
          </label>
          <Link className={`text-sm ${link}`} to={`/equities/screener?${query}`}>Open full list in screener</Link>
        </div>
        <EquityTable rows={listing.slice(0, 20)} visible={['name', 'sector', 'industry', 'date', 'price', '1D', 'pe']} />
      </section>
    </div>}
  </>
}
