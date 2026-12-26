import { useMemo, useState } from 'react'
import { CHART_CONFIG_VERSION } from '@savytskyi/charts/core/config'
import { presetWindow, resolveHistogram } from '@savytskyi/charts/core/resolve'
import { energyToDataset } from '../../charts/data/sources'
import { getJson } from '../../charts/data/adapters'
import { StatisticalChart, histogramDataset } from '@savytskyi/charts/views/StatisticalChart'
import { TimeSeriesView } from '@savytskyi/charts/views/TimeSeriesView'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { PhysicalPanel as Panel, SourceLink } from '../../components/PhysicalEvidence'
import { useApi } from '../../hooks/useApi'
import { formatValue } from '../../../shared/lib/format'
import type { EnergyHistory } from '../../../shared/types/energy'
import type { MacroCatalog, MacroSeries } from '../../../shared/macro/indicators'
import { Catalog, Histories, Select } from './MacroPages'
import { macroTimeseries } from './history'
import { earlierDefinitions, revisionIndicators, vintageUrl, type Revision, type VintageArchive } from '../../../shared/macro/vintages'

const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 })
type RevisionRow = Revision & { indicator?: string; units?: string; rate: boolean }

function RevisionTable({ rows, onPeriod }: { rows: RevisionRow[]; onPeriod?: (period: string) => void }) {
  if (!rows.length) return <NoData label="No comparable revisions in the archive." />
  return <div className="overflow-x-auto">
    <table className="w-full whitespace-nowrap text-left text-xs [&_td]:px-3 [&_td]:py-2 [&_th]:px-3 [&_th]:py-2">
      <thead className="text-muted"><tr>
        {rows[0].indicator ? <th scope="col">Indicator</th> : null}
        <th scope="col">Period start</th><th scope="col">Earlier value</th><th scope="col">Earlier vintage</th>
        <th scope="col">Later value</th><th scope="col">Later vintage</th><th scope="col">Change</th><th scope="col">Relative change</th>
      </tr></thead>
      <tbody>{rows.map(row => <tr key={`${row.indicator ?? ''}/${row.date}/${row.latest_date}`} className="border-t border-edge">
        {row.indicator ? <td>{row.indicator}{row.units ? <div className="text-muted">{row.units}</div> : null}</td> : null}
        <td>{onPeriod ? <button className="text-accent-text underline" onClick={() => onPeriod(row.date)}>{row.date}</button> : row.date}</td>
        <td className="font-mono">{number.format(row.first)}{row.rate ? '%' : ''}</td><td>{row.first_date}</td>
        <td className="font-mono">{number.format(row.latest)}{row.rate ? '%' : ''}</td><td>{row.latest_date}</td>
        <td className={row.delta < 0 ? 'text-negative' : row.delta > 0 ? 'text-positive' : 'text-muted'}>
          {row.delta > 0 ? '+' : ''}{number.format(row.delta)}{row.rate ? ' pp' : ''}
        </td>
        <td>{row.percent == null ? '—' : formatValue(row.percent, '%', true)}</td>
      </tr>)}</tbody>
    </table>
  </div>
}

function IntervalHistory({ series, generation, period, onPeriod }: {
  series: MacroSeries; generation: number; period: string; onPeriod: (period: string) => void
}) {
  const request = period ? vintageUrl(series.id, generation, 'intervals', period) : ''
  const { data, error, loading } = useApi(signal => request
    ? getJson<VintageArchive>(request, signal).then(archive => ({ request, archive }))
    : Promise.resolve(null), [request])
  const intervals = data?.request === request ? data.archive.intervals : []
  return <Panel title="Vintage history by observation period">
    <label className="block text-xs text-muted">Observation period start
      <input type="date" value={period} onChange={event => onPeriod(event.target.value)}
        className="mt-1 block rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground" />
    </label>
    <p className="text-xs text-muted">Use the first day of the observation’s month or quarter. Each row is a retained publisher edition.</p>
    {!period ? null : loading || (!error && data?.request !== request) ? <LoadingState compact label="Loading vintage intervals…" />
      : error ? <ErrorState message={error} /> : !intervals.length ? <NoData label="No archived vintages for this observation period." />
      : <div className="max-h-80 overflow-auto"><table className="w-full whitespace-nowrap text-left text-xs [&_td]:p-2 [&_th]:p-2">
        <thead className="sticky top-0 bg-panel text-muted"><tr>
          <th scope="col">Edition</th><th scope="col">Available by (UTC)</th><th scope="col">Value</th><th scope="col">Definition</th>
        </tr></thead>
        <tbody>{intervals.map(row => <tr className="border-t border-edge" key={`${row.edition ?? row.available}/${row.available_at ?? row.available}`}>
          <td>{row.edition ?? row.available} · {row.time_precision ?? 'date'}</td><td>{row.available_at ?? row.available}</td>
          <td>{row.value == null ? 'Missing' : number.format(row.value)}</td>
          <td>{row.definition ? `${row.definition.units} · ${row.definition.seasonal_adjustment}` : 'Unverified'}</td>
        </tr>)}</tbody>
      </table></div>}
  </Panel>
}

