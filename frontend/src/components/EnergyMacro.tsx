import { useState } from 'react'
import type { EnergyCatalog, EnergyHistory } from '../../shared/types/energy'
import { energyApi } from '../lib/energy'
import { deriveMacro, oilCandidate, energyCandidate, loadMacroHistories } from '../lib/macro'
import type { MacroChart } from '../lib/macro'
import { mergeAnnual } from '../lib/longTerm'
import { useApi } from '../hooks/useApi'
import { TimeSeriesChart } from './TimeSeriesChart'
import { SegmentedControl } from './Controls'
import { ErrorState, LoadingState } from './LoadingState'
import { DataFreshness } from './DataFreshness'

const primary: Record<string, string> = {
  'SP.POP.TOTL': 'Population',
  'NY.GDP.MKTP.KD': 'GDP (constant 2015 US$)',
  'NY.GDP.MKTP.KD.ZG': 'Real GDP growth',
  'IS.AIR.PSGR': 'Air passengers carried',
  'IS.AIR.GOOD.MT.K1': 'Air freight',
  'IS.SHP.GOOD.TU': 'Container port traffic',
  'NV.IND.MANF.KD': 'Manufacturing value added (constant 2015 US$)'
}
function Chart({ chart, range }: { chart: MacroChart; range: string }) {
  const latest = chart.points.filter(p => p.value != null).at(-1)
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-3" aria-label={chart.title}>
    <h3 className="font-semibold">{chart.title}</h3>
    <p className="text-xs text-muted">{chart.source} · {chart.unit} · Latest year: {latest?.date.slice(0, 4) || 'Unavailable'}</p>
    {latest ? <TimeSeriesChart
      data={mergeAnnual(
        [{
          key: 'value',
          points: chart.points
        }],
        range
      )}
      series={[{
        key: 'value',
        name: chart.title,
        color: '#4cc9f0'
      }]}
      unit={chart.unit}
      height={280}
      lineType="linear"
      numericTimeAxis
      showDots
    /> : <p className="text-sm text-muted">No matching annual observations available.</p>}
    {chart.stale ? <p className="text-xs text-amber-300">Latest source observation is older than its freshness threshold; historical data remains available.</p> : null}
    <details className="text-xs text-muted">
      <summary className="cursor-pointer">Definition and calculation</summary>
      <p className="mt-2">
        {chart.note}
      </p>
    </details>
  </section>
}
function sourceChart(h: EnergyHistory): MacroChart {
  return {
    id: h.meta.id,
    title: h.meta.title,
    unit: h.meta.unit,
    source: h.meta.source,
    points: h.points,
    stale: h.meta.freshness_status === 'stale',
    note: `${String(h.meta.metadata.coverage_note || '')}. ${String(h.meta.metadata.definition || '')}`
  }
}
export function EnergyMacro({ catalog, country }: { catalog: EnergyCatalog; country: string }) {
  const [range, setRange] = useState('20Y')
  const [extra, setExtra] = useState('SP.URB.TOTL')
  const [comparison, setComparison] = useState('')
  const national = catalog.series.filter(s => s.country === country)
  const oil = oilCandidate(national)
  const energy = energyCandidate(national)
  const inputs = national.filter(s => s.source === 'World Bank' || s.id === oil?.id || s.id === energy?.id)
  const ids = inputs.map(s => s.id).join(',')
  const { data, loading, error } = useApi(signal => loadMacroHistories(inputs, id => energyApi.chart(id, signal)), [ids])
  const histories = data?.histories || []
  const structural = histories.filter(h => h.meta.source === 'World Bank')
  const chosen = structural.find(h => h.meta.source_series_id === extra) || structural[0]
  const selectedIndicator = chosen?.meta.source_series_id
  const peers = useApi(signal => chosen ? energyApi.comparison(chosen.meta.id, signal) : Promise.resolve([]), [chosen?.meta.id])
  const compared = (peers.data || []).find(s => s.country === comparison && s.source === 'World Bank' && s.source_series_id === selectedIndicator && s.unit === chosen?.meta.unit)
  const other = useApi(signal => compared ? energyApi.chart(compared.id, signal) : Promise.resolve(null), [compared?.id])
  if (loading) return <LoadingState label="Loading macro histories…" />
  if (error || !data) return <ErrorState message={error || 'Macro history unavailable'} />
  const derived = deriveMacro(histories)
  return <div className="space-y-5">
    <h2 className="text-lg font-semibold">Macro / Structural</h2>
    <DataFreshness sources={['world_bank']} />
    <p className="text-sm text-muted">Annual demand context from World Development Indicators. Revised historical observations, not release-date trading
      signals. Missing years remain blank. Nominal GDP measures current-dollar size; use constant-price GDP for changes over time.</p>
    <SegmentedControl
      label="Macro historical time range"
      value={range}
      onChange={setRange}
      options={[
        '10Y',
        '20Y',
        '30Y',
        'MAX'
      ].map(value => ({
        value,
        label: value === 'MAX' ? 'All' : value
      }))}
    />
    {histories.some(h => h.meta.sync_status !== 'ok') ? <p className="text-amber-300 text-sm">Some sources failed to refresh; showing their last successful snapshots.</p> : null}
    {data.failures.length ? <ul className="text-sm text-amber-300">
      {data.failures.map(item => <li key={item.id}>{item.title}: {item.detail}. Other histories remain available.</li>)}
    </ul> : null}
    <div className="grid gap-4 xl:grid-cols-2">{Object.entries(primary).map(([id]) => {
      const h = structural.find(h => h.meta.source_series_id === id)
      return h ? <Chart key={id} chart={sourceChart(h)} range={range} /> : null
    })}</div>
    <h2 className="text-lg font-semibold">Derived energy metrics</h2>
    <DataFreshness sources={['world_bank', 'energy_institute']} />
    {!energy ? <p className="text-sm text-muted">No EI annual total-energy consumption or supply in EJ is available. Reported World Bank energy-use metrics are shown where available.</p> : null}
    {!oil ? <p className="text-sm text-muted">Oil ratios need annual Energy Institute consumption or complete calendar years of JODI total-products demand in kb/d.</p> : null}
    <div className="grid gap-4 xl:grid-cols-2">
      {derived.map(chart => <Chart
        key={chart.id}
        chart={chart}
        range={range}
      />)}
      {structural.filter(h => [
        'EG.USE.PCAP.KG.OE',
        'EG.EGY.PRIM.PP.KD'
      ].includes(h.meta.source_series_id)).map(h => <Chart
        key={h.meta.id}
        chart={sourceChart(h)}
        range={range}
      />)}
    </div>
    {peers.error ? <ErrorState message={peers.error} /> : null}
    {chosen ? <section className="space-y-4">
      <h2 className="text-lg font-semibold">More indicators & country comparison</h2>
      <DataFreshness sources={['world_bank']} />
      <label className="block text-sm">Indicator<select
        aria-label="Indicator"
        className="mt-2 block max-w-full rounded border border-edge bg-ink p-2 sm:ml-3 sm:inline-block"
        value={chosen.meta.source_series_id}
        onChange={e => setExtra(e.target.value)}
      >
        {structural.map(h => <option
          key={h.meta.id}
          value={h.meta.source_series_id}
        >
          {h.meta.title}
        </option>)}
      </select></label>
      <Chart chart={sourceChart(chosen)} range={range} />
      <label className="block text-sm">Compare country<select
        aria-label="Compare country"
        className="mt-2 block max-w-full rounded border border-edge bg-ink p-2 sm:ml-3 sm:inline-block"
        value={comparison}
        onChange={e => setComparison(e.target.value)}
      >
        <option value="">None</option>
        {catalog.countries.filter(c => c.iso2 !== country && (peers.data || []).some(s => s.country === c.iso2 && s.source === 'World Bank' && s.source_series_id === selectedIndicator)).map(c => <option
          key={c.iso2}
          value={c.iso2}
        >
          {c.display_name}
        </option>)}
      </select></label>
      {other.loading && comparison ? <LoadingState /> : other.error ? <ErrorState message={other.error} /> : comparison && other.data && compared && other.data.meta.id === compared.id ? <>
        <TimeSeriesChart
          data={mergeAnnual(
            [
              {
                key: 'home',
                points: chosen.points
              },
              {
                key: 'other',
                points: other.data.points
              }
            ],
            range
          )}
          series={[
            {
              key: 'home',
              name: country,
              color: '#4cc9f0'
            },
            {
              key: 'other',
              name: comparison,
              color: '#f59e0b'
            }
          ]}
          unit={chosen.meta.unit}
          height={320}
          lineType="linear"
          numericTimeAxis
          showDots
        />
        <p className="text-xs text-muted">World Bank · same indicator and units · {country}: latest {chosen.points.filter(p => p.value != null).at(-1)?.date.slice(
          0,
          4
        ) || 'unavailable'} · {comparison}: latest {other.data.points.filter(p => p.value != null).at(-1)?.date.slice(
          0,
          4
        ) || 'unavailable'}</p>
      </> : null}
      <a
        className="text-xs text-accent-text"
        href={`https://data.worldbank.org/indicator/${chosen.meta.source_series_id}`}
      >World Bank · indicator definition and source</a>
    </section> : <p>No World Bank history has been synchronized for this country.</p>}
  </div>
}
