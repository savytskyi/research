import { useState } from 'react'
import type { EnergyCatalog } from '../../shared/types/energy'
import { energyApi } from '../lib/energy'
import { useApi } from '../hooks/useApi'
import { countryGasSeries, countryGasPartners } from '../lib/entsog'
import { ResearchHistory } from './EnergyResearch'
import { EnergyPipeline } from './EnergyPipeline'
import { EnergyHistoryChart } from './EnergyHistoryChart'
import { LoadingState, ErrorState } from './LoadingState'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers'
const number = (value: Reading) => localNumber(value, 1, 'Unavailable')

export function CountryGasOverview({ catalog, country }: { catalog: EnergyCatalog; country: string }) {
  const [selected, setSelected] = useState('')
  const totals = countryGasSeries(catalog.series, country)
  const production = catalog.series.filter(s => s.country === country && s.source !== 'ENTSOG' && s.commodity === 'gas' && s.metric === 'production')
  const lngExports = catalog.series.filter(s => s.country === country && s.source !== 'ENTSOG' && s.product === 'lng' && s.metric === 'exports' && !s.destination_country)
  const partners = countryGasPartners(catalog.series, country)
  const active = totals.find(s => s.id === selected) || totals[0]
  const history = useApi(signal => active ? energyApi.history(active.id, signal) : Promise.resolve(null), [active?.id])
  return <section className="space-y-4" aria-label="Country gas flow overview">
    <h2 className="text-lg font-semibold">Gas production, exports and deliveries</h2>
    <DataFreshness sources={['entsog', 'gie']} />
    <p className="text-xs text-muted">Production is reported separately by national or statistical sources in the country cards above, with its original
      frequency. ENTSOG measures infrastructure flows. Destination changes can reflect rerouting and do not establish
      a change in production. LNG cargo imports/exports require separate trade or shipping evidence; terminal send-out
      measures regasification into the grid.</p>
    {!production.length ? <p className="text-xs text-muted">No synchronized national gas production series is available. Export deliveries cannot fill this gap.</p> : null}
    {country === 'NO' ? <p className="text-xs text-muted">German and Dutch reception routes are included using fixed canonical reporters. Emden GUD/Thyssengas and Dornum NETRA
      duplicate reports are each counted once; aliases remain individually inspectable. These are receiving-network
      deliveries, including possible downstream transit.</p> : null}
    {lngExports.length ? <details className="rounded border border-edge p-4">
      <summary>LNG exports · trade observations, separate units and frequency</summary>
      <ResearchHistory
        series={lngExports[0]}
        catalog={catalog.series}
      />
    </details> : <p className="text-xs text-muted">LNG exports: no synchronized national cargo/trade total for this selection. ENTSOG send-out does not measure LNG exports.</p>}
    <div className="grid gap-3 sm:grid-cols-3">
      {totals.map(s => <button
        key={s.id}
        type="button"
        onClick={() => setSelected(s.id)}
        aria-pressed={active?.id === s.id}
        className="rounded border border-edge bg-panel p-4 text-left"
      >
      <strong>
          {String(s.metadata.name)}
        </strong>
        <p>{number(s.pipeline_summary?.current)} {s.unit}</p>
        {s.pipeline_summary?.current == null && s.pipeline_summary?.reported_subtotal != null ? <p className="text-xs text-amber-300">Partial subtotal: {number(s.pipeline_summary.reported_subtotal)} {s.unit}</p> : null}
      {s.pipeline_summary?.current == null && s.pipeline_summary?.last_complete ? <p className="text-xs text-muted">Last complete, same scope: {number(s.pipeline_summary.last_complete.value)} {s.unit} · {s.pipeline_summary.last_complete.date}</p> : null}
      <p className="text-xs text-muted">{s.pipeline_summary?.date} · ENTSOG · {s.freshness_status || 'unknown'}</p>
      <p className="text-xs text-muted">YoY {number(s.pipeline_summary?.yoy_pct)}{s.pipeline_summary?.yoy_pct != null ? '%' : ''} · Reporting {s.pipeline_summary?.reported_components ?? '—'}/{s.pipeline_summary?.component_count ?? '—'} ({number(s.pipeline_summary?.coverage_pct)}%)</p>
      <p className="text-xs text-muted">Monitored geography only; partial national coverage. Transit can occur within imports and exports.</p>
    </button>)}
    </div>
    {history.loading ? <LoadingState /> : history.error ? <ErrorState message={history.error} /> : history.data ? <EnergyHistoryChart
      key={history.data.meta.id}
      history={history.data}
    /> : null}
    <details className="rounded border border-edge p-4">
      <summary>Import / export partners · monitored adjacent systems</summary>
      <ul className="mt-3 space-y-2 text-sm">
        {partners.map(s => <li key={s.id}>{String(s.metadata.name)} · {number(s.pipeline_summary?.current)} GWh/d · {s.pipeline_summary?.date} · reporting {number(s.pipeline_summary?.coverage_pct)}%</li>)}
      </ul>
      <p className="text-xs text-muted">Ranked by latest reported flow. Different source days and partial geography limit comparisons; no production-origin attribution.</p>
    </details>
    <EnergyPipeline catalog={catalog} country={country} />
  </section>
}
