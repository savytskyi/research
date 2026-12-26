import { optionTicker } from '../../../lib/optionTicker.ts'
import { Fragment, useDeferredValue, useMemo, useState, type ReactNode } from 'react'
import { compareTableValues as compareValues } from '../../../lib/tableSort.ts'
import { numberText, percent, providerName, rankingWindow, seriesName, words } from '../../../lib/optionsResearch.ts'
import { bestBroker, instrumentKey, modeName, numeric, type Candidate, type Contract, type Edge, type InstrumentResult,
  type Leg, type Margin, type Numeric, type Quote, type ScanKind, type Setup, type Short, type VolumeRatio } from './data.ts'
import { action, Field, input } from './ScanSettings.tsx'

const missing = '—'
const formatter = new Intl.NumberFormat(undefined, { maximumFractionDigits: 4 })
const cashFormatter = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const formatted = (value: Numeric) => numeric(value) == null ? missing : formatter.format(Number(value))
const pct = (value: Numeric) => percent(numeric(value))
const percentile = (value: Numeric) => numberText(numeric(value), 1, '%')
function cash(value: Numeric, currency: string | null | undefined) {
  return numeric(value) == null || !currency ? missing : `${cashFormatter.format(Number(value))} ${currency}`
}
const sideName = (side: string) => side === 'P' ? 'Put' : 'Call'
const mid = (quote: Quote) => quote.bid == null || quote.ask == null || quote.ask < quote.bid ? null : (quote.bid + quote.ask) / 2
const dte = (row: Opportunity) => row.candidate?.days_to_expiration ?? row.short?.margin.days_to_expiration
const contractText = (contract: Contract) => `${formatted(contract.strike)}${contract.right}`
const quoteSpread = (quote: Quote) => {
  const midpoint = mid(quote)
  return midpoint != null && midpoint > 0 ? (quote.ask! - quote.bid!) / midpoint : null
}

type Opportunity = { candidate?: Candidate; short?: Short; edge?: Edge; ratio?: VolumeRatio }
type Row = {
  id: string; key: string; symbol: string; name: string; strategy: string
  result: InstrumentResult; opportunities: (Opportunity | null)[]
}
type Order = { id: string; ascending: boolean }
type Column = {
  id: string; label: string; group?: string; title?: string; text?: boolean
  value: (row: Row, item: Opportunity | null) => string | number | null
  cell?: (row: Row, item: Opportunity | null) => ReactNode
}
const number = (id: string, label: string, value: (row: Row, item: Opportunity | null) => Numeric,
  format: (value: Numeric) => ReactNode = formatted): Column => ({
  id, label, value: (row, item) => numeric(value(row, item)), cell: (row, item) => format(value(row, item))
})
const valueOf = (item: Opportunity | null) => item?.candidate?.margin ?? item?.short?.margin ?? null
const contractOf = (item: Opportunity | null) => item?.short?.quote.contract ?? item?.edge?.contract
const quoteOf = (item: Opportunity | null) => item?.short?.quote
const expiration = (item: Opportunity | null) => item?.candidate
  ? [...new Set(item.candidate.candidate.legs.map(leg => leg.contract.expiration))].sort().join(' / ')
  : contractOf(item)?.expiration ?? null
function legText(leg: Leg) {
  const qty = Number(leg.quantity)
  return `${qty < 0 ? '−' : '+'}${Math.abs(qty) === 1 ? '' : `${Math.abs(qty)}×`}${contractText(leg.contract)}`
}
function premium(item: Opportunity | null) {
  const candidate = item?.candidate
  return candidate ? candidate.premium[candidate.pricing] : item?.short?.margin.premium
}
const premiumCurrency = (item: Opportunity | null) => item?.candidate?.premium.currency ?? item?.short?.margin.transaction_currency

function compareRank(a: Row, b: Row, selectedModes: string[]) {
  const first = a.opportunities[0]?.candidate
  const second = b.opportunities[0]?.candidate
  if (!first || !second) return Number(!first) - Number(!second)
  if (a.strategy !== b.strategy) return selectedModes.indexOf(a.strategy) - selectedModes.indexOf(b.strategy)
  const currency = first.premium.currency.localeCompare(second.premium.currency)
  if (currency) return currency
  for (let i = 0; i < first.ranking.length; i++) {
    const difference = compareValues(numeric(first.ranking[i]), numeric(second.ranking[i]), false)
    if (difference) return difference
  }
  return 0
}

