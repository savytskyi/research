import { useState } from 'react'
import { Methodology } from './EnergyExplorer'
import { Link } from 'react-router-dom'
import type { EnergyCatalog, EnergyHistory, EnergySeries } from '../../shared/types/energy'
import { energyApi } from '../lib/energy'
import { annualDefinitionKey, annualGrowth, mergeAnnual, structuralBalance, structuralPair, usefulAnnualPoints } from '../lib/longTerm'
import { useApi } from '../hooks/useApi'
import { TimeSeriesChart } from './TimeSeriesChart'
import { EnergyHistoryChart } from './EnergyHistoryChart'
import { SegmentedControl } from './Controls'
import { ErrorState, LoadingState } from './LoadingState'
import { DataFreshness } from './DataFreshness'
import { localNumber } from '../lib/numbers'

const colors = ['#4cc9f0', '#f59e0b', '#a78bfa', '#34d399', '#fb7185', '#e2e8f0']
const ranges = ['10Y', '20Y', '30Y', 'MAX'].map(value => ({ value, label: value === 'MAX' ? 'All' : value }))

function AnnualComparison({ series, names }: { series: EnergySeries[]; names: Map<string, string> }) {
  const ids = series.map(s => s.id).join(',')
  const { data, loading, error } = useApi(signal => Promise.all(series.map(s => energyApi.chart(s.id, signal))), [ids])
  const [range, setRange] = useState('MAX')
  const [mode, setMode] = useState('level')
  if (loading) return <LoadingState label="Loading annual country histories…" />
  if (error || !data) return <ErrorState message={error || 'Annual history unavailable'} />
  if (data.length !== series.length || data.some((h, i) => h.meta.id !== series[i]?.id)) return <LoadingState label="Loading annual country histories…" />
  const years = mode === 'cagr5' ? 5 : mode === 'cagr10' ? 10 : 1
  const lines = data.map((h, i) => ({ key: `s${i}`, points: mode === 'level' ? h.points : annualGrowth(h.points, years) }))
  return <section className="rounded-xl border border-edge bg-panel p-5 space-y-4">
    <h2 className="font-semibold">Country comparison · {series[0]?.title}</h2>
    <DataFreshness sources={['energy_institute']} />
    <div className="flex flex-wrap gap-4 justify-between">
      <SegmentedControl
        label="Annual comparison measure"
        value={mode}
        onChange={setMode}
        options={[
          {
            value: 'level',
            label: 'Level'
          },
          {
            value: 'growth',
            label: 'Annual growth'
          },
          {
            value: 'cagr5',
            label: 'CAGR 5Y'
          },
          {
            value: 'cagr10',
            label: 'CAGR 10Y'
          }
        ]}
      />
      <SegmentedControl label="Comparison time range" value={range} onChange={setRange} options={ranges} />
    </div>
    <TimeSeriesChart
      data={mergeAnnual(
        lines,
        range
      )}
      series={data.map((h, i) => ({
        key: `s${i}`,
        name: names.get(h.meta.country || '') || h.meta.country || '',
        color: colors[i]
      }))}
      unit={mode === 'level' ? series[0]?.unit || '' : '%'}
      lineType="linear"
      numericTimeAxis
      showDots
      height={370}
    />
    <Methodology>
      <p>Energy Institute · annual observations. Missing years stay blank. Growth requires the exact prior year; CAGR requires
        positive starting values and exact 5/10-year endpoints. Countries use the same source series and unit.</p>
    </Methodology>
    {data.some(h => h.meta.stale || h.meta.freshness_status === 'stale') ? <p className="text-xs text-amber-300">One or more annual observations are stale; see source freshness.</p> : null}
    {data.some(h => h.meta.sync_status !== 'ok') ? <p className="text-xs text-amber-300">Refresh failed for one or more histories; showing the last successful data.</p> : null}
  </section>
}

