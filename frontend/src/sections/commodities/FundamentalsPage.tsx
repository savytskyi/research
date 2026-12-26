import { useMemo, useState } from 'react'
import { getJson } from '../../charts/data/adapters'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { ErrorState } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { TimeSeriesChart } from '../../components/TimeSeriesChart'
import { useApi } from '../../hooks/useApi'
import { formatValue } from '../../../shared/lib/format'

const sources = {
  wasde: 'WASDE releases',
  psd: 'PSD historical balances',
  crop_progress: 'NASS Crop Progress',
  export_sales: 'FAS Export Sales',
  quick_stats: 'NASS Quick Stats',
} as const
type Source = keyof typeof sources
type Point = {
  metric: string; period: string; unit: string; value: number; published: string | null
  status: string; variant: string; retrieved_at: string
}
type Fundamentals = { regions: string[]; region: string; points: Point[]; sources: Source[] }

const metrics: Record<string, string> = {
  production: 'Production', domestic_use: 'Domestic use', supply: 'Total supply', total_use: 'Total use',
  distribution: 'Total distribution', stocks_to_use: 'Stocks-to-use', ending_stocks: 'Ending stocks',
  beginning_stocks: 'Beginning stocks', imports: 'Imports', exports: 'Exports', planted_area: 'Area planted',
  harvested_area: 'Area harvested', yield: 'Yield', harvested: 'Harvested', planted: 'Planted', emerged: 'Emerged',
  good_excellent: 'Good or excellent', weekly_exports: 'Weekly shipments', net_sales: 'Weekly net sales',
  next_year_net_sales: 'Next marketing year net sales', outstanding_sales: 'Outstanding sales',
  total_commitments: 'Total commitments', accumulated_exports: 'Accumulated shipments',
  next_year_outstanding_sales: 'Next marketing year outstanding sales',
}
const defaults: Record<Source, string> = {
  wasde: 'stocks_to_use', psd: 'production', crop_progress: 'good_excellent',
  export_sales: 'net_sales', quick_stats: 'yield',
}
const metricName = (metric: string) => metrics[metric] ?? metric.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase())
const newestFirst = (a: Point, b: Point) =>
  (b.published ?? '').localeCompare(a.published ?? '') || b.retrieved_at.localeCompare(a.retrieved_at)

