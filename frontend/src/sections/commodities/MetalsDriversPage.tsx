import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { getJson } from '../../charts/data/adapters'
import { PageHeader } from '../../components/PageHeader'
import { TimeSeriesChart } from '../../components/TimeSeriesChart'
import { useApi } from '../../hooks/useApi'
import type { TimePoint } from '../../../shared/types/data'
import { monthlyComparison, ratioDistribution, rollingCorrelation } from './metalsRelationships'
import { fixed } from '../../lib/numbers'

type Metal = 'gold' | 'silver'
type Factor = { id: string; code: string; name: string; unit: string; latestObservation: string | null; derived: boolean; points: TimePoint[] }
type Relationships = Record<Metal, TimePoint[]> & { factors: Factor[] }

const optionsStyle = 'ml-2 rounded border border-edge bg-panel p-1 text-white'
const linkStyle = 'text-accent-text hover:underline'
const worldBank = 'https://www.worldbank.org/en/research/commodity-markets'

export default function MetalsDriversPage({ metal }: { metal: Metal }) {
  const [factorId, setFactorId] = useState('real')
  const [window, setWindow] = useState(24)
  const [ratioYears, setRatioYears] = useState(0)
  const { data, loading, error } = useApi((signal) => getJson<Relationships>(`/api/commodities/${metal}/relationships`, signal), [metal])
  const name = metal === 'gold' ? 'Gold' : 'Silver'
  const fund = metal === 'gold' ? 'GLD' : 'SLV'
  const factor = data?.factors.find(item => item.id === factorId)
  const history = useMemo(() => monthlyComparison(data?.[metal] ?? [], factor?.points ?? []), [data, metal, factor])
  const correlation = useMemo(() => rollingCorrelation(history, window, factor?.unit === 'index'), [history, window, factor])
  const ratio = useMemo(() => {
    const rows = monthlyComparison(data?.gold ?? [], data?.silver ?? [])
    const latest = rows.filter(row => row.metal != null && row.driver != null && row.metal > 0 && row.driver > 0).at(-1)
    if (!ratioYears || !latest) return ratioDistribution(rows)
    const start = new Date(latest.date)
    start.setUTCMonth(start.getUTCMonth() - ratioYears * 12 + 1)
    return ratioDistribution(rows.filter(row => row.date >= start.toISOString().slice(0, 10)))
  }, [data, ratioYears])

  const lastPair = history.filter(point => point.metal != null && point.driver != null).at(-1)
  const lastCorrelation = correlation.filter(point => point.value != null).at(-1)
  const firstRatio = ratio.history.find(point => point.value != null)
  const status = loading ? 'loading' : error ? 'error' : 'ready'
  return <div className="space-y-4">
    <PageHeader eyebrow={`Commodities · ${name}`} title={`${name} macro drivers`}
      subtitle="Compare monthly benchmarks with U.S. yields, breakeven inflation and the broad dollar."
      sources={['world_bank_pink_sheet', 'us_macro']} />
    <nav aria-label="Related research" className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
      <Link to="/macro/monetary-policy" className={linkStyle}>Fed decisions and futures-implied rates</Link>
      <Link to={`/equities/etfs/${fund}?view=holdings`} className={linkStyle}>{fund} bullion holdings</Link>
      <Link to={`/equities/etfs/${fund}?view=history`} className={linkStyle}>{fund} fund history</Link>
    </nav>
    <ChartFrame title={`${name} and U.S. macro drivers`}
      subtitle="World Bank monthly benchmark and monthly averages of available Board and Treasury-derived daily observations. Dates show observation months."
      status={status} error={error ?? undefined} empty={!lastPair}
      emptyLabel="There are no months with observations for both series."
      toolbar={data && <label className="text-xs text-muted">Compare with
        <select value={factorId} onChange={event => setFactorId(event.target.value)} className={optionsStyle}>
          {data.factors.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
      </label>}>
      <TimeSeriesChart data={history} unit="USD/troy oz" rightUnit={factor?.unit}
        series={[{ key: 'metal', name: `${name} benchmark`, color: '#fbbf24' },
          { key: 'driver', name: factor?.name ?? 'Driver', color: '#67e8f9', yAxisId: 'right' }]}
        height={325} showBrush numericTimeAxis lineType="linear" />
      {lastPair && factor && <p className="px-3 text-xs text-muted">
        Latest paired month {lastPair.date.slice(0, 7)} · Latest daily observation used in the macro series {factor.latestObservation}
        {factor.derived && ' · Breakeven calculated from same-day nominal and real yields'}
      </p>}
      <div className="flex gap-3 px-3 text-xs">
        <a className={linkStyle} href={worldBank}>World Bank Pink Sheet</a>
        {factor && <a
          className={linkStyle}
          href={factor.derived ? 'https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics' : factor.code === 'DTWEXBGS' ? 'https://www.federalreserve.gov/releases/h10/' : 'https://www.federalreserve.gov/releases/h15/'}
        >
          {factor.derived ? 'Treasury yield methodology' : `${factor.code} · Federal Reserve Board`}
        </a>}
      </div>
    </ChartFrame>
    <ChartFrame
      title="Rolling correlation"
      subtitle={`Pearson r over ${window} consecutive monthly changes. ${name} and dollar use percentage changes. Yields and breakevens use percentage-point changes.`}
      status={status}
      error={error ?? undefined}
      empty={!lastCorrelation}
      emptyLabel="This driver has insufficient consecutive monthly changes or no variation within the window."
      toolbar={<label className="text-xs text-muted">Window
        <select className={optionsStyle} value={window} onChange={event => setWindow(Number(event.target.value))}>
          <option value={12}>12 months</option><option value={24}>24 months</option><option value={60}>60 months</option>
        </select>
      </label>}
    >
      <TimeSeriesChart data={correlation} unit=""
        series={[{ key: 'value', name: 'Correlation', color: '#67e8f9' }]}
        height={270} showBrush numericTimeAxis lineType="linear" zeroLine />
      {lastCorrelation && <p className="px-3 text-xs text-muted">
        Latest available correlation {fixed(lastCorrelation.value ?? null)} · {lastCorrelation.date.slice(0, 7)}
        {lastPair && lastCorrelation.date < lastPair.date && ' · Unavailable for the latest paired month'}
      </p>}
    </ChartFrame>
    <ChartFrame title="Gold-to-silver ratio"
      subtitle="Gold divided by silver using matched monthly World Bank averages in U.S. dollars per troy ounce."
      status={status} error={error ?? undefined} empty={!ratio.latest}
      emptyLabel="There are no months with both gold and silver benchmarks."
      toolbar={<label className="text-xs text-muted">Distribution history
        <select className={optionsStyle} value={ratioYears} onChange={event => setRatioYears(Number(event.target.value))}>
          <option value={0}>All available</option><option value={10}>Last 10 years</option>
        </select>
      </label>}>
      {ratio.latest && <dl className="grid grid-cols-2 gap-3 px-3 text-xs sm:grid-cols-5">
        <div><dt className="text-muted">{ratio.latest.date.slice(0, 7)} ratio</dt><dd className="font-mono">{fixed(ratio.latest.value)}×</dd></div>
        <div><dt className="text-muted">Percentile rank</dt><dd className="font-mono">{ratio.rank?.toFixed(1)}%</dd></div>
        {ratio.bands.map(({ p, value }) => <div key={p}>
          <dt className="text-muted">{p === 50 ? 'Median' : `P${p}`}</dt><dd className="font-mono">{fixed(value)}×</dd>
        </div>)}
      </dl>}
      <TimeSeriesChart data={ratio.history} unit="x"
        series={[{ key: 'value', name: 'Gold-to-silver ratio', color: '#fbbf24' }]}
        height={305} showBrush numericTimeAxis lineType="linear" />
      <p className="px-3 text-xs text-muted">{ratio.count} paired months · {firstRatio?.date.slice(0, 7)} to {ratio.latest?.date.slice(0, 7)}</p>
    </ChartFrame>
  </div>
}