function displayRows(results: InstrumentResult[], setup: Setup, kind: ScanKind, mode: string, side: string) {
  const catalog = new Map(setup.instruments.map(item => [item.key, item]))
  return results.flatMap(result => {
    const key = instrumentKey(result.instrument)
    const instrument = catalog.get(key)
    const symbol = instrument?.symbol ?? optionTicker(result.instrument.id)?.symbol ?? result.instrument.id.replace(':', ' ')
    const base = { key, symbol, name: instrument?.name ?? symbol, result }
    if (kind === 'margin') return [{
      ...base, id: key, strategy: '', opportunities: (side === 'both' ? ['P', 'C'] : [side]).map(right => {
        const short = result.rows?.find(item => item.quote.contract.right === right)
        return short ? { short } : null
      })
    }]
    return Object.entries(result.evaluations ?? {}).flatMap(([strategy, evaluation]) => {
      if (mode && mode !== strategy) return []
      const items: Opportunity[] = strategy === 'overpriced_options'
        ? evaluation.overpriced.map(edge => ({ edge }))
        : strategy === 'put_call_ratio' ? (evaluation.put_call ? [{ ratio: evaluation.put_call }] : [])
        : evaluation.candidates.map(candidate => ({ candidate }))
      return items.map((item, index): Row => ({
        ...base, id: `${key}/${strategy}/${index}`, strategy, opportunities: [item]
      }))
    })
  })
}

function brokerColumns(brokers: string[]) {
  const brokerAt = (item: Opportunity | null, id: string) => valueOf(item)?.brokers.find(row => row.estimate.broker === id)
  const columns = brokers.flatMap(id => {
    const group = providerName(id)
    const raw = (label: string, field: 'initial_change' | 'maintenance_change'): Column => ({
      id: id + field, label, group, title: `${group} account-specific broker preview impact in its reporting currency`,
      value: (_, item) => numeric(brokerAt(item, id)?.comparison[field === 'initial_change' ? 'initial_capital' : 'maintenance_impact']),
      cell: (_, item) => {
        const estimate = brokerAt(item, id)?.estimate
        const winner = field === 'initial_change' && bestBroker(valueOf(item), brokers)?.id === id
        return <span title={estimate?.unavailable_reason ?? (estimate ? words(estimate.method ?? 'broker preview') : 'No preview for this row')}
          className={winner ? 'font-semibold text-positive' : undefined}>{cash(estimate?.[field], estimate?.currency)}</span>
      }
    })
    return [
      raw('Initial', 'initial_change'), raw('Maint.', 'maintenance_change'),
      { ...number(id + 'rom', 'ROM', (_, item) => brokerAt(item, id)?.comparison.return_on_margin, pct), group },
      { ...number(id + 'annual', 'Ann. ROM', (_, item) => brokerAt(item, id)?.comparison.annualized_return_on_margin, pct),
        group, title: 'Broker return on margin scaled linearly by 365 / DTE' }
    ]
  })
  return brokers.length >= 2 ? [
    { id: 'best', label: 'Best broker', text: true, title: 'Lowest positive initial margin when all selected brokers have comparable estimates',
      value: (_, item) => bestBroker(valueOf(item), brokers)?.id ?? null,
      cell: (_, item) => {
        const best = bestBroker(valueOf(item), brokers)
        return best ? <span className="font-semibold text-positive">{providerName(best.id)}</span> : missing
      } },
    number('savings', 'Saved', (_, item) => bestBroker(valueOf(item), brokers)?.savings, pct),
    ...columns
  ] satisfies Column[] : columns
}

function rankColumn(key: 'rank' | 'percentile', label: string): Column {
  const column = number(key, label, row => row.result.volatility[key] ?? row.result.volatility.shorter_ranking?.[key], percentile)
  return {
    ...column,
    cell: row => {
      const vol = row.result.volatility
      if (vol[key] != null) return percentile(vol[key])
      const short = vol.shorter_ranking
      return short?.[key] != null
        ? <span title={`${short.first} to ${short.last}`}>{percentile(short[key])} · {rankingWindow(short)}</span>
        : missing
    }
  }
}

