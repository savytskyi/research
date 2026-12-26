import { useCryptoPoll } from './useCryptoPoll'
import { Link, useSearchParams } from 'react-router-dom'
import { useRef, useState } from 'react'
import { PageHeader } from '../../components/PageHeader'
import { Panel, StrikeChart } from '../../components/options/OptionsShared'
import { ResearchChart } from './ResearchChart'
import { compactFormat } from '../../lib/numbers'

type Value = number | null
type ChainRow = {
  symbol: string; strike: number; expiry: number; side: 'C' | 'P'; quote: string; counter: string; settlement: string
  contract_size: number; tick_size: number; min_amount: number; bid: Value; ask: Value; mark: Value; mark_usd: Value
  forward: Value; oi: Value; volume: Value; oi_change: Value; iv: Value; greek_time: Value
  delta: Value; gamma: Value; vega: Value; theta: Value
  model: { delta: Value; gamma: Value; vega: Value; theta: Value }
}
type Expiry = {
  expiry: number; dte: number; forward: Value; atm: Value; skew: Value; maxPain: Value; contracts: number
  oi: number; volume: number; ratios: { oi: Value; volume: Value }
  strikes: ({ strike: number } & Record<'oiC' | 'oiP' | 'volumeC' | 'volumeP' | 'oi_changeC' | 'oi_changeP' | 'gexC' | 'gexP' | 'oiUsd', Value>)[]
  smile: { strike: number; moneyness: number; call: Value; put: Value; iv: Value }[]
}
type Trade = {
  id: string; event: number; symbol: string; side: string; amount: number; price: number; notional: Value; native_notional: Value
  premium: Value; iv: Value; block_id: string | null; combo_id: string | null
}
type Result = {
  run?: { captured: number; spot_usd: Value; quote_usd: Value; listed: number; observed: number }
  available: number[]; baseline?: Value; chain: ChainRow[]; expiries: Expiry[]; iv30?: Value; rv30?: Value
  history: { time: number; iv: Value; rv: Value }[]
  tape: { trades: Trade[]; large: Trade[]; latest: Value; flow: { time: number; side: string; notional: Value }[] }
}

const SOURCE = ['crypto_options']
const callColor = '#5ddaf4'
const putColor = '#ad9afe'
const green = '#59d5bc'
const amber = '#f5b942'
const control = 'rounded-md border border-edge bg-panel px-3 py-2 text-sm'
const cell = 'px-2 py-2 text-right tabular-nums'
const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 7 })
const fmt = (x?: Value) => x == null ? '—' : number.format(x)
const usd = (x?: Value) => x == null ? '—' : '$' + compactFormat.format(x)
const pct = (x?: Value) => x == null ? '—' : fmt(x) + '%'
const iv = (x?: Value) => x == null ? '—' : pct(x * 100)
const utc = (x?: Value) => x == null ? '—' : new Date(x).toISOString().slice(0, 16).replace('T', ' ') + ' UTC'
const dayLabel = (x: number) => new Date(x).toISOString().slice(0, 10)
const points = <T,>(rows: T[], time: (row: T) => number, value: (row: T) => Value): [number, number][] =>
  rows.flatMap(row => {
    const y = value(row)
    return y == null ? [] : [[time(row), y]]
  })

