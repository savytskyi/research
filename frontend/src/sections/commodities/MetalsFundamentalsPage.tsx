import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { getJson } from '../../charts/data/adapters'
import { PageHeader } from '../../components/PageHeader'
import { TimeSeriesChart } from '../../components/TimeSeriesChart'
import { useApi } from '../../hooks/useApi'
import { formatValue } from '../../../shared/lib/format'
import type { TimePoint } from '../../../shared/types/data'

const names = { copper: 'Copper', gold: 'Gold', silver: 'Silver' }
export type Metal = keyof typeof names
type Point = {
  source: string; metric: string; period: string; value: number; published: string | null
  retrieved_at: string; url: string; note: string; edition: number
}
type Response = { points: Point[]; revisions: Point[] }
const sourceNames: Record<string, string> = {
  usgs_ds140: 'USGS Historical Statistics', usgs_myb: 'USGS Minerals Yearbook',
  usgs_mcs: 'USGS Mineral Commodity Summaries', treasury_gold: 'U.S. Treasury Fiscal Data',
  comtrade_metals: 'UN Comtrade',
}

const datasets = {
  mine: ['World mine production', '', ['mine']],
  refined: ['World refined copper production', '', ['refined']],
  consumption: ['U.S. consumption', '', ['us_consumption']],
  recycling: ['U.S. recycling', '', ['us_recycling']],
  stocks: ['U.S. refined copper stocks', 'Year-end holdings at producers, consumers and metal exchanges.', ['us_stocks']],
  comex: ['COMEX silver stocks', 'Year-end stocks in USGS annual summaries.', ['comex_stocks']],
  reserves: ['U.S. Treasury gold reserves', 'Treasury-owned gold held in U.S. Mint and Federal Reserve custody.', ['us_reserves']],
  concentrates: [
    'China copper ore and concentrate trade',
    'HS 260300. Net shipment weight includes the ore and concentrate matrix.',
    [
      'concentrates_imports',
      'concentrates_exports'
    ]
  ],
  cathodes: ['China refined copper cathode trade', 'HS 740311. Net weight of cathodes and sections of cathodes.', ['cathodes_imports', 'cathodes_exports']],
  unwrought: ['China unwrought gold trade', 'HS 710812. Nonmonetary unwrought gold, by net weight.', ['unwrought_imports', 'unwrought_exports']],
  silver: ['China silver trade', 'HS 7106. Unwrought, semi-manufactured or powdered silver, by net weight.', ['silver_imports', 'silver_exports']],
} as const

type Dataset = keyof typeof datasets
const metalDatasets: Record<Metal, Dataset[]> = {
  copper: ['mine', 'refined', 'consumption', 'stocks', 'recycling', 'concentrates', 'cathodes'],
  gold: ['mine', 'consumption', 'recycling', 'reserves', 'unwrought'],
  silver: ['mine', 'consumption', 'recycling', 'comex', 'silver'],
}
const metalScope: Record<Metal, Record<string, string>> = {
  copper: { consumption: 'Reported refined copper consumption.', recycling: 'Copper recovered from old (post-consumer) scrap.' },
  gold: { consumption: 'Reported consumption.', recycling: 'Secondary production from new and old scrap.' },
  silver: { consumption: 'Apparent consumption across end uses.', recycling: 'Secondary production from new and old scrap.' },
}
const colors = ['#67e8f9', '#fbbf24']
const seriesName = (metric: string, title: string) => metric.endsWith('_imports') ? 'Imports' : metric.endsWith('_exports') ? 'Exports' : title

