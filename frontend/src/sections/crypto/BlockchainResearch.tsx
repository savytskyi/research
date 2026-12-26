import { CryptoError } from './CryptoError'
import { useMemo } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { DataFreshness } from '../../components/DataFreshness'
import { LoadingState } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { useApi } from '../../hooks/useApi'
import { ResearchChart } from './ResearchChart'
import { getCrypto, type Point } from './marketData'
import { compactFormat } from '../../lib/numbers'

export type ResearchSection = 'network' | 'stablecoins' | 'defi' | 'assets'
type Entity = { id: string; label: string; kind: string; description: string }
type Metric = { id: string; label: string; unit: string; source: string }
type Fundamental = Omit<Metric, 'id'> & { metric: string; day: string; value: number }
type ResearchData = {
  entity: string
  metric: string
  metrics: Metric[]
  options: Entity[]
  assets?: Entity[]
  series: Array<Entity & { points: Point[] }>
  rankKind: string
  rankKinds: string[]
  rankings: Array<{ id: string; label: string; description: string; day: string; value: number }>
  chains: Array<[string, string, number]>
  fundamentals?: { entity: Entity; values: Fundamental[] }
  relatedNetwork?: { id: string; metrics: Record<string, string> }
}

const TITLES: Record<ResearchSection, string> = {
  network: 'On-chain analytics',
  stablecoins: 'Stablecoin intelligence',
  defi: 'DeFi research',
  assets: 'Asset fundamentals',
}
const DESCRIPTIONS: Record<ResearchSection, string> = {
  network: 'Published activity, monetary and valuation metrics for Bitcoin, Ethereum, Litecoin and Dogecoin.',
  stablecoins: 'Circulating supply, market capitalization and peg deviations for USD-pegged stablecoins.',
  defi: 'Compare chains, protocols and pools by locked value, trading volume, fees, revenue and yield.',
  assets: 'Network and token valuations, supply and sector classifications.',
}
const SOURCES = ['crypto_research']
const RESEARCH_URL = '/crypto/research'
const SELECT = 'rounded-md border border-edge bg-panel px-2 py-1 text-sm text-foreground'
const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 8 })
const signed = new Intl.NumberFormat(undefined, { maximumFractionDigits: 3, signDisplay: 'exceptZero' })
const DAY = 86_400_000
const PERIODS = [['90d', '90 days'], ['1y', '1 year'], ['3y', '3 years'], ['all', 'All history']] as const
const FUNDAMENTALS = ['market_cap', 'fdv', 'circulating', 'total', 'maximum', 'supply_change', 'inflation', 'fees', 'revenue']
const COVERAGE: Record<ResearchSection, string> = {
  network: 'Ethereum active stake and rolling transfer volume begin at first collection. Exchange series cover Coin Metrics’ tracked wallets and may be revised. Implied realized capitalization uses market cap divided by MVRV. Bitcoin NVT uses Blockchain.com’s change-adjusted transaction estimate. Supply growth compares observations 365 days apart.',
  stablecoins: 'Supply and market capitalization use DefiLlama’s circulating totals. Net changes include the effects of issuance and redemptions. Gross issuance and redemption events are unavailable in this feed. Historical peg coverage varies by token.',
  defi: 'Protocol rankings for fees, revenue, spot DEX volume and DEX volume share use trailing 30-day snapshots when available. Protocol TVL divided by chain TVL is a relative-size comparison and individual values can overlap. Perpetual volume covers the listed dYdX markets. Yield history covers selected pools.',
  assets: 'CoinGecko supplies valuation, classifications and daily supply snapshots. Market cap history can extend back one year; other CoinGecko series begin at first collection. Historical native supply is available in On-chain analytics. Unlock schedules are unavailable from the collected sources.',
}

function format(value: number, unit: string) {
  if (unit === 'USD') return Math.abs(value) < 10 ? `$${number.format(value)}` : `$${compactFormat.format(value)}`
  if (unit === 'bp' || unit === '%') return `${signed.format(value)} ${unit}`
  return `${Math.abs(value) >= 1_000_000 ? compactFormat.format(value) : number.format(value)} ${unit}`
}

async function loadResearch(section: ResearchSection, selection: URLSearchParams, signal: AbortSignal): Promise<ResearchData> {
  const params = new URLSearchParams(selection)
  params.set('section', section)
  return getCrypto(`research?${params}`, AbortSignal.any([signal, AbortSignal.timeout(35_000)]))
}

