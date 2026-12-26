import { Link, useParams, useSearchParams } from 'react-router-dom'
import { IbkrCollection } from '../components/IbkrCollection'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { RouteRedirect } from '../components/RouteRedirect'
import { OptionsVolatility } from '../components/OptionsVolatility'
import { OptionsFlowFilters } from '../components/options/OptionsFlowFilters'
import { OptionsFlowProvider, useOptionsFlow } from '../components/options/OptionsFlowContext'
import { OptionsGamma } from '../components/options/OptionsGamma'
import { OptionsIvTermStructure } from '../components/options/OptionsIvTermStructure'
import { OptionsOiVolume } from '../components/options/OptionsOiVolume'
import { OptionsOverview } from '../components/options/OptionsOverview'
import { OptionsPortfolio } from '../components/options/OptionsPortfolio'
import { OptionsSmile } from '../components/options/OptionsSmile'
import { OptionsStrikeDetail } from '../components/options/OptionsStrikeDetail'
import { OptionsTrading } from '../components/options/OptionsTrading'
import { SelectedExpiryVolatility, MarketIvHistory } from '../components/options/OptionsTradingVolatility'
import { OptionsStrikeTable } from '../components/options/OptionsStrikeTable'
import { OptionsSyncStatus } from '../components/options/OptionsSyncStatus'
import { optionsFlowSections, type OptionsFlowSection } from '../lib/optionsFlow'

const SECTIONS: Record<OptionsFlowSection, { title: string; subtitle: string; render: () => React.ReactNode }> = {
  overview: {
    title: 'Options Flow Overview',
    subtitle: 'Positioning snapshot of one CL futures-option expiry: price, ATM IV, open interest, volume and gamma, with the largest strike-level moves.',
    render: () => <><OptionsOverview /><OptionsStrikeTable /></>
  },
  volatility: {
    title: 'Volatility',
    subtitle: 'ATM IV term structure across every weekly and monthly expiry, the IV smile of the selected expiry against earlier snapshots, then the model-free IV term structure across futures contracts.',
    render: () => <div className="space-y-5"><SelectedExpiryVolatility /><OptionsIvTermStructure /><OptionsSmile /><OptionsVolatility embedded /></div>
  },
  trading: {
    title: 'Crude Oil Options Trading',
    subtitle: 'Compare captured quotes by delta and expiry, then evaluate expiration payoff and position Greeks.',
    render: () => <TradingBody />
  },
  'oi-volume': {
    title: 'Open Interest & Volume',
    subtitle: 'Where open interest sits and moves by strike, today’s volume against its trailing average, and the full strike history.',
    render: () => <OptionsOiVolume />
  },
  gamma: {
    title: 'Gamma',
    subtitle: 'Where CL option gamma sits across futures contracts, strikes and time, from open interest and IBKR gamma. Signed figures are scenario proxies: open interest does not identify dealer positioning.',
    render: () => <OptionsGamma />
  },
  portfolio: {
    title: 'Greeks Portfolio',
    subtitle: 'Manually entered CL / MCL futures and options from any broker, with net delta, gamma and theta in CL equivalents and USD per day.',
    render: () => <OptionsPortfolio />
  },
  sync: {
    title: 'Options Data & Sync',
    subtitle: 'Which trading days have stored CL option snapshots, every sync attempt (scheduled, manual, or skipped because TWS was unreachable), and a manual snapshot. Times in Slovenia local time.',
    render: () => <><OptionsSyncStatus /><IbkrCollection now={Date.now()} commodityOnly /></>
  }
}

function TradingBody() {
  const { symbol } = useOptionsFlow()
  return <>
    <OptionsTrading />
    {symbol === 'MCL' && <><SelectedExpiryVolatility /><MarketIvHistory /></>}
  </>
}

function TradingProducts() {
  const { symbol } = useOptionsFlow()
  return <>
    <div className="flex gap-3 text-sm" aria-label="Crude oil product">
      {['CL', 'MCL'].map(product => <Link key={product} to={product === 'MCL' ? '?product=MCL' : '?'}
        aria-current={symbol === product ? 'page' : undefined}
        className={symbol === product ? 'font-semibold text-white' : 'text-accent-text hover:underline'}>{product}</Link>)}
    </div>
    {symbol === 'MCL' && <p className="text-xs text-muted">
      Scheduled crude oil snapshots cover CL. Use the <Link
        className="text-accent-text hover:underline"
        to="/options-flow/portfolio"
      >portfolio</Link> to refresh held MCL contracts live.
    </p>}
  </>
}

function OptionsFlowBody({ section }: { section: OptionsFlowSection }) {
  // The portfolio spans CL and MCL contracts and has its own selectors: no chain catalog or shared filters.
  if (section === 'portfolio' || section === 'sync') return <div className="space-y-4">
    <PageHeader
      eyebrow={`Options Flow · ${optionsFlowSections.find(item => item.slug === section)?.label}`}
      title={SECTIONS[section].title}
      subtitle={SECTIONS[section].subtitle}
    />
    {SECTIONS[section].render()}
  </div>
  return <ChainSectionBody section={section} />
}

function ChainSectionBody({ section }: { section: OptionsFlowSection }) {
  const { catalogLoading, catalogError, unavailable, futures, expiry } = useOptionsFlow()
  const spec = SECTIONS[section]
  // Gamma spans every futures contract and has its own selectors; volatility has its own term structure.
  const needsChain = section !== 'volatility' && section !== 'gamma' && section !== 'trading'
  const sharedFilters = section !== 'gamma'
  let body: React.ReactNode
  if (catalogError) body = <ErrorState message={catalogError} />
  else if (unavailable) body = <section className="rounded-xl border border-edge bg-panel p-5 text-sm">{unavailable}</section>
  else if (catalogLoading) body = <LoadingState label="Loading options catalog…" />
  else if (!expiry) body = needsChain ? <section className="rounded-xl border border-edge bg-panel p-5 text-sm text-muted">No option expiries listed for this future yet.</section> : spec.render()
  else body = spec.render()
  return <div className="space-y-4">
    <PageHeader eyebrow={`Options Flow · ${optionsFlowSections.find(item => item.slug === section)?.label}`} title={spec.title} subtitle={spec.subtitle} />
    {section === 'trading' ? <TradingProducts /> : null}
    {sharedFilters && !unavailable && futures.length ? <OptionsFlowFilters /> : null}
    {body}
    <OptionsStrikeDetail />
  </div>
}

export function OptionsFlowPage() {
  const { section } = useParams()
  const [search] = useSearchParams()
  if (!section || !Object.hasOwn(SECTIONS, section)) return <RouteRedirect to={`/options-flow/${optionsFlowSections[0].slug}`} />
  // One provider across sections (same route element), so filters survive switching tabs.
  const symbol = section === 'trading' && search.get('product') === 'MCL' ? 'MCL' : 'CL'
  return <OptionsFlowProvider key={symbol} symbol={symbol}><OptionsFlowBody section={section as OptionsFlowSection} /></OptionsFlowProvider>
}
