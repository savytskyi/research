import { fetchJson } from '../lib/http.ts'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import { DataFreshness } from '../components/DataFreshness'
import { OpecCrudeSeasonalPanel } from '../components/OpecCrudeSeasonal'
import { localNumber, type Reading } from '../lib/numbers.ts'

type Target = {
  country: string;
  kind: string;
  value: number | null;
  announced: string;
  effective_from: string;
  effective_to: string;
  source: string;
  notes: string;
  change?: number;
  exemption_status: string
}
type Production = {
  country: string;
  period: string;
  basis: string;
  quantity: string;
  value: number | null;
  change: number | null;
  published_change: number | null;
  target: number | null;
  target_status: string;
  deviation: number | null;
  page: number
}
type Forecast = { definition: string; region: string; period: string; value: number; revision: number | null; page: number }
type Index = {
  latest: string | null;
  vintages: Array<{
    vintage: string;
    released: string
  }>;
  stored_versions: number;
  licensing: string;
  limitations: string[];
  methodology: string[];
  targets: Target[];
  coverage: { production_months: string[] };
  source: string
}
type Report = {
  vintage: string;
  released: string;
  fetched_at: string;
  url: string;
  sha256: string;
  production: Production[];
  forecasts: Forecast[];
  basket: Array<{
    period: string;
    value: number
  }>;
  targets: Target[];
  notes: Array<{
    page: number;
    text: string
  }>;
  steo_status: string;
  previous_vintage: string | null
}
const panel = 'rounded-xl border border-edge bg-panel p-5 space-y-3'
const selectClass = 'rounded border border-edge bg-ink p-2 text-sm'
const fmt = (value: Reading) => localNumber(value, 3, 'Unavailable')

