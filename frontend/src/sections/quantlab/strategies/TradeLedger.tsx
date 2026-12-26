import { useMemo, useState } from 'react'
import { OhlcvChart } from '@savytskyi/charts/views/OhlcvChart'
import { ContentPanel } from '../../../components/ContentPanel'
import { ErrorState, LoadingState, NoData } from '../../../components/LoadingState'
import { button, link } from '../../../components/ResearchControls'
import { useApi } from '../../../hooks/useApi'
import { downloadCsv } from '../../../lib/download.ts'
import { postJson } from '../../../lib/http.ts'
import { number, utc, type SignalDefinition } from '../../../lib/quantlabResearch.ts'
import { conditionText, exitReason, leavesOf, pricesApi, tradesCsv, type BacktestResult, type Evidence, type Group, type Trade } from '../../../lib/quantlabStrategies.ts'
import { DataTable } from '../research/DataTable'
import { barsDataset, type PriceBars, type PriceMark } from '../research/priceBars.ts'

const size = 25
const price = (value: number | null) => value === null ? '—' : value.toLocaleString('en-US', { maximumSignificantDigits: 8 })
const result = (value: number, digits: number) => <span className={value > 0 ? 'text-positive' : value < 0 ? 'text-negative' : ''}>{number(value, digits, true)}</span>

function Conditions({ title, rules, evidence, signals, timeframe }: {
  title: string; rules: Group | null | undefined; evidence: Evidence[] | null; signals: Map<string, SignalDefinition>; timeframe: string
}) {
  const conditions = leavesOf(rules)
  if (!evidence || !conditions.length) return null
  return <div className="min-w-0 flex-1 basis-72">
    <h4 className="text-xs font-medium text-foreground">{title}</h4>
    <ul className="space-y-1 text-xs text-muted">{conditions.map((item, i) => {
      const seen = evidence[i]
      const state = !seen || seen.holds === null ? 'unknown' : seen.holds ? 'true' : 'false'
      return <li key={i}><span className={state === 'true' ? 'text-positive' : state === 'false' ? 'text-muted' : 'text-amber'}>{state}</span> · {conditionText(item, signals, timeframe)}
        {seen?.value == null ? '' : ` · value ${price(seen.value)}`}{seen?.computed ? ` · known ${utc(seen.computed)}` : ''}</li>
    })}</ul>
  </div>
}

function TradeDetail({ run, trade, signals, name, onClose }: { run: BacktestResult; trade: Trade; signals: Map<string, SignalDefinition>; name: string; onClose: () => void }) {
  const { config } = run
  const { data, error, loading } = useApi(signal => postJson<PriceBars>(pricesApi, {
    instrument: config.instrument, timeframe: config.price_timeframe, at: trade.entry_time, to: trade.exit_bar_start, bars: 40,
    availability: config.availability, as_of: config.as_of,
  }, { signal }), [run.id, trade.number])
  const chart = useMemo(() => {
    const marks: PriceMark[] = [
      { at: trade.entry_time, label: 'Entry', detail: `${trade.side} ${trade.units} at ${price(trade.entry_price)}` },
      ...trade.rolls.map(roll => ({ at: roll.time, label: 'Roll', detail: `${roll.from_contract} at ${price(roll.sold_or_bought)}, ${roll.to_contract} at ${price(roll.reopened)}` })),
      { at: trade.exit_bar_start, label: 'Exit', detail: `${exitReason(trade.reason)} at ${price(trade.exit_price)}` },
    ]
    return data && barsDataset(data, `${name}, trade ${trade.number}`, marks)
  }, [data, name, trade])
  const facts = [
    `${trade.side === 'long' ? 'Long' : 'Short'} ${trade.units.toLocaleString('en-US', { maximumFractionDigits: 8 })}`,
    trade.stop === null ? '' : `last stop ${price(trade.stop)}`, trade.target === null ? '' : `last target ${price(trade.target)}`,
    `gross ${number(trade.gross, 2, true)}`, `slippage ${number(trade.slippage)}`, `commission ${number(trade.commission)}`,
    trade.funding ? `funding ${trade.funding > 0 ? 'paid' : 'received'} ${number(Math.abs(trade.funding))}` : '',
    trade.funding_known === false ? 'funding settlements are missing, so this cost is incomplete' : '',
    trade.size_reduced ? 'size reduced by the exposure limit' : '',
    trade.same_bar === 'assumed_stop' ? 'stop and target were touched in one bar, the stop is assumed' : trade.same_bar ? 'finer bars ordered the stop and target' : '',
    trade.exit_inside_bar ? 'exit inside the marked bar' : '', trade.unobserved_hours ? `${number(trade.unobserved_hours, 1)} hours without prices` : '',
  ].filter(Boolean)
  return <section aria-label={`Trade ${trade.number}`} className="space-y-2 rounded-panel border border-edge p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-medium text-foreground">Trade {trade.number}: {utc(trade.entry_time)} to {utc(trade.exit_time)} UTC</h3>
      <button type="button" className={button} onClick={onClose}>Close trade</button>
    </div>
    <p className="text-xs text-muted">{facts.join(' · ')}</p>
    {error ? <ErrorState message={error} /> : null}
    {loading ? <LoadingState compact label="Loading prices…" /> : null}
    {chart?.time.length ? <OhlcvChart data={chart} height={320} legend={name} /> : null}
    {trade.rolls.length ? <p className="text-xs text-muted">Prices step where the contract changes. Those steps are not part of the profit or loss.</p> : null}
    <div className="flex flex-wrap gap-4">
      <Conditions title="Conditions at entry" rules={config[trade.side]?.entry} evidence={trade.entry_conditions} signals={signals} timeframe={config.timeframe} />
      <Conditions title="Conditions at exit" rules={config[trade.side]?.exit} evidence={trade.exit_conditions} signals={signals} timeframe={config.timeframe} />
    </div>
  </section>
}

