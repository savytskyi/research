import { useMemo, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'
import { PageHeader } from '../../components/PageHeader'
import { field } from '../../components/ResearchControls'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import { PhysicalPanel as Panel, SourceLink } from '../../components/PhysicalEvidence'
import type { Transform } from '@savytskyi/charts/core/align'
import { presetWindow } from '@savytskyi/charts/core/resolve'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { getJson } from '../../charts/data/adapters'
import { ComparisonChart, type ComparisonSpec } from '@savytskyi/charts/views/ComparisonChart'
import { TimeSeriesView } from '@savytskyi/charts/views/TimeSeriesView'
import { useApi } from '../../hooks/useApi'
import { formatValue } from '../../../shared/lib/format'
import { loadMacroHistories } from '../../lib/macro'
import type { EnergyFrequency, EnergyHistory } from '../../../shared/types/energy'
import { bisPolicyRate, currentMacroSeries, dashboards, indicatorGroup, indicatorTitle, rateDifferential, sovereignYields, yieldCurves, type Dashboard, type MacroCatalog, type MacroSeries } from '../../../shared/macro/indicators'
import { comparable, geography, macroTimeseries, matchingCurveDates, rateDifference } from './history'

import { earlierDefinitions, revisionIndicators, vintageUrl, type VintageArchive } from '../../../shared/macro/vintages'

const colors = ['#4cc9f0', '#f5b942']
const years = new Set(['CPIAUCSL', 'CPILFESL', 'GDPC1', 'INDPRO'])
const seasons: Record<string, string> = { SA: 'Seasonally adjusted', NSA: 'Not seasonally adjusted', SAAR: 'Seasonally adjusted annual rate' }
const label = (catalog: MacroCatalog, code: string) => catalog.countries.find(country => country.iso2 === code)?.display_name ?? code

type PublishedCatalog = MacroCatalog & { generation: number }

export function Catalog({ children }: { children: (catalog: PublishedCatalog) => ReactNode }) {
  const { data, error, loading } = useApi(signal => getJson<MacroCatalog>('/api/macro/catalog', signal))
  if (loading) return <LoadingState label="Loading the macro catalog…" />
  if (error) return <ErrorState message={error} />
  if (!data?.generation) return <NoData label="The shared data catalog has no published generation." />
  return children({ ...data, generation: data.generation })
}

export function Select({ title, value, onChange, children }: { title: string; value: string; onChange: (value: string) => void; children: ReactNode }) {
  return <label className="min-w-0 text-xs text-muted">
    {title}
    <select className={`${field} mt-1 block w-full`}
      value={value} onChange={event => onChange(event.target.value)}>{children}</select>
  </label>
}

export function Histories({ generation, series, children }: {
  generation: number;
  series: MacroSeries[];
  children: (histories: EnergyHistory[]) => ReactNode
}) {
  const ids = series.map(item => item.id).join(',')
  const { data, error, loading } = useApi(signal => loadMacroHistories(series, id =>
    getJson<EnergyHistory>(`/api/macro/history?id=${id}&generation=${generation}`, signal)), [generation, ids])
  if (loading) return <LoadingState compact label="Loading observations…" />
  if (error) return <ErrorState message={error} />
  return <>
    {data?.failures.map(failure => <ErrorState key={failure.id} message={`${failure.title} could not be loaded.`} details={failure.detail} />)}
    {data?.histories.length ? children(data.histories) : null}
  </>
}

export function Sources({ histories }: { histories: EnergyHistory[] }) {
  const sources = new Map(histories.map(({ meta }) => [`${meta.source}/${meta.source_series_id}/${geography(meta)}`, meta]))
  return <div className="grid gap-3 text-xs text-muted sm:grid-cols-2">
    {[...sources.values()].map(meta => {
      const units = typeof meta.metadata.fred_units === 'string' ? meta.metadata.fred_units : meta.unit
      const adjustment = typeof meta.metadata.fred_seasonal_adjustment === 'string' ? seasons[meta.metadata.fred_seasonal_adjustment] : null
      const definition = typeof meta.metadata.definition === 'string' && meta.metadata.definition
      const basis = typeof meta.metadata.reference_period === 'string' && meta.metadata.reference_period
      const publisher = typeof meta.metadata.source_organization === 'string' && meta.metadata.source_organization
      const note = typeof meta.metadata.license_note === 'string' && meta.metadata.license_note
      const sourceUrl = typeof meta.metadata.source_url === 'string' ? meta.metadata.source_url : undefined
      return <div key={meta.id} className="space-y-1">
        <p><SourceLink
          url={sourceUrl}
          label={`${meta.source} · ${meta.metadata.native_key ?? meta.source_series_id}`}
        /> · {meta.frequency} · {units}{adjustment ? ` · ${adjustment}` : ''}{basis ? ` · ${basis}` : ''}</p>
        {publisher ? <p>{publisher}</p> : null}
        {definition ? <p>{definition}</p> : null}
        {note ? <p>{note}</p> : null}
        {meta.publisher_vintage_records ? <p>Publisher vintages in catalog</p> : null}
      </div>
    })}
  </div>
}

function latestObservation({ time, value }: SeriesDataset) {
  for (let index = value.length - 1; index >= 0; index--) {
    if (value[index] != null) return { date: new Date(time[index]).toISOString().slice(0, 10), value: value[index] }
  }
  return null
}

function ObservationHistory({ histories, catalog, returns }: { histories: EnergyHistory[]; catalog: PublishedCatalog; returns: boolean }) {
  const primary = histories[0]
  const [measure, setMeasure] = useState<Transform>('level')
  const [range, setRange] = useState(primary.meta.frequency === 'annual' ? '20Y' : '5Y')
  const [vintage, setVintage] = useState('latest')
  const [day, setDay] = useState('')
  const [basis, setBasis] = useState('')
  const [compareLatest, setCompareLatest] = useState(false)
  const yearly = years.has(primary.meta.source_series_id) || primary.meta.source_series_id.startsWith('NGDPRSAXDC')
  const archiveSeries = primary.meta.publisher_vintage_records ? primary.meta
    : catalog.series.find(item => item.publisher_vintage_records &&
      item.source_series_id === primary.meta.source_series_id && geography(item) === geography(primary.meta))
  const covered = !!archiveSeries
  const original = revisionIndicators.some(indicator => indicator.code === primary.meta.source_series_id)
  const historical = covered && vintage !== 'latest'
  const requested = archiveSeries && historical && (vintage !== 'asof' || day) ? vintageUrl(archiveSeries.id, catalog.generation, vintage, vintage === 'asof' ? day : basis) : ''
  const archive = useApi(signal => requested
    ? getJson<VintageArchive>(requested, signal).then(data => ({ requested, data }))
    : Promise.resolve(null), [requested])
  const definitions = vintage === 'first' || vintage === 'original' ? earlierDefinitions(archive.data?.data) : []
  const active = archive.data?.requested === requested ? archive.data.data : null
  const historyLabel = vintage === 'asof' ? `As of ${day} (UTC)` : vintage === 'original' ? 'Original release match' : 'First archived edition'
  const inputs = useMemo(() => {
    const current = histories.map(history => ({
      label: label(catalog, geography(history.meta)),
      history: history.meta.source_series_id === 'T10Y2Y'
        ? { ...history, meta: { ...history.meta, unit: 'pp' } } : history,
    }))
    if (!historical) return current
    if (!active?.definition || !active.points.some(point => point.value != null)) return []
    const definition = active.definition
    const unit = active.comparable ? current[0].history.meta.unit : definition.units === 'Percent' ? '%' : definition.units
    const selected = {
      label: historyLabel,
      history: { ...primary, meta: { ...primary.meta, id: `${archiveSeries?.id ?? primary.meta.id}-vintage`, source: 'Publisher editions', unit,
        frequency: definition.frequency, stale: false, freshness_status: undefined }, points: active.points },
    }
    return compareLatest && active.comparable ? [selected, { ...current[0], label: `Latest revised (${primary.meta.source})` }] : [selected]
  }, [histories, catalog, historical, active, primary, archiveSeries, historyLabel, compareLatest])
  const resolved = useMemo(() => macroTimeseries(inputs, measure), [inputs, measure])
  const latest = resolved.series.map(({ source, unit }, index) => ({
    ...inputs[index], unit, observation: latestObservation(source),
  }))
  const window = resolved.domain ? presetWindow(resolved.domain, range) : null
  const checked = active?.last_as_of
  const unavailable = !active?.first_date ? 'No historical vintage coverage is available.'
    : vintage === 'asof' && checked && day > checked ? `The archive supports dates through ${checked} UTC.`
    : !active.definition ? 'The historical series definition is unavailable for this selection.'
    : vintage === 'original' ? 'No original readings could be matched to the publisher release calendar in this definition.'
    : 'No numeric observations for this vintage and measure.'
  return <Panel title={primary.meta.title}>
    <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
      {latest.map(({ history: { meta }, label: seriesLabel, unit, observation }, index) =>
        <div key={meta.id} className="min-w-40">
          <div className="text-xs text-muted">
            {seriesLabel}
            {meta.sync_status === 'retired' ? ' · Retained archive' : meta.stale ? ' · Stale' : ''}
            {(!historical || index > 0) && meta.sync_status === 'error' ? ' · Last normalization failed' : ''}
          </div>
          <div className="font-mono text-lg text-foreground">{formatValue(observation?.value, unit)}</div>
          {observation ? <div className="text-xs text-muted">Observation {periodLabel(observation.date, meta.frequency)}</div> : null}
        </div>)}
      <div className="ml-auto flex flex-wrap items-end gap-3">
        {covered ? <Select title="Vintage" value={vintage} onChange={value => {
          setVintage(value)
          setBasis('')
        }}>
          <option value="latest">{primary.meta.source === 'FRED' ? 'Current observations unavailable' : 'Latest revised'}</option>
          <option value="first">First archived edition</option>
          {original ? <option value="original">Originally reported (where matched)</option> : null}
          <option value="asof">As of a historical date</option>
        </Select> : null}
        {historical && vintage === 'asof' ? <label className="text-xs text-muted">As of date (UTC)
          <input type="date" value={day} max={new Date(Date.now() - 86400_000).toISOString().slice(0, 10)}
            onChange={event => setDay(event.target.value)}
            className="mt-1 block rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground" />
        </label> : null}
        {definitions.length ? <Select title="Series definition" value={basis} onChange={setBasis}>
          <option value="">Current definition</option>
          {definitions.map(era => <option key={era.end} value={era.end}>{era.definition.units} ({era.start} to {era.end})</option>)}
        </Select> : null}
        {yearly || returns ? <Select title="Measure" value={measure} onChange={value => setMeasure(value as Transform)}>
          <option value="level">Level</option>
          {yearly ? <option value="yoy_pct">Year-over-year change</option> : null}
          {returns ? <option value="pct_change">Return since previous quote</option> : null}
        </Select> : null}
        <Select title="History" value={range} onChange={setRange}>
          {[...new Set([range, ...resolved.presets])].map(item => <option key={item} value={item}>{item === 'MAX' ? 'All history' : item}</option>)}
        </Select>
      </div>
    </div>
    {historical && active?.definition && active.points.some(point => point.value != null) ? <div className="space-y-1 text-xs text-muted">
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={compareLatest && active.comparable} disabled={!active.comparable}
          onChange={event => setCompareLatest(event.target.checked)} /> Compare with latest revised
      </label>
      {!active.comparable ? <p>The historical and current definitions could not be verified as comparable.</p> : null}
      <p>{active.definition.units} · {active.definition.frequency} · {seasons[active.definition.seasonal_adjustment] ?? active.definition.seasonal_adjustment}</p>
    </div> : null}
    {latest.some(item => item.observation)
      ? <TimeSeriesView key={`${range}/${requested}/${compareLatest}`} resolved={resolved} range={window} height={345}
          zeroLine={measure !== 'level' || primary.meta.source_series_id === 'T10Y2Y'} />
      : historical && requested && archive.loading ? <LoadingState compact label="Loading the historical vintage…" />
      : historical && requested && archive.error ? <ErrorState message={archive.error} />
      : <NoData label={historical ? requested ? unavailable : 'Choose a historical date to view available readings.' : 'No numeric observations for this measure.'} />}
    {historical && vintage === 'asof' ? <p className="text-xs text-muted">Cutoff is the end of the selected UTC day. Publication evidence determines availability. Readings are omitted where release
      timing or the series definition is uncertain.</p> : null}
    {historical && vintage === 'first' ? <p className="text-xs text-muted">The first evidenced edition for each period can contain older observations.</p> : null}
    {historical && vintage === 'original' ? <p className="text-xs text-muted">Shows observations explicitly identified in the publisher’s original release. Coverage varies by period.</p> : null}
    {historical && histories.length > 1 ? <p className="text-xs text-muted">Cross-country comparisons are shown in the latest revised view.</p> : null}
    {measure === 'yoy_pct' ? <p className="text-xs text-muted">Percent change from the same observation period one year earlier.</p> : null}
    {measure === 'pct_change' ? <p className="text-xs text-muted">Percent change from the previous published quote in the displayed quote direction, within five calendar days.</p> : null}
    <Sources histories={historical ? [primary] : histories} />
  </Panel>
}

export function periodLabel(date: string, frequency: EnergyFrequency) {
  if (frequency === 'annual') return date.slice(0, 4)
  if (frequency === 'quarterly') return `${date.slice(0, 4)} Q${Math.ceil(Number(date.slice(5, 7)) / 3)}`
  return frequency === 'monthly' ? date.slice(0, 7) : date
}

function DashboardControls({ catalog, dashboard }: { catalog: PublishedCatalog; dashboard: Dashboard }) {
  const [params, setParams] = useSearchParams()
  const available = new Set(dashboards[dashboard].indicators)
  const rows = currentMacroSeries(catalog.series).filter(series => available.has(series.source_series_id))
  const sortEconomies = (a: string, b: string) => label(catalog, a).localeCompare(label(catalog, b))
  const economies = [...new Set(rows.map(geography))].sort(sortEconomies)
  const economyParam = params.get('economy') ?? ''
  const economy = economies.includes(economyParam) ? economyParam : ''
  const byGroup = new Map<string, MacroSeries[]>()
  for (const series of rows) {
    const group = indicatorGroup(series.source_series_id)
    const members = byGroup.get(group) ?? []
    members.push(series)
    byGroup.set(group, members)
  }
  const indicators = [...new Set([...available].map(indicatorGroup))].flatMap(id => {
    const members = byGroup.get(id)
    return members?.length && (!economy || members.some(item => geography(item) === economy))
      ? [{ id, title: indicatorTitle(members[0]), rows: members }] : []
  })
  const chosen = indicators.find(indicator => indicator.id === indicatorGroup(params.get('indicator') ?? '')) ?? indicators[0]
  if (!chosen) return <NoData label="No observations for these indicators have been published." />
  const series = chosen.rows.find(item => geography(item) === economy) ??
    chosen.rows.find(item => item.country === 'US') ?? chosen.rows[0]
  const peers = chosen.rows.filter(item => geography(item) !== geography(series) && comparable(series, item))
    .sort((a, b) => sortEconomies(geography(a), geography(b)))
  const peer = peers.find(item => geography(item) === params.get('compare'))
  const update = (values: Record<string, string>) => {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next, { preventScrollReset: true })
  }
  return <>
    <div className="grid gap-3 rounded-xl border border-edge bg-panel p-4 sm:grid-cols-3">
      <Select title="Country or region" value={economy} onChange={value => update({ economy: value, compare: '' })}>
        <option value="">All economies</option>
        {economies.map(code => <option key={code} value={code}>{label(catalog, code)}</option>)}
      </Select>
      <Select title="Indicator" value={chosen.id} onChange={indicator => update({ indicator, compare: '' })}>
        {indicators.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
      </Select>
      {peers.length ? <Select title="Compare with" value={peer ? geography(peer) : ''} onChange={compare => update({ compare })}>
        <option value="">None</option>
        {peers.map(item => <option key={item.id} value={geography(item)}>{label(catalog, geography(item))}</option>)}
      </Select> : null}
    </div>
    <Histories key={`${series.id}/${peer?.id ?? ''}`} generation={catalog.generation} series={peer ? [series, peer] : [series]}>
      {histories => histories[0].meta.id === series.id
        ? <ObservationHistory histories={histories} catalog={catalog} returns={dashboard === 'currencies' && series.frequency === 'daily'} />
        : null}
    </Histories>
  </>
}

export default function MacroPage({ dashboard }: { dashboard: Dashboard }) {
  const { title, subtitle, sources } = dashboards[dashboard]
  return <div className="space-y-4">
    <PageHeader eyebrow="Macro" title={title} subtitle={subtitle} sources={sources} />
    <Catalog>{catalog => <DashboardControls catalog={catalog} dashboard={dashboard} />}</Catalog>
  </div>
}

function Curve({ histories, curve }: { histories: EnergyHistory[]; curve: typeof yieldCurves[number] }) {
  const [date, setDate] = useState('')
  const [compare, setCompare] = useState('')
  const dates = useMemo(() => matchingCurveDates(histories.map(history => history.points)), [histories])
  const end = dates.at(-1)
  const selected = date || end || ''
  const available = dates.includes(selected)
  const compareAvailable = !!compare && dates.includes(compare) && compare !== selected
  const spec = useMemo<ComparisonSpec>(() => {
    const x = BigInt64Array.from(curve.maturities, item => BigInt(item.months))
    const snapshot = (observation: string, index: number) => {
      const values = curve.maturities.map(({ id }) =>
        histories.find(history => history.meta.source_series_id === id)?.points.find(point => point.date === observation)?.value ?? null)
      return { id: observation, label: observation, kind: 'line' as const, color: colors[index], unit: '%',
        data: { x, value: Float64Array.from(values, value => value ?? 0), present: Uint8Array.from(values, value => Number(value != null)) } }
    }
    return { axis: 'numeric', formatX: months => months % 12 === 0 ? `${months / 12}Y` : `${months}M`,
      series: [snapshot(selected, 0), ...(compareAvailable ? [snapshot(compare, 1)] : [])] }
  }, [histories, curve, selected, compare, compareAvailable])
  if (!end) return <NoData label="The published maturities have no common observation date." />
  return <Panel title={curve.title}>
    <div className="flex flex-wrap gap-4">
      {[{ label: 'Observation date', value: selected, change: setDate }, { label: 'Compare date', value: compare, change: setCompare }].map(control =>
        <label key={control.label} className="text-xs text-muted">{control.label}
          <input type="date" min={dates[0]} max={end} value={control.value} onChange={event => control.change(event.target.value)}
            className="mt-1 block rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground" />
        </label>
      )}
    </div>
    {available ? <ComparisonChart spec={spec} height={340} ariaLabel={curve.title} />
      : <NoData label="No complete curve on this date. Choose a trading day with all five yields." />}
    {compare && !compareAvailable && compare !== selected ? <p
      role="status"
      className="text-sm text-muted"
    >No complete curve on the comparison date.</p> : null}
    <Sources histories={histories} />
  </Panel>
}

function CurveControls({ catalog }: { catalog: PublishedCatalog }) {
  const [selected, setSelected] = useState('')
  const curves = yieldCurves.flatMap(curve => {
    const series = curve.maturities.flatMap(({ id }) =>
      catalog.series.find(item => item.source === curve.source && item.source_series_id === id) ?? [])
    return series.length === curve.maturities.length ? [{ curve, series }] : []
  })
  const current = curves.find(item => item.curve.id === selected) ?? curves[0]
  if (!current) return <NoData label="No complete yield curve has been published." />
  return <>
    <Select title="Yield curve" value={current.curve.id} onChange={setSelected}>
      {curves.map(({ curve }) => <option key={curve.id} value={curve.id}>{curve.title}</option>)}
    </Select>
    <Histories key={current.curve.id} generation={catalog.generation} series={current.series}>
      {histories => histories.length === current.series.length ? <Curve histories={histories} curve={current.curve} /> : null}
    </Histories>
  </>
}

export function TreasuryCurvePage() {
  return <div className="space-y-4">
    <PageHeader eyebrow="Macro · Fixed income" title="Government yield curves"
      subtitle="Compare historical curves at five tenors. Each curve uses one observation date." sources={['us_macro', 'ecb']} />
    <Catalog>{catalog => <CurveControls catalog={catalog} />}</Catalog>
  </div>
}

function Differential({ histories, title }: { histories: EnergyHistory[]; title: string }) {
  const [range, setRange] = useState('5Y')
  const resolved = useMemo(() => {
    const [left, right] = histories
    const history = {
      ...left, meta: { ...left.meta, id: 'policy-differential', source_series_id: 'policy-differential', unit: 'pp' },
      points: rateDifference(left.points, right.points),
    }
    return macroTimeseries([{ history, label: title }])
  }, [histories, title])
  const latest = latestObservation(resolved.series[0].source)
  const window = resolved.domain ? presetWindow(resolved.domain, range) : null
  return <Panel title={title}>
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <p className="font-mono text-lg text-foreground">{formatValue(latest?.value, 'pp', true)}</p>
        {latest ? <p className="text-xs text-muted">Observation {periodLabel(latest.date, histories[0].meta.frequency)}</p> : null}
      </div>
      <Select title="History" value={range} onChange={setRange}>
        {resolved.presets.map(item => <option key={item} value={item}>{item === 'MAX' ? 'All history' : item}</option>)}
      </Select>
    </div>
    {latest ? <TimeSeriesView key={range} resolved={resolved} range={window} height={345} zeroLine /> :
      <NoData label="No matching observations for the two rates." />}
    <Sources histories={histories} />
  </Panel>
}

function DifferentialControls({ catalog, sovereign }: { catalog: PublishedCatalog; sovereign: boolean }) {
  const [leftId, setLeft] = useState('')
  const [rightId, setRight] = useState('')
  const choices = catalog.series.filter(item => sovereign
    ? item.source === 'OECD' && sovereignYields.includes(item.source_series_id)
    : item.source === 'BIS' && item.source_series_id === bisPolicyRate)
    .sort((a, b) => label(catalog, geography(a)).localeCompare(label(catalog, geography(b))))
  const legacy = sovereign ? [] : rateDifferential.flatMap(id =>
    currentMacroSeries(catalog.series).find(item => item.source_series_id === id) ?? [])
  const left = choices.find(item => item.id === leftId) ?? choices.find(item => item.country === 'US') ?? choices[0]
  const peers = left ? choices.filter(item => item.id !== left.id && comparable(left, item)) : []
  const right = peers.find(item => item.id === rightId) ?? peers.find(item => geography(item) === (sovereign ? 'DE' : 'Euro area')) ?? peers[0]
  const useLegacy = legacy.length === 2 && (leftId === 'legacy' || !left || !right)
  const pair = useLegacy ? legacy : left && right ? [left, right] : []
  if (!pair.length) return <NoData label="At least two comparable rates must be published." />
  const title = useLegacy ? 'Effective federal funds rate less ECB deposit facility rate'
    : `${label(catalog, geography(pair[0]))} minus ${label(catalog, geography(pair[1]))}`
  return <>
    {choices.length > 1 ? <div className="grid gap-3 sm:grid-cols-2">
      <Select title="Base economy" value={useLegacy ? 'legacy' : left.id} onChange={setLeft}>
        {choices.map(item => <option key={item.id} value={item.id}>{label(catalog, geography(item))}</option>)}
        {legacy.length === 2 ? <option value="legacy">U.S.–euro area (daily)</option> : null}
      </Select>
      {!useLegacy ? <Select title="Subtract" value={right.id} onChange={setRight}>
        {peers.map(item => <option key={item.id} value={item.id}>{label(catalog, geography(item))}</option>)}
      </Select> : null}
    </div> : null}
    <Histories key={pair.map(item => item.id).join('/')} generation={catalog.generation} series={pair}>
      {histories => histories.length === 2 ? <Differential histories={histories} title={title} /> : null}
    </Histories>
  </>
}

export function RateDifferentialPage({ sovereign = false }: { sovereign?: boolean }) {
  return <div className="space-y-4">
    <PageHeader eyebrow={sovereign ? 'Macro · Fixed income' : 'Macro · Foreign exchange'}
      title={sovereign ? 'Sovereign yield spreads' : 'Policy rate differentials'}
      subtitle={sovereign ? 'Differences between OECD 10-year government yields for the same month.'
        : 'Choose two economies to subtract their BIS month-end policy rates. The daily U.S.–euro area series is also available.'}
      sources={sovereign ? ['us_macro'] : ['us_macro', 'bis']} />
    <Catalog>{catalog => <DifferentialControls catalog={catalog} sovereign={sovereign} />}</Catalog>
  </div>
}