function columnsFor(kind: ScanKind, mode: string, brokers: string[], side: string): Column[] {
  const vols = [
    number('iv', 'Benchmark IV', row => row.result.volatility.iv, pct),
    rankColumn('rank', 'IV rank'),
    rankColumn('percentile', 'IV pctile')
  ]
  if (mode === 'put_call_ratio') return [
    number('ratio', 'Put / call', (_, item) => item?.ratio?.ratio),
    number('puts', 'Put volume', (_, item) => item?.ratio?.put_volume),
    number('calls', 'Call volume', (_, item) => item?.ratio?.call_volume),
    { id: 'coverage', label: 'Volume coverage', text: true, value: (_, item) => item?.ratio
      ? `${item.ratio.observed_puts}/${item.ratio.listed_puts} puts · ${item.ratio.observed_calls}/${item.ratio.listed_calls} calls` : null },
    ...vols
  ]
  const contracts: Column[] = [
    { id: 'expiry', label: 'Expiration', text: true, value: (_, item) => expiration(item) },
    number('dte', 'DTE', (_, item) => item ? dte(item) : null),
    { id: 'strike', label: kind === 'margin' || mode === 'overpriced_options' ? 'Strike' : 'Legs (signed)',
      value: (_, item) => numeric(contractOf(item)?.strike) ?? item?.candidate?.candidate.legs.map(legText).join(' / ') ?? null,
      cell: (_, item) => item?.candidate?.candidate.legs.map(legText).join(' / ') ??
        (contractOf(item) ? contractText(contractOf(item)!) : missing) }
  ]
  if (mode === 'overpriced_options') return [
    ...contracts.filter(column => column.id !== 'dte'),
    number('bid', 'Bid', (_, item) => item?.edge?.bid),
    number('ask', 'Ask', (_, item) => item?.edge?.ask),
    number('model', 'Model', (_, item) => item?.edge?.model_price),
    number('edge', 'Net edge', (_, item) => item?.edge?.net_edge),
    number('bidiv', 'Bid IV', (_, item) => item?.edge?.bid_iv, pct),
    number('modeliv', 'Model IV', (_, item) => item?.edge?.model_iv, pct),
    number('surface', 'Surface z', (_, item) => item?.edge?.surface_z),
    { id: 'hedge', label: 'Hedge', value: (_, item) => item?.edge?.hedge ? contractText(item.edge.hedge.contract) : null },
    ...vols
  ]
  return [
    ...(kind === 'margin' ? [{
      id: 'side', label: 'Side', text: true, value: () => null,
      cell: (_row: Row, item: Opportunity | null) => item?.short ? sideName(item.short.quote.contract.right) : side === 'both' ? missing : sideName(side)
    }] : [{ id: 'mode', label: 'Strategy', text: true, value: (row: Row) => modeName(row.strategy) }]),
    ...contracts,
    ...(kind === 'strategy' && !mode ? [
      number('edge', 'Net edge', (_, item) => item?.edge?.net_edge),
      number('ratio', 'Put / call', (_, item) => item?.ratio?.ratio)
    ] : []),
    { ...number('premium', 'Premium', (_, item) => premium(item)), title: 'Net cash credit (+) or debit (−) for the selected quantity and pricing convention',
      cell: (_, item) => <span className={(numeric(premium(item)) ?? 0) > 0 ? 'text-positive' : undefined}>{cash(premium(item), premiumCurrency(item))}</span> },
    number('delta', kind === 'margin' ? 'Delta' : 'Net delta', (_, item) => item?.candidate?.greeks.delta ?? quoteOf(item)?.greeks?.delta),
    ...(!mode || kind === 'margin' ? [] : [
      ...(mode.includes('calendar') || mode.includes('diagonal') ? [number('price_ratio', 'Price ratio', (_, item) => item?.candidate?.price_ratio)] : []),
      number('roi', 'Return on risk', (_, item) => item?.candidate?.return_on_risk, pct),
      ...(mode.startsWith('credit_') || mode === 'iron_condor' ? [number('width', 'Credit / width', (_, item) => item?.candidate?.credit_on_width, pct)] : []),
      ...(mode.startsWith('long_') || mode.startsWith('debit_') ? [number('projected', 'Scenario ROI', (_, item) => item?.candidate?.projected_roi, pct)] : [])
    ]),
    ...brokerColumns(brokers),
    { ...number('capital', 'Theoretical capital', (_, item) => valueOf(item)?.theoretical_capital_requirement),
      title: 'Gross cash-secured strike or funded maximum expiration loss, where available',
      cell: (_, item) => cash(valueOf(item)?.theoretical_capital_requirement, valueOf(item)?.transaction_currency) },
    ...(kind === 'strategy' ? (['max_profit', 'max_loss'] as const).map(key => ({
      ...number(key, key === 'max_profit' ? 'Max profit' : 'Max loss', (_, item) => item?.candidate?.payoff[key]),
      cell: (_: Row, item: Opportunity | null) => {
        const payoff = item?.candidate?.payoff
        return (key === 'max_profit' ? payoff?.unbounded_profit : payoff?.unbounded_loss)
          ? 'Unbounded' : cash(payoff?.[key], premiumCurrency(item))
      }
    })) : [number('optioniv', 'Option IV', (_, item) => quoteOf(item)?.greeks?.implied_volatility, pct)]),
    number('theoretical_rom', 'Theoretical ROM', (_, item) => valueOf(item)?.theoretical.return_on_margin, pct),
    ...vols,
    ...(kind === 'margin' ? [
      number('spot', 'Underlying', (_, item) => quoteOf(item)?.underlying_price ?? item?.short?.selection_reference_price),
      number('bid', 'Bid', (_, item) => quoteOf(item)?.bid),
      number('ask', 'Ask', (_, item) => quoteOf(item)?.ask),
      number('last', 'Last', (_, item) => quoteOf(item)?.last),
      number('delay', 'Delay (min)', (_, item) => quoteOf(item)?.delay_minutes),
      { id: 'tick', label: 'Quote time', text: true, value: (_, item) => quoteOf(item)?.tick_at ?? null,
        cell: (_, item) => stamp(quoteOf(item)?.tick_at) },
      number('mid', 'Mid', (_, item) => quoteOf(item) ? mid(quoteOf(item)!) : null),
      { ...number('spread', 'Spread', (_, item) => quoteOf(item) ? quoteSpread(quoteOf(item)!) : null, pct),
        cell: (_, item) => {
          const quote = quoteOf(item)
          const spread = quote ? quoteSpread(quote) : null
          return <span className={spread != null && spread > 0.15 ? 'text-amber' : undefined}>{pct(spread)}</span>
        } },
      { id: 'selection', label: 'Selection', text: true, value: (_, item) => item?.short ? words(item.short.selection_method) : null }
    ] satisfies Column[] : []),
    { id: 'provider', label: 'Quotes', text: true, value: (_, item) => {
      const provider = item?.candidate?.provider ?? quoteOf(item)?.provider
      return provider ? providerName(provider) : null
    } }
  ]
}