export function TradeLedger({ run, signals, name }: { run: BacktestResult; signals: Map<string, SignalDefinition>; name: string }) {
  const [page, setPage] = useState(0)
  const [chosen, setChosen] = useState<number>()
  const { trades, config } = run
  const trade = trades.find(item => item.number === chosen)
  const cut = config.out_of_sample_from ? Date.parse(config.out_of_sample_from) : null
  const contracts = trades.some(item => item.entry_contract)
  return <ContentPanel title="Trades" subtitle={`${trades.length.toLocaleString('en-US')} trades in ${run.terms.currency}. Times are UTC. Choose a trade to see its prices and conditions.`}
    actions={trades.length ? <button type="button" className={button} onClick={() => downloadCsv(`trades-${run.id.slice(0, 12)}`, tradesCsv(run, signals))}>Export trades (CSV)</button> : null}>
    {trade ? <TradeDetail key={trade.number} run={run} trade={trade} signals={signals} name={name} onClose={() => setChosen(undefined)} /> : null}
    {trades.length ? <DataTable label="Trade ledger" selected={String(chosen)} onRow={key => setChosen(Number(key))} columns={[
      { label: '#', text: true }, { label: 'Side', text: true }, ...(cut === null ? [] : [{ label: 'Period', text: true }]), { label: 'Entry', text: true }, { label: 'Price' }, { label: 'Exit', text: true }, { label: 'Price' },
      ...(contracts ? [{ label: 'Contract', text: true }] : []), { label: 'Units' }, { label: 'Exit by', text: true }, { label: 'Bars' }, { label: 'Costs' }, { label: 'Net' }, { label: 'Return' },
    ]} rows={trades.slice(page * size, (page + 1) * size).map(item => ({ key: String(item.number), cells: [
      <button type="button" className="text-accent-text hover:underline" aria-label={`Show trade ${item.number}`}>{item.number}</button>, item.side,
      ...(cut === null ? [] : [Date.parse(item.entry_time) < cut ? 'In sample' : 'Out of sample']), utc(item.entry_time), price(item.entry_price), utc(item.exit_time), price(item.exit_price),
      ...(contracts ? [item.rolls.length ? `${item.entry_contract} → ${item.exit_contract}` : item.entry_contract] : []),
      item.units.toLocaleString('en-US', { maximumFractionDigits: 6 }), exitReason(item.reason), item.bars, number(item.slippage + item.commission + (item.funding ?? 0)), result(item.net, 2), <>{result(item.return_pct, 2)}%</>,
    ] }))} /> : <NoData label="The conditions opened no position in this range." />}
    {trades.length > size ? <div className="flex items-center justify-end gap-3 text-xs text-muted">
      <button type="button" className={link} disabled={!page} onClick={() => setPage(page - 1)}>Previous</button>
      {page * size + 1}–{Math.min(trades.length, (page + 1) * size)} of {trades.length}
      <button type="button" className={link} disabled={(page + 1) * size >= trades.length} onClick={() => setPage(page + 1)}>Next</button>
    </div> : null}
  </ContentPanel>
}
