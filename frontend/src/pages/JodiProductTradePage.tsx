import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { filterRange, type RangeKey } from '../../shared/lib/stats'
import { formatDate } from '../../shared/lib/format'
import { ASSESSMENT_LABELS, deriveTrade, latestReported, seasonalPosition, seasonalTrade, type TradeMetric } from '../lib/jodiProductTrade'
import type { ProductTradeResponse } from '../../shared/types/jodiProductTrade'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { Freshness } from '../components/Freshness'
import { StatsStrip } from '../components/StatsStrip'
import { SegmentedControl } from '../components/Controls'
import { TimeSeriesChart, type ChartSeries } from '../components/TimeSeriesChart'
import { DataFreshness } from '../components/DataFreshness'
import { rowAction } from '../lib/rowAction'

type TradeMode = 'level' | 'average3' | 'yoy'
type TradeRange = Extract<RangeKey, '1Y' | '3Y' | '5Y' | '10Y' | 'All'>

const modes: Array<{ value: TradeMode; label: string }> = [
  { value: 'level', label: 'Monthly' }, { value: 'average3', label: '3M average' }, { value: 'yoy', label: 'YoY change' }
]
const tradeRanges: Array<{ value: TradeRange; label: string }> = [
  { value: '1Y', label: '1Y' }, { value: '3Y', label: '3Y' }, { value: '5Y', label: '5Y' }, { value: '10Y', label: '10Y' }, { value: 'All', label: 'All' }
]
const metrics: Array<{ value: TradeMetric; label: string }> = [
  { value: 'imports', label: 'Imports' }, { value: 'exports', label: 'Exports' }, { value: 'net', label: 'Net imports' }
]
const colors = { imports: '#4cc9f0', exports: '#f5b942', net: '#a78bfa' }
// TimeSeriesChart formats with this unit; JODI's KBD is thousand barrels per day.
const CHART_UNIT = 'kb/d'

function kbd(value: number | null | undefined, signed = false) {
  if (value == null || !Number.isFinite(value)) return 'No data'
  return `${signed && value > 0 ? '+' : ''}${value.toLocaleString('en-US', { maximumFractionDigits: 1 })} kb/d`
}

function percent(value: number | null | undefined) {
  return value == null ? '' : ` (${value > 0 ? '+' : ''}${value.toFixed(1)}%)`
}

function chartSeries(mode: TradeMode): ChartSeries[] {
  const suffix = mode === 'average3' ? 'Avg3' : mode === 'yoy' ? 'Yoy' : ''
  const label = mode === 'average3' ? ' · 3M average' : mode === 'yoy' ? ' · YoY change' : ''
  return [
    { key: `imports${suffix}`, name: `Imports${label}`, color: colors.imports },
    { key: `exports${suffix}`, name: `Exports${label}`, color: colors.exports },
    { key: `net${suffix}`, name: `Net imports${label}`, color: colors.net, type: 'bar' }
  ]
}

export function JodiProductTradePage() {
  const [search, setSearch] = useSearchParams()
  const country = (search.get('country') || 'US').toUpperCase()
  const product = (search.get('product') || 'TOTPRODS').toUpperCase()
  const { data, error, loading } = useApi(signal => api.jodiProductTrade(country, product, signal), [country, product])
  const select = (key: 'country' | 'product', value: string) => {
    const next = new URLSearchParams(search)
    next.set(key, value)
    setSearch(next)
  }

  if (loading) return <LoadingState label="Loading JODI refined-product trade…" />
  if (error || !data) return <ErrorState message={error || 'No JODI product trade data returned'} />
  return <ProductTradeView data={data} onCountry={(code) => select('country', code)} onProduct={(code) => select('product', code)} />
}

