import { fetchJson } from '../lib/http.ts'
import { useState } from 'react'
import { Methodology } from './EnergyExplorer'
import { commonGrowthPeriod, productionChartPoints } from '../lib/officialProduction'
import { useApi } from '../hooks/useApi'
import type { OfficialProduction as ProductionData } from '../../shared/types/officialProduction'
import { TimeSeriesChart } from './TimeSeriesChart'
import { DataFreshness } from './DataFreshness'
import { localNumber } from '../lib/numbers.ts'

export function OfficialProduction({ country }: { country?: string }) {
  const { data, loading, error } = useApi(async signal => {
    return fetchJson<ProductionData>(`/api/energy/official-production${country ? `?country=${country}` : ''}`, { signal, failure: 'Official production has not been prepared. Run python sync_all.py to collect it.' })
  }, [country])
  const [selected, setSelected] = useState('')
  const [mode, setMode] = useState('value')
  const [years, setYears] = useState('5')
  const [vintage, setVintage] = useState('')
  const activeId = data?.series.filter(s => [
    'production',
    'exports'
  ].includes(s.metric)).find(s => s.source_series_id === selected)?.source_series_id || data?.series.find(s => [
    'production',
    'exports'
  ].includes(s.metric) && s.area === 'national')?.source_series_id || ''
  const history = useApi(async signal => {
    if (!activeId) return null
    return fetchJson<ProductionData>(`/api/energy/official-production?id=${encodeURIComponent(activeId)}${country ? `&country=${country}` : ''}`, { signal, failure: 'Official production history unavailable' })
  }, [activeId, country])
  if (loading) return <p className="text-sm text-muted">Loading official production…</p>
  if (error || !data) return <p className="text-sm text-muted">{error || 'No official production data'}</p>
  const choices = data.series.filter(s => [
    'production',
    'exports'
  ].includes(s.metric)).sort((a, b) => Number(b.area === 'national') - Number(a.area === 'national') || a.country.localeCompare(b.country) || a.title.localeCompare(b.title) || a.area.localeCompare(b.area))
  const active = history.data?.series.find(s => s.source_series_id === activeId) || choices.find(s => s.source_series_id === activeId) || choices[0]
  if (!active) return <p>No official production observations available.</p>
  const latest = active.points.at(-1)
  const cutoff = years === 'MAX' ? '' : `${Number(active.coverage.last.slice(0, 4)) - Number(years)}${active.coverage.last.slice(4)}`
  const points = productionChartPoints(active.points, cutoff)
  const lastPeriod = commonGrowthPeriod(data.contributions)
  const growth = data.contributions.filter(p => p.period === lastPeriod)
  const vintages = [...new Set(data.forecasts.filter(p => p.country === active.country).map(p => p.vintage))].sort()
  const currentVintage = vintages.includes(vintage) ? vintage : vintages.at(-1)
  const forecasts = data.forecasts.filter(p => p.country === active.country && p.vintage === currentVintage)
  const residuals = (data.jodi_comparisons || []).filter(p => p.country === active.country && p.period >= cutoff)
  const latestResidual = residuals.filter(p => p.difference_kbd != null).at(-1)
  const jodi = data.jodi.filter(p => p.country === active.country && p.period >= cutoff).map(p => ({ date: `${p.period}-01`, value: p.value }))
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-4" aria-label="Official country oil production">
    <h2 className="font-semibold">Official country oil production</h2>
    <DataFreshness sources={['official_production']} />
    <p className="text-xs text-muted">Prepared {data.published_at}</p>
    {data.publication?.status === 'failed' ? <p className="text-xs text-amber-300">The latest preparation failed; this is the last published dataset. {data.publication.error}</p> : null}
    <div className="flex flex-wrap gap-3 text-xs">
      <label>Country / producing region / field<select
        aria-label="Official production series"
        className="block rounded border border-edge bg-ink p-2 max-w-xl"
        value={active.source_series_id}
        onChange={e => setSelected(e.target.value)}
      >
        {choices.map(s => <option
          key={s.source_series_id}
          value={s.source_series_id}
        >{s.country} · {s.source} · {s.title} · {s.area} · {s.unit}</option>)}
      </select></label>
      <label>Measure<select
        className="block rounded border border-edge bg-ink p-2"
        value={mode}
        onChange={e => setMode(e.target.value)}
      >
        {[
          [
            'value',
            'Reported level'
          ],
          [
            'mom',
            'MoM change'
          ],
          [
            'yoy',
            'YoY change'
          ],
          [
            'mom_pct',
            'MoM %'
          ],
          [
            'yoy_pct',
            'YoY %'
          ]
        ].map(([key, label]) => <option
          key={key}
          value={key}
        >
          {label}
        </option>)}
      </select></label>
      <label>History<select
        className="block rounded border border-edge bg-ink p-2"
        value={years}
        onChange={e => setYears(e.target.value)}
      >
        {[
          '5',
          '10',
          'MAX'
        ].map(y => <option
          key={y}
          value={y}
        >
          {y === 'MAX' ? 'All history' : `${y} years`}
        </option>)}
      </select></label>
    </div>
    <p className="text-xs text-muted">{active.definition}</p>
    <p className="text-sm">{latest?.period} · {localNumber(latest?.value)} {active.unit} · MoM {localNumber(latest?.mom)} · YoY {localNumber(latest?.yoy)} · 3-month average {localNumber(latest?.ma3)} · 12-month average {localNumber(latest?.ma12)}</p>
    {history.error ? <p className="text-amber-300">{history.error}</p> : null}
    {history.loading ? <p className="text-xs text-muted">Loading full history…</p> : !history.error ? <TimeSeriesChart
      data={points}
      series={mode === 'value' ? [
        {
          key: 'value',
          name: active.title,
          color: '#4cc9f0'
        },
        {
          key: 'ma3',
          name: '3-month average',
          color: '#fbbf24'
        },
        {
          key: 'ma12',
          name: '12-month average',
          color: '#a78bfa'
        }
      ] : [{
        key: mode,
        name: mode,
        color: '#4cc9f0',
        type: 'bar'
      }]}
      unit={mode.endsWith('_pct') ? '%' : active.unit}
      lineType="linear"
    /> : null}
    <p className="text-xs text-muted"><a
      href={active.source_url}
      className="text-accent-text"
    >
      {active.source}
    </a> · {active.coverage.first}–{active.coverage.last} · {active.coverage.reported_months}/{active.coverage.expected_months} months with values · {active.coverage.latest_contributors} latest contributors · Observation freshness: {active.coverage.freshness || 'awaiting refreshed completeness report'}{active.coverage.age_days == null ? '' : ` (${active.coverage.age_days} days since month end)`} · Poll: {active.poll_status} · Captured {active.captured_at}</p>
    {active.coverage.possible_partial_latest ? <p className="text-xs text-amber-300">Latest contributor count is below the maximum of the preceding twelve observations. This can reflect missing returns
      or production closures; completeness is unconfirmed.</p> : null}
    <details className="text-xs text-muted">
      <summary>Reporting completeness and revisions</summary>
      {Object.entries(data.sources).map(([key, s]) => <p key={key}>{s.source}: {s.status} · Last success {s.last_success || 'none'} · {s.revisions?.length || 0} preserved snapshots {s.error || ''}</p>)}
      {data.limitations.map(s => <p
        key={s}
        className="mt-2"
      >
        {s}
      </p>)}
    </details>
    {!country ? <div className="space-y-2">
      <h3 className="text-sm font-semibold">Country contributions to non-OPEC production growth · {lastPeriod || 'no common reported month'}</h3>
      <Methodology>
        <p>Absolute YoY change in kb/d, by published product. A common month is required for Canada, Brazil and Norway; no
          fallback month is substituted. UK mass-based data is excluded. Canada condensate and pentanes plus retain
          separate product rows when collected; pentanes plus is an NGL subset. Partial country coverage; values are
          not shares of global growth and must not be summed across different products.</p>
      </Methodology>
      <table className="w-full text-xs text-left">
        <thead>
          <tr>
            <th>Country</th>
            <th>Product</th>
            <th>Source</th>
            <th>YoY kb/d</th>
          </tr>
        </thead>
        <tbody>
          {growth.map(p => <tr key={p.series_id}>
            <td>
              {p.country}
            </td>
            <td>
              {p.product}
            </td>
            <td>
              {p.source}
            </td>
            <td>
              {localNumber(p.growth_kbd)}
            </td>
          </tr>)}
        </tbody>
      </table>
    </div> : null}
    {!lastPeriod && !country ? <p className="text-xs text-amber-300">Growth comparison unavailable until all three countries have a comparable reporting month with prior-year data.</p> : null}
    <details className="space-y-3 text-xs text-muted">
      <summary>JODI and earlier EIA forecasts · definition context</summary>
      <p>JODI crude includes lease condensate and excludes NGL. Brazil has a verified ANP oil-plus-condensate boundary and
        numerical residuals below. Canada condensate type, Norway net-saleable and UK mass boundaries still require
        reconciliation. STEO petroleum and other liquids has a broader boundary; forecast errors remain unavailable.</p>
      {jodi.length ? <TimeSeriesChart
        data={jodi}
        series={[{
          key: 'value',
          name: `${active.country} JODI reported crude`,
          color: '#fbbf24'
        }]}
        unit="kb/d"
        lineType="linear"
      /> : <p>No locally collected JODI history for this country.</p>}
      {residuals.length ? <div className="space-y-2">
        <h3 className="font-semibold">Brazil · ANP minus JODI</h3>
        <p>
          {residuals[0].definition}
        </p>
        <p>Latest non-missing overlap: {latestResidual?.period || 'none in selected range'}. Later missing JODI returns remain unavailable.</p>
        <TimeSeriesChart
          data={residuals.map(p => ({
            date: `${p.period}-01`,
            value: p.difference_kbd
          }))}
          series={[{
            key: 'value',
            name: 'ANP minus JODI',
            color: '#4cc9f0',
            type: 'bar'
          }]}
          unit="kb/d"
        />
        <table className="w-full text-left">
          <thead>
            <tr>
              <th>Month</th>
              <th>ANP kb/d</th>
              <th>JODI kb/d</th>
              <th>Difference kb/d</th>
              <th>Difference %</th>
            </tr>
          </thead>
          <tbody>
            {residuals.slice(-12).reverse().map(p => <tr key={p.period}>
              <td>
                {p.period}
              </td>
              <td>
                {localNumber(p.official_value)}
              </td>
              <td>
                {localNumber(p.jodi_value)}
              </td>
              <td>
                {localNumber(p.difference_kbd)}
              </td>
              <td>
                {localNumber(p.difference_pct)}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div> : active.country === 'BR' ? <p>ANP/JODI product definitions align; no local overlapping JODI history is available yet.</p> : null}
      <label>EIA STEO vintage<select
        className="ml-3 rounded border border-edge bg-ink p-2"
        value={currentVintage || ''}
        onChange={e => setVintage(e.target.value)}
      >
        {vintages.map(v => <option key={v}>
          {v}
        </option>)}
      </select></label>
      <p>STEO petroleum and other liquids includes processing gains and other liquids. It does not match the selected oil production series.</p>
      <TimeSeriesChart
        data={forecasts.map(p => ({
          date: `${p.period}-01`,
          value: p.value
        }))}
        series={[{
          key: 'value',
          name: `${active.country} earlier STEO total liquids forecast`,
          color: '#a78bfa'
        }]}
        unit="mb/d"
        lineType="linear"
      />
    </details>
    <details className="text-xs text-muted">
      <summary>Official exports and destinations</summary>
      <table className="w-full text-left">
        <thead>
          <tr>
            <th>Country / source</th>
            <th>Product / destination</th>
            <th>Latest</th>
            <th>Value</th>
          </tr>
        </thead>
        <tbody>
          {data.series.filter(s => s.metric === 'exports').map(s => <tr key={s.source_series_id}>
            <td>{s.country} · {s.source}</td>
            <td>{s.title} · {s.area}</td>
            <td>
              {s.points.at(-1)?.period}
            </td>
            <td>{localNumber(s.points.at(-1)?.value)} {s.unit}</td>
          </tr>)}
        </tbody>
      </table>
    </details>
  </section>
}