export default function MetalsFundamentalsPage({ metal }: { metal: Metal }) {
  const name = names[metal]
  const [dataset, setDataset] = useState<Dataset>('mine')
  const [details, setDetails] = useState(false)
  const [selectedPeriod, setSelectedPeriod] = useState('')
  const endpoint = `/api/commodities/${metal}/fundamentals`
  const result = useApi((signal) => getJson<Response>(endpoint, signal), [endpoint])
  const [title, description, metrics] = datasets[dataset]
  const keys: readonly string[] = metrics
  const matching = (result.data?.points ?? []).filter(point => keys.includes(point.metric))
  const monthly = dataset === 'reserves'
  const unit = monthly ? 'fine troy oz' : 'metric tonnes'
  const frequency = monthly ? 'Monthly' : 'Annual'
  const periods = [...new Set(matching.map(point => point.period))].sort()
  const first = periods[0]
  const latest = periods.at(-1)
  const pointLabel = (period: string) => monthly ? period.slice(0, 7) : period.slice(0, 4)
  const chartData = new Map<string, TimePoint>()
  for (const point of matching) {
    const date = pointLabel(point.period)
    chartData.set(date, { ...chartData.get(date), date, [point.metric]: point.value })
  }
  // An absent calendar year gets a visible gap rather than a line between two observations.
  if (!monthly && first && latest) {
    for (let year = Number(pointLabel(first)); year <= Number(pointLabel(latest)); year += 1) {
      const date = String(year)
      if (!chartData.has(date)) chartData.set(date, { date })
    }
  }
  const sources = [...new Map(matching.map(point => [point.source, point.url])).entries()]
  const lastPoints = matching.filter(point => point.period === latest)
  const period = periods.includes(selectedPeriod) ? selectedPeriod : latest
  const sourceIds = metal === 'gold' ? ['usgs_metals', 'comtrade_metals', 'treasury_gold'] : ['usgs_metals', 'comtrade_metals']
  return <div className="space-y-4">
    <PageHeader eyebrow={`Commodities · ${name}`} title={`${name} fundamentals`}
      subtitle="Select an observation period to inspect its publication and revision history." sources={sourceIds} />
    <label className="text-sm text-muted">
      Dataset
      <select className="ml-2 rounded border border-edge bg-panel p-2 text-sm text-white" value={dataset}
        onChange={event => {
          setDataset(event.target.value as Dataset)
          setSelectedPeriod('')
          setDetails(false)
        }}>
        {metalDatasets[metal].map(id => <option key={id} value={id}>{datasets[id][0]}</option>)}
      </select>
    </label>
    <ChartFrame title={title} subtitle={`${frequency} · ${unit}${first && latest ? ` · ${pointLabel(first)} to ${pointLabel(latest)}` : ''}`}
      status={result.loading ? 'loading' : result.error ? 'error' : 'ready'} error={result.error ?? undefined}
      empty={!periods.length} emptyLabel="History will appear after the first successful source sync.">
      <TimeSeriesChart data={[...chartData.values()].sort((a, b) => a.date.localeCompare(b.date))}
        series={keys.map((key, index) => ({ key, name: seriesName(key, title), color: colors[index] }))}
        unit={unit} height={355} xLabelMode="category" showBrush={periods.length > 35} lineType="linear" />
      {lastPoints.map(point => <p key={point.metric} className="px-3 text-xs text-muted">
        {pointLabel(point.period)} · {seriesName(point.metric, title)} · {formatValue(point.value, unit)}
        {point.published ? ` · source release ${point.published}` : ` · retrieved ${point.retrieved_at.slice(0, 10)}`}
        {point.note ? ` · ${point.note}` : ''}
      </p>)}
    </ChartFrame>
    {description || metalScope[metal][dataset] ? <p className="text-xs text-muted">{description || metalScope[metal][dataset]}</p> : null}
    {sources.length ? <div className="flex flex-wrap gap-3 text-xs">
      {sources.map(([source, url]) => <a className="text-accent-text underline" key={source} href={url}>{sourceNames[source]}</a>)}
    </div> : null}
    {period ? <details open={details} onToggle={event => setDetails(event.currentTarget.open)}>
      <summary className="cursor-pointer text-sm text-muted">Observations and revisions</summary>
      {details ? <div className="mt-2 space-y-2">
        <label className="text-sm text-muted">Observation period
          <select className="ml-2 rounded border border-edge bg-panel p-2 text-white" value={period}
            onChange={event => setSelectedPeriod(event.target.value)}>
            {[...periods].reverse().map(value => <option key={value} value={value}>{pointLabel(value)}</option>)}
          </select>
        </label>
        {keys.map(metric => <Revisions key={metric} endpoint={endpoint} metric={metric} period={period}
          title={seriesName(metric, title)} unit={unit} />)}
      </div> : null}
    </details> : null}
    {metal !== 'copper' && <nav aria-label="Related metals research" className="flex flex-wrap gap-x-4 gap-y-2 text-sm text-accent-text">
      <Link to={`/commodities/${metal}/bank-participation`}>CFTC Bank Participation Report</Link>
      <Link to={`/commodities/${metal}/drivers`}>Macro drivers and gold-to-silver ratio</Link>
      <a href="https://www.cmegroup.com/solutions/clearing/operations-and-deliveries/nymex-delivery-notices.html">
        CME daily depository stocks and delivery notices
      </a>
      {metal === 'gold'
        ? <a href="https://www.gold.org/goldhub/data/gold-reserves-by-country">World Gold Council official reserves and reported purchases</a>
        : <a href="https://silverinstitute.org/all-world-silver-surveys-2025/">World Silver Survey industrial demand</a>}
    </nav>}
  </div>
}

function Revisions({ endpoint, metric, period, title, unit }: {
  endpoint: string; metric: string; period: string; title: string; unit: string
}) {
  const result = useApi((signal) => getJson<Response>(`${endpoint}?${new URLSearchParams({ metric, period })}`, signal),
    [endpoint, metric, period])
  if (result.loading || result.error) return <p className="text-xs text-muted">{result.error || 'Loading observations…'}</p>
  return <div className="overflow-auto">
    <table className="w-full text-left text-xs">
      <caption className="text-left text-muted">{title}</caption>
      <thead><tr>{['Value', 'Publisher', 'Source release', 'Retrieved', 'Note'].map(name =>
        <th key={name} scope="col" className="p-2 text-muted">{name}</th>)}</tr></thead>
      <tbody>{result.data?.revisions.map(point =>
        <tr key={`${point.source}-${point.edition}-${point.retrieved_at}`} className="border-t border-edge">
          <td className="p-2">{formatValue(point.value, unit)}</td>
          <td className="p-2">{sourceNames[point.source]}{point.edition ? ` · ${point.edition} edition` : ''}</td>
          <td className="p-2">{point.published ?? '—'}</td>
          <td className="p-2">{point.retrieved_at.slice(0, 10)}</td><td className="p-2">{point.note || '—'}</td>
        </tr>)}</tbody>
    </table>
  </div>
}