function ProductTradeView({ data, onCountry, onProduct }: {
  data: ProductTradeResponse;
  onCountry: (code: string) => void;
  onProduct: (code: string) => void
}) {
  const [mode, setMode] = useState<TradeMode>('level')
  const [range, setRange] = useState<TradeRange>('5Y')
  const [seasonalMetric, setSeasonalMetric] = useState<TradeMetric>('net')
  const { meta } = data
  const derived = useMemo(() => deriveTrade(data.points), [data.points])
  // Ranges end at the country's own latest report, so a lapsed reporter still shows its history;
  // the lag itself is stated above the chart.
  const chart = useMemo(
    () => filterRange(
      derived.filter((point) => !meta.latestReportedPeriod || point.period <= meta.latestReportedPeriod),
      range
    ),
    [
      derived,
      range,
      meta.latestReportedPeriod
    ]
  )
  const latestImports = latestReported(derived, 'imports')
  const latestExports = latestReported(derived, 'exports')
  const latestNet = latestReported(derived, 'net')
  const latestYear = Number((latestReported(derived, seasonalMetric)?.period ?? meta.latestReportedPeriod ?? '').slice(0, 4))
  const seasonal = useMemo(() => latestYear ? seasonalTrade(data.points, seasonalMetric, latestYear) : [], [data.points, seasonalMetric, latestYear])
  const position = useMemo(() => seasonalPosition(data.points, seasonalMetric), [data.points, seasonalMetric])
  const selected = data.countries.find((item) => item.code === meta.selectedCountry)
  const group = data.products.find((item) => item.code === meta.product)
  const reportingDate = meta.latestReportedPeriod ? `${meta.latestReportedPeriod}-01` : null
  const lagging = meta.latestReportedPeriod && meta.datasetLastPeriod && meta.latestReportedPeriod < meta.datasetLastPeriod
  const assessment = latestNet?.importsAssessment ?? latestImports?.importsAssessment ?? null

  return (
    <div className="space-y-5">
      <PageHeader
        eyebrow="JODI Oil · Secondary products · Monthly"
        title={`${selected?.name ?? meta.selectedCountry} · ${meta.productName} trade`}
        subtitle="Reported imports, exports and net imports (imports minus exports) of refined products. Values are JODI's own figures; months a country did not report stay blank and are never treated as zero."
        actions={<div className="flex flex-wrap gap-3">
          <label className="block text-[10px] font-bold uppercase tracking-wider text-muted">Reporting country
            <select
              value={meta.selectedCountry ?? ''}
              onChange={(event) => onCountry(event.target.value)}
              className="mt-1 block w-72 rounded-md border border-edge bg-panel px-3 py-2 text-xs font-medium normal-case tracking-normal text-foreground"
            >
              {data.countries.map((item) => <option
                key={item.code}
                value={item.code}
              >{item.name} · {item.code} · {item.firstPeriod}–{item.lastPeriod}</option>)}
            </select>
          </label>
          <label className="block text-[10px] font-bold uppercase tracking-wider text-muted">Product group
            <select
              value={meta.product}
              onChange={(event) => onProduct(event.target.value)}
              className="mt-1 block w-60 rounded-md border border-edge bg-panel px-3 py-2 text-xs font-medium normal-case tracking-normal text-foreground"
            >
              {data.products.map((item) => <option
                key={item.code}
                value={item.code}
                disabled={!selected?.products.includes(item.code)}
              >
                {item.name}
                {selected?.products.includes(item.code) ? '' : ' · not reported'}
              </option>)}
            </select>
          </label>
        </div>}
      />
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-edge bg-panel px-4 py-3">
        <div className="space-y-1 text-xs text-muted">
          <p><span className="font-mono text-sm text-foreground">Reporting month {meta.latestReportedPeriod ? formatDate(
            reportingDate!,
            true
          ) : 'none'}</span> · {meta.sourceShort} {meta.sourceCode} · {meta.unitLabel}</p>
          <p>Source file last modified by JODI: {meta.sourceLastModified ?? 'not recorded'} · JODI file covers {meta.datasetFirstPeriod}–{meta.datasetLastPeriod} across {data.countries.length} reporting countries</p>
          {lagging ? <p className="text-amber">{selected?.name ?? meta.selectedCountry} has not reported {meta.productName.toLowerCase()} trade for {meta.datasetLastPeriod}; other countries have.</p> : null}
        </div>
        {reportingDate ? <Freshness meta={meta} observationDate={reportingDate} /> : null}
      </div>
      <StatsStrip items={[
        {
          label: 'Imports',
          value: kbd(latestImports?.imports),
          detail: latestImports ? `${latestImports.period} · YoY ${kbd(
            latestImports.importsYoy,
            true
          )}${percent(latestImports.importsYoyPct)}` : undefined
        },
        {
          label: 'Exports',
          value: kbd(latestExports?.exports),
          detail: latestExports ? `${latestExports.period} · YoY ${kbd(
            latestExports.exportsYoy,
            true
          )}${percent(latestExports.exportsYoyPct)}` : undefined
        },
        {
          label: 'Net imports',
          value: kbd(
            latestNet?.net,
            true
          ),
          detail: latestNet ? `${latestNet.period} · ${latestNet.net! < 0 ? 'net exporter' : 'net importer'}` : 'Needs both flows'
        },
        {
          label: 'Net YoY',
          value: kbd(
            latestNet?.netYoy,
            true
          ),
          detail: latestNet ? `vs ${Number(latestNet.period.slice(
            0,
            4
          )) - 1}${latestNet.period.slice(4)}` : undefined
        },
        { label: 'Net 3M average', value: kbd(latestNet?.netAvg3, true), detail: 'All three months required' },
        {
          label: 'JODI assessment',
          value: assessment == null ? 'No code' : `Code ${assessment}`,
          detail: assessment == null ? undefined : ASSESSMENT_LABELS[assessment]
        }
      ]} />
      <section className="rounded-xl border border-edge bg-panel p-4 shadow-panel lg:p-5">
        <div className="mb-4 flex flex-col justify-between gap-3 xl:flex-row xl:items-center">
          <div>
            <h2 className="text-base font-semibold">Imports, exports and net imports</h2>
            <DataFreshness sources={['jodi']} />
            <p className="mt-1 text-xs text-muted">Net imports = imports − exports, shown only when both flows are reported. Negative means a net exporter.</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <SegmentedControl
              value={mode}
              options={modes}
              onChange={setMode}
              label="Product trade transform"
            />
            <SegmentedControl
              value={range}
              options={tradeRanges}
              onChange={setRange}
              label="Chart time range"
            />
          </div>
        </div>
        <TimeSeriesChart data={chart} series={chartSeries(mode)} unit={CHART_UNIT} zeroLine lineType="linear" showBrush={range === 'All'} />
        <p className="mt-2 text-[11px] text-muted">
          {mode === 'average3' ? 'Trailing 3-month average; blank unless all three months are reported.' : mode === 'yoy' ? 'Change from the same calendar month a year earlier; blank unless both months are reported.' : `Monthly values as reported, through ${meta.latestReportedPeriod ?? 'the latest report'}. Gaps are months without a JODI observation.`}
        </p>
      </section>
      <section className="rounded-xl border border-edge bg-panel p-4 shadow-panel lg:p-5">
        <div className="mb-4 flex flex-col justify-between gap-3 xl:flex-row xl:items-center">
          <div>
            <h2 className="text-base font-semibold">Seasonal comparison · {latestYear || 'no data'}</h2>
            <DataFreshness sources={['jodi']} />
            <p className="mt-1 text-xs text-muted">
              {position ? `${formatDate(
                `${position.period}-01`,
                true
              )}: ${kbd(
                position.value,
                seasonalMetric === 'net'
              )}${position.average == null ? '; no complete prior 5-year history for this month' : ` against a prior 5-year average of ${kbd(
                position.average,
                seasonalMetric === 'net'
              )} (${kbd(
                position.deviation,
                true
              )}), range ${kbd(position.minimum)} to ${kbd(position.maximum)}`}.` : 'No reported month.'}
            </p>
          </div>
          <SegmentedControl value={seasonalMetric} options={metrics} onChange={setSeasonalMetric} label="Seasonal metric" />
        </div>
        <TimeSeriesChart data={seasonal} series={[
          { key: 'current', name: String(latestYear), color: colors[seasonalMetric] },
          { key: 'previous', name: String(latestYear - 1), color: '#94a3b8' },
          { key: 'average', name: `${latestYear - 5}–${latestYear - 1} average`, color: 'rgb(var(--color-foreground))', dashed: true },
          { key: 'minimum', name: '5-year minimum', color: '#64748b', dashed: true },
          { key: 'maximum', name: '5-year maximum', color: '#64748b', dashed: true }
        ]} unit={CHART_UNIT} height={320} zeroLine={seasonalMetric === 'net'} xLabelMode="category" lineType="linear" showDots />
        <p className="mt-2 text-[11px] text-muted">Five-year average, minimum and maximum use {latestYear - 5}–{latestYear - 1} and need all five years reported for that calendar month.</p>
      </section>
      {data.breakdown ? <section className="rounded-xl border border-edge bg-panel p-4 shadow-panel lg:p-5">
        <h2 className="text-base font-semibold">Product groups · {formatDate(`${data.breakdown.period}-01`, true)}</h2>
        <DataFreshness sources={['jodi']} />
        <p className="mt-1 text-xs text-muted">The total is JODI's reported TOTPRODS, not a sum of these rows. The groups add up to it; jet fuel is already counted
          inside kerosenes. Select a row to chart it.</p>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[520px] text-left text-xs">
            <thead className="text-[10px] uppercase tracking-wider text-muted">
              <tr>
                <th className="py-2 pr-3 font-semibold">Product</th>
                <th className="py-2 pr-3 text-right font-semibold">Imports</th>
                <th className="py-2 pr-3 text-right font-semibold">Exports</th>
                <th className="py-2 text-right font-semibold">Net imports</th>
              </tr>
            </thead>
            <tbody>
              {data.breakdown.rows.map((row) => <tr
                key={row.code}
                {...rowAction(() => onProduct(row.code))}
                className={`cursor-pointer border-t border-edge hover:bg-hover ${row.code === meta.product ? 'bg-white/5' : ''} ${row.role === 'total' ? 'font-semibold text-foreground' : ''}`}
              >
                <td
                  className={`py-2 pr-3 ${row.role === 'of-which' ? 'pl-4 italic text-muted' : ''}`}
                  title={data.products.find((item) => item.code === row.code)?.definition}
                >{row.name} <span className="font-mono text-[10px] text-muted">
                    {row.code}
                  </span></td>
                <td className="py-2 pr-3 text-right font-mono">{kbd(row.imports)}</td>
                <td className="py-2 pr-3 text-right font-mono">{kbd(row.exports)}</td>
                <td className="py-2 text-right font-mono">{kbd(row.net, true)}</td>
              </tr>)}
            </tbody>
          </table>
        </div>
      </section> : null}
      <section className="rounded-xl border border-edge bg-panel p-4 text-xs leading-5 text-muted shadow-panel lg:p-5">
        <h2 className="mb-2 text-sm font-semibold text-foreground">Definitions and caveats</h2>
        <p><strong className="text-subtle">{meta.productName} ({meta.product}).</strong> {group?.definition}</p>
        <p className="mt-1">Imports (TOTIMPSB) and exports (TOTEXPSB) are each country's reported cross-border trade, in thousand barrels per day
          averaged over the month. Volumes are not reconciled between countries, so one country's exports need not
          match its partners' imports. JODI also publishes kilolitres, thousand tonnes and thousand barrels; this view uses barrels per day only.</p>
        <p className="mt-1">Assessment codes come from JODI: 1 means the figure is reasonably comparable with other sources, 2 means consult the
          country's metadata, 3 means it has not been assessed. JODI revises recent months; the latest month is the most likely to change.</p>
      </section>
    </div>
  )
}
