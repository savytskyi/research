import { useState } from 'react'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { energyApi } from '../lib/energy'
import { useApi } from '../hooks/useApi'
import { LoadingState, ErrorState } from './LoadingState'
import type { DetailedTradeIndex, TradeSlice } from '../../shared/types/petroleumTrade'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers'

const fmt = (value: Reading) => localNumber(value, 2, 'Unavailable')
const selectClass = 'max-w-full min-w-0 rounded border border-edge bg-ink p-2 text-foreground'

function History({ slice, priorities }: { slice: TradeSlice; priorities: string[] }) {
  const result = useApi(signal => energyApi.detailedTradeHistory(slice.id, signal), [slice.id])
  const [partner, setPartner] = useState('')
  const [month, setMonth] = useState('')
  const [metric, setMetric] = useState('value')
  const [priorityOnly, setPriorityOnly] = useState(false)
  const [showAll, setShowAll] = useState(false)
  if (result.loading) return <LoadingState label="Loading detailed trade history…" />
  if (result.error || !result.data) return <ErrorState message={result.error || 'Detailed trade unavailable'} />
  const rows = result.data.rows
  const periods = [...new Set(rows.map(r => r.period))].sort().reverse()
  const period = periods.includes(month) ? month : periods[0]
  const current = rows.filter(r => r.period === period)
  const total = current.find(r => r.partner_kind === 'total')
  const suppliers = current.filter(r => r.partner_kind === 'country').sort((a, b) => (b.value ?? -1) - (a.value ?? -1))
  const visible = priorityOnly ? suppliers.filter(r => priorities.includes(r.partner_iso2 || r.partner)) : suppliers
  const partners = [...new Map(rows.map(r => [r.partner, r.partner_name])).entries()]
  const chosen = partners.some(([p]) => p === partner) ? partner : total?.partner || suppliers[0]?.partner
  const evidence = current.find(r => r.partner === chosen) || total || current[0]
  // Insert calendar gaps so the chart never bridges missing months.
  const history = rows.filter(r => r.partner === chosen).sort((a, b) => a.period.localeCompare(b.period))
  const points: Array<{ period: string; value: number | null; rolling_3m: number | null; share_pct: number | null; replacement_proxy_pct?: number | null }> = []
  history.forEach((r, i) => {
    const previous = history[i - 1]
    if (previous) {
      const expected = new Date(`${previous.period}-01T00:00:00Z`)
      expected.setUTCMonth(expected.getUTCMonth() + 1)
      const gap = expected.toISOString().slice(0, 7)
      if (gap < r.period) points.push({ period: gap, value: null, rolling_3m: null, share_pct: null, replacement_proxy_pct: null })
    }
    points.push(r)
  })
  return <div className="space-y-4">
    <p className="text-sm text-muted">{slice.first_period}–{slice.last_period} · {slice.source} · {slice.measure} · {slice.unit}. Product totals sum observed tariff lines; unavailable lines are not zero. MoM/YoY changes require the same observed
      tariff-line cohort; classification or line-coverage changes leave comparisons unavailable.</p>
    {slice.product === 'crude' && <p className="text-xs text-muted">HS 2709 can include condensate. Where the source identifies condensate separately, it has its own product category.</p>}
    <p className="text-xs text-muted">Coverage: {slice.observed_months ?? periods.length} reported months ({slice.numeric_months ?? 'unknown'} with numeric observations) · {slice.missing_months?.length ?? 'unknown'} calendar gaps · latest reporting period age {slice.reporting_age_days ?? 'unknown'} days from month start. Partner coverage: {slice.latest_partners?.length ?? 'unknown'} reported countries in latest month ({slice.latest_numeric_partner_count ?? 'unknown'} with numeric observations; {slice.partners?.length ?? 'unknown'} across history). {evidence?.partner_basis}. {evidence?.shipment_country ? 'Import partner is consignment; origin is unavailable.' : ''}</p>
    <p className="text-xs text-muted">Selected release: {evidence?.published_at || 'publication date unavailable'} · {evidence?.release_status || 'revisable'} · release-vintage lag {fmt(evidence?.publication_lag_days)} days · first observed fetch lag {fmt(evidence?.observed_fetch_lag_days)} days (upper bound). {evidence?.publication_basis}. {evidence?.source_url && <a
      className="text-accent-text"
      href={evidence.source_url}
      target="_blank"
      rel="noreferrer"
    >Source evidence</a>}</p>
    {evidence?.dataset_kind === 'regulatory' && <p className="text-sm text-muted">Regulatory license-holder reports. Aviation includes gasoline, jet fuel and SAF. Diesel includes biodiesel, GTL and
      HVO. Export totals include bunker deliveries. Goods origin and export destination basis are unverified.</p>}
    {evidence?.share_is_lower_bound && <p className="text-xs text-muted">This country reports fewer tariff lines than the national product total. Its share is a lower bound from the observed tariff subtotal.</p>}
    {evidence?.quantity_estimated && <p className="text-sm text-muted">The source marks part of this physical quantity as estimated.</p>}
    {evidence?.source_total_inconsistent && <p className="text-sm text-amber-300">The source’s country values do not reconcile with its published total. Shares are unavailable.</p>}
    {evidence?.mixed_publication_vintages && <p className="text-sm text-muted">This product sum combines publication vintages. Availability uses the latest input date.</p>}
    {evidence?.inputs && <details className="text-xs text-muted">
      <summary>Tariff inputs and source provenance ({evidence.inputs.length})</summary>
      <ul>
        {evidence.inputs.map(input => <li key={`${input.code}-${input.measure}`}>{input.code} · {input.measure} · published {input.published_at || 'unknown'} · first observed {input.first_seen_at || 'unknown'} {input.source_url && <a
          className="text-accent-text"
          href={input.source_url}
          target="_blank"
          rel="noreferrer"
        >Source</a>}</li>)}
      </ul>
    </details>}
    <div className="flex flex-wrap gap-3">
      <label className="min-w-0 max-w-full">Month <select
        aria-label="Detailed trade month"
        className={selectClass}
        value={period}
        onChange={e => setMonth(e.target.value)}
      >
        {periods.map(p => <option key={p}>
          {p}
        </option>)}
      </select></label>
      <label className="min-w-0 max-w-full">History partner <select
        aria-label="Detailed trade partner"
        className={selectClass}
        value={chosen || ''}
        onChange={e => setPartner(e.target.value)}
      >
        {partners.map(([p, name]) => <option
          key={p}
          value={p}
        >
          {name}
        </option>)}
      </select></label>
    </div>
    <label className="block text-sm">History measure <select
      aria-label="Detailed trade history measure"
      className={selectClass}
      value={metric}
      onChange={e => setMetric(e.target.value)}
    >
      <option value="value">Reported quantity / value</option><option value="share_pct">Partner market share %</option>
      {slice.flow === 'imports' && <option value="replacement_proxy_pct">Russian replacement proxy % · select total partner</option>}
    </select></label>
    <div className="h-72"><RowsChart
                            rows={points}
                            height={'100%'}
                            x={{ kind: 'category', value: 'period' }}
                            legend={true}
                            series={[
                              {
                                id: String(metric),
                                value: metric,
                                label:
                                  metric === 'value'
                                    ? `Reported · ${slice.unit}`
                                    : metric === 'share_pct'
                                      ? 'Partner market share %'
                                      : 'Russian replacement proxy %',
                                color: '#22d3ee',
                              },
                              ...(metric === 'value'
                                ? [{ id: String('rolling_3m'), value: 'rolling_3m', label: '3-month average', color: '#fbbf24' }]
                                : []),
                            ]}
                          /></div>
    <p className="text-sm">Published total / observed tariff subtotal: {fmt(total?.value)} {slice.unit} · YoY {fmt(total?.yoy.pct)}% · HHI lower bound {fmt(total?.hhi_lower_bound)} · Identified partner coverage {fmt(total?.identified_coverage_pct)}% · Unallocated residual {fmt(total?.unidentified_value)} {slice.unit} ({fmt(total?.unidentified_share_pct)}%) · Share denominator: {evidence?.denominator_status?.replaceAll(
      '_',
      ' '
    ) || 'unavailable'}</p>
    {slice.flow === 'imports' && <p className="text-sm">Russian share: {fmt(total?.russian_share_pct)}% · Russian decline vs same month 2021: {fmt(total?.russian_decline_vs_2021)} {slice.unit} · Other supplier gains: {fmt(total?.non_russian_gains_vs_2021)} {slice.unit} · Replacement proxy: {fmt(total?.replacement_proxy_pct)}%</p>}
    <label className="text-sm flex gap-2"><input
      type="checkbox"
      checked={priorityOnly}
      onChange={e => setPriorityOnly(e.target.checked)}
    />Priority partners only · Russia, Saudi Arabia, Iraq, Iran, UAE, Kuwait, US, Brazil, Nigeria, Kazakhstan</label>
    <div className="overflow-x-auto">
      <table className="w-full text-sm text-left">
        <caption className="text-left text-muted pb-2">Country-to-country flows · {period} · ranked by selected reported measure. Rank uses all synchronized countries. Shares require a verified published denominator. Click to chart history.</caption>
        <thead>
          <tr>
            {[
              'Rank',
              'Reported country flow',
              'Goods origin',
              'Declared destination',
              'Shipment / consignment',
              'Partner',
              slice.unit,
              'Share %',
              'MoM change',
              'YoY change',
              'YoY %',
              'Partner mix MoM pp',
              'Partner mix YoY pp'
            ].map(h => <th
              className="p-2"
              key={h}
            >
              {h}
            </th>)}
          </tr>
        </thead>
      <tbody>
          {(showAll ? visible : visible.slice(
            0,
            30
          )).map(r => <tr
            key={r.partner}
            className="border-t border-edge"
          >
            <td className="p-2">
              {fmt(r.rank)}
            </td>
            <td className="p-2">{r.reported_flow_from_country || 'Unverified'} → {r.reported_flow_to_country || 'Unverified'}</td>
            <td className="p-2">
              {r.goods_origin_country || 'Unverified'}
            </td>
            <td className="p-2">
              {r.destination_country || 'Unverified'}
            </td>
            <td className="p-2">
              {r.shipment_country || 'Not reported'}
            </td>
            <td className="p-2">
              <button
                className="text-accent-text"
                onClick={() => setPartner(r.partner)}
              >
                {r.partner_name}
              </button>
            </td>
            {[
              r.value,
              r.share_pct,
              r.mom.change,
              r.yoy.change,
              r.yoy.pct,
              r.share_mom_pp,
              r.share_yoy_pp
            ].map((v, i) => <td
              key={i}
              className="p-2"
            >
              {fmt(v)}
            </td>)}
          </tr>)}
        </tbody>
    </table>
    </div>
    {visible.length > 30 && <button
      className="text-sm text-accent-text"
      onClick={() => setShowAll(!showAll)}
    >
      {showAll ? 'Show top 30' : `Show all ${visible.length} countries`}
    </button>}
  </div>
}

