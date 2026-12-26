import { postJson } from '../../lib/http.ts'
import { CryptoError } from './CryptoError'
import { useDeferredValue, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { field } from '../../components/ResearchControls'
import {
  ASSETS, EXCHANGES, instrumentLink, shownTicker, type Catalog, type Exchange, type Listing, type LiveTick, type Selection,
} from './marketData'
import { useCryptoPoll } from './useCryptoPoll'

export const inputStyle = field
const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 8 })
const percent = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2, signDisplay: 'exceptZero' })
export const amount = (value?: number | null) => value == null ? '—' : number.format(value)
export const pct = (value?: number | null) => value == null ? '—' : `${percent.format(value)}%`
const PAGE_SIZE = 35

export function settingsFor(item: Listing, saved?: Catalog['selection']): Selection {
  const flags = saved?.[item.id]
  return { collect: flags?.collect ?? item.defaultCollect, backfill: flags?.backfill ?? item.defaultCollect }
}

export function CollectionSettings({ item, saved }: { item: Listing; saved?: Catalog['selection'] }) {
  const [change, setChange] = useState<Selection>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string>()
  const current = change ?? settingsFor(item, saved)

  async function save(next: Selection) {
    setBusy(true)
    setError(undefined)
    try {
      await postJson('/api/crypto/selection', { id: item.id, ...next }, { signal: AbortSignal.timeout(8000) })
      setChange(next)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Collection settings could not be saved')
    } finally {
      setBusy(false)
    }
  }
  return <fieldset className="flex flex-wrap gap-4 text-sm" disabled={busy || !item.active}>
    <legend className="mb-1 text-xs text-muted">Collection settings shared by this terminal</legend>
    <label className="flex items-center gap-2"><input type="checkbox" checked={current.collect}
      onChange={event => void save({ ...current, collect: event.target.checked })} />Collect live data</label>
    <label className="flex items-center gap-2"><input type="checkbox" checked={current.backfill}
      onChange={event => void save({ ...current, backfill: event.target.checked })} />Backfill history</label>
    {busy && <span role="status">Saving…</span>}
    {error && <span className="text-red-300" role="alert">{error}</span>}
  </fieldset>
}