function RevisionCharts({ history, archive }: { history: EnergyHistory; archive: VintageArchive }) {
  const [range, setRange] = useState('MAX')
  const [measure, setMeasure] = useState('delta')
  const unit = archive.comparable ? history.meta.unit : archive.definition?.units === 'Percent' ? '%' : archive.definition?.units ?? ''
  const changeUnit = unit === '%' ? 'pp' : unit
  const chart = useMemo(() => {
    const meta = { ...history.meta, unit, stale: false, freshness_status: undefined }
    const observation = (key: 'first' | 'latest') => ({
      ...history, meta: { ...meta, id: `${meta.id}-${key}` },
      points: archive.observations.map(row => ({ date: row.date, value: row[key] })),
    })
    return macroTimeseries([{ history: observation('first'), label: 'First archived edition' },
      { history: observation('latest'), label: 'Latest archived edition' }])
  }, [history, archive, unit])
  const distribution = useMemo(() => {
    const dataset = energyToDataset({ ...history,
      meta: { ...history.meta, unit: measure === 'percent' ? '%' : changeUnit },
      points: archive.observations.map(row => ({ date: row.date, value: measure === 'percent' ? row.percent : row.delta })),
    })
    return resolveHistogram({ version: CHART_CONFIG_VERSION, id: 'macro-revision-distribution', kind: 'histogram', title: 'Revision distribution',
      range, series: [{ dataset: dataset.meta.id, label: measure === 'percent' ? 'Relative revision' : 'Revision in series units' }],
      histogram: { bins: 21 },
    }, new Map([[dataset.meta.id, dataset]]))
  }, [archive, changeUnit, history, measure, range])
  const window = chart.domain ? presetWindow(chart.domain, range) : null
  const revisions = archive.observations.filter(row => !window || Date.parse(row.date) >= window[0])
  const up = revisions.filter(row => row.delta > 0).length
  const down = revisions.filter(row => row.delta < 0).length
  return <>
    <Panel title="First available vs. latest">
      <div className="flex items-end justify-between gap-3">
        <p className="text-xs text-muted">{archive.definition?.units} · {archive.definition?.frequency} · Vintages through {archive.through}</p>
        <Select title="History" value={range} onChange={setRange}>
          {chart.presets.map(preset => <option key={preset} value={preset}>{preset === 'MAX' ? 'All history' : preset}</option>)}
        </Select>
      </div>
      <TimeSeriesView key={range} resolved={chart} range={window} height={320} />
    </Panel>
    <Panel title="Revision distribution">
      <div className="flex flex-wrap items-end justify-between gap-3 text-xs">
        <p className="text-muted">{number.format(revisions.length)} periods · Up {up} · Down {down} · Unchanged {revisions.length - up - down}</p>
        {archive.observations.some(row => row.percent != null) ? <Select title="Measure" value={measure} onChange={setMeasure}>
          <option value="delta">Series units</option><option value="percent">Percent of first reading</option>
        </Select> : null}
      </div>
      {distribution.n ? <StatisticalChart dataset={histogramDataset(distribution)} title="Distribution of first-to-latest revisions" height={260} />
        : <NoData label="No revisions for this measure and range." />}
    </Panel>
  </>
}

function IndicatorResearch({ series, generation, archive }: { series: MacroSeries; generation: number; archive: VintageArchive }) {
  const [period, setPeriod] = useState(archive.observations.at(-1)?.date ?? '')
  const major = [...archive.observations].filter(row => row.delta !== 0)
    .sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta)).slice(0, 12)
  return <>
    {!archive.first_date ? <NoData label="No historical vintage coverage is available for this indicator." />
      : !archive.observations.length ? <NoData label="No first and latest readings with matching definitions are available." />
      : <>
        <Histories generation={generation} series={[series]}>
          {([history]) => <RevisionCharts history={history} archive={archive} />}
        </Histories>
        <Panel title="Largest historical revisions">
          <p className="text-xs text-muted">{archive.definition?.units}</p>
          <RevisionTable rows={major.map(row => ({ ...row, rate: archive.definition?.units === 'Percent' }))}
            onPeriod={setPeriod} />
        </Panel>
      </>}
    {archive.first_date ? <IntervalHistory series={series} generation={generation} period={period} onPeriod={setPeriod} /> : null}
  </>
}

