// Chart gallery: every chart type of the shared chart system on one page. Real data goes through ChartConfig and
// ConfiguredChart (the same path as any dashboard page); engine features no real dataset exercises yet use the
// deterministic fixtures in @savytskyi/charts/examples and are labelled "Synthetic".

import { useMemo, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { UIGallery } from './UIGallery'
import { CompactSegmented } from '../components/Controls'
import { useTheme } from '../hooks/useTheme'
import { densities, themes, type Density, type Theme } from '../lib/themePreference'
import { CHART_COLORS, PRICE_DIRECTION } from '@savytskyi/charts/core/theme'
import { PageHeader } from '../components/PageHeader'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import { ConfiguredChart } from '../charts/components/ConfiguredChart'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { CHART_CONFIG_VERSION, type ChartConfig } from '@savytskyi/charts/core/config'
import { formatTimeLabel } from '@savytskyi/charts/core/time'
import { categorySeries, fanSeries, largeLine, largeOhlcv, quadrantScatter, smileSeries, stackedSeries, strikeMatrix } from '@savytskyi/charts/examples'
import { ChartSyncContext, ChartSyncGroup, useSyncField } from '@savytskyi/charts/sync'
import { ComparisonChart, type ComparisonSpec } from '@savytskyi/charts/views/ComparisonChart'
import { MatrixChart } from '@savytskyi/charts/views/MatrixChart'
import { OhlcvChart } from '@savytskyi/charts/views/OhlcvChart'
import { StatisticalChart } from '@savytskyi/charts/views/StatisticalChart'
import { ScatterRowsChart } from '@savytskyi/charts/views/ScatterRowsChart'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import type { OhlcvDataset } from '@savytskyi/charts/core/types'

// Energy catalog IDs (EIA): Cushing, OK crude oil stocks (weekly) and Cushing WTI spot (daily).
const CUSHING_STOCKS = 'energy:67222db5c4c84de18fc9305f092347e4'
const WTI_SPOT = 'energy:045016fb48d201b45bd153f37b1ab1e8'

const PRICE_PREVIEW: ComparisonSpec = {
  axis: 'time',
  formatTime: ms => new Date(ms).toISOString().slice(0, 10),
  series: [{
    id: 'preview-price', label: 'Price (USD/bbl)', unit: 'USD/bbl', color: CHART_COLORS.cyan,
    data: {
      time: BigInt64Array.from([1, 2, 3, 4, 5, 6, 7].map(day => BigInt(Date.UTC(2026, 11, day)))),
      value: Float64Array.of(71, 72.1, 73.24, 72.8, 70.7, 69.55, 70.1),
      present: new Uint8Array(7).fill(1),
    },
  }],
}
const PRICE_PREVIEW_STYLE = { priceDirection: PRICE_DIRECTION }
const PRICE_PREVIEW_REFERENCE = { left: 71 }
const themeOptions = (Object.keys(themes) as Theme[]).map(value => ({ value, label: themes[value].name }))
const densityOptions = (Object.keys(densities) as Density[]).map(value => ({ value, label: densities[value] }))

const SCORE_ROWS = [
  { date: '2026-01-01', value: 18, revision: 3 },
  { date: '2026-02-01', value: 35, revision: -5 },
  { date: '2026-03-01', value: null, revision: 0 },
  { date: '2026-04-01', value: 61, revision: 7 },
  { date: '2026-05-01', value: 65, revision: null },
  { date: '2026-06-01', value: 82, revision: -2 },
]
const SCORE_DOMAIN: [number, number] = [0, 100]

const WATERFALL_ROWS = [
  { label: 'Opening', range: [80, 90] as [number, number], color: '#4cc9f0' },
  { label: 'Production', range: [90, 97] as [number, number], color: '#37d39a' },
  { label: 'Demand', range: [92, 97] as [number, number], color: '#ff6b6b' },
]
const REGIONAL_ROWS = [
  { label: 'United States', value: -7.2 }, { label: 'Europe', value: 4.5 }, { label: 'Asia', value: 1.7 },
]
const SCATTER_ROWS = [{ x: 42, y: 25, name: 'Monthly expiry' }, { x: 42, y: 29, name: 'Weekly expiry' }, { x: 50, y: 24, name: 'Later expiry' }]

const cfg = (c: Omit<ChartConfig, 'version'>): ChartConfig => ({ version: CHART_CONFIG_VERSION, ...c })

const REAL = {
  candles: cfg({
    id: 'g-cl-candles',
    title: 'CL front month · daily candles, volume and roll markers',
    kind: 'ohlcv',
    range: 'MAX',
    priceScale: 'linear',
    series: [{ dataset: 'futures:CL:1d' }]
  }),
  intraday: cfg({ id: 'g-bz-15m', title: 'Brent front month · 15-minute bars', kind: 'ohlcv', range: 'MAX', series: [{ dataset: 'futures:BZ:15m' }] }),
  dualAxis: cfg({
    id: 'g-dual', title: 'WTI futures and spot vs Cushing stocks (two axes)', kind: 'timeseries', range: '1Y', series: [
      { dataset: 'futures:CL:1d', field: 'close', label: 'CL front month close (IBKR last trade)', axis: 'left' },
      { dataset: WTI_SPOT, label: 'WTI Cushing spot (EIA)', axis: 'left', dashed: true },
      { dataset: CUSHING_STOCKS, label: 'Cushing crude stocks (EIA weekly)', axis: 'right', style: 'area' },
    ],
  }),
  rebased: cfg({
    id: 'g-rebased', title: 'Rebased = 100 and weekly change bars', kind: 'timeseries', range: '1Y', zeroLine: true, series: [
      { dataset: CUSHING_STOCKS, label: 'Cushing stocks, weekly change', style: 'bar', transform: 'change', axis: 'right' },
      { dataset: WTI_SPOT, label: 'WTI spot rebased', transform: 'rebase_100', axis: 'left' },
      { dataset: 'futures:CL:1d', field: 'close', label: 'CL close rebased', transform: 'rebase_100', axis: 'left' },
    ],
  }),
  curve: cfg({
    id: 'g-curve',
    title: 'WTI futures curve: latest vs one week and one month earlier',
    kind: 'curve',
    range: 'MAX',
    series: [{ dataset: 'curve:CL' }],
    curve: { changes: true }
  }),
  spreads: cfg({ id: 'g-spreads', title: 'WTI calendar spreads: adjacent delivery months, same-pair change vs one week earlier', kind: 'curve', range: 'MAX',
    series: [{ dataset: 'curve:CL' }], curve: { measure: 'spread', changes: true, snapshots: ['latest', 'week'] } }),
  archival: cfg({
    id: 'g-archival',
    title: 'WTI archival curve by contract rank (EIA, M1–M4)',
    kind: 'curve',
    range: 'MAX',
    series: [{ dataset: 'curve:eia-rank:wti' }]
  }),
  archivalSpreads: cfg({
    id: 'g-archival-spreads',
    title: 'WTI archival rank spreads (M1–M2, M2–M3, M3–M4), change vs one year earlier',
    kind: 'curve',
    range: 'MAX',
    series: [{ dataset: 'curve:eia-rank:wti' }],
    curve: { measure: 'spread', changes: true, snapshots: ['latest', 'year'] }
  }),
  returns: cfg({ id: 'g-returns', title: 'WTI spot · monthly return statistics (15 completed years, 2020 excluded)', kind: 'returns', range: 'MAX',
    series: [{ dataset: WTI_SPOT, label: 'WTI Cushing spot (EIA)' }], returns: { years: 15, exclude: [2020] } }),
  seasonality: cfg({
    id: 'g-season',
    title: 'Cushing stocks · seasonality by ISO week',
    kind: 'seasonality',
    range: 'MAX',
    series: [{ dataset: CUSHING_STOCKS }],
    seasonality: {
      alignment: 'week',
      years: 5,
      aggregate: 'last'
    }
  }),
  heatmap: cfg({
    id: 'g-heat',
    title: 'Cushing stocks · monthly change by year',
    kind: 'heatmap',
    range: 'MAX',
    series: [{
      dataset: CUSHING_STOCKS,
      transform: 'change'
    }],
    matrix: {
      layout: 'year-month',
      aggregate: 'mean',
      scale: 'diverging'
    }
  }),
  scatter: cfg({
    id: 'g-scatter',
    title: 'WTI spot vs Cushing stocks (5 years)',
    kind: 'scatter',
    range: '5Y',
    series: [
      {
        dataset: CUSHING_STOCKS,
        label: 'Cushing stocks'
      },
      {
        dataset: WTI_SPOT,
        label: 'WTI spot'
      }
    ],
    scatter: {
      fit: true,
      recent: 5
    }
  }),
  histogram: cfg({
    id: 'g-hist',
    title: 'WTI spot · daily % change distribution (5 years)',
    kind: 'histogram',
    range: '5Y',
    series: [{
      dataset: WTI_SPOT,
      label: 'WTI spot daily % change',
      transform: 'pct_change'
    }],
    histogram: { bins: 40 }
  }),
  brush: cfg({
    id: 'g-brush',
    title: 'WTI spot with history navigator',
    kind: 'timeseries',
    range: '1Y',
    brush: true,
    series: [{
      dataset: WTI_SPOT,
      label: 'WTI Cushing spot (EIA)'
    }]
  }),
  linkCandles: cfg({ id: 'g-link-1', title: 'Linked 1 · CL candles', kind: 'ohlcv', range: '6M', series: [{ dataset: 'futures:CL:1d' }] }),
  linkLines: cfg({ id: 'g-link-2', title: 'Linked 2 · CL close vs WTI spot', kind: 'timeseries', range: '6M', series: [
    { dataset: 'futures:CL:1d', field: 'close', label: 'CL close' }, { dataset: WTI_SPOT, label: 'WTI spot', dashed: true }] }),
  linkStocks: cfg({ id: 'g-link-3', title: 'Linked 3 · Cushing stocks weekly change', kind: 'timeseries', range: '6M', zeroLine: true, series: [
    { dataset: CUSHING_STOCKS, label: 'Weekly change', style: 'bar', transform: 'change' }] }),
  alignCandles: cfg({
    id: 'g-align-1',
    title: 'CL front month · candles and volume (session axis owner)',
    kind: 'ohlcv',
    range: '3M',
    series: [{ dataset: 'futures:CL:1d' }]
  }),
  alignSpot: cfg({ id: 'g-align-2', title: 'WTI Cushing spot (EIA, daily) and CL close', kind: 'timeseries', range: '3M', series: [
    { dataset: WTI_SPOT, label: 'WTI spot (EIA)' }, { dataset: 'futures:CL:1d', field: 'close', label: 'CL close (IBKR last trade)', dashed: true }] }),
  alignStocks: cfg({ id: 'g-align-3', title: 'Cushing crude stocks (EIA, weekly) · weekly change', kind: 'timeseries', range: '3M', zeroLine: true, series: [
    { dataset: CUSHING_STOCKS, label: 'Weekly change', style: 'bar', transform: 'change' }] }),
}

const SECTIONS = [
  ['candles', 'Candlesticks, OHLC and volume'],
  ['lines', 'Lines, multiple series and two axes'],
  ['bands', 'Areas, bands and bars'],
  [
    'curves',
    'Financial curves'
  ],
  [
    'seasonality',
    'Seasonality'
  ],
  [
    'returns',
    'Monthly return statistics'
  ],
  [
    'matrix',
    'Matrix heatmaps'
  ],
  [
    'stats',
    'Scatter plots and histograms'
  ],
  [
    'events',
    'Events, annotations and regions'
  ],
  [
    'brush',
    'History navigator'
  ],
  [
    'linked',
    'Synchronized group'
  ],
  [
    'aligned',
    'Aligned stack'
  ],
  [
    'large',
    'Large datasets'
  ],
] as const

function Section({ id, title, children, note }: { id: string; title: string; children: ReactNode; note?: ReactNode }) {
  return <section id={id} className="scroll-mt-4 space-y-3" aria-labelledby={`${id}-h`}>
    <h2 id={`${id}-h`} className="text-sm font-semibold text-foreground">{title}</h2>
    {note ? <p className="text-xs text-muted">{note}</p> : null}
    {children}
  </section>
}

function Synthetic({ title, notes, children }: { title: string; notes?: string[]; children: ReactNode }) {
  return <ChartFrame
    title={title}
    subtitle={<span><span className="rounded bg-amber/15 px-1.5 py-0.5 font-semibold text-amber">Synthetic</span> deterministic fixture, not market data</span>}
    status="ready"
    notes={notes}
  >{children}</ChartFrame>
}

const day = (ms: number) => new Date(ms).toISOString().slice(0, 10)

export function ChartGalleryPage() {
  const [search] = useSearchParams()
  return search.get('view') === 'ui' ? <UIGallery /> : <Charts />
}

function Charts() {
  const appearance = useTheme()
  const [theme, setTheme] = useState(appearance.theme)
  const [density, setDensity] = useState(appearance.density)
  const candles = useMemo(() => largeOhlcv(60), [])
  // Calendar spacing: candles follow the shared dates with their own session spacing (positions differ by design).
  const linked = useMemo(() => new ChartSyncGroup({ spacing: 'calendar' }), [])
  // Session spacing: every chart draws on the candles' session axis, so equal timestamps share one x.
  const aligned = useMemo(() => new ChartSyncGroup({ spacing: 'sessions' }), [])
  const fan = useMemo<ComparisonSpec>(() => ({ axis: 'time', series: fanSeries(), formatTime: day }), [])
  const stacked = useMemo<ComparisonSpec>(() => ({ axis: 'time', series: stackedSeries(), formatTime: ms => new Date(ms).toISOString().slice(0, 7) }), [])
  const smile = useMemo<ComparisonSpec>(() => ({ axis: 'numeric', series: smileSeries(), formatX: ticks => `$${(ticks / 100).toFixed(1)}` }), [])
  const quarters = useMemo<ComparisonSpec>(
    () => ({
      axis: 'category',
      series: categorySeries(),
      categories: categorySeries()[0].data.category as string[]
    }),
    []
  )
  const events = useMemo<ComparisonSpec>(() => {
    const series = fanSeries().filter(s => s.id === 'actual').map(s => ({ ...s, data: { ...s.data, present: new Uint8Array(s.data.present.length).fill(1) } }))
    const t = (i: number) => series[0].data.time[i]
    return {
      axis: 'time',
      series,
      formatTime: day,
      regions: [
        {
          startMs: t(40),
          endMs: t(70),
          label: 'Refinery outage',
          fill: 'rgba(248, 113, 113, 0.10)'
        },
        {
          startMs: t(150),
          endMs: t(175),
          label: 'OPEC+ cut window',
          fill: 'rgba(167, 139, 250, 0.12)'
        }
      ],
      annotations: {
        horizontal: [{ side: 'left', value: 72.5, label: 'Budget $72.50' }],
        vertical: [{ timeMs: t(120), label: 'Policy change' }],
        points: [{ timeMs: t(90), side: 'left', value: Number(series[0].data.value[90]), label: 'Annotated point' }],
        events: [
          {
            id: 'e1',
            timeMs: t(20),
            label: 'Inventory report',
            detail: 'Larger draw than expected.'
          },
          {
            id: 'e2',
            timeMs: t(100),
            label: 'Meeting',
            detail: 'Production quota unchanged.'
          }
        ],
      },
    }
  }, [])
  const smileStyle = useMemo(() => ({ formatAxis: { left: (v: number) => `${v.toFixed(0)}%` } }), [])

  return <div className="space-y-6" data-theme={theme} data-density={density}>
    <PageHeader
      eyebrow="Research tools"
      title="Chart gallery"
      subtitle="Every chart type of the shared chart system. Real data is labelled with its source; engine features without real data yet use labelled synthetic fixtures."
    />
    <div className="flex flex-wrap items-center gap-stack">
      <CompactSegmented label="Preview theme" options={themeOptions} value={theme} onChange={setTheme} wrap />
      <CompactSegmented label="Preview density" options={densityOptions} value={density} onChange={setDensity} />
    </div>
    <nav aria-label="Gallery sections" className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
      <Link to="/charts" className="text-accent-text hover:underline">← Charts and builder</Link>
      <Link to="/charts/gallery?view=ui" className="text-accent-text hover:underline">UI gallery</Link>
      {SECTIONS.map(([id, label]) => <a key={id} href={`#${id}`} className="text-muted hover:text-white">{label}</a>)}
    </nav>

    <Section
      id="candles"
      title="Candlesticks, OHLC and volume"
      note="Candles become OHLC bars and then high–low ranges as you zoom out; very long histories are aggregated (level of detail). Price scale: linear, log or % from the first visible bar. Contract rolls are markers on the time axis."
    >
      <Synthetic title="One-minute candlesticks and volume">
        <OhlcvChart data={candles} height={260} legend="SYN" />
      </Synthetic>
      <ConfiguredChart config={REAL.candles} height={440} />
      <ConfiguredChart config={REAL.intraday} height={360} />
    </Section>

    <Section
      id="lines"
      title="Lines, multiple series and two axes"
      note="Lines break across missed periods; the tooltip shows each series' latest observation with its own date."
    >
      <Synthetic title="Price versus session reference" notes={['Line color compares the latest visible observation with the reference. Use the history navigator to change the window.']}>
        <ComparisonChart spec={PRICE_PREVIEW} style={PRICE_PREVIEW_STYLE} references={PRICE_PREVIEW_REFERENCE} height={220} brush />
      </Synthetic>
      <ConfiguredChart config={REAL.dualAxis} />
      <ConfiguredChart config={REAL.rebased} />
      <Synthetic title="Reporting scores with a fixed axis and missing observations">
        <TimeSeriesChart data={SCORE_ROWS} height={260} unit="percentile" rightUnit="pts" rightZero showDots
          yDomain={SCORE_DOMAIN} showBrush series={[
            { key: 'value', name: 'Score', color: '#4cc9f0' },
            { key: 'revision', name: 'Revision', color: '#f5b942', yAxisId: 'right', type: 'bar' },
          ]} />
      </Synthetic>
    </Section>

    <Section id="bands" title="Areas, bands and bars">
      <div className="grid gap-4 xl:grid-cols-2">
        <Synthetic
          title="Forecast fan: 50% and 90% bands, area and dashed path"
          notes={['Bands start where the actuals end; the area fills to a 60 baseline.']}
        >
          <ComparisonChart spec={fan} height={300} />
        </Synthetic>
        <Synthetic
          title="Stacked bars with a negative component and a net line"
          notes={['Positive and negative parts of one stack accumulate separately from zero.']}
        >
          <ComparisonChart spec={stacked} height={300} />
        </Synthetic>
      </div>
      <Synthetic title="Grouped bars on a category axis with a right-axis line">
        <ComparisonChart spec={quarters} height={280} />
      </Synthetic>
      <Synthetic title="Monthly actuals and forecasts with per-bar styling">
        <RowsChart
          rows={SCORE_ROWS}
          height={260}
          x={{ kind: 'category', value: 'date', tick: value => value.slice(0, 7) }}
          series={[
            {
              id: 'revision',
              label: 'Revision',
              value: 'revision',
              kind: 'bar',
              bars: row => ({
                fill: (row.revision ?? 0) < 0 ? '#ff6b6b' : '#37d39a',
                opacity: row.date >= '2026-04-01' ? 0.4 : 1,
              }),
            },
          ]}
          vertical={[{ at: '2026-04-01', label: 'Forecast' }]}
          shading={[{ from: '2026-04-01', to: '2026-06-01', fill: 'rgb(var(--color-muted))', opacity: 0.12 }]}
        />
      </Synthetic>
      <div className="grid gap-4 xl:grid-cols-2">
        <Synthetic title="Floating bars and uncertainty intervals">
          <RowsChart
            rows={WATERFALL_ROWS}
            x={{ kind: 'category', value: 'label' }}
            height={240}
            legend={false}
            series={[
              {
                id: 'net',
                label: 'Net change',
                value: 'range',
                kind: 'bar',
                maxBarWidth: 32,
                bars: row => ({
                  fill: row.color,
                  error: row.label === 'Production' ? { below: 1, above: 3 } : undefined,
                }),
              },
            ]}
          />
        </Synthetic>
        <Synthetic title="Signed horizontal bars and value labels">
          <RowsChart
            rows={REGIONAL_ROWS}
            x={{ kind: 'category', value: 'label' }}
            height={185}
            legend={false}
            horizontalBars
            fixedAxis={{ left: [-10, 10] }}
            references={[{ value: 0, label: '' }]}
            series={[
              {
                id: 'deviation',
                label: 'Deviation',
                value: 'value',
                kind: 'bar',
                maxBarWidth: 16,
                bars: row => ({ fill: row.value < 0 ? '#ff6b6b' : '#37d39a', label: `${row.value}%` }),
              },
            ]}
          />
        </Synthetic>
      </div>
    </Section>

    <Section
      id="curves"
      title="Financial curves"
      note="Category axis (delivery months, contract ranks) and numeric axis (strikes). Calendar spreads are near minus far with both legs from the same session; a change compares the same pair of dated contracts. Rank curves (EIA archival) compare ranks: M1 is a different contract after a roll."
    >
      <ConfiguredChart config={REAL.curve} />
      <ConfiguredChart config={REAL.spreads} />
      <div className="grid gap-4 xl:grid-cols-2">
        <ConfiguredChart config={REAL.archival} height={300} />
        <ConfiguredChart config={REAL.archivalSpreads} height={300} />
      </div>
      <Synthetic title="Implied-volatility smile on a numeric strike axis" notes={['One strike of the front expiry is missing and is drawn as a gap.']}>
        <ComparisonChart spec={smile} style={smileStyle} height={280} />
      </Synthetic>
    </Section>

    <Section id="seasonality" title="Seasonality">
      <ConfiguredChart config={REAL.seasonality} />
    </Section>

    <Section
      id="returns"
      title="Monthly return statistics"
      note="Per calendar month: the window's mean and median return, how often it was positive or negative, the best and worst years, and the current year (month to date is provisional). Excluded years stay visible in the year table."
    >
      <ConfiguredChart config={REAL.returns} height={300} />
    </Section>

    <Section id="matrix" title="Matrix heatmaps" note="Wheel to zoom, drag to pan, arrow keys to inspect, Enter to select.">
      <ConfiguredChart config={REAL.heatmap} />
      <Synthetic
        title="Open interest by strike and session, with a price overlay"
        notes={['Numeric strike rows; one missing cell, a provisional column and a not-yet-observed column.']}
      >
        <MatrixChart engineData={strikeMatrix()} title="Open interest by strike" unit="contracts" scale={{ kind: 'sequential' }} height={360} />
      </Synthetic>
    </Section>

    <Section id="stats" title="Scatter plots and histograms">
      <div className="grid gap-4 xl:grid-cols-2">
        <ConfiguredChart config={REAL.scatter} height={320} />
        <ConfiguredChart config={REAL.histogram} height={320} />
      </div>
      <Synthetic title="Scatter with quadrants">
        <StatisticalChart dataset={quadrantScatter()} title="Inventory surprise vs price response" height={300} />
      </Synthetic>
      <Synthetic title="Select a plotted expiry">
        <SelectableExpiry />
      </Synthetic>
    </Section>

    <Section id="events" title="Events, annotations and regions" note="Real roll markers are on the candlestick charts above.">
      <Synthetic title="Shaded regions, a reference line, a vertical marker, a point label and event markers">
        <ComparisonChart spec={events} height={300} />
      </Synthetic>
    </Section>

    <Section id="brush" title="History navigator" note="Sliders select the visible history; wheel and drag on the chart move the sliders.">
      <ConfiguredChart config={REAL.brush} />
      <Synthetic title="Linked reporting series">
        <LinkedReportingSeries />
      </Synthetic>
    </Section>

    <Section
      id="linked"
      title="Synchronized group (calendar spacing)"
      note="Three charts in one link group. Hover, zoom, pan or pick a range in any of them: the others follow, in every direction. Calendar spacing: candles fill their plot with sessions while the line charts use elapsed time, so a date is not at the same x (see the aligned stack below)."
    >
      <ChartSyncContext.Provider value={linked}>
        <LinkState group={linked} />
        <ConfiguredChart config={REAL.linkCandles} height={320} />
        <div className="grid gap-4 xl:grid-cols-2">
          <ConfiguredChart config={REAL.linkLines} height={260} />
          <ConfiguredChart config={REAL.linkStocks} height={260} />
        </div>
      </ChartSyncContext.Provider>
    </Section>

    <Section
      id="aligned"
      title="Aligned stack (session spacing)"
      note="One group on the candles' trading-session axis: weekends, holidays and missing sessions take no width in any chart; daily spot values sit on their session, weekly stocks on their report day, and a value dated between sessions sits proportionally between the bars around it. Nothing is filled in. The line charts end where the candle plot ends (price-axis inset), so the same timestamp is in the same pixel column in all three."
    >
      <ChartSyncContext.Provider value={aligned}>
        <LinkState group={aligned} testId="aligned-state" />
        <div className="space-y-2" data-testid="aligned-stack">
          <ConfiguredChart config={REAL.alignCandles} height={300} />
          <ConfiguredChart config={REAL.alignSpot} height={200} />
          <ConfiguredChart config={REAL.alignStocks} height={180} />
        </div>
      </ChartSyncContext.Provider>
    </Section>

    <Section id="large" title="Large datasets">
      <LargeDatasets />
    </Section>
  </div>
}

function LinkedReportingSeries() {
  const [sync] = useState(() => new ChartSyncGroup({ spacing: 'calendar' }))
  return <>
    <LinkState group={sync} testId="reporting-link-state" />
    <RowsChart rows={SCORE_ROWS} height={180} x={{ kind: 'time', value: 'date' }} sync={sync} brush
      series={[{ id: 'value', value: 'value', label: 'Linked score', color: '#4cc9f0' }]} />
    <RowsChart rows={SCORE_ROWS} height={160} x={{ kind: 'time', value: 'date' }} sync={sync}
      series={[{ id: 'revision', value: 'revision', label: 'Linked revisions', kind: 'bar', color: '#f5b942' }]} />
  </>
}

function SelectableExpiry() {
  const [picked, setPicked] = useState('')
  return <>
    <ScatterRowsChart
      title="Expiry selection"
      height={220}
      legend={false}
      x={{ value: 'x', label: 'Days to expiry' }}
      y={{ value: 'y', label: 'IV', format: value => `${value}%` }}
      series={[
        {
          label: 'Expiries',
          color: '#4cc9f0',
          rows: SCATTER_ROWS,
          appearance: row => ({ shape: row.name === 'Weekly expiry' ? 'square' : 'circle', radius: 4 }),
        },
      ]}
      references={[{ axis: 'x', value: 42, label: 'Shared maturity' }]}
      tooltip={row => (
        <div className="rounded border border-edge bg-panel p-2 text-xs">
          {row.name} · {row.y}% IV
        </div>
      )}
      onSelect={row => setPicked(row.name)}
    />
    {picked ? <p role="status">Selected expiry {picked}</p> : null}
  </>
}

function LinkState({ group, testId = 'link-state' }: { group: ChartSyncGroup; testId?: string }) {
  const hover = useSyncField(group, 'hover', null)
  const window = useSyncField(group, 'window', null)
  const axis = useSyncField(group, 'axis', null)
  return <p role="status" className="font-mono text-[11px] text-muted" data-testid={testId}>
    Group: {group.size} charts · {axis ? `session axis (${axis.count} sessions)` : 'calendar spacing'} · window {window ? `${day(window[0])} → ${day(window[1])}` : '—'} · crosshair {hover == null ? '—' : formatTimeLabel(
      hover,
      'daily',
      'period'
    )}
  </p>
}

function LargeDatasets() {
  const [n, setN] = useState(0)
  const [timing, setTiming] = useState<string | null>(null)
  const data = useMemo<{ bars: OhlcvDataset; line: ComparisonSpec } | null>(() => {
    if (!n) return null
    const t0 = performance.now()
    const bars = largeOhlcv(n)
    const line: ComparisonSpec = { axis: 'time', series: largeLine(n), formatTime: ms => new Date(ms).toISOString().slice(0, 16).replace('T', ' ') }
    setTimeout(() => setTiming(`Generated ${n.toLocaleString('en-US')} bars and points in ${Math.round(performance.now() - t0)} ms (in the browser, before engine load).`))
    return { bars, line }
  }, [n])
  return <div className="space-y-3">
    <div className="flex flex-wrap items-center gap-2 text-xs">
      {[100_000, 1_000_000].map(size => <button
        key={size}
        type="button"
        onClick={() => {
          setTiming(null)
          setN(size)
        }}
        className={`rounded-md border px-3 py-1.5 ${n === size ? 'border-accent text-foreground' : 'border-edge text-muted hover:text-white'}`}
      >{size.toLocaleString('en-US')} bars</button>)}
      {timing ? <span className="text-muted">{timing}</span> : <span className="text-muted">Generated on demand (synthetic).</span>}
    </div>
    {data ? <>
      <Synthetic
        title={data.bars.meta.title}
        notes={['Zoom out fully: bars are aggregated per pixel column by the engine (level of detail); zoom in for candles.']}
      >
        <OhlcvChart data={data.bars} height={380} legend="SYN" />
      </Synthetic>
      <Synthetic
        title={`Line level of detail · ${n.toLocaleString('en-US')} points`}
        notes={['Each pixel column draws the first, minimum, maximum and last point of its rows.']}
      >
        <ComparisonChart spec={data.line} height={260} />
      </Synthetic>
    </> : null}
  </div>
}
