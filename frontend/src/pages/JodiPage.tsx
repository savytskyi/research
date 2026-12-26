import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { jodiDefinitions, type SeriesDefinition } from '../../shared/config/seriesMetadata'
import { currentStats, filterRange, latestValid, transformSeries, type RangeKey } from '../../shared/lib/stats'
import { formatValue, ordinalPercentile } from '../../shared/lib/format'
import { describeSeries } from '../lib/signals'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { CoverageWarning } from '../components/CoverageWarning'
import { Freshness } from '../components/Freshness'
import { StatsStrip } from '../components/StatsStrip'
import { RangeControl, SegmentedControl } from '../components/Controls'
import { TimeSeriesChart, type ChartSeries } from '../components/TimeSeriesChart'
import { SeriesExplanation } from '../components/SeriesExplanation'
import { LabelBadge, MovementBadge } from '../components/SignalBadge'
import { DataFreshness } from '../components/DataFreshness'

type JodiMode = 'level' | 'change' | 'yoy' | 'average12' | 'percentile'

const modes: Array<{ value: JodiMode; label: string }> = [
  { value: 'level', label: 'Absolute' }, { value: 'change', label: 'MoM change' },
  { value: 'yoy', label: 'YoY change' }, { value: 'average12', label: '12M average' },
  { value: 'percentile', label: 'Percentile' }
]

const extraDefinitions: Record<string, SeriesDefinition> = {
  exports: {
    id: 'exports',
    name: 'JODI Reported Crude Exports',
    shortName: 'Reported crude exports',
    source: 'JODI Oil',
    sourceCode: 'CRUDEOIL / TOTEXPSB',
    unit: 'KBD',
    frequency: 'monthly',
    description: 'Reported crude exports across countries that supplied an observation.',
    whyItMatters: 'Exports show international crude flows and exporter availability.',
    bullishWhen: 'Interpret in country and destination context; higher aggregate exports add available traded supply.',
    bearishWhen: 'Interpret in context; lower exports can reflect supply constraint or weaker demand.',
    bullishDirection: 'contextual',
    caveats: 'Country reporting coverage and trade timing vary. The global sum is not a net balance.',
    defaultTransform: 'level',
    supportsSeasonality: false
  },
  imports: {
    id: 'imports',
    name: 'JODI Reported Crude Imports',
    shortName: 'Reported crude imports',
    source: 'JODI Oil',
    sourceCode: 'CRUDEOIL / TOTIMPSB',
    unit: 'KBD',
    frequency: 'monthly',
    description: 'Reported crude imports across countries that supplied an observation.',
    whyItMatters: 'Imports help locate demand centers and shifts in trade flows.',
    bullishWhen: 'Higher imports can indicate stronger crude demand in an importing country.',
    bearishWhen: 'Lower imports can indicate weaker crude demand, but domestic production and inventories matter.',
    bullishDirection: 'contextual',
    caveats: 'Global imports and exports should not be expected to match because reporting coverage and definitions vary.',
    defaultTransform: 'level',
    supportsSeasonality: false
  },
  inventories: {
    id: 'inventories',
    name: 'JODI Reported Crude Closing Stocks',
    shortName: 'Reported crude stocks',
    source: 'JODI Oil',
    sourceCode: 'CRUDEOIL / CLOSTLV',
    unit: 'KBBL',
    frequency: 'monthly',
    description: 'Month-end crude closing stocks reported by available countries.',
    whyItMatters: 'Stocks are a physical buffer and a residual of flows.',
    bullishWhen: 'Stocks draw on a stable reporting-country basis.',
    bearishWhen: 'Stocks build on a stable reporting-country basis.',
    bullishDirection: 'lower',
    caveats: 'Incomplete coverage can overwhelm the change in a raw global sum.',
    defaultTransform: 'level',
    supportsSeasonality: false
  },
  'refinery-intake': {
    id: 'refinery-intake',
    name: 'JODI Reported Crude Refinery Intake',
    shortName: 'Reported refinery intake',
    source: 'JODI Oil',
    sourceCode: 'CRUDEOIL / REFINOBS',
    unit: 'KBD',
    frequency: 'monthly',
    description: 'Reported crude intake into refineries.',
    whyItMatters: 'Refinery intake is a physical crude-demand/disappearance proxy.',
    bullishWhen: 'Intake increases on a well-covered basis.',
    bearishWhen: 'Intake falls persistently on a well-covered basis.',
    bullishDirection: 'higher',
    caveats: 'Maintenance, outages, and reporting coverage cause monthly swings.',
    defaultTransform: 'level',
    supportsSeasonality: false
  }
}

export function JodiPage() {
  const { view } = useParams()
  return view === 'balance' ? <JodiBalancePage /> : <JodiSeriesPage />
}