function Research({ catalog }: { catalog: MacroCatalog & { generation: number } }) {
  const choices = revisionIndicators.flatMap(indicator => {
    const series = catalog.series.find(item => item.source_series_id === indicator.code && item.publisher_vintage_records)
    return series ? [{ ...indicator, series }] : []
  })
  const [code, setCode] = useState<string>(revisionIndicators[0].code)
  const [basis, setBasis] = useState('')
  const selected = choices.find(item => item.code === code) ?? choices[0]
  const ids = choices.map(item => item.series.id).join(',')
  const { data, loading } = useApi(signal => Promise.all(choices.map(async item => {
    try {
      return { ...item, archive: await getJson<VintageArchive>(vintageUrl(item.series.id, catalog.generation, 'revisions'), signal), error: null }
    } catch (error) {
      return { ...item, archive: null, error: error instanceof Error ? error.message : 'Archive unavailable' }
    }
  })), [catalog.generation, ids])
  const active = data?.find(item => item.series.id === selected?.series.id)
  const previousUrl = selected && basis ? vintageUrl(selected.series.id, catalog.generation, 'revisions', basis) : ''
  const previous = useApi(signal => previousUrl
    ? getJson<VintageArchive>(previousUrl, signal).then(archive => ({ url: previousUrl, archive }))
    : Promise.resolve(null), [previousUrl])
  const shown = basis ? previous.data?.url === previousUrl ? previous.data.archive : null : active?.archive
  const eras = earlierDefinitions(active?.archive ?? undefined)
  const recent = (data ?? []).flatMap(item => {
    // Limit rows from one series on one release date so benchmark releases do not crowd out other indicators.
    const counts = new Map<string, number>()
    return (item.archive?.recent ?? []).filter(row => {
      const count = counts.get(row.latest_date) ?? 0
      counts.set(row.latest_date, count + 1)
      return count < 3
    }).map(row => ({ ...row, indicator: item.label, units: item.archive?.definition?.units, rate: item.archive?.definition?.units === 'Percent' }))
  }).sort((a, b) => b.latest_date.localeCompare(a.latest_date) || b.date.localeCompare(a.date)).slice(0, 20)
  if (!selected) return <NoData label="The Macro catalog has no published indicators for revision research." />
  return <>
    <div className="flex flex-wrap items-end justify-between gap-3">
      <Select title="Indicator" value={selected.code} onChange={value => {
        setCode(value)
        setBasis('')
      }}>
        {choices.map(item => <option key={item.code} value={item.code}>{item.label}</option>)}
      </Select>
      {eras.length ? <Select title="Series definition" value={basis} onChange={setBasis}>
        <option value="">Current definition</option>
        {eras.map(era => <option key={era.end} value={era.end}>{era.definition.units} ({era.start} to {era.end})</option>)}
      </Select> : null}
      <SourceLink url="https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/real-time-data-set-full-time-series-history" label="Philadelphia Fed vintage datasets" />
    </div>
    <p className="text-xs text-muted">The first archived reading can describe an older observation. Compared readings share units, frequency and seasonal
      adjustment. Changes are later minus earlier, in percentage points for rates. Relative change uses a positive earlier reading.</p>
    {loading ? <LoadingState compact label="Loading revision archives…" /> : <>
      {active?.error ? <ErrorState message={active.error} /> : basis && previous.error ? <ErrorState message={previous.error} />
        : shown ? <IndicatorResearch key={`${selected.code}/${basis}`} series={selected.series} generation={catalog.generation} archive={shown} />
        : basis ? <LoadingState compact label="Loading the historical definition…" /> : null}
      <Panel title="Recent revisions across indicators">
        <p className="text-xs text-muted">Selected value changes between archived editions, ordered by archive availability date. Up to three periods per indicator and date.</p>
        <RevisionTable rows={recent} />
        {data?.some(item => item.error) ? <p className="text-xs text-muted">Archives unavailable for {data.filter(item => item.error).map(item => item.label).join(', ')}.</p> : null}
      </Panel>
    </>}
  </>
}

export default function RevisionPage() {
  return <div className="space-y-4">
    <PageHeader eyebrow="Macro · Research" title="Historical vintages and revisions"
      subtitle="Track how U.S. economic readings changed across archived publisher editions." sources={['publisher_vintages']} />
    <Catalog>{catalog => <Research catalog={catalog} />}</Catalog>
  </div>
}