export default function MarketOverview() {
  const { data: catalog, error } = useCryptoPoll<Catalog>('catalog', 30_000)
  const { data: live } = useCryptoPoll<Record<string, LiveTick>>('live', 3000)
  const [query, setQuery] = useState('')
  const [exchange, setExchange] = useState<Exchange | ''>('')
  const [type, setType] = useState('')
  const [tracked, setTracked] = useState(false)
  const [page, setPage] = useState(0)
  const search = useDeferredValue(query.trim().toLowerCase())
  const filtered = useMemo(() => {
    const words = search.split(/\s+/)
    return (catalog?.listings ?? []).filter(item =>
      (!exchange || item.exchange === exchange) && (!type || item.market === type) &&
      (!tracked || settingsFor(item, catalog?.selection).collect) &&
      words.every(word => `${item.base}/${item.quote} ${item.symbol} ${item.exchange} ${item.market} ${String(item.specs?.dex ?? '')}`
        .toLowerCase().includes(word)))
      .sort((a, b) => Number(b.active) - Number(a.active) ||
        Number(settingsFor(b, catalog?.selection).collect) - Number(settingsFor(a, catalog?.selection).collect) ||
        Number(ASSETS.some(asset => asset === b.base)) - Number(ASSETS.some(asset => asset === a.base)) ||
        a.base.localeCompare(b.base) || a.id.localeCompare(b.id))
  }, [catalog, exchange, type, tracked, search])
  const activePage = Math.min(page, Math.max(0, Math.ceil(filtered.length / PAGE_SIZE) - 1))
  const visible = filtered.slice(activePage * PAGE_SIZE, (activePage + 1) * PAGE_SIZE)
  const now = Date.now()
  return <div className="space-y-4">
    <PageHeader
      eyebrow="Crypto"
      title="Market overview"
      subtitle="Explore spot and perpetual listings from Binance, Kraken and Hyperliquid."
      actions={<div className="flex flex-wrap gap-2">
        <Link
          className={inputStyle}
          to="/crypto/flow"
        >Order flow</Link>
        <Link
          className={inputStyle}
          to="/crypto/derivatives"
        >Derivatives research</Link>
        <Link
          className={inputStyle}
          to="/crypto/options"
        >Options</Link>
        <Link
          className={inputStyle}
          to="/crypto/research/network"
        >On-chain analytics</Link>
        <Link
          className={inputStyle}
          to="/crypto/research/stablecoins"
        >Stablecoins</Link>
        <Link
          className={inputStyle}
          to="/crypto/research/defi"
        >DeFi</Link>
        <Link
          className={inputStyle}
          to="/crypto/research/assets"
        >Fundamentals</Link>
      </div>}
    />
    <nav aria-label="Core crypto markets" className="flex flex-wrap gap-2">
      {ASSETS.map(asset => <Link className={inputStyle} key={asset} to={`/crypto/${asset.toLowerCase()}/overview`}>{asset} markets</Link>)}
    </nav>
    <div className="flex flex-wrap items-center gap-3">
      <input type="search" className={`${inputStyle} min-w-56 flex-1`} aria-label="Search instruments" placeholder="Search by asset, pair or symbol"
        value={query} onChange={event => {
          setQuery(event.target.value)
          setPage(0)
        }} />
      <select className={inputStyle} aria-label="Exchange" value={exchange}
        onChange={event => {
          setExchange(event.target.value as Exchange | '')
          setPage(0)
        }}>
        <option value="">All exchanges</option>
        {Object.entries(EXCHANGES).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>
      <select className={inputStyle} aria-label="Market type" value={type} onChange={event => {
        setType(event.target.value)
        setPage(0)
      }}>
        <option value="">All markets</option><option value="spot">Spot</option><option value="perp">Perpetual</option>
      </select>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={tracked}
        onChange={event => {
          setTracked(event.target.checked)
          setPage(0)
        }} />Collected only</label>
    </div>
    {!catalog && (error ? <CryptoError message={error} /> : <LoadingState label="Loading crypto instruments…" />)}
    {catalog && <div className="overflow-x-auto rounded-xl border border-edge bg-panel">
      <table className="w-full whitespace-nowrap text-left text-sm">
        <thead className="text-muted"><tr>
          {['Instrument', 'Exchange', 'Market', 'Latest price', 'Quote age', '24h return', '24h volume', 'Funding', 'Open interest'].map((label, index) =>
            <th scope="col" className={`px-3 ${index >= 3 && index !== 4 ? 'text-right' : ''}`} key={label}>{label}</th>)}
        </tr></thead>
        <tbody>
          {visible.map(item => {
            const tick = live?.[item.id]
            const ticker = shownTicker(item, now, tick)
            const openInterest = ticker.openInterest ?? tick?.restInterest
            return <tr key={item.id} className="border-t border-edge">
              <td className="px-3 py-2">
                <Link to={instrumentLink(item.id)} className="font-semibold text-accent-text hover:underline">{item.base}/{item.quote}</Link>
                <span className="ml-2 font-mono text-label text-muted">{item.symbol}</span>
              </td>
              <td className="px-3 py-2">{EXCHANGES[item.exchange]}</td>
              <td className="px-3 py-2">{item.market === 'spot' ? 'Spot' : 'Perpetual'}
                {!item.active && <span className="ml-2 text-xs text-muted">{item.status}</span>}
              </td>
              <td className="px-3 text-right tabular-nums" title={ticker.markPrice
                ? 'Exchange mark price' : 'Last trade price'}>{amount(ticker.price)}</td>
              <td className={`px-3 text-label ${ticker.age === 'Live' ? 'text-positive' : 'text-muted'}`}>{ticker.age}</td>
              <td className="px-3 text-right tabular-nums">{pct(ticker.return24h)}</td>
              <td className="px-3 text-right tabular-nums">{amount(ticker.volume24h)}{ticker.volume24h != null && ` ${item.volumeUnit}`}</td>
              <td className="px-3 text-right tabular-nums">{ticker.funding == null ? '—' : pct(ticker.funding * 100)}</td>
              <td className="px-3 text-right tabular-nums">{amount(openInterest)}{openInterest != null && ` ${item.oiUnit}`}</td>
            </tr>
          })}
          {!visible.length && <tr><td className="px-3 py-4 text-muted" colSpan={9}>
            {catalog.listings.length ? 'No instruments match these filters.' : catalog.enabled !== false
              ? 'Waiting for exchange discovery.'
              : 'Live crypto collection is disabled. Set SR_CRYPTO_LIVE=1 and restart the web service to discover markets.'}
          </td></tr>}
        </tbody>
      </table>
    </div>}
    {filtered.length > 0 && <div className="flex items-center gap-3 text-sm text-muted">
      <span>{activePage * PAGE_SIZE + 1}–{Math.min((activePage + 1) * PAGE_SIZE, filtered.length)} of {filtered.length}</span>
      <button type="button" className={inputStyle} disabled={activePage === 0} onClick={() => setPage(activePage - 1)}>Previous</button>
      <button type="button" className={inputStyle} disabled={(activePage + 1) * PAGE_SIZE >= filtered.length}
        onClick={() => setPage(activePage + 1)}>Next</button>
    </div>}
  </div>
}