function DetailFacts({ facts }: { facts: [string, ReactNode][] }) {
  return <dl className="flex flex-wrap gap-x-5 gap-y-1 text-xs">
    {facts.map(([label, value]) => <div key={label}><dt className="text-muted">{label}</dt><dd className="tabular-nums">{value ?? missing}</dd></div>)}
  </dl>
}
const stamp = (value: string | null | undefined) => value ? new Date(value).toLocaleString() : missing

function LegTable({ legs, quotes }: { legs: Leg[]; quotes: Quote[] }) {
  const labels = ['Qty', 'Strike', 'Expiry', 'Series / venue', 'Multiplier', 'Bid', 'Ask', 'Last', 'IV', 'Δ', 'Γ', 'Θ', 'Vega', 'Rho', 'Volume', 'OI', 'Quote / tick']
  return <div className="overflow-auto"><table className="whitespace-nowrap text-xs">
    <thead className="border-b border-edge text-muted"><tr>{labels.map(label => <th key={label} scope="col" className="px-2 py-1 text-left font-medium">{label}</th>)}</tr></thead>
    <tbody>{legs.map((leg, index) => {
      const q = quotes[index]
      const c = leg.contract
      return <tr key={index} className="border-b border-edge font-mono">
        {[leg.quantity, `${contractText(c)} ${c.strike_currency}`, c.expiration, `${c.series} / ${c.venue}`,
          c.multiplier, formatted(q?.bid), formatted(q?.ask), formatted(q?.last), pct(q?.greeks?.implied_volatility),
          formatted(q?.greeks?.delta), formatted(q?.greeks?.gamma), formatted(q?.greeks?.theta), formatted(q?.greeks?.vega),
          formatted(q?.greeks?.rho), formatted(q?.volume), formatted(q?.open_interest),
          q ? `${providerName(q.provider)} · ${words(q.market_data ?? 'feed unspecified')}${q.indicative ? ' · indicative' : ''}${q.delay_minutes != null ? ` · ${q.delay_minutes}m delay` : ''} · ${stamp(q.tick_at)}` : missing
        ].map((text, index) => <td className="px-2 py-1" key={index}>{text}</td>)}
      </tr>
    })}</tbody>
  </table></div>
}

