import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { IndexBreadth, majorBreadthIndices } from './IndexBreadth.tsx'
import { providers } from './data.ts'
import { link, MarketHistory, panel, ReturnHeatmap } from './MarketCharts.tsx'
import { changeColor, loadMarket, periods, valueText } from './marketData.ts'

export default function MarketOverview() {
  const { data, error, loading } = useApi(loadMarket)
  const symbols = useMemo(() => Object.keys(data?.indices ?? {}).filter(symbol => symbol !== 'VIX'), [data])
  const bySymbol = useMemo(() => new Map(data?.instruments.map(row => [row.symbol, row])), [data])
  const byId = useMemo(() => new Map(data?.instruments.map(row => [row.id, row])), [data])
  const breadth = data?.breadth
  const hasPrices = data?.instruments.some(row => row.price != null)
  const benchmarks = useMemo(() => data?.benchmarks?.filter(symbol => symbol !== 'VIX' && !data.indices[symbol] && !data.sectors[symbol]) ?? [], [data])

  return <>
    <PageHeader eyebrow="Equities" title="Market overview" subtitle="Major U.S. indices, sector ETFs and activity across the dashboard’s collected stocks."
      actions={<nav className="flex flex-wrap gap-4 text-sm" aria-label="Equities tools">
        <Link className={link} to="/equities/sectors">Sectors</Link>
        <Link className={link} to="/equities/screener">Screener</Link>
        <Link className={link} to="/equities/watchlists">Watchlists</Link>
        <Link className={link} to="/equities/instruments">Instruments</Link>
        <Link className={link} to="/equities/companies">Company research</Link>
        <Link className={link} to="/equities/collection">Collection settings</Link>
      </nav>} />
    {loading && <LoadingState compact label="Loading market data…" />}
    {error && <p className="text-sm text-negative" role="alert">{error}</p>}
    {data && !hasPrices && <div className={panel}>
      <h2 className="font-semibold text-white">No equity prices collected yet</h2>
      <p className="mt-1 text-sm text-muted">
        Review <Link className={link} to="/equities/collection">equity collection settings</Link> to download history.
        IBKR history requires TWS or Gateway and the relevant market-data permissions.
        Optional FMP history uses <code>FMP_API_KEY</code>.
      </p>
    </div>}
    {data && hasPrices && breadth && <div className="grid gap-4">
      {data.generated_at && <p className="text-xs text-muted">Snapshot {new Date(data.generated_at).toLocaleString()}</p>}
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        {Object.entries(data.indices).map(([symbol, name]) => {
          const row = bySymbol.get(symbol)
          const daily = row?.returns?.['1D']
          return <div key={symbol} className={panel}>
            <h2 className="text-sm font-semibold text-white">{row ? <Link className={link} to={`/equities/instruments/${row.id}`}>{name}</Link> : name}</h2>
            <div className="mt-2 flex flex-wrap items-baseline gap-2 font-mono">
              <strong className="text-xl text-white">{valueText(row?.price)}</strong>
              <span className={`text-sm ${changeColor(daily)}`}>{valueText(daily, 'percent')}</span>
            </div>
            <p className="mt-1 text-xs text-muted">{row?.date ? `${row.date} · ${providers[row.provider!]}` : 'Daily close pending'}</p>
          </div>
        })}
      </div>
      <section className={panel}>
        <h2 className="mb-2 font-semibold text-white">Major index returns</h2>
        <p className="mb-3 text-xs text-muted">Changes in index levels through each index’s latest archived session.</p>
        <div className="overflow-x-auto">
          <table className="w-full whitespace-nowrap text-left text-sm">
            <thead className="border-b border-edge text-xs text-muted"><tr><th scope="col" className="py-2 pr-4">Index</th>
              {periods.map(period => <th scope="col" className="px-3 py-2 text-right" key={period}>{period}</th>)}</tr></thead>
            <tbody>{Object.entries(data.indices).map(([symbol, name]) => <tr key={symbol} className="border-b border-edge last:border-0">
              <th scope="row" className="py-2 pr-4 font-medium text-white">{name}</th>
              {periods.map(period => {
                const value = bySymbol.get(symbol)?.returns?.[period]
                return <td className={`px-3 py-2 text-right font-mono ${changeColor(value)}`} key={period}>{valueText(value, 'percent')}</td>
              })}
            </tr>)}</tbody>
          </table>
        </div>
      </section>
      <div className="grid gap-4 xl:grid-cols-2">
        <MarketHistory title="Index performance" note="Index levels rebased to the first comparable session in view."
          history={data.history} symbols={symbols} />
        <MarketHistory title="VIX performance" note="Percentage change in the Cboe Volatility Index level."
          history={data.history} symbols={vix} />
      </div>
      <IndexBreadth choices={{
        ...Object.fromEntries(majorBreadthIndices.map(symbol => [symbol, data.indices[symbol]])),
        ...data.sectors,
      }} />
      {benchmarks.length > 0 && <section className={panel}>
        <h2 className="mb-2 font-semibold text-white">Cross-market benchmarks</h2>
        <p className="mb-2 text-xs text-muted">Latest archived closes. XOP uses its distribution-adjusted series.</p>
        <ul className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
          {benchmarks.map(symbol => {
            const row = bySymbol.get(symbol)
            return <li key={symbol} className="text-sm">
              {row && <Link className={link} to={`/equities/instruments/${row.id}`}>{symbol}</Link>}
              <span className="ml-2 font-mono">{valueText(row?.price)}</span>
              <span className="block text-xs text-muted">{row?.date ?? 'Daily close pending'}</span>
            </li>
          })}
        </ul>
      </section>}
      <section className={panel}>
        <h2 className="font-semibold text-white">Collected stock breadth</h2>
        <p className="mt-1 text-xs text-muted">{breadth.date ?? 'Session pending'} · {breadth.priced} of {breadth.stocks} catalog stocks have a close.
          {' '}{breadth.comparable} have a comparable prior close. {breadth.range_coverage} have sufficient 52-week history.</p>
        {breadth.expected && breadth.date !== breadth.expected && <p className="mt-1 text-xs text-muted">
          Stock closes for the latest completed session ({breadth.expected}) are pending.
        </p>}
        <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
          {([
            ['Advancing', breadth.advancing, 'text-positive'], ['Declining', breadth.declining, 'text-negative'],
            ['Unchanged', breadth.unchanged, 'text-white'], ['New 52-week highs', breadth.new_highs, 'text-white'],
            ['New 52-week lows', breadth.new_lows, 'text-white'],
          ] as const).map(([label, count, color]) => <div key={label}>
            <dt className="text-xs text-muted">{label}</dt><dd className={`mt-1 font-mono text-lg ${color}`}>{valueText(count)}</dd>
          </div>)}
        </dl>
      </section>
      <div className="grid gap-4 lg:grid-cols-3">
        {moverGroups.map(([key, title]) => <section key={key} className={panel}>
          <h2 className="font-semibold text-white">{title}</h2>
          <p className="mt-1 text-xs text-muted">{key === 'active' ?
            `${breadth.volume_coverage} collected stocks with ${breadth.volume_provider ? providers[breadth.volume_provider] + ' ' : ''}volume` :
            `${breadth.comparable} collected stocks with comparable closes`}</p>
          <ul className="mt-2 divide-y divide-edge">
            {data.movers[key].map(id => {
              const row = byId.get(id)
              if (!row) return null
              return <li className="flex items-center justify-between gap-2 py-2 text-sm" key={id}>
                <Link className={link} to={`/equities/instruments/${id}`} title={row.name}>{row.symbol}</Link>
                <span className={`font-mono ${key === 'active' ? 'text-white' : changeColor(row.returns?.['1D'])}`}>
                  {key === 'active' ? valueText(row.volume, 'compact') : valueText(row.returns?.['1D'], 'percent')}
                </span>
              </li>
            })}
          </ul>
          {!data.movers[key].length && <p className="mt-2 text-sm text-muted">No observations for this session.</p>}
        </section>)}
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        <ReturnHeatmap title="Index performance heatmap" rows={bySymbol} labels={data.indices} />
        <ReturnHeatmap title="Sector ETF performance heatmap" rows={bySymbol} labels={data.sectors} />
      </div>
    </div>}
  </>
}

const vix = ['VIX']
const moverGroups = [['gainers', 'Collected stock gainers'], ['losers', 'Collected stock losers'], ['active', 'Most active collected stocks']] as const
