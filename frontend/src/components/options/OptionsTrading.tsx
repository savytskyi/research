import { useState } from 'react'
import { RowsChart, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { ErrorState, LoadingState } from '../LoadingState'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { fmtCount, fmtGreek, fmtIv, fmtQuote, isoDay, utcMinute } from '../../lib/optionsFlow'
import { expirationStrategy, QUOTE_FEED, quoteMid } from '../../lib/optionsTrading'
import type { OptionsChainResponse, OptionsScanRow } from '../../../shared/types/optionsAnalytics'
import { useOptionsFlow } from './OptionsFlowContext'
import { Panel } from './OptionsShared'

const field = 'rounded border border-edge bg-ink px-2 py-1 text-foreground'
const cell = 'whitespace-nowrap px-2 py-2'
const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 2 })
const feed = (type: number | null | undefined) => QUOTE_FEED[type ?? 0] ?? 'Feed unknown'
const oldCapture = (time: string) => Date.now() - Date.parse(time) > 30 * 60_000
const quoteLabel = (time: string, type: number | null | undefined) =>
  `${utcMinute(time)} · ${feed(type)}${oldCapture(time) ? ' · aged capture' : ''}`

const defaults = { right: 'P', delta_target: 25, delta_band: 5, min_dte: 7, max_dte: 60 }
const scanFields = [
  ['delta_target', 'Target |delta| × 100', 1, 100], ['delta_band', 'Tolerance', 1, 100],
  ['min_dte', 'Min DTE', 0, 365], ['max_dte', 'Max DTE', 0, 365]
] as const

export function OptionsTrading() {
  const { symbol, priceUnit, filters, base } = useOptionsFlow()
  const [criteria, setCriteria] = useState(defaults)
  const [selection, setSelection] = useState<{ row: OptionsScanRow; asOf: string | null } | null>(null)
  const picked = selection?.asOf === filters.asOf ? selection.row : null
  const screen = useOptions('option-scan', { symbol, as_of: filters.asOf, ...criteria })
  const results = screen.data && !isUnavailable(screen.data) ? screen.data : null
  const chain = useOptions('chain', picked ? {
    symbol, future: picked.future, expiry: picked.expiry, class: picked.trading_class, as_of: picked.captured_at
  } : base)
  const chainData = chain.data && !isUnavailable(chain.data) ? chain.data : null

  return <>
    <Panel
      title="Find Options by Delta"
      subtitle="Up to three matching strikes per expiry in the latest completed capture. Delta measures price sensitivity. It does not give the probability of profit."
    >
      <form className="flex flex-wrap items-end gap-3 text-xs" onSubmit={event => {
        event.preventDefault()
        const form = new FormData(event.currentTarget)
        setCriteria({
          right: String(form.get('right')), delta_target: Number(form.get('delta_target')),
          delta_band: Number(form.get('delta_band')), min_dte: Number(form.get('min_dte')), max_dte: Number(form.get('max_dte'))
        })
      }}>
        <label className="grid gap-1">Right<select className={field} name="right" defaultValue="P">
          <option value="P">Puts</option><option value="C">Calls</option>
        </select></label>
        {scanFields.map(([key, label, min, max]) => <label key={key} className="grid gap-1">{label}
          <input className={`${field} w-24`} type="number" name={key} defaultValue={defaults[key]} min={min} max={max} required />
        </label>)}
        <button className={`${field} text-accent-text hover:bg-panel`} type="submit">Find options</button>
      </form>
      {screen.error ? <ErrorState message={screen.error} /> : screen.loading ? <LoadingState label="Finding options…" />
        : !results?.contracts.length ? <p className="text-sm text-muted">{results?.status === 'ok'
          ? 'No captured strikes match this delta and expiry range.'
          : 'No completed quote snapshots are available for this product and date.'}</p> : <>
          <p className="text-xs text-muted">DTE in calendar days from {results.anchor}. Premiums in {priceUnit}. Quote timestamps shown in UTC.
            {filters.asOf ? ' Historical replay.' : ''}</p>
          <div className="max-h-[420px] overflow-auto">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-panel text-muted"><tr>
                {['Expiry · Future · Class', 'DTE', 'Strike', 'Delta', 'Bid', 'Ask', 'Mid', 'IV', 'OI', 'Volume', 'Quote'].map(label =>
                  <th key={label} scope="col" className={cell}>{label}</th>)}
              </tr></thead>
              <tbody>{results.contracts.map(row => <tr key={`${row.expiry_id}:${row.strike}`} className="border-t border-edge">
                <td className={cell}><button type="button" className="text-accent-text hover:underline" onClick={() => setSelection({ row, asOf: filters.asOf })}>
                  {isoDay(row.expiry)} · {row.future} · {row.trading_class}
                </button></td>
                {[row.dte, fmtQuote(row.strike), fmtGreek(row.delta, 3), fmtQuote(row.bid), fmtQuote(row.ask), fmtQuote(quoteMid(row)),
                  fmtIv(row.iv), fmtCount(row.open_interest), fmtCount(row.volume), quoteLabel(row.quote_at, row.market_data_type)].map((value, i) =>
                  <td key={i} className={`${cell} font-mono`}>{value}</td>)}
              </tr>)}</tbody>
            </table>
          </div>
        </>}
    </Panel>
    {chain.error ? <ErrorState message={chain.error} /> : chain.loading ? <LoadingState label="Loading strategy quotes…" />
      : chainData?.contracts.length ? <StrategyCalculator
        key={`${chainData.expiry.expiry_id}:${chainData.snapshots.current.snapshot?.run_id}:${picked?.right}:${picked?.strike}`}
        chain={chainData} picked={picked} priceUnit={priceUnit} replay={Boolean(filters.asOf)}
        clear={picked ? () => setSelection(null) : undefined} />
      : <Panel title="Expiration Payoff"><p className="text-sm text-muted">Choose an expiry with captured quotes to evaluate a strategy.</p></Panel>}
  </>
}