function ChainTable({ rows, asset, strike }: { rows: ChainRow[]; asset: string; strike: number | null }) {
  const [sort, setSort] = useState<keyof Pick<ChainRow, 'strike' | 'oi' | 'volume' | 'iv' | 'oi_change'>>('strike')
  const [side, setSide] = useState('')
  const [desc, setDesc] = useState(false)
  const [usdPrice, setUsdPrice] = useState(false)
  const visible = rows.filter(r => (!side || r.side === side) && (strike === null || r.strike === strike)).sort((a, b) => {
    const left = a[sort]
    const right = b[sort]
    if (left == null || right == null) return Number(left == null) - Number(right == null)
    return (desc ? right - left : left - right) || a.strike - b.strike || a.side.localeCompare(b.side)
  })
  const head = (key: typeof sort, label: string) => <th scope="col" className={cell}
    aria-sort={sort === key ? desc ? 'descending' : 'ascending' : 'none'}><button type="button" className="hover:text-accent-text"
      onClick={() => {
        setDesc(sort === key ? !desc : key !== 'strike')
        setSort(key)
      }}>
      {label}{sort === key ? desc ? ' ↓' : ' ↑' : ''}
    </button></th>
  return <Panel title="Options chain" sources={[]} subtitle="Click an instrument to see contract specifications and model Greeks."
    actions={<><select aria-label="Option side" className={control} value={side} onChange={event => setSide(event.target.value)}>
      <option value="">Calls and puts</option><option value="C">Calls</option><option value="P">Puts</option>
    </select><label className="text-sm"><input type="checkbox" checked={usdPrice} onChange={e => setUsdPrice(e.target.checked)} /> Mark in USD</label></>}>
    <div className="max-h-[34rem] overflow-auto">
      <table className="w-full whitespace-nowrap text-xs">
        <thead className="sticky top-0 bg-panel text-muted"><tr>
          <th scope="col" className="px-2 text-left">Instrument</th>{head('strike', `Strike (${rows[0]?.counter ?? 'USD'})`)}
          <th scope="col" className={cell}>Bid ({rows[0]?.quote})</th><th scope="col" className={cell}>Ask ({rows[0]?.quote})</th>
          <th scope="col" className={cell}>Mark ({usdPrice ? 'USD' : rows[0]?.quote})</th>{head('iv', 'Mark IV')}
          {head('oi', `OI (${asset})`)}{head('volume', '24h volume')}{head('oi_change', 'Δ OI')}
          <th scope="col" className={cell}>Model delta</th><th scope="col" className={cell}>Model gamma</th>
        </tr></thead>
        <tbody>{visible.map(row => <tr key={row.symbol} className="border-t border-edge">
          <th scope="row" className="px-2 py-2 text-left font-normal"><details><summary className="cursor-pointer text-accent-text">{row.symbol}</summary>
            <div className="mt-1 whitespace-normal text-muted">
              Settlement {row.settlement} · {row.contract_size} {asset} per contract · Tick {row.tick_size} {row.quote} · Minimum amount {row.min_amount} {asset}
              <br />Forward {fmt(row.forward)} {row.counter} · Model vega {fmt(row.model.vega)} · Model theta {fmt(row.model.theta)}
              {row.greek_time != null && <><br />Deribit {utc(row.greek_time)} · Delta {fmt(row.delta)} · Gamma {fmt(row.gamma)} · Vega {fmt(row.vega)} · Theta {fmt(row.theta)}</>}
            </div></details></th>
          {[fmt(row.strike), fmt(row.bid), fmt(row.ask), usdPrice ? usd(row.mark_usd) : fmt(row.mark), iv(row.iv),
            fmt(row.oi), fmt(row.volume), fmt(row.oi_change), fmt(row.model.delta), fmt(row.model.gamma)].map((value, i) =>
            <td key={i} className={cell}>{value}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
    {!visible.length && <p className="text-sm text-muted">No contracts match the filters.</p>}
  </Panel>
}

function ExpiryTable({ rows, selected, onSelect, asset }: {
  rows: Expiry[]; selected: number | undefined; onSelect: (expiry: number) => void; asset: string
}) {
  const total = (row: Expiry, keys: (keyof Expiry['strikes'][number])[]) => {
    const values = row.strikes.flatMap(strike => keys.map(key => strike[key])).filter(value => value != null)
    return values.length ? values.reduce((sum, value) => sum + value, 0) : null
  }
  return <Panel title="Expiration calendar" sources={[]} subtitle="OI, reported rolling volume and put/call ratios include quotes with available values.">
    <div className="overflow-auto"><table className="w-full whitespace-nowrap text-xs">
      <thead className="text-muted"><tr>
        {['Expiration', 'Contracts', 'ATM IV', '10% wing skew', 'OI (USD)', `24h volume (${asset})`, 'OI put/call', 'Volume put/call', 'Max pain'].map(h =>
          <th scope="col" className={cell} key={h}>{h}</th>)}
      </tr></thead>
      <tbody>{rows.map(row => <tr key={row.expiry} className={`border-t border-edge ${selected === row.expiry ? 'bg-accent/10' : ''}`}>
        <th
          scope="row"
          className={cell}
        >
          <button
            type="button"
            className="text-accent-text hover:underline"
            onClick={() => onSelect(row.expiry)}
          >
            {utc(row.expiry)}
          </button>
        </th>
        {[fmt(row.contracts), pct(row.atm), fmt(row.skew), usd(total(row, ['oiUsd'])), fmt(total(row, ['volumeC', 'volumeP'])),
          fmt(row.ratios.oi), fmt(row.ratios.volume), fmt(row.maxPain)].map((value, i) => <td key={i} className={cell}>{value}</td>)}
      </tr>)}</tbody>
    </table></div>
  </Panel>
}

function Tape({ data, large, quote, asset }: { data: Result['tape']; large: boolean; quote: string; asset: string }) {
  const rows = large ? data.large : data.trades
  return <>
    <ResearchChart title="Options trade flow" note="Published trades by taker side, in 15-minute buckets. Underlying notional uses the trade-time index."
      lines={['buy', 'sell'].map((side, i) => ({
        id: side, label: side === 'buy' ? 'Buyer initiated' : 'Seller initiated', unit: quote === 'USDC' ? 'USDC' : 'USD', color: i ? putColor : callColor,
        points: points(data.flow.filter(r => r.side === side), r => r.time, r => r.notional), kind: 'bar',
      }))} />
    <div className="max-h-[34rem] overflow-auto"><table className="w-full whitespace-nowrap text-xs">
      <thead className="sticky top-0 bg-panel text-muted"><tr>
        {['Time', 'Instrument', 'Taker', `Size (${asset})`, `Premium price (${quote})`, 'Underlying notional',
          quote === 'USDC' ? 'Premium (USDC)' : 'Premium (USD)', 'Trade IV', 'Type'].map(h =>
          <th scope="col" className={cell} key={h}>{h}</th>)}
      </tr></thead>
      <tbody>{rows.map(row => <tr key={row.id} className="border-t border-edge">
        {[utc(row.event), row.symbol, row.side, fmt(row.amount), fmt(row.price),
          row.notional == null && quote === 'USDC' ? (row.native_notional == null ? '—' : fmt(row.native_notional) + ' USDC') : usd(row.notional),
          quote === 'USDC' ? fmt(row.premium) : usd(row.premium), pct(row.iv),
          [row.block_id ? 'Block' : '', row.combo_id ? 'Combo leg' : ''].filter(Boolean).join(' · ') || '—'].map((value, i) =>
          <td key={i} className={cell}>{value}</td>)}
      </tr>)}</tbody>
    </table></div>
    {!rows.length && <p className="text-sm text-muted">No stored trades for this window.</p>}
  </>
}

export default function OptionsPage() {
  const [params, setParams] = useSearchParams()
  const asset = params.get('asset') === 'ETH' ? 'ETH' : 'BTC'
  const [style, setStyle] = useState('inverse')
  const [snapshot, setSnapshot] = useState('')
  const [expiry, setExpiry] = useState(0)
  const [strike, setStrike] = useState<number | null>(null)
  const [view, setView] = useState('Chain and positioning')
  const [tradeDay, setTradeDay] = useState('')
  const [hours, setHours] = useState('24')
  const [large, setLarge] = useState(false)
  const chainTop = useRef<HTMLDivElement>(null)
  const requestView = view === 'Trade flow' ? 'trades' : view === 'Volatility' ? 'volatility' : 'chain'
  const query = new URLSearchParams({ asset, style, view: requestView })
  if (requestView === 'trades') {
    query.set('hours', hours)
    if (tradeDay) query.set('day', tradeDay)
  } else if (snapshot) query.set('snapshot', snapshot)
  const { data, error } = useCryptoPoll<Result>(`options?${query}`, 60_000)
  const reset = () => {
    setSnapshot('')
    setExpiry(0)
    setStrike(null)
  }
  const chooseExpiry = (value: number) => {
    setExpiry(value)
    setStrike(null)
  }
  const selected = data?.expiries.find(row => row.expiry === expiry) ?? data?.expiries[0]
  const quote = style === 'inverse' ? asset : 'USDC'
  const chartSeries = (key: string, money = false) => (['C', 'P'] as const).map((right, i) => ({
    key: key + right, name: right === 'C' ? 'Calls' : 'Puts', color: i ? putColor : callColor,
    right, mirror: key === 'gex' && right === 'P', format: money ? usd : fmt,
  }))
  const chooseStrike = (value: number) => {
    setStrike(value)
    chainTop.current?.scrollIntoView({ block: 'nearest' })
  }
  return <div className="space-y-4">
    <PageHeader eyebrow="Crypto" title="Options research" subtitle="Deribit BTC and ETH chains, positioning, volatility and trade flow."
      actions={<Link className={control} to={`/crypto/${asset.toLowerCase()}/overview`}>View {asset} markets</Link>} />
    <div className="flex flex-wrap gap-2">
      <select aria-label="Asset" className={control} value={asset} onChange={e => {
        setParams({ asset: e.target.value }, { replace: true })
        reset()
      }}>
        <option>BTC</option><option>ETH</option>
      </select>
      <select aria-label="Settlement" className={control} value={style} onChange={e => {
        setStyle(e.target.value)
        reset()
      }}>
        <option value="inverse">Inverse · {asset} settlement</option><option value="linear">Linear · USDC settlement</option>
      </select>
      {view !== 'Trade flow' && <select aria-label="Chain snapshot" className={control} value={snapshot} onChange={e => {
        setSnapshot(e.target.value)
        chooseExpiry(0)
      }}>
        <option value="">Latest chain</option>
        {data?.available.map(t => <option key={t} value={t}>{utc(t)}</option>)}
      </select>}
      {selected && view !== 'Trade flow' && <select aria-label="Expiration" className={control} value={selected.expiry}
        onChange={e => chooseExpiry(Number(e.target.value))}>
        {data?.expiries.map(row => <option key={row.expiry} value={row.expiry}>{utc(row.expiry)}</option>)}
      </select>}
    </div>
    <div className="flex flex-wrap gap-2" aria-label="Options research views">{['Chain and positioning', 'Volatility', 'Trade flow'].map(item =>
      <button key={item} type="button" aria-pressed={view === item} className={`${control} ${view === item ? 'border-accent text-accent-text' : ''}`}
        onClick={() => setView(item)}>{item}</button>)}</div>
    {error && <p role="status" className="text-sm text-negative">{error}</p>}
    {!data && !error && <p role="status" className="text-sm text-muted">Loading Deribit observations…</p>}
    {view === 'Trade flow' && <Panel title="Deribit trade tape" sources={SOURCE}
      subtitle={data && `Last stored trade ${utc(data.tape.latest)}. Historical coverage depends on the collector and publisher archive.`}
      actions={<>
        <label className="text-sm">UTC day <input type="date" className={control} value={tradeDay} onChange={e => setTradeDay(e.target.value)} /></label>
        <select aria-label="Trade window" className={control} value={hours} disabled={!!tradeDay}
          onChange={e => setHours(e.target.value)}><option value="1">Last hour</option><option value="24">Last 24 hours</option>
          <option value="168">Last 7 days</option></select>
        <label className="text-sm"><input type="checkbox" checked={large} onChange={e => setLarge(e.target.checked)} /> Largest trades</label>
      </>}>
      {data && <Tape data={data.tape} large={large} quote={quote} asset={asset} />}
    </Panel>}
    {data && view !== 'Trade flow' && !data.run && <Panel title="Chain coverage" sources={SOURCE}>
      <p className="text-sm text-muted">No captured chain for this selection.</p>
    </Panel>}
    {data?.run && selected && view === 'Chain and positioning' && <>
      <Panel
        title={`Chain captured ${utc(data.run.captured)}`}
        sources={SOURCE}
        subtitle={`Deribit reported quotes for ${data.run.observed}/${data.run.listed} active contracts. USD index ${usd(data.run.spot_usd)}. Bulk open interest is published with an eight-hour delay.`}
      >
        <p className="text-sm text-muted">Positioning comparison {utc(data.baseline)}. Changes use contracts observed in both snapshots.</p>
      </Panel>
      <ExpiryTable rows={data.expiries} selected={selected.expiry} onSelect={chooseExpiry} asset={asset} />
      <div ref={chainTop} />
      {strike != null && <button className={control} type="button" onClick={() => setStrike(null)}>Clear strike filter {fmt(strike)}</button>}
      <ChainTable rows={data.chain.filter(row => row.expiry === selected.expiry)} asset={asset} strike={strike} />
      <div className="grid gap-4 xl:grid-cols-2">
        {[
          ['oi', `Open interest by strike (${asset})`], ['volume', `Rolling volume by strike (${asset})`],
          ['oi_change', `Positioning change by strike (${asset})`], ['gex', 'Estimated gamma exposure by strike'],
        ].map(([key, title]) => <Panel key={key} title={title} sources={[]}>
          <StrikeChart rows={selected.strikes} series={chartSeries(key, key === 'gex')} futurePrice={selected.forward}
            yFormat={key === 'gex' ? usd : fmt} onSelect={chooseStrike} />
          {key === 'gex' && <p className="text-xs text-muted">Estimated USD delta-notional change for a 1% forward move.
            Undiscounted Black-76 gamma × base-coin OI × forward² × 1%. Calls are positive and puts negative by convention.
            Open interest gives no information about who holds which side.</p>}
        </Panel>)}
      </div>
      <p className="text-xs text-muted">Max pain is the listed strike that minimizes aggregate intrinsic payout using reported open interest.
        Treat it as a description of the chain rather than a forecast.</p>
    </>}
    {data?.run && selected && view === 'Volatility' && <>
      <Panel
        title={`30-day ATM IV ${pct(data.iv30)} · 30-day realized volatility ${pct(data.rv30)}`}
        sources={SOURCE}
        subtitle="ATM IV interpolates total variance across listed expiries. Realized volatility uses 30 consecutive daily Kraken USD spot log returns and a 365-day year."
      />
      <ResearchChart title="ATM implied versus realized volatility" note="Latest snapshot per UTC day. Historical IV starts with collection."
        lines={[
          { id: 'iv', label: '30-day ATM IV', unit: '%', color: callColor, points: points(data.history, r => r.time, r => r.iv), step: 172_800_000 },
          { id: 'rv', label: '30-day realized', unit: '%', color: amber, points: points(data.history, r => r.time, r => r.rv), step: 172_800_000 },
        ]} />
      <ResearchChart
        title="Implied volatility term structure"
        note="ATM is interpolated from OTM mark IV around each expiry forward. Wing skew is IV at 90% minus IV at 110% of forward."
        lines={[
          { id: 'atm', label: 'ATM IV', unit: '%', color: callColor, points: points(data.expiries, r => r.expiry, r => r.atm) },
          {
            id: 'skew',
            label: '10% wing skew (vol points)',
            unit: 'vol points',
            color: green,
            axis: 'right',
            points: points(
              data.expiries,
              r => r.expiry,
              r => r.skew
            )
          },
        ]}
      />
      <Panel title={`Volatility smile · ${dayLabel(selected.expiry)}`} sources={[]}>
        <StrikeChart rows={selected.smile.map(r => ({ ...r, moneyness_pct: r.moneyness }))}
          series={[
            { key: 'call', name: 'Calls', kind: 'line', color: callColor, format: iv },
            { key: 'put', name: 'Puts', kind: 'line', color: putColor, format: iv },
            { key: 'iv', name: 'OTM smile', kind: 'line', color: green, format: iv },
          ]} futurePrice={selected.forward} yFormat={iv} />
      </Panel>
    </>}
  </div>
}
