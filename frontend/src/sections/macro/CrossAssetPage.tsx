import { currentMacroSeries } from '../../../shared/macro/indicators'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { CHART_CONFIG_VERSION } from '@savytskyi/charts/core/config'
import { resolveTimeseries } from '@savytskyi/charts/core/resolve'
import { histogram, paddedDomain } from '@savytskyi/charts/core/statistics'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { getJson } from '../../charts/data/adapters'
import type { HistogramDataset, ScatterDataset } from '@savytskyi/charts/engine/controller/statistical-chart'
import { StatisticalChart } from '@savytskyi/charts/views/StatisticalChart'
import { TimeSeriesView } from '@savytskyi/charts/views/TimeSeriesView'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { PhysicalPanel as Panel } from '../../components/PhysicalEvidence'
import { useApi } from '../../hooks/useApi'
import type { EnergyHistory } from '../../../shared/types/energy'
import { Catalog, Select } from './MacroPages'
import {
  classify, correlation, coverage, cycleFamily, indicatorCodes, indicators, macroObservations, marketPeriods,
  match, minCorrelation, monthDate, regimeCodes, regimeFamilies, rollingCorrelation, smallSample, summary, vintageCode,
  type MarketPeriod, type Observation, type RegimeFamily,
} from './crossAsset'
import { isEnergyMarket, markets, type MarketReturns } from '../../../shared/macro/crossAssetMarkets'
import type { MacroCatalog } from '../../../shared/macro/indicators'
import { vintageUrl, type VintageArchive } from '../../../shared/macro/vintages'
import { fixed, percent } from '../../lib/numbers'

const warning = (n: number) => !n ? '' : n < smallSample ? ' · small sample' : ''
const dateClass = 'mt-1 block w-full min-w-0 rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground'
const cell = 'px-3 py-2 text-right tabular-nums'
const color = '#4cc9f0'

