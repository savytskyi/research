import type { SteoPageData } from '../types/steo'
import { TimeSeriesChart } from './TimeSeriesChart'
import { VOLATILITY_CATEGORIES } from '../lib/optionsVolatility'
import { DataFreshness } from './DataFreshness'
import { fixed } from '../lib/numbers'


export function SteoMarket({ data }: { data: SteoPageData }) {
  const market = data.market?.wti_market
  const probabilities = data.market?.wti_probabilities
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-3">
    <h2 className="font-semibold">WTI market uncertainty and STEO versus futures</h2>
    <DataFreshness sources={['steo', 'pricing']} />
    <p className="text-xs text-muted">Options-implied probabilities describe futures-market uncertainty. STEO forecasts monthly average spot prices; futures
      contracts price delivery in a particular month. Their difference provides market context, rather than a forecast
      error or independent forecaster consensus.</p>
    {market ? <>
      <p className="text-xs text-muted">Source release {market.vintage} · market data through {market.market_data_as_of} · <a
        className="text-accent-text"
        href={market.source}
      >EIA source workbook ↗</a></p>
      <TimeSeriesChart
        data={market.points.map(p => ({
          date: `${p.period}-01`,
          forecast: p.forecast ?? null,
          futures: p.futures
        }))}
        unit="USD/bbl"
        lineType="linear"
        height={280}
        series={[
          {
            key: 'forecast',
            name: 'STEO spot-price forecast',
            color: '#4cc9f0',
            dashed: true
          },
          {
            key: 'futures',
            name: 'NYMEX futures settlement average',
            color: '#f5b942'
          }
        ]}
      />
      <div className="max-h-52 overflow-auto">
        <table className="w-full text-xs text-left">
          <thead>
            <tr>
              <th>Month</th>
              <th>STEO (USD/bbl)</th>
              <th>Futures (USD/bbl)</th>
              <th>STEO minus futures</th>
            </tr>
          </thead>
          <tbody>
            {market.points.map(p => <tr key={p.period}>
              <td>
                {p.period}
              </td>
              <td>
                {fixed(p.forecast)}
              </td>
              <td>
                {fixed(p.futures)}
              </td>
              <td>
                {fixed(p.gap)}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted">{market.interval_status}</p>
    </> : <p className="text-xs text-muted">No dated WTI futures comparison captured for this release.</p>}
    {probabilities ? <>
      <p className="text-xs text-muted"><span className="font-semibold text-subtle">
        {VOLATILITY_CATEGORIES.forecast_uncertainty}
      </span> · not comparable with our CL options IV (Options Flow → Volatility) · published options-implied probabilities · source release {probabilities.vintage} · market data through {probabilities.market_data_as_of} · <a
        className="text-accent-text"
        href={probabilities.source}
      >EIA source workbook ↗</a></p>
      <div className="max-h-64 overflow-auto">
        <table className="w-full text-xs text-left">
          <thead>
            <tr>
              <th>Contract month</th>
              <th>Price threshold (USD/bbl)</th>
              <th>Published probability</th>
              <th>Implied volatility</th>
            </tr>
          </thead>
          <tbody>
            {probabilities.points.flatMap(p => (p.probabilities || []).map(q => <tr key={`${p.period}-${q.comparison}-${q.threshold}`}>
              <td>
                {p.period}
              </td>
              <td>{q.comparison} {fixed(q.threshold)}</td>
              <td>{fixed(q.probability * 100)}%</td>
              <td>
                {p.implied_volatility == null ? 'Unavailable / unreliable' : `${fixed(p.implied_volatility * 100)}%`}
              </td>
            </tr>))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted">Missing probabilities and unreliable volatility values remain unavailable. These are published market measures, not
        confidence intervals around the STEO spot-price forecast. <a
        href={probabilities.methodology}
        className="text-accent-text"
      >EIA methodology ↗</a></p>
    </> : <p className="text-xs text-muted">No dated options-implied probabilities captured for {data.vintage}.{data.market_availability?.wti_probabilities ? ` Latest captured source release: ${data.market_availability?.wti_probabilities.latest_source_vintage}, using market data through ${data.market_availability?.wti_probabilities.market_data_as_of}. The endpoint can be older than its listing date.` : ''}</p>}
  </section>
}
