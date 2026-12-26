import { useState } from 'react'
import { ConfiguredChart } from '../../charts/components/ConfiguredChart'
import { CHART_CONFIG_VERSION, type ChartConfig } from '@savytskyi/charts/core/config'
import { getJson } from '../../charts/data/adapters'
import { SegmentedControl } from '../../components/Controls'
import { ErrorState } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { ResearchActions } from '../../components/ResearchActions'
import { useApi } from '../../hooks/useApi'
import { technicalActions } from '../../lib/researchActions.ts'

const names = { NG: 'NYMEX Henry Hub natural gas', HG: 'COMEX copper', GC: 'COMEX gold', SI: 'COMEX silver',
  ZC: 'CBOT corn', ZW: 'CBOT Chicago SRW wheat', ZS: 'CBOT soybeans' }
type Product = keyof typeof names
type View = '1d' | '15m' | 'curve' | 'spread' | 'seasonality'
type Interval = '1d' | '15m'
type Sync = { checkedAt: string | null; status: string | null; error: string | null; deferred: number }
type Coverage = {
  unit: string
  expectedSession: string | null
  daily: Sync
  intraday: Sync
  contracts: Array<{
    con_id: number; contract_id: string; delivery_month: string; expiration_date: string
    bar_interval: Interval; first_bar: string; last_bar: string; bars: number
  }>
}

const views: Array<{ value: View; label: string }> = [
  { value: '1d', label: 'Daily bars' }, { value: '15m', label: '15-minute bars' },
  { value: 'curve', label: 'Forward curve' }, { value: 'spread', label: 'Calendar spreads' },
  { value: 'seasonality', label: 'Seasonality' }
]

export default function FuturesPage({ product }: { product: Product }) {
  const [view, setView] = useState<View>('1d')
  const [chosen, setChosen] = useState('')
  const result = useApi((signal) => getJson<Coverage>(`/api/commodities/futures/${product}/coverage`, signal), [product])
  const isBars = view === '1d' || view === '15m'
  const interval: Interval = view === '15m' ? '15m' : '1d'
  const rows = result.data?.contracts.filter(item => item.bar_interval === interval) ?? []
  const contract = isBars ? rows.find(item => String(item.con_id) === chosen) : undefined
  let newest = contract?.last_bar
  let oldest = contract?.first_bar
  if (!contract) {
    for (const row of rows) {
      if (!newest || row.last_bar > newest) newest = row.last_bar
      if (!oldest || row.first_bar < oldest) oldest = row.first_bar
    }
  }
  const sync = result.data?.[interval === '1d' ? 'daily' : 'intraday']
  const pending = sync?.status !== 'disabled' && result.data?.expectedSession && interval === '1d' && !contract && newest && newest < result.data.expectedSession
  const config: ChartConfig = {
    version: CHART_CONFIG_VERSION,
    id: `${product}-${view}`,
    title: isBars ? contract?.contract_id ?? 'Continuous front contract' : view === 'seasonality' ? 'Continuous front contract seasonality'
      : view === 'curve' ? 'Daily forward curve' : 'Same-session calendar spreads',
    kind: isBars ? 'ohlcv' : view === 'seasonality' ? 'seasonality' : 'curve',
    range: view === 'seasonality' ? 'MAX' : interval === '15m' ? '5D' : '1Y',
    series: [{ dataset: isBars ? `futures:${product}:${interval}${contract ? `:${contract.con_id}` : ''}` : view === 'seasonality' ? `futures:${product}:1d` : `curve:${product}` }],
    ...(isBars ? { brush: true } : view === 'seasonality'
      ? { seasonality: { alignment: 'week', years: 5, aggregate: 'last' } } : { curve: { measure: view === 'spread' ? 'spread' : 'price' } })
  }

  return <div className="space-y-4">
    <PageHeader eyebrow="Commodities · Futures" title={`${names[product]} futures`}
      subtitle="Historical Interactive Brokers TRADES bars for exchange-listed futures." />
    <div className="flex flex-wrap items-end gap-3">
      <SegmentedControl value={view} options={views} onChange={next => {
        setView(next)
        setChosen('')
      }} label="Futures view" />
      {isBars ? <label className="text-xs text-muted">
        Contract
        <select className="ml-2 rounded border border-edge bg-panel p-2 text-sm text-white"
          value={contract?.con_id ?? ''} onChange={event => setChosen(event.target.value)}>
          <option value="">Continuous front contract</option>
          {rows.map(item => <option key={item.con_id} value={item.con_id}>{item.contract_id} · {item.delivery_month}</option>)}
        </select>
      </label> : null}
    </div>
    {result.error ? <ErrorState message={result.error} /> : null}
    <div className="space-y-1 text-xs text-muted">
      {oldest && newest ? <p>{contract ? 'Contract' : 'Stored contract data'} from {oldest} through {newest} · {result.data?.unit}</p> : null}
      {contract ? <p>{contract.bars} bars · Last trade date {contract.expiration_date}</p> : null}
      {result.data && !rows.length ? <p>No {interval === '15m' ? '15-minute' : 'daily'} contract bars have been collected for {product}.</p> : null}
      {pending ? <p className="text-amber">Expected daily session {result.data?.expectedSession} has yet to be collected.</p> : null}
      {sync?.checkedAt ? <p>Last collector check {sync.checkedAt}</p> : null}
      {sync?.status ? <p>Collection status · {sync.status.replaceAll(
        '_',
        ' '
      )}{sync.deferred ? ` · ${sync.deferred} deferred` : ''}{sync.error ? ` · ${sync.error}` : ''}</p> : null}
    </div>
    <ConfiguredChart key={config.series[0].dataset + view} config={config} height={390} />
    {isBars && !contract ? <ResearchActions context={{ chart: 'futures', instrument: `futures:${product}`, timeframe: interval }}
      actions={technicalActions(`futures:${product}`, interval)} /> : null}
  </div>
}
