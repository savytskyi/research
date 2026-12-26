import { currentMacroSeries } from '../../../shared/macro/indicators'
import { useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { getJson } from '../../charts/data/adapters'
import { presetWindow } from '@savytskyi/charts/core/resolve'
import type { ScatterDataset } from '@savytskyi/charts/engine/controller/statistical-chart'
import { StatisticalChart } from '@savytskyi/charts/views/StatisticalChart'
import { TimeSeriesView, type TimeRegionSpec } from '@savytskyi/charts/views/TimeSeriesView'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { PhysicalPanel as Panel, SourceLink } from '../../components/PhysicalEvidence'
import { useApi } from '../../hooks/useApi'
import { formatValue } from '../../../shared/lib/format'
import { loadMacroHistories } from '../../lib/macro'
import type { EnergyHistory, EnergyPoint } from '../../../shared/types/energy'
import { Catalog, Select, Sources, periodLabel } from './MacroPages'
import { cliCodes, direction, nberUrl, nextQuarter, numericPoints, percentileHistory, percentileRanks,
  quarterStart, recessionPeriods, regimes, usCycleIndicators } from '../../../shared/macro/cycles'
import { geography, macroTimeseries } from './history'
import type { MacroCatalog, MacroSeries } from '../../../shared/macro/indicators'
import { vintageUrl, type VintageArchive } from '../../../shared/macro/vintages'
import { localNumber } from '../../lib/numbers'

type PublishedCatalog = MacroCatalog & { generation: number }
type Recession = ReturnType<typeof recessionPeriods>[number]
const quarter = (date: string) => periodLabel(date, 'quarterly')
const signed = (value: number) => `${value > 0 ? '+' : ''}${localNumber(value)} pp`
const recessionColor = 'rgba(245, 185, 66, 0.16)'
const controlClass = 'mt-1 block rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground'
const america = 'United States'

function RecessionKey() {
  return <p className="flex items-center gap-2 text-xs text-muted">
    <span aria-hidden="true" className="h-3 w-4 rounded-sm" style={{ background: recessionColor }} />
    <SourceLink url={nberUrl} label="NBER U.S. recessions" /> · month after peak through trough
  </p>
}

function CycleChart({ inputs, recessions, reference, range = '20Y' }: {
  inputs: { history: EnergyHistory; label: string; axis?: 'left' | 'right' }[]
  recessions: Recession[]
  reference?: { value: number; label: string }
  range?: string
}) {
  const resolved = useMemo(() => macroTimeseries(inputs), [inputs])
  const regions = useMemo<TimeRegionSpec[]>(() => recessions.map(period => ({
    start: Date.parse(period.start), end: Date.parse(period.end), label: 'NBER U.S. recession', color: recessionColor,
  })), [recessions])
  if (!resolved.domain) return <NoData label="No observations in this selection." />
  return <>
    <TimeSeriesView key={range} resolved={resolved} regions={regions} height={300} brush
      range={presetWindow(resolved.domain, range)} references={reference ? [{ ...reference, axis: 'left' }] : undefined} />
    {regions.length > 0 ? <RecessionKey /> : null}
  </>
}

function CycleHistories({ generation, series, day, children }: {
  generation: number; series: MacroSeries[]; day: string; children: (histories: EnergyHistory[]) => ReactNode
}) {
  const ids = series.map(item => item.id).join(',')
  const { data, error, loading } = useApi(signal => loadMacroHistories(series, async id => {
    const published = await getJson<EnergyHistory>(`/api/macro/history?id=${id}&generation=${generation}`, signal)
    const history = published.meta.source_series_id === 'T10Y2Y'
      ? { ...published, meta: { ...published.meta, unit: 'pp' } } : published
    if (!day) return history
    const archive = await getJson<VintageArchive>(vintageUrl(id, generation, 'asof', day), signal)
    if (archive.last_as_of && day > archive.last_as_of) {
      throw new Error(`The archive supports dates through ${archive.last_as_of} UTC.`)
    }
    if (!numericPoints(archive.points).length) {
      throw new Error('No comparable observations were available by this date.')
    }
    return { ...history, meta: { ...history.meta, unit: archive.definition?.units ?? history.meta.unit }, points: archive.points }
  }).then(result => ({ ...result, selection: `${generation}/${ids}/${day}` })), [generation, ids, day])
  if (error) return <ErrorState message={error} />
  if (loading || data?.selection !== `${generation}/${ids}/${day}`) return <LoadingState compact label="Loading cycle observations…" />
  return <>
    {data.failures.map(item => <p role="status" key={item.id} className="text-sm text-amber-200">{item.title} · {item.detail}</p>)}
    {children(data.histories)}
  </>
}

function RegimePanel({ histories, growth, prices, compare, setCompare, recessions, day }: {
  histories: EnergyHistory[]; growth: MacroSeries; prices: MacroSeries; compare: string; setCompare: (date: string) => void
  recessions: Recession[]; day: string
}) {
  const gdp = histories.find(item => item.meta.id === growth.id)
  const cpi = histories.find(item => item.meta.id === prices.id)
  const rows = useMemo(() => regimes(gdp?.points ?? [], cpi?.points ?? [], growth.source === 'Eurostat'), [gdp, cpi, growth.source])
  const latest = rows.at(-1)
  if (!latest || !gdp || !cpi) return <NoData label="Two consecutive quarters with complete growth and inflation data are needed." />
  const previous = rows.slice(0, -1).find(row => row.date === compare)
  const chartInputs = [
    { label: 'Real GDP growth', history: { ...gdp, meta: { ...gdp.meta, unit: '%' },
      points: rows.map(row => ({ date: row.date, value: row.growth })) } },
    { label: 'Consumer price inflation', history: { ...cpi, meta: { ...cpi.meta, unit: '%', frequency: 'quarterly' as const },
      points: rows.map(row => ({ date: row.date, value: row.inflation })) } },
  ]
  const bound = (key: 'growthChange' | 'inflationChange') => Math.max(0.5, ...rows.map(row => Math.abs(row[key]))) * 1.08
  const x = bound('growthChange')
  const y = bound('inflationChange')
  const scatter: ScatterDataset = {
    kind: 'scatter',
    x: { label: 'Change in GDP growth', unit: 'pp', domain: [-x, x] },
    y: { label: 'Change in inflation', unit: 'pp', domain: [-y, y] },
    quadrants: { x: 0, y: 0 },
    series: [{ label: 'Historical quarters', color: '#60758c', points: rows.filter(row => row !== latest && row !== previous).map(row => ({
      id: row.date, label: quarter(row.date), x: row.growthChange, y: row.inflationChange,
    })) }, { label: day ? 'Latest available quarter as of cutoff' : 'Latest common quarter', color: '#4cc9f0',
      points: [{ id: latest.date, label: quarter(latest.date), x: latest.growthChange, y: latest.inflationChange, highlight: true }] },
    ...(previous && previous !== latest ? [{ label: 'Comparison quarter', color: '#f5b942',
      points: [{ id: previous.date, label: quarter(previous.date), x: previous.growthChange, y: previous.inflationChange, highlight: true }] }] : [])],
  }
  return <>
    {(gdp.meta.stale || cpi.meta.stale) && !day
      ? <p className="text-xs text-amber-200">At least one input is past its freshness window.</p> : null}
    <div className="grid gap-3 sm:grid-cols-3">
      <div className="rounded-lg border border-edge bg-ink p-3">
        <p className="text-xs text-muted">Estimated regime · {quarter(latest.date)}</p>
        <p className="mt-1 text-foreground">Growth {direction(latest.growthChange)}</p>
        <p className="text-foreground">Inflation {direction(latest.inflationChange)}</p>
      </div>
      {[
        { label: 'Real GDP growth', value: latest.growth, change: latest.growthChange },
        { label: 'Consumer price inflation', value: latest.inflation, change: latest.inflationChange },
      ].map(item => <div key={item.label} className="rounded-lg border border-edge bg-ink p-3">
        <p className="text-xs text-muted">{item.label} · year over year</p>
        <p className="mt-1 font-mono text-lg text-foreground">{localNumber(item.value)}%</p>
        <p className="text-xs text-muted">{signed(item.change)} vs. previous quarter</p>
      </div>)}
    </div>
    <div className="grid gap-5 xl:grid-cols-2">
      <div className="min-w-0 space-y-2">
        <h3 className="text-sm font-semibold">Growth and inflation history</h3>
        <CycleChart inputs={chartInputs} recessions={recessions} />
      </div>
      <div className="min-w-0 space-y-2">
        <h3 className="text-sm font-semibold">Regime by quarter</h3>
        <StatisticalChart title="Quarterly change in year-over-year growth and inflation" dataset={scatter} height={300} />
      </div>
    </div>
    <Select title="Historical comparison quarter" value={previous ? compare : ''} onChange={setCompare}>
      <option value="">Choose a quarter</option>
      {rows.slice(0, -1).reverse().map(row => <option key={row.date} value={row.date}>{quarter(row.date)}</option>)}
    </Select>
    {compare && !previous ? <p className="text-sm text-muted">Growth and inflation data are incomplete for {quarter(compare)}.</p> : null}
    {previous ? <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-muted"><tr>
          {['Quarter', 'GDP growth', 'Inflation', 'Growth vs. prior quarter', 'Inflation vs. prior quarter'].map(label =>
            <th key={label} scope="col" className="px-2 py-2">{label}</th>)}
        </tr></thead>
        <tbody>{[latest, previous].map(row => <tr key={row.date} className="border-t border-edge">
          <th scope="row" className="px-2 py-2">{quarter(row.date)}</th>
          <td className="px-2 py-2 font-mono">{localNumber(row.growth)}%</td>
          <td className="px-2 py-2 font-mono">{localNumber(row.inflation)}%</td>
          <td className="px-2 py-2 font-mono">{signed(row.growthChange)}</td>
          <td className="px-2 py-2 font-mono">{signed(row.inflationChange)}</td>
        </tr>)}</tbody>
      </table>
    </div> : null}
    <p className="text-xs text-muted">The regime uses the sign of the change in each year-over-year rate from the preceding quarter.
      Inflation averages three monthly year-over-year {growth.source === 'Eurostat' ? 'HICP' : 'CPI'} readings. Each point requires complete rates in both quarters.</p>
    <Sources histories={[gdp, cpi]} />
  </>
}

function indicatorReading(points: EnergyPoint[], compare: string) {
  const values = numericPoints(points)
  const last = values.at(-1)
  const historical = compare ? values.filter(point => point.date >= compare && point.date < nextQuarter(compare)).at(-1) : undefined
  return { last, historical, ranks: percentileRanks(points) }
}

function Indicators({ catalog, economy, recessions, day, compare }: {
  catalog: PublishedCatalog; economy: string; recessions: Recession[]; day: string; compare: string
}) {
  const choices = [
    ...usCycleIndicators.filter(item => economy === 'US' || item.code === cliCodes.US),
    ...Object.values(cliCodes).filter(code => code !== cliCodes.US).map(code => ({ code, timing: 'Leading' })),
  ].flatMap(item => {
    const series = currentMacroSeries(catalog.series)
      .find(series => series.source_series_id === item.code)
    if (!series) return []
    const country = catalog.countries.find(country => country.iso2 === series.country)?.display_name ?? series.country
    const title = Object.values(cliCodes).includes(item.code) ? `OECD CLI · ${country}` : series.title
    return [{ ...item, series, title }]
  })
  const confidence = catalog.series.find(series => series.source === 'Eurostat' &&
    series.source_series_id === 'consumer_confidence' && geography(series) === economy)
  if (confidence) choices.push({ code: confidence.source_series_id, series: confidence, title: confidence.title, timing: 'Leading' })
  const [primary, setPrimary] = useState('')
  const [secondary, setSecondary] = useState('')
  const [measure, setMeasure] = useState('percentile')
  const [range, setRange] = useState('20Y')
  const a = choices.find(item => item.code === primary) ?? choices.find(item => item.code === cliCodes[economy]) ?? choices[0]
  const b = choices.find(item => item.code === secondary && item.code !== a?.code)
  const selections = a ? b ? [a, b] : [a] : []
  const reference = measure === 'level' && !b ? ({
    T10Y3M: { value: 0, label: 'Inversion below zero' },
    T10Y2Y: { value: 0, label: 'Inversion below zero' },
    SAHMREALTIME: { value: 0.5, label: 'Sahm threshold' },
  } as Record<string, { value: number; label: string }>)[a?.code ?? ''] : undefined
  return <Panel title="Cycle indicators">
    {a ? <>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Select title="Indicator" value={a.code} onChange={setPrimary}>
          {choices.map(item => <option key={item.code} value={item.code}>{item.timing} · {item.title}</option>)}
        </Select>
        <Select title="Compare with" value={b?.code ?? ''} onChange={setSecondary}>
          <option value="">None</option>
          {choices.filter(item => item.code !== a.code).map(item => <option key={item.code} value={item.code}>{item.timing} · {item.title}</option>)}
        </Select>
        <Select title="Chart measure" value={measure} onChange={setMeasure}>
          <option value="percentile">Historical percentile</option><option value="level">Published value</option>
        </Select>
        <Select title="History" value={range} onChange={setRange}>
          <option value="5Y">5 years</option><option value="10Y">10 years</option><option value="20Y">20 years</option>
          <option value="MAX">All history</option>
        </Select>
      </div>
      <CycleHistories series={selections.map(item => item.series)} generation={catalog.generation} day={day}>{histories => {
        const input = histories.map((history, index) => ({
          history: measure === 'percentile' ? percentileHistory(history) : history,
          label: choices.find(item => item.series.id === history.meta.id)?.title ?? history.meta.title,
          axis: measure === 'level' && index > 0 && history.meta.unit !== histories[0].meta.unit ? 'right' as const : 'left' as const,
        }))
        const usSeries = histories.every(history => history.meta.country === 'US')
        return <>
          <div className="grid gap-3 sm:grid-cols-2">
            {histories.map(history => {
              const { last, historical, ranks } = indicatorReading(history.points, compare)
              const reading = (point: typeof last) => point
                ? `${formatValue(point.value, history.meta.unit)} · P${localNumber(ranks.get(point.value)!)} · ${periodLabel(point.date, history.meta.frequency)}`
                : 'No observation'
              return <div key={history.meta.id} className="rounded-lg border border-edge bg-ink p-3 text-sm">
                <p className="text-xs text-muted">{choices.find(item => item.series.id === history.meta.id)?.title ?? history.meta.title}
                  {history.meta.stale && !day ? ' · Stale' : ''}</p>
                <p className="mt-1 font-mono">{reading(last)}</p>
                {compare ? <p className="mt-1 text-xs text-muted">{quarter(compare)} · {reading(historical)}</p> : null}
                {last && (history.meta.source_series_id === 'T10Y3M' || history.meta.source_series_id === 'T10Y2Y') ?
                  <p className="mt-1 text-xs text-muted">{last.value < 0 ? 'Inverted' : last.value === 0 ? 'Flat spread' : 'Positive spread'}</p> : null}
                {last && history.meta.source_series_id === 'SAHMREALTIME' ?
                  <p className="mt-1 text-xs text-muted">{last.value >= 0.5 ? 'At or above' : 'Below'} the 0.50 pp Sahm threshold.</p> : null}
              </div>
            })}
          </div>
          {input.length ? <CycleChart key={`${a.code}/${b?.code}/${measure}`} inputs={input} range={range}
            recessions={usSeries ? recessions : []} reference={reference} /> : <NoData label="No indicator observations for this vintage." />}
          <Sources histories={histories} />
        </>
      }}</CycleHistories>
    </> : <NoData label="Cycle indicator histories are awaiting catalog publication." />}
    <p className="text-xs text-muted">Percentiles use each series’ full loaded history at its native frequency, with ties ranked at their midpoint.
      A comparison quarter shows the last observed value within that quarter. Timing groups describe typical behavior across cycles.
      The OECD CLI indicates turning points relative to trend. Smoothed recession probability is a published retrospective estimate.</p>
    {economy === 'US' ? <p className="text-xs text-muted">Corporate high-yield spread history is available under{' '}
      <Link
        to="/macro/rates?indicator=BAMLH0A0HYM2&economy=US"
        className="text-accent-text underline"
      >Rates &amp; spreads</Link>. See the <SourceLink
        url="https://www.newyorkfed.org/microeconomics/sce"
        label="New York Fed Survey of Consumer Expectations"
      /> for U.S. household sentiment.</p> : null}
  </Panel>
}

function Research({ catalog, recessionHistory }: { catalog: PublishedCatalog; recessionHistory?: EnergyHistory }) {
  const [economy, setEconomy] = useState('US')
  const [basis, setBasis] = useState('latest')
  const [day, setDay] = useState('')
  const [compare, setCompare] = useState('')
  const [shade, setShade] = useState(true)
  const us = economy === 'US'
  const historical = us && basis === 'asof'
  const maxDay = new Date(Date.now() - 86400_000).toISOString().slice(0, 10)
  const cutoff = historical && day <= maxDay ? day : ''
  const dates = useMemo(() => recessionPeriods(recessionHistory?.points ?? []), [recessionHistory])
  const recessions = us && !historical && shade ? dates : []
  const hasEurostat = (code: string, geo: string) => catalog.series.find(item =>
    item.source === 'Eurostat' && item.source_series_id === code && geography(item) === geo)
  const peers = catalog.series.filter(item => item.source === 'Eurostat' && item.source_series_id === 'real_gdp')
    .map(geography).filter(geo => geo !== 'US' && hasEurostat('hicp', geo))
  const geographies = [...new Set(['US', ...Object.entries(cliCodes).flatMap(([geo, code]) =>
    catalog.series.some(item => item.source === 'OECD' && item.source_series_id === code) ? [geo] : []), ...peers])]
  const name = (geo: string) => geo === 'US' ? america : catalog.countries.find(item => item.iso2 === geo)?.display_name ?? geo
  const gdp = us ? catalog.series.find(item => item.source === 'U.S. Bureau of Economic Analysis' && item.source_series_id === 'GDPC1') : hasEurostat('real_gdp', economy)
  const cpi = us ? catalog.series.find(item => item.source === 'U.S. Bureau of Labor Statistics' && item.source_series_id === 'CPIAUCSL') : hasEurostat('hicp', economy)
  return <>
    <div className="grid items-end gap-3 rounded-xl border border-edge bg-panel p-4 sm:grid-cols-3">
      <Select title="Economy" value={economy} onChange={value => {
        setEconomy(value)
        setCompare('')
      }}>
        {geographies.map(geo => <option key={geo} value={geo}>{name(geo)}</option>)}
      </Select>
      {us ? <Select title="Data vintage" value={basis} onChange={value => {
        setBasis(value)
        setCompare('')
      }}>
        <option value="latest">Latest revised</option>
        <option value="asof">Publisher vintage as of date</option>
      </Select> : null}
      {historical ? <label className="text-xs text-muted">As of date (UTC)
        <input type="date" min="1900-01-01" max={maxDay} value={day} onChange={event => {
          setDay(event.target.value)
          setCompare('')
        }} className={controlClass} />
      </label> : null}
      {us && !historical && dates.length ? <label className="flex items-center gap-2 py-2 text-xs text-muted">
        <input type="checkbox" checked={shade} onChange={event => setShade(event.target.checked)} /> Shade NBER recessions
      </label> : null}
    </div>
    {historical ? <p className="text-xs text-muted">Publisher editions must be available by the end of the selected UTC day.
      Coverage varies by series and definition. Retrospective recession dates are excluded from this view.</p> : null}
    {historical && !cutoff ? <NoData label="Choose a completed UTC date to load the historical snapshot." /> : <>
      <Panel title="Growth and inflation">
        {gdp && cpi ? <CycleHistories series={[gdp, cpi]} generation={catalog.generation} day={cutoff}>{histories =>
          <RegimePanel histories={histories} growth={gdp} prices={cpi} compare={compare} setCompare={setCompare}
            recessions={recessions} day={cutoff} />
        }</CycleHistories> : <NoData label="Comparable quarterly GDP and monthly inflation histories are unavailable for this economy." />}
      </Panel>
      {us && !historical ? <Panel title="U.S. recession timeline">
        {dates.length ? <div className="flex flex-wrap gap-2">
          {dates.slice().reverse().map(({ start, end }) => {
            const lastMonth = new Date(Date.parse(end) - 86400_000).toISOString().slice(0, 7)
            const selected = compare === quarterStart(start)
            return <button key={start} type="button" aria-pressed={selected} onClick={() => setCompare(quarterStart(start))}
              className={`rounded border px-3 py-1.5 text-xs ${selected ? 'border-accent text-accent-text' : 'border-edge text-foreground'}`}
              title={`Compare with ${quarter(start)}`}>{start.slice(0, 7)} – {lastMonth}</button>
          })}
        </div> : <NoData label="The NBER-based monthly recession flag is unavailable." />}
        <p className="text-xs text-muted">Select a recession to compare its first quarter with the latest readings. Quarterly comparisons use observation periods.
          Recession months run from the month after the NBER peak through the trough. <SourceLink url={nberUrl} label="NBER chronology" /></p>
      </Panel> : null}
      <Indicators key={economy} catalog={catalog} economy={economy} recessions={recessions} day={cutoff} compare={compare} />
    </>}
  </>
}

export default function CyclePage() {
  return <div className="space-y-4">
    <PageHeader eyebrow="Macro" title="Economic cycles" subtitle="Track changes in growth and inflation, compare indicators and revisit past cycles."
      sources={['publisher_vintages', 'eurostat']} />
    <Catalog>{catalog => {
      const recession = catalog.series.find(item => item.source === 'FRED' && item.source_series_id === 'USREC')
      return recession ? <CycleHistories generation={catalog.generation} series={[recession]} day="">{histories =>
        <Research catalog={catalog} recessionHistory={histories[0]} />
      }</CycleHistories> : <Research catalog={catalog} />
    }}</Catalog>
  </div>
}
