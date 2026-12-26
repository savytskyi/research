import { useState } from 'react'
import { Methodology } from './EnergyExplorer'
import { Link } from 'react-router-dom'
import type { EnergyCatalog, EnergySeries } from '../../shared/types/energy'
import { energyApi } from '../lib/energy'
import { tradeProducts, tradeSeries, unresolved, valueAt, partnerPeriod } from '../lib/trade'
import { useApi } from '../hooks/useApi'
import { EnergyHistoryChart } from './EnergyHistoryChart'
import { LoadingState, ErrorState } from './LoadingState'
import { DataFreshness } from './DataFreshness'

function History({ series }: { series: EnergySeries }) {
  const { data, loading, error } = useApi(signal => energyApi.history(series.id, signal), [series.id])
  if (loading) return <LoadingState label="Loading monthly trade history…" />
  if (error || !data) return <ErrorState message={error || 'History unavailable'} />
  return <EnergyHistoryChart history={data} />
}

function Partners({ series, period, countries, onSelect, title }: {
  series: EnergySeries[]; period?: string; countries: EnergyCatalog['countries']; onSelect: (s: EnergySeries) => void; title: string
}) {
  if (!period) return <p>{title}: no complete source period available.</p>
  const rows = series.map(s => ({ series: s, ...valueAt(s.trade_points || [], period) }))
  rows.sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity))
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-3">
    <h3 className="font-semibold">{title} · {period.slice(0, 7)}</h3>
    <p className="text-xs text-muted">Latest synchronized completed calendar month. Partner reporting may be incomplete; special areas are excluded. Showing
      up to 30 partners. Click a partner for bilateral history.</p>
    {!rows.length ? <p className="text-sm text-muted">No bilateral observations synchronized.</p> : <ul className="space-y-1">{rows.slice(0, 30).map(row => {
      const shipment = row.series.metadata?.shipment_country
      const partner = row.series.metric === 'imports' ? row.series.origin_country || (typeof shipment === 'string' ? shipment : null) : row.series.destination_country
      return <li key={row.series.id}>
        <button
          className="flex w-full justify-between rounded p-2 text-left hover:bg-hover"
          onClick={() => onSelect(row.series)}
        >
        <span className="text-accent-text">{countries.find(c => c.iso2 === partner)?.display_name || partner}</span>
        <span>{row.value == null ? row.status : `${row.value.toLocaleString(undefined, { maximumFractionDigits: 1 })} ${row.series.unit}`}</span>
      </button>
      </li>
    })}</ul>}
  </section>
}

function Metric({ catalog, country, product, metric, unit }: {
  catalog: EnergyCatalog; country: string; product: string; metric: string; unit: string
}) {
  const series = tradeSeries(catalog.series, country, product, metric, unit)[0]
  const label = `${tradeProducts.find(p => p[0] === product)?.[1] || product} ${metric.replace('_', ' ')}`
  return series ? <History key={series.id} series={series} /> : <section className="rounded-xl border border-edge bg-panel p-4 space-y-2">
    <h3 className="font-semibold">
      {label}
    </h3>
    <p className="text-sm text-muted">
      {unresolved[product] ? `Not separately identifiable. ${unresolved[product]} A verified national tariff-line mapping is required.` : 'Not reported in synchronized data. Historical chart unavailable; no zero values have been inferred.'}
    </p>
  </section>
}

