import { EiaPetroleum } from '../components/EiaPetroleum'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import type { SeriesResponse, TimePoint } from '../../shared/types/data'
import { filterRange, latestValid, type RangeKey } from '../../shared/lib/stats'
import { formatValue } from '../../shared/lib/format'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { RangeControl } from '../components/Controls'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import { LabelBadge } from '../components/SignalBadge'
import { Freshness } from '../components/Freshness'
import { DataFreshness } from '../components/DataFreshness'

const ids = {
  production: 'us_crude_production_weekly',
  imports: 'us_crude_imports_weekly',
  inputs: 'us_refiner_crude_inputs_weekly',
  exports: 'us_crude_exports_weekly',
  stocks: 'us_commercial_crude_stocks_weekly',
  total: 'us_total_petroleum_product_supplied_weekly',
  gasoline: 'us_gasoline_product_supplied_weekly',
  distillate: 'us_distillate_product_supplied_weekly',
  jet: 'us_jetfuel_product_supplied_weekly'
}

type Loaded = Record<keyof typeof ids, SeriesResponse>

export function EiaSupplyDemandPage() {
  const { data, error, loading } = useApi(async (signal) => {
    const entries = await Promise.all(Object.entries(ids).map(async ([key, id]) => [key, await api.eia(id, signal)] as const))
    return Object.fromEntries(entries) as Loaded
  })
  const [range, setRange] = useState<RangeKey>('5Y')

  const flowData = useMemo(() => {
    if (!data) return []
    const maps = Object.fromEntries([
      'production',
      'imports',
      'inputs',
      'exports'
    ].map((key) => [
      key,
      new Map(data[key as keyof Loaded].points.map((point) => [
        point.date,
        point.value
      ]))
    ]))
    const stockValues = new Map(data.stocks.points.map((point) => [point.date, point.value]))
    return data.production.points.map((point, index) => {
      const production = maps.production.get(point.date)
      const imports = maps.imports.get(point.date)
      const inputs = maps.inputs.get(point.date)
      const exports = maps.exports.get(point.date)
      const stock = stockValues.get(point.date)
      const priorStock = index ? stockValues.get(data.production.points[index - 1].date) : null
      const complete = [production, imports, inputs, exports].every((value) => typeof value === 'number')
      return {
        date: point.date,
        inventoryChange: typeof stock === 'number' && typeof priorStock === 'number' ? stock - priorStock : null,
        flowProxy: complete ? ((production as number) + (imports as number) - (inputs as number) - (exports as number)) * 7 : null
      } as TimePoint
    })
  }, [data])

  const physicalData = useMemo(() => {
    if (!data) return []
    const maps = Object.fromEntries(Object.keys(ids).map((key) => [key, new Map(data[key as keyof Loaded].points.map((point) => [point.date, point.value]))]))
    return data.production.points.map((point) => ({
      date: point.date,
      production: maps.production.get(point.date) ?? null,
      imports: maps.imports.get(point.date) ?? null,
      inputs: maps.inputs.get(point.date) ?? null,
      exports: maps.exports.get(point.date) ?? null
    } as TimePoint))
  }, [data])

  if (loading) return <LoadingState label="Building the EIA crude-flow monitor…" />
  if (error || !data) return <div className="space-y-5"><ErrorState message={error || 'No data returned'} /><EiaPetroleum section="supply" country="US" /></div>
  const visibleFlow = filterRange(flowData, range)
  const latest = latestValid(flowData, 'flowProxy')
  const direction = latest && (latest.point.flowProxy as number) > 0 ? 'negative' : 'positive'
  const latestStock = latestValid(flowData, 'inventoryChange')

  return (
    <div className="space-y-5">
      <PageHeader
        eyebrow="EIA · Physical proxies"
        title="Supply / Demand"
        subtitle="Separate physical inputs and outlets, plus a transparent flow proxy compared with actual commercial crude stock changes."
      />
      {latest ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-edge bg-panel px-4 py-3">
          <div className="flex items-center gap-3">
            <LabelBadge label={direction === 'positive' ? 'Draw pressure' : 'Build pressure'} />
            <span className="font-mono text-sm">Proxy {formatValue(latest.point.flowProxy as number, 'MBBL', true)} weekly equivalent</span>
            {latestStock ? <span className="font-mono text-sm text-muted">Actual stocks {formatValue(
              latestStock.point.inventoryChange as number,
              'MBBL',
              true
            )}</span> : null}
          </div>
          <Freshness meta={data.stocks.meta} observationDate={latest.point.date} />
        </div>
      ) : null}
      <section className="rounded-xl border border-edge bg-panel p-4 shadow-panel lg:p-5">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold">Simple U.S. crude flow proxy vs inventory change</h2>
            <DataFreshness sources={['eia_weekly']} />
            <p className="mt-1 text-xs text-muted">Weekly equivalent; thousand barrels. Bars are actual EIA stock changes.</p>
          </div>
          <RangeControl value={range} onChange={setRange} />
        </div>
        <TimeSeriesChart
          data={visibleFlow}
          series={[
            { key: 'inventoryChange', name: 'Commercial stocks weekly change', color: '#4cc9f0', type: 'bar' },
            { key: 'flowProxy', name: 'Simple crude flow proxy', color: '#f5b942', type: 'line' }
          ]}
          unit="MBBL"
          zeroLine
          showBrush={range === 'All'}
        />
      </section>
      <section className="rounded-xl border border-edge bg-panel p-5 shadow-panel">
        <h2 className="text-base font-semibold">Major crude inflows and outlets</h2>
        <DataFreshness sources={['eia_weekly']} />
        <p className="mt-1 text-xs text-muted">Each component uses the same native EIA MBBL/D unit. Product-supplied demand proxies are discussed separately below.</p>
        <TimeSeriesChart
          data={filterRange(physicalData, range)}
          series={[
            { key: 'production', name: 'Production · inflow', color: '#4cc9f0' },
            { key: 'imports', name: 'Imports · inflow', color: '#8b5cf6' },
            { key: 'inputs', name: 'Refinery inputs · outlet', color: '#37d39a' },
            { key: 'exports', name: 'Exports · outlet', color: '#f5b942' }
          ]}
          unit="MBBL/D"
          height={360}
        />
      </section>
      <section className="rounded-xl border border-edge bg-panel p-5">
        <h2 className="text-xs font-bold uppercase tracking-[0.16em] text-subtle">What does this mean?</h2>
        <div className="mt-4 grid gap-5 lg:grid-cols-3">
          <div>
            <h3 className="text-[10px] font-bold uppercase tracking-wider text-muted">Exact formula</h3>
            <p className="mt-2 font-mono text-sm text-accent-text">production + imports − refinery inputs − exports</p>
            <p className="mt-2 text-xs leading-5 text-muted">The daily-rate result is multiplied by seven only to compare it with the weekly inventory change.</p>
          </div>
          <div>
            <h3 className="text-[10px] font-bold uppercase tracking-wider text-positive">Negative · normally bullish</h3>
            <p className="mt-2 text-sm leading-6 text-subtle">Major observable outlets exceed these inflows, creating inventory-draw pressure.</p>
            <h3 className="mt-4 text-[10px] font-bold uppercase tracking-wider text-negative">Positive · normally bearish</h3>
            <p className="mt-2 text-sm leading-6 text-subtle">Crude enters faster than these outlets remove it, creating inventory-build pressure.</p>
          </div>
          <div>
            <h3 className="text-[10px] font-bold uppercase tracking-wider text-amber">Caveat</h3>
            <p className="mt-2 text-sm leading-6 text-subtle">This is explicitly a <strong>Simple U.S. crude flow proxy</strong>, not an official EIA supply/demand balance. Other adjustments, timing, refinery details, stock locations, and
              measurement noise explain differences from actual stock changes.</p>
          </div>
        </div>
      </section>
      <EiaPetroleum section="supply" country="US" />
      <section className="rounded-xl border border-edge bg-panel p-5">
        <h2 className="text-xs font-bold uppercase tracking-[0.16em] text-muted">Demand / disappearance proxies</h2>
        <DataFreshness sources={['eia_weekly']} />
        <TimeSeriesChart data={filterRange(data.total.points, range)} unit="kb/d" height={270}
          series={[{ key: 'value', name: 'Total petroleum product supplied', color: '#4cc9f0' }]} />
        <div className="mt-3 grid gap-3 md:grid-cols-3">
          {[
            ['Gasoline product supplied', data.gasoline, '/eia/gasoline-demand'],
            ['Distillate product supplied', data.distillate, '/eia/distillate-demand'],
            ['Jet fuel product supplied', data.jet, '/eia/jet-fuel']
          ].map(([label, response, route]) => {
            const latestPoint = latestValid((response as SeriesResponse).points)
            return <Link
              key={String(label)}
              to={String(route)}
              className="rounded-lg border border-edge bg-ink/40 p-4 hover:border-line"
            >
              <p className="text-xs text-muted">
                {String(label)}
              </p>
              <p className="mt-1 font-mono text-sm text-foreground">
                {latestPoint ? formatValue(
                  latestPoint.point.value,
                  'MBBL/D'
                ) : 'No data'}
              </p>
            </Link>
          })}
        </div>
      </section>
    </div>
  )
}