function FuelBalance({ production, consumption }: { production: EnergySeries; consumption: EnergySeries }) {
  const { data, loading, error } = useApi(signal => Promise.all([energyApi.chart(production.id, signal), energyApi.chart(consumption.id, signal)]), [production.id, consumption.id])
  const [range, setRange] = useState('MAX')
  const [view, setView] = useState('levels')
  if (loading) return <LoadingState label="Loading structural oil balance…" />
  if (error || !data) return <ErrorState message={error || 'Oil balance unavailable'} />
  const fuel = production.commodity === 'gas' ? 'Natural gas' : production.commodity === 'coal' ? 'Coal' : 'Oil'
  const [p, c] = data as [EnergyHistory, EnergyHistory]
  const implied = structuralBalance(p, c)
  const ratio = structuralBalance(p, c, true)
  const latest = [...implied].reverse().find(point => point.value != null)
  const lines = view === 'levels' ? [{ key: 'production', points: p.points }, { key: 'consumption', points: c.points }]
    : [{ key: 'balance', points: view === 'ratio' ? ratio : implied }]
  return <section className="rounded-xl border border-edge bg-panel p-5 space-y-4">
    <h2 className="font-semibold">Production vs consumption · {fuel.toLowerCase()}</h2>
    <DataFreshness sources={['energy_institute']} />
    {data.some(h => h.meta.stale || h.meta.freshness_status === 'stale' || h.meta.sync_status !== 'ok') ? <p className="text-xs text-amber-300">Source freshness or refresh warning; showing the last available annual observations.</p> : null}
    <div className="flex flex-wrap gap-4 justify-between">
      <SegmentedControl
        label={`Structural ${production.commodity} measure`}
        value={view}
        onChange={setView}
        options={[
          {
            value: 'levels',
            label: 'Production vs consumption'
          },
          {
            value: 'ratio',
            label: 'Production / consumption'
          },
          {
            value: 'balance',
            label: 'Implied surplus / deficit'
          }
        ]}
      />
      <SegmentedControl
        label={`${fuel} balance time range`}
        value={range}
        onChange={setRange}
        options={ranges}
      />
    </div>
    <p className="text-sm">Implied structural surplus (+) / deficit (−): <strong>{localNumber(latest?.value)} {production.unit}</strong> · {latest?.date.slice(
      0,
      4
    ) || 'No common year'}</p>
    <TimeSeriesChart
      data={mergeAnnual(
        lines,
        range
      )}
      series={lines.map((line, i) => ({
        key: line.key,
        name: line.key === 'balance' ? view === 'ratio' ? 'Production / consumption' : 'Implied surplus / deficit' : line.key === 'production' ? `${fuel} production` : `${fuel} consumption`,
        color: colors[i]
      }))}
      unit={view === 'ratio' ? 'ratio' : production.unit}
      height={350}
      lineType="linear"
      numericTimeAxis
      showDots
      zeroLine={view === 'balance'}
    />
    <Methodology>
      <p>Implied balance = production − consumption for matching years. Source coverage differs between production and
        consumption; this is not a reconciled balance or measured net imports. {production.commodity === 'oil' ? 'Refinery gains, biofuels, inventories and other flows can differ.' : 'Stocks, transformation losses and differences in source coverage can affect this implied balance.'} <Link
        className="text-accent-text"
        to={`/energy/countries/${production.country}/trade`}
      >View reported trade →</Link></p>
    </Methodology>
  </section>
}

function SelectedHistory({ id }: { id: string }) {
  const { data, loading, error } = useApi(signal => energyApi.chart(id, signal), [id])
  if (loading) return <LoadingState />
  if (error || !data) return <ErrorState message={error || 'Annual history unavailable'} />
  const last = data.points.filter(p => p.value != null).at(-1)?.date
  const growth = (years: number) => annualGrowth(data.points, years).find(p => p.date === last)?.value
  return <div className="space-y-3">
    <div className="flex flex-wrap gap-6 text-sm">
      <span>Annual {data.meta.metric} growth: <strong>{localNumber(growth(1))}%</strong></span>
      <span>CAGR 5Y: <strong>{localNumber(growth(5))}%</strong></span>
      <span>CAGR 10Y: <strong>{localNumber(growth(10))}%</strong></span>
      <span className="text-muted">As of {last?.slice(
        0,
        4
      ) || '—'} · — means unavailable</span>
    </div>
    {data.meta.metadata.historical_only ? <p className="text-sm text-amber-300">Historical primary energy consumption · frozen 2024 edition. Fossil-fuel equivalent method; not comparable to Total
      Energy Supply (TES). No later observations are appended.</p> : null}
    <EnergyHistoryChart key={id} history={{ ...data, points: usefulAnnualPoints(data.points) }} />
    <details className="text-xs text-muted">
      <summary>Source definitions and units</summary>
      <p className="mt-2">Original series: {data.meta.source_series_id} · original unit: {String(data.meta.metadata.original_unit || data.meta.unit)} · normalized unit: {data.meta.unit}</p>
      <p>
        {String(data.meta.metadata.definition_note || '')}
      </p>
      <p>
        {(data.meta.metadata.notes as string[] | undefined)?.join(' ')}
      </p>
      <p>
        {(data.meta.metadata.definitions as string[] | undefined)?.join(' ')}
      </p>
      <a
        className="text-accent-text mr-4"
        href={String(data.meta.metadata.methodology_url || 'https://www.energyinst.org/statistical-review/about')}
      >Official methodology</a>
      <a
        className="text-accent-text"
        href={String(data.meta.metadata.source_url)}
      >Official downloadable workbook</a>
    </details>
  </div>
}

