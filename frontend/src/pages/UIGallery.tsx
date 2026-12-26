import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { ChangeDot } from '../components/ChangeDot'
import { Chip } from '../components/Chip'
import { ContentPanel } from '../components/ContentPanel'
import { CompactSegmented } from '../components/Controls'
import { NoData } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { button, field, link } from '../components/ResearchControls'
import { Panel } from '../components/ResearchPanel'
import { StatsStrip } from '../components/StatsStrip'
import { useTheme } from '../hooks/useTheme'
import { densities, themes, type Density, type Theme } from '../lib/themePreference'

const themeOptions = (Object.keys(themes) as Theme[]).map(value => ({ value, label: themes[value].name }))
const densityOptions = (Object.keys(densities) as Density[]).map(value => ({ value, label: densities[value] }))
const contracts = [
  { symbol: 'CLF27', market: 'WTI', bid: '71.23', ask: '71.24', change: '+0.82%', tone: 'text-positive' },
  { symbol: 'BZH27', market: 'Brent', bid: '74.58', ask: '74.60', change: '−0.31%', tone: 'text-negative' },
  { symbol: 'NGF27', market: 'Henry Hub', bid: '3.425', ask: '3.427', change: '0.00%', tone: 'text-muted' },
]

export function UIGallery() {
  const appearance = useTheme()
  const [theme, setTheme] = useState(appearance.theme)
  const [density, setDensity] = useState(appearance.density)
  const [market, setMarket] = useState('')
  const [quoteWindow, setQuoteWindow] = useState('Session')
  const dialog = useRef<HTMLDialogElement>(null)
  const rows = contracts.filter(row => !market || market === row.market)

  return <div data-theme={theme} data-density={density} className="space-y-stack">
    <PageHeader eyebrow="Research tools" title="UI gallery" subtitle="Shared research components with synthetic market data."
      actions={<Link to="/charts/gallery" className={link}>Chart gallery</Link>} />
    <ContentPanel title="Preview" actions={
      <Link to="/settings/appearance" className={link}>Appearance settings</Link>
    }>
      <div className="flex flex-wrap items-center gap-stack">
        <CompactSegmented label="Preview theme" options={themeOptions} value={theme} onChange={setTheme} wrap />
        <CompactSegmented<Density> label="Preview density" options={densityOptions} value={density} onChange={setDensity} />
      </div>
    </ContentPanel>
    <StatsStrip columns="grid-cols-2 lg:grid-cols-4" items={[
      { label: 'WTI front month', value: '71.24 USD/bbl', detail: 'NYMEX' },
      { label: 'WTI session move', value: '+0.82%', tone: 'positive' },
      { label: 'Brent session move', value: '−0.31%', tone: 'negative' },
      { label: 'Snapshot', value: '14:30:00 UTC' },
    ]} />
    <Panel title="Futures quotes" aside={<><ChangeDot title="New observation" /> Synthetic snapshot</>} bodyClassName="space-y-stack p-panel">
      <div className="flex flex-wrap items-center gap-stack" role="group" aria-label="Quote controls">
        <label className="flex items-center gap-2 text-label text-muted">
          Market
          <select className={field} value={market} onChange={event => setMarket(event.target.value)}>
            <option value="">All markets</option>
            {contracts.map(row => <option key={row.market}>{row.market}</option>)}
          </select>
        </label>
        <CompactSegmented label="Quote window" value={quoteWindow} options={['Session', 'Settlement']} onChange={setQuoteWindow} />
        <button type="button" className={button} onClick={() => dialog.current?.showModal()}>Quote details</button>
      </div>
      {quoteWindow === 'Settlement' ? <NoData label="Settlement quotes are unavailable in this sample." />
        : <div className="overflow-x-auto">
          <table className="w-full whitespace-nowrap text-left">
            <thead className="border-b border-edge text-muted">
              <tr>
                <th scope="col" className="pr-3">Contract</th>
                <th scope="col" className="pr-3">Market</th>
                <th scope="col" className="px-2 text-right">Bid (USD)</th>
                <th scope="col" className="px-2 text-right">Ask (USD)</th>
                <th scope="col" className="pl-2 text-right">Session change</th>
              </tr>
            </thead>
            <tbody>{rows.map(row => <tr key={row.symbol}>
              <th scope="row" className="pr-3 font-mono font-medium">{row.symbol}</th>
              <td className="pr-3 text-subtle">{row.market}</td>
              <td className="px-2 text-right">{row.bid}</td>
              <td className="px-2 text-right">{row.ask}</td>
              <td className={`pl-2 text-right ${row.tone}`}>{row.change}</td>
            </tr>)}</tbody>
          </table>
        </div>}
    </Panel>
    <ContentPanel title="Signals and data status">
      <div className="flex flex-wrap gap-2">
        <Chip label="Bullish" tone="positive" />
        <Chip label="Bearish" tone="negative" />
        <Chip label="Neutral" />
        <Chip label="Delayed" tone="outline-warning" />
      </div>
    </ContentPanel>
    <dialog ref={dialog} aria-labelledby="gallery-dialog-title"
      className="mx-auto my-auto w-[26rem] max-w-[calc(100%-2rem)] rounded-panel border border-line/60 bg-elevated p-panel text-foreground backdrop:bg-black/50">
      <h2 id="gallery-dialog-title" className="text-section font-semibold">Quote details</h2>
      <p className="mt-1 text-body text-muted">The preview uses fixed bid and ask values. Session changes are percentages.</p>
      <form method="dialog" className="mt-stack flex justify-end">
        <button className={button}>Close</button>
      </form>
    </dialog>
  </div>
}
