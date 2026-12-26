import { useState } from 'react'
import { Link } from 'react-router-dom'
import { getJson } from '../../charts/data/adapters.ts'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { LoadingState } from '../../components/LoadingState.tsx'
import { ResearchChart } from '../../components/ResearchChart.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { field, link, MarketHistory, panel } from './MarketCharts.tsx'
import { changeColor, type MarketData, valueText } from './marketData.ts'

export const majorBreadthIndices = ['SPX', 'NDX', 'INDU', 'RUT'] as const
const windows = [20, 50, 200] as const

type Snapshot = { date: string; source: string; filed: string | null; kind: 'catalog' | 'etf' }
type Participation = { eligible: number; above: number; percent: number | null }
type Breadth = Record<`ma${typeof windows[number]}`, Participation> & {
  priced: number; comparable: number; advancing: number | null; declining: number | null
  unchanged: number | null; net_advances: number | null; new_highs: number | null; new_lows: number | null
  range_coverage: number; equal_return: number | null; benchmark_return: number | null
}
type Contribution = { id: string; symbol: string; name: string; weight: number; price_return: number; contribution: number }
type Concentration = {
  date: string | null; weighted: number; weight: number; top5: number | null; top10: number | null; effective_count: number | null
  covered: number; covered_weight: number; total: number | null; equal_return: number | null
  weighted_return: number | null; leaders: Contribution[]; laggards: Contribution[]
}
type History = {
  date: string; comparable: number; covered_sessions: number; ad_line: number | null; oscillator: number | null; summation: number | null
}
type IndexData = {
  symbol: string; fund: string; date: string | null; prior: string | null; expected: string; snapshot: Snapshot | null
  benchmark_session: string | null; latest_close_count: number | null; oscillator_warmup: number
  constituents: number; mapped: number; breadth: Breadth | null
  holdings_snapshot: Snapshot | null; holdings_count: number; history: History[]; concentration: Concentration | null
  equal_proxy: string | null; performance: MarketData['history']; historical_membership_verified: boolean
}

