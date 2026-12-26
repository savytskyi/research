import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api } from '../lib/api'
import { commercialPositionObservation, cotPriceObservation, matchCotPrices } from '../lib/cotInterpretation'
import { useApi } from '../hooks/useApi'
import type { CotPoint, TimePoint } from '../../shared/types/data'
import type { SeriesDefinition } from '../../shared/config/seriesMetadata'
import { cotWeeklyChange, weeklyCot, reportChange } from '../../shared/lib/cotChanges'
import { filterRange, latestValid, midpointPercentile, validValues, valuesSince, zScore, type RangeKey } from '../../shared/lib/stats'
import { compactNumber, formatValue, ordinalPercentile } from '../../shared/lib/format'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { ResearchActions } from '../components/ResearchActions'
import { positioningActions } from '../lib/researchActions.ts'
import { RangeControl, SegmentedControl } from '../components/Controls'
import { TimeSeriesChart, type ChartSeries } from '../components/TimeSeriesChart'
import { StatsStrip } from '../components/StatsStrip'
import { Freshness } from '../components/Freshness'
import { AssessmentBadge, LabelBadge } from '../components/SignalBadge'
import { PercentileGauge } from '../components/PercentileGauge'
import { SeriesExplanation } from '../components/SeriesExplanation'
import { crowdingRiskText, netPositionText, positioningLabel, weeklyFlowLabel } from '../../shared/lib/positioningTerms'
import { legSource, positioningLink, REPORT_OPTIONS, REPORTS, type CotReport, type LegId } from '../lib/specPositioning'

/** Markets with a separate futures-and-options combined history (/api/cot/<id>_fo); the rest are futures only. */
const COMMODITY_COT_IDS = new Set(['cftc-023651', 'cftc-085692', 'cftc-088691', 'cftc-084691', 'cftc-002602', 'cftc-001602', 'cftc-005602'])
const COMBINED_IDS = new Set(['wti', 'brent', 'wti_ice', ...COMMODITY_COT_IDS])
/** Aggregate-panel leg of each instrument, for its collector in the selected report (lib/specPositioning legSource). */
const INSTRUMENT_LEG: Record<string, LegId> = { wti: 'nymex_wti', wti_ice: 'ice_wti', brent: 'ice_brent' }

type ManagedMode = 'long-short' | 'net' | 'net-pct' | 'change' | 'zscore'

const managedModes: Array<{ value: ManagedMode; label: string }> = [
  { value: 'long-short', label: 'Long vs short' },
  { value: 'net', label: 'Net' },
  { value: 'net-pct', label: 'Net % OI' },
  { value: 'change', label: 'Weekly net change' },
  { value: 'zscore', label: '3Y z-score' }
]

/** Report-specific wording: futures-only contracts vs futures-equivalent contracts of the combined report. */
export function cotReportText(report: CotReport) {
  return report === 'combined'
    ? {
      unit: 'futures-equivalent contracts',
      contracts: 'futures-equivalent contracts (futures plus delta-adjusted options) from the futures-and-options combined report',
      source: 'CFTC/ICE Disaggregated COT, futures and options combined',
      caveat: ' Option positions enter as delta-adjusted futures equivalents, so a weekly change can come from option deltas moving with price as well as from trades.'
    }
    : {
      unit: 'contracts',
      contracts: 'reported futures contracts from the futures-only report',
      source: 'CFTC/ICE Disaggregated COT, futures only',
      caveat: ''
    }
}

