import { useState } from 'react'
import { Link } from 'react-router-dom'
import { SegmentedControl } from '../../components/Controls'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { CommodityExpiryOverview } from '../../components/options/CommodityExpiryOverview'
import { OptionsFlowProvider, useOptionsFlow } from '../../components/options/OptionsFlowContext'
import { OptionsFlowFilters } from '../../components/options/OptionsFlowFilters'
import { OptionsOiVolume } from '../../components/options/OptionsOiVolume'
import { OptionsOverview } from '../../components/options/OptionsOverview'
import { OptionsSmile } from '../../components/options/OptionsSmile'
import { OptionsStrikeDetail } from '../../components/options/OptionsStrikeDetail'
import { OptionsTrading } from '../../components/options/OptionsTrading'
import { MarketIvHistory, SelectedExpiryVolatility } from '../../components/options/OptionsTradingVolatility'
import { isTradingProduct } from '../../lib/optionsTrading'
import { OptionsStrikeTable } from '../../components/options/OptionsStrikeTable'

type View = 'chain' | 'positioning' | 'volatility' | 'trading'

function CommodityOptions({ name }: { name: string }) {
  const { symbol, catalogLoading, catalogError, unavailable, expiry, futures } = useOptionsFlow()
  const [view, setView] = useState<View>('chain')
  const trading = isTradingProduct(symbol)
  const hasData = futures.some(future => future.expiries_with_data > 0)

  return <div className="space-y-4">
    <PageHeader eyebrow={`Commodities · ${symbol}`} title={`${name} Options`}
      subtitle="IBKR futures options snapshots. Open interest and volume describe positioning and activity. Trade direction requires trade-level data."
      actions={<Link className="text-sm text-accent-text hover:underline" to="/data-sources#commodity-options">Collection status</Link>} />
    {catalogError ? <ErrorState message={catalogError} />
      : catalogLoading ? <LoadingState label="Loading options catalog…" />
      : unavailable || !hasData ? <p className="rounded-xl border border-edge bg-panel p-5 text-sm text-muted">
        {unavailable || 'No usable options snapshots have been collected for this market yet.'}
      </p> : <>
        <SegmentedControl label="Options view" value={view} onChange={setView} options={[
          { value: 'chain', label: 'Chain' }, { value: 'positioning', label: 'Positioning & Volume' }, { value: 'volatility', label: 'Volatility' },
          ...(trading ? [{ value: 'trading' as const, label: 'Trading' }] : [])
        ]} />
        <OptionsFlowFilters />
        {view === 'chain' && (expiry ? <OptionsStrikeTable /> :
          <p className="text-sm text-muted">No usable snapshot for the selected future and expiry.</p>)}
        {view === 'positioning' ? <>
          <CommodityExpiryOverview view={view} />
          {expiry ? <><OptionsOverview /><OptionsOiVolume /></> : null}
        </> : null}
        {view === 'trading' && <OptionsTrading />}
        {view === 'volatility' ? <>
          {trading && <><SelectedExpiryVolatility /><MarketIvHistory /></>}
          <CommodityExpiryOverview view={view} />
          {expiry ? <OptionsSmile /> : null}
        </> : null}
        <OptionsStrikeDetail />
      </>}
  </div>
}

export default function CommodityOptionsPage({ name, symbol }: { name: string; symbol: string }) {
  return <OptionsFlowProvider key={symbol} symbol={symbol}><CommodityOptions name={name} /></OptionsFlowProvider>
}