function JodiSeriesPage() {
  const params = useParams()
  const navigate = useNavigate()
  const countryFromRoute = params.country
  const view = countryFromRoute || params.view === 'overview' ? 'production' : params.view || 'production'
  const definition = jodiDefinitions[view as keyof typeof jodiDefinitions] || extraDefinitions[view] || jodiDefinitions.production
  const { data, error, loading } = useApi(signal => api.jodi(view, countryFromRoute, signal), [view, countryFromRoute])
  const [range, setRange] = useState<RangeKey>('10Y')
  const [mode, setMode] = useState<JodiMode>('level')

  const levelPoints = useMemo(() => {
    if (!data) return []
    return data.points.map((point) => ({ ...point, value: countryFromRoute ? point.value : point.rawGlobalValue }))
  }, [data, countryFromRoute])
  const basePoints = useMemo(() => {
    if (!data) return []
    return data.points.map((point) => ({
      ...point,
      value: countryFromRoute ? point.value : mode === 'change' ? point.commonCountryChange : point.rawGlobalValue,
      coverageGated: countryFromRoute ? null : point.gatedValue
    }))
  }, [data, countryFromRoute, mode])
  const chart = useMemo(() => {
    if (!data) return []
    if (mode === 'level' || mode === 'change') return filterRange(basePoints, range)
    const prepared = basePoints.map((point) => ({ ...point, value: countryFromRoute ? point.value : point.gatedValue }))
    return filterRange(transformSeries(prepared, mode, 'monthly'), range)
  }, [data, basePoints, mode, range, countryFromRoute])
  const stats = useMemo(() => currentStats(levelPoints), [levelPoints])
  const signal = useMemo(() => {
    if (!levelPoints.length) return null
    const latest = data?.points.at(-1)
    if (!countryFromRoute && latest && !latest.complete) return {
      movement: 'unavailable' as const,
      extreme: 'none' as const,
      reasons: [
        `Latest raw total fails the reporting-coverage gate (${Math.round((data?.meta.minimumCoverage ?? 0.9) * 100)}% of countries and ${((data?.meta.minimumVolumeCoverage ?? 0.97) * 100).toFixed(0)}% of their usual volume).`,
        'Use the common-country MoM view before interpreting direction.'
      ]
    }
    return describeSeries(levelPoints, definition)
  }, [levelPoints, definition, data, countryFromRoute])

  if (loading) return <LoadingState label="Aggregating JODI reporting countries…" />
  if (error || !data) return <ErrorState message={error || 'No JODI data returned'} />
  const latestCoverage = data.points.at(-1)
  const selectedCountry = data.countries.find((item) => item.code === countryFromRoute)
  const title = selectedCountry ? `${selectedCountry.name} · ${definition.name.replace('JODI Reported ', '')}` : definition.name
  const chartSeries: ChartSeries[] = mode === 'level' && !countryFromRoute
    ? [
      {
        key: 'value',
        name: 'Raw reported-country total',
        color: 'rgb(var(--color-muted))',
        dashed: true
      },
      {
        key: 'coverageGated',
        name: 'Coverage-gated total',
        color: '#4cc9f0'
      }
    ]
    : [{
      key: 'value',
      name: mode === 'change' && !countryFromRoute ? 'Common-country MoM change' : modes.find((item) => item.value === mode)?.label || 'Value',
      color: '#4cc9f0',
      type: mode === 'change' || mode === 'yoy' ? 'bar' : 'line'
    }]
  const chartUnit = mode === 'percentile' ? 'percentile' : definition.unit

  return (
    <div className="space-y-4">
      <PageHeader
        eyebrow="JODI Oil · Monthly physical data"
        title={title}
        subtitle={selectedCountry ? `Country series ${selectedCountry.code}. The reporting coverage warning below describes the reported-country panel.` : 'Partial reported-country panel. Coverage-gated lines break when reporting countries or their usual volume fall below the coverage gate; country stock definitions and reporting coverage can differ.'}
        actions={<CountrySelector
          value={countryFromRoute || ''}
          countries={data.countries}
          onChange={(code) => code ? navigate(`/jodi/country/${code}`) : navigate(`/jodi/${view}`)}
        />}
      />
      {latestCoverage ? <CoverageWarning point={latestCoverage} unit={definition.unit} /> : null}
      {view === 'inventories' ? <Link
        className="text-sm text-accent-text underline"
        to="/energy/inventories"
      >Regional crude and product inventories · separate sources and definitions →</Link> : null}
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-xl border border-edge bg-panel px-4 py-2.5">
        <div className="flex items-center gap-3">
          {signal ? <MovementBadge description={signal} /> : null}
          {stats ? <span className="font-mono text-sm">Latest {formatValue(
            stats.value,
            definition.unit
          )}</span> : null}
        </div>
        {stats ? <Freshness meta={data.meta} observationDate={stats.date} /> : null}
      </div>
      {stats ? <StatsStrip items={[
        { label: 'Latest', value: formatValue(stats.value, definition.unit) },
        {
          label: countryFromRoute ? 'MoM change' : 'Common-country MoM',
          value: formatValue(
            countryFromRoute ? stats.change : latestCoverage?.commonCountryChange,
            definition.unit,
            true
          )
        },
        { label: 'Raw MoM %', value: stats.percentChange == null ? 'No data' : `${stats.percentChange >= 0 ? '+' : ''}${stats.percentChange.toFixed(2)}%` },
        { label: '1Y percentile', value: ordinalPercentile(stats.percentile1y) },
        { label: '5Y percentile', value: ordinalPercentile(stats.percentile5y) },
        {
          label: 'Reporting coverage',
          value: latestCoverage?.coverageRatio == null ? 'Unknown' : `${(latestCoverage.coverageRatio * 100).toFixed(0)}%`,
          detail: latestCoverage ? `${latestCoverage.reportingCount}/${latestCoverage.referenceCount} countries · ${latestCoverage.volumeCoverageRatio == null ? 'n/a' : (latestCoverage.volumeCoverageRatio * 100).toFixed(1) + '%'} of volume` : undefined
        }
      ]} /> : null}
      <section className="rounded-xl border border-edge bg-panel p-3 shadow-panel sm:p-4 lg:p-5">
        <div className="mb-3 flex flex-col justify-between gap-3 xl:flex-row xl:items-center">
          <SegmentedControl
            value={mode}
            options={modes}
            onChange={setMode}
            label="JODI transform"
          />
          <RangeControl
            value={range}
            onChange={setRange}
          />
        </div>
        <TimeSeriesChart data={chart} series={chartSeries} unit={chartUnit} zeroLine={mode === 'change' || mode === 'yoy'} showBrush={range === 'All'} />
      </section>
      <SeriesExplanation
        definition={definition}
        signal={signal || undefined}
        current={stats ? `${definition.shortName} ${stats.change != null && stats.change > 0 ? 'increased' : stats.change != null && stats.change < 0 ? 'decreased' : 'was unchanged'} by ${formatValue(
          Math.abs(stats.change ?? 0),
          definition.unit
        )} in the latest comparable reading. ${!countryFromRoute && latestCoverage && !latestCoverage.complete ? 'The latest raw sum fails the coverage gate, so this direction should be treated cautiously.' : ''}` : 'No usable latest reading.'}
        historical={stats?.percentile5y == null ? 'Not enough data for a five-year percentile.' : `Current level is in the ${ordinalPercentile(stats.percentile5y)} of the last five years. Panel MoM uses the repository’s common-country comparison.`}
      />
    </div>
  )
}