export function IndexBreadth({ fixed, choices }: { fixed?: string; choices?: Record<string, string> }) {
  const [selected, setSelected] = useState('SPX')
  const symbol = fixed ?? selected
  const { data, loading, error } = useApi(signal => getJson<IndexData>(
    `${import.meta.env.BASE_URL}api/equities/index-breadth?symbol=${encodeURIComponent(symbol)}`, signal
  ), [symbol])

  return <section id="index-breadth" className="space-y-4" aria-labelledby="index-breadth-title">
    <div className={panel}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h2 id="index-breadth-title" className="font-semibold text-white">Index proxy breadth and concentration</h2>
        {!fixed && choices && <label className="flex items-center gap-2 text-sm text-muted">
          Universe
          <select className={field} value={symbol} onChange={event => setSelected(event.target.value)}>
            {Object.entries(choices).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          </select>
        </label>}
      </div>
      {loading && <LoadingState compact label="Loading constituent analytics…" />}
      {error && <p className="mt-2 text-sm text-negative" role="alert">{error}</p>}
      {!loading && !error && data?.symbol === symbol && <SnapshotBreadth data={data} />}
    </div>
    {!loading && !error && data?.symbol === symbol && <>
      {data.equal_proxy && <MarketHistory key={symbol} title="Equal-weight versus cap-weight ETF performance"
        note={`${data.equal_proxy} and ${data.fund} split-adjusted price returns on shared trading sessions. Dividend distributions are excluded.`}
        history={data.performance} symbols={[data.equal_proxy, data.fund]} />}
      <HoldingsConcentration data={data} />
      <CohortHistory data={data} />
    </>}
  </section>
}

function SnapshotBreadth({ data }: { data: IndexData }) {
  const { snapshot, fund, breadth: point, date, prior, expected, benchmark_session: benchmark,
    constituents, latest_close_count: latestCloses, concentration, holdings_snapshot: holdings } = data
  if (!snapshot) return <p className="mt-2 text-sm text-muted">A constituent snapshot for {fund} is pending.</p>
  return <>
    <p className="mt-2 text-sm font-medium">
      {point && point.comparable === constituents ? 'Full price coverage of the dated proxy' : 'Partial-universe breadth'}
    </p>
    <p className="mt-1 text-xs text-muted">
      {snapshot.kind === 'catalog' ? 'IVV constituent catalog proxy' : `Archived ${fund} holdings proxy`}
      {' · '}{snapshot.date}{snapshot.filed && ` · Filed ${snapshot.filed}`}.
      Complete index breadth requires verified index membership and prices.
    </p>
    <p className="mt-1 text-xs text-muted">
      {constituents} proxy constituents · {data.mapped} mapped to the catalog · {constituents - data.mapped} unmapped.
      {' '}Latest expected session {expected}. Latest {fund} close {benchmark ?? 'unavailable'}.
    </p>
    {benchmark !== date && latestCloses !== null && <p className="mt-1 text-xs text-amber">
      {latestCloses} of {constituents} constituents have a close on {benchmark}. No comparable breadth for that session.
    </p>}
    {point ? <>
      <p className="mt-2 text-sm">
        Latest comparable session {date} versus {prior} · {point.comparable} of {constituents} with returns
      </p>
      <p className="mt-1 text-xs text-muted">
        {constituents - point.priced} lack a close on {date}. {constituents - point.comparable} lack a usable pair of closes.
      </p>
      <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Metric label={`Covered ${fund} weight (index proxy)`}
          value={concentration?.date && concentration.weighted ? valueText(concentration.covered_weight, 'level') : '—'}
          detail={concentration?.date && holdings
            ? `${concentration.covered} of ${data.holdings_count} holdings with both a weight and return · ${holdings.date} report`
            : 'Dated holdings weights unavailable for this comparison'} />
        <Metric label="Advancing" value={valueText(point.advancing)} />
        <Metric label="Declining" value={valueText(point.declining)} />
        <Metric label="Unchanged" value={valueText(point.unchanged)} />
        <Metric label="Net advances" value={valueText(point.net_advances)} />
        {windows.map(window => {
          const ma = point[`ma${window}`]
          return <Metric key={window} label={`Above ${window}-day SMA`} value={valueText(ma.percent, 'level')}
            detail={`${ma.above} of ${ma.eligible} eligible`} />
        })}
        <Metric label="New 52-week highs / lows" value={`${valueText(point.new_highs)} / ${valueText(point.new_lows)}`}
          detail={`${point.range_coverage} eligible`} />
        <Metric label="Equal-weight sample return" value={valueText(point.equal_return, 'percent')} />
        <Metric label={`${fund} price return`} value={valueText(point.benchmark_return, 'percent')} />
      </dl>
      <p className="mt-3 text-xs text-muted">
        Breadth uses split-adjusted closes. Moving averages require all sessions in each window.
        New highs and lows are strict closing-price breaks of the previous 252 trading sessions.
        The equal-weight return averages the securities with both session closes.
      </p>
    </> : <p className="mt-2 text-sm text-muted">No session pair has comparable benchmark and constituent closes since the snapshot became available.</p>}
  </>
}

function Metric({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return <div>
    <dt className="text-xs text-muted">{label}</dt>
    <dd className="mt-1 font-mono text-lg text-white">{value}</dd>
    {detail && <dd className="text-xs text-muted">{detail}</dd>}
  </div>
}

function HoldingsConcentration({ data }: { data: IndexData }) {
  const { concentration: row, fund, holdings_snapshot: snapshot, holdings_count: count } = data
  if (!row || !snapshot) return <section className={panel}>
    <h3 className="font-semibold text-white">Holdings concentration and contributions</h3>
    <p className="mt-2 text-sm text-muted">A filed {fund} holdings report is pending.</p>
  </section>
  const contributions = [...row.leaders, ...row.laggards]
  return <section className={panel}>
    <h3 className="font-semibold text-white">Holdings concentration and contributions</h3>
    <p className="mt-1 text-xs text-muted">
      <Link className={link} to={`/equities/etfs/${fund}`}>{fund} holdings</Link>
      {' · '}{snapshot.date} · Filed {snapshot.filed} · ETF proxy for the selected universe
    </p>
    <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
      <Metric label="Top 5 weight" value={valueText(row.top5, 'level')} />
      <Metric label="Top 10 weight" value={valueText(row.top10, 'level')} />
      <Metric label="Effective equity holdings" value={valueText(row.effective_count)} />
      <Metric label="Reported equity weight" value={row.weighted ? valueText(row.weight, 'level') : '—'} detail={`${row.weighted} of ${count} holdings weighted`} />
    </dl>
    <p className="mt-3 text-xs text-muted">
      Weights are percentages of fund net assets. Effective holdings is the inverse sum of squared equity weights
      after rescaling the weighted equity positions to 100%.
    </p>
    <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
      <Metric label="Covered contribution" value={valueText(row.total, 'points')} />
      <Metric label="Equal-weight return, covered holdings" value={valueText(row.equal_return, 'percent')} />
      <Metric label="Snapshot-weighted return, covered holdings" value={valueText(row.weighted_return, 'percent')} />
    </dl>
    <p className="mt-3 text-xs text-muted">
      {row.date && `Coverage and contributions use ${row.date} returns and the disclosed ${fund} fund weights. `}
      {data.snapshot?.kind === 'catalog' && 'The IVV catalog contains constituent identities only. '}
      The two covered-holdings returns use the same securities.
    </p>
    {contributions.length > 0 && <div className="mt-3 overflow-x-auto">
      <table className="w-full whitespace-nowrap text-left text-sm">
        <caption className="sr-only">Largest positive and negative snapshot-weighted contributions</caption>
        <thead className="border-b border-edge text-xs text-muted"><tr>
          <th scope="col" className="py-2">Holding</th>
          <th scope="col" className="px-3 py-2 text-right">Fund weight</th>
          <th scope="col" className="px-3 py-2 text-right">Price return</th>
          <th scope="col" className="px-3 py-2 text-right">Contribution</th>
        </tr></thead>
        <tbody>{contributions.map(holding => <tr key={holding.id} className="border-b border-edge last:border-0">
          <th scope="row" className="py-2 font-medium" title={holding.name}>
            <Link className={link} to={`/equities/instruments/${holding.id}`}>{holding.symbol}</Link>
          </th>
          <td className="px-3 py-2 text-right font-mono">{valueText(holding.weight, 'level')}</td>
          <td className="px-3 py-2 text-right font-mono">{valueText(holding.price_return, 'percent')}</td>
          <td className={`px-3 py-2 text-right font-mono ${changeColor(holding.contribution)}`}>{valueText(holding.contribution, 'points')}</td>
        </tr>)}</tbody>
      </table>
    </div>}
  </section>
}

function CohortHistory({ data }: { data: IndexData }) {
  const { history, holdings_snapshot: snapshot, holdings_count: count, fund, oscillator_warmup: warmup } = data
  const latest = history.at(-1)
  const latestComparable = history.filter(row => count > 0 && row.comparable === count).at(-1)
  const value = (row: History, key: 'ad_line' | 'oscillator' | 'summation') =>
    count > 0 && row.comparable === count && row.covered_sessions >= (key === 'ad_line' ? 1 : warmup)
      && Number.isFinite(row[key]) ? row[key] : null
  const oscillatorReady = history.some(row => value(row, 'oscillator') !== null && value(row, 'summation') !== null)
  const series = (key: 'ad_line' | 'oscillator' | 'summation', title: string): SeriesDataset => ({
    kind: 'series',
    meta: { id: key, title, source: `${fund} SEC holdings and archived closes`, unit: 'issues', frequency: 'daily', timeBasis: 'period' },
    time: history.map(row => Date.parse(row.date)),
    value: history.map(row => value(row, key)),
  })
  return <section className={panel}>
    <h3 className="font-semibold text-white">Fixed holdings cohort history</h3>
    {!data.historical_membership_verified && <p className="mt-1 text-xs text-muted">
      Verified daily index membership is unavailable. The charts track a fixed {fund} holdings cohort from the first trading
      session after publication where coverage permits.
    </p>}
    {snapshot && <p className="mt-1 text-xs text-muted">
      Report date {snapshot.date} · Filed {snapshot.filed}
      {latest && ` · ${latest.comparable} of ${count} comparable on ${latest.date} · ${latest.covered_sessions} consecutive fully covered sessions`}
      {latestComparable && ` · Last fully comparable session ${latestComparable.date}`}
    </p>}
    <p className="mt-1 text-xs text-muted">
      Gaps in full-cohort close coverage reset the cumulative A/D line and EMA state.
      The McClellan oscillator subtracts the 39-session EMA from the 19-session EMA of net advances.
      The summation starts with the first oscillator after {warmup} consecutive fully covered sessions.
    </p>
    {history.some(row => value(row, 'ad_line') !== null)
      ? <ResearchChart title="Cumulative advance/decline line" datasets={[series('ad_line', 'A/D line')]} />
      : <p className="mt-3 text-sm text-muted">Cumulative A/D is pending full coverage for a post-filing session.</p>}
    {oscillatorReady
      ? <div className="grid gap-4 xl:grid-cols-2">
        <ResearchChart title="McClellan oscillator" datasets={[series('oscillator', 'Oscillator')]} />
        <ResearchChart title="McClellan summation" datasets={[series('summation', 'Summation')]} />
      </div>
      : <p className="mt-2 text-sm text-muted">McClellan indicators require {warmup} consecutive fully covered sessions.</p>}
  </section>
}