export default function FundamentalsPage({ crop, label }: { crop: string; label: string }) {
  const [source, setSource] = useState<Source>('wasde')
  const [region, setRegion] = useState('')
  const [metric, setMetric] = useState('')
  const [variant, setVariant] = useState('')
  const [marketingYear, setMarketingYear] = useState('')
  const api = useApi((signal) => getJson<Fundamentals>(
    `/api/commodities/${crop}/fundamentals?${new URLSearchParams({ source, region })}`, signal), [crop, source, region])
  const data = api.loading ? null : api.data
  const points = useMemo(() => {
    const rows = data?.points ?? []
    if (source !== 'crop_progress') return rows
    const excellent = new Map(rows.filter(p => p.metric === 'excellent')
      .map(p => [`${p.period}|${p.published}|${p.variant}`, p.value]))
    return rows.concat(rows.flatMap(p => {
      if (p.metric !== 'good') return []
      const other = excellent.get(`${p.period}|${p.published}|${p.variant}`)
      return other == null ? [] : [{ ...p, metric: 'good_excellent', value: p.value + other }]
    }))
  }, [data, source])
  const variants = source === 'crop_progress' || source === 'export_sales'
    ? [...new Set(points.map(p => p.variant))].sort() : []
  const activeVariant = variants.includes(variant) ? variant
    : variants.find(v => v === 'winter wheat' || v === 'all wheat') ?? variants[0]
  const byClass = activeVariant === undefined ? points : points.filter(p => p.variant === activeVariant)
  const exportYears = source === 'export_sales' ? [...new Set(byClass.map(p => p.status))].sort().reverse() : []
  const exportYear = exportYears.includes(marketingYear) ? marketingYear : exportYears[0]
  const scoped = exportYear ? byClass.filter(p => p.status === exportYear) : byClass
  const choices = [...new Set(scoped.map(p => p.metric))].sort((a, b) => metricName(a).localeCompare(metricName(b)))
  const selected = choices.includes(metric) ? metric : choices.includes(defaults[source]) ? defaults[source] : choices[0]
  const matching = scoped.filter(p => p.metric === selected).sort(newestFirst)
  const unit = matching[0]?.unit ?? ''
  const dates = new Map<string, Point>()
  for (const point of matching) {
    if (point.unit === unit && !dates.has(point.period)) dates.set(point.period, point)
  }
  const history = [...dates.values()].sort((a, b) => a.period.localeCompare(b.period))
  const latest = history.at(-1)
  const year = dates.has(marketingYear) ? marketingYear : latest?.period
  const revisions = source === 'wasde' ? matching.filter(p => p.period === year && p.unit === unit && p.published) : []
  const annual = source === 'wasde' || source === 'psd' || source === 'quick_stats'
  const chartSeries = [{ key: 'value', name: selected ? metricName(selected) : 'Value', color: '#67e8f9' }]

  return <div className="space-y-4">
    <PageHeader eyebrow={`Commodities · ${label}`} title={`${label} fundamentals`}
      subtitle="USDA supply and demand, crop development and U.S. export demand." sources={['usda_agriculture']} />
    <div className="flex flex-wrap gap-3">
      <Select label="Dataset" value={source} options={Object.entries(sources)
        .filter(([id]) => id !== 'quick_stats' || api.data?.sources.includes('quick_stats'))}
      onChange={value => {
        setSource(value as Source)
          setRegion('')
          setMetric('')
          setVariant('')
          setMarketingYear('')
      }} />
      {data && data.regions.length > 1 ? <Select label="Region" value={data.region}
        options={data.regions.map(r => [r, r])} onChange={setRegion} /> : null}
      {variants.length > 1 ? <Select label="Crop class" value={activeVariant ?? ''}
        options={variants.map(v => [v, metricName(v)])} onChange={setVariant} /> : null}
      {exportYear ? <Select label="Marketing year" value={exportYear}
        options={exportYears.map(y => [y, y])} onChange={setMarketingYear} /> : null}
      {choices.length > 0 ? <Select label="Measure" value={selected}
        options={choices.map(m => [m, metricName(m)])} onChange={setMetric} /> : null}
    </div>
    {api.error ? <ErrorState message={api.error} /> : null}
    <ChartFrame title={selected ? metricName(selected) : sources[source]}
      subtitle={data?.region} status={api.loading ? 'loading' : 'ready'} empty={!history.length}
      emptyLabel="History will appear after the first successful collection for this dataset.">
      {latest ? <p className="px-3 text-xs text-muted">
        {latest.period} · {formatValue(latest.value, unit)}{latest.published ? ` · released ${latest.published}` : ''}
      </p> : null}
      <TimeSeriesChart data={history.map(p => ({ date: p.period, value: p.value }))} series={chartSeries}
        unit={unit} height={345} xLabelMode={annual ? 'category' : 'date'} numericTimeAxis={!annual}
        showBrush={history.length > 30} lineType="linear" />
    </ChartFrame>
    {selected === 'stocks_to_use' ? <p className="text-xs text-muted">
      Ending stocks divided by domestic use for the world. Country ratios use domestic use plus exports.
    </p> : null}
    {source === 'crop_progress' ? <p className="text-xs text-muted">
      NASS selected-state aggregates. Dates are observation week ends.
    </p> : null}
    {source === 'export_sales' ? <p className="text-xs text-muted">
      USDA U.S. export sales totals. Weeks across the marketing year boundary are reported separately for each year.
    </p> : null}
    {source === 'wasde' && year ? <ChartFrame title="WASDE estimate history" status="ready"
      toolbar={<Select label="Marketing year" value={year} options={[...history].reverse().map(p => [p.period, p.period])}
        onChange={setMarketingYear} />} empty={!revisions.length}>
      <TimeSeriesChart data={[...revisions].reverse().map(p => ({ date: p.published ?? '', value: p.value }))}
        series={chartSeries} unit={unit} height={230} numericTimeAxis showDots lineType="linear" />
      <div className="overflow-auto max-h-60">
        <table className="w-full text-left text-xs">
          <thead className="sticky top-0 bg-panel text-muted"><tr>
            <th className="p-2">Release date</th><th className="p-2">Estimate</th><th className="p-2">Status</th>
          </tr></thead>
          <tbody>{revisions.map(p => <tr key={p.published} className="border-t border-edge">
            <td className="p-2">{p.published}</td><td className="p-2">{formatValue(p.value, unit)}</td>
            <td className="p-2">{p.status || 'Reported'}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </ChartFrame> : null}
  </div>
}

function Select({ label, value, options, onChange }: {
  label: string; value: string; options: Array<[string, string]>; onChange: (value: string) => void
}) {
  return <label className="text-xs text-muted">
    {label}
    <select className="ml-2 rounded border border-edge bg-panel p-2 text-sm text-white"
      value={value} onChange={event => onChange(event.target.value)}>
      {options.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
    </select>
  </label>
}