export function EnergyTrade({ catalog, country: fixedCountry }: { catalog: EnergyCatalog; country?: string }) {
  const [country, setCountry] = useState(fixedCountry || catalog.series.find(s => s.source === 'UN Comtrade')?.country || Object.keys(catalog.trade_shards || {})[0] || 'CN')
  const [product, setProduct] = useState('crude')
  const [direction, setDirection] = useState('imports')
  const [unit, setUnit] = useState('tonnes')
  const [bilateralId, setBilateral] = useState('')
  const partners = useApi(signal => energyApi.tradeCountry(country, undefined, signal), [country])
  const available = [
    ...catalog.series.filter(s => s.source === 'UN Comtrade' && s.scope === 'national'),
    ...(partners.data || []).filter(s => s.country === country)
  ]
  const bilateral = tradeSeries(available, country, product, direction, unit, 'bilateral')
  const chosen = bilateral.find(s => s.id === bilateralId)
  const imports = tradeSeries(available, country, product, 'imports', unit)[0]
  const exports = tradeSeries(available, country, product, 'exports', unit)[0]
  const importPeriod = partnerPeriod(imports, tradeSeries(available, country, product, 'imports', unit, 'bilateral'))
  const exportPeriod = partnerPeriod(exports, tradeSeries(available, country, product, 'exports', unit, 'bilateral'))
  const importRanks = useApi(signal => importPeriod ? energyApi.tradeCountry(country, importPeriod, signal) : Promise.resolve([]), [country, importPeriod])
  const exportRanks = useApi(signal => exportPeriod ? energyApi.tradeCountry(country, exportPeriod, signal) : Promise.resolve([]), [country, exportPeriod])
  const latest = direction === 'imports' ? importPeriod : exportPeriod
  const health = catalog.source_health?.['UN Comtrade']
  const review = (period?: string) => health?.review_periods?.includes(`${country}/${period?.slice(0, 7).replace('-', '')}`)
  const comparison = (s: EnergySeries, date: string) => s.trade_points?.some(p => p.date === date) ? valueAt(
    s.trade_points,
    date
  ) : {
    value: null,
    status: 'Outside synchronized comparison coverage'
  }
  const global = catalog.countries.flatMap(c => tradeSeries(available, c.iso2, product, direction, unit))
  const globalPeriod = global.map(s => s.last_period).sort().at(-1)
  const selectClass = 'rounded border border-edge bg-ink p-2 text-foreground'
  return <div className="space-y-5">
    <p className="text-sm text-muted">Source: UN Comtrade · Monthly · Latest available period: {latest?.slice(
      0,
      7
    ) || 'not synchronized'}. Net weight is shown in tonnes; trade value in USD. Original quantity, unit, estimates and HS version remain in
      source metadata. No density or barrel conversion is assumed.</p>
    {health ? <p className="text-sm text-muted">Synchronization: {health.status.replaceAll(
      '_',
      ' '
    )}. {health.detail}{health.review_periods?.length ? ` ${health.review_periods.length} previously collected periods are absent from current availability and require review; retained history may be withdrawn upstream.` : ''}</p> : null}
    <Methodology>
      <p>0 = reported zero. Missing = a record without the measure. Not reported = no record in synchronized coverage, which
        may still be awaiting backfill. Neither means zero. Import and export mirror reports can differ.</p>
    </Methodology>
    {country === 'IN' ? <p className="text-sm text-amber-300">India imports use country of consignment, which can differ from origin. Exports use customs-declared destination; last
      known destination is not compiled. <a
      className="text-accent-text"
      href="https://www.dgciskol.gov.in/writereaddata/Downloads/20251010175904NMDS.pdf"
      target="_blank"
      rel="noreferrer"
    >DGCIS methodology</a></p> : null}
    <div className="flex flex-wrap gap-4">
      {!fixedCountry ? <label className="text-sm">Country trade explorer <select
        className={selectClass}
        value={country}
        onChange={e => setCountry(e.target.value)}
      >
        {catalog.countries.map(c => <option
          key={c.iso2}
          value={c.iso2}
        >
          {c.display_name}
        </option>)}
      </select></label> : null}
      <label className="text-sm">Commodity / product <select
        className={selectClass}
        value={product}
        onChange={e => setProduct(e.target.value)}
      >
        {tradeProducts.map(([key, label]) => <option
          key={key}
          value={key}
        >
          {label}
        </option>)}
      </select></label>
      <label className="text-sm">Direction <select
        className={selectClass}
        value={direction}
        onChange={e => setDirection(e.target.value)}
      >
        <option value="imports">Imports</option>
        <option value="exports">Exports</option>
      </select></label>
      <label className="text-sm">Measure <select
        className={selectClass}
        value={unit}
        onChange={e => setUnit(e.target.value)}
      >
        <option value="tonnes">Net weight · tonnes</option>
        <option value="USD">Trade value · USD</option>
        <option value="kg">Original quantity · kg</option>
        <option value="litres">Original quantity · litres</option>
        <option value="m3">Original quantity · m³</option>
        <option value="bbl">Original quantity · reported barrels</option>
      </select></label>
    </div>
    {!fixedCountry ? <section className="rounded-xl border border-edge bg-panel p-4 space-y-3">
      <h2 className="font-semibold">Global overview · reported country coverage</h2>
      <DataFreshness sources={[
        'comtrade',
        'comtrade_backfill'
      ]} />
      <p className="text-xs text-muted">{new Set(global.map(s => s.country)).size} reporting countries for this selection. Common comparison period: {globalPeriod?.slice(
        0,
        7
      ) || 'not available'}. Country totals are not added into a world total: coverage and reporting dates differ. Select a country to inspect its history.</p>
      <div className="flex flex-wrap gap-2">
        {global.map(s => <button
          key={s.id}
          className="rounded border border-edge p-2 text-sm text-accent-text"
          onClick={() => setCountry(s.country!)}
        >{catalog.countries.find(c => c.iso2 === s.country)?.display_name || s.country} · {globalPeriod && comparison(
          s,
          globalPeriod
        ).value != null ? `${comparison(
          s,
          globalPeriod
        ).value!.toLocaleString(
          undefined,
          { maximumFractionDigits: 1 }
        )} ${s.unit}` : globalPeriod ? comparison(
          s,
          globalPeriod
        ).status : 'No comparison period'}</button>)}
      </div>
    </section> : null}
    <h2 className="text-lg font-semibold">{catalog.countries.find(c => c.iso2 === country)?.display_name} · monthly trade</h2>
    <DataFreshness sources={['comtrade']} />
    <Metric catalog={catalog} country={country} product={product} metric={direction} unit={unit} />
    {partners.loading ? <LoadingState label="Loading partner index…" /> : partners.error ? <ErrorState message={partners.error} /> : null}
    {importRanks.error || exportRanks.error ? <ErrorState message={importRanks.error || exportRanks.error || 'Partner ranking unavailable'} /> : null}
    {importRanks.loading || exportRanks.loading ? <LoadingState label="Loading exact-period partner rankings…" /> : null}
    <div className="grid gap-4 lg:grid-cols-2">
      <Partners
        title={country === 'IN' ? 'Top countries of consignment' : 'Top origins'}
        countries={catalog.countries}
        series={tradeSeries(
          importRanks.data || [],
          country,
          product,
          'imports',
          unit,
          'bilateral'
        )}
        period={review(importPeriod) ? undefined : importPeriod}
        onSelect={s => {
          setDirection('imports')
          setBilateral(s.id)
        }}
      />
      <Partners
        title="Top destinations"
        countries={catalog.countries}
        series={tradeSeries(
          exportRanks.data || [],
          country,
          product,
          'exports',
          unit,
          'bilateral'
        )}
        period={review(exportPeriod) ? undefined : exportPeriod}
        onSelect={s => {
          setDirection('exports')
          setBilateral(s.id)
        }}
      />
    </div>
    <section className="space-y-3">
      <h2 className="font-semibold">Bilateral historical flow</h2>
      <DataFreshness sources={['comtrade']} />
      <label className="text-sm">Partner <select
        className={selectClass}
        value={chosen?.id || ''}
        onChange={e => setBilateral(e.target.value)}
      >
        <option value="">Choose a partner</option>
        {bilateral.map(s => <option
          key={s.id}
          value={s.id}
        >{s.origin_country || (typeof s.metadata?.shipment_country === 'string' ? `Consignment: ${s.metadata.shipment_country}` : 'Unverified origin')} → {s.destination_country} · {s.title}</option>)}
      </select></label>
      {chosen ? <History
        key={chosen.id}
        series={chosen}
      /> : <p className="text-sm text-muted">Select an origin or destination above to chart the monthly bilateral flow.</p>}
    </section>
    <details className="space-y-4" open>
      <summary className="cursor-pointer font-semibold">Country trade dashboard · all key products</summary>
      <div className="space-y-4">
        {([
          'crude',
          'gasoline',
          'diesel_gasoil',
          'jet_kerosene',
          'fuel_oil',
          'lpg'
        ] as const).flatMap(p => (p === 'crude' ? [
          'imports',
          'exports',
          'net_imports'
        ] : [
          'imports',
          'exports'
        ]).map(metric =>
        (p === product && metric === direction) || !tradeSeries(
            catalog.series,
            country,
            p,
            metric,
            unit
          ).length ? null : <Metric
            key={`${p}/${metric}/${country}/${unit}`}
            catalog={catalog}
            country={country}
            product={p}
            metric={metric}
            unit={unit}
          />))}
      </div>
    </details>
    {country === 'CN' ? <Link className="text-accent-text text-sm" to="/china-trade">China customs product-specific trade →</Link> : null}
  </div>
}
