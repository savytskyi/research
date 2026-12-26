import { requestCollectionUpdate } from './data.ts'
import { useMemo, useState } from 'react'
import { ComparisonChart, type ComparisonSpec } from '@savytskyi/charts/views/ComparisonChart'
import { seriesColor } from '@savytskyi/charts/core/theme'
import { formatTimeLabel } from '@savytskyi/charts/core/time'
import { LoadingState } from '../../components/LoadingState.tsx'
import { MultiInstrumentSelector } from '../../components/MultiInstrumentSelector.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { EquityTable, sortRows, type Sort } from './EquityTable.tsx'
import { button, field, panel } from './MarketCharts.tsx'
import { loadVolatility, valueText, type VolatilityData, type VolatilityPoint, type VolatilityRow } from './marketData.ts'

const monitorColumns = ['sector', 'iv_date', 'iv', 'iv_percentile', 'iv_rank', 'iv_high', 'iv_low',
  'change_1d', 'change_5d', 'change_20d', 'rv20', 'rv30', 'iv_rv', 'vrp', 'iv_observations']

function Coverage({ row, expected }: { row: VolatilityRow; expected: string }) {
  const summary = row.volatility
  return <li className="text-sm text-muted">
    <strong className="text-white">{row.symbol}</strong>{' · '}
    {summary ? <>
      {summary.observations} IV observations from {summary.first} to {summary.date}
      {summary.date < expected && ` · behind latest completed session ${expected}`}
      {' · '}percentile {summary.percentile_count}/{summary.percentile_days}, rank {summary.rank_count}/{summary.rank_days}
      {' · '}RV20 {summary.rv20_count}/20, RV30 {summary.rv30_count}/30
      {(summary.percentile_count < summary.percentile_days || summary.rank_count < summary.rank_days || summary.rv30_count < 30) &&
        ' · insufficient history'}
      {summary.rank_count === summary.rank_days && summary.iv_rank === null && ' · no IV range'}
    </> : <>0 IV observations · {row.collection?.reason ?? (row.collection?.status === 'empty' ? 'IBKR returned no daily IV' : 'awaiting collection')}</>}
  </li>
}

type ChartField = 'iv' | 'rv20' | 'rv30' | 'iv_percentile' | 'iv_rank'
const chartLabels: Record<ChartField, string> = {
  iv: 'IV', rv20: 'RV 20D', rv30: 'RV 30D', iv_percentile: 'IV percentile', iv_rank: 'IV rank'
}

function VolatilityChart({ data, title, fields, days }: {
  data: VolatilityData; title: string; fields: ChartField[]; days: number
}) {
  const from = Date.parse(data.expected) - days * 86_400_000
  const spec = useMemo<ComparisonSpec>(() => ({
    axis: 'time',
    formatTime: ms => formatTimeLabel(ms, 'daily', 'period'),
    series: data.instruments.flatMap((row, i) => fields.flatMap((metric, j) => {
      const points: VolatilityPoint[] = (data.history[row.id] ?? []).filter(point => Date.parse(point.date) >= from)
      if (points.filter(point => point[metric] != null).length < 2) return []
      return [{
        id: `${row.id}-${metric}`, label: `${row.symbol} ${chartLabels[metric]}`, axis: 'left', kind: 'line', unit: '%',
        color: seriesColor(i * fields.length + j), width: 1.75,
        data: {
          time: BigInt64Array.from(points.map(point => BigInt(Date.parse(point.date)))),
          value: Float64Array.from(points.map(point => point[metric] ?? 0)),
          present: Uint8Array.from(points.map(point => Number(point[metric] != null)))
        },
        formatValue: value => valueText(value, 'level')
      }]
    }))
  }), [data, fields, from])
  return <section className={panel}>
    <h2 className="mb-3 font-semibold text-white">{title}</h2>
    {spec.series.length ? <ComparisonChart spec={spec} height={260} ariaLabel={title} /> :
      <p className="text-sm text-muted">Insufficient daily observations in this range.</p>}
  </section>
}

function VolatilityCharts({ data }: { data: VolatilityData }) {
  const [days, setDays] = useState(365)
  return <>
    <label className="flex items-center gap-2 text-xs text-muted">Chart range
      <select className={field} value={days} onChange={event => setDays(Number(event.target.value))}>
        <option value={90}>3 months</option><option value={365}>1 year</option>
        <option value={730}>2 years</option><option value={Infinity}>All collected history</option>
      </select>
    </label>
    <VolatilityChart data={data} days={days} title="Implied and realized volatility" fields={['iv', 'rv20', 'rv30']} />
    <VolatilityChart data={data} days={days} title="IV percentile" fields={['iv_percentile']} />
    <VolatilityChart data={data} days={days} title="IV rank" fields={['iv_rank']} />
  </>
}