function cotDefinition(view: string, name: string, report: CotReport): SeriesDefinition {
  const t = cotReportText(report)
  if (view === 'producers') return {
    id: 'producer-net',
    name: `${name} Producer / Merchant Positioning`,
    shortName: 'Producer/merchant net',
    source: t.source,
    sourceCode: 'producer_merchant_long / short / net',
    unit: t.unit,
    frequency: 'weekly',
    description: `Long, short, and net ${t.contracts} for producer/merchant/processor/user participants.`,
    whyItMatters: 'Commercial participants are closely connected to the physical commodity and commonly use futures to hedge price exposure.',
    bullishWhen: 'Commercial hedging decreases or net positioning rises, but only as contextual/contrarian information.',
    bearishWhen: 'Commercial short hedging increases, which can suggest more price exposure is being locked, but it is not simple directional speculation.',
    bullishDirection: 'contextual',
    caveats: `Do not score commercial positions like managed money. A short commercial position may be a normal hedge against physical production.${t.caveat}`,
    defaultTransform: 'level',
    supportsSeasonality: false
  }
  if (view === 'swap-dealers') return {
    id: 'swap-net',
    name: `${name} Swap Dealer Positioning`,
    shortName: 'Swap dealer net',
    source: t.source,
    sourceCode: 'swap_dealer_long / short / net',
    unit: t.unit,
    frequency: 'weekly',
    description: `Long, short, and net ${t.contracts} attributed to swap dealers.`,
    whyItMatters: 'Swap-dealer positions can reveal changes in client flow, intermediation, and hedging activity.',
    bullishWhen: 'There is no universally bullish reading; changes are interpreted in client/intermediation context.',
    bearishWhen: 'There is no universally bearish reading; a larger short does not necessarily mean a dealer is making a directional bet.',
    bullishDirection: 'contextual',
    caveats: `Swap positions often offset client exposure. Treat them as context, not simple speculation.${t.caveat}`,
    defaultTransform: 'level',
    supportsSeasonality: false
  }
  return {
    id: 'managed-money',
    name: `${name} Managed Money Positioning`,
    shortName: 'Managed money net',
    source: t.source,
    sourceCode: 'managed_money_long / short / net',
    unit: t.unit,
    frequency: 'weekly',
    description: `${t.contracts[0].toUpperCase()}${t.contracts.slice(1)}, held long and short by managed-money participants; net equals long minus short.`,
    whyItMatters: 'Weekly changes show speculative positioning flow, while the historical level shows whether that positioning is crowded.',
    bullishWhen: 'Longs increase, shorts decrease, or net positioning rises. An extremely high level is bullish positioning but also crowded.',
    bearishWhen: 'Longs decrease, shorts increase, or net positioning falls. An extremely low level can also carry contrarian short-covering risk.',
    bullishDirection: 'higher',
    caveats: `These values are ${t.unit}, not the number of individual traders. Positioning direction and contrarian extreme are separate dimensions; neither predicts price by itself.${t.caveat}`,
    defaultTransform: 'level',
    supportsSeasonality: false
  }
}

function cotChartPoints(points: CotPoint[], price: TimePoint[] | null, native: boolean) {
  return matchCotPrices(points, price ?? []).map((point, index) => ({
    ...point,
    value: point.managedNet,
    managedNetChange: native ? reportChange(points[index - 1], point, 'managedNet') : cotWeeklyChange(points[index - 1], point, 'managedNet', point.managedNetChange)
  }))
}