const strategies = {
  shortPut: 'Short put',
  putSpread: 'Put credit spread',
  callSpread: 'Call credit spread',
  longPut: 'Long put',
  longCall: 'Long call',
  protectivePut: 'Long future + protective put',
  protectiveCall: 'Short future + protective call'
} as const
type Strategy = keyof typeof strategies

function StrategyCalculator({ chain, picked, priceUnit, replay, clear }: {
  chain: OptionsChainResponse; picked: OptionsScanRow | null; priceUnit: string; replay: boolean; clear?: () => void
}) {
  const [kind, setKind] = useState<Strategy>(picked?.right === 'C' ? 'callSpread' : 'shortPut')
  const [primaryStrike, setPrimary] = useState(picked ? String(picked.strike) : '')
  const [hedgeStrike, setHedge] = useState('')
  const [quantity, setQuantity] = useState('1')
  const [entry, setEntry] = useState('')
  const [pricing, setPricing] = useState<'sides' | 'mid'>('sides')
  const { expiry, snapshots } = chain
  const snapshot = snapshots.current.snapshot!
  const right = ['callSpread', 'longCall', 'protectiveCall'].includes(kind) ? 'C' : 'P'
  const spread = kind === 'callSpread' || kind === 'putSpread'
  const protective = kind === 'protectivePut' || kind === 'protectiveCall'
  const short = spread || kind === 'shortPut'
  const rows = chain.contracts.filter(option => option.right === right)
  const primary = rows.find(row => String(row.strike) === primaryStrike)
  const hedgeRows = primary && spread ? rows.filter(row => right === 'C' ? row.strike > primary.strike : row.strike < primary.strike) : []
  const hedge = hedgeRows.find(row => String(row.strike) === hedgeStrike)
  const ready = primary && (!spread || hedge) && (!protective || (entry.trim() !== '' && expiry.future_multiplier != null))
  const legs = primary ? [{ option: primary, side: short ? -1 as const : 1 as const },
    ...(hedge ? [{ option: hedge, side: 1 as const }] : [])] : []
  const result = ready ? expirationStrategy(legs, Number(quantity), pricing, protective
    ? { entry: Number(entry), side: right === 'P' ? 1 : -1, multiplier: expiry.future_multiplier!,
      price_magnifier: expiry.future_price_magnifier, currency: expiry.future_currency } : undefined) : null
  const points = result ? [...new Set([...result.strikes, ...result.breaks, snapshot.future_price ?? result.strikes[0]])].sort((a, b) => a - b) : []
  const padding = Math.max((points.at(-1)! - points[0]) * 0.3, Math.abs(points[0]) * 0.03, 0.01)
  const payoff = result ? [points[0] - padding, ...points, points.at(-1)! + padding].map(price => ({ price, pnl: result.payoff(price) })) : []
  const zeroTail = result && result.breaks.some(k => result.payoff(k - 1) === 0 || result.payoff(k + 1) === 0)

  return <Panel
    title="Expiration Payoff"
    subtitle={`${expiry.future} · ${isoDay(expiry.expiry)} · ${expiry.trading_class} · ${utcMinute(snapshot.captured_at)} UTC`}
    actions={clear && <button className="text-xs text-accent-text hover:underline" onClick={clear}>Use expiry filter</button>}
  >
    <p className={`text-xs ${replay || oldCapture(snapshot.captured_at) ? 'text-amber' : 'text-muted'}`}>
      {replay || oldCapture(snapshot.captured_at) ? 'Historical or aged quotes. ' : ''}
      All results are snapshot illustrations before fees, slippage and early exercise. A spread uses two individual quotes.
    </p>
    <div className="flex flex-wrap items-end gap-3 text-xs">
      <label className="grid gap-1">Strategy<select className={field} value={kind} onChange={event => {
        setKind(event.target.value as Strategy)
        setPrimary('')
        setHedge('')
      }}>{Object.entries(strategies).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label>
      <label className="grid gap-1">{short ? 'Sell strike' : 'Buy strike'}<select className={field} value={primaryStrike} onChange={event => {
        setPrimary(event.target.value)
        setHedge('')
      }}><option value="">Select strike</option>{rows.map(row =>
        <option key={row.strike} value={row.strike}>{fmtQuote(row.strike)} · {fmtQuote(row.bid)} / {fmtQuote(row.ask)}</option>)}</select></label>
      {spread && <label className="grid gap-1">Buy strike<select
        className={field}
        value={hedgeStrike}
        onChange={event => setHedge(event.target.value)}
        disabled={!primary}
      >
        <option value="">Select strike</option>{hedgeRows.map(row =>
          <option key={row.strike} value={row.strike}>{fmtQuote(row.strike)} · {fmtQuote(row.bid)} / {fmtQuote(row.ask)}</option>)}</select></label>}
      {protective && <label className="grid gap-1">Futures entry ({priceUnit})
        <input className={`${field} w-24`} type="number" step="any" value={entry} onChange={event => setEntry(event.target.value)} />
      </label>}
      <label className="grid gap-1">Quantity<input
        className={`${field} w-20`}
        type="number"
        min="1"
        step="1"
        value={quantity}
        onChange={event => setQuantity(event.target.value)}
      /></label>
      <label className="grid gap-1">Premium basis<select
        className={field}
        value={pricing}
        onChange={event => setPricing(event.target.value as 'sides' | 'mid')}
      >
        <option value="sides">Sell bid / buy ask</option><option value="mid">Midpoint illustration</option>
      </select></label>
    </div>
    {legs.length > 0 && <ul className="space-y-1 text-xs text-muted">{legs.map(({ option, side }) => <li key={option.strike}>
      {side > 0 ? 'Buy' : 'Sell'} {fmtQuote(option.strike)}{option.right} · {fmtQuote(option.bid)} bid / {fmtQuote(option.ask)} ask
      {' · '}{quoteLabel(option.captured_at ?? snapshot.captured_at, option.market_data_type)}
    </li>)}</ul>}
    {protective && expiry.future_multiplier == null ? <p className="text-sm text-amber">Futures multiplier is missing.</p>
      : result ? <>
        {spread && result.premium <= 0 && <p className="text-xs text-amber">The selected quotes yield no opening credit.</p>}
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {[
            [result.premium < 0 ? 'Net debit' : 'Net credit', usd.format(Math.abs(result.premium))],
            [result.best < 0 ? 'Best expiry P/L' : 'Maximum profit', result.best === Infinity ? 'Unbounded' : usd.format(result.best)],
            [result.worst > 0 ? 'Worst expiry P/L' : 'Maximum loss', result.worst === -Infinity ? 'Unbounded' : usd.format(Math.abs(result.worst))],
            [`Breakeven (${priceUnit})`, result.breaks.length ? result.breaks.map(fmtQuote).join(', ') + (zeroTail ? ' (zero P/L on flat tail)' : '') : 'None']
          ].map(([label, value]) => <div key={label}><dt className="text-xs text-muted">{label}</dt><dd className="font-mono">{value}</dd></div>)}
        </dl>
        <div className="h-52" role="img" aria-label="Expiration profit and loss by futures price">
          <RowsChart
            rows={payoff}
            height={'100%'}
            x={{ kind: 'numeric', value: 'price', tick: fmtQuote }}
            formatAxis={{ left: value => usd.format(value) }}
            legend={false}
            references={[{ value: 0, color: '#94a3b8', label: '' }]}
            series={[{ id: 'pnl', value: 'pnl', label: 'pnl', color: '#62d5ed' }]}
            tooltip={(row, label, entries) => (
              <ChartRowTooltip
                row={row}
                label={label}
                entries={entries}
                format={value => [usd.format(Number(value)), 'Expiry P/L']}
                formatLabel={value => `${fmtQuote(Number(value))} ${priceUnit}`}
              />
            )}
          />
        </div>
        <p className="text-xs text-muted">Futures price in {priceUnit}. One quoted point is worth {usd.format(result.pointValue)} per contract. Payoff allows negative futures prices.</p>
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {[
            ['Delta (futures contracts)', result.greeks.delta == null ? null : result.greeks.delta / primary!.multiplier!],
            ['Gamma (futures Δ per quoted point)', result.greeks.gamma == null ? null : result.greeks.gamma / primary!.multiplier!],
            ['Theta (USD/day)', result.greeks.theta], ['Vega (USD/vol point)', result.greeks.vega]
          ].map(([label, value]) => <div key={label}>
            <dt className="text-xs text-muted">
              {label}
            </dt>
            <dd className="font-mono">
              {fmtGreek(value as number | null)}
            </dd>
          </div>)}
        </dl>
        <p className="text-xs text-muted">Position Greeks sum IBKR estimates from the selected snapshot. A Greek is blank if any option leg lacks it.</p>
      </> : ready ? <p className="text-sm text-amber">Calculation requires matching USD contract terms, a whole contract quantity and valid two-sided quotes for all
        option legs. Selling at bid requires a positive bid.</p>
        : <p className="text-sm text-muted">Select the option legs{protective ? ' and enter the futures entry price' : ''}. Strike choices show bid / ask.</p>}
  </Panel>
}