function MarginDetails({ value, brokers }: { value: Margin; brokers: string[] }) {
  return <div className="space-y-2">
    <DetailFacts facts={[
      ['Capital calculation', words(value.selected_method)], ['Comparison currency', value.comparison_currency],
      ['Theoretical capital', cash(value.theoretical_capital_requirement, value.transaction_currency)],
      ['Theoretical basis', value.theoretical_basis ? words(value.theoretical_basis) : missing],
      ['Theoretical ROM', pct(value.theoretical.return_on_margin)],
      ['Theoretical annualized ROM', pct(value.theoretical.annualized_return_on_margin)],
      ['Return basis', value.return_basis ? words(value.return_basis) : missing]
    ]} />
    {brokers.map(id => {
      const result = value.brokers.find(item => item.estimate.broker === id)
      const estimate = result?.estimate
      const calculation = result?.comparison
      return <div key={id} className="border-t border-edge pt-1.5">
        <p className="mb-1 text-xs font-medium">{providerName(id)} <span className="font-normal text-muted">
          {estimate?.unavailable_reason ?? (estimate ? words(estimate.method ?? 'broker preview') : 'No preview used in this calculation')}
        </span></p>
        {estimate && !estimate.unavailable_reason && <DetailFacts facts={[
          ['Initial', cash(estimate.initial_change, estimate.currency)], ['Maintenance', cash(estimate.maintenance_change, estimate.currency)],
          ['Generic impact', cash(estimate.generic_margin_impact, estimate.currency)],
          ['Comparable initial', cash(calculation?.initial_capital, calculation?.currency)], ['ROM', pct(calculation?.return_on_margin)],
          ['Annualized ROM', pct(calculation?.annualized_return_on_margin)], ['Estimated', stamp(estimate.estimated_at)],
          ['Account-specific', estimate.account_specific ? 'Yes' : 'No'],
          ['FX used', calculation?.fx_rates.map(rate => `${rate.source_currency}/${rate.target_currency} ${rate.rate} (${rate.source})`).join(', ') || missing]
        ]} />}
      </div>
    })}
  </div>
}

function issuesFor(result: InstrumentResult) {
  return [...new Set([
    ...result.attempts.flatMap(attempt => attempt.issues.map(issue => `${providerName(attempt.provider)} · ${issue}`)),
    ...result.issues ?? [],
    ...Object.entries(result.evaluations ?? {}).flatMap(([id, evaluation]) => evaluation.issues.map(issue => `${modeName(id)} · ${issue}`))
  ])]
}