function Fundamentals({ card }: { card: NonNullable<ResearchData['fundamentals']> }) {
  const { entity, values } = card
  const byMetric = new Map(values.map(value => [value.metric, value]))
  return <section className="space-y-3 rounded-xl border border-edge bg-panel p-4">
    <div>
      <h2 className="font-semibold">{entity.label} fundamentals</h2>
      {entity.description ? <p className="mt-1 text-sm text-muted">{entity.description}</p> : null}
    </div>
    <dl className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
      {FUNDAMENTALS.map(metric => {
        const observation = byMetric.get(metric)
        if (!observation) return null
        return <div key={metric}>
          <dt className="text-xs text-muted">{observation.label}</dt>
          <dd className="font-mono">{format(observation.value, observation.unit === 'tokens' ? entity.id.toUpperCase() : observation.unit)}</dd>
          <dd className="text-xs text-muted">{observation.source} · {observation.day}</dd>
        </div>
      })}
    </dl>
    {values.length === 0 ? <p className="text-sm text-muted">No fundamentals have been collected for this asset.</p> : null}
  </section>
}

function Ranking({ data, metric, select }: { data: ResearchData; metric: Metric; select: (id: string) => void }) {
  const seriesIds = new Set(data.options.map(entity => entity.id))
  const trailing = data.rankKind === 'Protocol' && ['fees', 'revenue', 'dex', 'dex_share'].includes(metric.id)
  return <section className="overflow-x-auto rounded-xl border border-edge bg-panel">
    <table className="w-full whitespace-nowrap text-left text-sm">
      <caption className="px-3 py-3 text-left font-semibold">{data.rankKind} rankings</caption>
      <thead className="text-muted"><tr>
        <th scope="col" className="px-3 py-2">{data.rankKind}</th>
        <th scope="col" className="px-3 py-2">Category</th>
        <th scope="col" className="px-3 py-2 text-right">{trailing ? 'Trailing 30 days' : metric.label}</th>
        <th scope="col" className="px-3 py-2">As of</th>
      </tr></thead>
      <tbody>{data.rankings.map(row => <tr key={row.id} className="border-t border-edge">
        <th scope="row" className="px-3 py-2 font-medium">
          {seriesIds.has(row.id)
            ? <button className="text-accent-text hover:underline" type="button" onClick={() => select(row.id)}>{row.label}</button>
            : row.label}
        </th>
        <td className="px-3 py-2 text-muted">{row.description || '—'}</td>
        <td className="px-3 py-2 text-right font-mono">{format(row.value, metric.unit)}</td>
        <td className="px-3 py-2 text-muted">{row.day}</td>
      </tr>)}</tbody>
    </table>
  </section>
}

function ChainSupply({ rows }: { rows: ResearchData['chains'] }) {
  return <section className="overflow-x-auto rounded-xl border border-edge bg-panel">
    <table className="w-full whitespace-nowrap text-left text-sm">
      <caption className="px-3 py-3 text-left font-semibold">Stablecoin supply by blockchain · {rows[0][1]}</caption>
      <thead className="text-muted"><tr><th scope="col" className="px-3 py-2">Blockchain</th>
        <th scope="col" className="px-3 py-2 text-right">Circulating tokens</th></tr></thead>
      <tbody>{rows.map(([chain, , value]) => <tr key={chain} className="border-t border-edge">
        <th scope="row" className="px-3 py-2 font-medium">{chain}</th>
        <td className="px-3 py-2 text-right font-mono">{compactFormat.format(value)}</td>
      </tr>)}</tbody>
    </table>
  </section>
}