export function InstrumentVolatility({ id }: { id: string }) {
  const [revision, setRevision] = useState(0)
  const [notice, setNotice] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const { data, error, loading } = useApi((signal) => loadVolatility([id], undefined, undefined, signal), [id], { refreshKey: revision })
  const row = data?.instruments.find(item => item.id === id)

  async function refresh() {
    setRefreshing(true)
    setNotice('')
    try {
      const { result } = await requestCollectionUpdate({ id, action: 'volatility' })
      setNotice(result.reason ?? result.error ?? `IBKR collection ${result.status}.`)
      setRevision(value => value + 1)
    } catch {
      setNotice('IBKR history request failed.')
    } finally {
      setRefreshing(false)
    }
  }

  return <section className="my-4 grid gap-3" aria-label="Underlying volatility">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="font-semibold text-white">Underlying volatility</h2>
      <button className={button} type="button" disabled={refreshing} onClick={refresh}>
        {refreshing ? 'Requesting history…' : 'Request IV history'}
      </button>
    </div>
    {notice && <p className="text-sm text-muted" role="status">{notice}</p>}
    {error && <p className="text-sm text-negative" role="alert">{error}</p>}
    {loading && !row && <LoadingState compact label="Loading volatility…" />}
    {row && data && <>
      <EquityTable rows={[row]} visible={monitorColumns} />
      <ul><Coverage row={row} expected={data.expected} /></ul>
      {row.volatility && <VolatilityCharts data={data} />}
    </>}
  </section>
}

export default function Volatility() {
  const [sort, setSort] = useState<Sort>({ id: 'iv', ascending: false })
  const [category, setCategory] = useState('')
  const [sector, setSector] = useState('')
  const [percentile, setPercentile] = useState(252)
  const [rank, setRank] = useState(252)
  const [selected, setSelected] = useState<string[]>(['ibkr-756733'])
  const [comparisonLimit, setComparisonLimit] = useState(false)
  const monitor = useApi((signal) => loadVolatility([], percentile, rank, signal), [percentile, rank])
  const comparison = useApi((signal) => selected.length ? loadVolatility(selected, percentile, rank, signal) : Promise.resolve(null),
    [selected.join(','), percentile, rank])
  const rows = monitor.data?.instruments ?? []
  const filtered = sortRows(rows.filter(row => (!category || row.category === category) && (!sector || row.sector === sector)), sort)
  const categories = [...new Set(rows.map(row => row.category))].sort()
  const sectors = [...new Set(rows.flatMap(row => row.sector ?? []))].sort()

  const filter = (label: string, value: string, setValue: (value: string) => void, options: string[]) =>
    <label className="grid gap-1 text-xs text-muted">{label}
      <select className={field} value={value} onChange={event => setValue(event.target.value)}>
        <option value="">All</option>{options.map(option => <option key={option}>{option}</option>)}
      </select>
    </label>
  const lookback = (label: string, value: number, setValue: (value: number) => void) =>
    <label className="grid gap-1 text-xs text-muted">{label}
      <select className={field} value={value} onChange={event => setValue(Number(event.target.value))}>
        {[20, 63, 126, 252, 504].map(sessions => <option key={sessions} value={sessions}>{sessions} sessions</option>)}
      </select>
    </label>

  return <>
    <PageHeader
      eyebrow="Equities"
      title="Volatility"
      subtitle="Daily IBKR underlying implied volatility and trailing realized volatility from adjusted closes."
    />
    <div className="grid gap-4">
      <div className="flex flex-wrap gap-3">
        {filter('Asset category', category, setCategory, categories)}
        {filter('Sector', sector, setSector, sectors)}
        {lookback('IV percentile lookback', percentile, setPercentile)}
        {lookback('IV rank lookback', rank, setRank)}
      </div>
      {(monitor.error || comparison.error) && <p className="text-sm text-negative" role="alert">{monitor.error ?? comparison.error}</p>}
      {monitor.loading && !monitor.data && <LoadingState compact label="Loading the volatility monitor…" />}
      {monitor.data && <>
        <EquityTable rows={filtered} visible={monitorColumns} sort={sort}
          onSort={id => setSort({ id, ascending: id === sort.id ? !sort.ascending : id === 'symbol' || id === 'sector' })} />
        {filtered.length ? <details className={panel}>
          <summary className="cursor-pointer">Observation counts and collection status</summary>
          <ul className="mt-2 grid gap-1">{filtered.map(row => <Coverage key={row.id} row={row} expected={monitor.data!.expected} />)}</ul>
        </details> : <p className="text-sm text-muted">No instruments match these filters.</p>}
        <fieldset className={panel}>
          <legend className="px-1 text-sm font-semibold">Compare up to five instruments</legend>
          <MultiInstrumentSelector catalog={rows.map(row => ({ ...row, key: row.id }))} selected={selected}
            onAdd={added => {
              const next = [...new Set([...selected, ...added.map(row => row.key)])]
              setComparisonLimit(next.length > 5)
              setSelected(next.slice(0, 5))
            }}
            onRemove={keys => {
              setSelected(selected.filter(id => !keys.includes(id)))
              setComparisonLimit(false)
            }} />
          {comparisonLimit && <p className="mt-2 text-xs text-amber" role="status">Comparison is limited to five instruments.</p>}
        </fieldset>
      </>}
      {comparison.loading && selected.length > 0 && <LoadingState compact label="Loading volatility history…" />}
      {!!selected.length && comparison.data && <VolatilityCharts data={comparison.data} />}
      <p className="text-xs text-muted">Percentile is the share of prior closes below the current IV. Rank uses the
        highest and lowest IV closes in its window. Realized volatility uses annualized daily log returns.
        Volatility risk premium is shown as IV minus 30-session RV in percentage points.</p>
    </div>
  </>
}