export function EnergyLongTerm({ catalog, country }: { catalog: EnergyCatalog; country?: string }) {
  const annual = catalog.series.filter(s => s.source === 'Energy Institute' && s.frequency === 'annual' && s.country)
  const [chosenCountry, setCountry] = useState('CN')
  const [chosenSeries, setSeries] = useState('')
  const [compare, setCompare] = useState<string[]>(['IN'])
  const code = country || (annual.some(s => s.country === chosenCountry) ? chosenCountry : annual[0]?.country || 'CN')
  const national = annual.filter(s => s.country === code).sort((a, b) => a.title.localeCompare(b.title))
  const active = national.find(s => annualDefinitionKey(s) === chosenSeries) || national.find(s => s.metric === 'consumption' && s.commodity === 'oil' && s.product === 'total_oil' && s.unit === 'kb/d') || national[0]
  const peers = useApi(signal => active ? energyApi.comparison(active.id, signal) : Promise.resolve([]), [active?.id])
  const compatible = (peers.data || []).filter(s => active && annualDefinitionKey(s) === annualDefinitionKey(active))
  const visibleCompare = compare.filter(c => c !== code && compatible.some(s => s.country === c))
  const names = new Map(catalog.countries.map(c => [c.iso2, c.display_name]))
  const balanceFuel = active && ['oil', 'gas', 'coal'].includes(active.commodity) ? active.commodity : 'oil'
  const pair = structuralPair(national, balanceFuel)
  function preset(codes: string[], metric: string) {
    setCountry(codes[0])
    setCompare(codes.slice(1))
    const series = annual.find(s => s.country === codes[0] && s.commodity === 'oil' && s.product === 'total_oil' && s.metric === metric && s.unit === 'kb/d')
    setSeries(series ? annualDefinitionKey(series) : '')
  }
  return <div className="space-y-5">
    <p className="text-sm text-muted">Long-term annual energy structure · Energy Institute Statistical Review. Revised history, not a short-term trading
      signal. Charts start with the longest available history; coverage varies by country and series.</p>
    {catalog.source_health?.['Energy Institute historical primary energy']?.status === 'error' ? <p className="text-sm text-amber-300">Historical primary energy archive refresh unavailable; any previously validated history is retained. {catalog.source_health['Energy Institute historical primary energy'].detail}</p> : null}
    {!active ? <p className="rounded-xl border border-edge bg-panel p-5">No Energy Institute annual history is available for this country yet.</p> : <>
      <div className="flex flex-wrap gap-4 items-end">
        {!country ? <label className="text-sm">Country<select
          className="block rounded border border-edge bg-ink p-2"
          value={code}
          onChange={e => setCountry(e.target.value)}
        >
          {catalog.countries.filter(c => annual.some(s => s.country === c.iso2)).map(c => <option
            key={c.iso2}
            value={c.iso2}
          >
            {c.display_name}
          </option>)}
        </select></label> : null}
        <label className="text-sm flex-1">Annual series<select
          className="block w-full rounded border border-edge bg-ink p-2"
          value={annualDefinitionKey(active)}
          onChange={e => setSeries(e.target.value)}
        >
          {national.map(s => <option
            key={s.id}
            value={annualDefinitionKey(s)}
          >{s.title} · {s.unit}</option>)}
        </select></label>
        {!country ? <>
          <button
            className="rounded border border-edge p-2 text-xs text-accent-text"
            onClick={() => preset(
              [
                'CN',
                'IN'
              ],
              'consumption'
            )}
          >China vs India consumption</button>
          <button
            className="rounded border border-edge p-2 text-xs text-accent-text"
            onClick={() => preset(
              [
                'US',
                'SA'
              ],
              'production'
            )}
          >US vs Saudi production</button>
        </> : null}
      </div>
      <SelectedHistory key={active.id} id={active.id} />
      {peers.error ? <ErrorState message={peers.error} /> : null}
      <fieldset className="rounded-xl border border-edge p-4">
        <legend className="px-2 text-sm">Compare countries · choose up to five additional countries</legend>
        <div className="flex flex-wrap gap-3 max-h-40 overflow-auto">
          {compatible.filter(s => s.country !== code).map(s => <label
            key={s.id}
            className="text-xs flex items-center gap-2"
          >
            <input
              type="checkbox"
              checked={compare.includes(s.country!)}
              disabled={visibleCompare.length >= 5 && !compare.includes(s.country!)}
              onChange={e => setCompare(old => e.target.checked ? [
                ...old.filter(c => c !== code && compatible.some(s => s.country === c)),
                s.country!
              ] : old.filter(c => c !== s.country))}
            />
            {names.get(s.country!) || s.country}
          </label>)}
        </div>
      </fieldset>
      <AnnualComparison
        key={`comparison:${active.id}`}
        series={[
          active,
          ...compatible.filter(s => s.country !== code && compare.includes(s.country!))
        ]}
        names={names}
      />
      {pair ? <FuelBalance
        key={`balance:${code}:${balanceFuel}`}
        production={pair.production}
        consumption={pair.consumption}
      /> : <p className="text-xs text-muted">Comparable {balanceFuel} production and consumption are not both available for this country.</p>}
    </>}
    <a
      className="text-xs text-accent-text"
      href="https://www.energyinst.org/statistical-review/resources-and-data-downloads"
    >Energy Institute · official data downloads and methodology</a>
  </div>
}