function Options({ options }: { options: Record<string, string> }) {
  return <>{Object.entries(options).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</>
}

function useInputs(catalog: MacroCatalog & { generation: number }, codes: string[], vintage: boolean) {
  return useApi(async signal => {
    const histories: Record<string, EnergyHistory> = {}
    const archives: Record<string, VintageArchive> = {}
    const warnings: string[] = []
    await Promise.all(codes.map(async code => {
      const eligible = currentMacroSeries(catalog.series)
      const item = eligible.find(item => item.source_series_id === code &&
        (!code.startsWith('WS_CBTA.') || item.source === 'BIS'))
      if (!item) {
        warnings.push(`${code} is unavailable in the published catalog.`)
        return
      }
      try {
        if (vintage && vintageCode(code)) {
          const archive = await getJson<VintageArchive>(vintageUrl(item.id, catalog.generation, 'growth'), signal)
          archives[code] = archive
          if (!archive.points.length) warnings.push(`No verified publisher-vintage growth observations for ${code}.`)
        } else {
          histories[code] = await getJson<EnergyHistory>(`/api/macro/history?id=${item.id}&generation=${catalog.generation}`, signal)
        }
      } catch (error) {
        if (signal.aborted) throw error
        warnings.push(`${code} could not be loaded. ${error instanceof Error ? error.message : ''}`)
      }
    }))
    return { histories, archives, warnings }
  }, [catalog.generation, codes.join(','), vintage])
}

function ReturnHistogram({ rows, label }: { rows: MarketPeriod[]; label: string }) {
  const values = rows.map(row => row.value)
  if (!values.length) return <NoData label="No complete months for this regime and period." />
  const { edges, counts } = histogram(values, Math.max(5, Math.min(20, Math.ceil(Math.sqrt(rows.length)))))
  const dataset: HistogramDataset = {
    kind: 'histogram',
    x: { label: 'Monthly price return', unit: '%', domain: [edges[0], edges.at(-1)!] },
    y: { label: 'Months', unit: 'count', domain: [0, Math.max(...counts)] },
    edges, series: [{ label, color, sampleSize: rows.length, heights: counts }],
  }
  return <StatisticalChart dataset={dataset} title={`Monthly return distribution · ${label}`} height={260} />
}

const regimeMethods: Record<RegimeFamily, string> = {
  growth: 'Acceleration is a rise in year-over-year real GDP growth from the previous quarter.',
  inflation: 'Rising inflation means the quarterly average of year-over-year CPI inflation exceeds the previous quarter.',
  cycle: 'The Economic Cycles classification compares year-over-year real GDP growth and quarterly average CPI inflation with the previous quarter.',
  policy: 'Fed cycles run from the first through the last same-direction move in the target range upper bound. Holds between those moves stay in the cycle. Other hold months are unchanged.',
  liquidity: 'Expansion and contraction are monthly changes in Fed assets minus Treasury General Account cash minus overnight reverse repos, in USD billions.',
  conditions: 'A monthly increase in the Chicago Fed NFCI indicates tightening. A decrease indicates loosening. No current NFCI source is collected.',
  recession: 'Recession months follow the NBER chronology. Recovery covers the first 12 months after a completed recession. No current monthly recession flag is collected.',
}

function RegimeResults({ periods, family, vintage, inputs }: {
  periods: MarketPeriod[]; family: RegimeFamily; vintage: boolean; inputs: NonNullable<ReturnType<typeof useInputs>['data']>
}) {
  const [selected, setSelected] = useState('0')
  const labels = regimeFamilies[family].options
  const groups = useMemo(() => {
    const assignments = classify(family, periods, inputs.histories, inputs.archives, vintage)
    return regimeFamilies[family].options.map((_, index) => periods.filter((_, position) => assignments[position] === index))
  }, [periods, family, inputs, vintage])
  const index = Number(selected)
  const rows = groups[index]
  const matched = groups.reduce((n, group) => n + group.length, 0)
  return <>
    <p className="text-sm text-muted">{regimeMethods[family]} {vintage
      ? 'The latest eligible first-vintage classification must be available before the starting market close date. Its reference quarter can start up to six months before the return month.'
      : 'Retrospective classification uses published reference periods and may include later revisions.'}</p>
    <p className="text-xs text-muted">{matched} of {periods.length} complete market months classified. Monthly volatility uses sample standard deviation. Drawdown uses daily closes
      within each uninterrupted run of the same regime and resets after a gap or change.</p>
    <div className="overflow-x-auto">
      <table className="w-full min-w-[780px] text-sm">
        <thead className="text-xs text-muted"><tr>
          <th className="px-3 py-2 text-left">Regime</th>
          {[
            'Months',
            'Average',
            'Median',
            'Volatility',
            'Positive',
            'Max drawdown',
            'Market coverage'
          ].map(label => <th
            className={cell}
            key={label}
          >
            {label}
          </th>)}
        </tr></thead>
        <tbody>
          {[...groups, periods].map((group, i) => {
            const stats = summary(group)
            return <tr key={labels[i] ?? 'all'} className="border-t border-edge">
              <th scope="row" className="px-3 py-2 text-left font-medium">{labels[i] ?? 'All complete market months'}</th>
              <td className={cell}>
                {stats.n}
                {stats.n > 0 && stats.n < smallSample ? <span className="block text-xs text-amber-200">Small sample</span> : null}
              </td>
              {[
                stats.mean,
                stats.median,
                stats.volatility,
                stats.positive,
                stats.drawdown
              ].map((value, j) => <td
                className={cell}
                key={j}
              >
                {percent(value, 2)}
              </td>)}
              <td className={`${cell} whitespace-nowrap text-xs text-muted`}>{coverage(group)}</td>
            </tr>
          })}
        </tbody>
      </table>
    </div>
    <div className="max-w-sm"><Select title="Distribution" value={selected} onChange={setSelected}>
      {labels.map((label, i) => <option key={label} value={String(i)}>{label} ({groups[i].length})</option>)}
    </Select></div>
    <ReturnHistogram rows={rows} label={labels[index]} />
  </>
}

function RollingChart({ pairs, width, window }: { pairs: ReturnType<typeof match>; width: number; window: number }) {
  const resolved = useMemo(() => {
    const rows = rollingCorrelation(pairs, width, window)
    const series: SeriesDataset = { kind: 'series',
      meta: { id: 'cross-asset-rolling', title: 'Rolling Pearson r', source: 'Matched observations', unit: 'r',
        timeBasis: 'period', frequency: width === 3 ? 'quarterly' : 'monthly', decimals: 2 },
      time: rows.map(row => Date.parse(monthDate(row.period))), value: rows.map(row => row.value) }
    if (!series.value.some(value => value != null)) return null
    return resolveTimeseries({ version: CHART_CONFIG_VERSION, kind: 'timeseries', id: series.meta.id,
      title: series.meta.title, range: 'MAX', series: [{ dataset: series.meta.id }] }, new Map([[series.meta.id, series]]), null)
  }, [pairs, width, window])
  const unit = width === 3 ? 'quarters' : 'months'
  return <div>
    <h3 className="mb-2 text-sm font-medium">{window}-{width === 3 ? 'quarter' : 'month'} rolling correlation</h3>
    {resolved?.domain ? <TimeSeriesView resolved={resolved} height={260} references={[{ value: 0, label: 'Zero', axis: 'left' }]} />
      : <NoData label={`A rolling estimate needs ${window} consecutive matched ${unit} with variation in both series.`} />}
  </div>
}

function Relationships({ periods, observations, indicator, vintage, width }: {
  periods: MarketPeriod[]; observations: Map<number, Observation[]>; indicator: string; vintage: boolean; width: number
}) {
  const [lag, setLag] = useState(vintage ? 1 : 0)
  const [window, setWindow] = useState(width === 3 ? 12 : 24)
  const { label, calculation, unit } = indicators[indicator]
  const interval = width === 3 ? 'quarter' : 'month'
  const pairs = useMemo(() => match(periods, observations, lag, width), [periods, observations, lag, width])
  const scatter: ScatterDataset = {
    kind: 'scatter',
    x: { label: calculation, unit, domain: paddedDomain(pairs.map(pair => pair.x)) },
    y: { label: `${width === 3 ? 'Quarterly' : 'Monthly'} price return`, unit: '%', domain: paddedDomain(pairs.map(pair => pair.y)) },
    series: [{ label, color, points: pairs.map(({ row, point, x, y }) => ({
      id: row.end, label: row.end, observedAt: point.date, availableAt: point.available, x, y,
    })) }],
  }
  const r = correlation(pairs)
  return <>
    <p className="text-sm text-muted">{label} · {calculation.toLowerCase()} ({unit}). {vintage
      ? 'Year-over-year rates use two observations from the same edition. Each rate is paired only with returns whose start follows the edition’s availability.'
      : 'Published observations are aligned by reference period. Daily and weekly changes use the last sufficiently recent observation in each month.'}</p>
    <p className="text-xs text-muted">Correlation describes historical co-movement. It cannot establish causation or forecast returns. Positive offsets
      place the macro observation earlier than the return in calendar time.</p>
    <div className="grid gap-3 sm:grid-cols-2">
      <Select title="Macro lead or lag" value={String(lag)} onChange={value => setLag(Number(value))}>
        <Options options={{ '-2': `Macro lags by 2 ${interval}s`, '-1': `Macro lags by 1 ${interval}`, 0: 'Same period',
          1: `Macro leads by 1 ${interval}`, 2: `Macro leads by 2 ${interval}s` }} />
      </Select>
      <Select title="Rolling window" value={String(window)} onChange={value => setWindow(Number(value))}>
        {(width === 3 ? [8, 12, 20] : [12, 24, 36]).map(size => <option key={size} value={size}>{size} {interval}s</option>)}
      </Select>
    </div>
    <div className="overflow-x-auto">
      <table className="w-full min-w-[445px] text-sm">
        <thead className="text-xs text-muted"><tr>
          <th className="px-3 py-2 text-left">Macro offset</th>
          {[-2, -1, 0, 1, 2].map(n => <th key={n} className={cell} scope="col">{n > 0 ? '+' : ''}{n}</th>)}
        </tr></thead>
        <tbody><tr className="border-t border-edge"><th scope="row" className="px-3 py-2 text-left">Pearson r / pairs</th>
          {[-2, -1, 0, 1, 2].map(n => {
            const comparison = n === lag ? pairs : match(periods, observations, n, width)
            return <td className={`${cell} ${n === lag ? 'text-accent-text' : ''}`} key={n}>{fixed(correlation(comparison))} / {comparison.length}</td>
          })}
        </tr></tbody>
      </table>
    </div>
    <p className="text-xs text-muted">{pairs.length} matched / {periods.length} complete market {interval}s at this offset · market coverage {coverage(pairs.map(pair => pair.row))}{warning(pairs.length)}.
      {r == null ? ` Pearson r requires at least ${minCorrelation} matched pairs and variation in both series.` : ''}</p>
    {pairs.length ? <StatisticalChart dataset={scatter} title="Macro indicator and asset returns" height={310} />
      : <NoData label="No paired observations for this selection." />}
    <RollingChart pairs={pairs} width={width} window={window} />
  </>
}

type StudySelection = {
  catalog: MacroCatalog & { generation: number }; from: string; to: string
  mode: string; family: RegimeFamily; indicator: string; vintage: boolean
}

function MarketStudy({ instrument, ...selection }: StudySelection & { instrument: string }) {
  const generation = isEnergyMarket(instrument) ? selection.catalog.generation : undefined
  const { data, error, loading } = useApi(signal => {
    const params = new URLSearchParams({ instrument })
    if (generation !== undefined) params.set('generation', String(generation))
    return getJson<MarketReturns>(`/api/macro/market-returns?${params}`, signal)
  }, [instrument, generation])

  if (loading) return <LoadingState compact label="Loading market history…" />
  if (error || !data) return <ErrorState message={error ?? 'Market history is unavailable.'} />
  const { mode, family, indicator, vintage } = selection
  return <>
    <p className="text-xs text-muted">{data.basis}</p>
    <Study key={`${mode}/${family}/${indicator}/${vintage}`} {...selection} market={data} />
  </>
}

function Study({ catalog, market, from, to, mode, family, indicator, vintage }: StudySelection & { market: MarketReturns }) {
  const regime = mode === 'regimes'
  const { data, error, loading } = useInputs(catalog, regime ? regimeCodes(family) : indicatorCodes(indicator), vintage)
  const width = !regime && indicator === 'GDPC1' ? 3 : 1
  const periods = useMemo(() => marketPeriods(market, width, from, to), [market, width, from, to])
  const observations = useMemo(() => data && !regime
    ? macroObservations(indicator, data.histories, data.archives, vintage)
    : new Map<number, Observation[]>(), [data, regime, indicator, vintage])

  if (loading) return <LoadingState compact label="Loading macro observations…" />
  if (error || !data) return <ErrorState message={error ?? 'Macro observations are unavailable.'} />
  return <>
    {data.warnings.map(message => <p role="status" key={message} className="text-sm text-amber-200">{message}</p>)}
    {vintage ? <p className="text-xs text-muted">Publisher archive coverage through {Object.entries(data.archives)
      .map(([code, archive]) => `${code} ${archive.last_as_of ?? 'unavailable'}`).join(' · ') || 'unavailable'}.</p> : null}
    <p className="text-xs text-muted">{market.label} · {coverage(periods)}. Complete calendar {width === 3 ? 'quarters' : 'months'} only, compounded from consecutive market sessions. Missing or nonpositive closes break the return chain.</p>
    {regime ? <RegimeResults periods={periods} family={family} vintage={vintage} inputs={data} />
      : <Relationships periods={periods} observations={observations} indicator={indicator} vintage={vintage} width={width} />}
  </>
}

export default function CrossAssetPage() {
  const [instrument, setInstrument] = useState('spy')
  const [mode, setMode] = useState('regimes')
  const [family, setFamily] = useState<RegimeFamily>('cycle')
  const [indicator, setIndicator] = useState('DFII10')
  const [from, setFrom] = useState('2000-01-01')
  const [to, setTo] = useState(() => new Date().toISOString().slice(0, 10))
  const [first, setFirst] = useState(true)
  const vintageAvailable = mode === 'regimes' ? cycleFamily(family) : vintageCode(indicator)
  const vintage = vintageAvailable && first

  return <div className="space-y-5">
    <PageHeader eyebrow="Macro research" title="Cross-Asset Research"
      subtitle="Compare historical asset performance across U.S. economic regimes and measure how asset returns moved with macro indicators."
      actions={<Link className="text-sm text-accent-text underline" to="/macro/event-studies">Economic release impact</Link>} />
    <Panel title="Research selection">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Select title="Instrument" value={instrument} onChange={setInstrument}><Options options={markets} /></Select>
        <Select
          title="Analysis"
          value={mode}
          onChange={setMode}
        >
          <Options options={{
            regimes: 'Regime performance',
            relationships: 'Macro relationships'
          }} />
        </Select>
        {mode === 'regimes'
          ? <Select title="Regime" value={family} onChange={value => setFamily(value as RegimeFamily)}>
            <Options options={Object.fromEntries(Object.entries(regimeFamilies).map(([id, item]) => [id, item.label]))} />
          </Select>
          : <Select title="Macro indicator" value={indicator} onChange={setIndicator}>
            <Options options={Object.fromEntries(Object.entries(indicators).map(([id, item]) => [id, item.label]))} />
          </Select>}
        {vintageAvailable ? <Select title="Macro data basis" value={first ? 'first' : 'latest'} onChange={value => setFirst(value === 'first')}>
          <Options options={{ first: 'Historically available first vintages', latest: 'Retrospective reference periods' }} />
        </Select> : <div className="text-xs text-muted">Macro data basis<p className="mt-2 text-sm text-foreground">Retrospective reference periods</p></div>}
        <label className="text-xs text-muted">From<input
          className={dateClass}
          type="date"
          min="1900-01-01"
          value={from}
          onChange={e => setFrom(e.target.value)}
        /></label>
        <label className="text-xs text-muted">Through<input
          className={dateClass}
          type="date"
          min="1900-01-01"
          value={to}
          onChange={e => setTo(e.target.value)}
        /></label>
      </div>
    </Panel>
    <Panel title={mode === 'regimes' ? 'Performance by regime' : 'Macro relationships'}>
      {!from || !to || from > to ? <NoData label="Choose a valid date range." />
        : <Catalog>{catalog => <MarketStudy catalog={catalog} instrument={instrument} from={from} to={to}
          mode={mode} family={family} indicator={indicator} vintage={vintage} />}</Catalog>}
    </Panel>
  </div>
}