function Explorer({ index, country }: { index: DetailedTradeIndex; country?: string }) {
  const [filters, setFilters] = useState<Record<string, string>>({ measure: 'QUANTITY_IN_100KG' })
  let candidates = index.slices.filter(s => !country || s.reporter === country || (country === 'GR' && s.reporter === 'EL'))
  const fields = ['source','reporter','product','flow','district','measure','unit'] as const
  const controls = fields.map(field => {
    const options = [...new Set(candidates.map(s => s[field]))]
    const value = options.includes(filters[field]) ? filters[field] : options[0]
    const labels = new Map(candidates.map(s => [s.district, s.district_name]))
    candidates = candidates.filter(s => s[field] === value)
    return <label
      key={field}
      className="text-sm capitalize min-w-0 max-w-full"
    >{field} <select
      aria-label={`Detailed trade ${field}`}
      className={selectClass}
      value={value || ''}
      onChange={e => setFilters({
        ...filters,
        [field]: e.target.value
      })}
    >
        {options.map(o => <option
          key={o}
          value={o}
        >
          {field === 'district' ? `${o} · ${labels.get(o)}` : o.replaceAll(
            '_',
            ' '
          )}
        </option>)}
      </select></label>
  })
  const selected = candidates[0]
  return <>
    <div className="flex flex-wrap gap-3">
      {controls}
    </div>
    {selected ? <History
      key={selected.id}
      slice={selected}
      priorities={index.priority_partners || []}
    /> : <p className="text-sm text-muted">No detailed trade data synchronized for {country || 'this selection'}. Check source status below.</p>}
  </>
}