function SelectedReport({ vintage }: { vintage: string }) {
  const [basis, setBasis] = useState('secondary')
  const [country, setCountry] = useState('Total OPEC')
  const loaded = useApi(async signal => {
    return fetchJson<Report>(`/api/opec?vintage=${encodeURIComponent(vintage)}`, { signal, failure: 'OPEC report unavailable' })
  }, [vintage])
  if (loaded.loading) return <LoadingState />
  if (loaded.error || !loaded.data) return <ErrorState message={loaded.error || 'Report unavailable'} />
  const report = loaded.data
  const months = [...new Set(report.production.map(r => r.period))].sort()
  const latest = months.at(-1)
  const rows = report.production.filter(r => r.basis === basis && r.period === latest)
  const countries = [...new Set(report.production.filter(r => r.basis === basis).map(r => r.country))]
  const selectedCountry = countries.includes(country) ? country : countries[0]
  const trend = report.production.filter(r => r.basis === basis && r.country === selectedCountry).map(r => ({
    date: `${r.period}-01`,
    value: r.quantity === 'crude_production' ? r.value : null,
    target: r.target
  }))
  return <>
    <section className={panel}>
      <p className="text-sm text-muted">Report released {report.released} · Collected {report.fetched_at} · <a
        className="underline"
        href={report.url}
      >Official OPEC MOMR PDF</a> · Copyright OPEC</p>
      <p className="break-all text-xs text-muted">Evidence SHA-256: {report.sha256}</p>
      <div className="flex gap-3">
        <select
          aria-label="Production source basis"
          className={selectClass}
          value={basis}
          onChange={e => setBasis(e.target.value)}
        >
          <option value="secondary">Secondary sources</option>
          <option value="direct">Direct communication</option>
        </select>
        <select
          aria-label="Production country"
          className={selectClass}
          value={selectedCountry}
          onChange={e => setCountry(e.target.value)}
        >
          {countries.map(c => <option key={c}>
            {c}
          </option>)}
        </select>
      </div>
      <h2 className="font-semibold">Production trend · {selectedCountry} · tb/d</h2>
      <DataFreshness sources={['opec']} />
      <TimeSeriesChart
        data={trend}
        unit="tb/d"
        series={[
          {
            key: 'value',
            name: basis === 'secondary' ? 'Secondary-source crude production' : 'Direct-communication crude production',
            color: '#4cc9f0'
          },
          {
            key: 'target',
            name: 'Applicable published target',
            color: '#fbbf24',
            dashed: true
          }
        ]}
      />
      <p className="text-xs text-muted">The selected report supplies {months.join(', ')}. Values from earlier reports remain available through the vintage selector. Targets are policy levels; production capacity is unavailable.</p>
      <h2 className="font-semibold">Country production and applicable targets · {latest} · tb/d</h2>
      <DataFreshness sources={['opec']} />
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              {[
                'Country',
                'Quantity',
                'Production',
                'Monthly change',
                'Published change',
                'Target',
                'Above (+) / below (−)',
                'Target status',
                'PDF page'
              ].map(h => <th
                className="p-2"
                key={h}
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map(r => <tr
              className="border-t border-edge"
              key={r.country}
            >
              <td className="p-2">
                {r.country}
              </td>
              <td>
                {r.quantity}
              </td>
              <td>
                {fmt(r.value)}
              </td>
              <td>
                {fmt(r.change)}
              </td>
              <td>
                {fmt(r.published_change)}
              </td>
              <td>
                {fmt(r.target)}
              </td>
              <td>
                {fmt(r.deviation)}
              </td>
              <td>
                {r.target_status}
              </td>
              <td>
                {r.page}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-amber-300">Footnoted values are preserved as unclassified cells and excluded from the production chart and compliance calculations. Read their source notes.</p>
      <details>
        <summary className="text-sm">Production table notes</summary>
        {report.notes.map((n, i) => <p
          key={i}
          className="whitespace-pre-wrap text-xs text-muted"
        >PDF page {n.page}: {n.text}</p>)}
      </details>
    </section>
    <section className={panel}>
      <h2 className="font-semibold">Demand and liquids supply forecasts · mb/d</h2>
      <DataFreshness sources={['opec']} />
      <p className="text-xs text-muted">Revision versus {report.previous_vintage || 'unavailable consecutive vintage'}. Region and total rows overlap; do not sum them.</p>
      <div className="max-h-[480px] overflow-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              {[
                'Definition',
                'Region',
                'Period',
                'Forecast / estimate',
                'Revision',
                'PDF page'
              ].map(h => <th
                className="p-2"
                key={h}
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {report.forecasts.map((r, i) => <tr
              className="border-t border-edge"
              key={i}
            >
              <td className="p-2">
                {r.definition}
              </td>
              <td>
                {r.region}
              </td>
              <td>
                {r.period}
              </td>
              <td>
                {fmt(r.value)}
              </td>
              <td>
                {fmt(r.revision)}
              </td>
              <td>
                {r.page}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      <p className="text-sm text-muted">OPEC versus EIA STEO: {report.steo_status}</p>
    </section>
    <section className={panel}>
      <h2 className="font-semibold">OPEC Reference Basket · monthly average · USD/b</h2>
      <DataFreshness sources={['opec']} />
      <TimeSeriesChart
        data={report.basket.map(r => ({
          date: `${r.period}-01`,
          value: r.value
        }))}
        unit="USD/b"
        series={[{
          key: 'value',
          name: 'OPEC Reference Basket',
          color: '#4cc9f0'
        }]}
      />
    </section>
  </>
}

export function OpecPage() {
  const [vintage, setVintage] = useState('')
  const loaded = useApi(async signal => {
    return fetchJson<Index>('/api/opec', { signal, failure: 'No prepared OPEC reports are available.' })
  })
  if (loaded.loading) return <LoadingState />
  if (loaded.error || !loaded.data) return <div className="space-y-3">
    <ErrorState message="No prepared OPEC reports are available." />
    <Link className="text-sm text-accent-text underline" to="/data-sources?tab=manual">Import a Monthly Oil Market Report</Link>
  </div>
  const index = loaded.data
  const selected = vintage || index.latest
  return <div className="space-y-5">
    <PageHeader
      sources={['opec']}
      eyebrow="Official OPEC · monthly vintages"
      title="OPEC production and targets"
      subtitle="Crude production estimates, dated policy levels and MOMR forecasts"
    />
    <section className={panel}>
      <Link className="text-sm font-semibold text-accent-text underline" to="/data-sources?tab=manual">Import a Monthly Oil Market Report</Link>
      <p className="text-sm text-muted">{index.vintages.length} verified report vintages · {index.stored_versions} preserved report versions</p>
      <p className="text-sm">{index.licensing} <a className="underline" href="https://www.opec.org/terms-and-conditions.html">OPEC terms</a></p>
      <p className="text-xs text-muted">Production coverage: {index.coverage.production_months.join(', ') || 'No collected observations'}.</p>
      <a className="text-sm underline" href={index.source}>Official publications and archives</a>
      {selected && <select
        aria-label="MOMR report vintage"
        className={selectClass}
        value={selected}
        onChange={e => setVintage(e.target.value)}
      >
        {[...index.vintages].reverse().map(r => <option
          key={r.vintage}
          value={r.vintage}
        >{r.vintage} · released {r.released}</option>)}
      </select>}
    </section>
    <OpecCrudeSeasonalPanel />
    <OpecCrudeSeasonalPanel variant="opecplus" />
    {selected && <SelectedReport vintage={selected} />}
    <section className={panel}>
      <h2 className="font-semibold">Dated target register · tb/d</h2>
      <DataFreshness sources={['opec']} />
      <p className="text-sm text-muted">Reviewed announcements only; this is not a complete current policy schedule. Formal ceilings precede voluntary
        adjustments. Compensation and exemption coverage remain unverified where stated.</p>
      <div className="max-h-96 overflow-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              {[
                'Country',
                'Kind',
                'Level',
                'Change',
                'Announced',
                'Effective interval',
                'Exemptions',
                'Source'
              ].map(h => <th
                className="p-2"
                key={h}
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {index.targets.map((t, i) => <tr
              className="border-t border-edge"
              key={i}
            >
              <td className="p-2">
                {t.country}
              </td>
              <td>
                {t.kind}
              </td>
              <td>
                {fmt(t.value)}
              </td>
              <td>
                {fmt(t.change)}
              </td>
              <td>
                {t.announced}
              </td>
              <td>{t.effective_from}–{t.effective_to}</td>
              <td>
                {t.exemption_status}
              </td>
              <td>
                <a
                  className="underline"
                  href={t.source}
                  title={t.notes}
                >OPEC announcement</a>
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      {!index.targets.length && <p className="text-sm text-muted">No verified target records are available. Inspect the collection status above.</p>}
    </section>
    <section className={panel}>
      <h2 className="font-semibold">Sources and methodology</h2>
      {[
        ...index.methodology,
        ...index.limitations
      ].map(note => <p
        className="text-xs text-muted"
        key={note}
      >
        {note}
      </p>)}
    </section>
  </div>
}