function CountrySelector({ value, countries, onChange }: {
  value: string;
  countries: Array<{
    code: string;
    name: string
  }>;
  onChange: (code: string) => void
}) {
  return (
    <label className="block text-[10px] font-bold uppercase tracking-wider text-muted">Country explorer
      <select
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="mt-1 block w-64 rounded-md border border-edge bg-panel px-3 py-2 text-xs font-medium normal-case tracking-normal text-foreground"
      >
        <option value="">Reported-country panel · partial coverage</option>
        {countries.map((country) => <option key={country.code} value={country.code}>{country.name} · {country.code}</option>)}
      </select>
    </label>
  )
}

function JodiBalancePage() {
  const loaded = useApi(async (signal) => {
    const [model, production, demand] = await Promise.all([api.model(signal), api.jodi('production', undefined, signal), api.jodi('demand', undefined, signal)])
    return { model, production, demand }
  })
  const [range, setRange] = useState<RangeKey>('10Y')
  if (loaded.loading) return <LoadingState label="Loading the existing JODI balance proxy…" />
  if (loaded.error || !loaded.data) return <ErrorState message={loaded.error || 'No model data returned'} />
  const { model, production, demand } = loaded.data
  const points = model.points.map((row) => ({
    date: row.date,
    value: row.simple_balance_coverage_gated_kbd as number | null,
    rawBalance: row.simple_balance_kbd as number | null,
    brent: row.brent_usd_bbl as number | null
  }))
  const rawLatest = latestValid(points, 'rawBalance')
  const gatedLatest = latestValid(points, 'value')
  const latestProduction = production.points.at(-1)
  const latestDemand = demand.points.at(-1)
  const rawValue = rawLatest?.point.rawBalance as number | null
  // The direction comes only from a month that passes both coverage gates. An ungated
  // raw sum moves with which countries reported, not with the physical balance.
  const latestIsGated = gatedLatest != null && gatedLatest.point.date === rawLatest?.point.date
  const latestValue = latestIsGated ? gatedLatest.point.value as number | null : null
  // Descriptive sign only; bullish/bearish labels come from the Oil Market assessment.
  const balanceLabel = latestValue == null ? 'No gated value' : latestValue > 0 ? 'Production above demand' : latestValue < 0 ? 'Demand above production' : 'Balanced'
  const definition: SeriesDefinition = {
    id: 'simple-balance',
    name: 'Simple JODI Physical Balance Proxy',
    shortName: 'Simple balance proxy',
    source: 'Monthly JODI balance model',
    sourceCode: 'simple_balance_kbd / simple_balance_coverage_gated_kbd',
    unit: 'KBD',
    frequency: 'monthly',
    description: 'JODI reported crude production minus JODI reported total-products demand.',
    whyItMatters: 'It is a transparent way to compare two broad reported physical series while keeping its limitations visible.',
    bullishWhen: 'The proxy is negative or falling: reported total-products demand exceeds reported crude production, a deficit-like reading.',
    bearishWhen: 'The proxy is positive or rising: reported crude production exceeds reported total-products demand, a surplus-like reading.',
    bullishDirection: 'lower',
    caveats: 'This is not a complete global liquids balance. It subtracts total-products demand from crude-only production, and both inputs depend on country coverage. Do not compare it with an IEA balance.',
    defaultTransform: 'level',
    supportsSeasonality: false
  }
  return (
    <div className="space-y-4">
      <PageHeader
        eyebrow="JODI · Existing derived feature"
        title="Simple JODI Physical Balance Proxy"
        subtitle="Uses the exact formula already generated by pipeline/02_build_monthly_model_table.py. It is not labeled as a global oil supply/demand balance."
      />
      <div className="grid gap-3 lg:grid-cols-2">
        {latestProduction ? <div>
          <p className="mb-1 text-[10px] font-bold uppercase tracking-wider text-muted">Production coverage</p>
          <CoverageWarning point={latestProduction} />
        </div> : null}
        {latestDemand ? <div>
          <p className="mb-1 text-[10px] font-bold uppercase tracking-wider text-muted">Demand coverage</p>
          <CoverageWarning point={latestDemand} />
        </div> : null}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-xl border border-edge bg-panel px-4 py-2.5">
        <div className="flex items-center gap-3">
          <LabelBadge label={balanceLabel} />
          {latestIsGated ? <span className="font-mono text-sm">Gated latest {formatValue(
            latestValue,
            'KBD',
            true
          )}</span> : <>
            <span className="font-mono text-sm">Raw latest {formatValue(
              rawValue,
              'KBD',
              true
            )}</span>
            {rawLatest ? <span className="text-xs text-amber">Latest month fails the coverage gates, so no direction is shown</span> : null}
          </>}
        </div>
        {rawLatest ? <Freshness
          meta={{
            ...model.meta,
            id: 'simple-balance',
            source: model.meta.source,
            frequency: 'monthly',
            unit: 'KBD',
            availableDate: production.meta.availableDate,
            releaseSchedule: 'jodi_monthly'
          }}
          observationDate={rawLatest.point.date}
        /> : null}
      </div>
      <section className="rounded-xl border border-edge bg-panel p-3 shadow-panel sm:p-4 lg:p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold">Balance proxy and Brent</h2>
            <DataFreshness sources={[
              'jodi',
              'pricing'
            ]} />
            <p className="mt-1 text-xs text-muted">Solid balance line is coverage-gated; the raw reported balance remains dashed.</p>
          </div>
          <RangeControl
            value={range}
            onChange={setRange}
          />
        </div>
        <TimeSeriesChart
          data={filterRange(
            points,
            range
          )}
          series={[
            {
              key: 'rawBalance',
              name: 'Raw reported proxy',
              color: '#64748b',
              dashed: true
            },
            {
              key: 'value',
              name: 'Coverage-gated proxy',
              color: '#4cc9f0'
            },
            {
              key: 'brent',
              name: 'Brent monthly average',
              color: '#f5b942',
              yAxisId: 'right'
            }
          ]}
          unit="KBD"
          rightUnit="USD/barrel"
          zeroLine
          showBrush={range === 'All'}
        />
      </section>
      <SeriesExplanation
        definition={definition}
        current={latestValue == null ? (rawValue == null ? 'No current proxy value.' : `The latest month fails the coverage gates (raw proxy ${formatValue(
          rawValue,
          'KBD',
          true
        )}), so its sign reflects which countries reported and no direction is inferred.`) : `Physical context: the latest coverage-gated proxy is ${formatValue(
          latestValue,
          'KBD',
          true
        )}. ${latestValue > 0 ? 'Reported crude production exceeds reported total-products demand.' : latestValue < 0 ? 'Reported total-products demand exceeds reported crude production.' : 'The two reported totals are equal.'}`}
        historical="The chart overlays monthly Brent only for visual comparison. Co-movement or divergence does not establish causality or predictive power."
      />
    </div>
  )
}