function RowDetail({ row, brokers }: { row: Row; brokers: string[] }) {
  const vol = row.result.volatility
  return <div className="space-y-3">
    <DetailFacts facts={[
      ['Instrument', row.name], ['Collection', words(row.result.status)], ['Captured', stamp(row.result.collected_at)],
      ['Benchmark', vol.series ? seriesName(vol.series) : missing], ['Benchmark status', words(vol.status)],
      ['IV session', vol.iv_session], ['IV observations', vol.observations], ['Realized volatility', pct(vol.realized)]
    ]} />
    {row.opportunities.map((item, index) => {
      if (!item) return null
      const { short, candidate, edge, ratio } = item
      const margin = valueOf(item)
      return <div className="space-y-2 border-t border-edge pt-2" key={index}>
        <h3 className="text-xs font-semibold">{short ? `Short ${sideName(short.quote.contract.right).toLowerCase()}` : modeName(row.strategy)}</h3>
        {candidate && <>
          <LegTable legs={candidate.candidate.legs} quotes={candidate.quotes} />
          <DetailFacts facts={[
            ['Underlying', formatted(candidate.underlying_price)], ['Reference', candidate.price_source ? words(candidate.price_source) : missing],
            ['Midpoint premium', cash(candidate.premium.midpoint, candidate.premium.currency)],
            ['Bid / ask premium', cash(candidate.premium.bid_ask, candidate.premium.currency)],
            ['Payoff', words(candidate.payoff.kind)], ['Breakevens', candidate.payoff.breakevens.map(formatted).join(', ') || missing],
            ['Net Δ', formatted(candidate.greeks.delta)], ['Net Γ', formatted(candidate.greeks.gamma)],
            ['Net Θ', formatted(candidate.greeks.theta)], ['Net vega', formatted(candidate.greeks.vega)], ['Net rho', formatted(candidate.greeks.rho)],
            ['Credit / width', pct(candidate.credit_on_width)], ['Historical move percentile', percentile(candidate.historical_move_percentile)]
          ]} />
        </>}
        {short && <>
          <LegTable legs={short.margin.order.candidate.legs} quotes={[short.quote]} />
          <DetailFacts facts={[
            ['Selected by', words(short.selection_method)], ['Reference price', formatted(short.selection_reference_price)],
            ['Reference source', short.selection_reference_source ? words(short.selection_reference_source) : missing],
            ['Maximum expiration loss', short.margin.loss_status === 'unbounded' ? 'Unbounded' : cash(short.margin.theoretical_maximum_loss, short.margin.transaction_currency)]
          ]} />
        </>}
        {edge && <DetailFacts facts={[
          ['Contract', `${edge.contract.series} · ${contractText(edge.contract)} · ${edge.contract.expiration}`],
          ['Net edge', formatted(edge.net_edge)], ['Hedge', edge.hedge ? contractText(edge.hedge.contract) : missing],
          ['Hedge bid/ask credit', formatted(edge.hedge?.bid_ask_credit)], ['Hedge model credit', formatted(edge.hedge?.model_credit)],
          ['Hedged net edge', formatted(edge.hedge?.net_edge)], ['Hedged max loss', formatted(edge.hedge?.max_loss)]
        ]} />}
        {ratio && <DetailFacts facts={[
          ['Put volume', formatted(ratio.put_volume)], ['Call volume', formatted(ratio.call_volume)],
          ['Put observations', `${ratio.observed_puts} of ${ratio.listed_puts}`], ['Call observations', `${ratio.observed_calls} of ${ratio.listed_calls}`]
        ]} />}
        {margin && <MarginDetails value={margin} brokers={brokers} />}
      </div>
    })}
    {issuesFor(row.result).length > 0 && <ul className="space-y-1 text-xs text-amber">{issuesFor(row.result).map(issue => <li key={issue}>{issue}</li>)}</ul>}
  </div>
}

const header = 'sticky top-0 z-10 border-b border-edge bg-panel px-2 py-1.5 font-medium text-muted'
const ticker = 'sticky left-0 z-[5] border-r border-edge bg-panel px-2 py-1.5 text-left'
const pageSize = 75