export default function BlockchainResearch({ section }: { section: ResearchSection }) {
  const [query, setQuery] = useSearchParams()
  const params = query.toString()
  const { data, loading, error } = useApi(signal => loadResearch(section, new URLSearchParams(params), signal), [section, params])
  function set(key: string, value: string) {
    setQuery(previous => {
      const next = new URLSearchParams(previous)
      if (value) next.set(key, value)
      else next.delete(key)
      if (key === 'metric') {
        next.delete('compare')
        next.delete('kind')
      }
      if (key === 'entity' && next.get('compare') === value) next.delete('compare')
      return next
    }, { replace: true })
  }
  const metric = data?.metrics.find(item => item.id === data.metric)
  const lines = useMemo(() => (data?.series ?? []).map((item, index) => ({
    id: item.id, label: item.label, unit: metric?.unit === 'native' ? item.id.toUpperCase() : metric?.unit ?? '',
    points: item.points, color: index ? '#f5b942' : '#59d5bc', step: DAY,
  })), [data?.series, metric?.unit])
  const compareOptions = data?.options.filter(item => item.id !== data.entity) ?? []
  const currentCompare = query.get('compare') ?? ''
  const networkMetric = data?.relatedNetwork?.metrics[data.metric]
  const assets = data?.assets?.slice().sort((a, b) => a.label.localeCompare(b.label)) ?? []

  return <div className="space-y-4">
    <PageHeader eyebrow="Crypto · Research" title={TITLES[section]} subtitle={DESCRIPTIONS[section]} />
    <nav aria-label="Crypto research" className="flex flex-wrap gap-2">
      {Object.entries(TITLES).map(([id, title]) => <Link key={id}
        aria-current={id === section ? 'page' : undefined}
        className={`${SELECT} ${id === section ? 'text-accent-text' : ''}`}
        to={`${RESEARCH_URL}/${id}`}>{title}</Link>)}
    </nav>
    <DataFreshness sources={SOURCES} />
    {data?.fundamentals ? <Fundamentals card={data.fundamentals} /> : null}
    {data?.metrics.length ? <div className="flex flex-wrap gap-3">
      <label className="flex items-center gap-2 text-sm text-muted">Metric
        <select className={SELECT} value={data.metric} onChange={event => set('metric', event.target.value)}>
          {data.metrics.map(item => <option value={item.id} key={item.id}>{item.label}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-2 text-sm text-muted">{section === 'assets' ? 'Asset' : 'Series'}
        <select className={SELECT} value={data.entity} onChange={event => set('entity', event.target.value)}>
          {(section === 'assets' ? assets : data.options).map(item =>
            <option value={item.id} key={item.id}>{item.label}</option>)}
        </select>
      </label>
      {compareOptions.length && metric?.unit !== 'native' ? <label className="flex items-center gap-2 text-sm text-muted">Compare
        <select className={SELECT} value={compareOptions.some(item => item.id === currentCompare) ? currentCompare : ''}
          onChange={event => set('compare', event.target.value)}>
          <option value="">None</option>
          {compareOptions.map(item => <option value={item.id} key={item.id}>{item.label}</option>)}
        </select>
      </label> : null}
      <label className="flex items-center gap-2 text-sm text-muted">Range
        <select className={SELECT} value={query.get('period') ?? '1y'} onChange={event => set('period', event.target.value)}>
          {PERIODS.map(([id, label]) => <option value={id} key={id}>{label}</option>)}
        </select>
      </label>
    </div> : null}
    {loading ? <LoadingState label="Loading crypto research…" /> : error ? <CryptoError message={error} />
      : metric ? <>
        {lines.some(line => line.points.length) ? <dl className="flex flex-wrap gap-6 rounded-xl border border-edge bg-panel p-4">
          {lines.map(line => {
            const latest = line.points.at(-1)
            return latest ? <div key={line.id}>
              <dt className="text-sm text-muted">{line.label} · {new Date(latest[0]).toISOString().slice(0, 10)}</dt>
              <dd className="font-mono text-lg">{format(latest[1], line.unit)}</dd>
            </div> : null
          })}
        </dl> : null}
        <ResearchChart title={metric.label} note={metric.source} lines={lines} />
        {networkMetric ? <Link className="text-sm text-accent-text hover:underline"
          to={`${RESEARCH_URL}/network?entity=${data?.relatedNetwork?.id}&metric=${networkMetric}`}>
          View Coin Metrics network history
        </Link> : null}
      </> : <p className="rounded-xl border border-edge bg-panel p-4 text-sm text-muted">No observations have been collected.</p>}
    {(data?.rankKinds.length ?? 0) > 1 ? <label className="flex items-center gap-2 text-sm text-muted">Rank
      <select className={SELECT} value={data?.rankKind} onChange={event => set('kind', event.target.value)}>
        {data?.rankKinds.map(kind => <option value={kind} key={kind}>{kind}</option>)}
      </select>
    </label> : null}
    {!loading && data?.rankings.length && metric ? <Ranking data={data} metric={metric} select={id => set('entity', id)} /> : null}
    {!loading && data?.chains.length ? <ChainSupply rows={data.chains} /> : null}
    <p className="max-w-4xl text-sm text-muted">{COVERAGE[section]}</p>
  </div>
}