export function CotPage() {
  const { instrument = 'wti', view = 'managed-money' } = useParams()
  const navigate = useNavigate()
  const [search, setSearch] = useSearchParams()
  const hasCombined = COMBINED_IDS.has(instrument)
  // ?report=combined selects the separate combined report; futures-only stays the default and is never mixed with it.
  const report: CotReport = hasCombined && search.get('report') === 'combined' ? 'combined' : 'futures'
  const setReport = (next: CotReport) => setSearch(previous => {
    const params = new URLSearchParams(previous)
    if (next === 'combined') params.set('report', 'combined')
    else params.delete('report')
    return params
  }, { replace: true })
  const dataId = report === 'combined' ? `${instrument}_fo` : instrument
  const { data: native, error, loading } = useApi(signal => api.cot(dataId, signal), [dataId])
  const [resolution, setResolution] = useState<'native' | 'weekly'>('native')
  const semi = native?.meta.source === 'CFTC' && (native.points.at(-1)?.date ?? '') >= '2026-12-14'
  const allReports = semi && resolution === 'native'
  const data = useMemo(() => native && semi && !allReports ? { ...native, points: weeklyCot(native.points) } : native, [native, semi, allReports])
  const change = allReports ? reportChange : cotWeeklyChange
  const changeLabel = allReports ? 'Since previous report' : 'WoW'
  const changeTitle = allReports ? 'Report change' : 'Weekly change'
  const catalog = useApi(signal => api.cotCatalog(signal))
  const spotId = instrument === 'wti' || instrument === 'brent' ? `${instrument}_daily` : undefined
  const price = useApi(signal => spotId ? api.fred(spotId, signal) : Promise.resolve(null), [spotId])
  const [range, setRange] = useState<RangeKey>('5Y')
  const [mode, setMode] = useState<ManagedMode>(view === 'long-vs-short' ? 'long-short' : 'net')
  const [showPrice, setShowPrice] = useState(false)
  const activeMode: ManagedMode = view === 'long-vs-short' ? 'long-short' : mode

  const chartPoints = useMemo(() => data ? cotChartPoints(data.points, price.data?.points ?? null, !!allReports) : [], [data, price.data, allReports])

  const resolutionPicker = semi ? <SegmentedControl value={resolution} options={[{ value: 'native', label: 'All Reports' }, { value: 'weekly', label: 'Weekly' }]} onChange={setResolution} label="COT resolution" /> : null
  const reportPicker = hasCombined
    ? <SegmentedControl value={report} options={REPORT_OPTIONS} onChange={setReport} label="COT report" />
    : null
  if (loading) return <LoadingState label="Loading positioning contracts…" />
  if (error || !data) return <div className="space-y-3">{reportPicker}{resolutionPicker}<ErrorState message={error || 'No COT data returned'} /></div>
  const contractsText = report === 'combined'
    ? 'These are futures-equivalent contracts from the futures-and-options combined report (options delta-adjusted, futures already included), not number of individual traders.'
    : 'These are reported futures contracts from the futures-only report, not number of individual traders.'
  const contractUnit = cotReportText(report).unit
  // Combined histories have their own collector (cftc_cot_combined; ICE Brent rows come with ice_cot).
  const freshnessSource = report === 'combined'
    ? INSTRUMENT_LEG[instrument] ? legSource(INSTRUMENT_LEG[instrument], 'combined') : 'cftc_cot_combined'
    : undefined
  const aggregateLink = COMMODITY_COT_IDS.has(instrument) ? null : <Link
    to={positioningLink(report)}
    className="text-[11px] font-semibold text-accent-text hover:underline"
    data-testid="aggregate-positioning-link"
  >Aggregate Speculative Oil Positioning (WTI + Brent baskets) →</Link>

  const name = data.meta.name || data.meta.marketName || instrument.toUpperCase()
  const definition = cotDefinition(view, name, report)
  const latest = chartPoints.at(-1)
  if (!data.points.length && semi) return <div>{resolutionPicker}<p>No scheduled weekly final is available.</p></div>
  if (!latest || !latestValid(data.points, 'managedNet')) return <ErrorState message="The selected COT market has no usable positioning rows." />
  const history = allReports ? weeklyCot(data.points, false, true) : data.points
  const net5y = midpointPercentile(latest.managedNet, valuesSince(history, 5, 'managedNet'))
  const net1y = midpointPercentile(latest.managedNet, valuesSince(history, 1, 'managedNet'))
  const net3y = midpointPercentile(latest.managedNet, valuesSince(history, 3, 'managedNet'))
  const netAll = midpointPercentile(latest.managedNet, validValues(history, 'managedNet'))
  const crowdedLong = net5y != null && net5y >= 90
  const crowdedShort = net5y != null && net5y <= 10
  const extreme = crowdedLong ? 'high' : crowdedShort ? 'low' : null
  const levelLabel = positioningLabel(latest.managedNet, extreme)

  const canShowPrice = spotId != null && (view === 'managed-money' || view === 'long-vs-short')
  const showPriceOverlay = showPrice && canShowPrice
  const priceSeries: ChartSeries[] = showPriceOverlay ? [{
    key: 'price',
    name: `${instrument.toUpperCase()} spot price`,
    color: '#37d39a',
    yAxisId: 'right'
  }] : []
  const rightUnit = showPriceOverlay ? 'USD/barrel' : undefined

  const getMainChart = (): { points: TimePoint[]; series: ChartSeries[]; unit: string; rightUnit?: string; zero: boolean } => {
    if (view === 'positioning') return {
      points: data.points.map((point) => ({ ...point, value: point.managedNet })),
      series: [
        {
          key: 'managedNet',
          name: 'Managed money net',
          color: '#4cc9f0'
        },
        {
          key: 'producerNet',
          name: 'Producer / merchant net',
          color: '#f5b942'
        },
        {
          key: 'swapNet',
          name: 'Swap dealer net',
          color: '#8b5cf6'
        }
      ],
      unit: contractUnit,
      zero: true
    }
    if (view === 'producers') return {
      points: data.points.map((point) => ({ ...point, value: point.producerNet })),
      series: [
        {
          key: 'producerLong',
          name: 'Commercial long',
          color: '#37d39a'
        },
        {
          key: 'producerShort',
          name: 'Commercial short',
          color: '#ff6b6b'
        },
        {
          key: 'producerNet',
          name: 'Commercial net',
          color: '#f5b942'
        }
      ],
      unit: contractUnit,
      zero: true
    }
    if (view === 'swap-dealers') return {
      points: data.points.map((point) => ({ ...point, value: point.swapNet })),
      series: [
        {
          key: 'swapLong',
          name: 'Swap long',
          color: '#37d39a'
        },
        {
          key: 'swapShort',
          name: 'Swap short',
          color: '#ff6b6b'
        },
        {
          key: 'swapNet',
          name: 'Swap net',
          color: '#8b5cf6'
        }
      ],
      unit: contractUnit,
      zero: true
    }
    if (view === 'open-interest') return {
      points: data.points.map((point) => ({ ...point, value: point.openInterest })),
      series: [{ key: 'openInterest', name: 'Open interest', color: '#4cc9f0', type: 'area' }], unit: contractUnit, zero: false
    }
    if (activeMode === 'long-short') return {
      points: chartPoints,
      series: [
        {
          key: 'managedLong',
          name: 'Managed money long',
          color: '#37d39a'
        },
        {
          key: 'managedShort',
          name: 'Managed money short',
          color: '#ff6b6b'
        },
        ...priceSeries
      ],
      unit: contractUnit,
      rightUnit,
      zero: false
    }
    const configs = {
      net: { key: 'managedNet', name: 'Managed money net', unit: contractUnit, color: '#4cc9f0' },
      'net-pct': { key: 'managedNetPctOi', name: 'Net as % of open interest', unit: '%', color: '#8b5cf6' },
      change: { key: 'managedNetChange', name: allReports ? 'Change since previous report' : 'Weekly change in managed net', unit: contractUnit, color: '#f5b942' },
      zscore: { key: 'managedNetZ3y', name: 'Managed money net 3Y z-score', unit: 'z-score', color: '#4cc9f0' }
    } as const
    const config = configs[activeMode]
    return {
      points: chartPoints.map((point) => ({ ...point, value: point[config.key] })),
      series: [
        { key: config.key, name: config.name, color: config.color, type: activeMode === 'change' ? 'bar' : 'line' },
        ...priceSeries
      ],
      unit: config.unit,
      rightUnit,
      zero: true
    }
  }

  if (view === 'extremes') {
    const metrics = [
      ['Managed money net · 1Y', net1y, zScore(latest.managedNet, valuesSince(history, 1, 'managedNet'))],
      ['Managed money net · 3Y', net3y, latest.managedNetZ3y],
      ['Managed money net · 5Y', net5y, zScore(latest.managedNet, valuesSince(history, 5, 'managedNet'))],
      ['Managed money net · all history', netAll, zScore(latest.managedNet, validValues(history, 'managedNet'))],
      [
        'Managed money long · 5Y',
        midpointPercentile(
          latest.managedLong,
          valuesSince(
            history,
            5,
            'managedLong'
          )
        ),
        zScore(
          latest.managedLong,
          valuesSince(
            history,
            5,
            'managedLong'
          )
        )
      ],
      [
        'Managed money short · 5Y',
        midpointPercentile(
          latest.managedShort,
          valuesSince(
            history,
            5,
            'managedShort'
          )
        ),
        zScore(
          latest.managedShort,
          valuesSince(
            history,
            5,
            'managedShort'
          )
        )
      ],
      [
        'Producer net · 5Y',
        midpointPercentile(
          latest.producerNet,
          valuesSince(
            history,
            5,
            'producerNet'
          )
        ),
        zScore(
          latest.producerNet,
          valuesSince(
            history,
            5,
            'producerNet'
          )
        )
      ],
      [
        'Swap dealer net · 5Y',
        midpointPercentile(
          latest.swapNet,
          valuesSince(
            history,
            5,
            'swapNet'
          )
        ),
        zScore(
          latest.swapNet,
          valuesSince(
            history,
            5,
            'swapNet'
          )
        )
      ],
      [
        'Open interest · 5Y',
        midpointPercentile(
          latest.openInterest,
          valuesSince(
            history,
            5,
            'openInterest'
          )
        ),
        zScore(
          latest.openInterest,
          valuesSince(
            history,
            5,
            'openInterest'
          )
        )
      ]
    ] as Array<[string, number | null, number | null]>
    return (
      <div className="space-y-4">
        <PageHeader
          eyebrow="COT · Positioning extremes"
          title={`${name} Extremes`}
          subtitle={`Percentiles separate current positioning direction from crowded contrarian risk. ${REPORTS[report].label} report.`}
          actions={<div className="flex flex-wrap items-end gap-2">
            {reportPicker}{resolutionPicker}
            <InstrumentSelector
              current={instrument}
              instruments={catalog.data?.instruments || []}
              onChange={(id) => navigate(`/cot/${id}/extremes${COMBINED_IDS.has(id) && report === 'combined' ? '?report=combined' : ''}`)}
            />
          </div>}
        />
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-edge bg-panel px-4 py-2.5">
          <Freshness
            meta={native?.meta ?? data.meta}
            observationDate={native?.points.at(-1)?.date ?? latest.date}
            source={freshnessSource}
          />
          {aggregateLink}
        </div>
        <section className="rounded-xl border border-edge bg-panel p-5 shadow-panel">
          <div className="mb-5 flex flex-wrap gap-2">
            <LabelBadge
              label={extreme ? `${levelLabel} · 5Y extreme` : `${levelLabel} · not at a 5Y extreme`}
              tone={crowdedLong || crowdedShort ? 'warning' : 'neutral'}
            />
            <span className="text-xs text-muted">Extreme: below 10th or above 90th. Very extreme: below 5th or above 95th.</span>
          </div>
          <div className="grid gap-3 lg:grid-cols-2">
            {metrics.map(([label, value, z]) => <PercentileGauge
              key={label}
              label={label}
              value={value}
              zscore={z}
            />)}
          </div>
        </section>
        <SeriesExplanation
          definition={definition}
          current={`Managed money net is ${compactNumber(latest.managedNet)} ${contractUnit}, in the ${ordinalPercentile(net5y)} of its last five years.`}
          historical="The percentile counts reports below the current value at full weight and ties at half weight, including the current report."
          caveat="Historically high net length can persist alongside a price rally, and historically low net length can persist in a sell-off. The contrarian warning only identifies crowding risk; it is not a trade signal."
        />
      </div>
    )
  }

  const previous = chartPoints.at(-2)
  const longChange = change(previous, latest, 'managedLong')
  const shortChange = change(previous, latest, 'managedShort')
  const netChange = latest.managedNetChange
  const flow = allReports && netChange == null ? 'No comparable report' : weeklyFlowLabel(longChange, shortChange, netChange)
  const chart = getMainChart()
  const displayed = filterRange(chart.points, range)
  const observation = showPriceOverlay ? cotPriceObservation(allReports ? weeklyCot(displayed) : displayed) : null

  return (
    <div className="space-y-4">
      <PageHeader
        eyebrow="COT · Trader positioning"
        title={definition.name}
        subtitle={`${data.meta.marketName || name}. Positions ${latest.date}.${latest.estimatedReleaseDate ? ` Scheduled release ${latest.estimatedReleaseDate}.` : ''} ${contractsText}`}
        actions={<div className="flex flex-wrap items-end gap-2">
          {reportPicker}{resolutionPicker}
          <InstrumentSelector
            current={instrument}
            instruments={catalog.data?.instruments || []}
            onChange={(id) => navigate(`/cot/${id}/${view}${COMBINED_IDS.has(id) && report === 'combined' ? '?report=combined' : ''}`)}
          />
        </div>}
      />
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-xl border border-edge bg-panel px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <LabelBadge label={`${changeTitle}: ${flow}`} />
          {/* The assessment is built from the futures-only series; it is not shown against the combined report. */}
          <AssessmentBadge sourceSeriesId={report === 'combined' ? undefined : instrument === 'wti' ? 'cl_nymex/managed_money_net' : instrument === 'brent' ? 'brent_ice/managed_money_net' : undefined} />
          <LabelBadge label={`Positioning: ${levelLabel}`} tone={crowdedLong || crowdedShort ? 'warning' : 'neutral'} />
          <LabelBadge
            label={`Contrarian risk: ${crowdedLong || crowdedShort ? 'High' : 'Normal'}`}
            tone={crowdedLong || crowdedShort ? 'warning' : 'neutral'}
          />
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Freshness
            meta={native?.meta ?? data.meta}
            observationDate={native?.points.at(-1)?.date ?? latest.date}
            source={freshnessSource}
          />
          {aggregateLink}
        </div>
      </div>
      {report === 'futures' && positioningActions(instrument).length ? <ResearchActions context={{ chart: 'cot', series: instrument }} actions={positioningActions(instrument)} /> : null}
      <StatsStrip items={[
        {
          label: report === 'combined' ? 'Long (futures-equiv.)' : 'Long contracts',
          value: formatValue(
            latest.managedLong,
            'contracts'
          ),
          detail: `${changeLabel} ${formatValue(
            longChange,
            'contracts',
            true
          )}`
        },
        {
          label: report === 'combined' ? 'Short (futures-equiv.)' : 'Short contracts',
          value: formatValue(
            latest.managedShort,
            'contracts'
          ),
          detail: `${changeLabel} ${formatValue(
            shortChange,
            'contracts',
            true
          )}`
        },
        { label: 'Net', value: formatValue(latest.managedNet, 'contracts'), detail: `${changeLabel} ${formatValue(netChange, 'contracts', true)}` },
        { label: 'Net % open interest', value: formatValue(latest.managedNetPctOi, '%') },
        { label: '5Y percentile', value: ordinalPercentile(net5y) },
        { label: '3Y z-score', value: latest.managedNetZ3y == null ? 'No data' : `${latest.managedNetZ3y >= 0 ? '+' : ''}${latest.managedNetZ3y.toFixed(2)}z` }
      ]} />
      <section className="rounded-xl border border-edge bg-panel p-3 shadow-panel sm:p-4 lg:p-5">
        <div className="mb-3 flex flex-col justify-between gap-3 xl:flex-row xl:items-center">
          <div className="flex flex-wrap items-center gap-3">
            {(view === 'managed-money' || view === 'long-vs-short') ? <SegmentedControl
              value={activeMode}
              options={allReports ? managedModes.map(mode => mode.value === 'change' ? { ...mode, label: 'Report change' } : mode) : managedModes}
              onChange={setMode}
              label="Managed-money chart"
            /> : null}
            {canShowPrice ? <label className="flex items-center gap-2 text-xs text-muted"><input
              type="checkbox"
              checked={showPrice}
              onChange={(event) => setShowPrice(event.target.checked)}
            /> Price overlay</label> : null}
          </div>
          <RangeControl value={range} onChange={setRange} />
        </div>
        <TimeSeriesChart
          numericTimeAxis={!!semi}
          data={displayed}
          series={chart.series}
          unit={chart.unit}
          rightUnit={chart.rightUnit}
          zeroLine={chart.zero}
          showBrush={range === 'All'}
        />
        {observation ? <p className="mt-3 rounded-md border border-edge bg-ink/40 px-3 py-2 text-xs text-subtle"><strong>Automated observation:</strong> {observation}.</p> : null}
      </section>
      <SeriesExplanation
        definition={definition}
        current={view === 'producers'
          ? commercialPositionObservation(latest.producerNet, change(previous, latest, 'producerShort'), contractUnit, changeTitle)
          : view === 'swap-dealers'
            ? `Swap dealer net is ${formatValue(latest.swapNet, 'contracts')}; interpret it as client/intermediation context rather than a directional bet.`
            : `${netPositionText(latest.managedNet, contractUnit)}. ${netChange == null
              ? `${changeTitle} in managed-money net is unavailable.`
              : `${changeTitle} in managed-money net was ${formatValue(netChange, contractUnit, true)} (${flow.toLowerCase()}).${report === 'combined' ? ' Changes can include option-delta drift.' : ''}`
            } Positioning is ${levelLabel.toLowerCase()} (5Y).`}
        historical={`Current managed-money net is in the ${ordinalPercentile(net5y)} of the last five years. ${extreme ? crowdingRiskText(
          latest.managedNet,
          extreme
        ) : 'No 5-year crowding extreme is active.'}`}
      />
    </div>
  )
}

function InstrumentSelector({ current, instruments, onChange }: {
  current: string;
  instruments: Array<{
    id: string;
    name: string;
    source: string;
    code: string
  }>;
  onChange: (id: string) => void
}) {
  return (
    <label className="block text-[10px] font-bold uppercase tracking-wider text-muted">
      Instrument
      <select
        value={current}
        onChange={(event) => onChange(event.target.value)}
        className="mt-1 block w-full max-w-sm rounded-md border border-edge bg-panel px-3 py-2 text-xs font-medium normal-case tracking-normal text-foreground"
      >
        {instruments.length ? instruments.map((item) => <option
          key={item.id}
          value={item.id}
        >{item.name}{item.code ? ` · ${item.code}` : ''} ({item.source})</option>) : <option value={current}>Loading instruments…</option>}
      </select>
    </label>
  )
}