export function ScanResults({ results, setup, kind, brokers, selectedModes, side, initialRanking, resultLimit }: {
  results: InstrumentResult[]; setup: Setup; kind: ScanKind; brokers: string[]; selectedModes: string[]; side: string
  initialRanking: string; resultLimit: number | ''
}) {
  const rank = kind === 'margin' ? 'ticker' : initialRanking
  const [sort, setSort] = useState<Order>({
    id: rank, ascending: ['ticker', 'capital', 'ranking'].includes(rank)
  })
  const [filter, setFilter] = useState('')
  const [mode, setMode] = useState(kind === 'strategy' && selectedModes.length === 1 ? selectedModes[0] : '')
  const [grouped, setGrouped] = useState(kind === 'strategy')
  const [onePerTicker, setOnePerTicker] = useState(false)
  const [sortSide, setSortSide] = useState('P')
  const [minimum, setMinimum] = useState('')
  const [page, setPage] = useState(0)
  const [expanded, setExpanded] = useState<string>()
  const query = useDeferredValue(filter.trim().toLowerCase())
  const columns = useMemo(() => columnsFor(kind, mode, brokers, side), [kind, mode, brokers, side])
  const baseRows = useMemo(() => displayRows(results, setup, kind, mode, side), [results, setup, kind, mode, side])
  const selectedColumn = columns.find(column => column.id === sort.id)
  const failed = useMemo(() => {
    const catalog = new Map(setup.instruments.map(item => [item.key, item.symbol]))
    return results.flatMap(result => {
      const key = instrumentKey(result.instrument)
      const notes = issuesFor(result)
      return notes.length ? [{ key, symbol: catalog.get(key) ?? optionTicker(result.instrument.id)?.symbol ?? result.instrument.id, notes }]
        : !['ok', 'complete'].includes(result.status) ? [{ key, symbol: catalog.get(key) ?? optionTicker(result.instrument.id)?.symbol ?? result.instrument.id, notes: [words(result.status)] }] : []
    })
  }, [results, setup])
  const rows = useMemo(() => {
    const sorted = baseRows.filter(row => query.split(/\s+/).every(term => `${row.symbol} ${row.name} ${modeName(row.strategy)}`.toLowerCase().includes(term))
      && (minimum === '' || row.opportunities.some(item => valueOf(item)?.brokers.some(broker =>
        (numeric(broker.comparison.return_on_margin) ?? -Infinity) * 100 >= Number(minimum)))))
    const slot = kind === 'margin' && side === 'both' && sortSide === 'C' ? 1 : 0
    sorted.sort((a, b) => {
      if (sort.id === 'ticker') return compareValues(a.symbol, b.symbol, sort.ascending)
      if (selectedColumn) return compareValues(selectedColumn.value(a, a.opportunities[slot]), selectedColumn.value(b, b.opportunities[slot]), sort.ascending)
      return compareRank(a, b, selectedModes)
    })
    const tickers = new Set<string>()
    const selected = onePerTicker ? sorted.filter(row => {
      if (tickers.has(row.key)) return false
      tickers.add(row.key)
      return true
    }) : sorted
    const limited = resultLimit === '' || kind === 'margin' || mode === 'overpriced_options' || mode === 'put_call_ratio'
      ? selected : selected.slice(0, resultLimit)
    if (!grouped) return limited
    const groups = new Map<string, Row[]>()
    limited.forEach(row => {
      const entries = groups.get(row.key)
      if (entries) entries.push(row)
      else groups.set(row.key, [row])
    })
    return [...groups.values()].flat()
  }, [baseRows, query, minimum, kind, side, sortSide, sort, selectedColumn, selectedModes, grouped, onePerTicker, resultLimit, mode])
  const numberOfPages = Math.max(1, Math.ceil(rows.length / pageSize))
  const currentPage = Math.min(page, numberOfPages - 1)
  const visible = rows.slice(currentPage * pageSize, (currentPage + 1) * pageSize)
  const sortHeader = (id: string, label: string, className: string, group?: string, title?: string) =>
    <th scope="col" key={id} className={className} title={title}
      aria-sort={sort.id === id ? sort.ascending ? 'ascending' : 'descending' : 'none'}>
      <button type="button" className="text-inherit hover:text-accent-text" onClick={() => {
        setSort({ id, ascending: sort.id === id ? !sort.ascending : (id === 'ticker' || id === 'mode' || id === 'expiry' || id === 'dte') })
        setPage(0)
      }}>
        {group && <span className="block text-[10px] text-muted">{group}</span>}
        {label}{sort.id === id && <span aria-hidden="true"> {sort.ascending ? '↑' : '↓'}</span>}
      </button>
    </th>
  return <section className="min-w-0 space-y-2" aria-label="Scan results">
    <div className="flex flex-wrap items-end gap-2">
      <Field label="Filter results"><input className={input} type="search" value={filter}
        onChange={event => {
          setFilter(event.target.value)
          setPage(0)
        }} placeholder="Ticker, name or strategy" /></Field>
      {kind === 'strategy' && <>
        <Field label="Result view"><select className={input} value={mode} onChange={event => {
          setMode(event.target.value)
          setExpanded(undefined)
          setPage(0)
          setSort({ id: 'ranking', ascending: true })
        }}>
          <option value="">All strategy candidates</option>
          {selectedModes.map(id => <option value={id} key={id}>{modeName(id)}</option>)}
        </select></Field>
        <label className="flex items-center gap-1.5 pb-1 text-xs"><input type="checkbox" checked={grouped} disabled={onePerTicker}
          onChange={event => {
            setGrouped(event.target.checked)
            setPage(0)
          }} />Group by ticker</label>
        <label className="flex items-center gap-1.5 pb-1 text-xs"><input type="checkbox" checked={onePerTicker}
          onChange={event => {
            setOnePerTicker(event.target.checked)
            setPage(0)
          }} />One row per ticker</label>
        <button type="button" className={action} onClick={() => {
          setSort({ id: 'ranking', ascending: true })
          setPage(0)
        }}>Strategy rank</button>
      </>}
      {kind === 'margin' && side === 'both' && <Field label="Sort by side">
        <select className={input} value={sortSide} onChange={event => {
          setSortSide(event.target.value)
          setPage(0)
        }}>
          <option value="P">Put</option><option value="C">Call</option>
        </select></Field>}
      {brokers.length > 0 && <Field label="Min broker ROM (%)"><input className={`${input} w-24`} type="number" step="any"
        value={minimum} onChange={event => {
          setMinimum(event.target.value)
          setPage(0)
        }} /></Field>}
      <span className="ml-auto pb-1 text-xs text-muted">{rows.length}{rows.length !== baseRows.length ? ` of ${baseRows.length}` : ''} {kind === 'margin'
        ? baseRows.length === 1 ? 'ticker' : 'tickers' : baseRows.length === 1 ? 'result' : 'results'}</span>
    </div>
    {visible.length ? <div className="max-h-[65vh] overflow-auto rounded-md border border-edge bg-panel" role="region" aria-label="Scrollable options results" tabIndex={0}>
      <table className="w-full whitespace-nowrap text-xs">
        <thead><tr>
          {sortHeader('ticker', 'Ticker', `${header} left-0 z-20 border-r text-left`)}
          {columns.map(column => sortHeader(column.id, column.label, `${header} ${column.text ? 'text-left' : 'text-right'} ${column.group && column.label === 'Initial' ? 'border-l border-edge' : ''}`, column.group, column.title))}
        </tr></thead>
        <tbody>
          {visible.map((row, index) => {
            const showSymbol = !grouped || index === 0 || visible[index - 1].key !== row.key
            const open = expanded === row.id
            const detailId = `scan-detail-${index}`
            return <Fragment key={row.id}>
              <tr className={`border-b border-edge hover:bg-hover ${open ? 'bg-hover' : ''}`}>
                <th scope="row" className={ticker}>
                  <button type="button" className="inline-flex items-center gap-1 text-accent-text hover:underline"
                    aria-expanded={open} aria-label={`${open ? 'Hide' : 'Show'} ${row.symbol}${row.strategy ? ` ${modeName(row.strategy)}` : ''} details`}
                    aria-controls={open ? detailId : undefined} onClick={() => setExpanded(open ? undefined : row.id)}>
                    <span aria-hidden="true" className="w-2">{open ? '▾' : '▸'}</span>
                    {showSymbol ? row.symbol : <span className="sr-only">{row.symbol}</span>}
                  </button>
                  {!['ok', 'complete'].includes(row.result.status) && <span className="ml-1 font-normal text-amber" title={words(row.result.status)}>!</span>}
                </th>
                {columns.map(column => <td key={column.id}
                  className={`px-2 py-1 ${column.text ? 'text-left' : 'text-right font-mono tabular-nums'} ${column.group && column.label === 'Initial' ? 'border-l border-edge' : ''}`}>
                  {row.opportunities.map((item, slot) => <div key={slot} className={`min-h-4 ${slot ? 'border-t border-edge' : ''}`}>
                    {kind === 'margin' && column.id === 'side' && side === 'both'
                      ? <span className={item ? '' : 'text-muted'}>{sideName(slot === 0 ? 'P' : 'C')}</span>
                      : column.cell?.(row, item) ?? column.value(row, item) ?? missing}
                  </div>)}
                </td>)}
              </tr>
              {open && <tr id={detailId}><td colSpan={columns.length + 1} className="border-b border-edge bg-ink px-3 py-2">
                <div className="sticky left-0 w-[calc(100vw-4rem)] max-w-[52rem] whitespace-normal"><RowDetail row={row} brokers={brokers} /></div>
              </td></tr>}
            </Fragment>
          })}
        </tbody>
      </table>
    </div> : <p className="border-t border-edge py-2 text-sm text-muted">
      {baseRows.length ? 'No results match the current filters.' : 'No results in this view yet.'}
    </p>}
    {numberOfPages > 1 && <div className="flex items-center justify-end gap-2 text-xs text-muted">
      <span>Page {currentPage + 1} of {numberOfPages}</span>
      <button type="button" className={action} disabled={currentPage === 0} onClick={() => {
        setPage(currentPage - 1)
        setExpanded(undefined)
      }}>Previous</button>
      <button type="button" className={action} disabled={currentPage === numberOfPages - 1} onClick={() => {
        setPage(currentPage + 1)
        setExpanded(undefined)
      }}>Next</button>
    </div>}
    {failed.length > 0 && <details className="rounded-md border border-edge px-3 py-2 text-xs">
      <summary className="cursor-pointer text-amber">Collection & screening notes · {failed.length} tickers</summary>
      <ul className="mt-2 max-h-48 space-y-2 overflow-y-auto">{failed.map(row => <li key={row.key}>
        <strong>{row.symbol}</strong> <span className="text-muted">· {row.notes.join(' · ')}</span>
      </li>)}</ul>
    </details>}
  </section>
}