export function DetailedPetroleumTrade({ country }: { country?: string }) {
  const result = useApi(signal => energyApi.detailedTrade(signal), [])
  if (result.loading) return <LoadingState label="Loading bilateral trade…" />
  if (result.error || !result.data) return <section className="rounded-xl border border-edge p-4">
    <h2 className="font-semibold">Detailed petroleum trade</h2>
    <DataFreshness sources={[
      'petroleum_trade',
      'census_trade',
      'eurostat'
    ]} />
    <p className="text-sm text-muted">Prepared data unavailable. Run petroleum_trade/sync.py and inspect its source status.</p>
  </section>
  const index = result.data
  return <section className="min-w-0 rounded-xl border border-edge bg-panel p-4 space-y-4">
    <h2 className="text-lg font-semibold">Bilateral petroleum trade</h2>
    <DataFreshness sources={['comtrade', 'eurostat', 'census_trade']} />
    <p className="text-xs text-muted">{new Set(index.slices.map(s => s.reporter)).size} reporters · {new Set(index.slices.map(s => s.source)).size} synchronized sources. Select one reporting country and source; importer/exporter mirror reports and re-exports are never added into a global total.</p>
    <Explorer index={index} country={country} />
    {Object.entries(index.health.sources || {}).map(([source, h]) => <p
      className="text-xs text-muted"
      key={source}
    >{source}: {h.status.replaceAll(
      '_',
      ' '
    )} · {h.partitions ?? 0}/{h.planned_partitions ?? 'unknown'} partitions. {h.detail} {index.latency[source]}</p>)}
    {index.health.errors?.map(e => <p key={e.partition} className="text-xs text-amber-300">{e.partition}: {e.detail}</p>)}
    {Object.entries(index.source_coverage || {}).filter(([, source]) => !country || source.country === country).map(([name, source]) => <p
      className="text-xs text-muted"
      key={name}
    ><a
      href={source.url}
      className="text-accent-text"
      target="_blank"
      rel="noreferrer"
    >
        {name}
      </a>: {index.health.sources?.[name]?.status || source.status}. {source.detail}</p>)}
    <details>
      <summary className="cursor-pointer text-sm">Definitions, classification history and comparisons</summary>
      <ul className="list-disc pl-5 text-xs text-muted space-y-2">{index.notes.map(note => <li key={note}>{note}</li>)}</ul>
      <p className="text-sm mt-3">JODI / EIA comparison: {index.comparisons.status}. {index.comparisons.detail}</p>
      {index.comparisons.sources && <p className="text-xs text-muted">
        {Object.entries(index.comparisons.sources).map(([source, status]) => `${source}: ${status.replaceAll(
          '_',
          ' '
        )}`).join(' · ')}
      </p>}
      {index.comparisons.rows?.length ? <div className="overflow-x-auto">
        <table className="text-sm">
          <thead>
            <tr>
              <th>Month</th>
              <th>Census barrels</th>
              <th>JODI barrels</th>
              <th>EIA reported barrels</th>
            </tr>
          </thead>
          <tbody>
            {index.comparisons.rows.slice(-12).map(r => <tr key={r.period}>
              <td>
                {r.period}
              </td>
              <td>
                {fmt(r.census_bbl)}
              </td>
              <td>
                {fmt(r.jodi_bbl)}
              </td>
              <td>
                {fmt(r.eia_reported_bbl)}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div> : null}
      <ul className="list-disc pl-5 text-xs text-muted space-y-2 mt-3">{index.mapping?.changes?.map((change, i) => <li key={`${change.year}/${i}`}>
        {change.year}: {change.from.join(', ')} → {change.to.join(', ')}. {change.note} {change.source ? <a
          className="text-accent-text"
          href={change.source}
          target="_blank"
          rel="noreferrer"
        >Classification source</a> : null}
      </li>)}</ul>
      <div className="overflow-x-auto max-h-72 mt-3">
        <table className="text-xs">
          <thead>
            <tr>
              <th>Source / code</th>
              <th>Definition</th>
              <th>Observed years</th>
            </tr>
          </thead>
          <tbody>
            {index.code_reference.map(r => <tr key={`${r.source}/${r.classification}/${r.code}`}>
              <td className="p-2">{r.source} · {r.classification} {r.code}</td>
              <td className="p-2">
                {r.label}
              </td>
              <td className="p-2">
                {r.observed_years.join(', ')}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
    </details>
  </section>
}
